"""Explicit fixture or user-entered tasks; never natural-language understanding."""

import json

from backend.app.config import ROOT
from backend.app.errors import AppError
from backend.app.models import CreateGoalProposal, GoalDraft, PlanEdit, TaskDraft


def draft_goal(command: CreateGoalProposal) -> tuple[PlanEdit | None, list[str]]:
    if command.mock_scenario_id and command.mock_scenario_id != "blender-first-loop":
        raise AppError("MOCK_SCENARIO_NOT_FOUND", "请选择已提供的模拟练习场景。")
    if command.mock_scenario_id and command.inputs.tasks:
        raise AppError("AMBIGUOUS_TASK_SOURCE", "请分别使用演示场景或自己填写的任务。")
    fields = ("title", "deadline", "timezone", "success_criteria", "availability_days")
    missing = [name for name in fields if not getattr(command.inputs, name)]
    if not command.mock_scenario_id and not command.inputs.tasks:
        missing.append("tasks")
    if missing:
        return None, missing
    if command.mock_scenario_id:
        fixture = json.loads((ROOT / "docs/examples/mock-closed-loop.json").read_text("utf-8"))
        tasks = [TaskDraft(**task, estimate_source="mock") for task in fixture["tasks"]]
    else:
        # A task that came from an accepted online candidate keeps its real source; only tasks
        # typed by hand are marked as the user's own estimate.
        tasks = [
            task
            if task.estimate_source == "ai_candidate"
            else task.model_copy(update={"estimate_source": "user"})
            for task in command.inputs.tasks
        ]
    goal = GoalDraft(
        title=command.inputs.title,
        description=command.message,
        deadline=command.inputs.deadline,
        timezone=command.inputs.timezone,
        success_criteria=command.inputs.success_criteria,
    )
    return PlanEdit(
        goal=goal,
        tasks=tasks,
        availability_days=command.inputs.availability_days,
    ), []
