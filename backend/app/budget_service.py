"""Explain and explicitly adopt shared budgets; existing plans remain immutable."""

import json
from datetime import date, datetime, timedelta, timezone

from backend.app.budget_models import BudgetRange, CreateBudgetProposal
from backend.app.errors import AppError
from backend.app.practice_slots import union
from backend.app.service import digest, identifier
from backend.app.time_service import (
    coverage_known,
    imported_day_events,
    occurs,
    planned_tasks_in,
    settings_in,
)


def local_today() -> date:
    # The supported contemporary Shanghai range uses UTC+8, including on Windows
    # without a system IANA database. No additional runtime dependency is needed.
    return datetime.now(timezone(timedelta(hours=8), "Asia/Shanghai")).date()


def settings_digest(settings: dict) -> str:
    return digest({"profile": settings["profile"], "sources": settings["sources"]})


def subtract(windows: list, occupied: list) -> list:
    gaps = []
    for start, end in union(windows):
        cursor = start
        for busy_start, busy_end in union(occupied):
            if busy_end <= cursor or busy_start >= end:
                continue
            if busy_start > cursor:
                gaps.append((cursor, min(busy_start, end)))
            cursor = max(cursor, busy_end)
            if cursor >= end:
                break
        if cursor < end:
            gaps.append((cursor, end))
    return gaps


def fixed_intervals(settings: dict, day: date, buffer: int) -> tuple[list, list]:
    """Expand neighbours as well, so midnight buffers are not silently clipped."""
    occupied, busy = [], []
    for source in settings["sources"]:
        if not source["enabled"]:
            continue
        for offset in (-1, 0, 1):
            for event in imported_day_events(source, day + timedelta(days=offset)):
                if event["transparent"]:
                    continue
                start, end = event["start"] + offset * 1440, event["end"] + offset * 1440
                padding = buffer if source["kind"] in {"course", "work"} else 0
                occupied.append((max(0, start - padding), min(1440, end + padding)))
                if source["kind"] in {"course", "work"}:
                    busy.append((max(0, start), min(1440, end)))
        for rule in source["rules"]:
            for offset in (-1, 0, 1):
                if not occurs(rule, day + timedelta(days=offset)):
                    continue
                start = rule["start"] + offset * 1440
                end = rule["end"] + offset * 1440
                if rule["end"] <= rule["start"]:
                    end += 1440
                padding = buffer if source["kind"] in {"course", "work"} else 0
                occupied.append((max(0, start - padding), min(1440, end + padding)))
                if source["kind"] in {"course", "work"}:
                    busy.append((max(0, start), min(1440, end)))
    return union(occupied), union(busy)


def calculate_day(settings: dict, day: date) -> dict:
    profile = settings["profile"]
    unknown = [
        source["name"]
        for source in settings["sources"]
        if source["enabled"] and not coverage_known(source, day)
    ]
    result = {
        "local_date": str(day),
        "available_minutes": None,
        "state": "needs_profile",
        "unknown_sources": unknown,
        "windows": [],
        "gaps": [],
        "usable_minutes": None,
        "fragmented_minutes": None,
        "busy_minutes": None,
        "limit_minutes": None,
        "weekly_limit_minutes": None,
        "buffer_minutes": None,
        "minimum_block": None,
        "light_applied": False,
    }
    if not profile or not profile["from_date"] <= str(day) <= profile["until_date"]:
        return result
    weekday = day.weekday()
    windows = union([(item["start"], item["end"]) for item in profile["windows"][weekday]])
    result["windows"] = [{"start": start, "end": end} for start, end in windows]
    limit = profile["limits"][weekday]
    result["limit_minutes"] = limit
    result["weekly_limit_minutes"] = limit
    result["buffer_minutes"] = profile["buffer_minutes"]
    result["minimum_block"] = profile["minimum_block"]
    if limit == 0:
        # An explicit rest day needs no inferred free time or course coverage.
        return result | {"available_minutes": 0, "state": "rest", "usable_minutes": 0}
    if unknown:
        return result | {"state": "coverage_unknown"}
    if not windows:
        return result | {"state": "needs_windows"}
    occupied, busy = fixed_intervals(settings, day, profile["buffer_minutes"])
    gaps = subtract(windows, occupied)
    usable = [(start, end) for start, end in gaps if end - start >= profile["minimum_block"]]
    usable_minutes = sum(end - start for start, end in usable)
    busy_minutes = sum(end - start for start, end in busy)
    light = profile["light_enabled"] and busy_minutes >= profile["busy_threshold"]
    if light:
        limit = min(limit, profile["light_limit"])
    return result | {
        "available_minutes": min(usable_minutes, limit),
        "state": "known",
        "gaps": [{"start": start, "end": end} for start, end in usable],
        "usable_minutes": usable_minutes,
        "fragmented_minutes": sum(end - start for start, end in gaps) - usable_minutes,
        "busy_minutes": busy_minutes,
        "limit_minutes": limit,
        "light_applied": light,
    }


