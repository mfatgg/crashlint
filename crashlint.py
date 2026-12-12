#!/usr/bin/env python3
"""crashlint: flag file-update patterns that can lose data on a power cut.

Runs a command under strace (or reads a saved strace log) and looks at how
files below a watched directory are written. It is a lint over one observed
run, not a proof: it does not enumerate crash states and does not know which
files matter to the application.

Findings:
  TRUNCATE-REWRITE   an existing file is truncated and rewritten in place
  RENAME-UNSYNCED    a file is renamed over its target before its data was
                     synced (target can be empty or partial after a crash on
                     file systems without ext4's auto_da_alloc workaround)
  OVERWRITE-INPLACE  an existing file is overwritten in place without truncate
  NEW-UNSYNCED       a new file is written and never synced
  DIR-UNSYNCED       data was synced, but the directory entry (create or
                     rename) was not: the update can vanish as a whole
"""
import argparse
import dataclasses
import os
import re
import subprocess
import sys
import tempfile

TRACED = ("open,openat,creat,write,pwrite64,writev,pwritev,pwritev2,fsync,"
          "fdatasync,sync,syncfs,sync_file_range,rename,renameat,renameat2,"
          "unlink,unlinkat,ftruncate,truncate,link,linkat,chdir,copy_file_range,"
          "sendfile,fallocate,mmap,msync")

SEVERITY = {
    "TRUNCATE-REWRITE": "high",
    "RENAME-UNSYNCED": "high",
    "OVERWRITE-INPLACE": "medium",
    "NEW-UNSYNCED": "medium",
    "DIR-UNSYNCED": "low",
}

LINE = re.compile(r"^(?P<pid>\d+)\s+(?P<name>\w+)\((?P<args>.*)\)\s+= (?P<ret>-?\d+|\?)(?P<rest>.*)$")
UNFINISHED = re.compile(r"^(?P<pid>\d+)\s+(?P<head>\w+\(.*) <unfinished \.\.\.>$")
RESUMED = re.compile(r"^(?P<pid>\d+)\s+<\.\.\. \w+ resumed>(?P<tail>.*)$")
FD_PATH = re.compile(r"^(?:AT_FDCWD|\d+)<(?P<path>[^>]*)>")
STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')


@dataclasses.dataclass(frozen=True)
class Call:
    pid: int
    name: str
    args: str
    ret: int
    ret_path: str       # path strace printed for a returned descriptor


@dataclasses.dataclass(frozen=True)
class Finding:
    kind: str
    path: str
    detail: str

    @property
    def severity(self):
        return SEVERITY[self.kind]


@dataclasses.dataclass
class FileState:
    existed: bool = False       # was there before the run or before this update
    dirty: bool = False         # has data not yet synced
    created: bool = False       # directory entry made in this run
    entry_synced: bool = True   # directory entry known to be on disk
    ever_synced: bool = False
    written: bool = False


def join_lines(lines):
    """Merge '<unfinished ...>' and '<... resumed>' pairs into single lines."""
    pending = {}
    for raw in lines:
        line = raw.rstrip("\n")
        m = UNFINISHED.match(line)
        if m:
            pending[m["pid"]] = f'{m["pid"]} {m["head"]}'
            continue
        m = RESUMED.match(line)
        if m and m["pid"] in pending:
            yield pending.pop(m["pid"]) + m["tail"]
            continue
        yield line


def parse(lines):
    """Yield the successful calls of a strace -f -y log."""
    for line in join_lines(lines):
        m = LINE.match(line)
        if not m or m["ret"] == "?" or int(m["ret"]) < 0:
            continue
        ret_path = FD_PATH.match(m["ret"] + m["rest"])
        yield Call(int(m["pid"]), m["name"], m["args"], int(m["ret"]),
                   ret_path["path"] if ret_path else "")


def split_args(args):
    """Split a strace argument list at top-level commas."""
    parts, depth, quote, current = [], 0, False, []
    i = 0
    while i < len(args):
        c = args[i]
        if quote:
            current.append(c)
            if c == "\\":
                i += 1
                current.append(args[i])
            elif c == '"':
                quote = False
        elif c == '"':
            quote = True
            current.append(c)
        elif c in "<([{":
            depth += 1
            current.append(c)
        elif c in ">)]}":
            depth -= 1
            current.append(c)
        elif c == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(c)
        i += 1
    if current:
        parts.append("".join(current).strip())
    return parts


def arg_path(arg):
    """Path of a descriptor argument printed as 3</some/path>."""
    m = FD_PATH.match(arg)
    return m["path"] if m else ""


def arg_string(arg):
    m = STRING.match(arg)
    return m.group(1) if m else ""


def resolve(base, name):
    return os.path.normpath(name if name.startswith("/") else os.path.join(base, name))


