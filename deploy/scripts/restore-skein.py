#!/usr/bin/env python3
"""Restore a Skein control-plane database (and its blobs) from a backup-skein.sh backup.

A backup set is ``skein-<stamp>.db``, optional ``skein-<stamp>.blobs.tar.gz`` and the
``skein-<stamp>.sha256`` manifest. Restore refuses to run while the control plane answers
at ``--control-url`` or while any other process holds the target database open, verifies
that the manifest covers every file of the selected backup and its checksums, checks the
SQLite integrity of the backup, samples blobs referenced by transcript turns, and only
then moves any existing target aside as ``<name>.pre-restore-<ts>.bak`` before copying.

Standard library only, so it runs under ``python -I`` with no Skein install, on the
oldest interpreter the project supports (3.10).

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


def verify_manifest(backup_dir: Path, manifest: Path, required: set[str]) -> None:
    """Fail unless the manifest is well-formed, covers the chosen backup and checksums it.

    A manifest that parses to nothing — empty, truncated, or listing only unrelated
    files — proves nothing; restoring on its strength would silently skip verification.
    """
    entries: dict[str, str] = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 1)
        digest = parts[0].lower()
        name = parts[1].strip().lstrip("*") if len(parts) == 2 else ""
        if (
            not name
            or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
        ):
            fail(3, f"malformed manifest line {line!r} in {manifest.name}")
        # backup-skein.sh writes plain file names; anything else could address files
        # outside the backup directory.
        if Path(name).name != name:
            fail(3, f"manifest entry {name!r} is not a plain file name")
        entries[name] = digest
    if not entries:
        fail(3, f"manifest {manifest.name} is empty; a backup without checksums is not"
                  " restorable")
    missing = sorted(required - entries.keys())
    if missing:
        fail(3, f"manifest {manifest.name} does not cover {', '.join(missing)}")
    for name, digest in entries.items():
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


def database_in_use(target_db: Path) -> str:
    """A reason string when another process has the database open, else ``""``.

    Skein runs the database in WAL mode, where an idle connection holds no lock a
    ``BEGIN`` would notice — restoring over a live service would otherwise succeed and
    roll back every write made after the backup. Switching a WAL database back to the
    rollback journal requires exclusive access, so SQLite itself answers the question.
    """
    conn = sqlite3.connect(str(target_db), timeout=0.1)
    try:
        try:
            mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
            if mode == "wal":
                conn.execute("PRAGMA journal_mode = DELETE")
                conn.execute("PRAGMA journal_mode = WAL")  # leave the file as found
            else:
                conn.execute("BEGIN EXCLUSIVE")
                conn.execute("ROLLBACK")
        except sqlite3.OperationalError as error:
            text = str(error).lower()
            if "lock" in text or "busy" in text:
                return str(error)
            return ""
    except sqlite3.DatabaseError:
        # Not a database or unreadable: nothing can be using it through SQLite, and
        # the restore is about to replace the file anyway.
        return ""
    finally:
        conn.close()
    return ""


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
        reason = database_in_use(target_db)
        if reason:
            fail(
                4,
                f"target database is in use ({reason}); stop the control plane before restoring",
            )
        print("probe: no other process holds the target database")


def move_aside(path: Path, label: str) -> Path | None:
    if not path.exists():
        return None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    kept = path.with_name(f"{path.name}.pre-restore-{stamp}.bak")
    path.rename(kept)
    print(f"aside: existing {label} moved to {kept.name}")
    return kept


# ``filter=`` reached TarFile.extractall in 3.10.12 / 3.11.4 / 3.12. The project supports
# 3.10+, and e.g. Debian 12 ships 3.11.2, where passing it raises TypeError.
_EXTRACT_FILTER_SUPPORTED = hasattr(tarfile, "data_filter")


def _data_filter_mode(member: tarfile.TarInfo) -> int:
    """The permissions the ``data`` filter leaves on a plain file or directory.

    Directories ignore the archived mode (they are created with the process default);
    files drop the high bits and group/other write, keep the owner execute bit only
    when the owner had it, and always get owner read/write.
    """
    if member.isdir():
        return 0o755
    mode = member.mode & 0o755
    if not mode & 0o100:
        mode &= ~0o111
    return mode | 0o600


def extract_blobs(tar: tarfile.TarFile, dest: Path) -> None:
    """Extract a blob tarball after proving every member is a plain file or directory.

    The member check is what the ``data`` filter would enforce; it runs on every
    interpreter, so old Pythons without the filter parameter are no less safe.
    Those old interpreters also lack the filter's permission rules, so the fallback
    normalizes every member's mode itself: an archived directory without owner
    execute would otherwise make extracting its children fail on POSIX.
    """
    for member in tar.getmembers():
        name = member.name
        if (
            name.startswith(("/", "\\"))
            or Path(name).is_absolute()
            or ".." in Path(name).parts
            or not (member.isfile() or member.isdir())
        ):
            fail(3, f"blob tarball member is not a plain file or directory: {name!r}")
    if _EXTRACT_FILTER_SUPPORTED:
        tar.extractall(dest, filter="data")
    else:
        for member in tar.getmembers():
            member.mode = _data_filter_mode(member)
        tar.extractall(dest)


def restore(args: argparse.Namespace) -> None:
    backup_dir = Path(args.backup_dir)
    stamp, backup_db, manifest = pick_backup(backup_dir, args.stamp)
    blobs_tar = backup_dir / f"skein-{stamp}.blobs.tar.gz"
    if not blobs_tar.exists():
        blobs_tar = None
    print(f"select: skein-{stamp}.db{' + blobs tarball' if blobs_tar else ' (database only)'}")

    required = {backup_db.name}
    if blobs_tar is not None:
        required.add(blobs_tar.name)
    verify_manifest(backup_dir, manifest, required)
    counts = check_integrity(backup_db)
    print("counts: " + ", ".join(f"{name}={count}" for name, count in counts.items()))
    sample_blobs(backup_db, blobs_tar)

    db_path = Path(args.db or _from_env("SKEIN_DB") or "data/skein.db")
    blob_root = Path(args.blob_root or _from_env("SKEIN_BLOB_ROOT") or (db_path.parent / "blobs"))
    control_url = args.control_url or _from_env("SKEIN_CONTROL_URL") or ""
    refuse_when_running(control_url, db_path)

    kept = move_aside(db_path, "database")
    for suffix in ("-wal", "-shm"):
        stale = db_path.with_name(db_path.name + suffix)
        if not stale.exists():
            continue
        if kept is not None:
            # Keep them next to the moved-aside database: uncommitted WAL frames are
            # part of the old snapshot, and SQLite reopens them as <db>.bak-wal.
            target = kept.with_name(kept.name + suffix)
            stale.rename(target)
            print(f"aside: {stale.name} moved to {target.name}")
        else:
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
            extract_blobs(tar, blob_root.parent)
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
