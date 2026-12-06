"""Preview and atomically version an existing goal's independent daily tasks."""

import json
from datetime import date

from pydantic import ValidationError

from backend.app.daily_models import CreateDailyProposal, DailyChanges
from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.models import GoalDraft, PlanEdit, TaskDraft
from backend.app.planning import schedule
from backend.app.practice_slots import practice_candidates, practice_gaps
from backend.app.service import canonical, digest, identifier
from backend.app.time_service import calendar_in, settings_in


def source_plan(connection, goal_id: str):
    goal = connection.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone()
    if not goal:
        raise AppError("NOT_FOUND", "目标不存在。", 404)
    tasks = connection.execute(
        "SELECT * FROM tasks WHERE goal_id=? AND status!='dropped'", (goal_id,)
    ).fetchall()
    plan = connection.execute(
        "SELECT * FROM plan_versions WHERE id=?", (goal["current_plan_version_id"],)
    ).fetchone()
    unsupported = AppError(
        "DAILY_PLAN_UNSUPPORTED", "每日转换需要一个尚未开始、无依赖的一次性任务。", 409
    )
    if goal["status"] != "active" or len(tasks) != 1 or not plan:
        raise unsupported
    task = tasks[0]
    if task["status"] != "todo" or task["task_type"] == "daily_practice":
        raise unsupported
    if connection.execute(
        "SELECT 1 FROM task_dependencies WHERE task_id=? OR predecessor_id=?",
        (task["id"], task["id"]),
    ).fetchone():
        raise unsupported
    snapshot = json.loads(plan["snapshot_json"])
    if any(item["locked"] or item["task_id"] != task["id"] for item in snapshot["allocations"]):
        raise AppError("DAILY_PLAN_UNSUPPORTED", "原计划存在锁定或其他任务，请保留原安排。", 409)
    return dict(goal), dict(task), dict(plan), snapshot


