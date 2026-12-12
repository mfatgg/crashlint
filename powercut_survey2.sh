#!/bin/sh
# Second replay round: config and key writers installed on the author's
# laptop (2026-12-11). Usage: powercut_survey2.sh WORKDIR
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$1
n=0
run() {  # name, setup, checker, command...
    name=$1; setup=$2; check=$3; shift 3
    n=$((n + 1)); d="$WORK/pd$n"; rm -rf "$d"; mkdir -p "$d"
    (cd "$d" && sh -c "$setup") >/dev/null 2>&1
    echo "## $name"
    timeout 300 python3 "$HERE/powercut.py" -w "$d" -c "$check" -- "$@" 2>&1
    echo
}
run "git config --file; ok = git can list the file and a is 1 or 2" "git config --file conf x.a 1" \
    'v=$(git config --file conf x.a) && { [ "$v" = 1 ] || [ "$v" = 2 ]; }' \
    git config --file conf x.a 2
run "npm config set (userconfig); ok = fund=true or fund=false in the file" "echo fund=true > npmrc" \
    "grep -Eqx 'fund=(true|false)' npmrc" \
    sh -c 'HOME=$PWD npm config set fund=false --userconfig "$PWD/npmrc"'
run "pip config set; ok = timeout 10 or 60 in the file" \
    "mkdir -p .config/pip; printf '[global]\ntimeout = 10\n' > .config/pip/pip.conf" \
    "grep -Eq '^timeout = (10|60)$' .config/pip/pip.conf" \
    sh -c 'HOME=$PWD XDG_CONFIG_HOME=$PWD/.config pip3 config --user set global.timeout 60'
run "gdbmtool store; ok = database opens and a is 1 or 2" "gdbmtool --newdb db store a 1" \
    'v=$(gdbmtool --read-only db fetch a) && { [ "$v" = 1 ] || [ "$v" = 2 ]; }' \
    gdbmtool db store a 2
run "zip update of an archive; ok = archive tests clean" "echo 1 > f; zip -q a.zip f; echo 22 > f" \
    "unzip -tqq a.zip" zip -q a.zip f
run "ssh-keygen -R (known_hosts edit); ok = the other host is still listed" \
    "ssh-keygen -q -t ed25519 -N '' -f k; p=\$(cut -d' ' -f1,2 k.pub); printf 'host1 %s\nhost2 %s\n' \"\$p\" \"\$p\" > known_hosts; rm k k.pub" \
    "grep -q '^host2 ' known_hosts" ssh-keygen -q -R host1 -f known_hosts
run "openssl genpkey -out; ok = no key file, or a key that loads" "" \
    "[ ! -e key.pem ] || openssl pkey -in key.pem -noout" \
    openssl genpkey -quiet -algorithm ed25519 -out key.pem
run "shell idiom: jq > tmp && mv tmp file; ok = file parses" "echo '{\"a\":1}' > conf.json" \
    "jq -e . conf.json >/dev/null" sh -c "jq '.a=2' conf.json > tmp && mv tmp conf.json"
