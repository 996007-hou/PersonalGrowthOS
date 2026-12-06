"""Import proposals and atomic confirmation; existing plans/budgets remain facts."""

import json
from datetime import date, datetime, timedelta

from icalendar import Event

from backend.app.calendar_import_models import ImportCalendar
from backend.app.calendar_parser import MAX_EVENTS, SHANGHAI, expand, invalid, parse_file
from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.service import canonical, digest, identifier
from backend.app.time_models import TimeSource, bounded_range
from backend.app.time_service import settings_in


def state_in(connection, source_id):
    row = connection.execute(
        "SELECT state_json FROM calendar_imports WHERE source_id=?", (source_id,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def metadata(state):
    return {
        key: state[key]
        for key in ("events", "coverage_ranges", "content_digest", "floating_timezone")
    }


def merge_coverage(ranges, start, end):
    pairs = [
        (date.fromisoformat(item["from_date"]), date.fromisoformat(item["until_date"]))
        for item in ranges
    ]
    pairs.append((start, end))
    merged = []
    for left, right in sorted(pairs):
        if merged and left <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
        else:
            merged.append((left, right))
    return [{"from_date": str(left), "until_date": str(right)} for left, right in merged]


def build(connection, body: ImportCalendar, target_id=None):
    file_hash = digest(body.content)
    saved = settings_in(connection)["sources"]
    auto_match = False
    if body.source_id:
        target_id = str(body.source_id)
    elif target_id is None:
        # Exact file identity only: similar names or dates never imply the same source.
        matches = [
            source
            for source in saved
            if (state := state_in(connection, source["source_id"]))
            and file_hash in state["file_hashes"]
        ]
        if matches:
            target_id = matches[0]["source_id"]
            auto_match = True
    target_id = target_id or identifier()
    before_source = next((item for item in saved if item["source_id"] == target_id), None)
    before = state_in(connection, target_id)
    if body.source_id and not before:
        raise AppError(
            "CALENDAR_SOURCE_REQUIRED",
            "请选择此前通过日历文件保存的来源。手工课表没有 UID，不能自动关联。",
        )
    if not before and len(saved) >= 20:
        raise AppError("CALENDAR_LIMIT", "最多保存 20 个时间来源，请更新已有来源。")
    if (
        before
        and before["floating_timezone"]
        and body.floating_timezone != before["floating_timezone"]
    ):
        invalid("更新时请沿用该来源已确认的浮动时间解释。", "CALENDAR_TIMEZONE")
    incoming, incoming_zones = parse_file(body.content, body.floating_timezone)
    for record in incoming.values():
        event = Event.from_ical(record["ical"])
        if (
            event.get("RECURRENCE-ID")
            and event.get("DTSTART")
            and str(event.get("STATUS", "")) != "CANCELLED"
        ):
            original, moved = event.decoded("RECURRENCE-ID"), event.decoded("DTSTART")
            original = (
                original.astimezone(SHANGHAI).date() if isinstance(original, datetime) else original
            )
            moved = moved.astimezone(SHANGHAI).date() if isinstance(moved, datetime) else moved
            if (body.from_date <= original <= body.until_date) != (
                body.from_date <= moved <= body.until_date
            ):
                invalid(
                    "调课跨出了所选范围，请把原日期和新日期一并纳入核对。", "CALENDAR_SCOPE_CHANGE"
                )
    components = dict(before["components"]) if before else {}
    zones = dict(before["zones"]) if before else {}
    for tzid, value in incoming_zones.items():
        if tzid in zones and zones[tzid] != value:
            invalid(
                "同一来源的时区定义已变化，原范围不能静默重解释；请另建来源核对。",
                "CALENDAR_TIMEZONE",
            )
        zones[tzid] = value
    for key, value in incoming.items():
        previous = components.get(key)
        if previous:
            if value["version"] < previous["version"]:
                invalid("文件包含旧版本日程，请使用最新导出文件。", "CALENDAR_OLD_VERSION")
            if value["version"] == previous["version"] and value["ical"] != previous["ical"]:
                invalid(
                    "相同 UID 与版本的内容不同，请更新 SEQUENCE 或导出时间后重试。",
                    "CALENDAR_VERSION_CONFLICT",
                )
        components[key] = value
    if len(components) > 1000:
        invalid("这个来源累计超过 1000 条规则，请缩小文件范围。", "CALENDAR_LIMIT")
    uids = {item["uid"] for item in incoming.values()}
    expanded = expand(components, zones, body.from_date, body.until_date, uids)
    previous_events = {item["instance_key"]: item for item in before["events"]} if before else {}

    def inside(event):
        return str(body.from_date) <= event["local_date"] <= str(body.until_date)

    original_inside = {key: item for key, item in previous_events.items() if inside(item)}
    # Update only explicit UIDs in merge mode, and only the selected local-date range.
    after_events = {
        key: item
        for key, item in previous_events.items()
        if not inside(item) or (body.mode == "merge" and item["uid"] not in uids)
    }
    after_events.update(expanded)
    if len(after_events) > MAX_EVENTS:
        invalid("保存结果超过 5000 项，请拆成更小范围。", "CALENDAR_LIMIT")
    after_inside = {key: item for key, item in after_events.items() if inside(item)}
    rows = []
    counts = {key: 0 for key in ("added", "changed", "cancelled", "kept")}
    for key in original_inside.keys() | after_inside.keys():
        old, new = original_inside.get(key), after_inside.get(key)
        change = (
            "added" if not old else "cancelled" if not new else "kept" if old == new else "changed"
        )
        counts[change] += 1
        rows.append({"change": change, "before": old, "after": new})
    rows.sort(
        key=lambda row: (
            (row["after"] or row["before"])["local_date"],
            (row["after"] or row["before"])["start"],
            (row["after"] or row["before"])["instance_key"],
        )
    )
    coverage = before["coverage_ranges"] if before else []
    if body.complete_coverage:
        coverage = merge_coverage(coverage, body.from_date, body.until_date)
    earliest = (
        min(str(body.from_date), before_source["from_date"])
        if before_source
        else str(body.from_date)
    )
    latest = (
        max(str(body.until_date), before_source["until_date"])
        if before_source
        else str(body.until_date)
    )
    try:
        bounded_range(date.fromisoformat(earliest), date.fromisoformat(latest))
    except ValueError as error:
        raise AppError(
            "CALENDAR_LIMIT", "一个来源的累计范围最多 366 天，请另建新年度来源。"
        ) from error
    state = {
        "components": components,
        "zones": zones,
        "events": sorted(
            after_events.values(),
            key=lambda event: (event["local_date"], event["start"], event["instance_key"]),
        ),
        "coverage_ranges": coverage,
        "floating_timezone": body.floating_timezone,
        "file_hashes": list(dict.fromkeys([*(before["file_hashes"] if before else []), file_hash]))[
            -20:
        ],
    }
    state["content_digest"] = digest(
        {key: value for key, value in state.items() if key != "file_hashes"}
    )
    source = {
        "source_id": target_id,
        "origin_key": before_source["origin_key"] if before_source else "ics:" + target_id,
        "name": before_source["name"] if auto_match else body.name,
        "kind": before_source["kind"] if before_source else body.kind,
        "enabled": before_source["enabled"] if before_source else True,
        "from_date": earliest,
        "until_date": latest,
        "requires_coverage": True,
        "origin": "日历文件导入",
        "notes": [],
        "rules": [],
        "calendar": metadata(state),
    }
    source = TimeSource.model_validate(source).model_dump(mode="json")
    changes = {
        "input": body.model_dump(mode="json"),
        "target_source_id": target_id,
        "source": source,
        "state": state,
        "before_digest": digest([before_source, before]),
    }
    # Cache-only updates are worth confirming too, so old revisions cannot overwrite later.
    effective = (source != before_source or state != before) and bool(
        before or expanded or body.complete_coverage
    )
    impact = {
        "source": {"source_id": target_id, "name": source["name"], "existing": before is not None},
        "from_date": str(body.from_date),
        "until_date": str(body.until_date),
        "mode": body.mode,
        "complete_coverage": body.complete_coverage,
        "recognized": len(expanded),
        "counts": counts,
        "rows": rows,
        "outside_kept": len(previous_events) - len(original_inside),
        "availability_changed": False,
        "plans_changed": False,
        "cache_changed": effective
        and not any(counts[key] for key in ("added", "changed", "cancelled")),
    }
    return changes, impact, effective


class CalendarImportService:
    def __init__(self, service):
        self.service = service

    def preview(self, key, body):
        def apply(connection, _action_id, current):
            request = ImportCalendar.model_validate(
                body.model_dump(mode="json", exclude={"expected_revision", "replaces_proposal_id"})
            )
            changes, impact, effective = build(connection, request)
            previous = None
            if body.replaces_proposal_id:
                previous = self.service.get_proposal(connection, str(body.replaces_proposal_id))
                if previous["kind"] != "calendar_import" or previous["state"] not in {
                    "pending",
                    "needs_input",
                    "expired",
                }:
                    raise AppError(
                        "PROPOSAL_NOT_PENDING", "旧导入预览已处理，请退出后重新生成。", 409
                    )
            option = {
                "option_id": identifier(),
                "payload_digest": digest(changes),
                "changes": changes,
                "impact": impact,
                "assumptions": [
                    "只保存核对后的固定日程，目标与净预算分别确认。",
                    "未声明完整覆盖的空白日期仍待核对。",
                ],
            }
            proposed = self.service.store_proposal(
                connection,
                "calendar_import",
                current,
                [option],
                []
                if effective
                else [
                    "这份文件与已保存日程一致，无需再次保存。"
                    if impact["source"]["existing"]
                    else "所选范围未识别到日程，请核对文件与日期；原安排保持。"
                ],
            )
            if previous:
                connection.execute(
                    "UPDATE proposals SET state='superseded' WHERE id=?", (previous["id"],)
                )
            return {"proposal": proposed}

        return self.service.command(
            key,
            "/api/calendar-import-proposals",
            body.model_dump(mode="json"),
            "calendar_import_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id, changes):
        request = ImportCalendar.model_validate(changes["input"])
        rebuilt, _impact, effective = build(connection, request, changes["target_source_id"])
        # Exact-file auto detection must remain deterministic during the independent rebuild.
        if not request.source_id and state_in(connection, changes["target_source_id"]):
            rebuilt["source"]["name"] = changes["source"]["name"]
        if digest(rebuilt) != digest(changes) or not effective:
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "导入依据已变化或无有效更改，请重新预览。", 409
            )
        source, now = rebuilt["source"], utc_now()
        connection.execute(
            "INSERT INTO time_sources VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "name=excluded.name,coverage_from=excluded.coverage_from,coverage_until=excluded.coverage_until,updated_at=excluded.updated_at",
            (
                source["source_id"],
                source["origin_key"],
                source["name"],
                source["kind"],
                int(source["enabled"]),
                source["from_date"],
                source["until_date"],
                1,
                source["origin"],
                canonical(source["notes"]),
                now,
            ),
        )
        connection.execute(
            "INSERT INTO calendar_imports VALUES (?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
            "state_json=excluded.state_json,updated_at=excluded.updated_at",
            (source["source_id"], canonical(rebuilt["state"]), now),
        )
        return {
            "action_id": action_id,
            "source_id": source["source_id"],
            "availability_changed": False,
            "plans_changed": False,
        }
