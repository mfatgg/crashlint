#!/usr/bin/env python3
"""powercut: replay the power-cut states of one traced run of a program.

1. Run an unmodified command under strace and record every file operation
   below a watched directory, with the written bytes.
2. For every point where power could be lost, build the directory states a
   file system may leave behind (two models, see MODELS).
3. Run a checker command in each state. A state fails if the checker exits
   with a status other than 0.

Models (assumptions, not verified on hardware):
  ext4    directory operations and truncates reach disk in order (journal);
          unsynced file data may be missing (file shorter or empty); a rename
          over an existing file forces the new data out first (auto_da_alloc);
          fsync of any file commits all earlier directory operations.
  strict  only what was synced is safe: any one or two unsynced operations
          may be missing, in any order (what POSIX allows; stands in for file
          systems and mount options without ext4's workarounds).

Torn writes: a write is split into 4096-byte pieces and a prefix of a file's
unsynced pieces may be on disk (-T). Not modelled: other subsets, mmap writes, data copied in
the kernel (copy_file_range, sendfile), chmod after creation. Writes by
another thread or by a child that inherited the descriptor are matched to the
open file by its path.
"""
import argparse
import dataclasses
import hashlib
import itertools
import os
import re
import shutil
import subprocess
import sys
import tempfile

import crashlint

TRACED = crashlint.TRACED + ",lseek,read,readv,mkdir,mkdirat,rmdir"
HEX = re.compile(rb"\\x([0-9a-f]{2})")
STRINGS = re.compile(r'"((?:\\x[0-9a-f]{2})*)"')
FD_HEX = re.compile(r"<((?:\\x[0-9a-f]{2})+)>")
ENTRY_KINDS = ("creat", "mkdir", "rename", "unlink", "truncate", "link")
MODELS = ("ext4", "strict")


@dataclasses.dataclass(frozen=True)
class Op:
    kind: str                   # creat mkdir rename unlink truncate link write
    #                             fsync fsyncdir sync
    path: str = ""              # relative to the watched directory
    dest: str = ""              # rename target
    ino: int = -1               # file the operation works on
    offset: int = 0
    data: bytes = b""
    size: int = 0               # truncate length
    replaces: bool = False      # rename over an existing name
    mode: int = 0o644           # creat: permission bits

    def describe(self):
        if self.kind == "write":
            return f"write {self.path} [{self.offset}..{self.offset + len(self.data)})"
        if self.kind in ("rename", "link"):
            return f"{self.kind} {self.path} -> {self.dest}"
        if self.kind == "truncate":
            return f"truncate {self.path} to {self.size}"
        return f"{self.kind} {self.path}".rstrip()


def unhex(text):
    """Decode a strace -xx string body."""
    return HEX.sub(lambda m: bytes([int(m.group(1), 16)]), text.encode("latin-1"))


def plain_fd_paths(line):
    """strace -xx also hex-escapes the <path> notes of descriptors: undo that."""
    return FD_HEX.sub(
        lambda m: "<" + unhex(m.group(1)).decode("utf-8", "replace") + ">", line)


def arg_text(arg):
    m = STRINGS.match(arg)
    return unhex(m.group(1)).decode("utf-8", "replace") if m else ""


def all_data(arg):
    """Concatenate every string in an argument (one buffer or an iovec)."""
    return b"".join(unhex(body) for body in STRINGS.findall(arg))


def snapshot(directory):
    """Return ({relative path: bytes}, [relative directories])."""
    files, dirs = {}, []
    for root, dirnames, names in os.walk(directory):
        for name in dirnames:
            dirs.append(os.path.relpath(os.path.join(root, name), directory))
        for name in names:
            full = os.path.join(root, name)
            if os.path.isfile(full) and not os.path.islink(full):
                with open(full, "rb") as handle:
                    files[os.path.relpath(full, directory)] = handle.read()
    return files, dirs


def find_position(position, key, ino):
    """File position for a write by (pid, fd) to inode INO.

    Threads share descriptors and children inherit them, so the writer is
    often not the process that opened the file. Fall back to an entry for
    the same inode: same descriptor number first, else the latest opened.
    The found entry is shared, as the kernel shares the file offset.
    """
    if key in position:
        return position[key]
    if ino is None:
        return None
    matches = [k for k, entry in position.items() if entry[0] == ino]
    if not matches:
        return None
    same_fd = [k for k in matches if k[1] == key[1]]
    position[key] = position[(same_fd or matches)[-1]]
    return position[key]


