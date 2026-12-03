#!/usr/bin/env bash
# 控制面备份：SQLite 在线快照 + blob 目录，保留最近 N 天。
#
# 没有数据库时（新装、还没有第一张工单）只打印跳过并成功退出，避免定时任务报错。
# 数据库和 blob 必须一起恢复；转录正文在 blob 目录里。
set -euo pipefail
DB=${SKEIN_DB:-/srv/skein/skein.db}
DEST=${SKEIN_BACKUP_DIR:-$(dirname "$DB")/backups}
BLOBS=${SKEIN_BLOB_ROOT:-$(dirname "$DB")/blobs}
KEEP_DAYS=${SKEIN_BACKUP_DAYS:-7}
if [ ! -f "$DB" ]; then
  echo "skip backup: no database at $DB yet" >&2
  exit 0
fi
mkdir -p "$DEST"
chmod 700 "$DEST" 2>/dev/null || true
STAMP=$(date +%Y%m%d-%H%M%S)
OUT_DB="$DEST/skein-$STAMP.db"
TMP_DB="$OUT_DB.tmp"
"${PYTHON:-python3}" - "$DB" "$TMP_DB" <<'PY'
import sqlite3
import sys

src, dst = sys.argv[1], sys.argv[2]
source = sqlite3.connect(src)
target = sqlite3.connect(dst)
try:
    source.backup(target)
finally:
    target.close()
    source.close()
PY
chmod 600 "$TMP_DB"
mv "$TMP_DB" "$OUT_DB"

OUT_BLOBS=""
if [ -d "$BLOBS" ]; then
  OUT_BLOBS="$DEST/skein-$STAMP.blobs.tar.gz"
  TMP_BLOBS="$OUT_BLOBS.tmp"
  tar -czf "$TMP_BLOBS" -C "$(dirname "$BLOBS")" "$(basename "$BLOBS")"
  chmod 600 "$TMP_BLOBS"
  mv "$TMP_BLOBS" "$OUT_BLOBS"
else
  echo "warning: no blob directory at $BLOBS; backing up the database only" >&2
fi

MANIFEST="$DEST/skein-$STAMP.sha256"
{
  sha256sum "$OUT_DB" | sed "s|$DEST/||"
  if [ -n "$OUT_BLOBS" ]; then sha256sum "$OUT_BLOBS" | sed "s|$DEST/||"; fi
} > "$MANIFEST"
chmod 600 "$MANIFEST"

find "$DEST" -name 'skein-*.db' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -name 'skein-*.db.tmp' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -name 'skein-*.blobs.tar.gz' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -name 'skein-*.blobs.tar.gz.tmp' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -name 'skein-*.sha256' -mtime +"$KEEP_DAYS" -delete
echo "backup $OUT_DB${OUT_BLOBS:+ $OUT_BLOBS} $MANIFEST"
