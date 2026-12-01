"""CLI: management commands are HTTP clients authenticated by the master token."""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest
import uvicorn
from helpers import TOKEN, make_app

import skein.__main__ as entry
from skein import __version__, cli


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def start(app, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="off")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    assert server.started
    return server, thread


def stop(server: uvicorn.Server, thread: threading.Thread) -> None:
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture()
def control(tmp_path):
    rig = make_app(tmp_path, name="cli.db")
    port = free_port()
    server, thread = start(rig.client.app, port)
    yield f"http://127.0.0.1:{port}"
    stop(server, thread)
    rig.conn.close()


class Printer:
    def __init__(self):
        self.lines: list = []
        self.errors: list = []

    def out(self, data) -> None:
        self.lines.append(data)

    def err(self, message: str) -> None:
        self.errors.append(message)

    def last(self):
        return self.lines[-1]


def run(printer: Printer, *args: str) -> int:
    return cli.run(list(args), out=printer.out, err=printer.err)


def test_connector_commands_talk_to_the_control_plane(control, monkeypatch):
    monkeypatch.setenv("SKEIN_TOKEN", TOKEN)
    monkeypatch.setenv("SKEIN_CONTROL_URL", control)
    printer = Printer()

    assert run(printer, "connector", "key") == 0
    assert printer.last().startswith("skein_ct_")

    assert run(printer, "connector", "issue", "--name", "Inbox-Bot", "--purpose", "webhook inbox") == 0
    issued = printer.last()
    assert issued["connector"]["name"] == "inbox-bot"
    assert issued["key"].startswith("skein_ct_")

    assert run(printer, "connector", "list") == 0
    assert "key" not in json.dumps(printer.last())

    assert run(printer, "connector", "rotate", "inbox-bot") == 0
    rotated = printer.last()
    assert rotated["key"] != issued["key"]
    assert rotated["connector"]["id"] == issued["connector"]["id"]

    assert run(printer, "connector", "callback", "inbox-bot", "--url", "https://bot.example.com/hook") == 0
    assert printer.last()["callback_secret"].startswith("whsec_")

    assert run(printer, "connector", "revoke", "inbox-bot") == 0
    assert printer.last()["connector"]["revoked_at"] is not None
    assert run(printer, "connector", "rotate", "inbox-bot") == 1
    assert "revoked" in printer.errors[-1]


def test_node_token_commands_talk_to_the_control_plane(control, monkeypatch):
    monkeypatch.setenv("SKEIN_TOKEN", TOKEN)
    monkeypatch.setenv("SKEIN_CONTROL_URL", control)
    printer = Printer()
    assert run(printer, "node", "issue", "--node-id", "n9") == 0
    issued = printer.last()
    assert issued["token"].startswith("snt_")
    assert issued["node_id"] == "n9"
    assert run(printer, "node", "list") == 0
    assert any(item["node_id"] == "n9" for item in printer.last())
    assert run(printer, "node", "rotate", "--node-id", "n9") == 0
    rotated = printer.last()
    assert rotated["token"] != issued["token"]
    assert run(printer, "node", "revoke", rotated["id"]) == 0
    assert printer.last()["revoked"] is True


def test_cli_needs_the_master_token(monkeypatch):
    monkeypatch.delenv("SKEIN_TOKEN", raising=False)
    printer = Printer()
    assert run(printer, "connector", "list") == 1
    assert printer.errors == [
        "SKEIN_TOKEN is not set (it authenticates you to the control plane)"
    ]


def test_cli_reports_what_the_control_plane_said(control, monkeypatch):
    monkeypatch.setenv("SKEIN_TOKEN", "not-the-token")
    monkeypatch.setenv("SKEIN_CONTROL_URL", control)
    printer = Printer()
    assert run(printer, "connector", "list") == 1
    assert printer.errors == ["HTTP 401: invalid_token"]


def test_cli_reports_an_unreachable_control_plane(monkeypatch):
    monkeypatch.setenv("SKEIN_TOKEN", TOKEN)
    monkeypatch.setenv("SKEIN_CONTROL_URL", f"http://127.0.0.1:{free_port()}")
    printer = Printer()
    assert run(printer, "connector", "list") == 1
    assert printer.errors[-1].startswith("cannot reach the control plane at ")


def test_entry_point_dispatches(capsys):
    entry.main(["version"])
    assert capsys.readouterr().out.strip() == f"skein {__version__}"
    entry.main(["--help"])
    assert "python -m skein" in capsys.readouterr().out
    with pytest.raises(SystemExit) as excinfo:
        entry.main(["wat"])
    assert excinfo.value.code == 2
    assert "unknown command: wat" in capsys.readouterr().err
