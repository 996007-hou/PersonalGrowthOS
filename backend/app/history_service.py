"""Read-only action history and allocation-only, append-only compensation."""

import copy
import json
from datetime import date
from types import SimpleNamespace

from backend.app.adjustment_service import (
    allocations_by_task,
    date_capacities,
    load_inputs,
    validate_adjustment,
)
from backend.app.budget_service import calculate_day
from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.history_models import CreateCompensationProposal
from backend.app.recovery_service import (
    arrange_clocks,
    clock_cutoff,
    local_now,
    unfinished_past_dependencies,
    validate_clocks,
)
from backend.app.service import canonical, digest, identifier, revision

LABELS = {
    "goal_plan": "保存目标计划",
    "plan_adjustment": "调整安排",
    "plan_recovery": "恢复安排",
    "plan_compensation": "补偿安排",
    "daily_plan": "转换每日安排",
    "task_status": "核对任务状态",
    "goal_status": "目标验收或重开",
    "goal_delete": "移除目标",
    "goal_restore": "恢复目标",
    "save_record": "保存原文",
    "record_update": "核对成长记录",
    "record_revision": "替代原文",
    "milestone_change": "修改或验收阶段",
    "time_settings": "共享时间设置",
    "calendar_import": "导入共享时间",
    "time_budget": "确认共享预算",
}
SHARED_KINDS = {"time_settings", "calendar_import", "time_budget"}


def version_in(row):
    result = {k: row[k] for k in ("id", "version", "parent_version_id", "reason", "created_at")}
    result["snapshot"] = json.loads(row["snapshot_json"])
    return result


def context_in(connection):
    current = revision(connection)
    actions = [
        dict(r)
        for r in connection.execute(
            "SELECT rowid AS sequence,* FROM actions "
            "WHERE revision_after>revision_before AND revision_after<=? "
            "ORDER BY created_at DESC,rowid DESC",
            (current,),
        )
    ]
    return {
        "revision": current,
        "actions": actions,
        "goals": {r["id"]: dict(r) for r in connection.execute("SELECT * FROM goals")},
        "tasks": {r["id"]: dict(r) for r in connection.execute("SELECT * FROM tasks")},
        "records": {r["id"]: dict(r) for r in connection.execute("SELECT * FROM records")},
        "facts": {r["id"]: dict(r) for r in connection.execute("SELECT * FROM fact_events")},
        "milestones": {r["id"]: dict(r) for r in connection.execute("SELECT * FROM milestones")},
        "versions": {r["id"]: dict(r) for r in connection.execute("SELECT * FROM plan_versions")},
        "proposals": [
            dict(r) for r in connection.execute("SELECT * FROM proposals WHERE state='applied'")
        ],
    }


def adopted_proposal(context, action, versions):
    if action["kind"] != "confirm_proposal":
        return None
    matches = []
    for proposal in context["proposals"]:
        if proposal["base_revision"] != action["revision_before"]:
            continue
        option = next(
            (
                o
                for o in json.loads(proposal["options_json"])
                if o["option_id"] == proposal["selected_option_id"]
            ),
            None,
        )
        if not option or option.get("payload_digest") != digest(option["changes"]):
            continue
        if proposal["kind"] in {"plan_adjustment", "plan_recovery", "plan_compensation"}:
            updates = option["changes"].get("plans", [])
            if not updates or len(updates) != len(versions):
                continue
            if any(
                len(
                    [
                        v
                        for v in versions
                        if v["goal_id"] == update["goal_id"]
                        and v["parent_version_id"] == update["base_plan_id"]
                        and v["snapshot_json"] == canonical(update["snapshot"])
                    ]
                )
                != 1
                for update in updates
            ):
                continue
        matches.append((proposal, option))
    return matches[0] if len(matches) == 1 else None


