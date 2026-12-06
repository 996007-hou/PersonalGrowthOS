"""Explicit text and selected goal summaries for a local-only AI review draft."""

import hashlib
import json
from types import SimpleNamespace
from uuid import UUID

from backend.app.errors import AppError

PURPOSES = {"goal_plan", "record_facts", "recovery_plan"}


class AiMaterial:
    def __init__(self, database):
        self.database = database

    def build(
        self,
        purpose,
        input_text,
        selected_goal_ids,
        expected_revision,
        *,
        record_id=None,
        recovery_scope=None,
        context=None,
    ):
        if (
            not isinstance(purpose, str)
            or purpose not in PURPOSES
            or not isinstance(input_text, str)
            or not 1 <= len(input_text) <= 8000
            or not input_text.strip()
            or type(expected_revision) is not int
            or expected_revision < 0
            or not isinstance(selected_goal_ids, list)
            or len(selected_goal_ids) > 20
        ):
            raise AppError("VALIDATION_ERROR", "请核对用途、正文和主动选择的目标。", 422)
        try:
            ids = [str(UUID(str(value))) for value in selected_goal_ids]
        except (ValueError, TypeError, AttributeError):
            raise AppError("VALIDATION_ERROR", "请选择有效的目标。", 422) from None
        if len(ids) != len(set(ids)):
            raise AppError("VALIDATION_ERROR", "同一目标只需选择一次。", 422)
        with self.database.read() as connection:
            current = connection.execute("SELECT revision FROM app_state WHERE id=1").fetchone()[0]
            if current != expected_revision:
                raise AppError(
                    "AI_PREPARATION_INVALID", "资料已变化，请保留输入并重新核对草稿。", 409
                )
            goals = []
            for goal_id in ids:
                goal = connection.execute(
                    "SELECT id,title,deadline,success_criteria,status FROM goals WHERE id=?",
                    (goal_id,),
                ).fetchone()
                if goal is None or goal["status"] == "archived":
                    raise AppError("AI_PREPARATION_INVALID", "所选目标已不可用，请重新选择。", 409)
                goals.append(
                    {key: goal[key] for key in ("id", "title", "deadline", "success_criteria")}
                )
            context_material = None
            if context is not None:
                # Reuse the product's own verification (digests, scope, revision, ambiguity) instead
                # of a second, weaker reading of the same rows.
                from backend.app.memory_context_models import MemoryContextVerify
                from backend.app.memory_context_service import MemoryContextService

                body = (
                    context
                    if isinstance(context, MemoryContextVerify)
                    else MemoryContextVerify.model_validate(context)
                )
                if str(body.goal_id) not in ids:
                    raise AppError(
                        "AI_PREPARATION_INVALID",
                        "记忆选择不属于本次明确选择的目标，请重新选择。",
                        409,
                    )
                verified = MemoryContextService(
                    SimpleNamespace(database=self.database)
                ).verify(body)
                if not verified.get("ok") or verified.get("failures"):
                    raise AppError(
                        "AI_PREPARATION_INVALID",
                        "所选记忆已变化或不属于本次核对，请重新选择。",
                        409,
                    )
                items = verified.get("selected") or []
                if body.selections and len(items) != len(body.selections):
                    raise AppError(
                        "AI_PREPARATION_INVALID",
                        "所选记忆已变化或不属于本次核对，请重新选择。",
                        409,
                    )
                context_material = {
                    "goal_id": str(body.goal_id),
                    "task_id": None if body.task_id is None else str(body.task_id),
                    "expression": body.expression,
                    "request_digest": body.request_digest,
                    "revision": verified.get("revision"),
                    "items": items,
                }
            diagnosis = None
            if recovery_scope is not None:
                from backend.app.recovery_models import RecoveryScope
                from backend.app.recovery_service import diagnosis_in

                scope = (
                    recovery_scope
                    if isinstance(recovery_scope, RecoveryScope)
                    else RecoveryScope.model_validate(recovery_scope)
                )
                diagnosis = diagnosis_in(connection, scope)
                if not isinstance(diagnosis, dict):
                    raise AppError(
                        "AI_PREPARATION_INVALID", "本机诊断暂时无法生成，请稍后重试。", 409
                    )
            record = None
            if record_id is not None:
                # Only the current raw text and, if already confirmed, the fact that belongs to it.
                row = connection.execute(
                    "SELECT id,raw_text,occurred_on,analysis_status FROM records WHERE id=?",
                    (str(record_id),),
                ).fetchone()
                if row is None:
                    raise AppError(
                        "AI_PREPARATION_INVALID", "所选原文记录已不存在，请重新选择。", 409
                    )
                replaced = connection.execute(
                    "SELECT EXISTS(SELECT 1 FROM records WHERE supersedes_record_id=?)",
                    (str(record_id),),
                ).fetchone()[0]
                if replaced:
                    raise AppError(
                        "AI_PREPARATION_INVALID", "所选原文已被新版本替代，请重新选择。", 409
                    )
                fact = connection.execute(
                    "SELECT statement,occurred_on,duration_minutes,goal_id,task_id "
                    "FROM fact_events WHERE record_id=?",
                    (str(record_id),),
                ).fetchone()
                record = {
                    "id": row["id"],
                    "raw_text": row["raw_text"],
                    "occurred_on": row["occurred_on"],
                    "analysis_status": row["analysis_status"],
                    "confirmed_fact": (
                        None
                        if fact is None
                        else {
                            "statement": fact["statement"],
                            "occurred_on": fact["occurred_on"],
                            "duration_minutes": fact["duration_minutes"],
                            "goal_id": fact["goal_id"],
                            "task_id": fact["task_id"],
                        }
                    ),
                }
        result = {"purpose": purpose, "input_text": input_text, "goals": goals, "revision": current}
        # R1 §5: the record / scope / memory identity belongs to the material that is sent and
        # hashed. Keys are added only when supplied, so existing drafts keep their exact digests.
        if record is not None:
            result["record_id"] = record["id"]
            result["record"] = record
        if recovery_scope is not None:
            result["recovery_scope"] = recovery_scope
        if context_material is not None:
            result["context"] = context_material
        if recovery_scope is not None:
            result["recovery_scope"] = (
                recovery_scope
                if isinstance(recovery_scope, dict)
                else recovery_scope.model_dump(mode="json")
            )
        if diagnosis is not None:
            result["diagnosis"] = diagnosis
        try:
            raw = json.dumps(
                result, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        except UnicodeError:
            raise AppError(
                "VALIDATION_ERROR", "正文含无效的Unicode字符，请核对后重试。", 422
            ) from None
        if len(raw) > 64 * 1024:
            raise AppError(
                "VALIDATION_ERROR", "核对材料超过本机上限，请减少选择，不会自动截断正文。", 422
            )
        return result | {"material_digest": hashlib.sha256(raw).hexdigest()}
