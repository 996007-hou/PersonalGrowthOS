"""本机 UI 草稿快照：每个 scope 一份当前快照，版本化写入。

存储在业务库旁独立的 ui-drafts.sqlite3，与正式目标、AI 材料、凭据和业务 schema 完全分开。
草稿只镜像尚未正式保存的表单输入与必要的请求/预览身份，不含任何凭据。
协议（固定）：
  GET  /api/ui-drafts/{scope} -> {scope, version, schema_version, payload, updated_at}
  POST /api/ui-drafts/{scope} -> 正文 {request_id, expected_version, schema_version, payload}
  不存在返回 version 0 / payload null；payload null 表示用户明确放弃或正式保存后的逻辑清空，
  只写入新版本的空快照，不物理删除文件。
"""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.app.errors import AppError
from backend.app.models import LocalDate

SCHEMA_VERSION = 1
SCOPES = ("goal-create", "time-settings")
MAX_PAYLOAD_BYTES = 1024 * 1024
MAX_STRING = 8000
MAX_DEPTH = 8

# 字段名归一化（去 _- 并小写）后的拒绝名单：草稿不得保存任何凭据形状的字段。
SECRET_NAMES = {
    "key",
    "token",
    "secret",
    "password",
    "passwd",
    "authorization",
    "auth",
    "cookie",
    "csrf",
    "csrftoken",
    "credential",
    "credentials",
    "apikey",
    "accesstoken",
    "refreshtoken",
    "launchsecret",
    "launchtoken",
    "privatekey",
    "accesskey",
    "sessionkey",
    "clientsecret",
    "idtoken",
}
SECRET_SUFFIXES = (
    "token",
    "secret",
    "password",
    "passwd",
    "credential",
    "credentials",
    "apikey",
    "authorization",
)


def canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _normalized(name: str) -> str:
    return name.replace("_", "").replace("-", "").lower()


def assert_no_secrets(payload: Any, path: str = "payload") -> None:
    if isinstance(payload, dict):
        for name, value in payload.items():
            normalized = _normalized(str(name))
            if normalized in SECRET_NAMES or normalized.endswith(SECRET_SUFFIXES):
                raise AppError(
                    "DRAFT_SECRET_FIELD",
                    f"草稿不能保存凭据类字段（{path}.{name}）。请清除该字段后再保存草稿。",
                )
            assert_no_secrets(value, f"{path}.{name}")
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            assert_no_secrets(value, f"{path}[{index}]")
    elif isinstance(payload, str):
        if len(payload) > MAX_STRING:
            raise AppError("DRAFT_TOO_LARGE", f"草稿字段 {path} 的文本过长。")


def assert_depth(payload: Any, depth: int = 0, path: str = "payload") -> None:
    if depth > MAX_DEPTH:
        raise AppError("DRAFT_TOO_LARGE", f"草稿字段 {path} 嵌套过深。")
    if isinstance(payload, dict):
        for name, value in payload.items():
            assert_depth(value, depth + 1, f"{path}.{name}")
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            assert_depth(value, depth + 1, f"{path}[{index}]")


class GoalDraftTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    title: str = Field(default="", max_length=160)
    estimated_minutes: int = Field(default=0, ge=0, le=43200)
    cadence: str = Field(default="once", pattern=r"^(once|daily)$")
    task_type: str = Field(default="practice", max_length=64)
    estimate_source: str = Field(default="user", pattern=r"^(mock|user|ai_candidate)$")
    priority: int = Field(default=1, ge=1, le=5)
    depends_on: list[str] = Field(default_factory=list, max_length=100)
    due_on: LocalDate | None = None


class GoalDraftCapacityDay(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_date: LocalDate
    available_minutes: int = Field(ge=0, le=1440)


class GoalDraftRequestIdentity(BaseModel):
    """必要的请求/预览身份，用于结果未知后的核对；不是凭据。"""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,128}$")
    path: Literal["/api/goal-proposals"]
    body_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    proposal_id: str | None = Field(default=None, max_length=64)
    body: dict[str, Any] | None = None


class GoalDraftPayload(BaseModel):
    """goal-create 作用域的表单快照（描述/标题/标准/任务/频率/时长/日期）。"""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(default="", max_length=8000)
    title: str = Field(default="", max_length=160)
    criteria: str = Field(default="", max_length=2000)
    start_on: LocalDate | None = None
    deadline: LocalDate | None = None
    demo_mode: bool = False
    tasks: list[GoalDraftTask] = Field(default_factory=list, max_length=100)
    capacity_days: list[GoalDraftCapacityDay] = Field(default_factory=list, max_length=366)
    request_identity: GoalDraftRequestIdentity | None = None


TIME_SETTINGS_KEYS = {
    "schema_version",
    "base_revision",
    "sources",
    "profile_enabled",
    "profile",
    "panel",
    "selected_date",
    "manual_form",
    "limit_inputs",
}


