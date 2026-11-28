#!/bin/bash
set -Eeuo pipefail
if [[ ${1:-} != --inside-private-namespace ]]; then
    exec unshare --mount --propagation private bash "$0" --inside-private-namespace "$@"
fi
shift
repo=$1 cloud=$2
# EC2 setup scans /dev for a boot disk. Hide the worker's actual devices in
# this private namespace and expose an intentionally unusable synthetic node.
mount -t tmpfs -o mode=755 tmpfs /dev
for spec in "null 1 3" "zero 1 5" "random 1 8" "urandom 1 9" "tty 5 0"; do
    set -- $spec
    mknod -m 0666 "/dev/$1" c "$2" "$3"
done
mkdir -p /dev/pts /dev/shm
mount -t devpts -o newinstance,ptmxmode=0666 devpts /dev/pts
ln -s pts/ptmx /dev/ptmx
ln -s /proc/self/fd /dev/fd
ln -s /proc/self/fd/0 /dev/stdin
ln -s /proc/self/fd/1 /dev/stdout
ln -s /proc/self/fd/2 /dev/stderr
mknod -m 0600 /dev/sda b 0 0
if dd if=/dev/sda of=/dev/null bs=1 count=1 status=none 2>/dev/null; then
    echo 'Synthetic disk unexpectedly readable' >&2
    exit 1
fi
for path in proc sys dev; do mount --bind --make-rslave "/$path" "$cloud/$path"; done
"$repo/bin/purge-pkgs" "$cloud"
tklpatch-apply "$cloud" "$repo/patches/headless"
tklpatch-apply "$cloud" "$repo/patches/cloud"
tklpatch-apply "$cloud" "$repo/patches/ec2"
for path in dev sys proc; do umount "$cloud/$path"; done
