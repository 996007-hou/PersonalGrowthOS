"""Time-source persistence and fixed-calendar reads, using existing command transactions."""

import json
from datetime import date, timedelta
from pathlib import Path

from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.service import canonical, digest, identifier, revision
from backend.app.time_models import CreateTimeProposal, TimeDraft, bounded_range


def user_week_preset() -> dict:
    return json.loads(
        Path(__file__).with_name("fixtures").joinpath("user-week7.json").read_text("utf-8")
    )


def settings_in(connection) -> dict:
    profile = connection.execute("SELECT settings_json FROM time_profiles WHERE id=1").fetchone()
    sources = []
    for row in connection.execute("SELECT * FROM time_sources ORDER BY rowid"):
        rules = [
            json.loads(item[0])
            for item in connection.execute(
                "SELECT definition_json FROM time_rules WHERE source_id=? ORDER BY rowid",
                (row["id"],),
            )
        ]
        sources.append(
            {
                "source_id": row["id"],
                "origin_key": row["origin_key"],
                "name": row["name"],
                "kind": row["kind"],
                "enabled": bool(row["enabled"]),
                "from_date": row["coverage_from"],
                "until_date": row["coverage_until"],
                "requires_coverage": bool(row["requires_coverage"]),
                "origin": row["origin"],
                "notes": json.loads(row["notes_json"]),
                "rules": rules,
            }
        )
        imported = connection.execute(
            "SELECT state_json FROM calendar_imports WHERE source_id=?", (row["id"],)
        ).fetchone()
        if imported:
            state = json.loads(imported[0])
            sources[-1]["calendar"] = {
                key: state[key]
                for key in ("events", "coverage_ranges", "content_digest", "floating_timezone")
            }
    return {
        "profile": json.loads(profile[0]) if profile else None,
        "sources": sources,
        "revision": revision(connection),
        "budget_mode": "per_date"
        if connection.execute(
            "SELECT 1 FROM availability_days WHERE source LIKE 'derived_windows:%' LIMIT 1"
        ).fetchone()
        else "manual_net",
    }


def validate_existing(connection, draft: TimeDraft) -> list[dict]:
    saved = settings_in(connection)["sources"]
    existing = {item["source_id"]: item for item in saved}
    proposed = {str(source.source_id) for source in draft.sources if source.source_id}
    if existing.keys() - proposed:
        raise AppError("SOURCE_REMOVAL_UNSUPPORTED", "请保留已有来源；可取消勾选停用。")
    for source in draft.sources:
        if source.source_id and str(source.source_id) not in existing:
            raise AppError("NOT_FOUND", "时间来源已不存在，请刷新。", 404)
        if any(
            item["origin_key"] == source.origin_key and item["source_id"] != str(source.source_id)
            for item in saved
            if source.origin_key
        ):
            raise AppError("DUPLICATE_SOURCE", "同一课表已保存，请更新已有来源。", 409)
        original = existing.get(str(source.source_id))
        proposed_source = source.model_dump(mode="json")
        if proposed_source["calendar"] is None:
            proposed_source.pop("calendar")
        if source.calendar and (not original or "calendar" not in original):
            raise AppError("CALENDAR_READ_ONLY", "日历内容须通过文件导入预览保存。")
        if original and "calendar" in original:
            # Import metadata and coverage can only be changed through import confirmation.
            for field in ("name", "enabled"):
                proposed_source[field] = original[field]
            if proposed_source != original:
                raise AppError(
                    "CALENDAR_READ_ONLY", "导入来源只可在这里改名或停用；日程更新请导入文件。"
                )
    return saved


def apply_settings(connection, action_id: str, changes: dict) -> dict:
    draft = TimeDraft.model_validate(changes)
    validate_existing(connection, draft)
    now = utc_now()
    if draft.profile:
        connection.execute(
            "INSERT INTO time_profiles VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE "
            "SET settings_json=excluded.settings_json, updated_at=excluded.updated_at",
            (canonical(draft.profile.model_dump(mode="json")), now),
        )
    else:
        connection.execute("DELETE FROM time_profiles WHERE id=1")
    ids = []
    for source in draft.sources:
        source_id = str(source.source_id) if source.source_id else identifier()
        ids.append(source_id)
        connection.execute(
            "INSERT INTO time_sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET origin_key=excluded.origin_key,name=excluded.name,"
            "kind=excluded.kind,enabled=excluded.enabled,coverage_from=excluded.coverage_from,"
            "coverage_until=excluded.coverage_until,requires_coverage=excluded.requires_coverage,"
            "origin=excluded.origin,notes_json=excluded.notes_json,updated_at=excluded.updated_at",
            (
                source_id,
                source.origin_key,
                source.name,
                source.kind,
                int(source.enabled),
                str(source.from_date),
                str(source.until_date),
                int(source.requires_coverage),
                source.origin,
                canonical(source.notes),
                now,
            ),
        )
        previous = {
            row["rule_key"]: row["id"]
            for row in connection.execute(
                "SELECT id,rule_key FROM time_rules WHERE source_id=?", (source_id,)
            )
        }
        connection.execute("DELETE FROM time_rules WHERE source_id=?", (source_id,))
        for rule in source.rules:
            connection.execute(
                "INSERT INTO time_rules VALUES (?, ?, ?, ?)",
                (
                    previous.get(rule.rule_key) or identifier(),
                    source_id,
                    rule.rule_key,
                    canonical(rule.model_dump(mode="json")),
                ),
            )
    return {
        "action_id": action_id,
        "source_ids": ids,
        "budget_mode": settings_in(connection)["budget_mode"],
        "availability_changed": False,
        "plans_changed": False,
    }


