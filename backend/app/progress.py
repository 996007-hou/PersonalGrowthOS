"""Explicit completion and reversible goal removal; immutable plans stay intact."""

import json

from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.models import GoalLifecycle, GoalStatus, TaskStatus


class ProgressService:
    def __init__(self, service):
        self.service = service

    def task_status(self, key: str, task_id: str, body: TaskStatus):
        def apply(connection, _action_id, _current):
            task = connection.execute(
                "SELECT t.status, g.status AS goal_status FROM tasks t "
                "JOIN goals g ON g.id=t.goal_id WHERE t.id=?",
                (task_id,),
            ).fetchone()
            if not task:
                raise AppError("NOT_FOUND", "任务不存在。", 404)
            if task["goal_status"] == "archived":
                raise AppError("GOAL_NOT_ACTIVE", "请先从已删除列表恢复目标。", 409)
            if task["goal_status"] != "active":
                raise AppError("GOAL_NOT_ACTIVE", "请先重新打开目标，再修改任务状态。", 409)
            if task["status"] == "dropped":
                raise AppError("TASK_DROPPED", "已移除任务不能修改完成状态。", 409)
            if task["status"] == body.status:
                raise AppError("STATUS_UNCHANGED", "状态已相同，请重新读取当前状态。", 409)
            connection.execute("UPDATE tasks SET status=? WHERE id=?", (body.status, task_id))
            return {"task_id": task_id, "status": body.status}

        return self.service.command(
            key,
            f"/api/tasks/{task_id}/status",
            body.model_dump(mode="json"),
            "task_status",
            apply,
            expected_revision=body.expected_revision,
            effective=True,
        )

    def goal_status(self, key: str, goal_id: str, body: GoalStatus):
        def apply(connection, _action_id, _current):
            goal = connection.execute("SELECT status FROM goals WHERE id=?", (goal_id,)).fetchone()
            if not goal:
                raise AppError("NOT_FOUND", "目标不存在。", 404)
            if goal["status"] == "archived":
                raise AppError("GOAL_NOT_ACTIVE", "请先从已删除列表恢复目标。", 409)
            if goal["status"] == body.status:
                raise AppError("STATUS_UNCHANGED", "状态已相同，请重新读取当前状态。", 409)
            if (
                body.status == "completed"
                and connection.execute(
                    "SELECT 1 FROM tasks WHERE goal_id=? "
                    "AND status NOT IN ('done','dropped') LIMIT 1",
                    (goal_id,),
                ).fetchone()
            ):
                raise AppError(
                    "TASKS_INCOMPLETE", "请先确认各项任务完成，再核对目标的完成标准。", 409
                )
            connection.execute(
                "UPDATE goals SET status=?, updated_at=? WHERE id=?",
                (body.status, utc_now(), goal_id),
            )
            return {"goal_id": goal_id, "status": body.status}

        return self.service.command(
            key,
            f"/api/goals/{goal_id}/status",
            body.model_dump(mode="json"),
            "goal_status",
            apply,
            expected_revision=body.expected_revision,
            effective=True,
        )

    def delete_goal(self, key: str, goal_id: str, body: GoalLifecycle):
        def apply(connection, _action_id, _current):
            goal = connection.execute("SELECT status FROM goals WHERE id=?", (goal_id,)).fetchone()
            if not goal:
                raise AppError("NOT_FOUND", "目标不存在。", 404)
            if goal["status"] == "archived":
                raise AppError("GOAL_ALREADY_DELETED", "目标已删除，可从已删除列表恢复。", 409)
            connection.execute(
                "UPDATE goals SET status='archived',updated_at=? WHERE id=?", (utc_now(), goal_id)
            )
            return {"goal_id": goal_id, "status": "archived", "previous_status": goal["status"]}

        return self.service.command(
            key,
            f"/api/goals/{goal_id}/delete",
            body.model_dump(mode="json"),
            "goal_delete",
            apply,
            expected_revision=body.expected_revision,
            effective=True,
        )

    def restore_goal(self, key: str, goal_id: str, body: GoalLifecycle):
        def apply(connection, _action_id, _current):
            from backend.app.budget_service import availability_in

            goal = connection.execute("SELECT status FROM goals WHERE id=?", (goal_id,)).fetchone()
            if not goal:
                raise AppError("NOT_FOUND", "目标不存在。", 404)
            if goal["status"] != "archived":
                raise AppError("GOAL_NOT_DELETED", "目标未删除，请重新读取列表。", 409)
            previous = connection.execute(
                "SELECT result_json FROM actions WHERE kind='goal_delete' "
                "AND json_extract(result_json,'$.goal_id')=? ORDER BY revision_after DESC LIMIT 1",
                (goal_id,),
            ).fetchone()
            status = (
                json.loads(previous["result_json"]).get("previous_status") if previous else None
            )
            if status not in {"active", "completed"}:
                raise AppError("GOAL_RESTORE_UNAVAILABLE", "缺少原状态记录，不能自动恢复。", 409)
            connection.execute(
                "UPDATE goals SET status=?,updated_at=? WHERE id=?", (status, utc_now(), goal_id)
            )
            conflicts = [
                day["local_date"]
                for day in availability_in(connection)
                if any(item["goal_id"] == goal_id for item in day["assessment"]["tasks"])
                and (
                    day["assessment"]["deficit_minutes"] > 0
                    or day["assessment"]["clock_conflicts"] > 0
                )
            ]
            return {"goal_id": goal_id, "status": status, "conflict_dates": conflicts}

        return self.service.command(
            key,
            f"/api/goals/{goal_id}/restore",
            body.model_dump(mode="json"),
            "goal_restore",
            apply,
            expected_revision=body.expected_revision,
            effective=True,
        )
