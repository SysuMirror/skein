#!/usr/bin/env bash
# Build a console bundle before publishing it. A backend-only deploy should
# neither reinstall dependencies nor wait for a fresh typecheck and Vite build.
#
# Usage: build-console.sh <console-dir> [lock-state-file]
# A caller that persists state outside the checkout (for example a private deploy
# wrapper) may pass lock-state-file; it is written only after a successful npm ci.
set -euo pipefail

CONSOLE_DIR="${1:?usage: build-console.sh <console-dir> [lock-state-file]}"
STATE_FILE="${2:-node_modules/.skein-lock}"

if [ ! -d "$CONSOLE_DIR" ] || ! command -v npm >/dev/null 2>&1; then
  exit 0
fi

cd "$CONSOLE_DIR"
# Two deployment hooks may target the same checkout. Serialize on the directory
# itself so an npm ci that replaces node_modules cannot remove the lock.
if command -v flock >/dev/null 2>&1; then
  exec 9<.
  flock 9
fi
LOCK_HASH="$(sha256sum package-lock.json | awk '{print $1}')"

installed=false
if [[ ! -x node_modules/.bin/vue-tsc || ! -x node_modules/.bin/vite \
   || ! -f node_modules/.package-lock.json || ! -f "$STATE_FILE" \
   || "$(<"$STATE_FILE")" != "$LOCK_HASH" ]]; then
  npm ci --include=dev --no-audit --no-fund
  installed=true
  printf '%s\n' "$LOCK_HASH" > "$STATE_FILE"
fi

tree_hash() {
  find -L "$@" -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum
}
source_hash() {
  local inputs=(index.html package.json package-lock.json src tsconfig*.json vite.config.* .env*)
  if [[ -d public ]]; then inputs+=(public); fi
  {
    tree_hash "${inputs[@]}" || return 1
    node --version || return 1
    env | sed -n -e '/^VITE_/p' -e '/^NODE_ENV=/p' | LC_ALL=C sort
  } | sha256sum
}
shopt -s nullglob
stamp=node_modules/.skein-build
inputs="$(source_hash)"
if [[ $installed == false && -s dist/index.html && -s "$stamp" \
   && "$(<"$stamp")" == "$inputs $(tree_hash dist)" ]]; then
  echo "Console bundle unchanged"
  exit 0
fi

# Never let Vite empty the directory currently served by the control plane.
stage="$(mktemp -d .skein-build.XXXXXXXX)"
trap 'rm -rf -- "$stage"' EXIT
npm run build -- --outDir "$stage/dist"
bundle="$stage/dist"
if [[ "$inputs" != "$(source_hash)" ]]; then
  echo "Console inputs changed during build. Retry on a stable checkout." >&2
  exit 1
fi
if ! grep -Eo '/console/assets/[[:alnum:]_.-]+' "$bundle/index.html" > "$stage/entries"; then
  echo "Missing console entry assets" >&2
  exit 1
fi
while read -r entry; do
  [[ -s "$bundle/${entry#/console/}" ]] || { echo "Incomplete console bundle" >&2; exit 1; }
done < "$stage/entries"

# Install hashed assets first, then replace the index on the same filesystem.
# Keep one earlier generation for tabs loading a lazy chunk during deployment.
mkdir -p dist
mv "$bundle/index.html" "$stage/index.html"
cp -R "$bundle/." dist/
mv -f "$stage/index.html" dist/index.html
if [[ -f "$stamp.assets" && ! -L dist && ! -L dist/assets ]]; then
  for file in dist/assets/*; do
    if [[ -f "$file" && ! -e "$stage/$file" ]] && ! grep -Fxq "$file" "$stamp.assets"; then
      rm -- "$file"
    fi
  done
fi
(cd "$stage" && printf '%s\n' dist/assets/*) > "$stamp.assets"
output="$(tree_hash dist)"
printf '%s\n' "$inputs $output" > "$stamp"
