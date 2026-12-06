"""Recoverable local suggestions. Never confirms facts or changes business revision."""

import json
from typing import Literal

from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.models import Revision, StrictModel
from backend.app.record_recognition import recognition_context
from backend.app.record_recognition import suggest_snapshot as suggest
from backend.app.record_service import record_in, require_current, source_digest
from backend.app.service import canonical, identifier, revision


class StartRecordAnalysis(StrictModel):
    expected_revision: Revision
    mode: Literal["local_rules"] = "local_rules"


class RunRecordAnalysis(StrictModel):
    pass


MESSAGES = {
    "LOCAL_ANALYSIS_FAILED": "本地识别未完成，可以重新尝试或直接手动核对。",
    "ANALYSIS_CONTEXT_CHANGED": "原文或数据已变化，请重新识别；手动填写内容保留。",
    "ANALYSIS_SUPERSEDED": "已有新的识别请求，请使用当前请求。",
}


def current_material(request, record, current):
    return (
        not record["superseded_by_id"]
        and not record["confirmed_fact"]
        and record["analysis_status"] != "analyzed"
        and request["base_revision"] == current
        and request["source_digest"] == source_digest(record)
    )


def request_view(row, record, current):
    value = dict(row)
    effective = value["state"]
    if effective in {"queued", "ready", "failed"} and not current_material(value, record, current):
        effective = "stale"
    error_code = (
        "ANALYSIS_CONTEXT_CHANGED"
        if effective == "stale"
        else "ANALYSIS_SUPERSEDED"
        if effective == "superseded"
        else value["error_code"]
    )
    return {
        key: value[key]
        for key in (
            "id",
            "record_id",
            "mode",
            "state",
            "base_revision",
            "created_at",
            "finished_at",
        )
    } | {
        "effective_state": effective,
        "usable": effective == "ready",
        "error_code": error_code,
        "error_message": MESSAGES.get(error_code),
        "result": json.loads(value["result_json"]) if value["result_json"] else None,
    }


def latest_request(connection, record):
    # Historical-schema upgrade fixtures can still read their original record API.
    if not connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version='0007_record_analysis'"
    ).fetchone():
        return None
    row = connection.execute(
        "SELECT * FROM record_analysis_requests WHERE record_id=? "
        "ORDER BY created_at DESC,id DESC LIMIT 1",
        (record["id"],),
    ).fetchone()
    return request_view(row, record, revision(connection)) if row else None


class RecordAnalysisService:
    def __init__(self, service):
        self.service = service

    def start(self, key, record_id, body):
        def apply(connection, action_id, current):
            record = record_in(connection, record_id)
            require_current(record)
            if record["confirmed_fact"] or record["analysis_status"] == "analyzed":
                raise AppError("RECORD_ALREADY_CONFIRMED", "这条记录已核对，无需再次识别。", 409)
            request_id = identifier()
            connection.execute(
                "UPDATE record_analysis_requests SET state='superseded' "
                "WHERE record_id=? AND state!='superseded'",
                (record_id,),
            )
            connection.execute(
                "INSERT INTO record_analysis_requests "
                "VALUES (?,?,?,?,'local_rules','queued',NULL,NULL,?,?,NULL)",
                (request_id, record_id, source_digest(record), current, action_id, utc_now()),
            )
            return {"request": latest_request(connection, record)}

        return self.service.command(
            key,
            f"/api/records/{record_id}/analysis-requests",
            body.model_dump(mode="json"),
            "start_record_analysis",
            apply,
            expected_revision=body.expected_revision,
        )

    def run(self, key, request_id, body):
        route, value = f"/api/record-analysis/{request_id}/run", body.model_dump(mode="json")
        replay = self.service.replay(key, route, value)
        if replay:
            return replay
        result, outcome, error_code, context = None, "queued", None, None
        with self.service.database.read() as connection:
            row = connection.execute(
                "SELECT * FROM record_analysis_requests WHERE id=?", (request_id,)
            ).fetchone()
            if not row:
                raise AppError("NOT_FOUND", "这次识别请求不存在。", 404)
            record = record_in(connection, row["record_id"])
            if row["state"] == "queued" and current_material(row, record, revision(connection)):
                context = recognition_context(connection)
        if context is not None:
            try:
                result = suggest(record, context)
                outcome = "ready"
            except (RuntimeError, ValueError, OSError, AppError):
                outcome, error_code = "failed", "LOCAL_ANALYSIS_FAILED"

        def apply(connection, _action_id, current):
            saved = connection.execute(
                "SELECT * FROM record_analysis_requests WHERE id=?", (request_id,)
            ).fetchone()
            record = record_in(connection, saved["record_id"])
            if saved["state"] == "queued":
                if not current_material(saved, record, current):
                    state, reason, material = "stale", "ANALYSIS_CONTEXT_CHANGED", None
                else:
                    state, reason, material = outcome, error_code, result
                connection.execute(
                    "UPDATE record_analysis_requests SET state=?,result_json=?,error_code=?,"
                    "finished_at=? WHERE id=?",
                    (
                        state,
                        canonical(material) if material else None,
                        reason,
                        utc_now(),
                        request_id,
                    ),
                )
                saved = connection.execute(
                    "SELECT * FROM record_analysis_requests WHERE id=?", (request_id,)
                ).fetchone()
            return {"request": request_view(saved, record, current)}

        return self.service.command(key, route, value, "run_record_analysis", apply)
