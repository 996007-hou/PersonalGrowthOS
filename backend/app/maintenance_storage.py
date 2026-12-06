"""Validated SQLite snapshots and a transactional, in-place restore.

No user supplied SQL is executed. A restored database keeps the current schema;
only rows from a checked, current-schema snapshot replace the current rows.
"""

import hashlib
import json
import math
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from backend.app.database import MIGRATIONS, Database, utc_now
from backend.app.errors import AppError
from backend.app.service import canonical

MAX_DATABASE_BYTES = 64 * 1024 * 1024
MAX_REVISION = 2**53 - 2
SCHEMA_TABLE_SQL = (
    "CREATE TABLE schema_migrations "
    "(version TEXT PRIMARY KEY, checksum TEXT NOT NULL, applied_at TEXT NOT NULL)"
)


def invalid(reason: str) -> AppError:
    return AppError(
        "BACKUP_INVALID", "备份未通过完整性校验，当前资料保持。", 422, {"reason": reason}
    )


def strict_json(value: str):
    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = item
        return result

    def constant(_value):
        raise ValueError("non-finite JSON number")

    def finite_number(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError("non-finite JSON number")
        return result

    return json.loads(
        value, object_pairs_hook=pairs, parse_constant=constant, parse_float=finite_number
    )


def migration_manifest() -> list[dict]:
    return [
        {"version": script.stem, "checksum": hashlib.sha256(script.read_bytes()).hexdigest()}
        for script in sorted(MIGRATIONS.glob("*.sql"))
    ]


def schema_in(connection) -> list[tuple]:
    return [
        tuple(row)
        for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
        )
    ]


@lru_cache(maxsize=16)
def reference_schema(versions: tuple[str, ...]) -> tuple[tuple, ...]:
    with closing(sqlite3.connect(":memory:")) as reference:
        reference.execute(SCHEMA_TABLE_SQL)
        for version in versions:
            reference.executescript((MIGRATIONS / (version + ".sql")).read_text("utf-8"))
        return tuple(schema_in(reference))


def _known_schema(connection) -> tuple[list[dict], list[tuple]]:
    schema = schema_in(connection)
    migration_table = next((row for row in schema if row[1] == "schema_migrations"), None)
    if migration_table != ("table", "schema_migrations", "schema_migrations", SCHEMA_TABLE_SQL):
        raise invalid("schema")
    actual = [
        {"version": row[0], "checksum": row[1]}
        for row in connection.execute(
            "SELECT version,checksum FROM schema_migrations ORDER BY version"
        )
    ]
    known = migration_manifest()
    if not actual or len(actual) > len(known) or actual != known[: len(actual)]:
        raise invalid("migrations")
    if tuple(schema) != reference_schema(tuple(item["version"] for item in actual)):
        raise invalid("schema")
    return actual, schema


def _json_shape(table: str, column: str, value):
    list_columns = {"options_json", "missing_fields_json", "notes_json"}
    if column in list_columns:
        if not isinstance(value, list):
            raise invalid("business_json")
    elif (column.endswith("_json") or column == "undo_patch") and value is not None \
            and not isinstance(value, dict):
        raise invalid("business_json")
    if table == "plan_versions" and column == "snapshot_json":
        if not isinstance(value, dict) or not all(
            isinstance(value.get(key), list) for key in ("tasks", "allocations")
        ):
            raise invalid("plan_snapshot")


