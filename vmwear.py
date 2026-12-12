#!/usr/bin/env python3
"""vmwear: how many bytes reach the disk for 200 small updates of one file.

Uses the vmcut guest. For each file system and update style it prints the
bytes the virtual disk received, per update and as a factor of the 100
payload bytes. This is the file-system part of write amplification; the
flash translation layer of a real eMMC adds its own factor on top.

Usage: vmwear.py WORKDIR [--kernel /boot/vmlinuz-...]
"""
import argparse
import os
import subprocess
import sys

import vmcut

STYLES = ("appendlazy", "append", "rewrite", "atomic")
PAYLOAD = 100               # bytes per update, as written by the guest
UPDATES = 200


def measure(kernel, work, fs, style, mkfs_image):
    initramfs = vmcut.build_initramfs(
        work, vmcut.module_files(vmcut.MODULE[fs]) if fs in vmcut.MODULE else [])
    disk = os.path.join(work, "wear.img")
    with open(disk, "wb") as handle:
        handle.truncate(vmcut.IMAGE_MB[fs] * 1024 * 1024)
    force = {"ext4": ["-q", "-F"], "vfat": []}.get(fs, ["-q", "-f"])
    mkfs = [f"mkfs.{fs}", *force]
    if vmcut.shutil.which(mkfs[0]):
        mkfs.append(disk)
    else:
        mkfs = ["docker", "run", "--rm", "-v", f"{work}:/w", mkfs_image,
                *mkfs, "/w/wear.img"]
    subprocess.run(mkfs, check=True, stdout=subprocess.DEVNULL)
    lines = vmcut.boot(kernel, initramfs, disk, "wear", pattern=style,
                       filesystem=fs)
    for line in lines:
        if line.startswith("VM_WEAR "):
            return int(line.split()[1]) * 512
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("work")
    parser.add_argument("--kernel", default=f"/boot/vmlinuz-{os.uname().release}")
    parser.add_argument("--mkfs-image", default="crashlab")
    args = parser.parse_args(argv)
    work = os.path.abspath(args.work)
    os.makedirs(work, exist_ok=True)
    print(f"{'fs':6} {'style':11} {'bytes/update':>12} {'factor':>7}")
    for fs in ("ext4", "xfs", "btrfs", "f2fs", "vfat"):
        for style in STYLES:
            total = measure(args.kernel, work, fs, style, args.mkfs_image)
            if total is None:
                print(f"{fs:6} {style:11} failed")
                continue
            per = total / UPDATES
            print(f"{fs:6} {style:11} {per:12.0f} {per / PAYLOAD:7.0f}")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
