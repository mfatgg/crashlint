#!/bin/sh
# Run powercut on a few real tools. Usage: powercut_survey.sh WORKDIR
# Each case: fresh directory, setup, traced command, checker.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$1
n=0
run() {  # name, setup, checker, command...
    name=$1; setup=$2; check=$3; shift 3
    n=$((n + 1)); d="$WORK/pc$n"; rm -rf "$d"; mkdir -p "$d"
    (cd "$d" && sh -c "$setup") >/dev/null 2>&1
    echo "## $name"
    python3 "$HERE/powercut.py" -w "$d" -c "$check" -- "$@" 2>&1
    echo
}
OLDNEW='c=$(cat conf) && { [ "$c" = "a=1" ] || [ "$c" = "a=2" ]; }'
run "control: Python json.dump to open(path,'w')" "echo '{\"a\": 1}' > conf.json" \
    "python3 -c \"import json; json.load(open('conf.json'))\"" \
    python3 -c "import json; json.dump({'a': 2}, open('conf.json', 'w'))"
run "control: Python tmp + fsync + replace + dir fsync" "echo '{\"a\": 1}' > conf.json" \
    "python3 -c \"import json; json.load(open('conf.json'))\"" \
    python3 -c "import json, os
f = open('conf.json.tmp', 'w'); json.dump({'a': 2}, f); f.flush()
os.fsync(f.fileno()); f.close(); os.replace('conf.json.tmp', 'conf.json')
d = os.open('.', os.O_RDONLY); os.fsync(d); os.close(d)"
run "sed -i (config edit in a script)" "echo a=1 > conf" "$OLDNEW" sed -i s/1/2/ conf
run "vim :wq" "echo a=1 > conf" "$OLDNEW" vim -u NONE -es -c s/1/2/ -c wq conf
run "sqlite3 insert, rollback journal" "sqlite3 db 'create table t(a)'" \
    "sqlite3 db 'pragma integrity_check' | grep -qx ok" sqlite3 db "insert into t values(1)"
run "sqlite3 insert, WAL" "sqlite3 db 'pragma journal_mode=wal; create table t(a)'" \
    "sqlite3 db 'pragma integrity_check' | grep -qx ok" sqlite3 db "insert into t values(1)"
run "git commit" \
    "git init -q . && git config user.email a@b.c && git config user.name n && echo 0 > f && git add f && git commit -q -m first && echo 1 > f && git add f" \
    "git fsck --strict >/dev/null 2>&1 && git log -1 >/dev/null 2>&1" git commit -q -m second
run "ssh-keygen host key (first boot); ok = no key file, or a key that loads" "" \
    "[ ! -e k ] || { chmod 600 k; ssh-keygen -y -f k; }" ssh-keygen -q -t ed25519 -N "" -f k
run "systemd-machine-id-setup; ok = no or empty file (systemd then starts as first boot), or 32 hex digits" "mkdir -p root/etc" \
    "[ ! -s root/etc/machine-id ] || grep -Eqx '[0-9a-f]{32}' root/etc/machine-id" \
    systemd-machine-id-setup --root=root
run "logrotate state file; ok = logrotate accepts its state" \
    "echo x > app.log; printf '%s/app.log {\n size 1\n rotate 2\n}\n' \"\$PWD\" > lr.conf; chmod 600 lr.conf; /usr/sbin/logrotate -s state lr.conf; echo y > app.log" \
    "[ ! -e state ] || /usr/sbin/logrotate -d -s state /dev/null 2>&1 | grep -qv 'bad '" \
    /usr/sbin/logrotate -s state lr.conf
run "alsactl store; ok = old state or a file ending in a closing brace" "printf 'state.x {\n}\n' > asound.state" \
    "tail -c 2 asound.state | grep -q '}'" /usr/sbin/alsactl store -f asound.state
run "duckdb insert" "duckdb db 'create table t(a integer)'" \
    "duckdb db 'select count(*) from t' >/dev/null 2>&1" duckdb db "insert into t values (1)"
run "Python dbm.dumb store" "python3 -c \"import dbm.dumb as d; x=d.open('s','c'); x[b'a']=b'1'; x.close()\"" \
    "python3 -c \"import dbm.dumb as d; x=d.open('s','r'); assert x[b'a'] in (b'1', b'2'); [x[k] for k in x.keys()]\"" \
    python3 -c "import dbm.dumb as d; x=d.open('s','c'); x[b'a']=b'2'; x[b'b']=b'3'; x.close()"
run "Python shelve (default backend)" "python3 -c \"import shelve; x=shelve.open('s'); x['a']=1; x.close()\"" \
    "python3 -c \"import shelve; x=shelve.open('s','r'); assert x['a'] in (1, 2); list(x.items())\"" \
    python3 -c "import shelve; x=shelve.open('s'); x['a']=2; x['b']=3; x.close()"
run "Python pickle.dump to open(path,'wb')" "python3 -c \"import pickle; pickle.dump({'a':1}, open('state.pkl','wb'))\"" \
    "python3 -c \"import pickle; pickle.load(open('state.pkl','rb'))\"" \
    python3 -c "import pickle; pickle.dump({'a': 2}, open('state.pkl', 'wb'))"
run "Node fs.writeFileSync JSON" "echo '{\"a\":1}' > conf.json" \
    "node -e \"JSON.parse(require('fs').readFileSync('conf.json'))\"" \
    node -e "require('fs').writeFileSync('conf.json', JSON.stringify({a: 2}))"
