"""Milestone review history is immutable; source changes flag a separate recheck."""

import json

from pydantic import ValidationError

from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.milestone_models import (
    MilestoneDecision,
    MilestoneDefinition,
    MilestoneEvidenceSet,
)
from backend.app.record_service import record_in, source_digest
from backend.app.service import canonical, digest, identifier, revision

DEFINITION_FIELDS = ("title", "expected_outcome", "acceptance_criteria", "due_on")


def goal_in(connection, goal_id, *, writable=False):
    row = connection.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone()
    if not row:
        raise AppError("NOT_FOUND", "这个目标不存在。", 404)
    if writable and row["status"] == "archived":
        raise AppError("GOAL_NOT_ACTIVE", "已删除目标的阶段只读，请先恢复目标。", 409)
    return row


def milestone_row(connection, milestone_id):
    row = connection.execute("SELECT * FROM milestones WHERE id=?", (milestone_id,)).fetchone()
    if not row:
        raise AppError("NOT_FOUND", "这个阶段不存在。", 404)
    return dict(row)


def evidence_source(connection, fact_id):
    fact = connection.execute("SELECT * FROM fact_events WHERE id=?", (fact_id,)).fetchone()
    if not fact:
        raise AppError("NOT_FOUND", "这条确认依据不存在。", 404)
    record = record_in(connection, fact["record_id"])
    return {
        "fact_id": fact["id"],
        "record_id": fact["record_id"],
        "goal_id": fact["goal_id"],
        "task_id": fact["task_id"],
        "statement": fact["statement"],
        "occurred_on": fact["occurred_on"],
        "duration_minutes": fact["duration_minutes"],
        "task_status": fact["task_status"],
        "confirmed_action_id": fact["confirmed_action_id"],
        "source_digest": source_digest(record),
        "fact_digest": digest(dict(fact)),
        "source_valid": bool(fact["valid"] and not record["superseded_by_id"]),
        "superseded_by_id": record["superseded_by_id"],
    }


def selected_evidence(connection, goal_id, values, *, require_valid):
    result = []
    for value in sorted(values, key=lambda item: str(item["fact_id"])):
        source = evidence_source(connection, str(value["fact_id"]))
        if source["goal_id"] != goal_id:
            raise AppError("MILESTONE_SCOPE_MISMATCH", "依据必须属于阶段的同一个目标。")
        if require_valid and not source["source_valid"]:
            raise AppError(
                "MILESTONE_EVIDENCE_INVALID", "依据已有新原文或已失效，请重新选择确认记录。", 409
            )
        result.append(source | {key: value[key] for key in ("achievement", "unfinished")})
    return result


def snapshot_in(connection, row):
    values = connection.execute(
        "SELECT fact_id,achievement,unfinished FROM milestone_evidence "
        "WHERE milestone_id=? AND active=1 ORDER BY fact_id",
        (row["id"],),
    ).fetchall()
    return {
        "definition": {key: row[key] for key in DEFINITION_FIELDS},
        "evidence": selected_evidence(connection, row["goal_id"], values, require_valid=False),
    }


def review_in(row):
    result = dict(row)
    result["snapshot"] = json.loads(result.pop("snapshot_json"))
    return result


def milestone_in(connection, milestone_id):
    row = milestone_row(connection, milestone_id)
    snapshot = snapshot_in(connection, row)
    latest = connection.execute(
        "SELECT * FROM milestone_reviews WHERE id=?", (row["latest_review_id"],)
    ).fetchone()
    latest = review_in(latest) if latest else None
    reasons = []
    if any(not item["source_valid"] for item in snapshot["evidence"]):
        reasons.append("依据原文已替代或确认事实已失效，请更换或移除依据。")
    if row["status"] == "accepted" and (
        not latest or digest(latest["snapshot"]) != digest(snapshot)
    ):
        reasons.append("当前标准或依据与上次验收不同，请单独重新验收。")
    return row | {
        "evidence": snapshot["evidence"],
        "latest_review": latest,
        "needs_review": bool(reasons),
        "review_reasons": reasons,
        "goal_status": goal_in(connection, row["goal_id"])["status"],
    }


