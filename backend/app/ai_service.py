"""AI-foundation service: local draft state machine, admission, unknown protection (R1 §5).

Ownership: WorkBuddy. The ledger and material builder are Codex's; they are
consumed duck-typed (no runtime import of their modules, no circular import).
Production binds transport=None: sendable is permanently false and send is a
deterministic refusal with zero side effects. The test transport only exists
when injected through the create_app factory parameter.
"""

import hashlib
import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from backend.app.ai_models import (
    MAX_ACTIVE_PREPARATIONS,
    MAX_FROZEN_BYTES,
    MAX_SUMMARY_CHARS,
    PREPARATION_SECONDS,
    AiLedger,
    AiMaterialBuilder,
    AiTransport,
    BudgetPlanSave,
    JobCancelRequest,
    JobSendRequest,
    LiveStageRequest,
    Preparation,
    PreparationRequest,
    missing_requirements,
)
from backend.app.ai_quote import build_request
from backend.app.errors import AppError


def canonical_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    if len(encoded) > MAX_FROZEN_BYTES:
        raise AppError("AI_PREPARATION_INVALID", "这次核对内容超出本机处理上限，请缩短正文。", 422)
    return hashlib.sha256(encoded).hexdigest()


def _intent_of(body: PreparationRequest) -> tuple:
    """The complete original request identity, compared on re-reads."""
    return (
        body.purpose,
        body.input_text,
        tuple(body.selected_goal_ids),
        body.expected_revision,
        None if body.record_id is None else str(body.record_id),
        None if body.recovery_scope is None else body.recovery_scope.model_dump(mode="json"),
        None if body.context is None else body.context.model_dump(mode="json"),
    )


def _now_utc() -> datetime:
    return datetime.now(UTC)


