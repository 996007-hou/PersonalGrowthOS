"""Readable export, consistent ZIP backup, verified restore preview and orchestration.

Business tables are written only through MaintenanceStorage.restore. This module
owns file formats, strict ZIP/manifest checks, staged old-schema upgrades,
preview binding, durable receipts and artifact metadata under the maintenance
directory next to the database file.

Durability and honesty rules (R1 §2 / review 2026-10-16):
- Every durable file is flushed + fsynced before it is atomically published.
- The committed ``data_restore`` action is the authoritative applied marker. A
  restore is reported applied whenever that marker exists; a later I/O or
  receipt failure never turns a committed restore into "failed" and never
  re-applies it.
- The pre-restore safety copy keeps its original SQLite file and is published
  as a two-member ZIP artifact via a deterministic, idempotent registration.
"""

import hashlib
import io
import json
import os
import re
import sqlite3
import time
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from backend.app.database import Database, utc_now
from backend.app.errors import AppError
from backend.app.maintenance_models import (
    APP_VERSION,
    BACKUP_FORMAT,
    EXPORT_FORMAT,
    FORMAT_VERSION,
    MAX_ACTIVE_STAGINGS,
    MAX_COMPRESSION_RATIO,
    MAX_DATABASE_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_UPLOAD_BYTES,
    PAGE_SIZE,
    PREVIEW_SECONDS,
    Artifact,
    BackupRequest,
    ExportRequest,
    RestoreConfirmRequest,
)
from backend.app.maintenance_storage import (
    MAX_REVISION,
    MaintenanceStorage,
    inspect_snapshot,
    migration_manifest,
    strict_json,
)
from backend.app.maintenance_storage import (
    invalid as backup_invalid,
)
from backend.app.memory_service import current_memory
from backend.app.service import digest

MANIFEST_KEYS = {
    "format", "format_version", "created_at", "app_version", "database_bytes",
    "database_sha256", "schema_version", "migrations", "revision", "counts",
}
CONFIRM_ROUTE = "/api/maintenance/restores"
EXPORT_ROUTE = "/api/maintenance/export"
BACKUP_ROUTE = "/api/maintenance/backup"
PREVIEW_ROUTE = "/api/maintenance/restore-preview"
SAFETY_NAMESPACE = uuid5(UUID("3d9f0922-2b6a-4a5e-9a71-6b0a4d1e5f01"), "PersonalGrowthOS")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ZIP_READ_ERRORS = (
    zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError,
    zlib.error, ValueError,
)


def _row(row, columns: tuple[str, ...]) -> dict:
    return dict(zip(columns, row, strict=True))