def occurs(rule: dict, day: date) -> bool:
    start, end = date.fromisoformat(rule["from_date"]), date.fromisoformat(rule["until_date"])
    anchor = start - timedelta(days=start.weekday())
    return (
        rule["active"]
        and start <= day <= end
        and day.weekday() in rule["days"]
        and ((day - anchor).days // 7) % rule["interval"] == 0
        and str(day) not in rule["excluded_dates"]
    )


def coverage_known(source: dict, day: date) -> bool:
    if not source["requires_coverage"]:
        return True
    if source.get("calendar"):
        return any(
            item["from_date"] <= str(day) <= item["until_date"]
            for item in source["calendar"]["coverage_ranges"]
        )
    return source["from_date"] <= str(day) <= source["until_date"]


def imported_day_events(source: dict, day: date) -> list:
    return [
        {
            **event,
            "rule_key": event["instance_key"],
            "days": [day.weekday()],
            "from_date": event["local_date"],
            "until_date": event["local_date"],
            "interval": 1,
            "active": True,
            "excluded_dates": [],
            "teacher": "",
            "week_label": "",
            "periods": [],
            "review_notes": [],
            "source_id": source["source_id"],
            "kind": source["kind"],
        }
        for event in source.get("calendar", {}).get("events", [])
        if event["local_date"] == str(day)
    ]


def planned_tasks_in(connection) -> dict:
    """Overlay current task state on immutable, date-level plan allocations."""
    tasks = {
        row["id"]: dict(row) for row in connection.execute("SELECT id,title,status FROM tasks")
    }
    days = {}
    for row in connection.execute(
        "SELECT g.id,g.title,g.status,p.snapshot_json FROM goals g JOIN plan_versions p "
        "ON p.id=g.current_plan_version_id WHERE g.status IN ('active','completed')"
    ):
        for allocation in json.loads(row["snapshot_json"])["allocations"]:
            task = tasks[allocation["task_id"]]
            item = {
                **allocation,
                "title": task["title"],
                "status": task["status"],
                "goal_id": row["id"],
                "goal_title": row["title"],
                "goal_status": row["status"],
            }
            days.setdefault(allocation["local_date"], []).append(item)
    for items in days.values():
        items.sort(key=lambda item: (item["order"], item["goal_id"], item["task_id"]))
    return days


def calendar_in(connection, start: date, end: date) -> dict:
    from backend.app.budget_service import availability_in

    bounded_range(start, end)
    data = settings_in(connection)
    sources = [source for source in data["sources"] if source["enabled"]]
    tasks = planned_tasks_in(connection)
    budgets = {item["local_date"]: item for item in availability_in(connection)}
    days = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        events = []
        for source in sources:
            events.extend(imported_day_events(source, day))
            for rule in source["rules"]:
                overnight = rule["end"] <= rule["start"]
                base = {**rule, "source_id": source["source_id"], "kind": source["kind"]}
                if occurs(rule, day):
                    events.append(
                        {**base, "start": rule["start"], "end": 1440 if overnight else rule["end"]}
                    )
                if overnight and rule["end"] and occurs(rule, day - timedelta(days=1)):
                    events.append({**base, "start": 0, "end": rule["end"]})
        unknown = [source["name"] for source in sources if not coverage_known(source, day)]
        days.append(
            {
                "local_date": str(day),
                "events": sorted(events, key=lambda item: item["start"]),
                "tasks": tasks.get(str(day), []),
                "coverage_known": not unknown,
                "unknown_sources": unknown,
                "budget": budgets.get(str(day)),
            }
        )
    return {
        "items": days,
        "task_dates": sorted(tasks),
        "revision": data["revision"],
        "budget_mode": data["budget_mode"],
    }


class TimeService:
    def __init__(self, service):
        self.service = service

    def settings(self):
        with self.service.database.read() as connection:
            return settings_in(connection)

    def calendar(self, start, end):
        try:
            with self.service.database.read() as connection:
                return calendar_in(connection, start, end)
        except ValueError as error:
            raise AppError("VALIDATION_ERROR", "日期范围需为 1–366 天。") from error

    def preview(self, key: str, body: CreateTimeProposal):
        changes = body.model_dump(mode="json", exclude={"expected_revision"})
        for source in changes["sources"]:
            if source["calendar"] is None:
                source.pop("calendar")

        def apply(connection, _action_id, current):
            saved = validate_existing(connection, body)
            existing = {item["source_id"]: item for item in saved}
            rows = [
                {
                    "name": source["name"],
                    "change": "added"
                    if not source["source_id"]
                    else "unchanged"
                    if source == existing[source["source_id"]]
                    else "updated",
                    "enabled": source["enabled"],
                    "rule_count": len(source["rules"]),
                    "active_rule_count": sum(rule["active"] for rule in source["rules"]),
                    "event_count": len(source.get("calendar", {}).get("events", [])),
                }
                for source in changes["sources"]
            ]
            option = {
                "option_id": identifier(),
                "changes": changes,
                "payload_digest": digest(changes),
                "impact": {
                    "sources": rows,
                    "profile_changed": changes["profile"] != settings_in(connection)["profile"],
                    "availability_changed": False,
                    "plans_changed": False,
                },
                "assumptions": [
                    "只保存时间来源与偏好，不替换已确认净预算和计划。",
                    "保存后可另行预览日期预算；任务挪动需单独核对。",
                ],
            }
            return {
                "proposal": self.service.store_proposal(
                    connection, "time_settings", current, [option]
                )
            }

        return self.service.command(
            key,
            "/api/time-proposals",
            body.model_dump(mode="json"),
            "time_settings_preview",
            apply,
            expected_revision=body.expected_revision,
        )
