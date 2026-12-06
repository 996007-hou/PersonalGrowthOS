"""Conservative day-level changes with independent preservation checks."""

import copy
import json
from collections import defaultdict
from datetime import date, timedelta

from backend.app.adjustment_models import AdjustmentScope, CreateAdjustmentProposal
from backend.app.budget_service import availability_in, calculate_day, local_today
from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.service import canonical, digest, identifier
from backend.app.time_service import settings_in


def load_inputs(connection) -> dict:
    goals = []
    for row in connection.execute(
        "SELECT g.*,p.snapshot_json FROM goals g JOIN plan_versions p "
        "ON p.id=g.current_plan_version_id WHERE g.status IN ('active','completed') ORDER BY g.id"
    ):
        goals.append({**dict(row), "snapshot": json.loads(row["snapshot_json"])})
    return {
        "goals": goals,
        "tasks": {
            row["id"]: dict(row) for row in connection.execute("SELECT * FROM tasks ORDER BY id")
        },
        "dependencies": [
            dict(row)
            for row in connection.execute(
                "SELECT * FROM task_dependencies ORDER BY task_id,predecessor_id"
            )
        ],
        "budgets": availability_in(connection),
        "settings": settings_in(connection),
    }


def preservation_reason(task: dict, allocations: list, scope: AdjustmentScope) -> str | None:
    if task["status"] != "todo":
        return "已完成或进行中，保持安排"
    if task["task_type"] == "daily_practice":
        return "每日练习指定日期，保持安排"
    if any(item.get("locked") for item in allocations):
        return "包含锁定安排，保持整个任务"
    if any(
        not str(scope.from_date) <= item["local_date"] <= str(scope.until_date)
        for item in allocations
    ):
        return "包含范围外安排，保持整个任务"
    return None


def allocations_by_task(plans: dict) -> dict:
    by_task = defaultdict(list)
    for goal_id, snapshot in plans.items():
        for item in snapshot["allocations"]:
            by_task[(goal_id, item["task_id"])].append(item)
    for items in by_task.values():
        items.sort(key=lambda item: (item["local_date"], item["order"]))
    return by_task


def date_capacities(inputs: dict, scope: AdjustmentScope) -> dict:
    saved = {item["local_date"]: item for item in inputs["budgets"]}
    days = {}
    for offset in range((scope.until_date - scope.from_date).days + 1):
        day = scope.from_date + timedelta(days=offset)
        budget = saved.get(str(day))
        calculation = calculate_day(inputs["settings"], day)
        value = budget["available_minutes"] if budget else None
        state = "known" if budget else "budget_missing"
        if budget and budget["freshness"] == "settings_changed":
            value, state = None, "budget_stale"
        elif value is not None and calculation["available_minutes"] is not None:
            value = min(value, calculation["available_minutes"])
        days[str(day)] = {
            "local_date": str(day),
            "confirmed_minutes": budget["available_minutes"] if budget else None,
            "usable_minutes": value,
            "state": state,
            "timing_state": calculation["state"],
        }
    return days


