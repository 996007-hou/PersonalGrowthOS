"""Confirmed, source-bound memories; privacy deletion clears all memory text copies."""

import json

from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.memory_models import MemoryDefinition
from backend.app.record_service import record_in, source_digest
from backend.app.service import canonical, digest, identifier, revision

DEFINITION = ("kind", "content", "scope", "goal_id", "context", "original_misunderstanding")


def memory_source(connection, record_id):
    record = record_in(connection, record_id)
    fact = record["confirmed_fact"]
    if not fact:
        return None
    action = connection.execute(
        "SELECT revision_before,revision_after FROM actions WHERE id=?",
        (fact["confirmed_action_id"],),
    ).fetchone()
    goal = connection.execute("SELECT status FROM goals WHERE id=?", (fact["goal_id"],)).fetchone()
    effective = bool(action and action["revision_after"] > action["revision_before"])
    return {
        "record_id": record_id,
        "fact_id": fact["id"],
        "goal_id": fact["goal_id"],
        "goal_title": fact["goal_title"],
        "task_id": fact["task_id"],
        "confirmed_action_id": fact["confirmed_action_id"],
        "source_digest": digest(
            {
                "record_digest": source_digest(record),
                "fact": {key: fact[key] for key in fact if key not in {"goal_title", "task_title"}},
                "confirmed_effective": effective,
            }
        ),
        "valid": bool(
            fact["valid"]
            and effective
            and not record["superseded_by_id"]
            and (not goal or goal["status"] != "archived")
        ),
        "superseded_by_id": record["superseded_by_id"],
    }


def require_source(source):
    if not source or not source["valid"]:
        raise AppError(
            "MEMORY_SOURCE_INVALID", "来源未核对、已替代或关联目标已删除，请重新核对来源。", 409
        )


def source_memory(connection, fact_id):
    return connection.execute(
        "SELECT id,state FROM memories WHERE source_fact_id=?", (fact_id,)
    ).fetchone()


def check_definition(source, definition):
    if definition["scope"] == "goal" and definition["goal_id"] != source["goal_id"]:
        raise AppError("MEMORY_SCOPE_MISMATCH", "记忆只能关联这条确认来源的目标。")


def current_memory(connection, memory_id):
    row = connection.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
    if not row:
        raise AppError("NOT_FOUND", "这条记忆不存在。", 404)
    version = connection.execute(
        "SELECT * FROM memory_versions WHERE memory_id=? AND version=?",
        (memory_id, row["current_version"]),
    ).fetchone()
    if not version:
        raise AppError("MEMORY_BASIS_CHANGED", "记忆版本无法核对，请重新读取。", 409)
    definition = {key: version[key] for key in DEFINITION}
    source = memory_source(connection, row["source_record_id"])
    reasons = []
    if row["state"] != "deleted" and (
        not source or not source["valid"] or source["source_digest"] != row["source_digest"]
    ):
        reasons.append("来源已变化或当前不适用；请到当前原文重新核对，这条记忆暂不有效。")
    result = {
        "id": memory_id,
        **definition,
        "version": row["current_version"],
        "state": row["state"],
        "disabled": bool(row["disabled"]),
        "effective_state": "deleted"
        if row["state"] == "deleted"
        else "needs_review"
        if reasons
        else "confirmed",
        "review_reasons": reasons,
        "source": source,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_action_id": row["deleted_action_id"],
        "deleted_at": row["deleted_at"],
    }
    result["basis_digest"] = digest(result)
    return result


