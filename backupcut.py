#!/usr/bin/env python3
"""Replay one traced run as a live backup would see it.

A backup tool that copies a data folder while the program runs reads the
files one after another. No power fails; every write is visible at once.
But the first file is read earlier than the last one. Two models:

  snapshot   all files at the same moment (LVM, ZFS or btrfs snapshot)
  copy       files in name order; those before a split point are read at
             moment t1, the rest at a later moment t2 (rsync, restic, tar,
             a sync client)

A checker command runs in every distinct state; exit 0 = restorable.

    python3 backupcut.py -w DATADIR -c 'sqlite3 db "pragma integrity_check"' \
        -- sqlite3 DATADIR/db "insert into t values (1)"
"""
import argparse
import os
import sys
import tempfile

import crashlint
import powercut

MODELS = ("snapshot", "copy")


def views(ops, initial_files, initial_inodes, initial_dirs):
    """The folder as a reader sees it before any op and after each op."""
    return [powercut.apply_ops(ops, end, frozenset(), initial_files,
                               initial_inodes, initial_dirs)
            for end in range(-1, len(ops))]


def mixed(early, late, split):
    """Files named below SPLIT as in EARLY, the others as in LATE."""
    files = {p: d for p, d in early[0].items() if p < split}
    files.update({p: d for p, d in late[0].items() if p >= split})
    modes = {p: m for p, m in early[2].items() if p < split}
    modes.update({p: m for p, m in late[2].items() if p >= split})
    return files, set(late[1]), modes


def moments(count, limit):
    """At most LIMIT moments out of COUNT, evenly spread, both ends kept."""
    if limit <= 0 or count <= limit:
        return list(range(count))
    step = (count - 1) / (limit - 1)
    return sorted({round(k * step) for k in range(limit)})


def backup_states(all_views, model, limit=0):
    """Yield (t1, t2, split, state); t counts ops already applied.

    The copy model is quadratic in the number of moments; LIMIT thins them
    out for long traces (0 = all)."""
    chosen = moments(len(all_views), limit if model == "copy" else 0)
    for t1 in chosen:
        early = all_views[t1]
        yield t1, t1, "", early
        if model == "snapshot":
            continue
        for t2 in (t for t in chosen if t > t1):
            late = all_views[t2]
            names = sorted(set(early[0]) | set(late[0]))
            for split in names[1:]:
                yield t1, t2, split, mixed(early, late, split)


def explore(all_views, model, checker, scratch, initial_modes, verdicts,
            limit=0):
    """Return (distinct states, [(t1, t2, split)] of rejected ones)."""
    seen = set()
    failures = []
    for t1, t2, split, state in backup_states(all_views, model, limit):
        key = powercut.state_key(state[0], state[1])
        if key in seen:
            continue
        seen.add(key)
        if key not in verdicts:
            verdicts[key] = powercut.run_checker(checker, state, scratch,
                                                 initial_modes)
        if not verdicts[key]:
            failures.append((t1, t2, split))
    return len(seen), failures


def describe(ops, moment):
    return "start" if moment == 0 else ops[moment - 1].describe()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("-w", "--watch", required=True, help="data directory")
    parser.add_argument("-c", "--check", required=True,
                        help="shell command run in each state; exit 0 = fine")
    parser.add_argument("-t", "--timeout", type=float, default=60)
    parser.add_argument("-m", "--moments", type=int, default=0,
                        help="copy model: use at most this many read moments, "
                             "evenly spread (0 = all)")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    watch = os.path.realpath(args.watch)

    initial_files, initial_dirs = powercut.snapshot(watch)
    initial_modes = {path: os.stat(os.path.join(watch, path)).st_mode & 0o7777
                     for path in initial_files}
    lines = powercut.record(command, watch, args.timeout)
    ops, initial_inodes, warnings = powercut.build_ops(
        crashlint.parse(lines), watch, initial_files, watch)
    for warning in sorted(set(warnings)):
        print(f"warning: {warning}")
    ops = [op for op in ops if op.kind not in ("fsync", "fsyncdir", "sync")]
    print(f"{len(ops)} operations recorded")
    all_views = views(ops, initial_files, initial_inodes, initial_dirs)

    worst = 0
    verdicts = {}
    with tempfile.TemporaryDirectory() as scratch:
        if not powercut.run_checker(args.check, all_views[-1], scratch,
                                    initial_modes):
            print("the checker rejects the final state; fix the checker first")
            return 2
        for model in MODELS:
            tested, failures = explore(all_views, model, args.check, scratch,
                                       initial_modes, verdicts, args.moments)
            print(f"model {model}: {tested} distinct states, "
                  f"{len(failures)} rejected")
            for t1, t2, split in failures[:4]:
                if t1 == t2:
                    print(f"  all files read after '{describe(ops, t1)}'")
                else:
                    print(f"  files before '{split}' read after "
                          f"'{describe(ops, t1)}', the rest after "
                          f"'{describe(ops, t2)}'")
            worst = max(worst, 1 if failures else 0)
    return worst


if __name__ == "__main__":
    sys.exit(main())
