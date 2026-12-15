"""Restore drill for backup-skein.sh backup sets (deploy/scripts/restore-skein.py).

The backup format is reproduced here with the standard library (SQLite online backup,
tar of the blob directory, sha256 manifest) so the drill runs offline and cross-platform;
the restore script itself is exercised as a subprocess, exactly as an operator would.
"""

from __future__ import annotations

import hashlib
import io
import socket
import sqlite3
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from skein import db

REPO_ROOT = Path(__file__).resolve().parents[3]
RESTORE = REPO_ROOT / "deploy" / "scripts" / "restore-skein.py"


def _seed(conn: sqlite3.Connection, blob_root: Path) -> None:
    now = 1_700_000_000.0
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES ('th1', 'community', 'post:1', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO tickets (id, code, thread_id, title, source, external_id, status,"
        " created_at, updated_at)"
        " VALUES ('tk1', 'SK-0001', 'th1', 'Fix it', 'community', 'post:1', 'done', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO workers (id, node_id, repo_target, ticket_id, thread_id, state,"
        " last_seen, created_at, updated_at)"
        " VALUES ('w1', 'n1', 'app', 'tk1', 'th1', 'idle', ?, ?, ?)",
        (now, now, now),
    )
    sha = hashlib.sha256(b"transcript-bytes").hexdigest()
    (blob_root / sha[:2]).mkdir(parents=True, exist_ok=True)
    (blob_root / sha[:2] / sha[2:]).write_bytes(b"transcript-bytes")
    conn.execute(
        "INSERT INTO transcript_turns (worker_id, ticket_id, turn_index, sha256, bytes,"
        " created_at) VALUES ('w1', 'tk1', 1, ?, ?, ?)",
        (sha, len(b"transcript-bytes"), now),
    )
    conn.commit()


def make_backup(tmp_path: Path, stamp: str = "20261207-030000") -> Path:
    """A backup set in the shape backup-skein.sh writes: db + blob tar + sha256 manifest."""
    live = tmp_path / f"live-{stamp}"
    blob_root = live / "blobs"
    blob_root.mkdir(parents=True)
    conn = db.connect(live / "skein.db")
    db.migrate(conn)
    _seed(conn, blob_root)
    conn.close()

    backups = tmp_path / "backups"
    backups.mkdir(exist_ok=True)
    out_db = backups / f"skein-{stamp}.db"
    source = sqlite3.connect(live / "skein.db")
    target = sqlite3.connect(out_db)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()

    tar_path = backups / f"skein-{stamp}.blobs.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(blob_root, arcname="blobs")

    manifest = backups / f"skein-{stamp}.sha256"
    lines = []
    for path in (out_db, tar_path):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {path.name}")
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return backups


def run_restore(backups: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(RESTORE), "--backup-dir", str(backups), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def test_restore_replaces_the_database_and_moves_the_old_one_aside(tmp_path):
    backups = make_backup(tmp_path)
    live = tmp_path / "live"
    live.mkdir()
    # A different current database exists and is not locked.
    (live / "skein.db").write_bytes(b"an older, corrupt-looking database")

    done = run_restore(backups, "--db", str(live / "skein.db"), "--blob-root", str(live / "blobs"))
    assert done.returncode == 0, done.stdout + done.stderr

    conn = sqlite3.connect(live / "skein.db")
    assert conn.execute("SELECT code FROM tickets").fetchone()[0] == "SK-0001"
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    sha = conn.execute("SELECT sha256 FROM transcript_turns").fetchone()[0]
    conn.close()
    kept = sorted(live.glob("skein.db.pre-restore-*.bak"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"an older, corrupt-looking database"
    blob = live / "blobs" / sha[:2] / sha[2:]
    assert blob.read_bytes() == b"transcript-bytes"


def test_restore_refuses_a_tampered_backup(tmp_path):
    backups = make_backup(tmp_path)
    db_file = min(backups.glob("skein-*.db"))
    db_file.write_bytes(db_file.read_bytes() + b"tampered")

    done = run_restore(backups, "--db", str(tmp_path / "skein.db"))
    assert done.returncode == 3
    assert "checksum mismatch" in done.stderr
    assert not (tmp_path / "skein.db").exists()


def test_restore_refuses_while_the_control_plane_answers(tmp_path):
    backups = make_backup(tmp_path)

    class Ready(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args: object) -> None:
            pass

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = HTTPServer(("127.0.0.1", port), Ready)
    try:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        done = run_restore(
            backups,
            "--db",
            str(tmp_path / "skein.db"),
            "--control-url",
            f"http://127.0.0.1:{port}",
        )
    finally:
        server.shutdown()
    assert done.returncode == 4
    assert "stop it before restoring" in done.stderr
    assert not (tmp_path / "skein.db").exists()


def test_restore_refuses_a_backup_missing_a_sampled_blob(tmp_path):
    backups = make_backup(tmp_path)
    stamp = min(path.name for path in backups.glob("skein-*.db"))[len("skein-") : -len(".db")]
    # Rewrite the tarball without any blob, and re-checksum the manifest entry.
    empty = io.BytesIO()
    with tarfile.open(fileobj=empty, mode="w:gz") as tar:
        info = tarfile.TarInfo("blobs")
        info.type = tarfile.DIRTYPE
        tar.addfile(info)
    tar_path = backups / f"skein-{stamp}.blobs.tar.gz"
    tar_path.write_bytes(empty.getvalue())
    manifest = backups / f"skein-{stamp}.sha256"
    digest = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    db_name = f"skein-{stamp}.db"
    manifest.write_text(
        f"{hashlib.sha256((backups / db_name).read_bytes()).hexdigest()}  {db_name}\n"
        f"{digest}  {tar_path.name}\n",
        encoding="utf-8",
    )

    done = run_restore(backups, "--db", str(tmp_path / "skein.db"))
    assert done.returncode == 3
    assert "missing" in done.stderr and "blob" in done.stderr


def test_restore_picks_the_newest_backup_by_default(tmp_path):
    make_backup(tmp_path, stamp="20261206-030000")
    make_backup(tmp_path, stamp="20261207-030000")
    live = tmp_path / "live"
    live.mkdir()

    done = run_restore(tmp_path / "backups", "--db", str(live / "skein.db"))
    assert done.returncode == 0, done.stderr
    assert "skein-20261207-030000.db" in done.stdout


def test_restore_reports_a_missing_manifest(tmp_path):
    backups = make_backup(tmp_path)
    for manifest in backups.glob("skein-*.sha256"):
        manifest.unlink()
    done = run_restore(backups, "--db", str(tmp_path / "skein.db"))
    assert done.returncode == 3
    assert "manifest" in done.stderr


def test_restore_refuses_a_database_held_open_without_a_control_url(tmp_path):
    """A running control plane holds the WAL database open; the drill must notice.

    The documented drill command passes no --control-url, and an idle WAL connection
    holds no lock a BEGIN would see — the probe has to ask SQLite for exclusive access.
    """
    backups = make_backup(tmp_path)
    live = tmp_path / "live"
    live.mkdir()
    holder = db.connect(live / "skein.db")
    db.migrate(holder)
    holder.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES ('held', 'community', 'held', 1, 1)"
    )
    try:
        done = run_restore(backups, "--db", str(live / "skein.db"))
    finally:
        holder.close()
    assert done.returncode == 4, done.stdout + done.stderr
    assert "in use" in done.stderr
    # Nothing was touched: the held database still carries its row.
    conn = sqlite3.connect(live / "skein.db")
    try:
        assert conn.execute("SELECT COUNT(*) FROM threads WHERE id = 'held'").fetchone()[0] == 1
    finally:
        conn.close()
    assert not list(live.glob("skein.db.pre-restore-*"))


def test_restore_refuses_an_empty_manifest(tmp_path):
    backups = make_backup(tmp_path)
    for manifest in backups.glob("skein-*.sha256"):
        manifest.write_text("\n\n", encoding="utf-8")
    done = run_restore(backups, "--db", str(tmp_path / "skein.db"))
    assert done.returncode == 3
    assert "empty" in done.stderr
    assert not (tmp_path / "skein.db").exists()


def test_restore_refuses_a_manifest_that_does_not_cover_the_backup(tmp_path):
    backups = make_backup(tmp_path)
    unrelated = backups / "unrelated.txt"
    unrelated.write_text("not part of the backup", encoding="utf-8")
    manifest = min(backups.glob("skein-*.sha256"))
    manifest.write_text(
        f"{hashlib.sha256(unrelated.read_bytes()).hexdigest()}  unrelated.txt\n",
        encoding="utf-8",
    )
    done = run_restore(backups, "--db", str(tmp_path / "skein.db"))
    assert done.returncode == 3
    assert "does not cover" in done.stderr
    assert not (tmp_path / "skein.db").exists()


def test_restore_refuses_a_truncated_manifest(tmp_path):
    backups = make_backup(tmp_path)
    manifest = min(backups.glob("skein-*.sha256"))
    manifest.write_text(manifest.read_text(encoding="utf-8") + "deadbeef\n", encoding="utf-8")
    done = run_restore(backups, "--db", str(tmp_path / "skein.db"))
    assert done.returncode == 3
    assert "malformed manifest" in done.stderr
    assert not (tmp_path / "skein.db").exists()


def test_restore_keeps_a_crashed_wal_snapshot_openable(tmp_path):
    """A control plane that died left committed rows in the WAL; the moved-aside
    snapshot must still open with those rows — nothing may be dropped on the floor."""
    backups = make_backup(tmp_path)
    live = tmp_path / "live"
    live.mkdir()
    persistent = (
        "import os, sqlite3, sys\n"
        "conn = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "conn.execute('PRAGMA journal_mode=WAL')\n"
        "conn.execute('CREATE TABLE marker (x)')\n"
        "conn.execute('INSERT INTO marker VALUES (1)')\n"
        "os._exit(0)\n"  # crash: no clean close, the WAL keeps the commit
    )
    subprocess.run([sys.executable, "-c", persistent, str(live / "skein.db")], check=True)
    assert (live / "skein.db-wal").exists()

    done = run_restore(backups, "--db", str(live / "skein.db"))
    assert done.returncode == 0, done.stdout + done.stderr

    kept = sorted(live.glob("skein.db.pre-restore-*.bak"))
    assert len(kept) == 1
    conn = sqlite3.connect(kept[0])
    try:
        assert conn.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 1
    finally:
        conn.close()
    conn = sqlite3.connect(live / "skein.db")
    assert conn.execute("SELECT code FROM tickets").fetchone()[0] == "SK-0001"
    conn.close()


def _restore_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("restore_skein", RESTORE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tar_with(tmp_path: Path, infos) -> tuple[tarfile.TarFile, Path]:
    path = tmp_path / "members.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for info in infos:
            tar.addfile(info, io.BytesIO(b"data") if info.isfile() else None)
    return tarfile.open(path, "r:gz"), path


def test_blob_extraction_refuses_links_and_traversal(tmp_path):
    module = _restore_module()
    link = tarfile.TarInfo("blobs/link")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    evil = tarfile.TarInfo("../escaped")
    top = tarfile.TarInfo("blobs/file")
    top.size = 4
    for infos in ([link, top], [evil, top], [link]):
        tar, path = _tar_with(tmp_path, infos)
        try:
            with pytest.raises(SystemExit) as caught:
                module.extract_blobs(tar, tmp_path / "out")
            assert caught.value.code == 3
        finally:
            tar.close()
            path.unlink()


def test_blob_extraction_validates_members_without_the_filter_parameter(tmp_path, monkeypatch):
    """Python 3.10.0–3.11.3 have no filter=; validated plain extraction is the fallback."""
    module = _restore_module()
    monkeypatch.setattr(module, "_EXTRACT_FILTER_SUPPORTED", False)
    good = tarfile.TarInfo("blobs/aa/bb")
    good.size = 4
    directories = tarfile.TarInfo("blobs")
    directories.type = tarfile.DIRTYPE
    tar, _path = _tar_with(tmp_path, [directories, good])
    try:
        module.extract_blobs(tar, tmp_path / "out")
    finally:
        tar.close()
    assert (tmp_path / "out" / "blobs" / "aa" / "bb").read_bytes() == b"data"


def test_blob_extraction_fallback_normalizes_member_modes(tmp_path, monkeypatch):
    """Without filter=, archived modes must not survive: directories stay traversable
    and files lose setuid/world-write bits, mirroring the data filter's rules."""
    module = _restore_module()
    monkeypatch.setattr(module, "_EXTRACT_FILTER_SUPPORTED", False)
    directory = tarfile.TarInfo("blobs")
    directory.type = tarfile.DIRTYPE
    directory.mode = 0o644  # no owner execute: plain extractall cannot create children
    script = tarfile.TarInfo("blobs/run.sh")
    script.size = 4
    script.mode = 0o4777
    data = tarfile.TarInfo("blobs/data.json")
    data.size = 4
    data.mode = 0o666
    tar, _path = _tar_with(tmp_path, [directory, script, data])
    try:
        module.extract_blobs(tar, tmp_path / "out")
        modes = {member.name: member.mode for member in tar.getmembers()}
    finally:
        tar.close()
    assert modes == {"blobs": 0o755, "blobs/run.sh": 0o755, "blobs/data.json": 0o644}
    assert (tmp_path / "out" / "blobs" / "data.json").read_bytes() == b"data"