def analyse(calls, watch, existing, start_cwd):
    """Return the findings for the calls that touch files below `watch`.

    `existing` is the set of paths that were there before the run.
    """
    watch = watch.rstrip("/") + "/"
    files = {}
    findings = []
    seen = set()
    cwd = {}
    appended = set()            # opened with O_APPEND: growing a log is not a rewrite

    def state(path):
        if path not in files:
            files[path] = FileState(existed=path in existing)
        return files[path]

    def watched(path):
        return path.startswith(watch)

    def report(kind, path, detail):
        if (kind, path) not in seen:
            seen.add((kind, path))
            findings.append(Finding(kind, path, detail))

    def sync_dir(directory):
        for path, st in files.items():
            if os.path.dirname(path) == directory:
                st.entry_synced = True

    for call in calls:
        a = split_args(call.args)
        base = cwd.get(call.pid, start_cwd)
        name = call.name

        if name == "chdir":
            cwd[call.pid] = resolve(base, arg_string(a[0]))
            continue

        if name in ("open", "openat", "creat"):
            path, flags = call.ret_path, a[-1] if name == "creat" else ""
            if name == "open":
                flags = a[1]
            elif name == "openat":
                flags = a[2]
            if not watched(path):
                continue
            if "O_DIRECTORY" in flags:
                continue
            st = state(path)
            writing = name == "creat" or "O_WRONLY" in flags or "O_RDWR" in flags
            if not writing:
                continue
            if "O_APPEND" in flags:
                appended.add(path)
            if not st.existed and not st.created:
                st.created = True
                st.entry_synced = False
            elif name == "creat" or "O_TRUNC" in flags:
                if st.existed:
                    report("TRUNCATE-REWRITE", path,
                           "opened with O_TRUNC; the old content is gone "
                           "before the new content is on disk")
                st.dirty = True
            continue

        if name in ("write", "pwrite64", "writev", "pwritev", "pwritev2",
                    "ftruncate", "fallocate", "copy_file_range", "sendfile"):
            target = a[2] if name == "copy_file_range" else a[0]
            path = arg_path(target)
            if not watched(path) or call.ret == 0 and name.startswith(("w", "pw")):
                continue
            st = state(path)
            if name == "ftruncate" and st.existed and not st.written:
                report("TRUNCATE-REWRITE", path, "ftruncate on an existing file")
            elif st.existed and not st.created and not st.written \
                    and path not in appended:
                # first write into a file that was already there
                if ("TRUNCATE-REWRITE", path) not in seen:
                    report("OVERWRITE-INPLACE", path,
                           "existing file is written in place; a crash can "
                           "leave a mix of old and new data")
            st.dirty = True
            st.written = True
            continue

        if name == "truncate":
            path = resolve(base, arg_string(a[0]))
            if watched(path) and state(path).existed:
                report("TRUNCATE-REWRITE", path, "truncate on an existing file")
                state(path).dirty = True
            continue

        if name in ("fsync", "fdatasync", "sync_file_range", "msync"):
            path = arg_path(a[0])
            if not path:
                continue
            if path in files:
                files[path].dirty = False
                files[path].ever_synced = True
            else:
                sync_dir(path)          # fsync on a directory descriptor
            continue

        if name in ("sync", "syncfs"):
            for st in files.values():
                st.dirty = False
                st.ever_synced = True
                st.entry_synced = True
            continue

        if name in ("rename", "renameat", "renameat2"):
            if name == "rename":
                src, dst = resolve(base, arg_string(a[0])), resolve(base, arg_string(a[1]))
            else:
                src = resolve(arg_path(a[0]) or base, arg_string(a[1]))
                dst = resolve(arg_path(a[2]) or base, arg_string(a[3]))
            if not watched(dst):
                continue
            src_state = files.pop(src, FileState(existed=True))
            dst_existed = dst in files and (files[dst].existed or files[dst].created) \
                or dst in existing
            if src_state.dirty:
                what = "replaces an existing file" if dst_existed else "creates the file"
                report("RENAME-UNSYNCED", dst,
                       f"renamed from {os.path.basename(src)} before its data "
                       f"was synced ({what})")
            new = FileState(existed=False, created=True, entry_synced=False,
                            dirty=src_state.dirty, written=True,
                            ever_synced=src_state.ever_synced)
            files[dst] = new
            continue

        if name in ("link", "linkat"):
            continue

        if name in ("unlink", "unlinkat"):
            path = resolve(base, arg_string(a[0])) if name == "unlink" else \
                resolve(arg_path(a[0]) or base, arg_string(a[1]))
            files.pop(path, None)
            continue

    for path, st in files.items():
        if not watched(path) or not (st.written or st.dirty):
            continue
        if st.dirty and st.created and ("RENAME-UNSYNCED", path) not in seen:
            report("NEW-UNSYNCED", path, "new file written and never synced")
        elif not st.dirty and st.created and not st.entry_synced:
            report("DIR-UNSYNCED", path,
                   "data synced, directory never synced after create or rename")
    return findings


def snapshot(directory):
    found = set()
    for root, _dirs, names in os.walk(directory):
        for name in names:
            found.add(os.path.join(root, name))
    return found


def run_traced(command, cwd, timeout=None):
    """Run the command under strace; return (exit status, log lines)."""
    with tempfile.NamedTemporaryFile("r", suffix=".strace") as log:
        proc = subprocess.run(
            ["strace", "-f", "-y", "-qq", "-s", "0", "-o", log.name,
             "-e", "trace=" + TRACED, *command], cwd=cwd, check=False,
            stdin=subprocess.DEVNULL, timeout=timeout)
        return proc.returncode, log.readlines()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("-w", "--watch", required=True,
                        help="directory whose files are checked")
    parser.add_argument("-l", "--log", help="read this strace log instead of running")
    parser.add_argument("-t", "--timeout", type=float, help="seconds before giving up")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    watch = os.path.realpath(args.watch)

    if args.log:
        with open(args.log, encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
        existing = set()
    else:
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("give a command or --log")
        existing = snapshot(watch)
        try:
            _status, lines = run_traced(command, os.getcwd(), args.timeout)
        except subprocess.TimeoutExpired:
            print("timeout: the command did not finish")
            return 2

    findings = analyse(parse(lines), watch, existing, os.getcwd())
    for f in findings:
        print(f"{f.severity:6} {f.kind:17} {os.path.relpath(f.path, watch)}: {f.detail}")
    if not findings:
        print("no findings")
    return 1 if any(f.severity == "high" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
