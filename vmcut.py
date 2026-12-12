#!/usr/bin/env python3
"""vmcut: check powercut's ext4 model against a real ext4 in a virtual machine.

Boots the host's kernel in QEMU with a busybox initramfs and an ext4 disk
image, runs one write pattern, waits a set time and kills QEMU (the power
cut). A second boot mounts the image (journal replay) and prints what is
there.

Everything the guest handed to its disk before the kill survives; what was
still in the guest's page cache is lost. That is the behaviour of a disk
without a lying write cache.

Usage: vmcut.py WORKDIR [--kernel /boot/vmlinuz-...] [--fs ext4|xfs|btrfs|f2fs|vfat]
"""
import argparse
import itertools
import os
import shutil
import subprocess
import sys
import time

INIT = r"""#!/bin/busybox sh
/bin/busybox mkdir -p /proc /sys /dev /mnt /bin
/bin/busybox --install -s /bin
mount -t proc proc /proc
mount -t devtmpfs dev /dev
mount -t sysfs sys /sys
exec >/dev/ttyS0 2>&1
echo
for a in $(cat /proc/cmdline); do
    case $a in
        vm_phase=*) PHASE=${a#*=};;
        vm_opts=*) OPTS=${a#*=};;
        vm_pat=*) PAT=${a#*=};;
        vm_fs=*) FS=${a#*=};;
    esac
done
for m in /mod/*.ko; do [ -e "$m" ] && insmod "$m"; done
mount -t "$FS" -o "$OPTS" /dev/vda /mnt || echo VM_MOUNT_FAILED
cd /mnt
case $PHASE in
    setup)
        echo old-content-1234567890 > conf
        sync
        ;;
    run)
        case $PAT in
            rename) echo new-content-ABCDEFGHIJ > conf.tmp; mv conf.tmp conf;;
            trunc) echo new-content-ABCDEFGHIJ > conf;;
            newfile) echo key-material-0123456789 > key;;
        esac
        echo VM_OP_DONE
        sleep 100000
        ;;
    wear)
        # Sectors the disk receives for 200 small updates of one file.
        echo seed > log; sync
        s0=$(awk '{print $7}' /sys/block/vda/stat)
        i=0
        while [ $i -lt 200 ]; do
            line="entry-$i-0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567"
            case $PAT in
                append) echo "$line" >> log; sync log;;
                appendlazy) echo "$line" >> log;;
                atomic) echo "$line" > log.tmp; sync log.tmp; mv log.tmp log; sync .;;
                rewrite) echo "$line" > log; sync log;;
            esac
            i=$((i + 1))
        done
        sync
        s1=$(awk '{print $7}' /sys/block/vda/stat)
        echo "VM_WEAR $((s1 - s0))"
        ;;
    check)
        for f in conf conf.tmp key; do
            if [ -e $f ]; then
                echo "VM_FILE $f $(stat -c %s $f) $(tr -d '\n' < $f)"
            else
                echo "VM_FILE $f missing"
            fi
        done
        ;;
esac
cd /
umount /mnt
sync
echo VM_HALT
poweroff -f
"""

PATTERNS = ("rename", "trunc", "newfile")
OPTIONS = {
    "ext4": ("defaults", "noauto_da_alloc"),
    "xfs": ("defaults",),
    "btrfs": ("defaults", "flushoncommit"),
    "f2fs": ("defaults",),
    "vfat": ("defaults", "flush"),
}
# What to load in the guest: the file system, or for the built-in vfat its
# default character set.
MODULE = {"xfs": "xfs", "btrfs": "btrfs", "f2fs": "f2fs", "vfat": "nls_iso8859-1"}
IMAGE_MB = {"ext4": 64, "xfs": 512, "btrfs": 512, "f2fs": 512, "vfat": 64}
DELAYS = (1, 8, 40)


def module_files(filesystem):
    """Kernel module files the file system needs, in load order."""
    listing = subprocess.run(["modprobe", "--show-depends", filesystem],
                             capture_output=True, text=True, check=True)
    return [line.split()[1] for line in listing.stdout.splitlines()
            if line.startswith("insmod ")]


def build_initramfs(work, modules=()):
    root = os.path.join(work, "initramfs")
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(os.path.join(root, "bin"))
    shutil.copy(shutil.which("busybox"), os.path.join(root, "bin", "busybox"))
    with open(os.path.join(root, "init"), "w", encoding="ascii") as handle:
        handle.write(INIT)
    os.chmod(os.path.join(root, "init"), 0o755)
    image = os.path.join(work, "initramfs.cpio")
    names = [".", "bin", "bin/busybox", "init", "mod"]
    os.makedirs(os.path.join(root, "mod"))
    for number, module in enumerate(modules):
        name = f"mod/{number:02}-{os.path.basename(module)}"
        shutil.copy(module, os.path.join(root, name))
        names.append(name)
    names = "\n".join(names) + "\n"
    with open(image, "wb") as out:
        subprocess.run(["cpio", "-o", "-H", "newc", "--quiet"], cwd=root,
                       input=names.encode(), stdout=out, check=True)
    return image