def validate_adjustment(
    inputs: dict, scope: AdjustmentScope, plans: dict, movable: set, days: dict
) -> list:
    """Validate a complete result separately from the greedy scheduling loop."""
    issues = []
    original = {goal["id"]: goal["snapshot"] for goal in inputs["goals"]}
    before, after = allocations_by_task(original), allocations_by_task(plans)
    if set(plans) != set(original) or any(
        canonical({k: v for k, v in plans[key].items() if k != "allocations"})
        != canonical({k: v for k, v in original[key].items() if k != "allocations"})
        for key in original
    ):
        raise AppError("ADJUSTMENT_INVARIANT", "调整改变了目标、任务定义或其他计划内容。", 409)
    if set(before) != set(after) or any(
        sum(item["planned_minutes"] for item in before[key])
        != sum(item["planned_minutes"] for item in after[key])
        for key in before
    ):
        raise AppError("ADJUSTMENT_INVARIANT", "调整未保留完整工作量。", 409)
    selected = {str(item) for item in scope.goal_ids}
    goals = {goal["id"]: goal for goal in inputs["goals"]}
    totals, orders, clocks = defaultdict(int), set(), defaultdict(list)
    for key, items in after.items():
        if key not in movable and canonical(items) != canonical(before[key]):
            raise AppError("ADJUSTMENT_INVARIANT", "调整改变了授权范围外或受保护的任务。", 409)
        if key[0] not in selected and canonical(plans[key[0]]) != canonical(original[key[0]]):
            raise AppError("ADJUSTMENT_INVARIANT", "调整改变了未选择的目标。", 409)
        task = inputs["tasks"][key[1]]
        deadline = min(task["due_on"] or goals[key[0]]["deadline"], goals[key[0]]["deadline"])
        for item in items:
            local = item["local_date"]
            if local not in days:
                continue
            totals[local] += item["planned_minutes"]
            slot = (local, item["order"])
            if slot in orders:
                issues.append({"code": "order_conflict", "local_date": local, "task_id": key[1]})
            orders.add(slot)
            if local > deadline or (
                task["task_type"] == "daily_practice" and local != task["due_on"]
            ):
                issues.append({"code": "deadline_conflict", "local_date": local, "task_id": key[1]})
            start, end = item.get("start_minute"), item.get("end_minute")
            if start is not None and end is not None:
                calculation = calculate_day(inputs["settings"], date.fromisoformat(local))
                if calculation["available_minutes"] is not None and not any(
                    gap["start"] <= start < end <= gap["end"] for gap in calculation["gaps"]
                ):
                    issues.append(
                        {"code": "clock_conflict", "local_date": local, "task_id": key[1]}
                    )
                for other_start, other_end in clocks[local]:
                    if start < other_end and end > other_start:
                        issues.append(
                            {"code": "clock_overlap", "local_date": local, "task_id": key[1]}
                        )
                clocks[local].append((start, end))
    for local, day in days.items():
        day["planned_minutes"] = totals[local]
        day["deficit_minutes"] = (
            None if day["usable_minutes"] is None else max(0, totals[local] - day["usable_minutes"])
        )
        if totals[local] and (day["usable_minutes"] is None or day["deficit_minutes"]):
            issues.append(
                {
                    "code": day["state"] if day["usable_minutes"] is None else "capacity_conflict",
                    **day,
                }
            )
    for dep in inputs["dependencies"]:
        if dep["goal_id"] not in selected:
            continue
        first, previous = (
            after.get((dep["goal_id"], dep["task_id"])),
            after.get((dep["goal_id"], dep["predecessor_id"])),
        )
        if (
            first
            and previous
            and max((i["local_date"], i["order"]) for i in previous)
            >= min((i["local_date"], i["order"]) for i in first)
        ):
            issues.append({"code": "dependency_conflict", "task_id": dep["task_id"]})
    return issues


