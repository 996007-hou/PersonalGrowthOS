"""Strict AI-foundation models, protocols and limits (R1 §5/§6).

Ownership: WorkBuddy. Codex's ai_ledger/ai_material never import this module at
runtime; the protocols below are only used for typing (TYPE_CHECKING) and the
service talks to them duck-typed.
"""

import uuid as uuid_module
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol

from pydantic import AfterValidator, ConfigDict, Field, field_validator, model_validator

from backend.app.memory_context_models import MemoryContextVerify
from backend.app.models import Revision, StrictModel
from backend.app.recovery_models import RecoveryScope

# --- Limits (R1 §5) -------------------------------------------------------

MAX_INPUT_CHARS = 8000
MAX_SELECTED_GOALS = 20
MAX_MATERIAL_BYTES = 64 * 1024  # ledger/material side check; transport freeze cap below
MAX_ACTIVE_PREPARATIONS = 8
PREPARATION_SECONDS = 600
MAX_FROZEN_BYTES = 512 * 1024
MAX_SUMMARY_CHARS = 2000
MAX_MICROS = 2**53 - 1

CURRENCY = Literal["CNY", "USD"]
PURPOSE = Literal["goal_plan", "record_facts", "recovery_plan"]
JOB_MODE = Literal["local_draft", "test_fixture", "live"]
JOB_STATE = Literal[
    "prepared", "sending", "ready", "failed", "unknown", "cancelled", "stale"
]
CHARGE_STATE = Literal["reserved", "settled", "unverified"]

Micros = Annotated[int, Field(strict=True, ge=0, le=MAX_MICROS)]


def _not_bool(value: int) -> int:
    if isinstance(value, bool):
        raise ValueError("金额必须是整数微币，不接受布尔值。")
    return value


BudgetMicros = Annotated[int, Field(strict=True, ge=0, le=MAX_MICROS), AfterValidator(_not_bool)]


def _canonical_uuid(value: str) -> str:
    try:
        parsed = uuid_module.UUID(value)
    except ValueError:
        raise ValueError("必须是有效的UUID。") from None
    if str(parsed) != value:
        raise ValueError("必须是规范形式的UUID。")
    return value


CanonicalUUID = Annotated[str, Field(min_length=36, max_length=36), AfterValidator(_canonical_uuid)]

# --- Protocols (Codex-implemented, duck-typed at runtime) ------------------


class AiLedger(Protocol):
    """Budget ledger protocol; the real implementation is Codex's ai_ledger."""

    def snapshot(self) -> dict[str, Any]: ...

    def save_budget(
        self,
        key: str,
        expected_version: int,
        currency: str | None,
        cycle_limit_micros: int | None,
        per_call_limit_micros: int | None,
    ) -> dict[str, Any]: ...

    def reserve(
        self,
        attempt_id: str,
        key: str,
        request_digest: str,
        reserve_micros: int,
        currency: str,
        expected_version: int,
        purpose: str,
    ) -> dict[str, Any]: ...

    def mark_dispatched(self, attempt_id: str) -> bool: ...

    def close_unsent(self, attempt_id: str) -> None: ...

    def mark_unknown(self, attempt_id: str) -> None: ...

    def settle(self, attempt_id: str, actual_micros: int | None) -> None: ...

    def attempt(self, attempt_id: str) -> dict[str, Any] | None: ...


class AiMaterialBuilder(Protocol):
    """Restricted material builder protocol; the real one is Codex's ai_material."""

    def build(
        self, purpose: str, input_text: str, selected_goal_ids: list[str], expected_revision: int
    ) -> dict[str, Any]: ...


class AiTransport(Protocol):
    """Test-fixture transport. Production has no implementation of this at all."""

    def describe(self) -> dict[str, Any]: ...

    def send(self, frozen_request: dict[str, Any]) -> dict[str, Any]: ...


# --- HTTP request models (R1 §6) ------------------------------------------


