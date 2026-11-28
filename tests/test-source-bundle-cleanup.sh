#!/bin/bash
set -Eeuo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
run=$tmp/run
product=$run/products/core
mkdir -p "$product/build/root.sandbox" "$tmp/bin"
printf 'retain\n' >"$product/sentinel"
sed -n '/^cleanup_mounts() {/,/^}/p' "$repo/tests/source-bundle-build-paths.sh" >"$tmp/function"
source "$tmp/function"
cat >"$tmp/bin/findmnt" <<'EOF'
#!/bin/sh
printf '%s\n' "$FIXTURE_MOUNTS"
EOF
cat >"$tmp/bin/deck" <<'EOF'
#!/bin/sh
exit "$FIXTURE_DECK_STATUS"
EOF
chmod 0755 "$tmp/bin/findmnt" "$tmp/bin/deck"
export PATH="$tmp/bin:$PATH"
export FIXTURE_DECK_STATUS=9
export FIXTURE_MOUNTS="$product/build/root.sandbox"
if cleanup_mounts; then
    echo 'Failed deck was silently accepted.' >&2
    exit 1
fi
test -f "$product/sentinel"
export FIXTURE_DECK_STATUS=0
export FIXTURE_MOUNTS="$product/other-mount"
if cleanup_mounts; then
    echo 'Nested mount was silently accepted.' >&2
    exit 1
fi
test -f "$product/sentinel"
export FIXTURE_MOUNTS=/
cleanup_mounts
echo 'Source-bundle cleanup fixture passed.'
