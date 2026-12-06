"""Strict candidate model for the one DeepSeek response shape per purpose (R1). Owner: WorkBuddy.

The provider must never hand a loose object back to the local preview: every field is bounded, extra
fields are forbidden, integers must be real integers, and every goal/task association has to exist
in the material that was actually sent. Anything else is a definitive rejection, so the caller can
treat "no candidate" as the normal failure path while usage, if trustworthy, is still charged.
"""

import json
import re
from datetime import date
from typing import Any

from backend.app.errors import AppError

SUMMARY_LIMIT = 2000
TITLE_LIMIT = 160
TEXT_LIMIT = 2000
TASK_KEY_LIMIT = 64
MAX_TASKS = 20
MAX_FACTS = 5
MAX_LIST_ITEMS = 5
MAX_TASK_MINUTES = 43200
MAX_DAILY_MINUTES = 1440
MAX_FACT_MINUTES = 1440
PURPOSES = ("goal_plan", "record_facts", "recovery_plan")
CADENCES = ("once", "daily")
# Same contract as the local TaskDraft (models.py): keys are ASCII slugs; priority is an int 1-5.
TASK_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PRIORITY_RANGE = (1, 5)
STRATEGIES = ("earliest", "spread")


def invalid(reason: str) -> AppError:
    """Definitive, sanitized rejection: fixed code, never echoing the model text."""
    return AppError("AI_CANDIDATE_INVALID", reason, 422)


def load_candidate_object(text: str) -> dict[str, Any]:
    """Parse exactly one JSON object.

    Refuses markdown fences, trailing data, duplicate keys and NaN/Infinity, so a wrapped or padded
    answer can never pass as a candidate.
    """
    if not isinstance(text, str):
        raise invalid("候选内容不是文本。")
    stripped = text.strip()
    if not stripped or stripped[0] != "{" or stripped[-1] != "}":
        raise invalid("候选内容必须是单个JSON对象。")

    def unique(pairs):
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate field")
            result[key] = value
        return result

    try:
        value = json.loads(
            stripped,
            object_pairs_hook=unique,
            parse_constant=lambda constant: (_ for _ in ()).throw(ValueError(constant)),
        )
    except (ValueError, TypeError):
        raise invalid("候选内容不是合法JSON对象。") from None
    if not isinstance(value, dict):
        raise invalid("候选内容必须是单个JSON对象。")
    return value