class LiveStageRequest(StrictModel):
    """Explicit trial -> monthly confirmation; the acknowledgement must be literally true."""

    expected_settings_version: int = Field(strict=True, ge=0)
    expected_policy_version: int = Field(strict=True, ge=0)
    acknowledge: Literal[True]

    @field_validator("acknowledge", mode="before")
    @classmethod
    def require_json_true(cls, value):
        """Only the JSON literal true counts; 1 and 1.0 are refused."""
        if value is not True:
            raise ValueError("acknowledge must be the boolean true")
        return value


class BudgetPlanSave(StrictModel):
    expected_settings_version: int = Field(strict=True, ge=0)
    currency: CURRENCY | None = None
    cycle_limit_micros: BudgetMicros | None = None
    per_call_limit_micros: BudgetMicros | None = None


class PreparationRequest(StrictModel):
    """R1 §4: the input text keeps its original whitespace, including
    leading/trailing newlines (the builder rejects blank-only text)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    request_id: CanonicalUUID
    purpose: PURPOSE
    input_text: str = Field(min_length=1, max_length=MAX_INPUT_CHARS)
    selected_goal_ids: list[CanonicalUUID] = Field(
        max_length=MAX_SELECTED_GOALS
    )
    expected_revision: Revision
    # R1 §5 identity: a saved record, an explicit recovery scope, or a verified memory context.
    # All three stay optional so existing local and fixture drafts keep working unchanged.
    record_id: CanonicalUUID | None = None
    recovery_scope: RecoveryScope | None = None
    context: MemoryContextVerify | None = None


class JobSendRequest(StrictModel):
    request_digest: str = Field(min_length=16, max_length=128)
    expected_settings_version: int = Field(strict=True, ge=0)
    acknowledge_send: bool = Field(strict=True)

    @model_validator(mode="after")
    def require_explicit_true(self):
        # A JSON 1 / 1.0 must not count as the explicit send acknowledgement.
        if self.acknowledge_send is not True:
            raise ValueError("必须显式确认发送。")
        return self


class JobCancelRequest(StrictModel):
    request_digest: str = Field(min_length=16, max_length=128)


# --- Service-level views ---------------------------------------------------


class Preparation:
    """One in-memory draft. Personal content never touches disk."""

    def __init__(
        self,
        job_id: str,
        mode: JOB_MODE,
        material: dict[str, Any],
        material_digest: str,
        request_digest: str,
        expires_at: datetime,
        settings_version: int,
        sendable: bool,
        missing: list[str],
        frozen_request: dict[str, Any] | None,
        revision: int,
    ) -> None:
        self.job_id = job_id
        self.mode = mode
        self.material = material
        self.material_digest = material_digest
        self.request_digest = request_digest
        self.expires_at = expires_at
        self.settings_version = settings_version
        self.sendable = sendable
        self.missing = missing
        self.frozen_request = frozen_request
        self.revision = revision
        # Mutable outcome side, filled by send/cancel paths.
        self.state: JOB_STATE = "prepared"
        self.result: dict[str, Any] | None = None
        self.charge_state: CHARGE_STATE | None = None
        self.error_code: str | None = None
        self.message = ""
        self.attempt_id: str | None = None
        # The complete original request identity; send re-derives the material
        # from it and refuses any drift (R1 §5).
        self.intent: tuple | None = None

    def expires_in(self, now: datetime) -> float:
        return (self.expires_at - now).total_seconds()


def missing_requirements(snapshot: dict[str, Any], transport: AiTransport | None) -> list[str]:
    """Derive the human-checkable requirement gaps; production always misses all."""
    missing: list[str] = []
    if transport is None:
        missing.extend(["service", "quote", "credential"])
    if snapshot.get("cycle_limit_micros") is None or snapshot.get("per_call_limit_micros") is None:
        missing.append("budget_plan")
    return missing