def _business_links(connection, tables: set[str]) -> None:
    for table in ("records", "fact_events"):
        if table in tables and connection.execute(
            f'SELECT 1 FROM "{table}" r JOIN tasks t ON t.id=r.task_id '
            "WHERE r.goal_id IS NULL OR r.goal_id<>t.goal_id LIMIT 1"
        ).fetchone():
            raise invalid("task_goal")
    if "memories" in tables:
        if connection.execute(
            "SELECT 1 FROM memories m JOIN fact_events f ON f.id=m.source_fact_id "
            "WHERE f.record_id<>m.source_record_id LIMIT 1"
        ).fetchone():
            raise invalid("memory_source")
        if connection.execute(
            "SELECT 1 FROM memory_versions v JOIN memories m ON m.id=v.memory_id "
            "JOIN fact_events f ON f.id=m.source_fact_id "
            "WHERE v.scope='goal' AND (f.goal_id IS NULL OR v.goal_id<>f.goal_id) LIMIT 1"
        ).fetchone():
            raise invalid("memory_goal")
        if connection.execute(
            "SELECT 1 FROM memories m LEFT JOIN memory_versions v "
            "ON v.memory_id=m.id AND v.version=m.current_version "
            "WHERE v.memory_id IS NULL OR (m.state='confirmed' AND v.redacted<>0) LIMIT 1"
        ).fetchone():
            raise invalid("memory_version")
        original = " OR v.original_misunderstanding IS NOT NULL" if any(
            row[1] == "original_misunderstanding"
            for row in connection.execute("PRAGMA table_info(memory_versions)")
        ) else ""
        if connection.execute(
            "SELECT 1 FROM memories m JOIN memory_versions v ON v.memory_id=m.id "
            "WHERE m.state='deleted' AND (v.redacted<>1 OR v.content IS NOT NULL "
            f"OR v.context IS NOT NULL{original}) LIMIT 1"
        ).fetchone():
            raise invalid("memory_redaction")
    if "milestone_evidence" in tables and connection.execute(
        "SELECT 1 FROM milestone_evidence e JOIN milestones m ON m.id=e.milestone_id "
        "JOIN fact_events f ON f.id=e.fact_id "
        "WHERE f.goal_id IS NULL OR f.goal_id<>m.goal_id LIMIT 1"
    ).fetchone():
        raise invalid("evidence_goal")
    if "records" in tables and len(migration_manifest()) >= 5:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(records)")}
        if "supersedes_record_id" in columns:
            parents = dict(connection.execute("SELECT id,supersedes_record_id FROM records"))
            finished = set()
            for record_id in parents:
                visiting = set()
                while record_id is not None and record_id not in finished:
                    if record_id in visiting:
                        raise invalid("record_cycle")
                    visiting.add(record_id)
                    record_id = parents[record_id]
                finished.update(visiting)
    task_goals = dict(connection.execute("SELECT id,goal_id FROM tasks"))
    for plan in connection.execute("SELECT goal_id,snapshot_json FROM plan_versions"):
        snapshot = strict_json(plan[1])
        snapshot_tasks = snapshot.get("tasks")
        if not isinstance(snapshot_tasks, list) or any(
            not isinstance(item, dict) or task_goals.get(item.get("id")) != plan[0]
            for item in snapshot_tasks
        ):
            raise invalid("plan_task")
        for item in snapshot.get("allocations", []):
            if not isinstance(item, dict) or task_goals.get(item.get("task_id")) != plan[0]:
                raise invalid("plan_allocation")
    if connection.execute(
        "SELECT 1 FROM goals WHERE current_plan_version_id IS NULL LIMIT 1"
    ).fetchone():
        raise invalid("goal_plan")


def inspect_connection(connection) -> dict:
    migrations, schema = _known_schema(connection)
    if [row[0] for row in connection.execute("PRAGMA integrity_check")] != ["ok"]:
        raise invalid("integrity")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise invalid("foreign_keys")
    states = connection.execute("SELECT id,revision FROM app_state").fetchall()
    if len(states) != 1 or states[0][0] != 1 or type(states[0][1]) is not int:
        raise invalid("app_state")
    revision = states[0][1]
    if not 0 <= revision <= MAX_REVISION:
        raise invalid("revision")
    tables = {row[1] for row in schema if row[0] == "table"}
    fingerprint = hashlib.sha256(canonical(schema).encode("utf-8"))
    counts = {}
    for table in sorted(tables):
        columns = list(connection.execute(f'PRAGMA table_info("{table}")'))
        encoded_rows = []
        for row in connection.execute(f'SELECT * FROM "{table}"'):
            for column, value in zip(columns, row, strict=True):
                if value is None:
                    if column[3] or column[5]:
                        raise invalid("column_type")
                    continue
                if (column[2] == "INTEGER" and type(value) is not int) or (
                    column[2] == "TEXT" and not isinstance(value, str)
                ):
                    raise invalid("column_type")
                if column[1].endswith("_json") or column[1] == "undo_patch":
                    _json_shape(table, column[1], strict_json(value))
            encoded_rows.append(canonical(list(row)))
        counts[table] = len(encoded_rows)
        fingerprint.update(canonical([table, sorted(encoded_rows)]).encode("utf-8"))
    _business_links(connection, tables)
    return {"revision": revision, "content_digest": fingerprint.hexdigest(),
            "schema_version": len(migrations), "migrations": migrations, "counts": counts}


