"""Checked forward migrations and short, explicit SQLite transactions."""

import hashlib
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

MIGRATIONS = Path(__file__).with_name("migrations")


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection:
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if tables and "schema_migrations" not in tables:
                raise RuntimeError("Unrecognized database; refusing to overwrite it")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"
            )
            applied = dict(connection.execute("SELECT version, checksum FROM schema_migrations"))
            scripts = {path.stem: path for path in sorted(MIGRATIONS.glob("*.sql"))}
            if applied.keys() - scripts.keys():
                raise RuntimeError("Database schema is newer than this application")
            for version, checksum in applied.items():
                if hashlib.sha256(scripts[version].read_bytes()).hexdigest() != checksum:
                    raise RuntimeError("Previously applied migration was modified")
            if set(applied) != set(list(scripts)[: len(applied)]):
                raise RuntimeError("Database migrations are not a complete ordered prefix")
            pending = scripts.keys() - applied.keys()
            if pending and applied:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
                with sqlite3.connect(self.path.with_suffix(f".upgrade-{stamp}.sqlite3")) as backup:
                    connection.backup(backup)
            if pending:
                try:
                    sql = "\n".join(
                        scripts[version].read_text("utf-8") for version in sorted(pending)
                    )
                    connection.executescript("BEGIN IMMEDIATE;\n" + sql)
                    for version in sorted(pending):
                        path = scripts[version]
                        connection.execute(
                            "INSERT INTO schema_migrations VALUES (?, ?, ?)",
                            (version, hashlib.sha256(path.read_bytes()).hexdigest(), utc_now()),
                        )
                    if connection.execute("PRAGMA foreign_key_check").fetchone():
                        raise RuntimeError("Migration foreign-key check failed")
                    if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise RuntimeError("Migration integrity check failed")
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise

    @contextmanager
    def read(self):
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            yield connection
        finally:
            connection.rollback()
            connection.close()

    @contextmanager
    def write(self):
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def revision(self) -> int:
        with self.read() as connection:
            return connection.execute("SELECT revision FROM app_state WHERE id=1").fetchone()[0]