class TimeSettingsPayload(BaseModel):
    """time-settings 作用域：B 组 TimeDraftSnapshot 的字段白名单（嵌套形状由 B 组定义）。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=SCHEMA_VERSION, ge=1)
    base_revision: int = Field(default=0, ge=0)
    sources: list[Any] = Field(default_factory=list, max_length=50)
    profile_enabled: bool = False
    profile: Any = None
    panel: Any = None
    selected_date: str | None = Field(default=None, max_length=32)
    manual_form: Any = None
    limit_inputs: list[int | None] | None = Field(default=None, min_length=7, max_length=7)


def validate_payload(scope: str, payload: Any) -> str | None:
    """返回可持久化的规范 JSON 文本；payload 为 None 表示逻辑清空。"""
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise AppError("VALIDATION_ERROR", "草稿内容必须是对象或 null。")
    assert_depth(payload)
    assert_no_secrets(payload)
    try:
        if scope == "goal-create":
            model = GoalDraftPayload.model_validate(payload)
        else:
            model = TimeSettingsPayload.model_validate(payload)
    except ValidationError as error:
        fields = [".".join(map(str, item["loc"])) for item in error.errors()]
        raise AppError(
            "VALIDATION_ERROR", "草稿内容不符合字段要求，请检查后重试。", details={"fields": fields}
        ) from error
    text = canonical(model.model_dump(mode="json"))
    if len(text.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise AppError("DRAFT_TOO_LARGE", "草稿内容超过 1MiB 上限，请减少内容后再保存。")
    return text


class UiDraftStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    def _open(self) -> sqlite3.Connection:
        try:
            connection = self._connect()
            connection.execute(
                "CREATE TABLE IF NOT EXISTS ui_drafts ("
                "scope TEXT PRIMARY KEY, version INTEGER NOT NULL, "
                "schema_version INTEGER NOT NULL, "
                "payload_json TEXT, updated_at TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS ui_draft_requests ("
                "request_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL, "
                "result_json TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            connection.commit()
            return connection
        except sqlite3.DatabaseError as error:
            # 损坏的草稿文件必须显式失败，不能静默重置为“没有草稿”。
            raise AppError(
                "DRAFT_CORRUPT",
                "本机草稿文件无法读取，当前草稿未被覆盖。"
                "请先备份 ui-drafts.sqlite3，再由维护流程处理。",
                500,
            ) from error

    @staticmethod
    def _check_scope(scope: str) -> None:
        if scope not in SCOPES:
            raise AppError(
                "VALIDATION_ERROR",
                f"未知的草稿范围。当前只支持：{'、'.join(SCOPES)}。",
            )

    def read(self, scope: str) -> dict:
        self._check_scope(scope)
        try:
            with closing(self._open()) as connection:
                row = connection.execute(
                    "SELECT version, schema_version, payload_json, updated_at "
                    "FROM ui_drafts WHERE scope=?",
                    (scope,),
                ).fetchone()
        except sqlite3.DatabaseError as error:
            raise AppError(
                "DRAFT_CORRUPT",
                "本机草稿文件无法读取，当前草稿未被覆盖。"
                "请先备份 ui-drafts.sqlite3，再由维护流程处理。",
                500,
            ) from error
        if not row:
            return {
                "scope": scope,
                "version": 0,
                "schema_version": SCHEMA_VERSION,
                "payload": None,
                "updated_at": None,
            }
        payload = None
        if row["payload_json"] is not None:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError) as error:
                raise AppError(
                    "DRAFT_CORRUPT",
                    "本机草稿内容无法解析，当前草稿未被覆盖。"
                    "请先备份 ui-drafts.sqlite3，再由维护流程处理。",
                    500,
                ) from error
        return {
            "scope": scope,
            "version": row["version"],
            "schema_version": row["schema_version"],
            "payload": payload,
            "updated_at": row["updated_at"],
        }

    def write(
        self,
        scope: str,
        request_id: str,
        expected_version: int,
        schema_version: int,
        payload: Any,
    ) -> dict:
        self._check_scope(scope)
        if schema_version != SCHEMA_VERSION:
            raise AppError(
                "VALIDATION_ERROR",
                f"草稿协议版本不受支持（当前支持 {SCHEMA_VERSION}）。请更新后再保存。",
            )
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 128:
            raise AppError("VALIDATION_ERROR", "请提供 8–128 位的请求标识。")
        text = validate_payload(scope, payload)
        request_hash = digest(
            {"scope": scope, "schema_version": schema_version, "payload": payload}
        )
        try:
            with closing(self._open()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                previous = connection.execute(
                    "SELECT request_hash, result_json FROM ui_draft_requests WHERE request_id=?",
                    (request_id,),
                ).fetchone()
                if previous:
                    if previous["request_hash"] != request_hash:
                        raise AppError(
                            "IDEMPOTENCY_CONFLICT",
                            "同一请求标识被用于不同草稿内容，已拒绝。",
                            409,
                        )
                    return json.loads(previous["result_json"])
                row = connection.execute(
                    "SELECT version FROM ui_drafts WHERE scope=?", (scope,)
                ).fetchone()
                current = row["version"] if row else 0
                if expected_version != current:
                    raise AppError(
                        "DRAFT_VERSION_CONFLICT",
                        "本机草稿已被另一次保存更新。当前输入仍保留，请核对后再保存。",
                        409,
                        {"current_version": current},
                    )
                version = current + 1
                updated_at = datetime.now(UTC).isoformat()
                connection.execute(
                    "INSERT INTO ui_drafts "
                    "(scope, version, schema_version, payload_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?) ON CONFLICT(scope) DO UPDATE SET "
                    "version=excluded.version, schema_version=excluded.schema_version, "
                    "payload_json=excluded.payload_json, updated_at=excluded.updated_at",
                    (scope, version, SCHEMA_VERSION, text, updated_at),
                )
                result = {
                    "scope": scope,
                    "version": version,
                    "schema_version": SCHEMA_VERSION,
                    "payload": payload,
                    "updated_at": updated_at,
                }
                connection.execute(
                    "INSERT INTO ui_draft_requests "
                    "(request_id, request_hash, result_json, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (request_id, request_hash, canonical(result), updated_at),
                )
                connection.commit()
                return result
        except AppError:
            raise
        except sqlite3.DatabaseError as error:
            raise AppError(
                "STORAGE_UNAVAILABLE", "草稿保存失败，当前输入仍保留在页面上，请重试。", 503
            ) from error
