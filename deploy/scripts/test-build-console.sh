#!/usr/bin/env bash
# No network or installed packages. The fake npm records the exact deploy lifecycle.
set -euo pipefail
script="$(cd "$(dirname "$0")" && pwd)/build-console.sh"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
console="$tmp/checkout with spaces"
mkdir -p "$tmp/bin" "$console/src" "$console/public"
export PATH="$tmp/bin:$PATH"
cat > "$tmp/bin/npm" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
echo "$1" >> calls
if [[ "$1" == ci ]]; then
  mkdir -p node_modules/.bin
  touch node_modules/.package-lock.json
  for bin in vue-tsc vite; do
    echo '#!/usr/bin/env bash' > "node_modules/.bin/$bin"
    chmod +x "node_modules/.bin/$bin"
  done
  exit 0
fi
[[ "$*" == 'run build -- --outDir '* && "$5" != dist ]]
mkdir -p "$5/assets"
name="index-$(wc -l < calls | tr -d ' ').js"
printf '<script src="/console/assets/%s"></script>\n' "$name" > "$5/index.html"
[[ "$(<src/main.ts)" != fail ]] || exit 1
[[ "$(<src/main.ts)" == partial ]] || cp src/main.ts "$5/assets/$name"
MOCK
chmod +x "$tmp/bin/npm"

for input in index.html package.json package-lock.json vite.config.ts src/main.ts; do
  echo initial > "$console/$input"
done
build() { bash "$script" "$console" "$tmp/lock"; }
expect_counts() {
  local counts
  counts="$(awk '{ n[$1]++ } END { print n["ci"], n["run"] }' "$console/calls")"
  [[ "$counts" == "$1 $2" ]] || { echo "Expected $1 installs and $2 builds, got $counts" >&2; exit 1; }
}

build
build
expect_counts 1 1
echo changed > "$console/src/main.ts"
build
expect_counts 1 2
grep -q index-3.js "$console/dist/index.html"
grep -q initial "$console/dist/assets/index-2.js"

# Failed and incomplete candidates must not touch the last working bundle.
for failure in fail partial; do
  echo "$failure" > "$console/src/main.ts"
  if build; then echo "Accepted $failure build" >&2; exit 1; fi
  grep -q index-3.js "$console/dist/index.html"
  grep -q changed "$console/dist/assets/index-3.js"
done
echo changed > "$console/src/main.ts"
build
expect_counts 1 4
echo broken > "$console/dist/assets/index-3.js"
build
grep -q changed "$console/dist/assets/index-6.js"
[[ ! -e "$console/dist/assets/index-2.js" ]]

echo logo > "$console/public/logo.svg"
build
echo config > "$console/vite.config.ts"
build
VITE_EXAMPLE=on build
expect_counts 1 8
echo updated > "$console/package-lock.json"
build
rm -- "$console/node_modules/.bin/vite"
build
expect_counts 3 10

# A fresh checkout must still install even with matching external lock state.
mv "$console/node_modules" "$tmp/removed"
build
expect_counts 4 11
echo "Console deployment checks passed"