def build_ops(calls, watch, initial_files, start_cwd):
    """Turn strace calls into logical operations on the watched directory.

    Returns (ops, inode numbers of the initial files, warnings).
    """
    watch = watch.rstrip("/")
    names = {}                  # relative path -> inode
    sizes = {}                  # inode -> current size
    for index, (path, content) in enumerate(sorted(initial_files.items())):
        names[path] = index
        sizes[index] = len(content)
    initial = dict(names)
    next_ino = len(names)
    position = {}               # (pid, fd) -> [inode, offset, append]
    cwd = {}
    ops, warnings = [], []

    def rel(path):
        if path == watch:
            return "."
        return path[len(watch) + 1:] if path.startswith(watch + "/") else None

    def fd_number(arg):
        return int(arg.split("<", 1)[0])

    for call in calls:
        a = crashlint.split_args(call.args)
        base = cwd.get(call.pid, start_cwd)
        name = call.name

        def at_path(dir_arg, name_arg):
            directory = crashlint.arg_path(dir_arg) or base
            return rel(crashlint.resolve(directory, arg_text(name_arg)))

        if name == "chdir":
            cwd[call.pid] = crashlint.resolve(base, arg_text(a[0]))
        elif name in ("open", "openat", "creat"):
            path = rel(call.ret_path)
            flags = {"open": a[1], "creat": "O_WRONLY|O_CREAT|O_TRUNC"}.get(name) \
                or (a[2] if name == "openat" else "")
            if path is None or "O_DIRECTORY" in flags or path == "." \
                    or os.path.isdir(call.ret_path):
                continue
            if path not in names:
                names[path] = next_ino
                sizes[next_ino] = 0
                mode = int(a[-1], 8) if a[-1].isdigit() else 0o644
                ops.append(Op("creat", path, ino=next_ino, mode=mode))
                next_ino += 1
            elif "O_TRUNC" in flags and ("O_WRONLY" in flags or "O_RDWR" in flags):
                ops.append(Op("truncate", path, ino=names[path], size=0))
                sizes[names[path]] = 0
            position[(call.pid, call.ret)] = [names[path], 0, "O_APPEND" in flags]
        elif name == "lseek":
            path = rel(crashlint.arg_path(a[0]))
            entry = None if path is None else find_position(
                position, (call.pid, fd_number(a[0])), names.get(path))
            if entry is not None and call.ret >= 0:
                entry[1] = call.ret
        elif name in ("read", "readv"):
            # a read moves the shared file position that a later write uses
            path = rel(crashlint.arg_path(a[0]))
            entry = None if path is None or call.ret <= 0 else find_position(
                position, (call.pid, fd_number(a[0])), names.get(path))
            if entry is not None:
                entry[1] += call.ret
        elif name in ("write", "writev", "pwrite64", "pwritev", "pwritev2"):
            key = (call.pid, fd_number(a[0]))
            path = rel(crashlint.arg_path(a[0]))
            entry = None if path is None or call.ret <= 0 \
                else find_position(position, key, names.get(path))
            if entry is None:
                continue
            ino, offset, append = entry
            data = all_data(a[1])[:call.ret]
            if len(data) != call.ret:
                warnings.append(f"write to {path}: data not fully captured")
            if name.startswith("pw"):
                offset = int(a[-1]) if name == "pwrite64" else int(a[3])
            elif append:
                offset = sizes[ino]
            ops.append(Op("write", path, ino=ino, offset=offset, data=data))
            sizes[ino] = max(sizes[ino], offset + len(data))
            if not name.startswith("pw"):
                entry[1] = offset + len(data)
        elif name == "ftruncate":
            key = (call.pid, fd_number(a[0]))
            path = rel(crashlint.arg_path(a[0]))
            entry = None if path is None \
                else find_position(position, key, names.get(path))
            if entry is not None:
                ino = entry[0]
                ops.append(Op("truncate", path, ino=ino, size=int(a[1])))
                sizes[ino] = int(a[1])
        elif name == "truncate":
            path = rel(crashlint.resolve(base, arg_text(a[0])))
            if path in names:
                ops.append(Op("truncate", path, ino=names[path], size=int(a[1])))
                sizes[names[path]] = int(a[1])
        elif name in ("fsync", "fdatasync"):
            path = rel(crashlint.arg_path(a[0]))
            if path is None:
                continue
            if path in names:
                ops.append(Op("fsync", path, ino=names[path]))
            else:
                ops.append(Op("fsyncdir", path))
        elif name in ("sync", "syncfs"):
            ops.append(Op("sync"))
        elif name in ("rename", "renameat", "renameat2"):
            if name == "rename":
                src = rel(crashlint.resolve(base, arg_text(a[0])))
                dst = rel(crashlint.resolve(base, arg_text(a[1])))
            else:
                src, dst = at_path(a[0], a[1]), at_path(a[2], a[3])
            if src is None or dst is None:
                if src is not None or dst is not None:
                    warnings.append(f"rename across the watched directory: {src} {dst}")
                continue
            moved = {p: i for p, i in names.items()
                     if p == src or p.startswith(src + "/")}
            ino = names.get(src, -1)
            ops.append(Op("rename", src, dest=dst, ino=ino, replaces=dst in names))
            for old, inode in moved.items():
                del names[old]
                names[dst + old[len(src):]] = inode
        elif name in ("unlink", "unlinkat", "rmdir"):
            path = at_path(a[0], a[1]) if name == "unlinkat" else \
                rel(crashlint.resolve(base, arg_text(a[0])))
            if path is not None:
                ops.append(Op("unlink", path, ino=names.pop(path, -1)))
        elif name in ("mkdir", "mkdirat"):
            path = at_path(a[0], a[1]) if name == "mkdirat" else \
                rel(crashlint.resolve(base, arg_text(a[0])))
            if path is not None:
                ops.append(Op("mkdir", path))
        elif name in ("link", "linkat"):
            if name == "link":
                src = rel(crashlint.resolve(base, arg_text(a[0])))
                dst = rel(crashlint.resolve(base, arg_text(a[1])))
            else:
                src, dst = at_path(a[0], a[1]), at_path(a[2], a[3])
            if src in names and dst is not None:
                ops.append(Op("link", src, dest=dst, ino=names[src]))
                names[dst] = names[src]
        elif name in ("copy_file_range", "sendfile", "mmap"):
            target = a[2] if name == "copy_file_range" else a[0]
            if name == "mmap":
                shared = len(a) > 4 and "MAP_SHARED" in a[3] and "PROT_WRITE" in a[2]
                path = rel(crashlint.arg_path(a[4])) if shared else None
            else:
                path = rel(crashlint.arg_path(target)) if "<" in target else None
            if path is not None:
                warnings.append(f"{name} on {path} is not modelled")
    return ops, initial, warnings


