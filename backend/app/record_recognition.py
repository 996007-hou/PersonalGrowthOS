"""Conservative local suggestions; never infer completion or persist analysis."""

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from backend.app.errors import AppError
from backend.app.record_models import RecordFact
from backend.app.record_service import record_in, require_current
from backend.app.service import revision

NUMBER = r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百]+)"
DURATION = re.compile(
    rf"(?P<half>半小时)|(?P<h>{NUMBER})(?:个)?(?P<extra>半)?小时"
    rf"(?:\s*(?P<m>{NUMBER})分钟)?|(?P<only>{NUMBER})分钟"
)
UNCERTAIN = re.compile(
    r"预计|计划|打算|准备|大约|大概|可能|至少|最多|不到|超过|差不多|左右|明天|后天|希望|目标|约|[~～至到或–-]"
)
DIGITS = {
    letter: value
    for value, letters in enumerate(
        ["零〇", "一", "二两", "三", "四", "五", "六", "七", "八", "九"]
    )
    for letter in letters
}


def number(text):
    try:
        return Decimal(text)
    except InvalidOperation:
        result, pending = 0, 0
        for letter in text:
            if letter in DIGITS:
                pending = DIGITS[letter]
            elif letter in {"十", "百"}:
                result += (pending or 1) * (10 if letter == "十" else 100)
                pending = 0
        return Decimal(result + pending)


def suggested_minutes(text, warnings, evidence):
    matches = list(DURATION.finditer(text))
    if len(matches) == 1:
        match = matches[0]
        prefix = re.sub(r"\d{4}-\d{1,2}-\d{1,2}", "", text[: match.start()])
        context = prefix[-12:] + text[match.end() : match.end() + 3]
        # Remove the numeric expression before testing punctuation and estimate markers.
        if UNCERTAIN.search(context) or re.search(
            r"没(?:有)?(?:学|练|做|用|花)?[^，。；]{0,6}$",
            text[max(0, match.start() - 10) : match.start()],
        ):
            warnings.append("原文用时带有估计、范围或否定，实际分钟请手动核对。")
            return None
        value = (
            Decimal(30)
            if match["half"]
            else (
                number(match["only"])
                if match["only"]
                else (number(match["h"]) + (Decimal("0.5") if match["extra"] else 0)) * 60
                + (number(match["m"]) if match["m"] else 0)
            )
        )
        if value != value.to_integral_value() or not 0 <= value <= 1440:
            warnings.append("用时不能直接表示为0–1440整数分钟，请手动核对或拆分记录。")
            return None
        evidence.append({"field": "duration_minutes", "text": match[0], "value": int(value)})
        return int(value)
    if (
        not matches
        and re.search(r"(?:今天|当天)?(?:没有|没)(?:学习|练习)[。！!，,\s]*$", text)
        and not UNCERTAIN.search(text)
    ):
        evidence.append({"field": "duration_minutes", "text": "明确陈述没有学习或练习", "value": 0})
        return 0
    warnings.append(
        "有多处用时，不能自动合并。" if matches else "没有识别到明确的实际用时，可留空或手动补充。"
    )
    return None


def suggested_date(record, warnings, evidence):
    text, choices = record["raw_text"], []
    anchor = (
        datetime.fromisoformat(record["captured_at"])
        .astimezone(timezone(timedelta(hours=8)))
        .date()
    )
    dates = re.finditer(r"(?<!\d)(\d{4})[-年](\d{1,2})[-月](\d{1,2})(?:日)?(?!\d)", text)
    for match in dates:
        try:
            value = date(*(int(part) for part in match.groups())).isoformat()
            choices.append((value, match[0]))
        except ValueError:
            warnings.append("原文中的日期无效，请手动核对。")
    for word, delta in (("今天", 0), ("昨天", 1), ("前天", 2)):
        if word in text:
            choices.append(((anchor - timedelta(days=delta)).isoformat(), word))
    if len({item[0] for item in choices}) > 1:
        warnings.append("原文涉及不同日期，不能合为一次行动，请手动核对。")
        return None
    if choices:
        value, excerpt = choices[0]
        if any(item[1] in {"今天", "昨天", "前天"} for item in choices):
            warnings.append("相对日期按这条记录的保存日解释，请核对。")
        evidence.append({"field": "occurred_on", "text": excerpt, "value": value})
        return value
    if re.search(r"\d{1,2}月\d{1,2}日", text):
        warnings.append("原文没有明确年份，保留填写日期，请核对。")
    return record["occurred_on"]


def suggest(connection, record):
    return suggest_snapshot(record, recognition_context(connection))


def recognition_context(connection):
    return {
        "revision": revision(connection),
        "goals": [
            dict(row)
            for row in connection.execute("SELECT id,title FROM goals WHERE status!='archived'")
        ],
        "tasks": [
            dict(row)
            for row in connection.execute(
                "SELECT t.id,t.goal_id,t.title FROM tasks t JOIN goals g ON g.id=t.goal_id "
                "WHERE t.status!='dropped' AND g.status!='archived'"
            )
        ],
    }


def suggest_snapshot(record, context):
    warnings, evidence = [], []
    text = record["raw_text"]
    fact = {
        "statement": text.strip(),
        "occurred_on": suggested_date(record, warnings, evidence),
        "timezone": "Asia/Shanghai",
        "duration_minutes": suggested_minutes(text, warnings, evidence),
        "goal_id": None,
        "task_id": None,
        "task_status": "keep",
    }
    goals = [dict(row) for row in context["goals"] if row["title"].casefold() in text.casefold()]
    tasks = [dict(row) for row in context["tasks"] if row["title"].casefold() in text.casefold()]
    candidates = {item["id"] for item in goals} | {item["goal_id"] for item in tasks}
    if len(candidates) == 1:
        fact["goal_id"] = candidates.pop()
        if len(tasks) == 1:
            fact["task_id"] = tasks[0]["id"]
            evidence.append(
                {"field": "task_id", "text": tasks[0]["title"], "value": fact["task_id"]}
            )
        elif len(tasks) > 1:
            warnings.append("原文匹配多个任务，请亲自选择关联。")
        if goals:
            evidence.append(
                {"field": "goal_id", "text": goals[0]["title"], "value": fact["goal_id"]}
            )
    else:
        warnings.append("目标或任务不明确，请选择关联或保持不关联。")
    warnings.append("任务状态保持原样；完成与掌握请亲自确认。")
    return {
        "mode": "local_rules",
        "fact": RecordFact.model_validate(fact).model_dump(mode="json"),
        "evidence": evidence,
        "warnings": warnings,
        "revision": context["revision"],
    }


def analyze(service, record_id, body):
    with service.database.read() as connection:
        if body.expected_revision != revision(connection):
            raise AppError("REVISION_CONFLICT", "记录数据已变化，请重新读取后识别。", 409)
        record = record_in(connection, record_id)
        require_current(record)
        if record["confirmed_fact"]:
            raise AppError(
                "RECORD_ALREADY_CONFIRMED", "已核对记录无需重复识别，修改原文请保存新版本。", 409
            )
        return suggest(connection, record)