def option(operation, source, definition=None, before=None, memory=None):
    disabled = memory["disabled"] if memory else None
    if operation == "adopt":
        impact = {
            "before": None,
            "after": definition,
            "clears_history": False,
            "disabled_before": None,
            "disabled_after": False,
        }
    elif operation == "update":
        impact = {
            "before": before,
            "after": definition,
            "clears_history": False,
            "disabled_before": disabled,
            "disabled_after": disabled,
        }
    elif operation == "delete":
        impact = {
            "before": before,
            "after": None,
            "clears_history": True,
            "disabled_before": disabled,
            "disabled_after": None,
        }
    elif operation == "disable":
        impact = {
            "before": before,
            "after": before,
            "clears_history": False,
            "disabled_before": False,
            "disabled_after": True,
        }
    else:  # enable
        impact = {
            "before": before,
            "after": before,
            "clears_history": False,
            "disabled_before": True,
            "disabled_after": False,
        }
    changes = {
        "operation": operation,
        "memory_id": memory["id"] if memory else None,
        "source": source,
        "basis_digest": memory["basis_digest"] if memory else None,
        "definition": definition,
    }
    if operation == "disable":
        assumptions = [
            "记忆由你亲自核对；不会修改事实、用时、任务、计划或验收。",
            "停用保留全部文本与版本，仅让这条纠错退出当前事项候选；可随时重新启用。",
        ]
    elif operation == "enable":
        assumptions = [
            "记忆由你亲自核对；不会修改事实、用时、任务、计划或验收。",
            "重新启用后，这条纠错在语境匹配时重新进入候选。",
        ]
    elif operation == "delete":
        assumptions = [
            "记忆由你亲自核对；不会修改事实、用时、任务、计划或验收。",
            "删除会清空全部记忆版本与相关预览文本；原始记录及旧备份仍保留。",
        ]
    else:
        assumptions = [
            "记忆由你亲自核对；不会修改事实、用时、任务、计划或验收。",
            "修改保留旧版本；想移除历史记忆文本请使用删除。",
        ]
    return {
        "option_id": identifier(),
        "payload_digest": digest(changes),
        "changes": changes,
        "impact": impact,
        "assumptions": assumptions,
    }


def append_version(connection, memory_id, version, definition, action_id, now):
    connection.execute(
        "INSERT INTO memory_versions "
        "(memory_id,version,kind,content,scope,goal_id,context,original_misunderstanding,"
        "action_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (memory_id, version, *(definition[key] for key in DEFINITION), action_id, now),
    )


def redact_proposals(connection, fact_id):
    # Explicit deletion is the privacy exception to retaining preview text snapshots.
    for row in connection.execute(
        "SELECT id,state,options_json FROM proposals WHERE kind='memory_change'"
    ).fetchall():
        options = json.loads(row["options_json"])
        changed = False
        for value in options:
            if value["changes"]["source"]["fact_id"] != fact_id:
                continue
            value["changes"]["definition"] = None
            value["impact"] = {
                "before": None,
                "after": None,
                "clears_history": True,
                "disabled_before": None,
                "disabled_after": None,
            }
            value["redacted"] = True
            changed = True
        if changed:
            state = "superseded" if row["state"] in {"pending", "needs_input"} else row["state"]
            connection.execute(
                "UPDATE proposals SET options_json=?,state=? WHERE id=?",
                (canonical(options), state, row["id"]),
            )