def durable_flags(ops, end, model):
    """For ops[0..end], say which are safely on disk at that moment."""
    durable = [False] * (end + 1)
    for j in range(end + 1):
        op = ops[j]
        if op.kind == "sync":
            for k in range(j):
                durable[k] = True
        elif op.kind == "fsync":
            for k in range(j):
                if ops[k].kind == "write" and ops[k].ino == op.ino:
                    durable[k] = True
                elif ops[k].kind in ENTRY_KINDS and (model == "ext4" or (
                        ops[k].kind in ("creat", "truncate") and ops[k].ino == op.ino)):
                    durable[k] = True
        elif op.kind == "fsyncdir":
            for k in range(j):
                if ops[k].kind in ENTRY_KINDS and (model == "ext4" or (
                        os.path.dirname(ops[k].path) or ".") == op.path or (
                        ops[k].kind in ("rename", "link")
                        and (os.path.dirname(ops[k].dest) or ".") == op.path)):
                    durable[k] = True
    return durable


def split_writes(ops, size):
    """Split every write into pieces of at most SIZE bytes (torn writes)."""
    result = []
    for op in ops:
        if op.kind != "write" or len(op.data) <= size:
            result.append(op)
            continue
        for start in range(0, len(op.data), size):
            result.append(dataclasses.replace(
                op, offset=op.offset + start, data=op.data[start:start + size]))
    return result


