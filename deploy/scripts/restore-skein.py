#!/usr/bin/env python3
"""Restore a Skein control-plane database (and its blobs) from a backup-skein.sh backup.

A backup set is ``skein-<stamp>.db``, optional ``skein-<stamp>.blobs.tar.gz`` and the
``skein-<stamp>.sha256`` manifest. Restore refuses to run while the control plane is
reachable or the target database is locked, verifies the manifest checksums and the
SQLite integrity of the backup, samples blobs referenced by transcript turns, and only
then moves any existing target aside as ``<name>.pre-restore-<ts>.bak`` before copying.

Standard library only, so it runs under ``python -I`` with no Skein install.

Exit codes: 0 restored, 2 usage error, 3 verification failure, 4 service is running.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import NoReturn

BLOB_SAMPLE_LIMIT = 20


def fail(code: int, message: str) -> NoReturn:
    print(f"restore: {message}", file=sys.stderr)
    raise SystemExit(code)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backup-dir", required=True, help="directory written by backup-skein.sh")
    parser.add_argument("--stamp", help="backup timestamp to restore (default: newest)")
    parser.add_argument("--db", default=None, help="target database (default: $SKEIN_DB or data/skein.db)")
    parser.add_argument(
        "--blob-root",
        default=None,
        help="target blob directory (default: $SKEIN_BLOB_ROOT or <db dir>/blobs)",
    )
    parser.add_argument(
        "--control-url",
        default=None,
        help="control plane base URL to probe for a running service (default: $SKEIN_CONTROL_URL)",
    )
    return parser.parse_args(argv)


def pick_backup(backup_dir: Path, stamp: str | None) -> tuple[str, Path, Path]:
    candidates = sorted(backup_dir.glob("skein-*.db"))
    if not candidates:
        fail(3, f"no skein-*.db backup in {backup_dir}")
    if stamp is None:
        chosen = candidates[-1]
    else:
        matching = [path for path in candidates if path.name == f"skein-{stamp}.db"]
        if not matching:
            fail(3, f"no backup skein-{stamp}.db in {backup_dir}")
        chosen = matching[0]
    chosen_stamp = chosen.name[len("skein-") : -len(".db")]
    manifest = chosen.with_name(f"skein-{chosen_stamp}.sha256")
    if not manifest.exists():
        fail(3, f"missing manifest {manifest.name}; a backup without checksums is not restorable")
    return chosen_stamp, chosen, manifest


def verify_manifest(backup_dir: Path, manifest: Path) -> None:
    for line in manifest.read_text(encoding="utf-8").splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0], parts[1].strip().lstrip("*")
        path = backup_dir / name
        if not path.exists():
            fail(3, f"manifest lists {name} but it is missing from {backup_dir}")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != digest:
            fail(3, f"checksum mismatch for {name}: manifest {digest}, file {actual}")
    print(f"verify: manifest {manifest.name} matches")


def check_integrity(backup_db: Path) -> dict[str, int]:
    conn = sqlite3.connect(f"file:{backup_db}?mode=ro", uri=True)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()
        if result is None or str(result[0]) != "ok":
            fail(3, f"integrity_check failed on the backup: {result[0] if result else 'no result'}")
        counts: dict[str, int] = {}
        tables = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                " ORDER BY name"
            )
        ]
        for table in tables:
            counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        return counts
    finally:
        conn.close()


def sample_blobs(backup_db: Path, blobs_tar: Path | None) -> list[str]:
    conn = sqlite3.connect(f"file:{backup_db}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT DISTINCT sha256 FROM transcript_turns ORDER BY created_at LIMIT ?",
            (BLOB_SAMPLE_LIMIT,),
        ).fetchall()
    finally:
        conn.close()
    shas = [str(row[0]) for row in rows]
    if not shas:
        print("sample: no transcript blobs recorded; nothing to sample")
        return shas
    if blobs_tar is None:
        print(f"sample: {len(shas)} blob(s) referenced but this backup has no blob tarball")
        return shas
    with tarfile.open(blobs_tar, "r:gz") as tar:
        members = {member.name for member in tar.getmembers() if member.isfile()}
    for sha in shas:
        member = f"blobs/{sha[:2]}/{sha[2:]}"
        if member not in members:
            fail(3, f"blob tarball is missing {member} referenced by transcript_turns")
    print(f"sample: all {len(shas)} sampled blob(s) present in the tarball")
    return shas


def refuse_when_running(control_url: str, target_db: Path) -> None:
    if control_url:
        url = control_url.rstrip("/") + "/health/ready"
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                fail(4, f"control plane answered {response.status} at {url}; stop it before restoring")
        except urllib.error.HTTPError:
            fail(4, f"control plane answered at {url}; stop it before restoring")
        except (urllib.error.URLError, OSError):
            print(f"probe: no service answered at {url}")
    if target_db.exists():
        conn = sqlite3.connect(str(target_db), timeout=0.1)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ROLLBACK")
        except sqlite3.OperationalError as error:
            if "lock" in str(error).lower() or "busy" in str(error).lower():
                fail(4, f"target database is locked ({error}); stop the control plane before restoring")
        except sqlite3.DatabaseError:
            # Not a database or unreadable: there is nothing to lock, and the restore
            # is about to replace the file anyway.
            pass
        finally:
            conn.close()


def move_aside(path: Path, label: str) -> Path | None:
    if not path.exists():
        return None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    kept = path.with_name(f"{path.name}.pre-restore-{stamp}.bak")
    path.rename(kept)
    print(f"aside: existing {label} moved to {kept.name}")
    return kept


def restore(args: argparse.Namespace) -> None:
    backup_dir = Path(args.backup_dir)
    stamp, backup_db, manifest = pick_backup(backup_dir, args.stamp)
    blobs_tar = backup_dir / f"skein-{stamp}.blobs.tar.gz"
    if not blobs_tar.exists():
        blobs_tar = None
    print(f"select: skein-{stamp}.db{' + blobs tarball' if blobs_tar else ' (database only)'}")

    verify_manifest(backup_dir, manifest)
    counts = check_integrity(backup_db)
    print("counts: " + ", ".join(f"{name}={count}" for name, count in counts.items()))
    sample_blobs(backup_db, blobs_tar)

    db_path = Path(args.db or _from_env("SKEIN_DB") or "data/skein.db")
    blob_root = Path(args.blob_root or _from_env("SKEIN_BLOB_ROOT") or (db_path.parent / "blobs"))
    control_url = args.control_url or _from_env("SKEIN_CONTROL_URL") or ""
    refuse_when_running(control_url, db_path)

    move_aside(db_path, "database")
    for suffix in ("-wal", "-shm"):
        stale = db_path.with_name(db_path.name + suffix)
        if stale.exists():
            stale.unlink()
            print(f"aside: removed stale {stale.name}")
    shutil.copyfile(backup_db, db_path)
    print(f"restore: database -> {db_path}")

    if blobs_tar is not None:
        move_aside(blob_root, "blob directory")
        with tarfile.open(blobs_tar, "r:gz") as tar:
            top = {member.name.split("/")[0] for member in tar.getmembers()}
            if top != {blob_root.name}:
                fail(3, f"blob tarball contains {sorted(top)}, expected only {blob_root.name!r}")
            tar.extractall(blob_root.parent, filter="data")
        print(f"restore: blobs -> {blob_root}")

    verify_restored(db_path)
    print("restore: done")


def verify_restored(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()
        if result is None or str(result[0]) != "ok":
            fail(3, f"restored database failed integrity_check: {result}")
    finally:
        conn.close()


def _from_env(key: str) -> str:
    return os.environ.get(key, "")


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    try:
        restore(args)
    except SystemExit:
        raise
    except Exception as error:  # noqa: BLE001 - an operator script reports, not crashes
        fail(3, f"{type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