class MemoryService:
    def __init__(self, service):
        self.service = service

    def candidates(self, record_id):
        with self.service.database.read() as connection:
            source = memory_source(connection, record_id)
            record = record_in(connection, record_id)
            existing = source_memory(connection, source["fact_id"]) if source else None
            blocked = (
                "请先核对当前原文；被替代或关联已删除目标的来源暂不能整理记忆。"
                if not source or not source["valid"]
                else "此来源的记忆已删除，本批不会从同一来源重建。"
                if existing and existing["state"] == "deleted"
                else "此来源已有记忆，请查看或修改已有记忆。"
                if existing
                else None
            )
            statement = record["confirmed_fact"]["statement"] if source else None
            return {
                "source": source,
                "seed": statement if not blocked and len(statement) <= 1000 else None,
                "existing_memory_id": existing["id"] if existing else None,
                "blocked_reason": blocked,
                "revision": revision(connection),
            }

    def listing(self, state, offset, limit):
        with self.service.database.read() as connection:
            values = [
                current_memory(connection, row["id"])
                for row in connection.execute(
                    "SELECT id FROM memories ORDER BY updated_at DESC,id DESC"
                )
            ]
            counts = {
                name: sum(value["effective_state"] == name for value in values)
                for name in ("confirmed", "needs_review", "deleted")
            }
            selected = [value for value in values if value["effective_state"] == state]
            return {
                "items": selected[offset : offset + limit],
                "total": counts[state],
                "counts": counts,
                "revision": revision(connection),
            }

    def detail(self, memory_id, offset, limit):
        with self.service.database.read() as connection:
            memory = current_memory(connection, memory_id)
            rows = connection.execute(
                "SELECT * FROM memory_versions WHERE memory_id=? "
                "ORDER BY version DESC LIMIT ? OFFSET ?",
                (memory_id, limit, offset),
            ).fetchall()
            return {
                "memory": memory,
                "versions": [
                    {
                        "version": row["version"],
                        "definition": {key: row[key] for key in DEFINITION},
                        "action_id": row["action_id"],
                        "created_at": row["created_at"],
                        "redacted": bool(row["redacted"]),
                    }
                    for row in rows
                ],
                "versions_total": memory["version"],
                "revision": revision(connection),
            }

    def create_preview(self, key, record_id, body):
        def apply(connection, _action_id, current):
            source = memory_source(connection, record_id)
            require_source(source)
            if source["source_digest"] != body.source_digest:
                raise AppError("MEMORY_SOURCE_INVALID", "来源材料已变化，请重新读取并核对。", 409)
            existing = source_memory(connection, source["fact_id"])
            if existing:
                raise AppError(
                    "MEMORY_SOURCE_DELETED"
                    if existing["state"] == "deleted"
                    else "MEMORY_ALREADY_EXISTS",
                    "此来源已使用，请查看已有记忆；已删除记忆不从同一来源重建。",
                    409,
                )
            definition = body.definition.model_dump(mode="json")
            check_definition(source, definition)
            proposal = self.service.store_proposal(
                connection, "memory_change", current, [option("adopt", source, definition)]
            )
            connection.execute(
                "UPDATE proposals SET source_record_id=? WHERE id=?", (record_id, proposal["id"])
            )
            return {"proposal_id": proposal["id"]}

        return self.service.command(
            key,
            f"/api/records/{record_id}/memory-proposals",
            body.model_dump(mode="json"),
            "memory_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def change_preview(self, key, memory_id, body):
        def apply(connection, _action_id, current):
            memory = current_memory(connection, memory_id)
            if memory["state"] == "deleted":
                raise AppError("MEMORY_DELETED", "这条记忆已删除，只保留最小审计信息。", 409)
            if memory["basis_digest"] != body.basis_digest:
                raise AppError("MEMORY_BASIS_CHANGED", "记忆材料已变化，请重读后再预览。", 409)
            definition = body.definition.model_dump(mode="json") if body.definition else None
            before = {name: memory[name] for name in DEFINITION}
            if body.operation in ("disable", "enable"):
                if memory["kind"] != "contextual_correction":
                    raise AppError(
                        "MEMORY_OPERATION_NOT_APPLICABLE", "只有有语境纠错可以停用或启用。"
                    )
                target = body.operation == "disable"
                if bool(memory["disabled"]) == target:
                    raise AppError("MEMORY_STATE_UNCHANGED", "这条记忆已经是该停用状态。", 409)
                if body.operation == "enable":
                    require_source(memory["source"])
                    if memory["effective_state"] != "confirmed":
                        raise AppError(
                            "MEMORY_SOURCE_INVALID", "来源已变化，请先到当前原文核对。", 409
                        )
                    if memory["original_misunderstanding"] is None:
                        raise AppError(
                            "MEMORY_CORRECTION_INCOMPLETE",
                            "重新启用前请先补全这条纠错的原误解。",
                        )
            elif definition:
                require_source(memory["source"])
                if memory["effective_state"] != "confirmed":
                    raise AppError("MEMORY_SOURCE_INVALID", "来源已变化，请先到当前原文核对。", 409)
                check_definition(memory["source"], definition)
                if definition["kind"] != memory["kind"]:
                    raise AppError("MEMORY_KIND_CHANGED", "修改保持原记忆类别，请核对当前记忆。")
            proposal = self.service.store_proposal(
                connection,
                "memory_change",
                current,
                [option(body.operation, memory["source"], definition, before, memory)],
            )
            connection.execute(
                "UPDATE proposals SET source_record_id=? WHERE id=?",
                (memory["source"]["record_id"], proposal["id"]),
            )
            return {"proposal_id": proposal["id"]}

        return self.service.command(
            key,
            f"/api/memories/{memory_id}/proposals",
            body.model_dump(mode="json"),
            "memory_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id, changes):
        operation, source = changes["operation"], changes["source"]
        current_source = memory_source(connection, source["record_id"])
        if current_source != source:
            raise AppError("MEMORY_SOURCE_INVALID", "来源已变化，请重新读取并预览。", 409)
        definition = changes["definition"]
        now = utc_now()
        if operation == "adopt":
            require_source(current_source)
            existing = source_memory(connection, source["fact_id"])
            if existing:
                raise AppError("MEMORY_ALREADY_EXISTS", "此来源已有记忆，不能重复采用。", 409)
            definition = MemoryDefinition.model_validate(definition).model_dump(mode="json")
            check_definition(source, definition)
            memory_id, version = identifier(), 1
            connection.execute(
                "INSERT INTO memories "
                "(id,source_fact_id,source_record_id,source_digest,current_version,state,"
                "created_action_id,deleted_action_id,created_at,updated_at,deleted_at,disabled) "
                "VALUES (?,?,?,?,1,'confirmed',?,NULL,?,?,NULL,0)",
                (
                    memory_id,
                    source["fact_id"],
                    source["record_id"],
                    source["source_digest"],
                    action_id,
                    now,
                    now,
                ),
            )
            append_version(connection, memory_id, version, definition, action_id, now)
        else:
            memory_id = changes["memory_id"]
            memory = current_memory(connection, memory_id)
            if memory["state"] == "deleted":
                raise AppError("MEMORY_DELETED", "记忆已删除，不能再次修改或删除。", 409)
            if memory["basis_digest"] != changes["basis_digest"] or memory["source"] != source:
                raise AppError("MEMORY_BASIS_CHANGED", "记忆或来源已变化，请重新预览。", 409)
            version = memory["version"]
            if operation == "update":
                require_source(source)
                if memory["effective_state"] != "confirmed":
                    raise AppError(
                        "MEMORY_SOURCE_INVALID", "来源已变化，请到当前原文重新核对。", 409
                    )
                definition = MemoryDefinition.model_validate(definition).model_dump(mode="json")
                check_definition(source, definition)
                if definition["kind"] != memory["kind"]:
                    raise AppError("MEMORY_KIND_CHANGED", "不能更改已有记忆的类别。")
                version += 1
                append_version(connection, memory_id, version, definition, action_id, now)
                connection.execute(
                    "UPDATE memories SET current_version=?,updated_at=? WHERE id=?",
                    (version, now, memory_id),
                )
            elif operation in ("disable", "enable"):
                if memory["kind"] != "contextual_correction":
                    raise AppError(
                        "MEMORY_OPERATION_NOT_APPLICABLE", "只有有语境纠错可以停用或启用。"
                    )
                target = operation == "disable"
                if bool(memory["disabled"]) == target:
                    raise AppError("MEMORY_STATE_UNCHANGED", "这条记忆的停用状态没有变化。", 409)
                if operation == "enable":
                    require_source(current_source)
                    if memory["effective_state"] != "confirmed":
                        raise AppError(
                            "MEMORY_SOURCE_INVALID", "来源已变化，请到当前原文重新核对。", 409
                        )
                    if memory["original_misunderstanding"] is None:
                        raise AppError(
                            "MEMORY_CORRECTION_INCOMPLETE",
                            "重新启用前请先补全这条纠错的原误解。",
                        )
                connection.execute(
                    "UPDATE memories SET disabled=?,updated_at=? WHERE id=?",
                    (1 if target else 0, now, memory_id),
                )
            elif operation == "delete" and definition is None:
                connection.execute(
                    "UPDATE memory_versions SET content=NULL,context=NULL,"
                    "original_misunderstanding=NULL,redacted=1 WHERE memory_id=?",
                    (memory_id,),
                )
                connection.execute(
                    "UPDATE memories SET state='deleted',disabled=0,deleted_action_id=?,"
                    "deleted_at=?,updated_at=? "
                    "WHERE id=?",
                    (action_id, now, now, memory_id),
                )
                redact_proposals(connection, source["fact_id"])
            else:
                raise AppError("ACTION_DENIED", "未支持的记忆操作。", 403)
        return {
            "memory_id": memory_id,
            "version": version,
            "operation": operation,
            "action_id": action_id,
        }