def changes_in(connection, operation, goal_id, milestone_id, value):
    goal_in(connection, goal_id, writable=True)
    row = milestone_row(connection, milestone_id) if milestone_id else None
    if row and row["goal_id"] != goal_id:
        raise AppError("MILESTONE_SCOPE_MISMATCH", "阶段不属于当前目标。")
    before = snapshot_in(connection, row) if row else None
    base = (
        digest({"snapshot": before, "status": row["status"], "review": row["latest_review_id"]})
        if row
        else None
    )
    if operation == "definition":
        definition = MilestoneDefinition.model_validate(value).model_dump(mode="json")
        after = {"definition": definition, "evidence": before["evidence"] if before else []}
        value = definition
    elif operation == "evidence" and row:
        value = MilestoneEvidenceSet.model_validate(value).model_dump(mode="json")
        after = {
            "definition": before["definition"],
            "evidence": selected_evidence(
                connection, goal_id, value["evidence"], require_valid=True
            ),
        }
    elif operation == "review" and row:
        value = MilestoneDecision.model_validate(value).model_dump(mode="json")
        if value["decision"] == "accepted":
            if not before["evidence"]:
                raise AppError("MILESTONE_EVIDENCE_REQUIRED", "先关联已确认记录，再核对阶段标准。")
            if any(not item["source_valid"] for item in before["evidence"]):
                raise AppError("MILESTONE_EVIDENCE_INVALID", "请先更换或移除失效依据。", 409)
        elif row["status"] != "accepted":
            raise AppError("MILESTONE_NOT_ACCEPTED", "这个阶段尚未验收，无需重新打开。", 409)
        after = before
    else:
        raise AppError("PROPOSAL_CONTENT_CHANGED", "阶段操作格式已变化，请重新预览。", 409)
    return {
        "operation": operation,
        "goal_id": goal_id,
        "milestone_id": milestone_id,
        "input": value,
        "base_digest": base,
        "snapshot": after,
    }, before


