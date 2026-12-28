#!/usr/bin/env python3
"""Create a consistent logical backup of the Skein MySQL database.

Reads the documented SKEIN_MYSQL_* connection settings and writes a gzip JSON snapshot
plus a sha256 manifest. Each snapshot stores the table DDL (from SHOW CREATE TABLE) and
all non-generated column rows, so generated columns and indexes are recreated on restore.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any


def _convert(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return {"$bytes": base64.b64encode(bytes(value)).decode("ascii")}
    if hasattr(value, "isoformat"):
        return {"$datetime": value.isoformat()}
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _connect() -> Any:
    try:
        import pymysql
    except ImportError as exc:  # pragma: no cover
        raise SystemExit("PyMySQL is required for MySQL backups (pip install pymysql)") from exc
    host = os.environ.get("SKEIN_MYSQL_HOST", "").strip()
    if not host:
        raise SystemExit("SKEIN_MYSQL_HOST is not configured; nothing to back up")
    return pymysql.connect(
        host=host,
        port=int(os.environ.get("SKEIN_MYSQL_PORT", "3306") or "3306"),
        user=os.environ.get("SKEIN_MYSQL_USER", "").strip(),
        password=os.environ.get("SKEIN_MYSQL_PASSWORD", ""),
        database=os.environ.get("SKEIN_MYSQL_DATABASE", "").strip(),
        charset="utf8mb4",
        autocommit=True,
        ssl={"check_hostname": False},
        connect_timeout=10,
        read_timeout=120,
    )


def _like_prefix(prefix: str) -> str:
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped + "%"


def backup(prefix: str = "") -> Path:
    conn = _connect()
    try:
        cur = conn.cursor()
        if prefix:
            cur.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = DATABASE() AND table_name LIKE %s ORDER BY table_name",
                (_like_prefix(prefix),),
            )
        else:
            cur.execute(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema = DATABASE() ORDER BY table_name"
            )
        tables = [str(row[0]) for row in cur.fetchall()]
        if not tables:
            print("skip backup: no tables to snapshot", file=sys.stderr)
            return Path()
        dump: dict[str, Any] = {
            "format": 1,
            "database": os.environ.get("SKEIN_MYSQL_DATABASE", ""),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "tables": {},
        }
        for table in tables:
            cur.execute(f"SHOW CREATE TABLE `{table}`")
            create_row = cur.fetchone()
            schema = str(create_row[1])
            cur.execute(f"SHOW COLUMNS FROM `{table}`")
            columns = []
            for row in cur.fetchall():
                extra = str(row[5] if len(row) > 5 else "").upper()
                if "VIRTUAL GENERATED" in extra or "STORED GENERATED" in extra:
                    continue
                columns.append(str(row[0]))
            col_sql = ", ".join(f"`{name}`" for name in columns)
            cur.execute(f"SELECT {col_sql} FROM `{table}`")
            rows = [[_convert(value) for value in row] for row in cur.fetchall()]
            dump["tables"][table] = {"schema": schema, "columns": columns, "rows": rows}
    finally:
        conn.close()

    db_path = os.environ.get("SKEIN_DB", "").strip()
    default_dir = str(Path(db_path).parent / "backups") if db_path else "backups"
    dest = Path(os.environ.get("SKEIN_BACKUP_DIR", "").strip() or default_dir)
    dest.mkdir(parents=True, exist_ok=True)
    os.chmod(dest, 0o700)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = dest / f"mysql-{stamp}.json.gz"
    tmp = out.with_suffix(out.suffix + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as handle:
        json.dump(dump, handle, ensure_ascii=False, separators=(",", ":"))
    os.chmod(tmp, 0o600)
    tmp.replace(out)
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    manifest = dest / f"mysql-{stamp}.sha256"
    manifest.write_text(f"{digest}  {out.name}\n", encoding="utf-8")
    os.chmod(manifest, 0o600)
    keep_days = int(os.environ.get("SKEIN_BACKUP_DAYS", "7") or "7")
    cutoff = time.time() - keep_days * 86400
    for old in dest.glob("mysql-*"):
        if old.is_file() and old.stat().st_mtime < cutoff:
            old.unlink(missing_ok=True)
    print(out)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", default=os.environ.get("SKEIN_BACKUP_TABLE_PREFIX", ""))
    args = parser.parse_args()
    backup(prefix=args.prefix.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
