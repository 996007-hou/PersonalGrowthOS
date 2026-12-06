"""Save raw text first and apply manually reviewed facts atomically."""

from pydantic import ValidationError

from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.record_models import CreateRecord, CreateRecordProposal, RecordFact
from backend.app.service import digest, identifier, revision


def record_in(connection, record_id):
    row = connection.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
    if not row:
        raise AppError("NOT_FOUND", "这条记录不存在。", 404)
    fact = connection.execute(
        "SELECT f.*, g.title AS goal_title, t.title AS task_title FROM fact_events f "
        "LEFT JOIN goals g ON g.id=f.goal_id LEFT JOIN tasks t ON t.id=f.task_id "
        "WHERE f.record_id=?",
        (record_id,),
    ).fetchone()
    successor = connection.execute(
        "SELECT id FROM records WHERE supersedes_record_id=?", (record_id,)
    ).fetchone()
    record = dict(row) | {
        "confirmed_fact": dict(fact) if fact else None,
        "superseded_by_id": successor["id"] if successor else None,
    }
    from backend.app.record_analysis_service import latest_request

    record["analysis_request"] = latest_request(connection, record)
    return record


def require_current(record):
    if record["superseded_by_id"]:
        raise AppError("RECORD_SUPERSEDED", "这条原文已有新版本，请到下一版操作。", 409)


def source_digest(record):
    return digest(
        {key: record[key] for key in ("id", "raw_text", "occurred_on", "timezone", "captured_at")}
    )


def option_changes(connection, record, fact):
    require_current(record)
    if record["analysis_status"] == "analyzed" or record["confirmed_fact"]:
        raise AppError("RECORD_ALREADY_CONFIRMED", "这条记录已经核对，不能重复计入用时。", 409)
    value = fact.model_dump(mode="json")
    goal, task = None, None
    if value["goal_id"]:
        goal = connection.execute("SELECT * FROM goals WHERE id=?", (value["goal_id"],)).fetchone()
        if not goal:
            raise AppError("NOT_FOUND", "关联目标不存在，请重新选择。", 404)
        if goal["status"] == "archived":
            raise AppError("GOAL_NOT_ACTIVE", "请先恢复目标，再关联这条记录。", 409)
    if value["task_id"]:
        task = connection.execute("SELECT * FROM tasks WHERE id=?", (value["task_id"],)).fetchone()
        if not task or task["goal_id"] != value["goal_id"]:
            raise AppError("RECORD_SCOPE_MISMATCH", "任务不属于所选目标，请重新选择。")
        if task["status"] == "dropped":
            raise AppError("TASK_DROPPED", "已移除任务不能作为本次关联，请选择当前任务。", 409)
        if value["task_status"] != "keep" and goal["status"] != "active":
            raise AppError(
                "GOAL_NOT_ACTIVE", "已达成目标可以补充用时；修改任务前请重新打开目标。", 409
            )
        if task["status"] == "done" and value["task_status"] == "in_progress":
            raise AppError(
                "TASK_ALREADY_DONE", "已完成任务保持完成；取消完成请到目标详情操作。", 409
            )
    before = task["status"] if task else None
    after = before if value["task_status"] == "keep" else value["task_status"]
    changes = {
        "source_record_id": record["id"],
        "source_digest": source_digest(record),
        "fact": value,
        "task_status_before": before,
        "task_status_after": after,
    }
    impact = {
        "goal_title": goal["title"] if goal else None,
        "task_title": task["title"] if task else None,
        "estimated_minutes": task["estimated_minutes"] if task else None,
        "task_status_before": before,
        "task_status_after": after,
    }
    return changes, impact


