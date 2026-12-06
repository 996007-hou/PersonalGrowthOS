"""Day-level scheduling plus an independent constraint validator."""

from collections import defaultdict
from datetime import date

from backend.app.errors import AppError
from backend.app.models import Allocation, PlanEdit


def constraint(message: str, **details) -> AppError:
    return AppError("CONSTRAINT_VIOLATION", message, details=details)


def check_graph(edit: PlanEdit) -> dict:
    tasks = {task.task_key: task for task in edit.tasks}
    if len(tasks) != len(edit.tasks):
        raise constraint("任务标识不能重复。")
    for task in edit.tasks:
        if task.task_type == "daily_practice" and (task.due_on is None or task.depends_on):
            raise constraint("每日练习需要指定日期，且不能添加前置依赖。")
        if len(set(task.depends_on)) != len(task.depends_on):
            raise constraint("同一任务不能重复添加依赖。")
        if task.task_key in task.depends_on or set(task.depends_on) - tasks.keys():
            raise constraint("依赖必须指向其他已存在的任务。")
    visited, visiting = set(), set()

    def visit(key):
        if key in visiting:
            raise constraint("任务依赖形成了循环，请调整先后关系。")
        if key in visited:
            return
        visiting.add(key)
        for predecessor in tasks[key].depends_on:
            visit(predecessor)
        visiting.remove(key)
        visited.add(key)

    for key in tasks:
        visit(key)
    return tasks


def capacities(edit: PlanEdit, occupied: dict[date, int]) -> dict[date, int]:
    days = {day.local_date: day.available_minutes for day in edit.availability_days}
    if len(days) != len(edit.availability_days):
        raise constraint("每天只能提供一个净可用时间。")
    if any(day > edit.goal.deadline for day in days):
        raise constraint("可用日期不能晚于目标期限。")
    if any(occupied.get(day, 0) > budget for day, budget in days.items()):
        raise constraint("新的净时间不足以容纳其他目标的安排，不能覆盖它们。")
    return days


def validate_plan(
    edit: PlanEdit,
    allocations: list[Allocation],
    occupied: dict[date, int],
    occupied_orders: dict[date, set[int]],
) -> None:
    tasks = check_graph(edit)
    days = capacities(edit, occupied)
    totals, day_totals = defaultdict(int), defaultdict(int)
    slots, positions = set(), defaultdict(list)
    for item in allocations:
        if item.task_key not in tasks or item.local_date not in days or item.locked:
            raise constraint("安排引用无效的任务、日期或锁定权限。")
        task = tasks[item.task_key]
        deadline = min(task.due_on or edit.goal.deadline, edit.goal.deadline)
        if task.task_type == "daily_practice" and item.local_date != task.due_on:
            raise constraint("每日练习必须安排在指定日期，不能提前或挪到其他日期。")
        if item.local_date > deadline:
            raise constraint("任务安排超过期限。")
        slot = (item.local_date, item.order)
        if slot in slots or item.order in occupied_orders.get(item.local_date, set()):
            raise constraint("当天的执行顺序不能重复。")
        slots.add(slot)
        positions[item.task_key].append(slot)
        totals[item.task_key] += item.planned_minutes
        day_totals[item.local_date] += item.planned_minutes
    for day, minutes in day_totals.items():
        if minutes + occupied.get(day, 0) > days[day]:
            raise constraint("当天的全部目标安排超过净可用时间。")
    for key, task in tasks.items():
        if totals[key] != task.estimated_minutes:
            raise constraint("每个任务必须完整安排，不能遗漏或重复工作量。")
        for predecessor in task.depends_on:
            if max(positions[predecessor]) >= min(positions[key]):
                raise constraint("依赖任务必须先完成其安排，再开始后续任务。")


def schedule(
    edit: PlanEdit,
    occupied: dict[date, int] | None = None,
    occupied_orders: dict[date, set[int]] | None = None,
) -> tuple[list[Allocation], dict]:
    occupied, occupied_orders = occupied or {}, occupied_orders or {}
    tasks = check_graph(edit)
    days = capacities(edit, occupied)
    free = {day: budget - occupied.get(day, 0) for day, budget in days.items()}
    daily_totals = defaultdict(int)
    for task in tasks.values():
        if task.task_type == "daily_practice":
            daily_totals[task.due_on] += task.estimated_minutes
    conflicts = []
    for day, minutes in sorted(daily_totals.items()):
        if day not in free or free[day] < minutes:
            conflicts.append(
                {
                    "local_date": str(day),
                    "required_minutes": minutes,
                    "available_minutes": days.get(day),
                    "reserved_minutes": occupied.get(day, 0),
                    "deficit_minutes": None if day not in free else minutes - free[day],
                }
            )
    if conflicts:
        raise AppError(
            "DAILY_CAPACITY_CONFLICT",
            "部分日期不足以安排每日练习，请核对这些日期的预算和任务。",
            details={"days": conflicts},
        )
    required = sum(task.estimated_minutes for task in tasks.values())
    available = sum(free.values())
    if required > available:
        raise AppError(
            "INSUFFICIENT_CAPACITY",
            "当前时间不够，请调整时间、期限或任务范围。",
            details={
                "required_minutes": required,
                "available_minutes": available,
                "deficit_minutes": required - available,
            },
        )
    orders = {day: max(occupied_orders.get(day, {0}), default=0) for day in days}
    finished, allocations = {}, []
    remaining = set(tasks)
    while remaining:
        ready = [key for key in remaining if set(tasks[key].depends_on) <= finished.keys()]
        key = min(
            ready,
            key=lambda k: (
                tasks[k].task_type != "daily_practice",
                min(tasks[k].due_on or edit.goal.deadline, edit.goal.deadline),
                tasks[k].priority,
                k,
            ),
        )
        task = tasks[key]
        earliest = max((finished[p] for p in task.depends_on), default=(date.min, 0))
        deadline = min(task.due_on or edit.goal.deadline, edit.goal.deadline)
        minutes = task.estimated_minutes
        for day in sorted(days):
            if task.task_type == "daily_practice" and day != task.due_on:
                continue
            if day < earliest[0] or day > deadline or not free[day]:
                continue
            chunk = min(minutes, free[day])
            orders[day] += 1
            allocations.append(
                Allocation(task_key=key, local_date=day, planned_minutes=chunk, order=orders[day])
            )
            free[day] -= chunk
            minutes -= chunk
            if not minutes:
                finished[key] = (day, orders[day])
                break
        if minutes:
            raise AppError(
                "SCHEDULE_UNRESOLVED",
                "当前算法未找到满足期限与依赖的安排，请调整条件。",
                details={"task_key": key},
            )
        remaining.remove(key)
    allocations.sort(key=lambda item: (item.local_date, item.order))
    validate_plan(edit, allocations, occupied, occupied_orders)
    return allocations, {
        "required_minutes": required,
        "available_minutes": available,
        "reserved_minutes": sum(occupied.get(day, 0) for day in days),
        "scheduled_minutes": required,
    }