class MaintenanceService:
    def __init__(self, database: Database, storage: MaintenanceStorage) -> None:
        self.database = database
        self.storage = storage
        # Process identity: preview bindings never survive a restart.
        self.epoch = uuid4().hex
        self.root = database.path.parent / "maintenance"

    # ------------------------------------------------------- files on the side

    def _dir(self, name: str) -> Path:
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _now() -> float:
        return time.time()

    @staticmethod
    def _publish(path: Path, data: bytes | str) -> None:
        """Durably write ``data`` and atomically move it onto ``path``."""
        with path.open("wb") as stream:
            stream.write(data.encode("utf-8") if isinstance(data, str) else data)
            stream.flush()
            os.fsync(stream.fileno())

    def _write_json(self, path: Path, value: dict) -> None:
        temporary = path.with_name(f"{path.name}.tmp-{uuid4().hex}")
        self._publish(temporary, json.dumps(value, ensure_ascii=False, sort_keys=True))
        os.replace(temporary, path)

    @staticmethod
    def _read_json(path: Path) -> dict | None:
        try:
            value = strict_json(path.read_text("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError, RecursionError):
            return None
        return value if isinstance(value, dict) else None

    def _load_sidecar(self, path: Path) -> tuple[dict | None, bool]:
        """Return (metadata, corrupt); a damaged record is never treated as absent."""
        if not path.exists():
            return None, False
        meta = self._read_json(path)
        if meta is None or not isinstance(meta.get("request_digest", meta.get("id")), str):
            return None, True
        if path.parent.name == "receipts" and (
            meta.get("operation_id") != path.stem
            or not isinstance(meta.get("request_key"), str)
            or not isinstance(meta.get("request_hash"), str)
            or not HEX64.fullmatch(meta["request_hash"])
            or meta.get("state") not in {"prepared", "failed", "completed"}
            or (meta.get("state") == "completed" and (
                not isinstance(meta.get("result"), dict)
                or meta["result"].get("operation_id") != path.stem
            ))
        ):
            return None, True
        return meta, False

    # -------------------------------------------------------------- artifacts

    def _artifact_content(self, artifact_id: str) -> Path:
        return self._dir("artifacts") / artifact_id

    def _artifact_fields(self, meta: dict) -> dict:
        return {field: meta[field] for field in Artifact.model_fields}

    def _register_artifact(
        self, kind: str, content: bytes, media_type: str, request_key: str,
        request_hash: str, revision: int, operation_id: str | None = None,
        artifact_id: str | None = None,
    ) -> dict:
        artifact_id = artifact_id or str(uuid4())
        created_at = utc_now()
        stamp = "".join(character for character in created_at if character.isdigit())[:14]
        prefix = {"export": "pgo-export", "backup": "pgo-backup", "safety": "pgo-safety"}[kind]
        suffix = {"application/json": ".json", "application/zip": ".zip"}.get(
            media_type, ".sqlite3"
        )
        meta = {
            "id": artifact_id, "kind": kind,
            "filename": f"{prefix}-{stamp}-{artifact_id[:8]}{suffix}",
            "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
            "created_at": created_at, "media_type": media_type,
            "request_key": request_key, "request_hash": request_hash,
            "revision": revision,
        }
        if operation_id is not None:
            meta["operation_id"] = operation_id
        # Content is durable on disk before its metadata is published.
        self._publish(self._artifact_content(artifact_id), content)
        self._write_json(self._dir("artifacts") / f"{artifact_id}.json", meta)
        return self._artifact_fields(meta)

    def _replay(self, request_key: str, request_hash: str) -> tuple[dict, int] | None:
        for meta_path in self._dir("artifacts").glob("*.json"):
            meta = self._read_json(meta_path)
            if not meta or meta.get("request_key") != request_key:
                continue
            if meta.get("request_hash") != request_hash:
                raise AppError("IDEMPOTENCY_CONFLICT", "同一请求标识被用于不同内容。", 409)
            if self._artifact_content(meta["id"]).is_file():
                return self._artifact_fields(meta), meta["revision"]
        return None

    def _check_key_uniqueness(self, operation_id: str, request_key: str) -> None:
        """A request key is bound to one purpose and one restore operation forever."""
        for meta_path in self._dir("receipts").glob("*.json"):
            meta = self._read_json(meta_path)
            if meta and meta.get("request_key") == request_key \
                    and meta.get("operation_id") != operation_id:
                raise AppError(
                    "IDEMPOTENCY_CONFLICT",
                    "该请求标识已用于其他恢复操作，请更换新的标识。", 409,
                )
        if operation_id == "":
            return
        for meta_path in self._dir("artifacts").glob("*.json"):
            meta = self._read_json(meta_path)
            if meta and meta.get("request_key") == request_key \
                    and meta.get("operation_id") != operation_id:
                raise AppError(
                    "IDEMPOTENCY_CONFLICT",
                    "该请求标识已用于其他恢复操作，请更换新的标识。", 409,
                )

    def listing(self, page: int) -> dict:
        entries = []
        for meta_path in self._dir("artifacts").glob("*.json"):
            meta = self._read_json(meta_path)
            if meta and self._artifact_content(meta["id"]).is_file():
                entries.append(meta)
        entries.sort(key=lambda meta: (meta["created_at"], meta["id"]), reverse=True)
        start = (page - 1) * PAGE_SIZE
        return {
            "revision": self.database.revision(),
            "artifacts": [self._artifact_fields(meta) for meta in entries[start:start + PAGE_SIZE]],
            "total": len(entries),
            "page": page,
            "page_size": PAGE_SIZE,
            "limits": {
                "database_bytes": MAX_DATABASE_BYTES,
                "upload_bytes": MAX_UPLOAD_BYTES,
                "preview_seconds": PREVIEW_SECONDS,
            },
        }

    def download(self, artifact_id: str) -> tuple[dict, bytes]:
        meta = self._read_json(self._dir("artifacts") / f"{artifact_id}.json")
        content = self._artifact_content(artifact_id)
        if not meta or not content.is_file():
            raise AppError("ARTIFACT_NOT_FOUND", "成品不存在或已被移动。", 404)
        return meta, content.read_bytes()

    # ----------------------------------------------------------------- export

    @staticmethod
    def _export_goals(connection) -> dict:
        goals = [
            _row(row, ("id", "title", "description", "deadline", "timezone",
                       "success_criteria", "status", "current_plan_version_id"))
            for row in connection.execute(
                "SELECT id,title,description,deadline,timezone,success_criteria,status,"
                "current_plan_version_id FROM goals ORDER BY created_at,id")
        ]
        tasks = [
            _row(row, ("id", "goal_id", "title", "task_type", "estimated_minutes",
                       "remaining_minutes", "estimate_source", "priority", "status", "due_on"))
            for row in connection.execute(
                "SELECT id,goal_id,title,task_type,estimated_minutes,remaining_minutes,"
                "estimate_source,priority,status,due_on FROM tasks ORDER BY goal_id,id")
        ]
        milestones = [
            _row(row, ("id", "goal_id", "title", "expected_outcome",
                       "acceptance_criteria", "due_on", "status"))
            for row in connection.execute(
                "SELECT id,goal_id,title,expected_outcome,acceptance_criteria,due_on,status "
                "FROM milestones ORDER BY goal_id,created_at,id")
        ]
        return {"count": len(goals), "goals": goals, "tasks": tasks, "milestones": milestones}

    @staticmethod
    def _export_records(connection) -> dict:
        rows = connection.execute(
            "SELECT id,goal_id,task_id,raw_text,occurred_on,timezone,captured_at,"
            "analysis_status,supersedes_record_id FROM records ORDER BY captured_at,id"
        ).fetchall()
        parent_of = {row[0]: row[8] for row in rows}
        superseded = {parent for parent in parent_of.values() if parent is not None}
        items = []
        for row in rows:
            if row[0] in superseded:
                continue
            depth, cursor = 0, row[0]
            while parent_of.get(cursor) is not None:
                depth += 1
                cursor = parent_of[cursor]
            items.append(_row(row[:8], ("id", "goal_id", "task_id", "raw_text", "occurred_on",
                                        "timezone", "captured_at", "analysis_status"))
                         | {"history_versions": depth})
        return {"count": len(items), "records": items}

    @staticmethod
    def _export_facts(connection) -> dict:
        items = [
            _row(row, ("id", "record_id", "goal_id", "task_id", "occurred_on", "timezone",
                       "duration_minutes", "statement", "task_status"))
            for row in connection.execute(
                "SELECT id,record_id,goal_id,task_id,occurred_on,timezone,duration_minutes,"
                "statement,task_status FROM fact_events WHERE valid=1 ORDER BY occurred_on,id")
        ]
        return {"count": len(items), "facts": items}

    @staticmethod
    def _export_memories(connection) -> dict:
        items = [
            _row(row, ("id", "source_record_id", "source_fact_id", "kind", "scope", "goal_id",
                       "content", "context", "original_misunderstanding", "version", "updated_at"))
            for row in connection.execute(
                "SELECT m.id,m.source_record_id,m.source_fact_id,v.kind,v.scope,v.goal_id,"
                "v.content,v.context,v.original_misunderstanding,v.version,m.updated_at "
                "FROM memories m JOIN memory_versions v "
                "ON v.memory_id=m.id AND v.version=m.current_version "
                "JOIN fact_events f ON f.id=m.source_fact_id "
                "WHERE m.state='confirmed' AND m.disabled=0 AND v.redacted=0 AND f.valid=1 "
                "ORDER BY m.updated_at DESC,m.id")
            if current_memory(connection, row[0])["effective_state"] == "confirmed"
        ]
        return {"count": len(items), "memories": items}

    def export(self, request_key: str, body: ExportRequest) -> dict:
        scopes = list(dict.fromkeys(body.scopes))
        request_hash = digest({
            "method": "POST", "route": EXPORT_ROUTE,
            "body": {"scopes": scopes, "expected_revision": body.expected_revision},
        })
        self._check_key_uniqueness("", request_key)
        replayed = self._replay(request_key, request_hash)
        if replayed is not None:
            artifact, revision = replayed
            return {"artifact": artifact, "revision": revision}
        builders = {
            "goals": self._export_goals, "records": self._export_records,
            "facts": self._export_facts, "memories": self._export_memories,
        }
        with self.database.read() as connection:
            revision = connection.execute("SELECT revision FROM app_state WHERE id=1").fetchone()[0]
            if revision != body.expected_revision:
                raise AppError("REVISION_CONFLICT", "数据已变化，请刷新后重新导出。", 409)
            payload, scope_counts = {}, []
            for name in scopes:
                section = builders[name](connection)
                payload[name] = section
                scope_counts.append({"scope": name, "count": section["count"]})
        document = {
            "format": EXPORT_FORMAT, "format_version": FORMAT_VERSION,
            "created_at": utc_now(), "app_version": APP_VERSION, "revision": revision,
            "scopes": scope_counts,
            "note": "此文件供阅读与迁移参考，不是可恢复备份；不含动作、预览、幂等记录或凭据。",
            "data": payload,
        }
        content = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        artifact = self._register_artifact(
            "export", content, "application/json", request_key, request_hash, revision
        )
        return {"artifact": artifact, "revision": revision}

    # ----------------------------------------------------------------- backup

    @staticmethod
    def _zip_member(name: str) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o600 << 16
        return info

    @staticmethod
    def _backup_manifest(database_path: Path, info: dict, created_at: str) -> dict:
        return {
            "format": BACKUP_FORMAT, "format_version": FORMAT_VERSION,
            "created_at": created_at, "app_version": APP_VERSION,
            "database_bytes": database_path.stat().st_size,
            "database_sha256": hashlib.sha256(database_path.read_bytes()).hexdigest(),
            "schema_version": info["schema_version"],
            "migrations": info["migrations"], "revision": info["revision"],
            "counts": info["counts"],
        }

    @classmethod
    def _build_backup_zip(cls, manifest: dict, database_path: Path) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                cls._zip_member("manifest.json"),
                json.dumps(manifest, ensure_ascii=False, sort_keys=True),
            )
            # Free SQLite pages can compress beyond the upload bomb limit.
            # STORE keeps every backup we generate within that same limit.
            member = cls._zip_member("database.sqlite3")
            member.compress_type = zipfile.ZIP_STORED
            archive.writestr(member, database_path.read_bytes())
        return buffer.getvalue()

    def backup(self, request_key: str, body: BackupRequest) -> dict:
        request_hash = digest({
            "method": "POST", "route": BACKUP_ROUTE,
            "body": {"expected_revision": body.expected_revision},
        })
        self._check_key_uniqueness("", request_key)
        replayed = self._replay(request_key, request_hash)
        if replayed is not None:
            artifact, revision = replayed
            return {"artifact": artifact, "revision": revision}
        temporary = self._dir("tmp") / f"{uuid4().hex}.sqlite3"
        try:
            info = self.storage.snapshot(temporary)
            if info["revision"] != body.expected_revision:
                raise AppError("REVISION_CONFLICT", "数据已变化，请刷新后重新备份。", 409)
            manifest = self._backup_manifest(temporary, info, utc_now())
            content = self._build_backup_zip(manifest, temporary)
            artifact = self._register_artifact(
                "backup", content, "application/zip", request_key, request_hash, info["revision"]
            )
            return {"artifact": artifact, "revision": info["revision"]}
        finally:
            temporary.unlink(missing_ok=True)

    # ---------------------------------------------------------------- preview

    def _staging_meta_path(self, request_id: str) -> Path:
        return self._dir("staging") / f"{request_id}.json"

    def _enforce_staging_quota(self) -> None:
        now = self._now()
        active = 0
        for meta_path in self._dir("staging").glob("*.json"):
            meta = self._read_json(meta_path)
            if meta and meta.get("epoch") == self.epoch and meta.get("expires_epoch", 0) > now:
                active += 1
                continue
            meta_path.unlink(missing_ok=True)
            meta_path.with_suffix(".sqlite3").unlink(missing_ok=True)
        if active >= MAX_ACTIVE_STAGINGS:
            raise AppError(
                "STAGING_LIMIT", "预览暂存已达上限，请等待过期或重启应用后再试。", 503
            )

    def _open_zip(self, payload: bytes) -> tuple[bytes, zipfile.ZipInfo]:
        try:
            archive = zipfile.ZipFile(io.BytesIO(payload))
        except ZIP_READ_ERRORS:
            raise backup_invalid("zip") from None
        with archive:
            members = archive.infolist()
            if sorted(member.filename for member in members) != [
                "database.sqlite3", "manifest.json"
            ]:
                raise backup_invalid("members")
            for member in members:
                if (
                    member.is_dir() or member.flag_bits & 0x1
                    or (member.external_attr >> 16) & 0o170000 == 0o120000
                ):
                    raise backup_invalid("member_flags")
                # Per-member declared-size limits before anything is read.
                limit = MAX_MANIFEST_BYTES if member.filename == "manifest.json" \
                    else MAX_DATABASE_BYTES
                if member.file_size > limit:
                    raise backup_invalid("size")
                if member.file_size > MAX_COMPRESSION_RATIO * max(member.compress_size, 1):
                    raise backup_invalid("ratio")
            try:
                manifest_bytes = archive.read("manifest.json")
            except ZIP_READ_ERRORS:
                raise backup_invalid("content") from None
            return manifest_bytes, archive.getinfo("database.sqlite3")

    @staticmethod
    def _validate_manifest(manifest_bytes: bytes) -> dict:
        try:
            manifest = strict_json(manifest_bytes.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise backup_invalid("manifest_json") from None
        if not isinstance(manifest, dict) or set(manifest) != MANIFEST_KEYS:
            raise backup_invalid("manifest_fields")
        if type(manifest["format_version"]) is not int \
                or manifest["format_version"] != FORMAT_VERSION:
            raise backup_invalid("manifest_version")
        if manifest["format"] != BACKUP_FORMAT or manifest["app_version"] != APP_VERSION \
                or not isinstance(manifest["created_at"], str) \
                or not 1 <= len(manifest["created_at"]) <= 64:
            raise backup_invalid("manifest_version")
        migrations = manifest["migrations"]
        known = migration_manifest()
        if not isinstance(migrations, list) or not migrations or len(migrations) > len(known):
            raise backup_invalid("manifest_migrations")
        if migrations != known[:len(migrations)]:
            raise backup_invalid("manifest_migrations")
        if (
            type(manifest["database_bytes"]) is not int
            or not 1 <= manifest["database_bytes"] <= MAX_DATABASE_BYTES
        ):
            raise backup_invalid("manifest_size")
        if not isinstance(manifest["database_sha256"], str) or not HEX64.fullmatch(
            manifest["database_sha256"]
        ):
            raise backup_invalid("manifest_digest")
        if type(manifest["schema_version"]) is not int \
                or manifest["schema_version"] != len(migrations):
            raise backup_invalid("manifest_schema")
        if type(manifest["revision"]) is not int or not 0 <= manifest["revision"] <= MAX_REVISION:
            raise backup_invalid("manifest_revision")
        counts = manifest["counts"]
        if not isinstance(counts, dict) or not counts or not all(
            isinstance(name, str) and type(value) is int and value >= 0
            for name, value in counts.items()
        ):
            raise backup_invalid("manifest_counts")
        return manifest

    def _stage(self, request_id: str, payload: bytes) -> tuple[dict, str | None]:
        manifest_bytes, database_member = self._open_zip(payload)
        manifest = self._validate_manifest(manifest_bytes)
        staged = self._dir("staging") / f"{request_id}.sqlite3"
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive, \
                    archive.open(database_member) as source, staged.open("xb") as target:
                copied = 0
                while chunk := source.read(1024 * 1024):
                    copied += len(chunk)
                    if copied > MAX_DATABASE_BYTES:
                        raise backup_invalid("size")
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            if copied != manifest["database_bytes"]:
                raise backup_invalid("manifest_size")
            if hashlib.sha256(staged.read_bytes()).hexdigest() != manifest["database_sha256"]:
                raise backup_invalid("digest")
            info = inspect_snapshot(staged)
            if (
                info["revision"] != manifest["revision"]
                or info["schema_version"] != manifest["schema_version"]
                or info["counts"] != manifest["counts"]
                or info["migrations"] != manifest["migrations"]
            ):
                raise backup_invalid("manifest_mismatch")
            upgrade_from = None
            if info["schema_version"] < len(migration_manifest()):
                upgrade_from = info["schema_version"]
                # Only the staged copy is upgraded; the uploaded bytes stay as-is.
                Database(staged).initialize()
                # Keep its automatic upgrade backup. Windows may still have
                # that new file open; removing it is neither needed nor safe.
                info = inspect_snapshot(staged)
        except ZIP_READ_ERRORS:
            staged.unlink(missing_ok=True)
            raise backup_invalid("content") from None
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        return info, upgrade_from

    def restore_preview(self, request_id: str, expected_revision: int, payload: bytes) -> dict:
        UUID(request_id)
        if not payload:
            raise AppError("VALIDATION_ERROR", "请先选择要校验的备份文件。", 422)
        if len(payload) > MAX_UPLOAD_BYTES:
            raise AppError("UPLOAD_TOO_LARGE", "备份文件超过上传上限，请核对文件。", 413)
        staged = self._dir("staging") / f"{request_id}.sqlite3"
        meta_path = self._staging_meta_path(request_id)
        # Exclusive creation: an existing id is never overwritten or reused.
        if staged.exists() or staged.is_symlink() or meta_path.exists() \
                or self._receipt_path(request_id).exists():
            raise AppError(
                "PREVIEW_EXISTS", "该上传编号已被占用，请重新选择文件生成新编号。", 409
            )
        self._enforce_staging_quota()
        live = self.storage.current()
        if live["revision"] != expected_revision:
            raise AppError("REVISION_CONFLICT", "数据已变化，请刷新后重新选择备份。", 409)
        candidate, upgrade_from = self._stage(request_id, payload)
        if self.storage.current()["content_digest"] != live["content_digest"]:
            staged.unlink(missing_ok=True)
            raise AppError("RESTORE_STALE", "当前资料已变化，请重新校验备份。", 409)
        expires_epoch = self._now() + PREVIEW_SECONDS
        request_digest = digest({
            "route": PREVIEW_ROUTE, "epoch": self.epoch, "request_id": request_id,
            "candidate_digest": candidate["content_digest"],
            "live_digest": live["content_digest"], "live_revision": live["revision"],
        })
        meta = {
            "request_id": request_id, "state": "prepared",
            "request_digest": request_digest,
            "candidate_digest": candidate["content_digest"],
            "candidate_revision": candidate["revision"],
            "live_digest": live["content_digest"], "live_revision": live["revision"],
            "upgrade_from": upgrade_from,
            "upgrade_to": len(migration_manifest()),
            "epoch": self.epoch, "expires_epoch": expires_epoch,
            "created_at": utc_now(),
            "expires_at": datetime.fromtimestamp(expires_epoch, UTC).isoformat(),
        }
        self._write_json(meta_path, meta)
        warnings = [
            "恢复将整体覆盖当前全部资料，不能只恢复部分内容，也不能与当前资料合并。",
            "恢复后资料回退到备份时点，之后的全部修改（含状态推进与纠错）会消失。",
            "备份之后被删除或修改的内容（含隐私删除）可能随旧备份重新出现。",
            "恢复成功后所有会话失效，未保存的输入将丢失，需重新打开应用。",
        ]
        if upgrade_from is not None:
            warnings.insert(0, (
                f"备份来自旧版本（schema {upgrade_from}），已在暂存副本升级到 "
                f"{meta['upgrade_to']}，上传的原件未改动。"
            ))
        return {
            "operation_id": request_id,
            "request_digest": request_digest,
            "expires_at": meta["expires_at"],
            "live": live,
            "backup": candidate,
            "candidate_digest": candidate["content_digest"],
            "upgrade_from": upgrade_from,
            "upgrade_to": meta["upgrade_to"],
            "warnings": warnings,
            "revision": live["revision"],
        }

    # ---------------------------------------------------------------- confirm

    def _receipt_path(self, operation_id: str) -> Path:
        return self._dir("receipts") / f"{operation_id}.json"

    def _applied_result(self, operation_id: str, request_hash: str | None) -> dict | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT request_hash,result_json FROM actions WHERE id=? AND kind='data_restore'",
                (operation_id,),
            ).fetchone()
        if not row or (request_hash is not None and row[0] != request_hash):
            return None
        return strict_json(row[1])

    def _complete_receipt(self, receipt: dict, result: dict) -> None:
        self._write_json(
            self._receipt_path(receipt["operation_id"]),
            {**receipt, "state": "completed", "result": result},
        )

    def _safety_path(self, operation_id: str) -> Path:
        return self._dir("safety") / f"{operation_id}.sqlite3"

    def _ensure_safety_artifact(
        self, operation_id: str, request_key: str, request_hash: str, revision: int
    ) -> dict | None:
        """Idempotently publish the safety copy as a two-member ZIP artifact."""
        artifact_id = str(uuid5(SAFETY_NAMESPACE, f"pgo-safety:{operation_id}"))
        meta_path = self._dir("artifacts") / f"{artifact_id}.json"
        existing = self._read_json(meta_path)
        if existing and self._artifact_content(artifact_id).is_file():
            return self._artifact_fields(existing)
        safety = self._safety_path(operation_id)
        if not safety.is_file():
            return None
        info = inspect_snapshot(safety)
        manifest = self._backup_manifest(safety, info, utc_now())
        content = self._build_backup_zip(manifest, safety)
        if existing is None:
            # Deterministic id: a crash between publish and receipt completion
            # yields the same artifact, never a duplicate or a lost copy.
            return self._register_artifact(
                "safety", content, "application/zip", request_key, request_hash,
                revision, operation_id=operation_id, artifact_id=artifact_id,
            )
        # Metadata existed but content was missing: republish deterministically.
        self._publish(self._artifact_content(artifact_id), content)
        existing["size_bytes"] = len(content)
        existing["sha256"] = hashlib.sha256(content).hexdigest()
        self._write_json(meta_path, existing)
        return self._artifact_fields(existing)

    def _finalize_applied(
        self, operation_id: str, receipt_base: dict, result: dict,
        request_key: str, request_hash: str,
    ) -> dict:
        """Report applied truthfully; post-commit bookkeeping must never lie."""
        final = dict(result)
        try:
            safety_artifact = self._ensure_safety_artifact(
                operation_id, request_key, request_hash, result["revision"]
            )
            if safety_artifact is not None:
                final["safety_artifact"] = safety_artifact
        except (AppError, OSError, ValueError, KeyError, sqlite3.DatabaseError, zipfile.BadZipFile):
            pass  # The committed action stays authoritative; recover/status retry this.
        try:
            self._complete_receipt(receipt_base, final)
        except OSError:
            pass
        return final

    def _settle_prior_receipts(self, operation_id: str) -> None:
        # A later restore must not erase the sole atomic marker of an older
        # committed restore whose external receipt could not be published.
        for path in self._dir("receipts").glob("*.json"):
            if path.stem == operation_id:
                continue
            receipt, corrupt = self._load_sidecar(path)
            if corrupt:
                self.restore_status(path.stem)
                receipt, corrupt = self._load_sidecar(path)
                if corrupt:
                    raise AppError(
                        "MAINTENANCE_STATE_INVALID", "旧恢复回执无法核对，已暂停新恢复。", 409
                    )
            if not receipt or receipt.get("state") == "completed":
                continue
            applied = self._applied_result(receipt["operation_id"], receipt.get("request_hash"))
            if applied is not None:
                self._finalize_applied(
                    receipt["operation_id"], receipt, applied,
                    receipt["request_key"], receipt["request_hash"],
                )
                published, corrupt = self._load_sidecar(path)
                if corrupt or not published or published.get("state") != "completed":
                    raise AppError(
                        "RESTORE_UNCERTAIN", "上次恢复回执尚未保存，请先查询其结果再恢复。", 503
                    )
            elif receipt.get("state") == "prepared":
                self._write_json(path, {
                    **receipt, "state": "failed", "error_code": "RESTORE_NOT_APPLIED",
                    "message": "上次恢复没有生效，资料保持；请重新校验备份。",
                })

    def restore_confirm(
        self, operation_id: str, request_key: str, body: RestoreConfirmRequest
    ) -> dict:
        UUID(operation_id)
        request_hash = digest({
            "method": "POST", "route": f"{CONFIRM_ROUTE}/{operation_id}/confirm",
            "body": body.model_dump(mode="json"),
        })
        self._check_key_uniqueness(operation_id, request_key)
        receipt, corrupt = self._load_sidecar(self._receipt_path(operation_id))
        if corrupt:
            raise AppError(
                "MAINTENANCE_STATE_INVALID",
                "恢复回执已损坏，为避免重复恢复已拒绝执行，请重建会话后查询状态。", 409,
            )
        if receipt is not None:
            if receipt.get("request_key") != request_key:
                raise AppError(
                    "IDEMPOTENCY_CONFLICT",
                    "该恢复操作已绑定其他请求标识，请查询其状态，不要更换标识重试。", 409,
                )
            if receipt.get("request_hash") != request_hash:
                raise AppError("IDEMPOTENCY_CONFLICT", "同一请求标识被用于不同内容。", 409)
            if receipt.get("state") == "completed":
                return receipt["result"]
        # The committed action marker decides applied, regardless of receipt
        # state, expiry or any later I/O failure.
        applied = self._applied_result(operation_id, request_hash)
        if applied is not None:
            return self._finalize_applied(
                operation_id,
                receipt or {"operation_id": operation_id, "request_digest": body.request_digest},
                applied, request_key, request_hash,
            )
        if receipt is not None and receipt.get("state") == "failed":
            raise AppError(
                receipt.get("error_code", "RESTORE_FAILED"),
                receipt.get("message", "上次恢复未生效，请重新上传备份并核对。"), 409,
            )
        staging, staging_corrupt = self._load_sidecar(self._staging_meta_path(operation_id))
        if (
            staging_corrupt or staging is None
            or staging.get("request_digest") != body.request_digest
            or staging.get("epoch") != self.epoch
        ):
            raise AppError(
                "RESTORE_EXPIRED", "预览不存在或与请求不一致，请重新上传备份并核对。", 409
            )
        if self._now() > staging.get("expires_epoch", 0):
            raise AppError("RESTORE_EXPIRED", "预览已过期，请重新上传备份并核对。", 409)
        live = self.storage.current()
        if (
            live["content_digest"] != staging["live_digest"]
            or live["revision"] != staging["live_revision"]
        ):
            raise AppError(
                "RESTORE_STALE", "当前资料已变化，请重新上传备份并核对恢复范围。", 409
            )
        if body.expected_revision != staging["live_revision"]:
            raise AppError("REVISION_CONFLICT", "数据已变化，请刷新后重新预览。", 409)
        staged = self._dir("staging") / f"{operation_id}.sqlite3"
        if not staged.is_file():
            raise AppError("RESTORE_EXPIRED", "预览暂存文件缺失，请重新上传备份并核对。", 409)
        prepared = {
            "operation_id": operation_id, "state": "prepared",
            "request_key": request_key, "request_hash": request_hash,
            "request_digest": body.request_digest,
            "candidate_digest": staging["candidate_digest"],
            "live_digest": staging["live_digest"],
            "live_revision": staging["live_revision"],
            "expires_epoch": staging["expires_epoch"], "created_at": utc_now(),
            "safety_filename": f"{operation_id}.sqlite3",
            "safety_artifact_id": str(uuid5(SAFETY_NAMESPACE, f"pgo-safety:{operation_id}")),
        }
        self._settle_prior_receipts(operation_id)
        safety = self._safety_path(operation_id)
        if safety.exists() or safety.is_symlink():
            raise AppError(
                "RESTORE_NOT_APPLIED", "上次安全副本已保留，请重新校验备份后再恢复。", 409
            )
        # Durable prepared receipt strictly before the business transaction.
        self._write_json(self._receipt_path(operation_id), prepared)
        try:
            result = self.storage.restore(
                staged,
                expected_digest=staging["live_digest"],
                expected_revision=staging["live_revision"],
                expected_candidate_digest=staging["candidate_digest"],
                operation_id=operation_id,
                request_key=request_key,
                request_hash=request_hash,
                safety_path=safety,
            )
        except BaseException as error:
            marker = self._applied_result(operation_id, request_hash)
            if marker is not None:
                # Committed, then a later step failed: report applied truthfully.
                return self._finalize_applied(
                    operation_id, prepared, marker, request_key, request_hash
                )
            self._write_json(self._receipt_path(operation_id), {
                **prepared, "state": "failed",
                "error_code": getattr(error, "code", "RESTORE_FAILED"),
                "message": getattr(error, "message", "恢复未完成，请重新上传备份并核对。"),
            })
            raise
        return self._finalize_applied(operation_id, prepared, result, request_key, request_hash)

    def restore_status(self, operation_id: str) -> dict:
        UUID(operation_id)

        def status(state: str, message: str, result: dict | None = None) -> dict:
            try:
                revision = self.database.revision()
            except (sqlite3.Error, OSError):
                revision = None
            return {
                "operation_id": operation_id, "state": state,
                "result": result, "message": message, "revision": revision,
            }

        try:
            receipt, corrupt = self._load_sidecar(self._receipt_path(operation_id))
            if receipt is not None and receipt.get("state") == "completed":
                # A completed external receipt is trusted history.
                result = receipt["result"]
                if not result.get("safety_artifact"):
                    result = self._finalize_applied(
                        operation_id, receipt, result,
                        receipt["request_key"], receipt["request_hash"],
                    )
                return status("applied", "恢复已生效，请重新打开工作空间。", result)
            applied = self._applied_result(
                operation_id, receipt.get("request_hash") if receipt else None
            )
            if applied is not None:
                if receipt is None:
                    with self.database.read() as connection:
                        action = connection.execute(
                            "SELECT request_key,request_hash FROM actions WHERE id=?",
                            (operation_id,),
                        ).fetchone()
                    receipt = {"operation_id": operation_id, "request_digest": "",
                               "request_key": action[0], "request_hash": action[1]}
                applied = self._finalize_applied(
                    operation_id, receipt, applied, receipt["request_key"], receipt["request_hash"]
                )
                return status("applied", "恢复已生效，请重新打开工作空间。", applied)
            if corrupt:
                return status("unknown", "恢复回执无法核对，请保留当前资料并继续查询，勿重复恢复。")
            if receipt is not None:
                if receipt.get("state") == "failed":
                    return status("failed", receipt.get("message", "上次恢复未生效，请重新预览。"))
            staging, staging_corrupt = self._load_sidecar(self._staging_meta_path(operation_id))
            if staging_corrupt:
                return status("unknown", "预览材料无法核对，请保留当前资料并继续查询。")
            if staging and staging.get("epoch") == self.epoch \
                    and self._now() <= staging.get("expires_epoch", 0):
                if self._safety_path(operation_id).exists():
                    return status("failed", "上次恢复没有生效，安全副本保留；请重新校验备份。")
                if self.storage.current()["content_digest"] != staging["live_digest"]:
                    return status("failed", "当前资料已变化，请重新校验备份。")
                return status("ready", "确认尚未生效，可用原请求重试或继续查询。")
            return status("expired", "未找到该恢复操作的预览或回执，请重新上传备份并核对。")
        except (AppError, sqlite3.Error, OSError, KeyError, TypeError):
            return status("unknown", "暂无法确认恢复状态，请稍后重新查询。")

    # ---------------------------------------------------------------- recover

    def recover(self) -> None:
        """Reconcile undecided receipts only; never restores business data."""
        receipts = self.root / "receipts"
        if not receipts.is_dir():
            return
        for receipt_path in receipts.glob("*.json"):
            try:
                receipt = self._read_json(receipt_path)
                if not receipt or not isinstance(receipt.get("operation_id"), str) \
                        or not isinstance(receipt.get("request_key"), str):
                    continue
                if receipt.get("state") == "completed":
                    if isinstance(receipt.get("result"), dict) \
                            and not receipt["result"].get("safety_artifact"):
                        self._finalize_applied(
                            receipt["operation_id"], receipt, receipt["result"],
                            receipt["request_key"], receipt["request_hash"],
                        )
                    continue
                applied = self._applied_result(
                    receipt["operation_id"], receipt.get("request_hash")
                )
                if applied is not None:
                    self._finalize_applied(
                        receipt["operation_id"], receipt, applied,
                        receipt["request_key"], receipt["request_hash"],
                    )
            except (OSError, ValueError, KeyError, sqlite3.Error, zipfile.BadZipFile):
                continue
