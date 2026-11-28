#!/bin/bash
# Run only in a disposable, configured TKLDev worker. No artifact is published.
set -Eeuo pipefail

: "${GATE_WORKDIR:?set GATE_WORKDIR to a disposable directory containing .source-bundle-disposable}"
: "${GATE_FAB_PATH:?set GATE_FAB_PATH to a disposable configured Fab tree inside GATE_WORKDIR}"
: "${GATE_CORE_SOURCE:?set GATE_CORE_SOURCE to a clean, local Core Git checkout}"
repo=$(cd "$(dirname "$0")/.." && pwd -P)
work=$(realpath -e "$GATE_WORKDIR")
fab=$(realpath -e "$GATE_FAB_PATH")
core=$(realpath -e "$GATE_CORE_SOURCE")
[[ $EUID == 0 && -f $work/.source-bundle-disposable ]] || {
    echo 'Run as root in a disposable worker and create the workspace marker.' >&2; exit 1;
}
case "$fab/" in "$work/"*) ;; *) echo 'Fab tree must be inside the disposable workspace.' >&2; exit 1 ;; esac
[[ $work =~ ^/[a-zA-Z0-9/._-]+$ ]] || { echo 'Workspace path must use simple ASCII path characters.' >&2; exit 1; }
for command in git make python3 xorriso unsquashfs tklpatch-extract-iso tklpatch-apply deck findmnt mountpoint unshare; do
    command -v "$command" >/dev/null || { echo "Missing required tool: $command" >&2; exit 1; }
done
[[ -f $fab/common/tools/bundle-app-source.py && -f $fab/common/mk/turnkey.mk ]] || {
    echo 'Install the candidate common helper and hook in the disposable Fab tree.' >&2; exit 1;
}
[[ -z $(git -C "$core" status --porcelain --untracked-files=all) ]] || {
    echo 'Core source must be clean, including untracked files.' >&2; exit 1;
}
head=$(git -C "$core" rev-parse --verify 'HEAD^{commit}')
run=$(mktemp -d "$work/source-bundle.XXXXXXXX")
bt=$run/buildtasks
mkdir -p "$run/products" "$run/profiles" "$run/isos" "$run/bin"
git clone --quiet --no-hardlinks --no-local "$repo" "$bt"
# Use the exact controllers under test; the disposable release stubs prevent
# signing and publication while leaving controller and GNU make paths real.
cp "$repo/bt-iso" "$bt/"
mkdir -p "$bt/config" "$bt/bin"
printf 'BT_PRODUCTS=%q\nBT_PROFILES=%q\nBT_ISOS=%q\n' \
    "$run/products" "$run/profiles" "$run/isos" >"$bt/config/common.cfg"
printf '#!/bin/sh\nexit 0\n' >"$bt/bin/iso-release"
cp "$bt/bin/iso-release" "$run/bin/tkldev-setup"
chmod 0755 "$bt/bin/iso-release" "$run/bin/tkldev-setup"
export PATH="$run/bin:$PATH" FAB_PATH="$fab" TERM=xterm BT_DEBUG=1
export RELEASE=${RELEASE:-debian/trixie} FAB_ARCH=${FAB_ARCH:-$(dpkg --print-architecture)}
unset SOURCE_BUNDLE_PREPARED APP_SOURCE_PATHS
product=$run/products/core
cleanup_mounts() {
    # Refuse to delete any tree while a deck or nested mount remains.
    findmnt -rn --raw -o TARGET >"$run/mounts.current" || return 1
    if awk -v p="$product" '$0 == p || index($0,p "/") == 1 {found=1} END {exit !found}' "$run/mounts.current" &&
       [[ -d $product/build/root.sandbox ]]; then
        deck -D "$product/build/root.sandbox" || { echo "Cannot detach deck; preserve $run" >&2; return 1; }
    fi
    findmnt -rn --raw -o TARGET >"$run/mounts.current" || return 1
    if awk -v p="$run" '$0 == p || index($0,p "/") == 1 {found=1} END {exit !found}' "$run/mounts.current"; then
        echo "A mount remains under $run; preserve $run" >&2
        return 1
    fi
}
on_exit() {
    local status=$?
    trap - EXIT
    cleanup_mounts || status=1
    exit "$status"
}
trap on_exit EXIT
printf 'evidence=%s\nhead=%s\n' "$run" "$head"
sha256sum "$repo/bt-iso" "$repo/tests/source-bundle-build-paths.sh" \
    "$repo/tests/source-bundle-verify.py" "$repo/tests/source-bundle-cloud-convert.sh" "$fab/common/mk/turnkey.mk" \
    "$fab/common/tools/bundle-app-source.py" >"$run/implementation.sha256"