class RecordService:
    def __init__(self, service):
        self.service = service

    def save(self, key: str, body: CreateRecord):
        def apply(connection, action_id, _current):
            record_id = identifier()
            connection.execute(
                "INSERT INTO records "
                "(id,raw_text,occurred_on,timezone,captured_at,analysis_status) "
                "VALUES (?,?,?,?,?,'pending')",
                (
                    record_id,
                    body.raw_text,
                    body.occurred_on.isoformat() if body.occurred_on else None,
                    body.timezone,
                    utc_now(),
                ),
            )
            return {"record": record_in(connection, record_id), "action_id": action_id}

        return self.service.command(
            key,
            "/api/records",
            body.model_dump(mode="json"),
            "save_record",
            apply,
            expected_revision=body.expected_revision,
            effective=True,
        )

    def listing(
        self,
        query="",
        goal_id=None,
        offset=0,
        limit=7,
        fact_date=None,
        undated_only=False,
        pending_only=False,
    ):
        with self.service.database.read() as connection:
            condition, args = (
                "NOT EXISTS (SELECT 1 FROM records child WHERE child.supersedes_record_id=r.id)",
                [],
            )
            if query:
                # instr treats %, _ and backslashes as ordinary query characters.
                condition += " AND (instr(r.raw_text,?)>0 OR instr(COALESCE(f.statement,''),?)>0)"
                args.extend((query, query))
            if goal_id:
                condition += " AND r.goal_id=?"
                args.append(goal_id)
            if fact_date:
                condition += " AND f.occurred_on=?"
                args.append(fact_date.isoformat())
            if undated_only:
                condition += " AND f.id IS NOT NULL AND f.occurred_on IS NULL"
            if pending_only:
                condition += " AND f.id IS NULL AND r.analysis_status!='analyzed'"
            joins = "FROM records r LEFT JOIN fact_events f ON f.record_id=r.id AND f.valid=1 "
            total = connection.execute(
                f"SELECT count(*) {joins} WHERE {condition}", args
            ).fetchone()[0]
            rows = connection.execute(
                f"SELECT r.id {joins} WHERE {condition} ORDER BY r.captured_at DESC,r.id DESC "
                "LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
            return {
                "items": [record_in(connection, row["id"]) for row in rows],
                "total": total,
                "revision": revision(connection),
            }

    def detail(self, record_id):
        with self.service.database.read() as connection:
            record = record_in(connection, record_id)
            row = connection.execute(
                "SELECT id FROM proposals WHERE kind IN ('record_update','record_revision') "
                "AND source_record_id=? "
                "AND state IN ('pending','needs_input') ORDER BY created_at DESC,id DESC LIMIT 1",
                (record_id,),
            ).fetchone()
            return {
                "record": record,
                "proposal": self.service.get_proposal(connection, row["id"]) if row else None,
                "revision": revision(connection),
            }

    def preview(self, key, record_id, body: CreateRecordProposal):
        def apply(connection, _action_id, current):
            record = record_in(connection, record_id)
            changes, impact = option_changes(connection, record, body.fact)
            if body.replaces_proposal_id:
                old = connection.execute(
                    "SELECT * FROM proposals WHERE id=?", (str(body.replaces_proposal_id),)
                ).fetchone()
                if (
                    not old
                    or old["kind"] != "record_update"
                    or old["source_record_id"] != record_id
                ):
                    raise AppError("PROPOSAL_SCOPE_MISMATCH", "旧预览不属于这条记录。", 409)
                if old["state"] not in {"pending", "needs_input"}:
                    raise AppError("PROPOSAL_NOT_PENDING", "旧预览已经处理，请重新打开记录。", 409)
            connection.execute(
                "UPDATE proposals SET state='superseded' "
                "WHERE kind IN ('record_update','record_revision') "
                "AND source_record_id=? AND state IN ('pending','needs_input')",
                (record_id,),
            )
            option = {
                "option_id": identifier(),
                "changes": changes,
                "impact": impact,
                "assumptions": [
                    "本次预览只在本机核对这些内容，不会调用在线 AI；保存前请逐项确认。",
                    "实际用时独立记录，不改变任务估时、预算或计划。",
                ],
                "payload_digest": digest(changes),
            }
            proposal = self.service.store_proposal(connection, "record_update", current, [option])
            connection.execute(
                "UPDATE proposals SET source_record_id=? WHERE id=?", (record_id, proposal["id"])
            )
            return {"proposal": proposal}

        return self.service.command(
            key,
            f"/api/records/{record_id}/proposals",
            body.model_dump(mode="json"),
            "preview_record",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id, changes, proposal_id):
        row = connection.execute(
            "SELECT source_record_id FROM proposals WHERE id=?", (proposal_id,)
        ).fetchone()
        if row["source_record_id"] != changes.get("source_record_id"):
            raise AppError("PROPOSAL_CONTENT_CHANGED", "预览来源不匹配，请重新核对。", 409)
        record = record_in(connection, row["source_record_id"])
        try:
            fact = RecordFact.model_validate(changes["fact"])
        except (ValidationError, KeyError) as error:
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "事实格式已变化，请重新核对。", 409
            ) from error
        expected, _impact = option_changes(connection, record, fact)
        if digest(expected) != digest(changes):
            raise AppError("PROPOSAL_CONTENT_CHANGED", "原文或任务状态已变化，请重新核对。", 409)
        value, fact_id = expected["fact"], identifier()
        connection.execute(
            "INSERT INTO fact_events VALUES (?,?,?,?,?,?,?,?,?,?,1)",
            (
                fact_id,
                record["id"],
                value["goal_id"],
                value["task_id"],
                value["occurred_on"],
                value["timezone"],
                value["duration_minutes"],
                value["statement"],
                value["task_status"],
                action_id,
            ),
        )
        if value["task_id"] and expected["task_status_after"] != expected["task_status_before"]:
            connection.execute(
                "UPDATE tasks SET status=? WHERE id=?",
                (expected["task_status_after"], value["task_id"]),
            )
        connection.execute(
            "UPDATE records SET analysis_status='analyzed',goal_id=?,task_id=? WHERE id=?",
            (value["goal_id"], value["task_id"], record["id"]),
        )
        return {
            "record_id": record["id"],
            "fact_id": fact_id,
            "goal_id": value["goal_id"],
            "task_id": value["task_id"],
            "task_status": expected["task_status_after"],
            "action_id": action_id,
        }
