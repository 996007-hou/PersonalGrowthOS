"""Read-only startup checks for an existing desktop database, including its WAL."""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from backend.app.maintenance_storage import (
    SCHEMA_TABLE_SQL,
    migration_manifest,
    reference_schema,
    schema_in,
)


class DesktopDataError(RuntimeError):
    """Safe classification for the sidecar; never contains paths or database contents."""

    def __init__(self):
        super().__init__("DESKTOP_DATA_INCOMPATIBLE")


def inspect_desktop_database(path: Path) -> None:
    """Refuse incompatible data before initialization; never migrate or repair it here.

    A normal read-only SQLite connection observes committed WAL records. The
    immutable snapshot connection used for uploaded backups would miss them.
    SQLite may maintain auxiliary shared-memory files while reading a live WAL;
    this check does not promise to freeze arbitrary concurrent external writers.
    """
    try:
        path = Path(path)
        if not path.is_absolute() or path.is_symlink():
            raise DesktopDataError()
        if not path.exists():
            for suffix in ("-wal", "-shm", "-journal"):
                sibling = path.with_name(path.name + suffix)
                if sibling.exists() or sibling.is_symlink():
                    raise DesktopDataError()
            return
        if not path.is_file() or path.stat().st_size < 100:
            raise DesktopDataError()

        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
            deadline = time.monotonic() + 5
            con.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA trusted_schema=OFF")
            con.execute("BEGIN")
            schema = schema_in(con)
            # Check this is the known table before querying anything named by it.
            migration_table = next((row for row in schema if row[1] == "schema_migrations"), None)
            if migration_table != (
                "table",
                "schema_migrations",
                "schema_migrations",
                SCHEMA_TABLE_SQL,
            ):
                raise DesktopDataError()
            known = migration_manifest()
            applied = [
                {"version": row[0], "checksum": row[1]}
                for row in con.execute(
                    "SELECT version,checksum FROM schema_migrations ORDER BY version LIMIT ?",
                    (len(known) + 1,),
                )
            ]
            if not applied or applied != known[: len(applied)]:
                raise DesktopDataError()
            if tuple(schema) != reference_schema(tuple(item["version"] for item in applied)):
                raise DesktopDataError()
            if [row[0] for row in con.execute("PRAGMA quick_check")] != ["ok"]:
                raise DesktopDataError()
            if con.execute("PRAGMA foreign_key_check").fetchone():
                raise DesktopDataError()
    except (OSError, sqlite3.DatabaseError, TypeError, ValueError, KeyError):
        raise DesktopDataError() from None
