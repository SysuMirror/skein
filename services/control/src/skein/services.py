"""Service catalogue.

``name`` is unique. A second upsert with the same name overlays only the non-empty
fields, so an empty string leaves the stored value alone. ``dependencies`` is a JSON
list of strings stored as given: a reference is not resolved to another service.
"""

from __future__ import annotations

import json
import sqlite3
import time

from skein import db

_FIELDS = (
    "id",
    "name",
    "owner",
    "environment",
    "deploy_ref",
    "repo_target",
    "health_check",
    "dependencies",
    "created_at",
    "updated_at",
)


def _row(row: sqlite3.Row) -> dict:
    service = {key: row[key] for key in _FIELDS}
    service["dependencies"] = [item for item in db.json_list(row["dependencies"]) if isinstance(item, str)]
    return service


def _clean_dependencies(dependencies: list[str] | None) -> list[str] | None:
    if dependencies is None:
        return None
    if not isinstance(dependencies, list) or any(
        not isinstance(item, str) for item in dependencies
    ):
        raise ValueError("dependencies must be a list of strings")
    return list(dependencies)


def _require_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("name is required")
    return cleaned


def _select_by_id(conn: sqlite3.Connection, service_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()


def _select_by_name(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM services WHERE name = ?", (name,)).fetchone()


def get_service(conn: sqlite3.Connection, ref: str) -> dict | None:
    """Resolve a service by id, then by name."""
    if not ref:
        return None
    row = _select_by_id(conn, ref)
    if row is None:
        row = _select_by_name(conn, ref)
    return _row(row) if row is not None else None


def list_services(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM services ORDER BY name, id").fetchall()
    return [_row(row) for row in rows]


def _overlay(current: dict, values: dict, dependencies: list[str] | None) -> dict:
    """Non-empty strings replace the stored field. An empty dependency list does not."""
    merged = dict(current)
    for key, value in values.items():
        if not isinstance(value, str) or not value:
            continue
        if key == "name":
            cleaned = value.strip()
            if cleaned:
                merged[key] = cleaned
            continue
        merged[key] = value
    if dependencies:
        merged["dependencies"] = list(dependencies)
    return merged


def _write(
    conn: sqlite3.Connection,
    service_id: str,
    fields: dict,
    *,
    created_at: float,
    updated_at: float,
    insert: bool,
) -> None:
    payload = json.dumps(fields["dependencies"], ensure_ascii=False)
    if insert:
        conn.execute(
            "INSERT INTO services"
            " (id, name, owner, environment, deploy_ref, repo_target, health_check,"
            "  dependencies, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                service_id,
                fields["name"],
                fields["owner"],
                fields["environment"],
                fields["deploy_ref"],
                fields["repo_target"],
                fields["health_check"],
                payload,
                created_at,
                updated_at,
            ),
        )
        return
    conn.execute(
        "UPDATE services SET name = ?, owner = ?, environment = ?, deploy_ref = ?,"
        " repo_target = ?, health_check = ?, dependencies = ?, updated_at = ?"
        " WHERE id = ?",
        (
            fields["name"],
            fields["owner"],
            fields["environment"],
            fields["deploy_ref"],
            fields["repo_target"],
            fields["health_check"],
            payload,
            updated_at,
            service_id,
        ),
    )


def upsert_service(
    conn: sqlite3.Connection,
    *,
    name: str,
    owner: str = "",
    environment: str = "",
    deploy_ref: str = "",
    repo_target: str = "",
    health_check: str = "",
    dependencies: list[str] | None = None,
) -> dict:
    """Create a service or overlay a non-empty change onto the row with this name."""
    cleaned = _require_name(name)
    deps = _clean_dependencies(dependencies)
    now = time.time()
    with db.write_transaction(conn) as tx:
        existing = _select_by_name(tx, cleaned)
        if existing is None:
            service_id = db.new_id()
            fields = {
                "name": cleaned,
                "owner": owner,
                "environment": environment,
                "deploy_ref": deploy_ref,
                "repo_target": repo_target,
                "health_check": health_check,
                "dependencies": deps or [],
            }
            _write(
                tx,
                service_id,
                fields,
                created_at=now,
                updated_at=now,
                insert=True,
            )
        else:
            service_id = str(existing["id"])
            current = _row(existing)
            fields = _overlay(
                current,
                {
                    "name": cleaned,
                    "owner": owner,
                    "environment": environment,
                    "deploy_ref": deploy_ref,
                    "repo_target": repo_target,
                    "health_check": health_check,
                },
                deps,
            )
            _write(
                tx,
                service_id,
                fields,
                created_at=float(current["created_at"]),
                updated_at=now,
                insert=False,
            )
        stored = _select_by_id(tx, service_id)
    if stored is None:
        raise RuntimeError("service disappeared during upsert")
    return _row(stored)


def update_service(
    conn: sqlite3.Connection,
    service_id: str,
    *,
    name: str = "",
    owner: str = "",
    environment: str = "",
    deploy_ref: str = "",
    repo_target: str = "",
    health_check: str = "",
    dependencies: list[str] | None = None,
) -> dict | None:
    """Overlay non-empty fields onto one id. ``None`` when that id does not exist."""
    deps = _clean_dependencies(dependencies)
    now = time.time()
    with db.write_transaction(conn) as tx:
        existing = _select_by_id(tx, service_id)
        if existing is None:
            return None
        current = _row(existing)
        fields = _overlay(
            current,
            {
                "name": name,
                "owner": owner,
                "environment": environment,
                "deploy_ref": deploy_ref,
                "repo_target": repo_target,
                "health_check": health_check,
            },
            deps,
        )
        if fields["name"] != current["name"]:
            taken = tx.execute(
                "SELECT id FROM services WHERE name = ? AND id <> ?",
                (fields["name"], service_id),
            ).fetchone()
            if taken is not None:
                raise ValueError("name already exists")
        _write(
            tx,
            service_id,
            fields,
            created_at=float(current["created_at"]),
            updated_at=now,
            insert=False,
        )
        stored = _select_by_id(tx, service_id)
    if stored is None:
        return None
    return _row(stored)


__all__ = ["get_service", "list_services", "update_service", "upsert_service"]