def boot(kernel, initramfs, disk, phase, options="defaults", pattern="-",
         kill_after=None, filesystem="ext4"):
    """Boot once. Returns the VM_ lines printed by the guest.

    With kill_after, QEMU is killed that many seconds after VM_OP_DONE.
    """
    command = [
        "qemu-system-x86_64", "-enable-kvm", "-m", "256", "-nographic",
        "-no-reboot", "-kernel", kernel, "-initrd", initramfs,
        "-drive", f"file={disk},if=virtio,format=raw",
        "-append", f"console=ttyS0 quiet panic=-1 vm_phase={phase} "
                   f"vm_opts={options} vm_pat={pattern} vm_fs={filesystem}"]
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, errors="replace")
    lines = []
    try:
        for line in proc.stdout:
            start = line.find("VM_")        # console text may precede it
            if start < 0:
                continue
            line = line[start:].strip()
            lines.append(line)
            if line == "VM_OP_DONE" and kill_after is not None:
                time.sleep(kill_after)
                proc.kill()
                break
            if line == "VM_HALT":
                break
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    finally:
        proc.stdout.close()
        proc.wait()
    return lines


def outcome(lines, pattern):
    """Reduce the check output to one word per pattern."""
    files = {}
    for line in lines:
        parts = line.split(" ", 3)
        if parts[0] == "VM_FILE":
            files[parts[1]] = parts[2:]
    target = "key" if pattern == "newfile" else "conf"
    state = files.get(target, ["?"])
    if state[0] == "missing":
        return "missing"
    if state[0] == "0":
        return "EMPTY"
    content = state[1] if len(state) > 1 else ""
    if content.startswith("old-content"):
        return "old"
    if content.startswith(("new-content", "key-material")):
        return "new"
    return f"other({state})"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("work")
    parser.add_argument("--kernel", default=f"/boot/vmlinuz-{os.uname().release}")
    parser.add_argument("--fs", default="ext4", choices=sorted(OPTIONS),
                        help="file system (others than ext4 are loaded as "
                             "modules of the running kernel)")
    parser.add_argument("--mkfs-image", default="crashlab",
                        help="Docker image used when mkfs.<fs> is not installed")
    parser.add_argument("--delays", default=",".join(map(str, DELAYS)),
                        help="seconds between the write and the cut, comma separated")
    parser.add_argument("--patterns", default=",".join(PATTERNS))
    args = parser.parse_args(argv)
    delays = [int(d) for d in args.delays.split(",")]
    patterns = args.patterns.split(",")
    work = os.path.abspath(args.work)
    os.makedirs(work, exist_ok=True)

    fs = args.fs
    initramfs = build_initramfs(work, module_files(MODULE[fs]) if fs in MODULE else [])
    base = os.path.join(work, "base.img")
    with open(base, "wb") as handle:
        handle.truncate(IMAGE_MB[fs] * 1024 * 1024)
    force = {"ext4": ["-q", "-F"], "xfs": ["-q", "-f"], "btrfs": ["-q", "-f"],
             "f2fs": ["-q", "-f"], "vfat": []}[fs]
    mkfs = [f"mkfs.{fs}", *force]
    if shutil.which(mkfs[0]):
        mkfs.append(base)
    else:                       # tool not installed: use the lab container
        mkfs = ["docker", "run", "--rm", "-v", f"{work}:/w", args.mkfs_image,
                *mkfs, "/w/base.img"]
    subprocess.run(mkfs, check=True, stdout=subprocess.DEVNULL)
    setup = boot(args.kernel, initramfs, base, "setup", filesystem=fs)
    if "VM_HALT" not in setup or "VM_MOUNT_FAILED" in setup:
        print("setup boot failed:", setup)
        return 2

    print("pattern  mount-options    " + "  ".join(f"cut+{d}s" for d in delays))
    print(f"file system: {fs}")
    for pattern, options in itertools.product(patterns, OPTIONS[fs]):
        row = []
        for delay in delays:
            disk = os.path.join(work, "run.img")
            subprocess.run(["cp", "--sparse=always", base, disk], check=True)
            boot(args.kernel, initramfs, disk, "run", options, pattern, delay,
                 filesystem=fs)
            row.append(outcome(boot(args.kernel, initramfs, disk, "check",
                                    filesystem=fs), pattern))
        print(f"{pattern:8} {options:16} " + "  ".join(f"{r:7}" for r in row))
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
