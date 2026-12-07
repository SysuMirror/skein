"""Control-plane overview for the console and troubleshooting; read-only."""

from __future__ import annotations

import sqlite3


def _group(conn: sqlite3.Connection, sql: str) -> dict[str, int]:
    return {str(row[0]): int(row[1]) for row in conn.execute(sql)}


def summary(conn: sqlite3.Connection) -> dict:
    return {
        "triggers": {
            "total": conn.execute("SELECT COUNT(*) FROM triggers").fetchone()[0],
            "by_state": _group(conn, "SELECT state, COUNT(*) FROM triggers GROUP BY state"),
        },
        "threads": conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0],
        "tickets": {
            "total": conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0],
            "by_status": _group(conn, "SELECT status, COUNT(*) FROM tickets GROUP BY status"),
        },
        "workers": {
            "by_state": _group(conn, "SELECT state, COUNT(*) FROM workers GROUP BY state"),
        },
        "verifications": {
            "by_state": _group(
                conn, "SELECT state, COUNT(*) FROM verifications GROUP BY state"
            ),
        },
        "router": {
            "turns": conn.execute("SELECT COUNT(*) FROM router_turns").fetchone()[0],
            "pending_decisions": conn.execute(
                "SELECT COUNT(*) FROM routing_decisions WHERE state = 'pending_human'"
            ).fetchone()[0],
        },
        "outbox": {
            "by_state": _group(conn, "SELECT state, COUNT(*) FROM outbox GROUP BY state"),
        },
    }