class AiService:
    def __init__(
        self,
        ledger: AiLedger,
        material_builder: AiMaterialBuilder,
        *,
        transport: AiTransport | None = None,
        credentials: Any | None = None,
        clock=None,
    ) -> None:
        self._ledger = ledger
        self._material = material_builder
        self._transport = transport
        # H02: local credential storage (frozen R1 shape: status/replace/read). main.py passes the
        # real Credentials; tests inject a fixture so no test touches the system credential store.
        self._credentials = credentials
        self._clock = clock or _now_utc
        self._preparations: dict[str, Preparation] = {}
        self._lock = threading.RLock()

    # --- ledger/transport failure boundaries -------------------------------

    def _ledger_call(self, method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except AppError:
            raise
        except (OSError, sqlite3.Error) as cause:
            raise AppError(
                "AI_LEDGER_UNAVAILABLE",
                "本机用量记录暂时不可用，为避免重复计费已停止本次操作，请稍后重试。",
                503,
            ) from cause

    def _descriptor(self) -> dict[str, Any] | None:
        if self._transport is None:
            return None
        descriptor = self._transport.describe()
        if not isinstance(descriptor, dict) or descriptor.get("mode") not in {
            "test_fixture",
            "live",
        }:
            raise AppError("VALIDATION_ERROR", "服务描述不完整，请检查服务接入。", 422)
        if descriptor.get("mode") == "live" and self._credentials is None:
            raise AppError("VALIDATION_ERROR", "实时服务需要注入凭据模块。", 422)
        if (
            not isinstance(descriptor, dict)
            or not isinstance(descriptor.get("provider"), str)
            or not isinstance(descriptor.get("model"), str)
            or descriptor.get("currency") not in {"CNY", "USD"}
            or not isinstance(descriptor.get("quote_version"), str)
            or isinstance(descriptor.get("reserve_micros"), bool)
            or not isinstance(descriptor.get("reserve_micros"), int)
            or not 0 < descriptor["reserve_micros"] <= 2**53 - 1
            or set(descriptor)
            != {"mode", "provider", "model", "currency", "quote_version", "reserve_micros"}
        ):
            raise AppError("VALIDATION_ERROR", "测试服务描述不完整，请检查测试构造。", 422)
        return descriptor

    # --- settings -----------------------------------------------------------

    def settings(self, revision: int) -> dict[str, Any]:
        snapshot = self._ledger_call(self._ledger.snapshot)
        return self._settings_response(snapshot, revision)

    # --- live stage (H05) ---------------------------------------------------

    def live_snapshot(self) -> dict[str, Any]:
        return self._ledger_call(self._ledger.live_snapshot)

    def transition_live_stage(
        self, key: str, body: LiveStageRequest, revision: int
    ) -> dict[str, Any]:
        snapshot = self._ledger_call(
            self._ledger.transition_live_stage,
            key,
            body.expected_settings_version,
            body.expected_policy_version,
        )
        return {**snapshot, "revision": revision}

    def save_budget(self, key: str, body: BudgetPlanSave, revision: int) -> dict[str, Any]:
        snapshot = self._ledger_call(
            self._ledger.save_budget,
            key,
            body.expected_settings_version,
            body.currency,
            body.cycle_limit_micros,
            body.per_call_limit_micros,
        )
        return self._settings_response(snapshot, revision)

    def _settings_response(self, snapshot: dict[str, Any], revision: int) -> dict[str, Any]:
        descriptor = self._descriptor() if self._transport is not None else None
        missing = self._missing(snapshot)
        sendable = not missing
        credential = self._credential_status()
        return {
            "mode": descriptor["mode"] if descriptor else "unconfigured",
            "provider": descriptor["provider"] if descriptor else None,
            "model": descriptor["model"] if descriptor else None,
            "has_credential": bool(credential["has_credential"]) if credential else False,
            "credential_generation": (
                str(credential["credential_generation"]) if credential else None
            ),
            "credential_supported": bool(credential["supported"]) if credential else False,
            "sendable": sendable,
            "missing": missing,
            "budget": snapshot,
            "revision": revision,
        }

    # --- local credential storage (H02, frozen R1 shape) --------------------

    def _credential_call(self, method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except AppError:
            raise
        except OSError as cause:
            raise AppError(
                "AI_CREDENTIAL_UNAVAILABLE",
                "本机凭据存储暂时不可用，请稍后重试。",
                503,
            ) from cause

    def _credential_status(self) -> dict[str, Any] | None:
        """None means no storage module is wired (production before H02 wiring)."""
        if self._credentials is None:
            return None
        status = self._credential_call(self._credentials.status)
        if (
            not isinstance(status, dict)
            or not isinstance(status.get("has_credential"), bool)
            or not isinstance(status.get("credential_generation"), str)
            or not isinstance(status.get("supported"), bool)
        ):
            raise AppError("VALIDATION_ERROR", "凭据模块状态异常，拒绝继续。", 422)
        return status

    def credential_status(self) -> dict[str, Any]:
        """Status for the routes; unwired storage reports "not supported" instead of failing."""
        status = self._credential_status()
        if status is None:
            raise AppError(
                "AI_CREDENTIAL_UNAVAILABLE", "本机不支持安全的凭据存储。", 503
            )
        return status

    def save_credential(self, key: str, expected_generation: str) -> dict[str, Any]:
        if self._credentials is None:
            raise AppError("AI_CREDENTIAL_UNAVAILABLE", "本机不支持安全的凭据存储。", 503)
        if not key:
            # Fixed copy only: the submitted text is never echoed back.
            raise AppError("AI_CREDENTIAL_MISSING", "请填写凭据后再保存。", 422)
        if len(key) > 512 or any(not 33 <= ord(character) <= 126 for character in key):
            raise AppError(
                "AI_CREDENTIAL_INVALID",
                "凭据格式不正确：应为不超过512个可见ASCII字符。",
                422,
            )
        return self._credential_call(self._credentials.replace, key, expected_generation)

    def clear_credential(self, expected_generation: str) -> dict[str, Any]:
        if self._credentials is None:
            raise AppError("AI_CREDENTIAL_UNAVAILABLE", "本机不支持安全的凭据存储。", 503)
        # Frozen R1: clearing replaces the value with None and leaves a fresh tombstone generation.
        return self._credential_call(self._credentials.replace, None, expected_generation)

    def _missing(self, snapshot: dict[str, Any]) -> list[str]:
        """Requirement gaps; a saved plan that does not match the fixture
        descriptor (currency / per-call / cycle headroom) still counts as
        missing so settings and preparations never claim sendable."""
        missing = missing_requirements(snapshot, self._transport)
        if self._transport is not None and self._budget_mismatch(snapshot):
            if "budget_plan" not in missing:
                missing.append("budget_plan")
        descriptor = self._descriptor()
        if descriptor is not None and descriptor.get("mode") == "live":
            # A selected live service without a stored key is still not sendable.
            credential = self._credential_status()
            if (credential is None or not credential["has_credential"]) and (
                "credential" not in missing
            ):
                missing.append("credential")
        return missing

    def _assert_live_admission(self) -> None:
        """Live send gate, checked before the claim is taken (H03).

        Hiding the button in the UI is an affordance, not a gate: a client can
        still POST directly. A live request whose key is stably missing refuses
        here, so nothing is claimed, reserved or dispatched and no conservative
        unknown fee can be recorded for a request that was never allowed to
        leave. Fixture and local-draft modes carry no key and keep their
        historical paths. Storage that cannot be read is still unknown, not
        missing, and keeps its own unavailable failure.
        """
        descriptor = self._descriptor()
        if descriptor is None or descriptor.get("mode") != "live":
            return
        credential = self._credential_status()
        if credential is None or not credential["has_credential"]:
            raise AppError(
                "AI_CREDENTIAL_MISSING",
                "本机没有可用的API Key，这次没有发送，也没有产生任何费用；请先在设置里配置 Key。",
                422,
            )

    # --- preparations -------------------------------------------------------

    def _evict_expired(self, now: datetime) -> None:
        expired = [job for job, prep in self._preparations.items() if prep.expires_at <= now]
        for job in expired:
            del self._preparations[job]

    def prepare(self, body: PreparationRequest) -> dict[str, Any]:
        now = self._clock()
        intent = _intent_of(body)
        with self._lock:
            self._evict_expired(now)
            existing = self._preparations.get(body.request_id)
            if existing is not None:
                return self._adopt_or_conflict(existing, body, intent, now)
            if len(self._preparations) >= MAX_ACTIVE_PREPARATIONS:
                raise AppError(
                    "AI_PREPARATION_INVALID",
                    "有效核对草稿已达上限，请先处理或等待现有草稿过期。",
                    422,
                )
        material = self._build_material(body)
        with self._lock:
            now = self._clock()
            self._evict_expired(now)
            # A concurrent request with the same UUID may have completed its
            # draft while this one was building its material.
            existing = self._preparations.get(body.request_id)
            if existing is not None:
                return self._adopt_or_conflict(existing, body, intent, now)
            if len(self._preparations) >= MAX_ACTIVE_PREPARATIONS:
                raise AppError(
                    "AI_PREPARATION_INVALID",
                    "有效核对草稿已达上限，请先处理或等待现有草稿过期。",
                    422,
                )
            prep = self._freeze(body, material, now)
            self._preparations[prep.job_id] = prep
            return self._prepare_response(prep, now)

    def _adopt_or_conflict(
        self, existing: Preparation, body: PreparationRequest, intent: tuple, now: datetime
    ) -> dict[str, Any]:
        if existing.state != "prepared":
            # An outcome already exists for this id: only query it.
            return self._job_response(existing)
        if existing.intent != intent:
            raise AppError(
                "AI_IDEMPOTENCY_CONFLICT",
                "这次请求编号已被不同内容使用，请刷新页面后重新准备。",
                409,
            )
        return self._prepare_response(self._recheck(existing, body, now), now)

    def _build_material(self, body: PreparationRequest) -> dict[str, Any]:
        descriptor = self._descriptor()
        if descriptor is not None and descriptor.get("mode") == "live":
            # Live drafts must name their identity; a fixture or local draft may omit them.
            if body.purpose == "record_facts" and body.record_id is None:
                raise AppError(
                    "AI_PREPARATION_INVALID", "在线核对事实需要选择一条已保存的原文记录。", 422
                )
            if body.purpose == "recovery_plan" and body.recovery_scope is None:
                raise AppError(
                    "AI_PREPARATION_INVALID", "在线恢复计划需要明确观察范围。", 422
                )
        if body.context is not None:
            # The memory choice is only valid for the text that named the association.
            expression = (body.context.expression or "").strip()
            if expression and expression not in body.input_text:
                raise AppError(
                    "AI_PREPARATION_INVALID",
                    "记忆关联表达没有出现在本次正文，请重写正文或重新选择记忆。",
                    409,
                )
        try:
            # Identity keys are passed only when supplied, so existing stubs and the old drafts
            # keep the historical call shape and identical digests.
            identity: dict[str, Any] = {}
            if body.record_id is not None:
                identity["record_id"] = body.record_id
            if body.recovery_scope is not None:
                identity["recovery_scope"] = body.recovery_scope.model_dump(mode="json")
            if body.context is not None:
                identity["context"] = body.context.model_dump(mode="json")
            return self._material.build(
                body.purpose,
                body.input_text,
                list(body.selected_goal_ids),
                body.expected_revision,
                **identity,
            )
        except AppError:
            raise
        except (OSError, sqlite3.Error) as cause:
            raise AppError(
                "AI_PREPARATION_INVALID",
                "本机资料暂时无法读取，请稍后重新准备核对内容。",
                422,
            ) from cause

    def _build_material_from_intent(self, prep: Preparation) -> dict[str, Any]:
        """Re-derive the material from the retained original request intent
        (R1 §5: send re-verifies sources; a changed draft must never be
        silently dispatched along an old confirmation)."""
        (
            purpose,
            input_text,
            goal_ids,
            expected_revision,
            record_id,
            recovery_scope,
            context,
        ) = prep.intent  # type: ignore[misc]
        try:
            identity: dict[str, Any] = {}
            if record_id is not None:
                identity["record_id"] = record_id
            if recovery_scope is not None:
                identity["recovery_scope"] = recovery_scope
            if context is not None:
                identity["context"] = context
            return self._material.build(
                purpose, input_text, list(goal_ids), expected_revision, **identity
            )
        except AppError:
            raise
        except (OSError, sqlite3.Error) as cause:
            raise AppError(
                "AI_PREPARATION_INVALID",
                "本机资料暂时无法读取，请稍后重新准备核对内容。",
                422,
            ) from cause

    def _recheck(self, prep: Preparation, body: PreparationRequest, now: datetime) -> Preparation:
        """Every re-read re-verifies material, settings and the actual moment."""
        material = self._build_material(body)
        snapshot = self._ledger_call(self._ledger.snapshot)
        prep.material = material
        prep.intent = _intent_of(body)
        prep.revision = int(material["revision"])
        prep.settings_version = int(snapshot["settings_version"])
        prep.expires_at = now + timedelta(seconds=PREPARATION_SECONDS)
        frozen = self._frozen_request(material)
        prep.material_digest = str(material["material_digest"])
        prep.request_digest = canonical_digest(frozen)
        prep.frozen_request = frozen if self._transport is not None else None
        prep.mode = (
            (self._descriptor() or {}).get("mode", "local_draft")
            if self._transport is not None
            else "local_draft"
        )
        missing = self._missing(snapshot)
        prep.missing = missing
        prep.sendable = not missing
        return prep

    def _budget_mismatch(self, snapshot: dict[str, Any]) -> bool:
        descriptor = self._descriptor()
        if descriptor is None:
            return False
        return (
            snapshot.get("currency") != descriptor["currency"]
            or snapshot.get("per_call_limit_micros") is None
            or snapshot.get("per_call_limit_micros") < descriptor["reserve_micros"]
            or snapshot.get("cycle_limit_micros") is None
            or snapshot.get("cycle_limit_micros") < descriptor["reserve_micros"]
        )

    def _frozen_request(self, material: dict[str, Any]) -> dict[str, Any]:
        descriptor = self._descriptor()
        if descriptor is not None and descriptor.get("mode") == "live":
            # Live packages are the exact object the transport posts: body plus its own quote.
            status = self._credential_status()
            generation = status["credential_generation"] if status else None
            if not generation:
                raise AppError(
                    "AI_CREDENTIAL_MISSING", "尚未保存本机API Key，请先在设置里配置。", 422
                )
            return build_request(material, generation)
        frozen: dict[str, Any] = {"schema_version": 1, "material": material}
        if descriptor is not None:
            frozen = {"schema_version": 1, "transport": descriptor, "material": material}
        return frozen

    def _freeze(
        self, body: PreparationRequest, material: dict[str, Any], now: datetime
    ) -> Preparation:
        snapshot = self._ledger_call(self._ledger.snapshot)
        frozen = self._frozen_request(material)
        missing = self._missing(snapshot)
        prep = Preparation(
            job_id=body.request_id,
            mode=(
                (self._descriptor() or {}).get("mode", "local_draft")
                if self._transport is not None
                else "local_draft"
            ),
            material=material,
            material_digest=str(material["material_digest"]),
            request_digest=canonical_digest(frozen),
            expires_at=now + timedelta(seconds=PREPARATION_SECONDS),
            settings_version=int(snapshot["settings_version"]),
            sendable=not missing,
            missing=missing,
            frozen_request=frozen if self._transport is not None else None,
            revision=int(material["revision"]),
        )
        prep.intent = _intent_of(body)
        return prep

    def _prepare_response(self, prep: Preparation, now: datetime) -> dict[str, Any]:
        return {
            "job_id": prep.job_id,
            "mode": prep.mode,
            "material": prep.material,
            "material_digest": prep.material_digest,
            "request_digest": prep.request_digest,
            "expires_at": prep.expires_at.isoformat(),
            "settings_version": prep.settings_version,
            "sendable": prep.sendable,
            "missing": list(prep.missing),
            "frozen_request": prep.frozen_request,
            "revision": prep.revision,
        }

    # --- send ----------------------------------------------------------------

    def send(self, job_id: str, key: str, body: JobSendRequest) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            self._evict_expired(now)
            prep = self._preparations.get(job_id)
        if prep is None:
            # After a restart nothing prepared survives; dispatched attempts are unknown.
            raise AppError("AI_JOB_NOT_FOUND", "这份核对草稿不存在或已过期，请重新准备。", 404)
        # Deterministic production refusal: no transport means nothing was ever
        # sent, so any send is refused before any state or budget mutation.
        if self._transport is None:
            raise AppError(
                "AI_SEND_UNAVAILABLE",
                "还没有选择服务与报价，这次不会发送任何内容；本机核对草稿仍然保留。",
                409,
            )
        with self._lock:
            if prep.state != "prepared":
                self._assert_same_send_command(prep, key, body)
                return self._job_response(prep)
            if body.request_digest != prep.request_digest:
                raise AppError(
                    "AI_PREPARATION_INVALID",
                    "核对内容已变化，请重新准备后再确认发送。",
                    422,
                )
            # A live request without a stored key refuses before the claim, so a
            # direct POST can never reserve, dispatch or record an unknown fee.
            self._assert_live_admission()
            # Atomic claim: no other key can send, and cancel cannot slip in
            # between validation and reservation.
            prep.state = "sending"
            prep.message = "正在按这次核对内容处理。"
            prep._send_command = (key, body.request_digest, body.expected_settings_version)  # type: ignore[attr-defined]

        def revert_claim() -> None:
            with self._lock:
                if prep.state == "sending":
                    prep.state = "prepared"
                    prep.message = ""
                    prep._send_command = None  # type: ignore[attr-defined]

        try:
            # Re-derive the material from the retained original intent: any
            # source drift (revision or content) refuses without reserving.
            rebuilt = self._build_material_from_intent(prep)
            frozen = self._frozen_request(rebuilt)
            if (
                canonical_digest(frozen) != prep.request_digest
                or str(rebuilt["material_digest"]) != prep.material_digest
            ):
                raise AppError(
                    "AI_PREPARATION_INVALID",
                    "所选资料或服务条件已变化，请重新准备后再确认发送。",
                    409,
                )
            snapshot = self._ledger_call(self._ledger.snapshot)
            if (
                body.expected_settings_version != prep.settings_version
                or int(snapshot["settings_version"]) != prep.settings_version
            ):
                raise AppError(
                    "AI_BUDGET_CONFLICT",
                    "预算或设置刚被修改，请重新核对后再次发送。",
                    409,
                )
            descriptor = self._descriptor()
        except AppError:
            revert_claim()
            raise
        try:
            attempt = self._ledger_call(
                self._ledger.reserve,
                job_id,  # the client can only ever query by this UUID, also after restart
                key,
                body.request_digest,
                (
                    prep.frozen_request["quote"]["reserve_micros"]
                    if descriptor.get("mode") == "live"
                    else descriptor["reserve_micros"]
                ),
                descriptor["currency"],
                body.expected_settings_version,
                prep.material["purpose"],
                # Fixture transports and their stubs keep the historical call shape.
                **({"live": True} if descriptor.get("mode") == "live" else {}),
            )
        except AppError:
            revert_claim()
            raise
        with self._lock:
            if prep.state != "sending":
                # Cancel won the race during admission; nothing was dispatched.
                try:
                    self._ledger_call(self._ledger.close_unsent, attempt["attempt_id"])
                except AppError:
                    pass
                return self._job_response(prep)
            prep.attempt_id = str(attempt["attempt_id"])
        try:
            dispatched = self._ledger_call(self._ledger.mark_dispatched, attempt["attempt_id"])
        except AppError:
            # The durable dispatch marker failed, so nothing left the machine.
            # Best effort release; a still-broken ledger is resolved by recover()
            # on the next start (reserved → UNSENT, zero fee).
            try:
                self._ledger_call(self._ledger.close_unsent, attempt["attempt_id"])
            except AppError:
                pass
            with self._lock:
                prep.state = "failed"
                prep.charge_state = None
                prep.error_code = "AI_LEDGER_UNAVAILABLE"
                prep.message = "发送许可未能记录，本次没有派出，也没有费用；请稍后重新准备。"
            return self._job_response(prep)
        if not dispatched:
            # Never downgrade an already settled/finished attempt to unknown.
            row = self._ledger_call(self._ledger.attempt, attempt["attempt_id"])
            if row is not None and row.get("phase") == "finished":
                status = self._attempt_status(row, prep.revision)
                with self._lock:
                    prep.state = status["state"]  # type: ignore[assignment]
                    prep.charge_state = status["charge_state"]
                    prep.error_code = status["error_code"]
                    prep.message = status["message"]
                return status
            self._ledger_call(self._ledger.mark_unknown, attempt["attempt_id"])
            with self._lock:
                prep.state = "unknown"
                prep.charge_state = "unverified"
                prep.message = "这次发送的许可状态无法确认，请查询这次请求。"
            return self._job_response(prep)
        return self._dispatch(prep, attempt)

    def _stale_after_dispatch(self, prep: Preparation) -> bool:
        """Live only: did the key or the source move while the answer was in flight?

        Money is already settled at this point, so this decides only whether the text may be shown.
        """
        try:
            status = self._credential_status()
            if status is None:
                return True
            if str(status["credential_generation"]) != str(
                prep.frozen_request.get("credential_generation")
            ):
                return True
            rebuilt = self._build_material_from_intent(prep)
            return canonical_digest(self._frozen_request(rebuilt)) != prep.request_digest
        except AppError:
            return True

    def _dispatch(self, prep: Preparation, attempt: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._transport.send(prep.frozen_request)  # type: ignore[union-attr]
        except Exception:
            self._ledger_call(self._ledger.mark_unknown, attempt["attempt_id"])
            with self._lock:
                prep.state = "unknown"
                prep.charge_state = "unverified"
                prep.message = "这次发送结果不确定，可能仍会计费；请查询这次请求，不要重复发送。"
            return self._job_response(prep)
        actual = self._trusted_actual(response)
        stale = False
        if (self._descriptor() or {}).get("mode") == "live":
            block_reason = response.get("block_reason") if isinstance(response, dict) else None
            self._ledger_call(
                self._ledger.settle, attempt["attempt_id"], actual, block_reason=block_reason
            )
            # The transport already validated the candidate against the exact material; only the
            # outer shape is re-checked here so nothing loose reaches the local preview.
            live_candidate = response.get("candidate") if isinstance(response, dict) else None
            stale = self._stale_after_dispatch(prep)
            candidate = (
                live_candidate
                if not stale
                and isinstance(live_candidate, dict)
                and isinstance(live_candidate.get("kind"), str)
                and isinstance(live_candidate.get("summary"), str)
                else None
            )
        else:
            self._ledger_call(self._ledger.settle, attempt["attempt_id"], actual)
            candidate = (
                {
                    "kind": response["candidate"]["kind"],
                    "summary": response["candidate"]["summary"],
                }
                if self._response_is_valid(response)
                else None
            )
        with self._lock:
            if prep.state == "sending":
                prep.charge_state = "settled" if actual is not None else "unverified"
                if candidate is None and stale:
                    prep.state = "stale"
                    prep.error_code = "AI_PREPARATION_INVALID"
                    prep.result = None
                    prep.message = (
                        "发送期间资料或凭据已变化，本次候选已丢弃；费用按响应结算保留，请重新准备。"
                    )
                elif candidate is None:
                    prep.state = "failed"
                    prep.error_code = "VALIDATION_ERROR"
                    prep.message = (
                        "服务返回的候选内容格式无效，已丢弃；费用按响应结算保留，请重新准备。"
                        if actual is not None
                        else "服务返回的候选内容格式无效，已丢弃；费用待核对，请重新准备。"
                    )
                else:
                    prep.state = "ready"
                    prep.result = candidate
                    prep.message = "本机核对完成，仍未保存任何业务变更。"
            else:
                # Cancelled while in flight: the fee is kept, but live content is discarded.
                prep.charge_state = "settled" if actual is not None else "unverified"
                live = (self._descriptor() or {}).get("mode") == "live"
                prep.result = None if live else candidate
                prep.message = (
                    "等待期间你已取消；费用按响应结算保留，候选正文已丢弃。"
                    if live
                    else "等待期间你已取消；结果仅留档，费用按响应结算保留。"
                )
        return self._job_response(prep)

    @staticmethod
    def _response_is_valid(response: Any) -> bool:
        """Strict fixture-response shape: exactly {candidate, actual_micros},
        candidate exactly {kind, summary}; any extra or missing field rejects."""
        if not isinstance(response, dict) or set(response) != {"candidate", "actual_micros"}:
            return False
        candidate = response["candidate"]
        if not isinstance(candidate, dict) or set(candidate) != {"kind", "summary"}:
            return False
        if candidate["kind"] != "fixture_result":
            return False
        summary = candidate["summary"]
        if not isinstance(summary, str) or not 1 <= len(summary) <= MAX_SUMMARY_CHARS:
            return False
        actual = response["actual_micros"]
        if actual is None:
            return True
        return isinstance(actual, int) and not isinstance(actual, bool) and 0 <= actual <= 2**53 - 1

    @staticmethod
    def _trusted_actual(response: Any) -> int | None:
        if isinstance(response, dict) and "actual_micros" in response:
            value = response["actual_micros"]
            if value is None:
                return None
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2**53 - 1:
                return value
        return None

    @staticmethod
    def _assert_same_send_command(prep: Preparation, key: str, body: JobSendRequest) -> None:
        command = getattr(prep, "_send_command", None)
        if command is None:
            # Outcome survived without a recorded command (defensive); identical
            # digest retries are read-only, anything else conflicts.
            if body.request_digest != prep.request_digest:
                raise AppError(
                    "AI_IDEMPOTENCY_CONFLICT",
                    "这次发送请求与原命令不一致，请查询原请求。",
                    409,
                )
            return
        if command != (key, body.request_digest, body.expected_settings_version):
            raise AppError(
                "AI_IDEMPOTENCY_CONFLICT",
                "这次发送请求与原命令不一致，请查询原请求。",
                409,
            )

    # --- status / cancel -----------------------------------------------------

    def _revalidate_before_return(self, prep: Preparation) -> None:
        """A ready answer may only be shown or adopted while its key and source still match.

        The world can move after the send finished (a new key, an edited record), so every read of a
        ready live draft re-checks it instead of trusting the state it had at dispatch time.
        """
        if prep.state != "ready" or prep.result is None:
            return
        if (self._descriptor() or {}).get("mode") != "live":
            return
        if self._stale_after_dispatch(prep):
            with self._lock:
                prep.state = "stale"
                prep.result = None
                prep.error_code = "AI_PREPARATION_INVALID"
                prep.message = (
                    "资料或凭据已变化，本次候选已失效；费用已按响应结算保留，请重新准备。"
                )

    def status(self, job_id: str, revision: int) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            self._evict_expired(now)
            prep = self._preparations.get(job_id)
        if prep is not None:
            self._revalidate_before_return(prep)
            return self._job_response(prep)
        attempt = self._ledger_call(self._ledger.attempt, job_id)
        if attempt is None:
            raise AppError("AI_JOB_NOT_FOUND", "没有找到这次请求，请检查后重试。", 404)
        return self._attempt_status(attempt, revision)

    def _attempt_status(self, attempt: dict[str, Any], revision: int) -> dict[str, Any]:
        phase = attempt.get("phase")
        charge = attempt.get("charge_state")
        reason = attempt.get("reason_code")
        # Ledger reason codes (Codex): UNSENT / INTERRUPTED / RESULT_UNKNOWN /
        # NO_USAGE / COST_OVER_BOUND / null. Only UNSENT means a definitive
        # never-dispatched close; everything else keeps its fee semantics.
        state: str
        error_code: str | None = None
        message: str
        if phase == "reserved":
            state = "cancelled"
            message = "这份准备未派出，已关闭，没有费用。"
        elif phase == "dispatched":
            state = "unknown"
            message = "这次发送已派出，结果不确定，可能仍会计费。"
        elif phase == "unknown":
            state = "unknown"
            message = "这次发送结果不确定，可能仍会计费；请勿凭此重复发送。"
        elif reason == "UNSENT":
            state = "cancelled"
            message = "这份准备未派出，已关闭，没有费用。"
        else:
            state = "stale"
            error_code = "RESULT_NOT_RETAINED"
            message = "程序重启后结果未保留，已产生的费用保留记录；如需使用请重新准备核对。"
        return {
            "job_id": str(attempt["attempt_id"]),
            "mode": (
                (self._descriptor() or {}).get("mode", "local_draft")
                if self._transport is not None
                else "local_draft"
            ),
            "state": state,  # type: ignore[dict-item]
            "request_digest": str(attempt["request_digest"]),
            "result": None,
            "charge_state": charge,
            "error_code": error_code,
            "message": message,
            "revision": revision,
        }

    def cancel(
        self, job_id: str, key: str, body: JobCancelRequest, revision: int
    ) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            self._evict_expired(now)
            prep = self._preparations.get(job_id)
        if prep is None:
            attempt = self._ledger_call(self._ledger.attempt, job_id)
            if attempt is None:
                raise AppError("AI_JOB_NOT_FOUND", "没有找到这次请求，请检查后重试。", 404)
            if body.request_digest != str(attempt["request_digest"]):
                raise AppError(
                    "AI_PREPARATION_INVALID", "这次取消与原请求不一致，请查询原请求。", 422
                )
            if attempt.get("phase") == "reserved":
                self._ledger_call(self._ledger.close_unsent, job_id)
                return self._attempt_status(
                    {**attempt, "phase": "finished", "reason_code": "UNSENT"}, revision
                )
            return self._attempt_status(attempt, revision)
        if body.request_digest != prep.request_digest:
            raise AppError("AI_PREPARATION_INVALID", "这次取消与原请求不一致，请查询原请求。", 422)
        with self._lock:
            if prep.state == "prepared":
                prep.state = "cancelled"
                prep.charge_state = None
                prep.message = "已取消这份核对草稿，没有发送也没有费用。"
            elif prep.state == "sending":
                if prep.attempt_id is None:
                    # Admission is still in flight; the reservation may not even
                    # exist yet, and nothing has been dispatched either way.
                    # send() re-checks the state after reserve and releases it.
                    prep.state = "cancelled"
                    prep.charge_state = None
                    prep.message = "已取消这次发送；尚未派出，没有费用。"
                else:
                    row = self._ledger_call(self._ledger.attempt, prep.attempt_id)
                    phase = row.get("phase") if row else None
                    if phase == "reserved":
                        self._ledger_call(self._ledger.close_unsent, prep.attempt_id)
                        prep.state = "cancelled"
                        prep.charge_state = "settled"
                        prep.message = "已取消；请求未派出，已按未发送关闭，没有费用。"
                    else:
                        if phase not in (None, "finished"):
                            self._ledger_call(self._ledger.mark_unknown, prep.attempt_id)
                        # Dispatch already happened; stopping the wait cannot refund it.
                        prep.state = "unknown"
                        prep.charge_state = "unverified"
                        prep.message = "已停止等待，但请求已派出，可能仍会计费；请查询这次请求。"
            # ready/failed/unknown/cancelled/stale: nothing to cancel, read-only.
        return self._job_response(prep)

    # --- lifecycle hooks ------------------------------------------------------

    def invalidate_preparations(self) -> None:
        """Called by main after a G restore commit: RAM drafts/candidates die,
        the ledger and its fees are untouched."""
        with self._lock:
            self._preparations.clear()

    # --- response assembly ----------------------------------------------------

    def _job_response(self, prep: Preparation) -> dict[str, Any]:
        return {
            "job_id": prep.job_id,
            "mode": prep.mode,
            "state": prep.state,
            "request_digest": prep.request_digest,
            "result": prep.result,
            "charge_state": prep.charge_state,
            "error_code": prep.error_code,
            "message": prep.message,
            "revision": prep.revision,
        }
