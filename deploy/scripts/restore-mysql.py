#!/usr/bin/env python3
"""Restore a Skein MySQL backup produced by backup-mysql.py.

Verifies the sha256 manifest and snapshot format, recreates the tables from their stored
DDL, and reinserts the non-generated column rows. Requires --confirm to modify the database.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import sys
import tarfile
from pathlib import Path
from typing import Any


def _connect() -> Any:
    try:
        import pymysql
    except ImportError as exc:  # pragma: no cover
        raise SystemExit("PyMySQL is required for MySQL restores (pip install pymysql)") from exc
    host = os.environ.get("SKEIN_MYSQL_HOST", "").strip()
    if not host:
        raise SystemExit("SKEIN_MYSQL_HOST is not configured")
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
        write_timeout=120,
    )


def _restore_value(value: Any) -> Any:
    if isinstance(value, dict):
        if "$bytes" in value:
            return base64.b64decode(value["$bytes"])
        if "$datetime" in value:
            return value["$datetime"]
    return value


def _latest(directory: Path) -> Path:
    candidates = sorted(directory.glob("mysql-*.json.gz"))
    if not candidates:
        raise SystemExit(f"no mysql backups found in {directory}")
    return candidates[-1]


def _verify(snapshot: Path) -> None:
    manifest = snapshot.with_name(snapshot.name.replace(".json.gz", ".sha256"))
    if not manifest.is_file():
        print(f"warning: no manifest for {snapshot.name}", file=sys.stderr)
        return
    lines = [line.strip() for line in manifest.read_text(encoding="utf-8").splitlines() if line.strip()]
    checked = 0
    for line in lines:
        parts = line.split()
        if len(parts) < 2:
            continue
        expected, name = parts[0], " ".join(parts[1:])
        target = manifest.parent / name
        if not target.is_file():
            raise SystemExit(f"backup file missing: {name}")
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            raise SystemExit(f"backup checksum mismatch: {name}")
        checked += 1
    if not checked:
        raise SystemExit("empty backup manifest")


def restore(snapshot: Path, prefix: str, confirm: bool) -> None:
    _verify(snapshot)
    with gzip.open(snapshot, "rt", encoding="utf-8") as handle:
        dump = json.load(handle)
    if not isinstance(dump, dict) or dump.get("format") != 1 or not isinstance(dump.get("tables"), dict):
        raise SystemExit("unsupported backup format")
    tables = {
        name: data
        for name, data in dump["tables"].items()
        if not prefix or str(name).startswith(prefix)
    }
    include_dirs = [str(Path(item).resolve()) for item in (dump.get("include_dirs") or [])]
    files_archive = snapshot.with_name(snapshot.name.replace(".json.gz", ".files.tar.gz"))
    if not tables and not include_dirs:
        raise SystemExit("backup does not contain the requested tables")
    if not confirm:
        print(
            f"would restore {len(tables)} tables and {len(include_dirs)} dirs from {snapshot};"
            " pass --confirm to execute"
        )
        return
    conn = _connect()
    try:
        cur = conn.cursor()
        for table in sorted(tables):
            data = tables[table]
            cur.execute(f"DROP TABLE IF EXISTS `{table}`")
            cur.execute(str(data["schema"]))
            columns = [str(col) for col in data["columns"]]
            rows = data.get("rows") or []
            if columns and rows:
                col_sql = ", ".join(f"`{name}`" for name in columns)
                placeholders = ", ".join(["%s"] * len(columns))
                sql = f"INSERT INTO `{table}` ({col_sql}) VALUES ({placeholders})"
                batch: list[tuple[Any, ...]] = []
                for row in rows:
                    batch.append(tuple(_restore_value(value) for value in row))
                    if len(batch) >= 500:
                        cur.executemany(sql, batch)
                        batch.clear()
                if batch:
                    cur.executemany(sql, batch)
            print(f"restored {table} ({len(rows)} rows)")
    finally:
        conn.close()
    if include_dirs and files_archive.is_file():
        allowed = [Path(directory) for directory in include_dirs]
        with tarfile.open(files_archive, "r:gz") as archive:
            members = archive.getmembers()
            for member in members:
                name = member.name.lstrip("./")
                if not name or name.startswith("/") or ".." in Path(name).parts:
                    raise SystemExit(f"unsafe path in backup archive: {member.name}")
                target = Path("/") / name
                if not any(target == root or root in target.parents for root in allowed):
                    raise SystemExit(f"archive path outside included dirs: {member.name}")
            archive.extractall(path="/", members=members)
        print(f"restored {len(include_dirs)} dirs from {files_archive.name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", default="", help="snapshot file; default is newest in backup dir")
    parser.add_argument("--backup-dir", default="")
    parser.add_argument("--prefix", default="")
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    if args.file:
        snapshot = Path(args.file)
    else:
        db_path = os.environ.get("SKEIN_DB", "").strip()
        default_dir = str(Path(db_path).parent / "backups") if db_path else "backups"
        directory = Path(args.backup_dir or os.environ.get("SKEIN_BACKUP_DIR", "").strip() or default_dir)
        snapshot = _latest(directory)
    restore(snapshot, args.prefix.strip(), args.confirm)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