def assess(calculation: dict, tasks: list, available: int | None) -> dict:
    planned = sum(item["planned_minutes"] for item in tasks)
    deficit = max(0, planned - available) if available is not None else None
    gaps = calculation["gaps"]
    differences = []
    for task in tasks:
        start, end = task.get("start_minute"), task.get("end_minute")
        clock_conflict = (
            start is not None
            and end is not None
            and calculation["available_minutes"] is not None
            and not any(gap["start"] <= start < end <= gap["end"] for gap in gaps)
        )
        differences.append(
            {
                "task_id": task["task_id"],
                "goal_id": task["goal_id"],
                "title": task["title"],
                "goal_title": task["goal_title"],
                "status": task["status"],
                "before_date": calculation["local_date"],
                "after_date": calculation["local_date"],
                "before_minutes": task["planned_minutes"],
                "after_minutes": task["planned_minutes"],
                "locked": task.get("locked", False),
                "start_minute": start,
                "end_minute": end,
                "clock_conflict": clock_conflict,
            }
        )
    return {
        "planned_minutes": planned,
        "timing_state": calculation["state"],
        "deficit_minutes": deficit,
        "clock_conflicts": sum(item["clock_conflict"] for item in differences),
        "tasks": differences,
    }


def availability_in(connection) -> list:
    """The confirmed Action holds the explanation for each derived date."""
    settings = settings_in(connection)
    fingerprint = settings_digest(settings)
    tasks = planned_tasks_in(connection)
    rows = connection.execute(
        "SELECT d.*,a.result_json FROM availability_days d LEFT JOIN actions a "
        "ON d.source='derived_windows:'||a.id ORDER BY d.local_date"
    )
    results, cache = [], {}
    for row in rows:
        calculation = None
        freshness = None
        if row["result_json"]:
            if row["source"] not in cache:
                saved = json.loads(row["result_json"])
                cache[row["source"]] = (
                    saved["settings_digest"],
                    {item["local_date"]: item for item in saved["calculations"]},
                )
            old_digest, calculations = cache[row["source"]]
            calculation = calculations[row["local_date"]]
            freshness = "current" if old_digest == fingerprint else "settings_changed"
        current = calculate_day(settings, date.fromisoformat(row["local_date"]))
        results.append(
            {
                "local_date": row["local_date"],
                "timezone": row["timezone"],
                "available_minutes": row["available_minutes"],
                "budget_mode": "derived_windows" if calculation else "manual_net",
                "calculation": calculation,
                "freshness": freshness,
                "assessment": assess(
                    current, tasks.get(row["local_date"], []), row["available_minutes"]
                ),
            }
        )
    return results