class MilestoneService:
    def __init__(self, service):
        self.service = service

    def pending_for(self, connection, goal_id, milestone_id):
        for row in connection.execute(
            "SELECT id,options_json FROM proposals WHERE kind='milestone_change' "
            "AND state='pending' ORDER BY created_at DESC,id DESC"
        ):
            changes = json.loads(row["options_json"])[0]["changes"]
            if (changes["goal_id"], changes["milestone_id"]) == (goal_id, milestone_id):
                return self.service.get_proposal(connection, row["id"])
        return None

    def listing(self, goal_id, offset=0, limit=7):
        with self.service.database.read() as connection:
            goal_in(connection, goal_id)
            total = connection.execute(
                "SELECT count(*) FROM milestones WHERE goal_id=?", (goal_id,)
            ).fetchone()[0]
            rows = connection.execute(
                "SELECT id FROM milestones WHERE goal_id=? ORDER BY created_at,id LIMIT ? OFFSET ?",
                (goal_id, limit, offset),
            ).fetchall()
            return {
                "items": [milestone_in(connection, row["id"]) for row in rows],
                "total": total,
                "proposal": self.pending_for(connection, goal_id, None),
                "revision": revision(connection),
            }

    def facts(self, goal_id, offset=0, limit=7):
        with self.service.database.read() as connection:
            goal_in(connection, goal_id)
            condition = (
                "f.goal_id=? AND f.valid=1 AND NOT EXISTS "
                "(SELECT 1 FROM records c WHERE c.supersedes_record_id=f.record_id)"
            )
            total = connection.execute(
                f"SELECT count(*) FROM fact_events f WHERE {condition}", (goal_id,)
            ).fetchone()[0]
            rows = connection.execute(
                f"SELECT f.id FROM fact_events f WHERE {condition} "
                "ORDER BY f.rowid DESC LIMIT ? OFFSET ?",
                (goal_id, limit, offset),
            ).fetchall()
            return {
                "items": [evidence_source(connection, row["id"]) for row in rows],
                "total": total,
                "revision": revision(connection),
            }

    def detail(self, milestone_id, history_offset=0, limit=7):
        with self.service.database.read() as connection:
            milestone = milestone_in(connection, milestone_id)
            rows = connection.execute(
                "SELECT * FROM milestone_reviews WHERE milestone_id=? "
                "ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                (milestone_id, limit, history_offset),
            ).fetchall()
            total = connection.execute(
                "SELECT count(*) FROM milestone_reviews WHERE milestone_id=?", (milestone_id,)
            ).fetchone()[0]
            return {
                "milestone": milestone,
                "reviews": [review_in(row) for row in rows],
                "reviews_total": total,
                "proposal": self.pending_for(connection, milestone["goal_id"], milestone_id),
                "revision": revision(connection),
            }

    def preview(self, key, route, goal_id, milestone_id, operation, value, body):
        def apply(connection, _action_id, current):
            changes, before = changes_in(connection, operation, goal_id, milestone_id, value)
            if body.replaces_proposal_id:
                old = self.service.pending(connection, str(body.replaces_proposal_id))
                old_changes = old["options"][0]["changes"]
                if old["kind"] != "milestone_change" or (
                    old_changes.get("goal_id"),
                    old_changes.get("milestone_id"),
                ) != (goal_id, milestone_id):
                    raise AppError("PROPOSAL_SCOPE_MISMATCH", "旧预览不属于这个阶段。", 409)
            old = self.pending_for(connection, goal_id, milestone_id)
            if old:
                connection.execute(
                    "UPDATE proposals SET state='superseded' WHERE id=?", (old["id"],)
                )
            option = {
                "option_id": identifier(),
                "changes": changes,
                "impact": {"before": before, "after": changes["snapshot"]},
                "assumptions": ["阶段由你独立核对标准，任务完成和实际分钟不会自动验收。"],
                "payload_digest": digest(changes),
            }
            return {
                "proposal": self.service.store_proposal(
                    connection, "milestone_change", current, [option]
                )
            }

        return self.service.command(
            key,
            route,
            body.model_dump(mode="json"),
            "preview_milestone",
            apply,
            expected_revision=body.expected_revision,
        )

    def definition_preview(self, key, goal_id, body):
        return self.preview(
            key,
            f"/api/goals/{goal_id}/milestone-proposals",
            goal_id,
            str(body.milestone_id) if body.milestone_id else None,
            "definition",
            body.definition.model_dump(mode="json"),
            body,
        )

    def existing_preview(self, key, milestone_id, operation, body):
        with self.service.database.read() as connection:
            goal_id = milestone_row(connection, milestone_id)["goal_id"]
        value = (
            {"evidence": [item.model_dump(mode="json") for item in body.evidence]}
            if operation == "evidence"
            else {key: getattr(body, key) for key in ("decision", "note", "criteria_met")}
        )
        suffix = "evidence-proposals" if operation == "evidence" else "review-proposals"
        return self.preview(
            key,
            f"/api/milestones/{milestone_id}/{suffix}",
            goal_id,
            milestone_id,
            operation,
            value,
            body,
        )

    def apply(self, connection, action_id, changes):
        try:
            expected, _before = changes_in(
                connection,
                changes["operation"],
                changes["goal_id"],
                changes["milestone_id"],
                changes["input"],
            )
        except (ValidationError, KeyError, TypeError) as error:
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "阶段预览格式已变化，请重新核对。", 409
            ) from error
        if digest(expected) != digest(changes):
            raise AppError("PROPOSAL_CONTENT_CHANGED", "阶段标准或来源已变化，请重新核对。", 409)
        milestone_id = expected["milestone_id"] or identifier()
        operation, value = expected["operation"], expected["input"]
        if operation == "definition":
            values = tuple(value[key] for key in DEFINITION_FIELDS)
            if expected["milestone_id"]:
                connection.execute(
                    "UPDATE milestones SET title=?,expected_outcome=?,acceptance_criteria=?,"
                    "due_on=?,updated_at=? WHERE id=?",
                    (*values, utc_now(), milestone_id),
                )
            else:
                connection.execute(
                    "INSERT INTO milestones VALUES (?,?,?,?,?,?,'open',NULL,?,?)",
                    (milestone_id, expected["goal_id"], *values, utc_now(), utc_now()),
                )
        elif operation == "evidence":
            connection.execute(
                "UPDATE milestone_evidence SET active=0 WHERE milestone_id=?", (milestone_id,)
            )
            for item in value["evidence"]:
                connection.execute(
                    "INSERT INTO milestone_evidence VALUES (?,?,?,?,1,?) "
                    "ON CONFLICT(milestone_id,fact_id) DO UPDATE SET "
                    "achievement=excluded.achievement,unfinished=excluded.unfinished,"
                    "active=1,action_id=excluded.action_id",
                    (
                        milestone_id,
                        item["fact_id"],
                        item["achievement"],
                        item["unfinished"],
                        action_id,
                    ),
                )
        else:
            review_id = identifier()
            connection.execute(
                "INSERT INTO milestone_reviews VALUES (?,?,?,?,?,?,?)",
                (
                    review_id,
                    milestone_id,
                    value["decision"],
                    value["note"],
                    canonical(expected["snapshot"]),
                    action_id,
                    utc_now(),
                ),
            )
            connection.execute(
                "UPDATE milestones SET status=?,latest_review_id=? WHERE id=?",
                (
                    "accepted" if value["decision"] == "accepted" else "open",
                    review_id,
                    milestone_id,
                ),
            )
        connection.execute(
            "UPDATE milestones SET updated_at=? WHERE id=?", (utc_now(), milestone_id)
        )
        return {
            "milestone_id": milestone_id,
            "goal_id": expected["goal_id"],
            "action_id": action_id,
        }
