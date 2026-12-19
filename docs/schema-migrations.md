# Schema

Skein keeps its state in one SQLite file. `SCHEMA_VERSION` in
`services/control/src/skein/db.py` is the single source of truth for the shape of that file,
and `PRAGMA user_version` records the shape a database actually has.

This build creates the current schema only. There is no in-place upgrade path:

- A fresh data directory (`PRAGMA user_version = 0`) is initialized from
  `db.CURRENT_SCHEMA` and stamped with `SCHEMA_VERSION` (currently `1`).
- A database with any other `user_version` is refused at startup with a message saying so.
  Discard the old data directory (or restore a backup set into a fresh one) and start again.
- There are no migration steps, no `schema_migrations` table and no schema backup flag.

## Changing the schema

Edit `db.CURRENT_SCHEMA` (and bump `SCHEMA_VERSION` when the shape changes), then add or
update a fresh-schema assertion in `services/control/tests/test_schema.py`. The old data
directory is expected to be discarded; do not add compatibility steps for it.