def torn_tails(unit, limit=8):
    """Tails of one file's unsynced writes that may be missing while the
    earlier ones are on disk (a prefix was written). At most LIMIT tails."""
    points = range(1, len(unit))
    step = max(1, len(points) // limit)
    return [unit[j:] for j in list(points)[::step][:limit]]


def drop_sets(ops, end, model, bound):
    """Yield the sets of operation indexes that may be missing after a
    power cut right after ops[end]."""
    if model == "kill":
        # the process dies, the kernel lives: every finished write stays
        yield frozenset()
        return
    durable = durable_flags(ops, end, model)
    entries = [k for k in range(end + 1)
               if ops[k].kind in ENTRY_KINDS and not durable[k]]
    units = {}                  # inode -> its unsynced writes
    for k in range(end + 1):
        if ops[k].kind == "write" and not durable[k]:
            units.setdefault(ops[k].ino, []).append(k)

    if model == "strict":
        pieces = [[k] for k in entries] + list(units.values())
        for count in range(min(bound, len(pieces)) + 1):
            for chosen in itertools.combinations(pieces, count):
                yield frozenset(k for piece in chosen for k in piece)
        for unit in units.values():
            for tail in torn_tails(unit):
                yield frozenset(tail)
        return

    for keep in range(len(entries) + 1):
        cut = set(entries[keep:])
        forced = {ops[k].ino for k in range(end + 1)        # auto_da_alloc
                  if ops[k].kind == "rename" and ops[k].replaces and k not in cut}
        loose = [ino for ino in units if ino not in forced]
        choices = [(), tuple(loose)] + [(ino,) for ino in loose]
        for missing in set(choices):
            yield frozenset(cut | {k for ino in missing for k in units[ino]})
        for ino in loose:
            for tail in torn_tails(units[ino]):
                yield frozenset(cut | set(tail))


def apply_ops(ops, end, dropped, initial_files, initial_inodes, initial_dirs):
    """Return ({path: bytes}, set of directories) after ops[0..end] without
    the dropped ones."""
    content = {ino: bytearray(initial_files[path])
               for path, ino in initial_inodes.items()}
    names = dict(initial_inodes)
    dirs = set(initial_dirs)
    modes = {}
    for k in range(end + 1):
        op = ops[k]
        if k in dropped:
            continue
        if op.kind == "creat":
            names[op.path] = op.ino
            content.setdefault(op.ino, bytearray())
            modes[op.ino] = op.mode
        elif op.kind == "link":
            if op.path in names:
                names[op.dest] = names[op.path]
        elif op.kind == "mkdir":
            dirs.add(op.path)
        elif op.kind == "write":
            buf = content.setdefault(op.ino, bytearray())
            if len(buf) < op.offset:
                buf.extend(bytes(op.offset - len(buf)))
            buf[op.offset:op.offset + len(op.data)] = op.data
        elif op.kind == "truncate":
            buf = content.setdefault(op.ino, bytearray())
            del buf[op.size:]
            buf.extend(bytes(op.size - len(buf)))
        elif op.kind == "rename":
            moved = {p: i for p, i in names.items()
                     if p == op.path or p.startswith(op.path + "/")}
            for old, ino in moved.items():
                del names[old]
                names[op.dest + old[len(op.path):]] = ino
            if op.path in dirs:
                dirs.discard(op.path)
                dirs.add(op.dest)
        elif op.kind == "unlink":
            names.pop(op.path, None)
            dirs.discard(op.path)
    files = {path: bytes(content[ino]) for path, ino in names.items()}
    file_modes = {path: modes[ino] for path, ino in names.items() if ino in modes}
    return files, dirs, file_modes


def state_key(files, dirs):
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.encode() + b"\0" + hashlib.sha256(files[path]).digest())
    for path in sorted(dirs):
        digest.update(b"d" + path.encode() + b"\0")
    return digest.hexdigest()