@contextmanager
def checked_connection(path: Path):
    if (
        path.is_symlink() or not path.is_file()
        or not 100 <= path.stat().st_size <= MAX_DATABASE_BYTES
    ):
        raise invalid("size_or_path")
    # Uploads are single-file snapshots, never adjacent WAL/journal files.
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    deadline = time.monotonic() + 8
    connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    try:
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA query_only=ON")
        yield connection
    except (sqlite3.DatabaseError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        raise invalid("content") from None
    finally:
        connection.close()


def inspect_snapshot(path: Path) -> dict:
    with checked_connection(path) as connection:
        return inspect_connection(connection)


def copy_snapshot(source, target) -> None:
    deadline = time.monotonic() + 8

    def progress(_status, _remaining, _total):
        if time.monotonic() > deadline:
            raise TimeoutError("snapshot deadline")

    source.backup(target, pages=256, progress=progress, sleep=0.02)


class MaintenanceStorage:
    def __init__(self, database: Database):
        self.database = database
        self.last_applied_operation_id: str | None = None

    def current(self) -> dict:
        with self.database.read() as connection:
            return inspect_connection(connection)

    def snapshot(self, destination: Path) -> dict:
        if destination.exists() or destination.is_symlink():
            raise AppError("BACKUP_FAILED", "未能创建新的备份文件，当前资料保持。", 503)
        with self.database.read() as connection, closing(sqlite3.connect(destination)) as target:
            copy_snapshot(connection, target)
        with destination.open("r+b") as stream:
            os.fsync(stream.fileno())
        return inspect_snapshot(destination)

    def restore(
        self, candidate: Path, *, expected_digest: str, expected_revision: int,
        expected_candidate_digest: str,
        operation_id: str, request_key: str, request_hash: str, safety_path: Path,
    ) -> dict:
        # Ids used in the durable action marker must be opaque, never filenames.
        UUID(operation_id)
        if candidate.resolve() == self.database.path.resolve():
            raise invalid("live_source")
        candidate_info = inspect_snapshot(candidate)
        if candidate_info["content_digest"] != expected_candidate_digest:
            raise invalid("candidate_changed")
        if candidate_info["schema_version"] != len(migration_manifest()):
            raise invalid("upgrade_required")
        if safety_path.exists() or safety_path.is_symlink():
            raise AppError("BACKUP_FAILED", "安全副本文件已存在，请重新核对。", 409)
        with closing(sqlite3.connect(
            self.database.path, isolation_level=None, timeout=2, uri=True,
        )) as connection:
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("PRAGMA trusted_schema=OFF")
            deadline = time.monotonic() + 12
            connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            connection.execute("ATTACH DATABASE ? AS restore_source", (
                candidate.resolve().as_uri() + "?mode=ro&immutable=1",
            ))
            try:
                connection.execute("BEGIN")
                before = inspect_connection(connection)
                if (
                    before["revision"] != expected_revision
                    or before["content_digest"] != expected_digest
                ):
                    raise AppError(
                        "RESTORE_STALE", "当前资料已变化，请重新校验备份并核对恢复范围。", 409
                    )
                # A read transaction pins this exact safety snapshot until the
                # write lock is acquired. Another writer can cause BUSY, never a
                # silent overwrite of changes between preview and restore.
                with closing(sqlite3.connect(safety_path)) as safety:
                    copy_snapshot(connection, safety)
                if inspect_snapshot(safety_path)["content_digest"] != expected_digest:
                    raise AppError("BACKUP_FAILED", "安全副本未能核对，当前资料保持。", 503)
                with safety_path.open("r+b") as stream:
                    os.fsync(stream.fileno())
                schema = schema_in(connection)
                triggers = [row for row in schema if row[0] == "trigger"]
                for row in triggers:
                    connection.execute(f'DROP TRIGGER "{row[1]}"')
                tables = sorted(row[1] for row in schema if row[0] == "table")
                for table in tables:
                    connection.execute(f'DELETE FROM main."{table}"')
                    connection.execute(
                        f'INSERT INTO main."{table}" SELECT * FROM restore_source."{table}"'
                    )
                after_revision = max(expected_revision, candidate_info["revision"]) + 1
                result = {"operation_id": operation_id, "action_id": operation_id,
                          "state": "applied", "revision": after_revision,
                          "backup_revision": candidate_info["revision"],
                          "safety_filename": safety_path.name,
                          "candidate_digest": candidate_info["content_digest"]}
                if connection.execute("SELECT 1 FROM actions WHERE request_key=? OR id=?", (
                    request_key, operation_id,
                )).fetchone():
                    raise AppError(
                        "IDEMPOTENCY_CONFLICT", "请求标识与备份中的历史操作重复，请重新核对。", 409
                    )
                connection.execute("UPDATE app_state SET revision=? WHERE id=1", (after_revision,))
                connection.execute("INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?)", (
                    operation_id, request_key, request_hash, "data_restore", expected_revision,
                    after_revision, canonical(result), None, utc_now(),
                ))
                for row in triggers:
                    connection.execute(row[3])
                inspected = inspect_connection(connection)
                if inspected["revision"] != after_revision:
                    raise invalid("restore_revision")
                connection.commit()
                self.last_applied_operation_id = operation_id
                return result
            except BaseException:
                connection.rollback()
                raise

    def applied(self, operation_id: str, request_hash: str) -> dict | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT request_hash,kind,result_json FROM actions WHERE id=?", (operation_id,)
            ).fetchone()
            if row and row[0] == request_hash and row[1] == "data_restore":
                return strict_json(row[2])
        return None