class BudgetService:
    def __init__(self, service):
        self.service = service

    def option(self, connection, period: BudgetRange) -> dict:
        if period.from_date < local_today():
            raise AppError("PAST_BUDGET_RANGE", "请从今天或未来日期预览，历史预算保留。")
        settings = settings_in(connection)
        previous = {
            row["local_date"]: row["available_minutes"]
            for row in connection.execute(
                "SELECT * FROM availability_days WHERE timezone='Asia/Shanghai'"
            )
        }
        tasks = planned_tasks_in(connection)
        calculations, days, budgets = [], [], []
        for offset in range((period.until_date - period.from_date).days + 1):
            day = period.from_date + timedelta(days=offset)
            calculation = calculate_day(settings, day)
            calculations.append(calculation)
            proposed = calculation["available_minutes"]
            old = previous.get(str(day))
            if proposed is not None:
                budgets.append({"local_date": str(day), "available_minutes": proposed})
            days.append(
                {
                    **calculation,
                    "previous_minutes": old,
                    "effective_minutes": old if proposed is None else proposed,
                    **assess(
                        calculation, tasks.get(str(day), []), old if proposed is None else proposed
                    ),
                }
            )
        changes = {
            **period.model_dump(mode="json"),
            "settings_digest": settings_digest(settings),
            "impact_digest": digest(days),
            "calculations": calculations,
            "availability_days": budgets,
        }
        unresolved = [
            item["local_date"]
            for item in days
            if item["tasks"]
            and (
                item["available_minutes"] is None
                or item["deficit_minutes"]
                or item["clock_conflicts"]
            )
        ]
        return {
            "option_id": identifier(),
            "payload_digest": digest(changes),
            "changes": changes,
            "impact": {
                "days": days,
                "adoptable_days": len(budgets),
                "unknown_days": len(days) - len(budgets),
                "changed_days": sum(
                    item["previous_minutes"] != item["available_minutes"]
                    for item in days
                    if item["available_minutes"] is not None
                ),
                "unresolved_days": unresolved,
                "plans_changed": False,
            },
            "assumptions": [
                "计算只采用已保存的投入窗口、上限和启用来源，不采用未保存的建议值。",
                "新预算从窗口计算，与旧净预算比较，不重复从旧值扣课。",
                "未知日期保留原预算；只采用可计算日期。",
                "任务日期、分钟、锁定、期限和完成状态保持原样；列出的冲突仍需调整。",
            ],
        }

    def preview(self, key: str, body: CreateBudgetProposal) -> dict:
        period = BudgetRange(from_date=body.from_date, until_date=body.until_date)

        def apply(connection, _action_id, current):
            option = self.option(connection, period)
            if body.replaces_proposal_id:
                old = self.service.get_proposal(connection, str(body.replaces_proposal_id))
                if (
                    old["kind"] != "time_budget"
                    or old["base_revision"] != current
                    or old["state"] not in {"pending", "needs_input", "expired"}
                ):
                    raise AppError(
                        "BUDGET_PREVIEW_UNSUPPORTED", "原预算预览已处理，请退出后重新生成。", 409
                    )
                connection.execute(
                    "UPDATE proposals SET state='superseded' WHERE id=?", (old["id"],)
                )
            missing = [] if option["changes"]["availability_days"] else ["calculable_dates"]
            return {
                "proposal": self.service.store_proposal(
                    connection, "time_budget", current, [option], missing
                )
            }

        return self.service.command(
            key,
            "/api/time-budget-proposals",
            body.model_dump(mode="json"),
            "time_budget_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id: str, changes: dict) -> dict:
        period = BudgetRange.model_validate(
            {key: changes[key] for key in ("from_date", "until_date")}
        )
        rebuilt = self.option(connection, period)
        if rebuilt["payload_digest"] != digest(changes) or not changes["availability_days"]:
            raise AppError("PROPOSAL_CONTENT_CHANGED", "预算计算依据已变化，请重新生成预览。", 409)
        for day in changes["availability_days"]:
            connection.execute(
                "INSERT INTO availability_days VALUES (?, 'Asia/Shanghai', ?, ?) "
                "ON CONFLICT(local_date,timezone) DO UPDATE SET "
                "available_minutes=excluded.available_minutes,source=excluded.source",
                (day["local_date"], day["available_minutes"], "derived_windows:" + action_id),
            )
        return {
            "action_id": action_id,
            "budget_dates": [day["local_date"] for day in changes["availability_days"]],
            "unresolved_days": rebuilt["impact"]["unresolved_days"],
            "plans_changed": False,
            "settings_digest": changes["settings_digest"],
            "calculations": [
                day for day in changes["calculations"] if day["available_minutes"] is not None
            ],
        }
