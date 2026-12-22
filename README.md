# crashlint

Record one run of a program with `strace` and replay it as if power had
failed after every write, or as a backup tool would see the folder while
the program runs. A checker command of your choice runs in every state.

![Power-cut replay: record one run under strace, cut after every write, rebuild each disk state, run the checker, list the rejected states. Example: json.dump to open(path, "w") gives 4 states, 1 rejected: the config file comes back empty](docs/replay-flow.svg)

It is a spike, a few days old. It reproduces known faults quickly; it has
not yet found one first. Read the limits before you trust a "0 rejected".

Write-up with all 39 runs and the write costs in flash:
[One strace, every power cut](https://asknau.com/en/tech-blog/2026/12/12/power-cut-replay/).

Needs Linux, strace and Python 3 (standard library only).

    python3 powercut.py  -w DIR -c 'CHECK' -- command [args]   # power cut after every write
    python3 backupcut.py -w DIR -c 'CHECK' -- command [args]   # live backup of DIR
    python3 crashlint.py -w DIR -- command [args]              # quick lint, no replay
    python3 -m unittest                                        # 26 tests

`DIR` is the data folder as it is before the run. `CHECK` is a shell command
run inside a copy of each state; exit status 0 means the state is fine.
Example:

    mkdir d && sqlite3 d/db 'create table t(a)'
    python3 powercut.py -w d -c 'sqlite3 db "pragma integrity_check" | grep -qx ok' \
        -- sqlite3 d/db 'insert into t values (1)'

## powercut.py
Turns the trace into operations on files and builds, for every point where
power could fail, the folder states a file system may leave.

- Model `ext4`: directory operations and truncates reach the disk in order;
  unsynced data may be missing; a rename over an existing file forces the
  data out first (the default `auto_da_alloc`); fsync of any file commits
  all earlier directory operations.
- Model `strict`: only synced data is safe; any one or two unsynced
  operations may be missing (`-k`).
- Torn writes: a write is cut into 4 KiB pieces and power may fail between
  them (`-T`, 0 switches it off).
- Model `kill` (opt-in: `-M kill`, or `-M ext4,strict,kill`): the process is
  killed and the kernel lives. Nothing unsynced is lost, but the run stops
  after any write, and a large write may stop between two 4 KiB pieces.
  This is the container restart and the out-of-memory kill.

If the checker rejects the final state without any power cut, the tool
stops: then the model cannot rebuild what the program did, or the checker
is wrong.

Results of 2026-12 (rejected / distinct states) are in
`POWERCUT-RESULTS*.txt`; the scripts that produced them are
`powercut_survey*.sh`. Short version: everything on SQLite passed every
state; everything that saves a file by writing over it failed.

## backupcut.py
The same trace, no power cut: every write is visible at once, but a backup
reads the files one after another.

- Model `snapshot`: all files at the same moment (LVM, ZFS, btrfs snapshot).
- Model `copy`: files in name order; those before a split point are read at
  one moment, the rest at a later one (rsync, restic, tar, a sync client).
  The number of states is quadratic in the length of the trace; `-m N`
  thins the read moments out to N.

First results: SQLite in WAL mode with a checkpoint 54 of 340 copy states
corrupt, SQLite with a rollback journal and a large update 26 of 136,
`git commit` 93 of 548, DuckDB 0 of 29. Snapshots were fine in every run.
All of these are documented behaviour of those programs.

## crashlint.py
A lint over one trace, without building states. It names the pattern:

| Finding | Meaning |
|---|---|
| TRUNCATE-REWRITE | existing file truncated and rewritten in place |
| RENAME-UNSYNCED | temporary file renamed over the target before its data was synced |
| OVERWRITE-INPLACE | existing file overwritten in place without truncate |
| NEW-UNSYNCED | new file written and never synced |
| DIR-UNSYNCED | data synced, directory entry not |

It does not know a program's own protection: SQLite is flagged
OVERWRITE-INPLACE although its journal makes the update safe.

## vmcut.py and vmwear.py
Measurements in QEMU/KVM with the host's kernel image and busybox, to check
the models and to put numbers on the cost.

`vmcut.py WORKDIR --fs ext4|xfs|btrfs|f2fs|vfat` writes one pattern without
fsync, kills QEMU some seconds later and mounts the image again. Kernel
6.18, five runs per cell, cut 10, 20, 35, 50, 70 s after the write:

| File system, options | Rename over old file | New file |
|---|---|---|
| ext4 defaults | new at every cut | empty to 35 s |
| ext4 `noauto_da_alloc` | empty to 35 s | empty to 35 s |
| xfs | old to 20 s, empty at 35 and 50 s | missing, then empty at 35 and 50 s |
| btrfs defaults | old to 20 s, then new | missing, then empty at 35 and 50 s |
| btrfs `flushoncommit` | old to 20 s, then new | never empty |
| f2fs | old to 50 s | missing to 50 s, never empty |

`vmwear.py WORKDIR --fs ...` counts the bytes that reach the disk for 200
updates of 100 bytes (`vmwear.out`, one run per cell). Bytes per update:

| Style | ext4 | xfs | btrfs | f2fs | FAT |
|---|---|---|---|---|---|
| append, no sync | 266 | 113 | 963 | 205 | 108 |
| append and sync | 16,712 | 5,222 | 74,588 | 7,639 | 1,167 |
| rewrite and sync | 28,815 | 6,144 | 70,492 | 4,157 | 2,048 |
| temporary file, sync, rename, sync folder | 65,823 | 9,229 | 219,423 | 28,774 | 3,587 |

`budget.py` is a first attempt to print both for the files of one trace:
what the save pattern risks and what it costs on a given file system.

## findings/
`duckdb_torn_checkpoint.py` reproduces, without tracing, the state the
replay found in DuckDB: a database that does not open after a half-written
checkpoint block. This is DuckDB issue 27837, found and reported by someone
else; a fix is open as pull request 29393. The script only shows that the
state is reachable from one plain insert (outputs for 1.3.2 and 2.0.1).

## Limits
- One trace covers one run. A path the program did not take is not tested.
- The models are simplifications. Not modelled: mmap, `copy_file_range`,
  `sendfile`, `io_uring`, writes torn inside a 4 KiB piece, a drive's own
  cache. A real device can do worse.
- `vmcut.py` kills a virtual machine. That is not a power cut on flash.
- The checker decides what "broken" means. A strict checker gives false
  alarms (it happened twice while building this).
- The number of states grows fast: `git commit` gives about 1,900 in the
  strict model, and `backupcut.py` is quadratic in the length of the trace.

## Related work
ALICE (Pillai et al., OSDI 2014) is the original of this idea. LazyFS is a
FUSE file system that drops or tears unsynced writes on command.
CrashMonkey tests file systems themselves.

## Licence
MIT. Written with AI assistance (Claude); measured and checked by the author.