def materialise(files, dirs, target, modes=None, initial_modes=None):
    for path in sorted(dirs):
        os.makedirs(os.path.join(target, path), exist_ok=True)
    for path, data in files.items():
        full = os.path.join(target, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as handle:
            handle.write(data)
        mode = (modes or {}).get(path, (initial_modes or {}).get(path))
        if mode is not None:
            os.chmod(full, mode)


def run_checker(checker, state, scratch, initial_modes):
    """True if the checker accepts the state (files, dirs, modes)."""
    files, dirs, modes = state
    target = tempfile.mkdtemp(dir=scratch)
    try:
        materialise(files, dirs, target, modes, initial_modes)
        result = subprocess.run(checker, shell=True, cwd=target, check=False,
                                stdin=subprocess.DEVNULL, timeout=30,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        return False
    finally:
        shutil.rmtree(target, ignore_errors=True)


def explore(ops, initial_files, initial_inodes, initial_dirs, model, bound,
            checker, scratch, initial_modes):
    """Return (states tested, [(crash point, description, missing ops)])."""
    verdicts = {}
    failures = []
    for end in range(-1, len(ops)):
        if end >= 0 and ops[end].kind in ("fsync", "fsyncdir", "sync") \
                and end + 1 < len(ops):
            continue            # same disk state as the point before
        for dropped in drop_sets(ops, end, model, bound):
            state = apply_ops(ops, end, dropped, initial_files,
                              initial_inodes, initial_dirs)
            key = state_key(state[0], state[1])
            if key not in verdicts:
                verdicts[key] = run_checker(checker, state, scratch, initial_modes)
                if not verdicts[key]:
                    where = ops[end].describe() if end >= 0 else "start"
                    missing = [ops[k].describe() for k in sorted(dropped)]
                    failures.append((end, where, missing))
    return len(verdicts), failures


def record(command, watch, timeout):
    with tempfile.NamedTemporaryFile("r", suffix=".strace", dir=None) as log:
        subprocess.run(
            ["strace", "-f", "-y", "-qq", "-xx", "-s", "8388608", "-o", log.name,
             "-e", "trace=" + TRACED, *command], cwd=watch, check=False,
            stdin=subprocess.DEVNULL, timeout=timeout,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return [plain_fd_paths(line) for line in log]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("-w", "--watch", required=True, help="data directory")
    parser.add_argument("-c", "--check", required=True,
                        help="shell command run in each state; exit 0 = state is fine")
    parser.add_argument("-k", "--bound", type=int, default=2,
                        help="strict model: most operations missing at once")
    parser.add_argument("-t", "--timeout", type=float, default=60)
    parser.add_argument("-T", "--tear", type=int, default=4096,
                        help="split writes into pieces of this many bytes, so "
                             "that a write can be half on disk (0 = off)")
    parser.add_argument("-M", "--models",
                        default=os.environ.get("POWERCUT_MODELS", ",".join(MODELS)),
                        help="comma-separated: ext4, strict, kill (kill = the "
                             "process is killed, nothing unsynced is lost)")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    watch = os.path.realpath(args.watch)

    initial_files, initial_dirs = snapshot(watch)
    initial_modes = {path: os.stat(os.path.join(watch, path)).st_mode & 0o7777
                     for path in initial_files}
    lines = record(command, watch, args.timeout)
    ops, initial_inodes, warnings = build_ops(
        crashlint.parse(lines), watch, initial_files, watch)
    for warning in sorted(set(warnings)):
        print(f"warning: {warning}")
    print(f"{len(ops)} operations recorded")
    if args.tear:
        ops = split_writes(ops, args.tear)

    worst = 0
    with tempfile.TemporaryDirectory() as scratch:
        final = apply_ops(ops, len(ops) - 1, frozenset(), initial_files,
                          initial_inodes, initial_dirs)
        if not run_checker(args.check, final, scratch, initial_modes):
            print("the checker rejects the final state without any power cut; "
                  "fix the checker or the model first")
            return 2
        for model in args.models.split(","):
            tested, failures = explore(ops, initial_files, initial_inodes,
                                       initial_dirs, model, args.bound,
                                       args.check, scratch, initial_modes)
            print(f"model {model}: {tested} distinct states, {len(failures)} rejected")
            for _end, where, missing in failures[:4]:
                lost = "; ".join(missing) if missing else "nothing"
                print(f"  power cut after '{where}', not on disk: {lost}")
            worst = max(worst, 1 if failures else 0)
    return worst


if __name__ == "__main__":
    sys.exit(main())