for mode in clean dirty export; do
    cleanup_mounts
    rm -rf -- "$product"
    git clone --quiet --no-hardlinks --no-local "$core" "$product"
    git -C "$product" checkout --quiet --detach "$head"
    paths=$run/$mode.paths
    git -C "$product" ls-files -z >"$paths"
    if [[ $mode == dirty ]]; then
        git -C "$product" ls-files --error-unmatch README.rst >/dev/null
        printf '\nsource bundle dirty fixture\n' >>"$product/README.rst"
        printf 'must not be included\n' >"$product/SOURCE-BUNDLE-UNTRACKED-SENTINEL"
    elif [[ $mode == export ]]; then
        mkdir "$run/export"
        git -C "$product" archive "$head" | tar -C "$run/export" -xf -
        rm -rf -- "$product"
        mv "$run/export" "$product"
        (cd "$product" && find . \( -type f -o -type l \) -printf '%P\0') | LC_ALL=C sort -z >"$paths"
        export APP_SOURCE_PATHS="$paths"
    fi
    python3 "$repo/tests/source-bundle-verify.py" --source "$product" --paths "$paths" \
        --manifest "$run/$mode.input.json" --snapshot
    if [[ $mode != export ]]; then
        git -C "$product" rev-parse HEAD >"$run/$mode.before-head"
        git -C "$product" status --porcelain --untracked-files=no >"$run/$mode.before-status"
    fi
    if [[ $mode == dirty ]]; then sha256sum "$product/SOURCE-BUNDLE-UNTRACKED-SENTINEL" >"$run/$mode.sentinel"; fi
    sha256sum "$paths" "$run/$mode.input.json" >"$run/$mode.input.sha256"
    "$bt/bt-iso" -n -s core >"$run/$mode.iso.log" 2>&1
    iso=$product/build/product.iso
    [[ -s $iso ]] || { echo 'ISO controller returned without an ISO.' >&2; exit 1; }
    sha256sum "$iso" >"$run/$mode.iso.sha256"
    mkdir "$run/$mode.iso-extracted"
    xorriso -osirrox on -indev "$iso" -extract /live/10root.squashfs "$run/$mode.squashfs" >"$run/$mode.extract.log" 2>&1
    unsquashfs -no-progress -d "$run/$mode.iso-extracted" "$run/$mode.squashfs" usr/src >"$run/$mode.unsquashfs.log" 2>&1
    python3 "$repo/tests/source-bundle-verify.py" --source "$product" --paths "$paths" \
        --manifest "$run/$mode.input.json" --root "$run/$mode.iso-extracted" --mode "$mode" --head "$head"
    if [[ $mode != export ]]; then
        [[ $(git -C "$product" rev-parse HEAD) == "$head" ]] || { echo 'Source HEAD changed.' >&2; exit 1; }
        git -C "$product" status --porcelain --untracked-files=no >"$run/$mode.after-iso-status"
        cmp "$run/$mode.before-status" "$run/$mode.after-iso-status"
    fi
    if [[ $mode == dirty ]]; then sha256sum -c "$run/$mode.sentinel"; fi
    if [[ $mode == dirty ]]; then cp --reflink=auto "$iso" "$run/derived.iso"; fi
    cleanup_mounts
    unset APP_SOURCE_PATHS
done

# Convert the dirty ISO through the same patch and cleanup steps used by the
# Proxmox build; no download, signing or publication is involved.
mkdir "$run/derived"
cp "$run/derived.iso" "$run/derived/product.iso"
(cd "$run/derived" && tklpatch-extract-iso product.iso)
rootfs=$run/derived/product.rootfs
"$repo/bin/purge-pkgs" "$rootfs"
tklpatch-apply "$rootfs" "$repo/patches/headless"
tklpatch-apply "$rootfs" "$repo/patches/container"
"$repo/bin/rootfs-cleanup" "$rootfs"
"$repo/bin/aptconf-tag" "$rootfs" proxmox
"$repo/bin/build-tag" "$rootfs" proxmox
find "$rootfs/var/spool/postfix/" -type s -delete
tar -C "$rootfs" -czf "$run/derived.tar.gz" .
sha256sum "$run/derived.tar.gz" >"$run/derived.sha256"
mkdir "$run/derived-extracted"
tar -C "$run/derived-extracted" -xzf "$run/derived.tar.gz"
# Restore the exact dirty input for a final comparison against the archive.
cleanup_mounts
rm -rf -- "$product"
git clone --quiet --no-hardlinks --no-local "$core" "$product"
git -C "$product" checkout --quiet --detach "$head"
printf '\nsource bundle dirty fixture\n' >>"$product/README.rst"
python3 "$repo/tests/source-bundle-verify.py" --source "$product" --paths "$run/dirty.paths" \
    --manifest "$run/dirty.input.json" --root "$run/derived-extracted" --mode dirty --head "$head"

# Exercise the local EC2 root filesystem conversion through the steps before
# EBS population. Keep the filesystem as a tar archive for offline inspection;
# no disk is formatted and no AMI is created.
mkdir "$run/cloud"
cp "$run/derived.iso" "$run/cloud/product.iso"
(cd "$run/cloud" && tklpatch-extract-iso product.iso)
cloud=$run/cloud/product.rootfs
bash "$repo/tests/source-bundle-cloud-convert.sh" "$repo" "$cloud"
"$repo/bin/rootfs-cleanup" "$cloud"
"$repo/bin/aptconf-tag" "$cloud" ec2
"$repo/bin/build-tag" "$cloud" ec2
tar -C "$cloud" -czf "$run/cloud-rootfs.tar.gz" .
sha256sum "$run/cloud-rootfs.tar.gz" >"$run/cloud-rootfs.sha256"
mkdir "$run/cloud-extracted"
tar -C "$run/cloud-extracted" -xzf "$run/cloud-rootfs.tar.gz"
python3 "$repo/tests/source-bundle-verify.py" --source "$product" --paths "$run/dirty.paths" \
    --manifest "$run/dirty.input.json" --root "$run/cloud-extracted" --mode dirty --head "$head"
echo "PASS: ISOs, Proxmox archive and EC2 pre-population rootfs verified; evidence retained in $run"
