#!/usr/bin/env bash
# 控制面备份：SQLite 在线快照，保留最近 N 天。
#
# 没有数据库时（新装、还没有数据）只打印跳过并成功退出，避免定时任务报错。
# 全部状态都在这个数据库文件里：工作项、事件、提交、决策账本、记忆。
set -euo pipefail
DB=${SKEIN_DB:-/srv/skein/skein.db}
DEST=${SKEIN_BACKUP_DIR:-$(dirname "$DB")/backups}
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

MANIFEST="$DEST/skein-$STAMP.sha256"
sha256sum "$OUT_DB" | sed "s|$DEST/||" > "$MANIFEST"
chmod 600 "$MANIFEST"

find "$DEST" -name 'skein-*.db' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -name 'skein-*.db.tmp' -mtime +"$KEEP_DAYS" -delete
find "$DEST" -name 'skein-*.sha256' -mtime +"$KEEP_DAYS" -delete
echo "backup $OUT_DB $MANIFEST"
