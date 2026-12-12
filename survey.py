#!/usr/bin/env python3
"""Run crashlint on common tools that save state, one fresh directory each.

Usage: survey.py WORKDIR
Each case is (name, setup shell lines, command). Setup runs untraced in the
case directory; the command runs under crashlint with that directory watched.
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

PY_NAIVE = "import json; json.dump({'a': 2}, open('conf.json', 'w'))"
PY_ATOMIC = (
    "import json, os\n"
    "f = open('conf.json.tmp', 'w'); json.dump({'a': 2}, f); f.flush()\n"
    "os.fsync(f.fileno()); f.close(); os.replace('conf.json.tmp', 'conf.json')\n"
    "d = os.open('.', os.O_RDONLY); os.fsync(d); os.close(d)\n")
NODE_NAIVE = "require('fs').writeFileSync('conf.json', JSON.stringify({a: 2}))"

CASES = [
    ("control: Python json.dump to open(path,'w')", "echo '{}' > conf.json",
     ["python3", "-c", PY_NAIVE]),
    ("control: Python tmp + fsync + replace + dir fsync", "echo '{}' > conf.json",
     ["python3", "-c", PY_ATOMIC]),
    ("control: Node fs.writeFileSync", "echo '{}' > conf.json",
     ["node", "-e", NODE_NAIVE]),
    ("shell redirect: jq . in > conf.json", "echo '{}' > in; echo '{}' > conf.json",
     ["sh", "-c", "jq . in > conf.json"]),
    ("sed -i", "echo a=1 > conf", ["sed", "-i", "s/1/2/", "conf"]),
    ("cp new over old", "echo 1 > new; echo 0 > conf", ["cp", "new", "conf"]),
    ("rsync new over old", "echo 12345 > new; echo 0 > conf", ["rsync", "new", "conf"]),
    ("tar xf (unpack over existing files)",
     "mkdir src; echo 1 > src/a; tar cf a.tar src; echo 0 > src/a",
     ["tar", "xf", "a.tar"]),
    ("vim -es :wq", "echo a=1 > conf",
     ["vim", "-u", "NONE", "-es", "-c", "s/1/2/", "-c", "wq", "conf"]),
    ("git config --file", "printf '[a]\\n\\tb = 1\\n' > gitconf",
     ["git", "config", "--file", "gitconf", "a.b", "2"]),
    ("git commit (default core.fsync)",
     "git init -q . && git config user.email a@b.c && git config user.name n"
     " && echo 1 > f && git add f",
     ["git", "commit", "-q", "-m", "x"]),
    ("sqlite3 insert (rollback journal)",
     "sqlite3 db 'create table t(a)'", ["sqlite3", "db", "insert into t values(1)"]),
    ("sqlite3 insert (WAL)",
     "sqlite3 db 'pragma journal_mode=wal; create table t(a)' >/dev/null",
     ["sqlite3", "db", "insert into t values(1)"]),
    ("ssh-keygen new host key", "",
     ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "ssh_host_ed25519_key"]),
    ("openssl genpkey -out", "",
     ["openssl", "genpkey", "-algorithm", "ed25519", "-out", "key.pem"]),
    ("dd of=firmware.bin (download stand-in, no conv=fsync)", "",
     ["dd", "if=/dev/zero", "of=firmware.bin", "bs=4k", "count=25", "status=none"]),
    ("dd of=firmware.bin conv=fsync", "",
     ["dd", "if=/dev/zero", "of=firmware.bin", "bs=4k", "count=25", "status=none",
      "conv=fsync"]),
    ("nano-style editor: ed", "echo a=1 > conf",
     ["sh", "-c", "printf 's/1/2/\\nw\\nq\\n' | ed -s conf"]),
    ("Python configparser write", "printf '[a]\\nb = 1\\n' > conf.ini",
     ["python3", "-c", "import configparser as c; p=c.ConfigParser(); p.read('conf.ini');"
      " p['a']['b']='2'; p.write(open('conf.ini','w'))"]),
    ("Python sqlite3 commit", "sqlite3 db 'create table t(a)'",
     ["python3", "-c", "import sqlite3 as s; c=s.connect('db');"
      " c.execute('insert into t values(1)'); c.commit()"]),
    ("Python shelve", "",
     ["python3", "-c", "import shelve; d=shelve.open('state'); d['a']=1; d.close()"]),
    ("Python pathlib write_text", "echo old > conf",
     ["python3", "-c", "import pathlib; pathlib.Path('conf').write_text('new')"]),
    ("logrotate state file",
     "echo x > app.log; printf '%s/app.log {\\n size 1\\n rotate 2\\n}\\n' \"$PWD\" > lr.conf;"
     " echo 'logrotate state -- version 2' > state",
     ["/usr/sbin/logrotate", "-s", "state", "lr.conf"]),
    ("alsactl store -f", "echo old > asound.state",
     ["/usr/sbin/alsactl", "store", "-f", "asound.state"]),
    ("systemd-machine-id-setup --root", "mkdir -p root/etc",
     ["systemd-machine-id-setup", "--root=root"]),
]


def main():
    work = os.path.abspath(sys.argv[1])
    for index, (name, setup, command) in enumerate(CASES):
        case_dir = os.path.join(work, f"case{index:02d}")
        shutil.rmtree(case_dir, ignore_errors=True)
        os.makedirs(case_dir)
        if setup:
            subprocess.run(setup, shell=True, cwd=case_dir, check=True,
                           stdin=subprocess.DEVNULL)
        print(f"## {name}")
        sys.stdout.flush()
        subprocess.run([sys.executable, os.path.join(HERE, "crashlint.py"),
                        "-w", case_dir, "-t", "40", "--", *command], cwd=case_dir, check=False)
        print()


if __name__ == "__main__":
    main()
