#!/usr/bin/env python3
"""budget: what one traced run risks on a power cut and costs in disk writes.

Traces a command like powercut does, sorts every file it changes into an
update pattern, and prints for each file system what was measured for that
pattern: can the file be lost (vmcut.py), and how many bytes reach the disk
per update (vmwear.py).

The two tables are single measurements in a virtual machine on one kernel
(6.18, 2026-12-11/12). "ok" means "not seen", not "proven". They say nothing
about a real flash device.

Usage: budget.py -w DIR -- command [args]
"""
import argparse
import dataclasses
import os
import sys

import crashlint
import powercut

FILESYSTEMS = ("ext4", "ext4-noauto", "xfs", "btrfs", "f2fs")
# Pattern -> per file system: what a power cut left in the measured window.
LOSS = {
    "rename, no sync":      ("ok", "EMPTY", "EMPTY", "ok", "ok"),
    "truncate, no sync":    ("ok", "EMPTY", "ok", "ok", "ok"),
    "new file, no sync":    ("EMPTY", "EMPTY", "EMPTY", "EMPTY", "late"),
    "in place, no sync":    ("late", "late", "late", "late", "late"),
    "atomic save":          ("ok", "ok", "ok", "ok", "ok"),
    "new file, synced":     ("ok", "ok", "ok", "ok", "ok"),
    "truncate, synced":     ("brief", "brief", "brief", "brief", "brief"),
    "in place, synced":     ("torn?", "torn?", "torn?", "torn?", "torn?"),
}
# Pattern -> bytes on disk per update (ext4, xfs, btrfs, f2fs), from vmwear.
COST = {
    "lazy":    (266, 113, 963, 205),
    "append":  (16712, 5222, 74588, 7639),
    "rewrite": (28815, 6144, 70492, 4157),
    "atomic":  (65823, 9229, 219423, 28774),
}
COST_STYLE = {
    "atomic save": "atomic", "new file, synced": "append",
    "truncate, synced": "rewrite", "in place, synced": "append",
}
LEGEND = """ok     not seen empty or old-and-broken in the measured window
EMPTY  the file was found with length 0 after a cut
late   nothing breaks, but the change reaches the disk only after 30 to 90 s
brief  empty only between the truncate and the end of the sync (milliseconds)
torn?  an overwrite of more than one 4 KiB page can be half new"""


@dataclasses.dataclass
class FileUse:
    path: str
    pattern: str
    payload: int                # bytes the program wrote to it


def classify(ops, initial_inodes):
    """One FileUse per file the operations changed."""
    initial = set(initial_inodes.values())
    seen = {}                   # inode -> facts
    for op in ops:
        if op.ino < 0 and op.kind not in ("fsync",):
            continue
        fact = seen.setdefault(op.ino, {
            "path": op.path, "created": False, "truncated": False,
            "over": False, "payload": 0, "dirty": False, "written": False})
        if op.kind == "creat":
            fact["created"] = op.ino not in initial
        elif op.kind == "truncate" and op.size == 0:
            fact["truncated"] = True
            fact["dirty"] = True
        elif op.kind == "write":
            fact["payload"] += len(op.data)
            fact["dirty"] = fact["written"] = True
        elif op.kind == "fsync":
            fact["dirty"] = False
        elif op.kind == "rename":
            fact["path"] = op.dest
            fact["over"] = fact["over"] or op.replaces
    if any(op.kind == "sync" for op in ops):
        for fact in seen.values():
            fact["dirty"] = False
    uses = []
    for fact in seen.values():
        if not (fact["written"] or fact["truncated"]):
            continue
        synced = not fact["dirty"]
        if fact["created"] and fact["over"]:
            pattern = "atomic save" if synced else "rename, no sync"
        elif fact["created"]:
            pattern = "new file, synced" if synced else "new file, no sync"
        elif fact["truncated"]:
            pattern = "truncate, synced" if synced else "truncate, no sync"
        else:
            pattern = "in place, synced" if synced else "in place, no sync"
        uses.append(FileUse(fact["path"], pattern, fact["payload"]))
    return sorted(uses, key=lambda use: use.path)


def report(uses):
    lines = [f"{'file':28} {'pattern':18} " + " ".join(f"{fs:>11}" for fs in FILESYSTEMS)]
    for use in uses:
        lines.append(f"{use.path[-28:]:28} {use.pattern:18} "
                     + " ".join(f"{cell:>11}" for cell in LOSS[use.pattern]))
    lines.append("")
    lines.append(f"{'bytes on disk per update':47} " + " ".join(
        f"{fs:>11}" for fs in ("ext4", "", "xfs", "btrfs", "f2fs")))
    for use in uses:
        cost = COST[COST_STYLE.get(use.pattern, "lazy")]
        cells = (cost[0], "", cost[1], cost[2], cost[3])
        lines.append(f"{use.path[-28:]:28} {use.payload:8} written   "
                     + " ".join(f"{cell:>11}" for cell in cells))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("-w", "--watch", required=True, help="data directory")
    parser.add_argument("-t", "--timeout", type=float, default=60)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    watch = os.path.realpath(args.watch)
    initial_files, _dirs = powercut.snapshot(watch)
    lines = powercut.record(command, watch, args.timeout)
    ops, initial_inodes, warnings = powercut.build_ops(
        crashlint.parse(lines), watch, initial_files, watch)
    for warning in sorted(set(warnings)):
        print(f"warning: {warning}")
    print(report(classify(ops, initial_inodes)))
    print()
    print(LEGEND)
    return 0


if __name__ == "__main__":
    sys.exit(main())
