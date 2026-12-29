#!/usr/bin/env bash
# Run the real installer against temporary files and simulated host commands.
set -euo pipefail
installer="$(cd "$(dirname "$0")" && pwd)/install-control.sh"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
repo="$tmp/repo"
mkdir -p "$tmp/bin" "$tmp/units" "$repo/deploy/systemd" "$repo/deploy/scripts"
touch "$repo/deploy/systemd/skein-control.service" "$repo/deploy/scripts/backup-skein.sh"
for cmd in systemctl curl sleep; do
  printf '#!/usr/bin/env bash\nexit 0\n' > "$tmp/bin/$cmd"
done
cat > "$tmp/bin/crontab" <<'MOCK'
#!/usr/bin/env bash
set -eu
case "$1" in
  -l)
    if [[ -e "$TAB.error" ]]; then echo "read failed" >&2; exit 1; fi
    if [[ ! -e "$TAB" ]]; then echo "no crontab for test" >&2; exit 1; fi
    cat "$TAB" ;;
  -) cat > "$TAB" ;;
  *) exit 2 ;;
esac
MOCK
chmod +x "$tmp/bin/"*
tab="$tmp/jobs"
install_test() {
  env -i PATH="$tmp/bin:$PATH" TAB="$tab" SKEIN_REQUIRE_AUTH=0 \
    SKEIN_REPO="$repo" SKEIN_ENV="$tmp/config/env" SKEIN_DATA="$tmp/data" \
    UNIT_DIR="$tmp/units" bash "$installer" > "$tmp/install.log"
}
install_test
grep -q '^17 3 .*backup-skein.sh$' "$tab"
cp "$tab" "$tmp/expected"
install_test
cmp "$tab" "$tmp/expected"
other="10 1 * * * /other/backup-skein.sh"
echo "$other" >> "$tab"
install_test
[[ "$(wc -l < "$tab")" -eq 2 ]]
grep -Fxq "$other" "$tab"
cp "$tab" "$tmp/expected"
touch "$tab.error"
if install_test 2>"$tmp/failed.log"; then echo "Ignored a cron read error" >&2; exit 1; fi
cmp "$tab" "$tmp/expected"
echo "Backup scheduling checks passed"