def arrange(inputs: dict, scope: AdjustmentScope, movable: set, days: dict) -> tuple[dict, list]:
    plans = {goal["id"]: copy.deepcopy(goal["snapshot"]) for goal in inputs["goals"]}
    before = allocations_by_task(plans)
    positions, used, orders = {}, defaultdict(int), defaultdict(int)
    for key, items in before.items():
        if key in movable:
            continue
        positions[key] = [(item["local_date"], item["order"]) for item in items]
        for item in items:
            used[item["local_date"]] += item["planned_minutes"]
            orders[item["local_date"]] = max(orders[item["local_date"]], item["order"])
    for goal_id, snapshot in plans.items():
        snapshot["allocations"] = [
            item for item in snapshot["allocations"] if (goal_id, item["task_id"]) not in movable
        ]
    predecessors, successors = defaultdict(set), defaultdict(set)
    for dep in inputs["dependencies"]:
        key, previous = (dep["goal_id"], dep["task_id"]), (dep["goal_id"], dep["predecessor_id"])
        predecessors[key].add(previous)
        successors[previous].add(key)

    def ceiling(key, visited=None):
        visited = (visited or set()) | {key}
        limits = []
        for successor in successors[key] - visited:
            if successor in positions:
                limits.append(min(positions[successor]))
            else:
                limits.append(ceiling(successor, visited))
        return min(limits, default=("9999-12-31", 2**31))

    goals = {goal["id"]: goal for goal in inputs["goals"]}
    remaining, unresolved = set(movable), []
    while remaining:
        ready = [key for key in remaining if predecessors[key] <= positions.keys()]
        if not ready:
            unresolved.append(
                {"code": "dependency_unresolved", "task_ids": sorted(key[1] for key in remaining)}
            )
            break
        key = min(
            ready,
            key=lambda key: (
                min(
                    inputs["tasks"][key[1]]["due_on"] or goals[key[0]]["deadline"],
                    goals[key[0]]["deadline"],
                ),
                inputs["tasks"][key[1]]["priority"],
                key,
            ),
        )
        task = inputs["tasks"][key[1]]
        deadline = min(task["due_on"] or goals[key[0]]["deadline"], goals[key[0]]["deadline"])
        earliest = max(
            (max(positions[dep]) for dep in predecessors[key]), default=(str(scope.from_date), 0)
        )
        latest = ceiling(key)
        minutes = sum(item["planned_minutes"] for item in before[key])
        allocated = []
        for local, day in days.items():
            order = orders[local] + 1
            free = (
                max(0, day["usable_minutes"] - used[local])
                if day["usable_minutes"] is not None
                else 0
            )
            if (
                not free
                or local > deadline
                or (local, order) <= earliest
                or (local, order) >= latest
            ):
                continue
            chunk = min(free, minutes)
            original = before[key][0]
            allocation = {**original, "local_date": local, "planned_minutes": chunk, "order": order}
            if original.get("start_minute") is not None or any(
                allocation[field] != original[field]
                for field in ("local_date", "planned_minutes", "order")
            ):
                allocation.update(start_minute=None, end_minute=None)
            allocated.append(allocation)
            orders[local] = order
            used[local] += chunk
            minutes -= chunk
            if not minutes:
                break
        if minutes:
            unresolved.append(
                {
                    "code": "task_unplaced",
                    "goal_id": key[0],
                    "task_id": key[1],
                    "title": task["title"],
                    "unplaced_minutes": minutes,
                    "deadline": deadline,
                }
            )
            break
        positions[key] = [(item["local_date"], item["order"]) for item in allocated]
        plans[key[0]]["allocations"].extend(allocated)
        remaining.remove(key)
    if unresolved:
        # A failed greedy attempt must never present reduced work as an applicable plan.
        plans = {goal["id"]: copy.deepcopy(goal["snapshot"]) for goal in inputs["goals"]}
    else:
        for goal_id in {key[0] for key in movable}:
            plans[goal_id]["allocations"].sort(key=lambda item: (item["local_date"], item["order"]))
    return plans, unresolved


