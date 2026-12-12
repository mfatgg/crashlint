#!/usr/bin/env python3
"""DuckDB: a half-written checkpoint block makes the database unopenable.

Builds the state by hand, without tracing:
  A  database with one empty table, cleanly closed
  C  A plus a committed insert that is only in the write-ahead log
     (the writer is killed before the checkpoint)
  B  the same database after a normal close (checkpoint done)
  T  C with the first 4 KiB of the first storage block taken from B:
     what a power cut leaves if it comes while the checkpoint rewrites
     that 256 KiB block.
Then it opens C and T. Run in an empty directory: python3 THIS.py
"""
import os
import shutil
import signal
import sys

import duckdb

BLOCK0 = 3 * 4096               # three 4 KiB headers come first
PAGE = 4096

print("DuckDB", duckdb.__version__)
con = duckdb.connect("a.db")
con.execute("create table t(a integer)")
con.close()

shutil.copy("a.db", "c.db")
pid = os.fork()
if pid == 0:
    con = duckdb.connect("c.db")
    con.execute("insert into t values (1)")     # committed, in c.db.wal
    os.kill(os.getpid(), signal.SIGKILL)
os.waitpid(pid, 0)
print("C: wal present:", os.path.exists("c.db.wal"))

shutil.copy("c.db", "b.db")
shutil.copy("c.db.wal", "b.db.wal")
con = duckdb.connect("b.db")                    # replays the log, checkpoints
con.close()

shutil.copy("c.db", "t.db")
shutil.copy("c.db.wal", "t.db.wal")
with open("b.db", "rb") as done, open("t.db", "r+b") as torn:
    done.seek(BLOCK0)
    torn.seek(BLOCK0)
    torn.write(done.read(PAGE))

for name in ("c.db", "t.db"):
    shutil.copy(name, "open-" + name)
    shutil.copy(name + ".wal", "open-" + name + ".wal")
    try:
        con = duckdb.connect("open-" + name)
        rows = con.execute("select count(*) from t").fetchone()[0]
        con.close()
        print(f"{name}: opens, {rows} row(s)")
    except duckdb.Error as exc:
        print(f"{name}: {str(exc).splitlines()[0][:150]}")
sys.exit(0)
