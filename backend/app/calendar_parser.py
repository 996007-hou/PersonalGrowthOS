"""Bounded RFC 5545 parsing/expansion. UID identity is never inferred from titles."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import recurring_ical_events
from icalendar import Calendar, Event

from backend.app.errors import AppError
from backend.app.service import digest

SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_EVENTS = 5000


def invalid(message, code="CALENDAR_INVALID"):
    raise AppError(code, message)


def datetime_key(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat() if value.tzinfo else value.isoformat()
    return value.isoformat()


def component_key(event):
    uid = str(event.get("UID", ""))
    if not uid or len(uid) > 512:
        invalid("每条日程需要有效的 UID，不能按课程名称猜测更新。")
    recurrence = event.get("RECURRENCE-ID")
    return digest([uid, datetime_key(recurrence.dt) if recurrence else "master"])


def version(event):
    sequence = int(event.get("SEQUENCE", 0))
    if sequence < 0:
        invalid("日程版本 SEQUENCE 不能小于零。")
    stamps = [event.get(key) for key in ("DTSTAMP", "LAST-MODIFIED")]
    stamp = max((datetime_key(item.dt) for item in stamps if item), default="")
    return sequence, stamp


def normalize_times(event, calendar, floating):
    for key in ("DTSTART", "DTEND", "RECURRENCE-ID", "EXDATE", "RDATE"):
        properties = event.get(key)
        for prop in properties if isinstance(properties, list) else [properties]:
            if prop is None:
                continue
            tzid = prop.params.get("TZID")
            if tzid:
                try:
                    ZoneInfo(str(tzid))
                except ZoneInfoNotFoundError:
                    if not any(
                        str(zone.get("TZID")) == str(tzid) for zone in calendar.walk("VTIMEZONE")
                    ):
                        invalid(f"无法识别时区 {tzid}，请重新导出有效时区。", "CALENDAR_TIMEZONE")
            dates = prop.dts if hasattr(prop, "dts") else [prop]
            for item in dates:
                value = item.dt
                if isinstance(value, tuple):
                    invalid("暂不支持 RDATE 的 PERIOD 写法，请导出明确起止日程。")
                if isinstance(value, datetime):
                    if value.second or value.microsecond:
                        invalid("日程起止需要精确到整分钟，请核对文件中的秒数。")
                    if value.tzinfo is None:
                        if tzid:
                            invalid(f"文件中的时区 {tzid} 无法解析。", "CALENDAR_TIMEZONE")
                        if not floating:
                            invalid(
                                "文件含未标时区的时间，请选择按上海时间或 UTC 解释后重新预览。",
                                "FLOATING_TIMEZONE_REQUIRED",
                            )
                        item.dt = value.replace(tzinfo=ZoneInfo(floating))
                        if floating != "UTC":
                            prop.params["TZID"] = floating
    recurrence = event.get("RECURRENCE-ID")
    if recurrence and recurrence.params.get("RANGE"):
        invalid("暂不支持 THISANDFUTURE，请导出逐次调课或更新整个循环规则。")
    rule = event.get("RRULE")
    if rule:
        frequency = str(rule.get("FREQ", [""])[0])
        if frequency in {"SECONDLY", "MINUTELY"} or rule.get("BYSECOND") or rule.get("BYMINUTE"):
            invalid("该循环过于密集，请改用按小时、天或周的日程。")
        if len(rule.get("BYHOUR", [])) > 24 or int(rule.get("INTERVAL", [1])[0]) < 1:
            invalid("循环间隔或时刻列表无效。")
        # A floating DTSTART with a floating UNTIL has to be interpreted together.
        until = rule.get("UNTIL", [])
        if until and isinstance(until[0], datetime) and until[0].tzinfo is None and floating:
            rule["UNTIL"] = [until[0].replace(tzinfo=ZoneInfo(floating)).astimezone(UTC)]


def parse_file(content, floating):
    try:
        calendar = Calendar.from_ical(content.encode("utf-8"))
        if calendar.name != "VCALENDAR" or str(calendar.get("VERSION")) != "2.0":
            invalid("请提供有效的 iCalendar 2.0 日历文件。")
        if calendar.errors:
            invalid("日历文件格式不完整，请重新导出。")
        events = calendar.walk("VEVENT")
        if len(events) > 1000:
            invalid("文件超过 1000 条日程规则，请缩小导出范围。", "CALENDAR_LIMIT")
        components = {}
        for event in events:
            if event.errors:
                invalid("有日程字段无法解析，请重新导出文件。")
            normalize_times(event, calendar, floating)
            cancelled = (
                str(event.get("STATUS", "")) == "CANCELLED"
                or str(calendar.get("METHOD", "")) == "CANCEL"
            )
            if cancelled:
                event["STATUS"] = "CANCELLED"
            if not event.get("DTSTART") and not cancelled:
                invalid("日程缺少开始时间。")
            if event.get("DTSTART"):
                start = event.decoded("DTSTART")
                end = event.get("DTEND")
                duration = event.get("DURATION")
                if isinstance(start, datetime) and not end and not duration and not cancelled:
                    invalid("计时日程缺少结束时间或时长。")
                finish = end.dt if end else start + (duration.dt if duration else timedelta(days=1))
                if isinstance(finish, datetime) and (finish.second or finish.microsecond):
                    invalid("日程时长需要精确到整分钟，请核对文件中的秒数。")
                if type(start) is not type(finish) or finish <= start:
                    invalid("日程结束时间必须晚于开始，且日期和时间格式要一致。")
                if (finish - start).days > 366:
                    invalid("单次日程超过 366 天，请缩小范围。", "CALENDAR_LIMIT")
            key = component_key(event)
            record = {
                "uid": str(event["UID"]),
                "version": list(version(event)),
                "ical": event.to_ical().decode("utf-8"),
            }
            previous = components.get(key)
            if (
                previous
                and previous["version"] == record["version"]
                and previous["ical"] != record["ical"]
            ):
                invalid(
                    "文件中同一日程的相同版本包含不同内容，请核对导出文件。",
                    "CALENDAR_VERSION_CONFLICT",
                )
            if not previous or record["version"] >= previous["version"]:
                components[key] = record
        zones = {
            str(zone["TZID"]): zone.to_ical().decode("utf-8") for zone in calendar.walk("VTIMEZONE")
        }
        return components, zones
    except AppError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError) as error:
        raise AppError(
            "CALENDAR_INVALID", "日历时间或循环规则无法解析，请核对后重新导出。"
        ) from error


def expand(components, zones, from_date, until_date, uids):
    start = datetime.combine(from_date, time(), SHANGHAI)
    finish = datetime.combine(until_date + timedelta(days=1), time(), SHANGHAI)
    result = {}
    try:
        for uid in sorted(uids):
            calendar = Calendar()
            calendar.add("VERSION", "2.0")
            for value in zones.values():
                calendar.add_component(Calendar.from_ical(value))
            components_for_uid = [
                Event.from_ical(item["ical"]) for item in components.values() if item["uid"] == uid
            ]
            master = next(
                (event for event in components_for_uid if not event.get("RECURRENCE-ID")), None
            )
            if master and str(master.get("STATUS", "")) == "CANCELLED":
                continue
            cancellations = {
                datetime_key(event.decoded("RECURRENCE-ID"))
                for event in components_for_uid
                if event.get("RECURRENCE-ID") and str(event.get("STATUS", "")) == "CANCELLED"
            }
            for event in components_for_uid:
                # Libraries need a start to expand overrides; a cancellation's RID is enough.
                if not event.get("DTSTART"):
                    if not event.get("RECURRENCE-ID"):
                        continue
                    event.add("DTSTART", event.decoded("RECURRENCE-ID"))
                event_start = event.decoded("DTSTART")
                event_day = event_start.date() if isinstance(event_start, datetime) else event_start
                if event.get("RRULE") and abs((from_date - event_day).days) > 3660:
                    invalid("循环起点距导入范围超过十年，请缩小导出历史范围。", "CALENDAR_LIMIT")
                calendar.add_component(event)
            query = recurring_ical_events.of(calendar)
            for event in query.between(start, finish):
                if str(event.get("STATUS", "")) == "CANCELLED":
                    continue
                begins, ends = event.decoded("DTSTART"), event.decoded("DTEND")
                recurrence = event.decoded("RECURRENCE-ID", begins)
                if datetime_key(recurrence) in cancellations:
                    continue
                all_day = not isinstance(begins, datetime)
                begins = (
                    datetime.combine(begins, time(), SHANGHAI)
                    if all_day
                    else begins.astimezone(SHANGHAI)
                )
                ends = (
                    datetime.combine(ends, time(), SHANGHAI)
                    if all_day
                    else ends.astimezone(SHANGHAI)
                )
                if begins.second or ends.second or begins.microsecond or ends.microsecond:
                    invalid("转换后的日程有秒级时间，暂不能按整分钟安排。")
                if ends <= begins:
                    invalid("展开后的日程起止时间无效。")
                cursor = max(begins.date(), from_date)
                while cursor <= until_date and datetime.combine(cursor, time(), SHANGHAI) < ends:
                    day_start = datetime.combine(cursor, time(), SHANGHAI)
                    left, right = max(begins, day_start), min(ends, day_start + timedelta(days=1))
                    if right > left:
                        key = digest([uid, datetime_key(recurrence), str(cursor)])
                        result[key] = {
                            "instance_key": key,
                            "uid": uid,
                            "recurrence_id": datetime_key(recurrence),
                            "local_date": str(cursor),
                            "title": (str(event.get("SUMMARY", "")).strip() or "未命名日程")[:160],
                            "start": int((left - day_start).total_seconds() // 60),
                            "end": int((right - day_start).total_seconds() // 60),
                            "all_day": all_day,
                            "transparent": str(event.get("TRANSP", "OPAQUE")) == "TRANSPARENT",
                            "location": str(event.get("LOCATION", ""))[:500],
                        }
                        if len(result) > MAX_EVENTS:
                            invalid("展开结果超过 5000 项，请缩小日期范围。", "CALENDAR_LIMIT")
                    cursor += timedelta(days=1)
        return result
    except AppError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError) as error:
        raise AppError(
            "CALENDAR_INVALID", "循环展开失败，请核对循环结束、排除日期和调课时区。"
        ) from error
