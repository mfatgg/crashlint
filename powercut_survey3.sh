#!/bin/sh
# Third replay round: state writers of embedded Linux devices. Runs inside
# the lab container:
#   docker run --rm --network none -v "$PWD":/src:ro --tmpfs /w:exec crashlab \
#       /src/powercut_survey3.sh /w
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$1
n=0
run() {  # name, setup, checker, command...
    name=$1; setup=$2; check=$3; shift 3
    n=$((n + 1)); d="$WORK/pe$n"; rm -rf "$d"; mkdir -p "$d"
    (cd "$d" && sh -c "$setup") >/dev/null 2>&1
    echo "## $name"
    timeout 900 python3 "$HERE/powercut.py" -w "$d" -c "$check" -- "$@" 2>&1
    echo
}
SLOT='{ [ "$v" = A ] || [ "$v" = B ]; }'
run "U-Boot environment, one copy (fw_setenv, slot switch)" \
    "dd if=/dev/zero of=uboot.env bs=16384 count=1; echo 'uboot.env 0x0 0x4000' > cfg; echo bootslot=A > init; fw_setenv -c cfg -f init bootslot A" \
    "v=\$(fw_printenv -c cfg -n bootslot 2>/dev/null) && $SLOT" \
    fw_setenv -c cfg bootslot B
run "U-Boot environment, two copies (redundant)" \
    "dd if=/dev/zero of=env1 bs=16384 count=1; cp env1 env2; printf 'env1 0x0 0x4000\nenv2 0x0 0x4000\n' > cfg; echo bootslot=A > init; fw_setenv -c cfg -f init bootslot A; fw_setenv -c cfg bootslot A" \
    "v=\$(fw_printenv -c cfg -n bootslot 2>/dev/null) && $SLOT" \
    fw_setenv -c cfg bootslot B
BIG='echo x=0 > init'            # -f cuts long lines, so "big" is set below
BIGOLD='fw_setenv -c cfg big $(printf "%06000d" 0)'
BIGOK="fw_printenv -c cfg -n big 2>/dev/null | grep -Eqx '0{6000}|0{5999}1'"
BIGSET='fw_setenv -c cfg big $(printf "%05999d1" 0)'
run "U-Boot environment, one copy, change on the second 4 KiB page" \
    "dd if=/dev/zero of=uboot.env bs=16384 count=1; echo 'uboot.env 0x0 0x4000' > cfg; $BIG; fw_setenv -c cfg -f init x 1; $BIGOLD" \
    "$BIGOK" sh -c "$BIGSET"
run "U-Boot environment, two copies, change on the second 4 KiB page" \
    "dd if=/dev/zero of=env1 bs=16384 count=1; cp env1 env2; printf 'env1 0x0 0x4000\nenv2 0x0 0x4000\n' > cfg; $BIG; fw_setenv -c cfg -f init x 1; $BIGOLD; $BIGOLD" \
    "$BIGOK" sh -c "$BIGSET"
run "GRUB environment block (grub-editenv, slot switch)" \
    "grub-editenv grubenv create; grub-editenv grubenv set bootslot=A" \
    "grub-editenv grubenv list | grep -Eqx 'bootslot=[AB]'" \
    grub-editenv grubenv set bootslot=B
run "dropbearkey host key (first boot); ok = no key file, or a key that loads" "" \
    "[ ! -e key ] || dropbearkey -y -f key >/dev/null 2>&1" \
    dropbearkey -t ed25519 -f key
MCONF='printf "listener 1883 127.0.0.1\nallow_anonymous true\npersistence true\npersistence_location ./\nuser root\n" > m.conf'
MRUN='mosquitto -c m.conf >/dev/null 2>&1 & p=$!; sleep 1'
run "Mosquitto retained message, saved at shutdown; ok = broker starts and has the old or new value" \
    "$MCONF; $MRUN; mosquitto_pub -r -t a -m 1; sleep 0.3; kill \$p; wait" \
    "$MCONF; $MRUN; v=\$(mosquitto_sub -t a -C 1 -W 2); kill \$p; wait; [ \"\$v\" = 1 ] || [ \"\$v\" = 2 ]" \
    sh -c "$MRUN; mosquitto_pub -r -t a -m 2; sleep 0.3; kill \$p; wait"
NRUN='node-red -u ./nr -p 1880 >/dev/null 2>&1 & p=$!; i=0; until curl -s -o /dev/null http://127.0.0.1:1880/flows || [ $i -gt 60 ]; do sleep 0.5; i=$((i+1)); done'
FLOW='curl -s -o /dev/null -X POST -H "Content-Type: application/json" http://127.0.0.1:1880/flows -d'
run "Node-RED deploy (flows file); ok = flows file parses and holds the old or new flow" \
    "$NRUN; $FLOW '[{\"id\":\"t1\",\"type\":\"tab\",\"label\":\"old\"}]'; sleep 1; kill \$p; wait" \
    "node -e \"const f=JSON.parse(require('fs').readFileSync('nr/flows.json')); if(!f.some(n=>n.label==='old'||n.label==='new')) process.exit(1)\"" \
    sh -c "$NRUN; $FLOW '[{\"id\":\"t1\",\"type\":\"tab\",\"label\":\"new\"}]'; sleep 1; kill \$p; wait"