def _fields(value: Any, expected: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise invalid(f"{label}必须是对象。")
    if set(value) != expected:
        raise invalid(f"{label}字段不符合约定。")
    return value


def _text(value: Any, limit: int, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise invalid(f"{label}必须是文本。")
    if not allow_empty and not value.strip():
        raise invalid(f"{label}不能为空。")
    if len(value) > limit:
        raise invalid(f"{label}超出长度上限。")
    return value


def _strict_int(value: Any, low: int, high: int, label: str) -> int:
    # bool is a subclass of int in Python, so it has to be excluded explicitly.
    if isinstance(value, bool) or not isinstance(value, int):
        raise invalid(f"{label}必须是整数。")
    if not low <= value <= high:
        raise invalid(f"{label}超出允许范围。")
    return value


def _list(value: Any, label: str, *, low: int = 0, high: int = MAX_LIST_ITEMS) -> list:
    if not isinstance(value, list):
        raise invalid(f"{label}必须是数组。")
    if not low <= len(value) <= high:
        raise invalid(f"{label}数量超出允许范围。")
    return value


def _text_list(value: Any, label: str, *, low: int = 0, high: int = MAX_LIST_ITEMS) -> list[str]:
    items = _list(value, label, low=low, high=high)
    return [_text(item, TEXT_LIMIT, f"{label}条目") for item in items]


def _selected(material: Any, name: str, key: str) -> dict[str, str]:
    """Collect the ids the material actually offered; anything else counts as a fabricated link."""
    if not isinstance(material, dict):
        return {}
    values = material.get(name)
    if not isinstance(values, list):
        return {}
    found: dict[str, str] = {}
    for item in values:
        if isinstance(item, dict) and isinstance(item.get(key), str):
            found[item[key]] = item.get("goal_id") if isinstance(item.get("goal_id"), str) else ""
    return found


def _goal_plan(payload: dict[str, Any], material: Any) -> dict[str, Any]:
    value = _fields(
        payload,
        {"kind", "summary", "title", "description", "success_criteria", "tasks"},
        "goal_plan",
    )
    if value["kind"] != "goal_plan":
        raise invalid("候选类型与请求不符。")
    tasks = _list(value["tasks"], "任务", low=1, high=MAX_TASKS)
    keys: list[str] = []
    seen: dict[str, list[str]] = {}
    for task in tasks:
        item = _fields(
            task,
            {"task_key", "title", "estimated_minutes", "priority", "depends_on", "cadence"},
            "任务",
        )
        key = item["task_key"]
        if not isinstance(key, str) or not TASK_KEY_PATTERN.match(key):
            raise invalid("任务标识只能是1至64个ASCII字母、数字、下划线或连字符。")
        if key in seen:
            raise invalid("任务标识重复。")
        _text(item["title"], TITLE_LIMIT, "任务标题")
        _strict_int(item["estimated_minutes"], 1, MAX_TASK_MINUTES, "任务估时")
        # Reuse the local draft contract instead of inventing a looser provider shape.
        _strict_int(item["priority"], *PRIORITY_RANGE, "任务优先级")
        if item["cadence"] not in CADENCES:
            raise invalid("任务节奏不在允许范围。")
        if item["cadence"] == "daily":
            _strict_int(item["estimated_minutes"], 1, MAX_DAILY_MINUTES, "每日任务估时")
        depends = _list(item["depends_on"], "依赖")
        if len({str(dep) for dep in depends}) != len(depends):
            raise invalid("依赖存在重复项。")
        if not all(isinstance(dep, str) for dep in depends):
            raise invalid("依赖必须是任务标识。")
        seen[key] = list(depends)
        keys.append(key)
    for key, depends in seen.items():
        for dep in depends:
            if dep == key:
                raise invalid("任务不能依赖自身。")
            if dep not in seen:
                raise invalid("依赖指向不存在的任务。")
    # Cycle check: every task must resolve to a leaf through its dependency edges.
    state: dict[str, int] = {}

    def visit(node: str) -> None:
        if state.get(node) == 1:
            raise invalid("任务依赖存在环。")
        if state.get(node) == 2:
            return
        state[node] = 1
        for child in seen[node]:
            visit(child)
        state[node] = 2

    for key in keys:
        visit(key)
    return value


def _record_facts(payload: dict[str, Any], material: Any) -> dict[str, Any]:
    value = _fields(
        payload,
        {"kind", "summary", "facts", "inferences", "unknowns"},
        "record_facts",
    )
    if value["kind"] != "record_facts":
        raise invalid("候选类型与请求不符。")
    goals = _selected(material, "goals", "id")
    tasks = _selected(material, "tasks", "id")
    facts = _list(value["facts"], "事实", low=1, high=MAX_FACTS)
    for fact in facts:
        item = _fields(
            fact,
            {"statement", "occurred_on", "duration_minutes", "goal_id", "task_id", "task_status"},
            "事实",
        )
        _text(item["statement"], TEXT_LIMIT, "事实陈述")
        if item["occurred_on"] is not None:
            if not isinstance(item["occurred_on"], str):
                raise invalid("日期必须是YYYY-MM-DD或null。")
            try:
                date.fromisoformat(item["occurred_on"])
            except ValueError:
                raise invalid("日期必须是YYYY-MM-DD或null。") from None
            if len(item["occurred_on"]) != 10:
                raise invalid("日期必须是YYYY-MM-DD或null。")
        if item["duration_minutes"] is not None:
            _strict_int(item["duration_minutes"], 0, MAX_FACT_MINUTES, "事实时长")
        goal_id, task_id = item["goal_id"], item["task_id"]
        if goal_id is not None:
            if not isinstance(goal_id, str) or goal_id not in goals:
                raise invalid("目标关联不在本次材料范围内。")
        if task_id is not None:
            if not isinstance(task_id, str) or task_id not in tasks:
                raise invalid("任务关联不在本次材料范围内。")
            if goal_id is None or tasks[task_id] != goal_id:
                raise invalid("任务关联与目标不一致。")
        if item["task_status"] != "keep":
            raise invalid("任务状态必须保持keep。")
    _text_list(value["inferences"], "推测")
    _text_list(value["unknowns"], "未知项")
    return value


def _recovery_plan(payload: dict[str, Any], _material: Any) -> dict[str, Any]:
    value = _fields(
        payload,
        {"kind", "summary", "explanations", "preferred_strategy", "caveats"},
        "recovery_plan",
    )
    if value["kind"] != "recovery_plan":
        raise invalid("候选类型与请求不符。")
    _text_list(value["explanations"], "解释", low=0)
    if value["preferred_strategy"] not in STRATEGIES:
        raise invalid("策略建议不在允许范围。")
    _text_list(value["caveats"], "注意事项", low=0)
    return value


def validate_candidate(purpose: str, payload: Any, material: Any) -> dict[str, Any]:
    """Return the validated candidate or raise a definitive `AI_CANDIDATE_INVALID`.

    ``material`` is the exact material dict that was sent, so goals/tasks the model invents can
    never reach the local preview. A record fact cannot link a task when the material did not offer
    any task list: the local flow only exposes goals today, and guessing would fabricate a link.
    """
    if purpose not in PURPOSES:
        raise invalid("用途不在允许范围。")
    if not isinstance(payload, dict):
        raise invalid("候选内容必须是对象。")
    if "summary" in payload:
        _text(payload["summary"], SUMMARY_LIMIT, "摘要", allow_empty=True)
    if purpose == "goal_plan":
        return _goal_plan(payload, material)
    if purpose == "record_facts":
        return _record_facts(payload, material)
    return _recovery_plan(payload, material)