class DailyService:
    def __init__(self, service):
        self.service = service

    def build(self, connection, goal_id: str, body: CreateDailyProposal) -> tuple[dict, dict]:
        goal, task, plan, old = source_plan(connection, goal_id)
        if str(body.until_date) > goal["deadline"]:
            raise AppError("CONSTRAINT_VIOLATION", "每日练习不能超过已确认的目标期限。")
        goal_draft = GoalDraft.model_validate(
            {field: goal[field] for field in GoalDraft.model_fields}
        )
        occupied, orders = self.service.occupancy(connection, exclude_goal=goal_id)
        budgets = {
            row["local_date"]: row["available_minutes"]
            for row in connection.execute(
                "SELECT local_date,available_minutes FROM availability_days WHERE timezone=?",
                (goal["timezone"],),
            )
        }
        calendar = calendar_in(connection, body.from_date, body.until_date)["items"]
        profile = settings_in(connection)["profile"]
        preferred = {str(slot.local_date): slot.start_minute for slot in body.preferred_slots}
        tasks, days, impact_days, clocks, conflicts = [], [], [], {}, []
        for day in calendar:
            local_date = day["local_date"]
            reserved = occupied.get(date.fromisoformat(local_date), 0)
            needed = body.practice_minutes + reserved
            after = max(budgets.get(local_date, 0), needed)
            if after > 1440:
                conflicts.append({"local_date": local_date, "reason": "daily_total"})
                continue
            start = end = None
            gap = None
            if not day["coverage_known"]:
                if local_date in preferred:
                    raise AppError(
                        "TIME_COVERAGE_UNKNOWN",
                        "这一天的课表尚未覆盖，不能保存未经核对的具体钟点。",
                        details={"days": [{"local_date": local_date}]},
                    )
            else:
                gaps, unclocked = practice_gaps(day, goal_id, profile)
                choices = practice_candidates(gaps, body.practice_minutes)
                start = preferred.get(local_date, choices[0] if choices else None)
                gap = next(
                    (
                        item
                        for item in gaps
                        if start is not None
                        and item[0] <= start
                        and start + body.practice_minutes <= item[1]
                    ),
                    None,
                )
                if not gap or sum(b - a for a, b in gaps) < body.practice_minutes + unclocked:
                    conflicts.append({"local_date": local_date, "reason": "no_matching_gap"})
                    continue
                end = start + body.practice_minutes
            clocks[local_date] = {"start_minute": start, "end_minute": end}
            tasks.append(
                TaskDraft(
                    task_key="daily_" + local_date.replace("-", ""),
                    title=task["title"],
                    task_type="daily_practice",
                    estimated_minutes=body.practice_minutes,
                    estimate_source="user",
                    priority=task["priority"],
                    due_on=local_date,
                )
            )
            days.append({"local_date": local_date, "available_minutes": after})
            impact_days.append(
                {
                    "local_date": local_date,
                    "previous_budget": budgets.get(local_date),
                    "proposed_budget": after,
                    "reserved_minutes": reserved,
                    "start_minute": start,
                    "end_minute": end,
                    "gap_start": gap[0] if gap else None,
                    "gap_end": gap[1] if gap else None,
                    "timing_state": "scheduled" if start is not None else "coverage_unknown",
                    "unknown_sources": day["unknown_sources"],
                }
            )
        if conflicts:
            raise AppError(
                "PRACTICE_TIME_CONFLICT",
                "这些日期的已保存日程或投入窗口没有足够空档，请核对当天安排。",
                details={"days": conflicts},
            )
        edit = PlanEdit(goal=goal_draft, tasks=tasks, availability_days=days)
        allocations, _ = schedule(edit, occupied, orders)
        changes = DailyChanges(
            **edit.model_dump(mode="json"),
            goal_id=goal_id,
            parent_plan_id=plan["id"],
            replaced_task_id=task["id"],
            allocations=[
                allocation.model_dump(mode="json") | clocks[str(allocation.local_date)]
                for allocation in allocations
            ],
        ).model_dump(mode="json")
        impact = {
            "previous_days": len({item["local_date"] for item in old["allocations"]}),
            "previous_minutes": sum(item["planned_minutes"] for item in old["allocations"]),
            "practice_days": len(tasks),
            "practice_minutes": body.practice_minutes,
            "required_minutes": len(tasks) * body.practice_minutes,
            "days": impact_days,
        }
        return changes, impact

    def preview(self, key: str, goal_id: str, body: CreateDailyProposal) -> dict:
        def apply(connection, _action_id, current):
            if body.replaces_proposal_id:
                previous = self.service.pending(connection, str(body.replaces_proposal_id), current)
                if previous["kind"] != "daily_plan" or any(
                    option["changes"]["goal_id"] != goal_id for option in previous["options"]
                ):
                    raise AppError("ACTION_DENIED", "此预览不属于当前目标的每日调整。", 403)
            changes, impact = self.build(connection, goal_id, body)
            option = {
                "option_id": identifier(),
                "changes": changes,
                "impact": impact,
                "payload_digest": digest(changes),
                "assumptions": [
                    "保留目标期限与每次完整练习；旧预算只作参考，列出的预算调整需确认后生效。",
                    "钟点按已保存日程、已确认窗口与缓冲核对；无个人窗口时在 08:00–22:00 内建议。",
                    "课表未知的日期只保存每日任务，具体时段待核对，不假定后续周无课。",
                    "确认会替换当前一次性任务并保留旧计划历史；不代表实际练习已经完成。",
                ],
            }
            result = {
                "proposal": self.service.store_proposal(connection, "daily_plan", current, [option])
            }
            if body.replaces_proposal_id:
                connection.execute(
                    "UPDATE proposals SET state='superseded' WHERE id=?",
                    (str(body.replaces_proposal_id),),
                )
            return result

        return self.service.command(
            key,
            f"/api/goals/{goal_id}/daily-proposals",
            body.model_dump(mode="json"),
            "daily_plan_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id: str, changes: dict) -> dict:
        try:
            parsed = DailyChanges.model_validate(changes)
            dates = [task.due_on for task in parsed.tasks]
            request = CreateDailyProposal(
                from_date=min(dates),
                until_date=max(dates),
                practice_minutes=parsed.tasks[0].estimated_minutes,
                expected_revision=0,
                preferred_slots=[
                    {"local_date": item.local_date, "start_minute": item.start_minute}
                    for item in parsed.allocations
                    if item.start_minute is not None
                ],
            )
        except (ValidationError, ValueError, TypeError) as error:
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "每日预览内容不匹配，请重新生成。", 409
            ) from error
        rebuilt, _ = self.build(connection, str(parsed.goal_id), request)
        if digest(rebuilt) != digest(changes):
            raise AppError("PROPOSAL_CONTENT_CHANGED", "每日预览内容已变化，请重新生成。", 409)
        goal, _task, parent, _old = source_plan(connection, str(parsed.goal_id))
        now, plan_id = utc_now(), identifier()
        saved_tasks, task_ids = [], {}
        for task in changes["tasks"]:
            task_id = identifier()
            task_ids[task["task_key"]] = task_id
            connection.execute(
                "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 'todo', ?)",
                (
                    task_id,
                    goal["id"],
                    task["title"],
                    task["task_type"],
                    task["estimated_minutes"],
                    task["estimate_source"],
                    task["priority"],
                    task["due_on"],
                ),
            )
            saved_tasks.append(
                {field: value for field, value in task.items() if field != "task_key"}
                | {"id": task_id}
            )
        for day in changes["availability_days"]:
            connection.execute(
                "INSERT INTO availability_days VALUES (?, ?, ?, 'user') "
                "ON CONFLICT(local_date,timezone) DO UPDATE "
                "SET available_minutes=excluded.available_minutes,source=CASE "
                "WHEN availability_days.available_minutes=excluded.available_minutes "
                "THEN availability_days.source ELSE 'user' END",
                (day["local_date"], goal["timezone"], day["available_minutes"]),
            )
        snapshot = {
            "goal": changes["goal"] | {"id": goal["id"]},
            "tasks": saved_tasks,
            "availability_days": changes["availability_days"],
            "allocations": [
                {field: value for field, value in item.items() if field != "task_key"}
                | {"task_id": task_ids[item["task_key"]]}
                for item in changes["allocations"]
            ],
        }
        version = connection.execute(
            "SELECT MAX(version)+1 FROM plan_versions WHERE goal_id=?", (goal["id"],)
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO plan_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                plan_id,
                goal["id"],
                version,
                parent["id"],
                canonical(snapshot),
                "确认每日练习与日期预算调整",
                action_id,
                now,
            ),
        )
        connection.execute(
            "UPDATE tasks SET status='dropped' WHERE id=?", (str(parsed.replaced_task_id),)
        )
        connection.execute(
            "UPDATE goals SET current_plan_version_id=?,updated_at=? WHERE id=?",
            (plan_id, now, goal["id"]),
        )
        return {"action_id": action_id, "goal_id": goal["id"], "plan_version_id": plan_id}
