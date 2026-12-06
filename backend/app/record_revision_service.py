"""Preview a new raw version and retire its previous facts without undoing tasks."""

from pydantic import ValidationError

from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.record_models import CreateRecord, CreateRecordRevision
from backend.app.record_service import record_in, require_current, source_digest
from backend.app.service import digest, identifier


def revision_changes(record, replacement):
    require_current(record)
    old = {key: record[key] for key in ("raw_text", "occurred_on", "timezone")}
    if old == replacement:
        raise AppError("RECORD_UNCHANGED", "原文和日期没有变化，无需保存新版本。")
    fact = record["confirmed_fact"]
    return {
        "source_record_id": record["id"],
        "source_digest": source_digest(record),
        "source_fact_digest": digest(fact),
        "replacement": replacement,
        "invalidated_fact_id": fact["id"] if fact and fact["valid"] else None,
    }


class RecordRevisionService:
    def __init__(self, service):
        self.service = service

    def preview(self, key, record_id, body: CreateRecordRevision):
        def apply(connection, _action_id, current):
            record = record_in(connection, record_id)
            value = body.model_dump(mode="json")
            replacement = {name: value[name] for name in ("raw_text", "occurred_on", "timezone")}
            changes = revision_changes(record, replacement)
            if body.replaces_proposal_id:
                previous = connection.execute(
                    "SELECT * FROM proposals WHERE id=?", (str(body.replaces_proposal_id),)
                ).fetchone()
                if (
                    not previous
                    or previous["kind"] != "record_revision"
                    or previous["source_record_id"] != record_id
                ):
                    raise AppError("PROPOSAL_SCOPE_MISMATCH", "旧修改预览不属于这条原文。", 409)
                if previous["state"] not in {"pending", "needs_input"}:
                    raise AppError("PROPOSAL_NOT_PENDING", "旧预览已经处理，请重新打开记录。", 409)
            connection.execute(
                "UPDATE proposals SET state='superseded' WHERE source_record_id=? "
                "AND kind IN ('record_update','record_revision') "
                "AND state IN ('pending','needs_input')",
                (record_id,),
            )
            fact = record["confirmed_fact"]
            option = {
                "option_id": identifier(),
                "changes": changes,
                "payload_digest": digest(changes),
                "impact": {
                    "previous": {
                        name: record[name] for name in ("raw_text", "occurred_on", "timezone")
                    },
                    "previous_fact": fact,
                    "task_status_unchanged": True,
                },
                "assumptions": [
                    "旧原文保留，新原文需要重新核对。",
                    "旧事实退出统计，当前任务状态不回滚。",
                ],
            }
            proposal = self.service.store_proposal(connection, "record_revision", current, [option])
            connection.execute(
                "UPDATE proposals SET source_record_id=? WHERE id=?", (record_id, proposal["id"])
            )
            return {"proposal": proposal}

        return self.service.command(
            key,
            f"/api/records/{record_id}/revision-proposals",
            body.model_dump(mode="json"),
            "preview_record_revision",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id, changes, proposal_id):
        row = connection.execute(
            "SELECT source_record_id FROM proposals WHERE id=?", (proposal_id,)
        ).fetchone()
        if row["source_record_id"] != changes.get("source_record_id"):
            raise AppError("PROPOSAL_CONTENT_CHANGED", "修改预览来源不符，请重新核对。", 409)
        source = record_in(connection, row["source_record_id"])
        try:
            draft = CreateRecord.model_validate(changes["replacement"] | {"expected_revision": 0})
        except (ValidationError, KeyError, TypeError) as error:
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "新原文格式已变化，请重新核对。", 409
            ) from error
        value = draft.model_dump(mode="json", exclude={"expected_revision"})
        expected = revision_changes(source, value)
        if digest(expected) != digest(changes):
            raise AppError("PROPOSAL_CONTENT_CHANGED", "原文或旧事实已变化，请重新核对。", 409)
        record_id = identifier()
        connection.execute(
            "INSERT INTO records (id,raw_text,occurred_on,timezone,captured_at,analysis_status,"
            "supersedes_record_id,revision_action_id) VALUES (?,?,?,?,?,'pending',?,?)",
            (
                record_id,
                value["raw_text"],
                value["occurred_on"],
                value["timezone"],
                utc_now(),
                source["id"],
                action_id,
            ),
        )
        if expected["invalidated_fact_id"]:
            connection.execute(
                "UPDATE fact_events SET valid=0 WHERE id=?", (expected["invalidated_fact_id"],)
            )
        connection.execute(
            "UPDATE proposals SET state='superseded' WHERE source_record_id=? AND id!=? "
            "AND state IN ('pending','needs_input')",
            (source["id"], proposal_id),
        )
        return {
            "record": record_in(connection, record_id),
            "previous_record_id": source["id"],
            "invalidated_fact_id": expected["invalidated_fact_id"],
            "action_id": action_id,
        }