class AdjustmentService:
    def __init__(self, service):
        self.service = service

    def option(self, connection, scope: AdjustmentScope) -> dict:
        if scope.from_date < local_today():
            raise AppError("PAST_ADJUSTMENT_RANGE", "请从今天或未来日期调整，历史安排保留。")
        inputs = load_inputs(connection)
        selected = {str(item) for item in scope.goal_ids}
        goals = {goal["id"]: goal for goal in inputs["goals"]}
        if selected - goals.keys() or any(goals[key]["status"] != "active" for key in selected):
            raise AppError("ADJUSTMENT_SCOPE_UNSUPPORTED", "请选择有已保存计划的活跃目标。")
        original = {goal["id"]: goal["snapshot"] for goal in inputs["goals"]}
        before = allocations_by_task(original)
        reasons = {
            key: preservation_reason(inputs["tasks"][key[1]], items, scope)
            for key, items in before.items()
            if key[0] in selected
        }
        movable = {key for key, reason in reasons.items() if reason is None}
        days = date_capacities(inputs, scope)
        plans, issues = arrange(inputs, scope, movable, days)
        issues += validate_adjustment(inputs, scope, plans, movable, days)
        if issues:
            plans = copy.deepcopy(original)
            days = date_capacities(inputs, scope)
            issues += validate_adjustment(inputs, scope, plans, set(), days)
            issues = list({canonical(issue): issue for issue in issues}.values())
        after = allocations_by_task(plans)
        differences = []
        for key in sorted(reasons):
            task = inputs["tasks"][key[1]]
            differences.append(
                {
                    "goal_id": key[0],
                    "goal_title": goals[key[0]]["title"],
                    "task_id": key[1],
                    "title": task["title"],
                    "status": task["status"],
                    "reason": reasons[key],
                    "before": before[key],
                    "after": after[key],
                    "minutes": sum(item["planned_minutes"] for item in before[key]),
                    "changed": canonical(before[key]) != canonical(after[key]),
                }
            )
        updates = [
            {
                "goal_id": key,
                "base_plan_id": goals[key]["current_plan_version_id"],
                "snapshot": plans[key],
            }
            for key in sorted(selected)
            if canonical(plans[key]) != canonical(original[key])
        ]
        changes = {
            **scope.model_dump(mode="json"),
            "input_digest": digest(inputs),
            "plans": updates,
        }
        return {
            "option_id": identifier(),
            "changes": changes,
            "payload_digest": digest(changes),
            "impact": {
                "tasks": differences,
                "days": list(days.values()),
                "issues": issues,
                "changed_goals": len(updates),
                "changed_tasks": sum(item["changed"] for item in differences),
                "preserved_tasks": sum(not item["changed"] for item in differences),
                "total_minutes": sum(item["minutes"] for item in differences),
                "complete": not issues,
                "budgets_changed": False,
            },
            "assumptions": [
                "只调整所选目标，其他目标继续预留共享容量。",
                "保留完整工作量、期限、完成状态、锁定任务和指定日期每日练习。",
                "采用已确认净预算；未确认日期不能用于新增安排，不自行增加时间。",
                "调整后的普通任务按日保存，原有可调整钟点将重新核对。",
                "本地算法未找到完整方案时保持全部原安排，不宣称全局最优。",
            ],
        }

    def preview(self, key: str, body: CreateAdjustmentProposal) -> dict:
        scope = AdjustmentScope.model_validate(
            {field: getattr(body, field) for field in ("from_date", "until_date", "goal_ids")}
        )

        def apply(connection, _action_id, current):
            option = self.option(connection, scope)
            if body.replaces_proposal_id:
                old = self.service.get_proposal(connection, str(body.replaces_proposal_id))
                if (
                    old["kind"] != "plan_adjustment"
                    or old["base_revision"] != current
                    or old["state"] not in {"pending", "needs_input", "expired"}
                ):
                    raise AppError(
                        "ADJUSTMENT_PREVIEW_UNSUPPORTED",
                        "原调整预览已处理，请退出后重新生成。",
                        409,
                    )
                connection.execute(
                    "UPDATE proposals SET state='superseded' WHERE id=?", (old["id"],)
                )
            missing = (
                []
                if option["impact"]["complete"] and option["changes"]["plans"]
                else ["feasible_adjustment"]
            )
            return {
                "proposal": self.service.store_proposal(
                    connection, "plan_adjustment", current, [option], missing
                )
            }

        return self.service.command(
            key,
            "/api/plan-adjustment-proposals",
            body.model_dump(mode="json"),
            "plan_adjustment_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id: str, changes: dict) -> dict:
        scope = AdjustmentScope.model_validate(
            {field: changes[field] for field in ("from_date", "until_date", "goal_ids")}
        )
        rebuilt = self.option(connection, scope)
        if (
            rebuilt["payload_digest"] != digest(changes)
            or not changes["plans"]
            or not rebuilt["impact"]["complete"]
        ):
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "安排或计算依据已变化，请重新生成预览。", 409
            )
        versions = []
        for update in changes["plans"]:
            parent = connection.execute(
                "SELECT version FROM plan_versions WHERE id=?", (update["base_plan_id"],)
            ).fetchone()
            plan_id = identifier()
            connection.execute(
                "INSERT INTO plan_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    plan_id,
                    update["goal_id"],
                    parent["version"] + 1,
                    update["base_plan_id"],
                    canonical(update["snapshot"]),
                    "确认多目标任务调整",
                    action_id,
                    utc_now(),
                ),
            )
            connection.execute(
                "UPDATE goals SET current_plan_version_id=?,updated_at=? WHERE id=?",
                (plan_id, utc_now(), update["goal_id"]),
            )
            versions.append(
                {
                    "goal_id": update["goal_id"],
                    "plan_version_id": plan_id,
                    "version": parent["version"] + 1,
                }
            )
        return {
            "action_id": action_id,
            "plan_versions": versions,
            "changed_tasks": rebuilt["impact"]["changed_tasks"],
            "budgets_changed": False,
        }
