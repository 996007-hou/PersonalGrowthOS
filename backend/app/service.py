"""Versioned proposal commands; every successful command is replayable."""

import hashlib
import json
import sqlite3
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Callable
from uuid import uuid4

from backend.app.database import Database, utc_now
from backend.app.errors import AppError
from backend.app.mock import draft_goal
from backend.app.models import (
    Allocation,
    ConfirmProposal,
    CreateGoalProposal,
    PlanEdit,
    ReplaceProposal,
)
from backend.app.planning import schedule, validate_plan


def canonical(value) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def identifier() -> str:
    return str(uuid4())


def revision(connection: sqlite3.Connection) -> int:
    return connection.execute("SELECT revision FROM app_state WHERE id=1").fetchone()[0]


class Service:
    def __init__(self, database: Database) -> None:
        self.database = database

    def replay(self, key: str, route: str, body: dict) -> dict | None:
        with self.database.read() as connection:
            previous = connection.execute(
                "SELECT request_hash, result_json FROM actions WHERE request_key=?", (key,)
            ).fetchone()
            if not previous:
                return None
            if previous["request_hash"] != digest({"method": "POST", "route": route, "body": body}):
                raise AppError("IDEMPOTENCY_CONFLICT", "同一请求标识被用于不同内容。", 409)
            return json.loads(previous["result_json"])

    def command(
        self,
        key: str,
        route: str,
        body: dict,
        kind: str,
        apply: Callable,
        *,
        expected_revision: int | None = None,
        effective: bool = False,
    ) -> dict:
        request_hash = digest({"method": "POST", "route": route, "body": body})
        with self.database.write() as connection:
            previous = connection.execute(
                "SELECT request_hash, result_json FROM actions WHERE request_key=?", (key,)
            ).fetchone()
            if previous:
                if previous["request_hash"] != request_hash:
                    raise AppError("IDEMPOTENCY_CONFLICT", "同一请求标识被用于不同内容。", 409)
                return json.loads(previous["result_json"])
            current = revision(connection)
            if expected_revision is not None and expected_revision != current:
                raise AppError("REVISION_CONFLICT", "数据已变化，请刷新并重新预览。", 409)
            action_id = identifier()
            after = current + int(effective)
            connection.execute(
                "INSERT INTO actions VALUES (?, ?, ?, ?, ?, ?, '{}', NULL, ?)",
                (action_id, key, request_hash, kind, current, after, utc_now()),
            )
            result = apply(connection, action_id, current)
            result["revision"] = after
            connection.execute("UPDATE app_state SET revision=? WHERE id=1", (after,))
            connection.execute(
                "UPDATE actions SET result_json=? WHERE id=?", (canonical(result), action_id)
            )
            return result

    def occupancy(self, connection, exclude_goal: str | None = None) -> tuple[dict, dict]:
        minutes, orders = defaultdict(int), defaultdict(set)
        rows = connection.execute(
            "SELECT g.id, p.snapshot_json FROM goals g JOIN plan_versions p "
            "ON p.id=g.current_plan_version_id WHERE g.status IN ('active','completed')"
        )
        for row in rows:
            if row["id"] == exclude_goal:
                continue
            for item in json.loads(row["snapshot_json"])["allocations"]:
                day = date.fromisoformat(item["local_date"])
                minutes[day] += item["planned_minutes"]
                orders[day].add(item["order"])
        return minutes, orders

    def goal_option(self, connection, edit: PlanEdit) -> dict:
        allocations, impact = schedule(edit, *self.occupancy(connection))
        changes = edit.model_dump(mode="json")
        changes["allocations"] = [item.model_dump(mode="json") for item in allocations]
        impact["shared_capacity"] = True
        return {
            "option_id": identifier(),
            "changes": changes,
            "assumptions": [
                "任务来自明确选择的演示场景，未由在线 AI 理解原文。"
                if any(task.estimate_source == "mock" for task in edit.tasks)
                else (
                    "任务与估时来自你采用的在线候选，仍需你在这里核对后才会排入。"
                    if any(task.estimate_source == "ai_candidate" for task in edit.tasks)
                    else "任务和估时来自用户填写，未由在线 AI 自动拆解。"
                ),
                "每天的时间为所有目标共享、已扣除固定安排的净时间。",
                "估时尚未用你的历史记录校准；安排仅精确到日期和执行顺序。",
            ],
            "impact": impact,
            "payload_digest": digest(changes),
        }

    def store_proposal(
        self, connection, kind: str, current: int, options: list, missing: list[str] | None = None
    ) -> dict:
        proposal_id = identifier()
        missing = missing or []
        connection.execute(
            "INSERT INTO proposals VALUES (?, ?, ?, ?, NULL, ?, ?, NULL, ?, ?)",
            (
                proposal_id,
                kind,
                "needs_input" if missing else "pending",
                current,
                canonical(options),
                canonical(missing),
                (datetime.now(UTC) + timedelta(minutes=30)).isoformat(),
                utc_now(),
            ),
        )
        return self.get_proposal(connection, proposal_id)

    def get_proposal(self, connection, proposal_id: str) -> dict:
        row = connection.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if not row:
            raise AppError("NOT_FOUND", "预览不存在。", 404)
        state = row["state"]
        if state in {"pending", "needs_input"} and datetime.fromisoformat(
            row["expires_at"]
        ) <= datetime.now(UTC):
            state = "expired"
        return {
            "id": row["id"],
            "kind": row["kind"],
            "state": state,
            "base_revision": row["base_revision"],
            "expires_at": row["expires_at"],
            "options": json.loads(row["options_json"]),
            "missing_fields": json.loads(row["missing_fields_json"]),
        }

    def pending(self, connection, proposal_id: str, current: int | None = None) -> dict:
        proposal = self.get_proposal(connection, proposal_id)
        if proposal["state"] == "expired":
            raise AppError("PROPOSAL_EXPIRED", "预览已过期，请重新生成。", 410)
        if proposal["state"] != "pending":
            raise AppError("PROPOSAL_NOT_PENDING", "此预览已处理或尚未补齐条件。", 409)
        if current is not None and proposal["base_revision"] != current:
            raise AppError("REVISION_CONFLICT", "预览后的数据已变化，请重新生成。", 409)
        return proposal

    def proposal(self, proposal_id: str) -> dict:
        with self.database.read() as connection:
            return {
                "proposal": self.get_proposal(connection, proposal_id),
                "revision": revision(connection),
            }

    def create_goal_proposal(self, key: str, body: CreateGoalProposal) -> dict:
        previous = self.replay(key, "/api/goal-proposals", body.model_dump(mode="json"))
        if previous is not None:
            return previous
        # Adapter work happens before the writer transaction (also required for future network IO).
        edit, missing = draft_goal(body)

        def apply(connection, _action_id, current):
            options = [self.goal_option(connection, edit)] if edit else []
            return {
                "proposal": self.store_proposal(connection, "goal_plan", current, options, missing)
            }

        return self.command(
            key,
            "/api/goal-proposals",
            body.model_dump(mode="json"),
            "goal_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def replace_proposal(self, key: str, proposal_id: str, body: ReplaceProposal) -> dict:
        def apply(connection, _action_id, current):
            previous = self.pending(connection, proposal_id, current)
            if previous["kind"] != "goal_plan":
                raise AppError("ACTION_DENIED", "此编辑方式不适用于该预览。", 403)
            options = [self.goal_option(connection, edit) for edit in body.options]
            replacement = self.store_proposal(connection, "goal_plan", current, options)
            connection.execute("UPDATE proposals SET state='superseded' WHERE id=?", (proposal_id,))
            return {"proposal": replacement}

        return self.command(
            key,
            f"/api/proposals/{proposal_id}/replace",
            body.model_dump(mode="json"),
            "replace_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply_goal(self, connection, action_id: str, changes: dict) -> dict:
        goal_id, plan_id = identifier(), identifier()
        task_ids = {task["task_key"]: identifier() for task in changes["tasks"]}
        goal = changes["goal"]
        now = utc_now()
        connection.execute(
            "INSERT INTO goals VALUES (?, ?, ?, ?, ?, ?, 'active', NULL, ?, ?)",
            (
                goal_id,
                goal["title"],
                goal["description"],
                goal["deadline"],
                goal["timezone"],
                goal["success_criteria"],
                now,
                now,
            ),
        )
        saved_tasks = []
        for task in changes["tasks"]:
            task_id = task_ids[task["task_key"]]
            connection.execute(
                "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 'todo', ?)",
                (
                    task_id,
                    goal_id,
                    task["title"],
                    task["task_type"],
                    task["estimated_minutes"],
                    task["estimate_source"],
                    task["priority"],
                    task["due_on"],
                ),
            )
            saved = {
                key: value for key, value in task.items() if key not in {"task_key", "depends_on"}
            }
            saved.update(id=task_id, depends_on=[task_ids[key] for key in task["depends_on"]])
            saved_tasks.append(saved)
        for task in changes["tasks"]:
            for predecessor in task["depends_on"]:
                connection.execute(
                    "INSERT INTO task_dependencies VALUES (?, ?, ?)",
                    (goal_id, task_ids[task["task_key"]], task_ids[predecessor]),
                )
        for day in changes["availability_days"]:
            connection.execute(
                "INSERT INTO availability_days VALUES (?, ?, ?, 'user') "
                "ON CONFLICT(local_date, timezone) DO UPDATE "
                "SET available_minutes=excluded.available_minutes, source=CASE "
                "WHEN availability_days.available_minutes=excluded.available_minutes "
                "THEN availability_days.source ELSE 'user' END",
                (day["local_date"], goal["timezone"], day["available_minutes"]),
            )
        allocations = []
        for item in changes["allocations"]:
            allocations.append(
                {key: value for key, value in item.items() if key != "task_key"}
                | {"task_id": task_ids[item["task_key"]]}
            )
        snapshot = {
            "goal": goal | {"id": goal_id},
            "tasks": saved_tasks,
            "allocations": allocations,
            "availability_days": changes["availability_days"],
        }
        connection.execute(
            "INSERT INTO plan_versions VALUES (?, ?, 1, NULL, ?, ?, ?, ?)",
            (plan_id, goal_id, canonical(snapshot), "确认新目标计划", action_id, now),
        )
        connection.execute(
            "UPDATE goals SET current_plan_version_id=? WHERE id=?", (plan_id, goal_id)
        )
        return {"action_id": action_id, "goal_id": goal_id, "plan_version_id": plan_id}

    def confirm_proposal(self, key: str, proposal_id: str, body: ConfirmProposal) -> dict:
        def apply(connection, action_id, current):
            proposal = self.pending(connection, proposal_id, current)
            option = next(
                (item for item in proposal["options"] if item["option_id"] == body.option_id), None
            )
            if not option or body.payload_digest != option["payload_digest"]:
                raise AppError("PROPOSAL_CONTENT_CHANGED", "确认内容不匹配，请重新查看预览。", 409)
            if digest(option["changes"]) != option["payload_digest"]:
                raise AppError("PROPOSAL_CONTENT_CHANGED", "预览校验失败，请重新生成。", 409)
            changes = option["changes"]
            if proposal["kind"] == "time_settings":
                from backend.app.time_service import apply_settings

                result = apply_settings(connection, action_id, changes)
            elif proposal["kind"] == "calendar_import":
                from backend.app.calendar_import_service import CalendarImportService

                result = CalendarImportService(self).apply(connection, action_id, changes)
            elif proposal["kind"] == "daily_plan":
                from backend.app.daily_service import DailyService

                result = DailyService(self).apply(connection, action_id, changes)
            elif proposal["kind"] == "time_budget":
                from backend.app.budget_service import BudgetService

                result = BudgetService(self).apply(connection, action_id, changes)
            elif proposal["kind"] == "plan_adjustment":
                from backend.app.adjustment_service import AdjustmentService

                result = AdjustmentService(self).apply(connection, action_id, changes)
            elif proposal["kind"] == "plan_recovery":
                from backend.app.recovery_service import RecoveryService

                result = RecoveryService(self).apply(connection, action_id, changes)
            elif proposal["kind"] == "plan_compensation":
                from backend.app.history_service import HistoryService

                result = HistoryService(self).apply(connection, action_id, changes)
            elif proposal["kind"] == "record_update":
                from backend.app.record_service import RecordService

                result = RecordService(self).apply(connection, action_id, changes, proposal_id)
            elif proposal["kind"] == "record_revision":
                from backend.app.record_revision_service import RecordRevisionService

                result = RecordRevisionService(self).apply(
                    connection, action_id, changes, proposal_id
                )
            elif proposal["kind"] == "milestone_change":
                from backend.app.milestone_service import MilestoneService

                result = MilestoneService(self).apply(connection, action_id, changes)
            elif proposal["kind"] == "memory_change":
                from backend.app.memory_service import MemoryService

                result = MemoryService(self).apply(connection, action_id, changes)
            elif proposal["kind"] == "goal_plan":
                edit = PlanEdit.model_validate(
                    {key: value for key, value in changes.items() if key != "allocations"}
                )
                allocations = [Allocation.model_validate(item) for item in changes["allocations"]]
                validate_plan(edit, allocations, *self.occupancy(connection))
                result = self.apply_goal(connection, action_id, changes)
            else:
                raise AppError("ACTION_DENIED", "未支持的确认操作。", 403)
            connection.execute(
                "UPDATE proposals SET state='applied', selected_option_id=? WHERE id=?",
                (body.option_id, proposal_id),
            )
            return result

        return self.command(
            key,
            f"/api/proposals/{proposal_id}/confirm",
            body.model_dump(mode="json"),
            "confirm_proposal",
            apply,
            expected_revision=body.expected_revision,
            effective=True,
        )

    def reject_proposal(self, key: str, proposal_id: str) -> dict:
        def apply(connection, _action_id, _current):
            proposal = self.get_proposal(connection, proposal_id)
            if proposal["state"] == "expired":
                raise AppError("PROPOSAL_EXPIRED", "预览已过期，无需执行。", 410)
            if proposal["state"] not in {"pending", "needs_input"}:
                raise AppError("PROPOSAL_NOT_PENDING", "此预览已经处理。", 409)
            connection.execute("UPDATE proposals SET state='rejected' WHERE id=?", (proposal_id,))
            return {"proposal_id": proposal_id, "state": "rejected"}

        return self.command(
            key, f"/api/proposals/{proposal_id}/reject", {}, "reject_preview", apply
        )

    def goals(self, *, deleted: bool = False) -> dict:
        with self.database.read() as connection:
            condition = "status='archived'" if deleted else "status!='archived'"
            rows = connection.execute(
                "SELECT id, title, status, deadline, timezone, current_plan_version_id "
                f"FROM goals WHERE {condition} ORDER BY created_at, id"
            )
            return {"items": [dict(row) for row in rows], "revision": revision(connection)}

    def availability(self) -> dict:
        from backend.app.budget_service import availability_in

        with self.database.read() as connection:
            return {"items": availability_in(connection), "revision": revision(connection)}

    def goal_plan(self, goal_id: str) -> dict:
        with self.database.read() as connection:
            goal = connection.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone()
            if not goal:
                raise AppError("NOT_FOUND", "目标不存在。", 404)
            plan = connection.execute(
                "SELECT * FROM plan_versions WHERE id=?", (goal["current_plan_version_id"],)
            ).fetchone()
            tasks = []
            for row in connection.execute(
                "SELECT * FROM tasks WHERE goal_id=? ORDER BY id", (goal_id,)
            ):
                dependencies = connection.execute(
                    "SELECT predecessor_id FROM task_dependencies WHERE task_id=? "
                    "ORDER BY predecessor_id",
                    (row["id"],),
                )
                tasks.append(dict(row) | {"depends_on": [item[0] for item in dependencies]})
            current_plan = dict(plan)
            current_plan["snapshot"] = json.loads(current_plan.pop("snapshot_json"))
            return {
                "goal": dict(goal),
                "tasks": tasks,
                "current_plan": current_plan,
                "revision": revision(connection),
            }