def action_material(context, action):
    versions = sorted(
        (v for v in context["versions"].values() if v["action_id"] == action["id"]),
        key=lambda v: (v["goal_id"], v["version"]),
    )
    adopted = adopted_proposal(context, action, versions)
    kind = adopted[0]["kind"] if adopted else action["kind"]
    result = json.loads(action["result_json"])
    goal_ids = {v["goal_id"] for v in versions}
    record_ids, fact_ids = set(), set()

    def associations(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "goal_id" and item in context["goals"]:
                    goal_ids.add(item)
                elif key == "task_id" and item in context["tasks"]:
                    goal_ids.add(context["tasks"][item]["goal_id"])
                elif key in {"record_id", "previous_record_id"} and item in context["records"]:
                    record_ids.add(item)
                elif key == "fact_id" and item in context["facts"]:
                    fact_ids.add(item)
                elif key == "milestone_id" and item in context["milestones"]:
                    goal_ids.add(context["milestones"][item]["goal_id"])
                elif (
                    key == "record"
                    and isinstance(item, dict)
                    and item.get("id") in context["records"]
                ):
                    record_ids.add(item["id"])
                if isinstance(item, (dict, list)):
                    associations(item)
        elif isinstance(value, list):
            for item in value:
                associations(item)

    associations(result)
    if adopted and kind == "milestone_change":
        associations(adopted[1]["changes"].get("snapshot", {}))
    fact_ids |= {
        f["id"] for f in context["facts"].values() if f["confirmed_action_id"] == action["id"]
    }
    if adopted and kind == "plan_recovery":
        for source in adopted[1].get("impact", {}).get("diagnosis", {}).get("facts", []):
            if source.get("record_id") in context["records"]:
                record_ids.add(source["record_id"])
            if source.get("id") in context["facts"]:
                fact_ids.add(source["id"])
            if source.get("fact_id") in context["facts"]:
                fact_ids.add(source["fact_id"])
    for fact_id in fact_ids:
        fact = context["facts"][fact_id]
        record_ids.add(fact["record_id"])
        if fact["goal_id"]:
            goal_ids.add(fact["goal_id"])
    for record_id in record_ids:
        record = context["records"][record_id]
        if record["goal_id"]:
            goal_ids.add(record["goal_id"])
        goal_ids |= {
            f["goal_id"]
            for f in context["facts"].values()
            if f["record_id"] == record_id and f["goal_id"]
        }
    if kind in SHARED_KINDS:
        goal_ids |= context["goals"].keys()
    pairs, changed = [], {}
    for after in versions:
        before = context["versions"].get(after["parent_version_id"])
        pairs.append(
            {
                "goal_id": after["goal_id"],
                "goal_title": context["goals"][after["goal_id"]]["title"],
                "before": version_in(before) if before else None,
                "after": version_in(after),
            }
        )
        old = (
            allocations_by_task({after["goal_id"]: json.loads(before["snapshot_json"])})
            if before
            else {}
        )
        new = allocations_by_task({after["goal_id"]: json.loads(after["snapshot_json"])})
        for key in sorted(set(old) | set(new)):
            if canonical(old.get(key, [])) != canonical(new.get(key, [])):
                changed[key] = (old.get(key, []), new.get(key, []))
    supported = kind in {"plan_adjustment", "plan_recovery"} and bool(adopted and pairs and changed)
    supported = supported and all(p["before"] is not None for p in pairs)
    compensation = next(
        (
            json.loads(a["result_json"])
            for a in context["actions"]
            if json.loads(a["result_json"]).get("original_action_id") == action["id"]
        ),
        None,
    )
    status = (
        "none"
        if not compensation
        else ("undone" if compensation.get("compensation_mode") == "undo" else "recovered")
    )
    summary = {
        "action_id": action["id"],
        "kind": kind,
        "label": LABELS.get(kind, "已确认操作"),
        "reason": versions[0]["reason"] if versions else LABELS.get(kind, "已确认操作"),
        "created_at": action["created_at"],
        "revision_before": action["revision_before"],
        "revision_after": action["revision_after"],
        "scope_goal_ids": sorted(goal_ids),
        "changed_tasks": len(changed) if pairs else int(bool(result.get("task_id"))),
        "versions": [
            {
                "goal_id": p["goal_id"],
                "goal_title": p["goal_title"],
                "before_version": p["before"]["version"] if p["before"] else None,
                "after_version": p["after"]["version"],
            }
            for p in pairs
        ],
        "supports_compensation": supported,
        "compensation_status": status,
    }
    return {
        "summary": summary,
        "pairs": pairs,
        "changed": changed,
        "adopted": adopted,
        "record_ids": record_ids,
        "action": action,
    }


def eligible_reason(context, material, key, current_items):
    task = context["tasks"].get(key[1])
    goal = context["goals"].get(key[0])
    if not task or not goal or goal["status"] != "active":
        return "目标已完成、移除或任务已不存在，保持安排"
    if task["status"] != "todo" or task["task_type"] == "daily_practice":
        return "已完成、进行中或每日任务，保持整个任务"
    old, new = material["changed"][key]
    if any(i.get("locked") for i in old + new + current_items):
        return "包含锁定安排，保持整个任务"
    pair = next(p for p in material["pairs"] if p["goal_id"] == key[0])
    if not pair["before"]:
        return "没有足够的旧安排材料"
    current = json.loads(context["versions"][goal["current_plan_version_id"]]["snapshot_json"])
    definitions = [
        next((t for t in s["tasks"] if t["id"] == key[1]), None)
        for s in (pair["before"]["snapshot"], pair["after"]["snapshot"], current)
    ]
    if not definitions[0] or any(
        canonical(d) != canonical(definitions[0]) for d in definitions[1:]
    ):
        return "任务定义已改变，不能用旧材料覆盖"
    definition = definitions[0]
    if any(
        task[field] != definition.get(field)
        for field in (
            "title",
            "task_type",
            "estimated_minutes",
            "estimate_source",
            "priority",
            "due_on",
        )
    ):
        return "当前任务定义已改变，保持安排"
    dependencies = sorted(definition.get("depends_on", []))
    if dependencies != sorted(
        r["predecessor_id"] for r in context.get("dependencies", []) if r["task_id"] == key[1]
    ):
        return "当前依赖已改变，保持安排"
    totals = [sum(i["planned_minutes"] for i in items) for items in (old, new, current_items)]
    if (
        not totals[0]
        or len(set(totals)) != 1
        or totals[0] != (task["remaining_minutes"] or task["estimated_minutes"])
    ):
        return "完整工作量已改变，保持安排"
    return None


def validate_restoration(inputs, scope, plans, movable, days):
    """Keep old day-only positions; independently verify every restored known clock."""
    issues = validate_adjustment(inputs, scope, plans, movable, days)
    original = allocations_by_task({g["id"]: g["snapshot"] for g in inputs["goals"]})
    after = allocations_by_task(plans)
    issues += unfinished_past_dependencies(inputs, original, movable, scope)
    now = local_now()
    minute = now.hour * 60 + now.minute + int(bool(now.second or now.microsecond))
    for key in movable:
        for item in after[key]:
            local, start, end = item["local_date"], item.get("start_minute"), item.get("end_minute")
            if not str(scope.from_date) <= local <= str(scope.until_date):
                issues.append({"code": "future_scope", "task_id": key[1], "local_date": local})
            if local < str(now.date()) or (
                local == str(now.date()) and start is not None and start < minute
            ):
                issues.append({"code": "clock_in_past", "task_id": key[1], "local_date": local})
            if start is None and end is None:
                continue
            calculation = calculate_day(inputs["settings"], date.fromisoformat(local))
            if (
                start is None
                or end is None
                or not 0 <= start < end <= 1440
                or end - start != item["planned_minutes"]
                or calculation["state"] != "known"
            ):
                issues.append({"code": "clock_conflict", "task_id": key[1], "local_date": local})
            if any(
                i["local_date"] == local
                and (i.get("start_minute") is None or i.get("end_minute") is None)
                for other, items in after.items()
                if other != key
                for i in items
            ):
                issues.append(
                    {"code": "reserved_clock_unknown", "task_id": key[1], "local_date": local}
                )
    for dep in inputs["dependencies"]:
        key, previous = (dep["goal_id"], dep["task_id"]), (dep["goal_id"], dep["predecessor_id"])
        if not ({key, previous} & movable) or not after.get(key) or not after.get(previous):
            continue
        first = min(after[key], key=lambda i: (i["local_date"], i["order"]))
        last = max(after[previous], key=lambda i: (i["local_date"], i["order"]))
        if (
            last["local_date"] == first["local_date"]
            and (first.get("start_minute") is not None or last.get("end_minute") is not None)
            and (
                first.get("start_minute") is None
                or last.get("end_minute") is None
                or last["end_minute"] > first["start_minute"]
            )
        ):
            issues.append({"code": "clock_dependency_conflict", "task_id": key[1]})
    return issues


class HistoryService:
    def __init__(self, service):
        self.service = service

    def history(self, goal_id, offset=0, limit=7):
        with self.service.database.read() as connection:
            context = context_in(connection)
            goal = context["goals"].get(goal_id)
            if not goal:
                raise AppError("NOT_FOUND", "目标不存在。", 404)
            items = [action_material(context, a)["summary"] for a in context["actions"]]
            items = [a for a in items if goal_id in a["scope_goal_ids"]]
            return {
                "goal_id": goal_id,
                "goal_title": goal["title"],
                "goal_status": goal["status"],
                "items": items[offset : offset + limit],
                "total": len(items),
                "offset": offset,
                "limit": limit,
                "revision": context["revision"],
            }

    def material(self, connection, goal_id, action_id):
        context = context_in(connection)
        goal = context["goals"].get(goal_id)
        action = next((a for a in context["actions"] if a["id"] == action_id), None)
        if not goal or not action:
            raise AppError("NOT_FOUND", "目标或已确认操作不存在。", 404)
        material = action_material(context, action)
        if goal_id not in material["summary"]["scope_goal_ids"]:
            raise AppError("NOT_FOUND", "此操作不属于该目标。", 404)
        inputs = load_inputs(connection)
        context["dependencies"] = inputs["dependencies"]
        original = {g["id"]: g["snapshot"] for g in inputs["goals"]}
        current = allocations_by_task(original)
        scope = set(material["summary"]["scope_goal_ids"])
        facts = [
            f
            for f in context["facts"].values()
            if f["goal_id"] in scope or f["record_id"] in material["record_ids"]
        ]
        related_records = set(material["record_ids"]) | {f["record_id"] for f in facts}
        records = [
            {k: v for k, v in r.items() if k != "analysis_status"}
            for r in context["records"].values()
            if r["id"] in related_records or r["goal_id"] in scope
        ]
        milestones = [m for m in context["milestones"].values() if m["goal_id"] in scope]
        milestone_ids = {m["id"] for m in milestones}
        evidence = [
            dict(r)
            for r in connection.execute(
                "SELECT * FROM milestone_evidence ORDER BY milestone_id,fact_id"
            )
            if r["milestone_id"] in milestone_ids
        ]
        reviews = [
            dict(r)
            for r in connection.execute("SELECT * FROM milestone_reviews ORDER BY id")
            if r["milestone_id"] in milestone_ids
        ]
        basis = digest(
            {
                "action": action,
                "versions": material["pairs"],
                "adopted": material["adopted"],
                "inputs": inputs,
                "scope_goals": [context["goals"][g] for g in sorted(scope)],
                "records": sorted(records, key=lambda r: r["id"]),
                "facts": sorted(facts, key=lambda r: r["id"]),
                "milestones": sorted(milestones, key=lambda r: r["id"]),
                "evidence": evidence,
                "reviews": reviews,
                "revision": context["revision"],
            }
        )
        blockers = []
        summary = material["summary"]
        if not summary["supports_compensation"]:
            blockers.append(
                {"code": "unsupported", "message": "此操作仅可查阅，缺少受支持的普通计划反向材料。"}
            )
        if summary["compensation_status"] != "none":
            blockers.append(
                {"code": "already_compensated", "message": "此操作已经补偿，历史仍可查阅。"}
            )
        for a in context["actions"]:
            if a["revision_after"] > action["revision_after"]:
                label = action_material(context, a)["summary"]["label"]
                blockers.append(
                    {
                        "code": "later_action",
                        "message": (
                            f"后续已有「{label}」（版本 {a['revision_after']}），须按当前情况恢复。"
                        ),
                        "action_id": a["id"],
                    }
                )
        if goal["status"] != "active":
            blockers.append(
                {"code": "goal_readonly", "message": "已完成或移除的目标仅可查阅历史。"}
            )
        for pair in material["pairs"]:
            current_goal = context["goals"][pair["goal_id"]]
            if current_goal["status"] != "active":
                blockers.append(
                    {
                        "code": "scope_readonly",
                        "message": f"「{current_goal['title']}」已完成或移除，保持其安排。",
                    }
                )
            if current_goal["current_plan_version_id"] != pair["after"]["id"]:
                blockers.append(
                    {
                        "code": "plan_changed",
                        "message": f"「{current_goal['title']}」的当前计划已有变化。",
                    }
                )
            if pair["before"] and any(
                canonical({k: v for k, v in s.items() if k != "allocations"})
                != canonical(
                    {k: v for k, v in pair["before"]["snapshot"].items() if k != "allocations"}
                )
                for s in (pair["after"]["snapshot"], original.get(pair["goal_id"], {}))
            ):
                blockers.append(
                    {
                        "code": "history_definition_changed",
                        "message": "当前计划定义与旧版本不同，不能直接还原。",
                    }
                )
        tasks = []
        for key, (old, new) in sorted(material["changed"].items()):
            task = context["tasks"].get(key[1])
            reason = eligible_reason(context, material, key, current.get(key, []))
            tasks.append(
                {
                    "goal_id": key[0],
                    "goal_title": context["goals"][key[0]]["title"],
                    "task_id": key[1],
                    "title": task["title"] if task else "历史任务",
                    "status": task["status"] if task else "dropped",
                    "current": current.get(key, []),
                    "historical_before": old,
                    "historical_after": new,
                    "eligible": reason is None,
                    "reason": reason,
                }
            )
            if reason:
                blockers.append(
                    {"code": "selection_protected", "message": reason, "task_id": key[1]}
                )
        superseded = {
            r["supersedes_record_id"]
            for r in context["records"].values()
            if r["supersedes_record_id"]
        }
        sources = []
        for record_id in sorted(
            material["record_ids"],
            key=lambda k: (context["records"][k]["captured_at"], k),
            reverse=True,
        ):
            record = context["records"][record_id]
            fact = next((f for f in context["facts"].values() if f["record_id"] == record_id), None)
            sources.append(
                {
                    "record_id": record_id,
                    "fact_id": fact["id"] if fact else None,
                    "statement": fact["statement"] if fact else None,
                    "occurred_on": fact["occurred_on"] if fact else record["occurred_on"],
                    "current_valid": bool(fact and fact["valid"] and record_id not in superseded),
                    "superseded": record_id in superseded,
                }
            )
        direct = bool(summary["supports_compensation"] and not blockers)
        recover = bool(
            summary["supports_compensation"]
            and summary["compensation_status"] == "none"
            and goal["status"] == "active"
        )
        detail = {
            "goal_id": goal_id,
            "goal_status": goal["status"],
            "action": summary,
            "revision": context["revision"],
            "basis_digest": basis,
            "undo_ready": direct,
            "recover_allowed": recover,
            "versions": material["pairs"],
            "tasks": tasks,
            "sources": sources[:100],
            "sources_count": len(sources),
            "sources_truncated": len(sources) > 100,
            "blockers": blockers[:20],
            "blockers_count": len(blockers),
            "blockers_truncated": len(blockers) > 20,
        }
        return context, material, inputs, detail

    def detail(self, goal_id, action_id):
        with self.service.database.read() as connection:
            return self.material(connection, goal_id, action_id)[3]

    def option(self, connection, goal_id, action_id, body, strategy, clock_as_of):
        context, material, inputs, detail = self.material(connection, goal_id, action_id)
        if not detail["action"]["supports_compensation"]:
            raise AppError("ACTION_UNDO_UNSUPPORTED", "此操作只支持历史查阅。", 409)
        if detail["action"]["compensation_status"] != "none":
            raise AppError("ACTION_ALREADY_COMPENSATED", "此操作已补偿，请查阅新的历史。", 409)
        if detail["goal_status"] != "active":
            raise AppError("ACTION_UNDO_UNSUPPORTED", "已完成或移除的目标仅可查阅。", 409)
        if body.basis_digest != detail["basis_digest"]:
            raise AppError("PROPOSAL_CONTENT_CHANGED", "历史或当前依据已变化，请重新读取。", 409)
        clock_cutoff(clock_as_of)
        original = {g["id"]: g["snapshot"] for g in inputs["goals"]}
        before = allocations_by_task(original)
        task_details = {(t["goal_id"], t["task_id"]): t for t in detail["tasks"]}
        issues = []
        if body.mode == "undo":
            if strategy != "exact_undo":
                raise AppError("PROPOSAL_CONTENT_CHANGED", "补偿策略已变化。", 409)
            movable = set(material["changed"])
            selected = {p["goal_id"] for p in material["pairs"]}
            dates = [
                i["local_date"]
                for key in movable
                for i in material["changed"][key][0] + before.get(key, [])
            ]
            start, end = min(dates), max(dates)
            if not detail["undo_ready"]:
                issues.append({"code": "history_conflict"})
        else:
            if strategy not in {"restore_remaining", "replan_remaining"}:
                raise AppError("PROPOSAL_CONTENT_CHANGED", "恢复策略已变化。", 409)
            if body.from_date < local_now().date():
                raise AppError("VALIDATION_ERROR", "恢复范围不能早于今天。")
            chosen = {str(key) for key in body.recover_task_ids}
            if chosen - {key[1] for key in material["changed"]}:
                raise AppError("VALIDATION_ERROR", "只能选择原操作实际改变的任务。")
            movable = {key for key in material["changed"] if key[1] in chosen}
            selected = {key[0] for key in movable}
            start, end = str(body.from_date), str(body.until_date)
            if not movable:
                issues.append({"code": "selection_missing"})
        scope = SimpleNamespace(
            goal_ids=sorted(selected),
            from_date=date.fromisoformat(start),
            until_date=date.fromisoformat(end),
        )
        days = date_capacities(inputs, scope)
        for key in movable:
            item = task_details[key]
            if not item["eligible"]:
                issues.append(
                    {"code": "selection_protected", "task_id": key[1], "reason": item["reason"]}
                )
            if body.mode == "recover" and any(i["local_date"] > end for i in before.get(key, [])):
                issues.append({"code": "future_scope", "task_id": key[1]})
        plans = copy.deepcopy(original)
        if not issues:
            if strategy == "replan_remaining":
                plans, issues = arrange_clocks(
                    inputs, scope, movable, days, "earliest", clock_as_of
                )
                if not issues:
                    issues = validate_clocks(inputs, scope, plans, movable, days)
            else:
                for key in sorted(movable):
                    snapshot = plans[key[0]]
                    snapshot["allocations"] = [
                        i for i in snapshot["allocations"] if i["task_id"] != key[1]
                    ]
                    snapshot["allocations"].extend(copy.deepcopy(material["changed"][key][0]))
                    snapshot["allocations"].sort(
                        key=lambda i: (i["local_date"], i["order"], i["task_id"])
                    )
                issues = validate_restoration(inputs, scope, plans, movable, days)
        if issues:
            plans = copy.deepcopy(original)
            days = date_capacities(inputs, scope)
            issues += validate_adjustment(inputs, scope, plans, set(), days)
            issues = list({canonical(i): i for i in issues}.values())
        after = allocations_by_task(plans)
        differences = [
            {
                "goal_id": key[0],
                "goal_title": context["goals"][key[0]]["title"],
                "task_id": key[1],
                "title": inputs["tasks"][key[1]]["title"],
                "status": inputs["tasks"][key[1]]["status"],
                "reason": task_details[key]["reason"] if key in task_details else "保持原安排",
                "before": items,
                "after": after[key],
                "minutes": sum(i["planned_minutes"] for i in items),
                "changed": canonical(items) != canonical(after[key]),
            }
            for key, items in sorted(before.items())
            if key[0] in selected
        ]
        updates = [
            {
                "goal_id": g,
                "base_plan_id": context["goals"][g]["current_plan_version_id"],
                "snapshot": plans[g],
            }
            for g in sorted(selected)
            if not issues and g in plans and canonical(plans[g]) != canonical(original[g])
        ]
        changes = {
            "original_action_id": action_id,
            "focus_goal_id": goal_id,
            "mode": body.mode,
            "strategy": strategy,
            "basis_digest": body.basis_digest,
            "clock_as_of": clock_as_of,
            "from_date": str(body.from_date) if body.from_date else None,
            "until_date": str(body.until_date) if body.until_date else None,
            "recover_task_ids": [str(k) for k in body.recover_task_ids],
            "plans": updates,
        }
        titles = {
            "exact_undo": "直接撤销原安排",
            "restore_remaining": "恢复所选任务的旧安排",
            "replan_remaining": "按当前情况恢复",
        }
        return {
            "option_id": identifier(),
            "payload_digest": digest(changes),
            "changes": changes,
            "title": titles[strategy],
            "description": "仅改变安排，追加补偿版本；所有旧历史与当前事实保留。",
            "assumptions": [
                "当前→拟采用的安排与当时版本分别展示。",
                "任务状态、实际分钟、阶段验收和目标验收各自独立。",
                "不修改预算、期限、记录原文、验收及未选择任务。",
                "本地策略未找到完整方案时保持全部原安排，不代表证明无解。",
            ],
            "impact": {
                "tasks": differences,
                "days": list(days.values()),
                "issues": issues,
                "blockers": detail["blockers"],
                "changed_goals": len(updates),
                "changed_tasks": sum(d["changed"] for d in differences),
                "preserved_tasks": sum(not d["changed"] for d in differences),
                "total_minutes": sum(d["minutes"] for d in differences),
                "complete": not issues,
                "budgets_changed": False,
            },
        }

    def preview(self, key, goal_id, action_id, body):
        route = f"/api/goals/{goal_id}/history/{action_id}/compensation-proposals"

        def apply(connection, _action_id, current):
            strategies = (
                ("exact_undo",)
                if body.mode == "undo"
                else ("restore_remaining", "replan_remaining")
            )
            options, clock_as_of = [], local_now().isoformat()
            for strategy in strategies:
                option = self.option(connection, goal_id, action_id, body, strategy, clock_as_of)
                if not any(
                    canonical(o["changes"]["plans"]) == canonical(option["changes"]["plans"])
                    and canonical(o["impact"]["issues"]) == canonical(option["impact"]["issues"])
                    for o in options
                ):
                    options.append(option)
            if body.replaces_proposal_id:
                old = self.service.get_proposal(connection, str(body.replaces_proposal_id))
                if (
                    old["kind"] != "plan_compensation"
                    or old["base_revision"] != current
                    or old["state"] not in {"pending", "needs_input", "expired"}
                    or not old["options"]
                    or any(
                        o["changes"].get("original_action_id") != action_id
                        or o["changes"].get("focus_goal_id") != goal_id
                        for o in old["options"]
                    )
                ):
                    raise AppError(
                        "COMPENSATION_PREVIEW_UNSUPPORTED", "原补偿预览已处理或范围不同。", 409
                    )
                connection.execute(
                    "UPDATE proposals SET state='superseded' WHERE id=?", (old["id"],)
                )
            missing = (
                []
                if any(o["impact"]["complete"] and o["changes"]["plans"] for o in options)
                else ["feasible_compensation"]
            )
            return {
                "proposal": self.service.store_proposal(
                    connection, "plan_compensation", current, options, missing
                )
            }

        return self.service.command(
            key,
            route,
            body.model_dump(mode="json"),
            "plan_compensation_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id, changes):
        try:
            goal_id, original_id = changes["focus_goal_id"], changes["original_action_id"]
            body = CreateCompensationProposal.model_validate(
                {
                    k: changes[k]
                    for k in ("mode", "basis_digest", "from_date", "until_date", "recover_task_ids")
                }
                | {"expected_revision": revision(connection)}
            )
            rebuilt = self.option(
                connection, goal_id, original_id, body, changes["strategy"], changes["clock_as_of"]
            )
        except (KeyError, ValueError, TypeError) as cause:
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "补偿内容已变化，请重新读取历史并预览。", 409
            ) from cause
        if (
            rebuilt["payload_digest"] != digest(changes)
            or not changes["plans"]
            or not rebuilt["impact"]["complete"]
        ):
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "补偿内容、当前时刻或依据已变化，请重新预览。", 409
            )
        versions = []
        for update in changes["plans"]:
            parent = connection.execute(
                "SELECT version FROM plan_versions WHERE id=?", (update["base_plan_id"],)
            ).fetchone()
            plan_id, now = identifier(), utc_now()
            connection.execute(
                "INSERT INTO plan_versions VALUES (?,?,?,?,?,?,?,?)",
                (
                    plan_id,
                    update["goal_id"],
                    parent["version"] + 1,
                    update["base_plan_id"],
                    canonical(update["snapshot"]),
                    "确认直接撤销安排" if body.mode == "undo" else "确认按当前情况恢复安排",
                    action_id,
                    now,
                ),
            )
            connection.execute(
                "UPDATE goals SET current_plan_version_id=?,updated_at=? WHERE id=?",
                (plan_id, now, update["goal_id"]),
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
            "original_action_id": original_id,
            "compensation_mode": body.mode,
            "strategy": changes["strategy"],
            "plan_versions": versions,
            "changed_tasks": rebuilt["impact"]["changed_tasks"],
            "budgets_changed": False,
        }
