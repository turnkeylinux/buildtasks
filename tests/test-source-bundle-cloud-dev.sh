#!/bin/bash
set -Eeuo pipefail
[[ $EUID == 0 ]] || { echo 'Run this isolated fixture as root.' >&2; exit 1; }
repo=$(cd "$(dirname "$0")/.." && pwd -P)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$tmp/repo/bin" "$tmp/cloud/dev" "$tmp/cloud/proc" "$tmp/cloud/sys" "$tmp/bin" "$tmp/cloud/bin" "$tmp/cloud/usr/bin" "$tmp/cloud/etc"
printf 'root:x:0:0:root:/root:/bin/bash\n' >"$tmp/cloud/etc/passwd"
printf 'root:x:0:\n' >"$tmp/cloud/etc/group"
cp -L /bin/bash "$tmp/cloud/bin/bash"
cp -L /usr/bin/install "$tmp/cloud/usr/bin/install"
while IFS= read -r library; do
    mkdir -p "$tmp/cloud$(dirname "$library")"
    cp -L "$library" "$tmp/cloud$library"
done < <(ldd /bin/bash /usr/bin/install | awk '{for (i=1; i<=NF; i++) if ($i ~ /^\// && $i !~ /:$/) print $i}' | sort -u)
[[ -e $tmp/cloud/lib ]] || ln -s usr/lib "$tmp/cloud/lib"
cat >"$tmp/repo/bin/purge-pkgs" <<'EOF'
#!/bin/bash
set -euo pipefail
test "$(stat -c '%t:%T' /dev/sda)" = 0:0
test "$(stat -c '%t:%T' "$1/dev/sda")" = 0:0
test "$(find /dev -type b | wc -l)" = 1
if dd if=/dev/sda of=/dev/null bs=1 count=1 status=none 2>/dev/null; then exit 1; fi
EOF
cat >"$tmp/bin/tklpatch-apply" <<'EOF'
#!/bin/bash
set -euo pipefail
test "$(stat -c '%t:%T' /dev/sda)" = 0:0
test "$(stat -c '%t:%T' "$1/dev/sda")" = 0:0
test "$(find /dev -type b | wc -l)" = 1
printf '%s\n' "$2" >> "$FIXTURE_LOG"
if [[ $2 == */ec2 ]]; then
    chroot "$1" /bin/bash -c "printf '%s\\n' 'PasswordAuthentication no' 'KbdInteractiveAuthentication no' \
        'PermitRootLogin no' 'PubkeyAuthentication yes' | /usr/bin/install -o 0 -g 0 -m 644 /dev/stdin /ssh-policy"
fi
EOF
chmod 0755 "$tmp/repo/bin/purge-pkgs" "$tmp/bin/tklpatch-apply"
export PATH="$tmp/bin:$PATH" FIXTURE_LOG="$tmp/applied"
bash "$repo/tests/source-bundle-cloud-convert.sh" "$tmp/repo" "$tmp/cloud"
test "$(wc -l < "$tmp/applied")" = 3
grep -Fxq 'PubkeyAuthentication yes' "$tmp/cloud/ssh-policy"
for path in dev sys proc; do
    if mountpoint -q "$tmp/cloud/$path"; then echo "leaked mount: $path" >&2; exit 1; fi
done
echo 'Cloud conversion private-device fixture passed.'
