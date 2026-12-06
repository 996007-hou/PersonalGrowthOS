"""Confirmed sources and complete clock plans; facts and old versions stay intact."""

import copy
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from math import ceil

from backend.app.adjustment_service import (
    allocations_by_task,
    date_capacities,
    load_inputs,
    validate_adjustment,
)
from backend.app.budget_service import calculate_day, local_today, subtract
from backend.app.database import utc_now
from backend.app.errors import AppError
from backend.app.recovery_models import (
    CreateRecoveryProposal,
    DiagnoseRecovery,
    RecoveryDiagnosisScope,
    RecoveryScope,
)
from backend.app.service import canonical, digest, identifier, revision

LOCAL_TIMEZONE = timezone(timedelta(hours=8))


def local_now():
    return datetime.now(LOCAL_TIMEZONE)


def clock_cutoff(as_of):
    try:
        anchor = datetime.fromisoformat(as_of)
        if anchor.tzinfo is None or anchor > local_now():
            raise ValueError("Invalid planning clock")
        anchor = anchor.astimezone(LOCAL_TIMEZONE)
    except (ValueError, TypeError) as cause:
        raise AppError(
            "PROPOSAL_CONTENT_CHANGED", "安排的计算时刻已变化，请重新预览。", 409
        ) from cause
    return str(anchor.date()), (anchor.hour * 60 + anchor.minute) // 5 * 5 + 5


def unfinished_past_dependencies(inputs, before, movable, scope):
    issues = []
    for dep in inputs["dependencies"]:
        key, previous = (dep["goal_id"], dep["task_id"]), (dep["goal_id"], dep["predecessor_id"])
        if (
            key in movable
            and previous not in movable
            and previous in before
            and inputs["tasks"][previous[1]]["status"] != "done"
            and any(i["local_date"] < str(scope.from_date) for i in before[previous])
        ):
            issues.append(
                {
                    "code": "dependency_unresolved",
                    "task_id": key[1],
                    "title": inputs["tasks"][key[1]]["title"],
                    "predecessor_id": previous[1],
                }
            )
    return issues


def check_scope(inputs, scope):
    if scope.from_date < local_today() or scope.diagnose_until > local_today():
        raise AppError("VALIDATION_ERROR", "观察日期不能晚于今天，恢复日期不能早于今天。")
    goals = {g["id"]: g for g in inputs["goals"]}
    if any(
        str(key) not in goals or goals[str(key)]["status"] != "active" for key in scope.goal_ids
    ):
        raise AppError("RECOVERY_SCOPE_INVALID", "请选择有计划的活跃目标。", 409)


def source_facts(connection, scope):
    selected = {str(key) for key in scope.goal_ids}
    return [
        dict(row)
        for row in connection.execute(
            "SELECT f.*,r.raw_text,r.captured_at,g.title AS goal_title,t.title AS task_title "
            "FROM fact_events f JOIN records r ON r.id=f.record_id "
            "JOIN actions a ON a.id=f.confirmed_action_id "
            "JOIN goals g ON g.id=f.goal_id LEFT JOIN tasks t ON t.id=f.task_id "
            "WHERE f.valid=1 AND a.revision_after>a.revision_before "
            "AND NOT EXISTS (SELECT 1 FROM records child WHERE child.supersedes_record_id=r.id) "
            "ORDER BY f.occurred_on DESC,r.captured_at DESC,f.id"
        )
        if row["goal_id"] in selected
    ]


def protection_reason(task, items, scope):
    if task["status"] != "todo":
        return "已完成、进行中或已移除，保持整个任务"
    if task["task_type"] == "daily_practice":
        return "每日指定日期，保持整个任务"
    if any(item.get("locked") for item in items):
        return "包含锁定安排，保持整个任务"
    if any(
        not (
            str(scope.diagnose_from) <= i["local_date"] <= str(scope.diagnose_until)
            or str(scope.from_date) <= i["local_date"] <= str(scope.until_date)
        )
        for i in items
    ):
        return "包含观察或恢复范围外安排，保持整个任务"
    return None


def diagnosis_in(connection, scope, inputs=None):
    inputs = inputs or load_inputs(connection)
    check_scope(inputs, scope)
    facts = source_facts(connection, scope)
    observed = [
        f
        for f in facts
        if f["occurred_on"]
        and str(scope.diagnose_from) <= f["occurred_on"] <= str(scope.diagnose_until)
    ]
    goals = {g["id"]: g for g in inputs["goals"]}
    before = allocations_by_task({key: g["snapshot"] for key, g in goals.items()})
    selected = {str(key) for key in scope.goal_ids}
    past = []
    for key, items in sorted(before.items()):
        if key[0] not in selected or not any(i["local_date"] < str(scope.from_date) for i in items):
            continue
        task = inputs["tasks"][key[1]]
        reason = protection_reason(task, items, scope)
        past.append(
            {
                "goal_id": key[0],
                "goal_title": goals[key[0]]["title"],
                "task_id": key[1],
                "title": task["title"],
                "status": task["status"],
                "minutes": sum(i["planned_minutes"] for i in items),
                "before": items,
                "eligible": reason is None,
                "reason": reason,
            }
        )
    covered = {f["occurred_on"] for f in observed}
    period = [
        str(scope.diagnose_from + timedelta(days=i))
        for i in range((scope.diagnose_until - scope.diagnose_from).days + 1)
    ]
    return {
        "revision": revision(connection),
        "scope": scope.model_dump(mode="json"),
        "diagnosis_digest": digest(
            {"scope": scope.model_dump(mode="json"), "inputs": inputs, "facts": facts}
        ),
        "facts": [
            {
                **{
                    key: f[key]
                    for key in (
                        "record_id",
                        "goal_id",
                        "goal_title",
                        "task_id",
                        "task_title",
                        "occurred_on",
                        "duration_minutes",
                        "task_status",
                    )
                },
                "fact_id": f["id"],
                "statement": f["statement"][:400],
                "statement_truncated": len(f["statement"]) > 400,
            }
            for f in observed[:100]
        ],
        "facts_count": len(observed),
        "facts_truncated": len(observed) > 100,
        "undated_facts": sum(f["occurred_on"] is None for f in facts),
        "missing_dates": [day for day in period if day not in covered],
        "past_tasks": past,
        "notes": [
            "只展示当前有效、你已确认的事实；没有记录的日期保持未知。",
            "某日存在所选目标的记录，也不能证明其他目标或任务已完成。",
            "请逐项选入要恢复的过去任务；未开始状态或缺记录不代表没学习。",
            "实际分钟、任务状态和掌握程度独立；恢复保留完整计划分钟，不自动扣除实际用时。",
        ],
    }


def movable_tasks(inputs, scope, diagnosis):
    chosen = {str(key) for key in scope.recover_task_ids}
    eligible = {t["task_id"] for t in diagnosis["past_tasks"] if t["eligible"]}
    if not chosen <= eligible:
        raise AppError("RECOVERY_TASK_SCOPE", "所选过去任务已变化或受保护，请重新读取诊断。", 409)
    before = allocations_by_task({g["id"]: g["snapshot"] for g in inputs["goals"]})
    selected = {str(key) for key in scope.goal_ids}
    movable, reasons = set(), {}
    for key, items in before.items():
        reason = (
            "未选择此目标，保持安排"
            if key[0] not in selected
            else protection_reason(inputs["tasks"][key[1]], items, scope)
        )
        if (
            not reason
            and any(i["local_date"] < str(scope.from_date) for i in items)
            and key[1] not in chosen
        ):
            reason = "过去任务未明确选入，保持安排"
        if not reason:
            movable.add(key)
        reasons[key] = reason
    return movable, reasons


def arrange_clocks(inputs, scope, movable, days, strategy, clock_as_of):
    original = {g["id"]: g["snapshot"] for g in inputs["goals"]}
    plans, before = copy.deepcopy(original), allocations_by_task(original)
    dependency_issues = unfinished_past_dependencies(inputs, before, movable, scope)
    if dependency_issues:
        return plans, dependency_issues
    clock_day, not_before = clock_cutoff(clock_as_of)
    used, orders, clocks = defaultdict(int), defaultdict(int), defaultdict(list)
    unknown, positions = set(), {}
    for key, items in before.items():
        if key in movable:
            continue
        positions[key] = items
        for i in items:
            local = i["local_date"]
            used[local] += i["planned_minutes"]
            orders[local] = max(orders[local], i["order"])
            if i.get("start_minute") is None or i.get("end_minute") is None:
                unknown.add(local)
            else:
                clocks[local].append((i["start_minute"], i["end_minute"]))
    calculations = {
        local: calculate_day(inputs["settings"], date.fromisoformat(local)) for local in days
    }
    possible_days = [
        local
        for local, day in days.items()
        if day["usable_minutes"] is not None
        and day["usable_minutes"] > used[local]
        and calculations[local]["state"] == "known"
        and local not in unknown
        and any(
            g["end"] > (not_before if local == clock_day else 0)
            for g in calculations[local]["gaps"]
        )
    ]
    profile = inputs["settings"]["profile"]
    block = profile["minimum_block"] if profile else 15
    total = sum(sum(i["planned_minutes"] for i in before[key]) for key in movable)
    soft_limit = ceil(total / max(1, len(possible_days)) / block) * block
    placed = defaultdict(int)
    for goal_id, snapshot in plans.items():
        snapshot["allocations"] = [
            i for i in snapshot["allocations"] if (goal_id, i["task_id"]) not in movable
        ]
    predecessors, successors = defaultdict(set), defaultdict(set)
    for dep in inputs["dependencies"]:
        key, previous = (dep["goal_id"], dep["task_id"]), (dep["goal_id"], dep["predecessor_id"])
        predecessors[key].add(previous)
        successors[previous].add(key)

    def ceiling(key, visited=None):
        visited = (visited or set()) | {key}
        return min(
            (
                min((i["local_date"], i.get("start_minute") or 0, i["order"]) for i in positions[s])
                if s in positions
                else ceiling(s, visited)
                for s in successors[key] - visited
            ),
            default=("9999-12-31", 1440, 2**31),
        )

    remaining, issues = set(movable), []
    goals = {g["id"]: g for g in inputs["goals"]}
    while remaining:
        ready = [key for key in remaining if predecessors[key] <= positions.keys()]
        if not ready:
            issues.append({"code": "dependency_unresolved"})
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
            (
                max(
                    (
                        i["local_date"],
                        i.get("end_minute") if i.get("end_minute") is not None else 1440,
                        i["order"],
                    )
                    for i in positions[p]
                )
                for p in predecessors[key]
            ),
            default=(str(scope.from_date), 0, 0),
        )
        latest = ceiling(key)
        minutes = sum(i["planned_minutes"] for i in before[key])
        minimum, allocated = min(block, minutes), []
        block_limited = False
        for local in possible_days:
            if local > deadline or local < earliest[0] or local > latest[0]:
                continue
            order = orders[local] + 1
            if (local == earliest[0] and order <= earliest[2]) or (
                local == latest[0] and order >= latest[2]
            ):
                continue
            gaps = subtract(
                [(g["start"], g["end"]) for g in calculations[local]["gaps"]], clocks[local]
            )
            for start, end in gaps:
                if local == clock_day:
                    start = max(start, not_before)
                if local == earliest[0]:
                    start = max(start, earliest[1])
                if local == latest[0]:
                    end = min(end, latest[1])
                free = max(0, days[local]["usable_minutes"] - used[local])
                if strategy == "spread":
                    free = min(free, max(0, soft_limit - placed[local]))
                chunk = min(end - start, free, minutes)
                if 0 < minutes - chunk < minimum:
                    chunk = minutes - minimum
                if chunk < minimum:
                    if free >= minimum and end > start:
                        block_limited = True
                    continue
                orders[local] += 1
                allocated.append(
                    {
                        **before[key][0],
                        "local_date": local,
                        "planned_minutes": chunk,
                        "order": orders[local],
                        "start_minute": start,
                        "end_minute": start + chunk,
                    }
                )
                used[local] += chunk
                placed[local] += chunk
                clocks[local].append((start, start + chunk))
                minutes -= chunk
                if not minutes:
                    break
            if not minutes:
                break
        if minutes:
            issues.append(
                {
                    "code": "task_unplaced",
                    "goal_id": key[0],
                    "task_id": key[1],
                    "title": task["title"],
                    "unplaced_minutes": minutes,
                }
            )
            if block_limited:
                issues.append(
                    {
                        "code": "block_unavailable",
                        "task_id": key[1],
                        "title": task["title"],
                        "unplaced_minutes": minutes,
                    }
                )
            for local, day in days.items():
                code = (
                    day["state"]
                    if day["usable_minutes"] is None
                    else "timing_unknown"
                    if calculations[local]["state"] != "known"
                    else "reserved_clock_unknown"
                    if local in unknown
                    else None
                )
                if code:
                    issues.append({"code": code, "local_date": local})
            break
        positions[key] = allocated
        plans[key[0]]["allocations"].extend(allocated)
        remaining.remove(key)
    for goal_id in {key[0] for key in movable}:
        plans[goal_id]["allocations"].sort(key=lambda i: (i["local_date"], i["order"]))
    return (copy.deepcopy(original) if issues else plans), issues


def validate_clocks(inputs, scope, plans, movable, days):
    """Independent preservation/capacity checks followed by clock dependency checks."""
    issues = validate_adjustment(inputs, scope, plans, movable, days)
    after = allocations_by_task(plans)
    original = allocations_by_task({g["id"]: g["snapshot"] for g in inputs["goals"]})
    issues += unfinished_past_dependencies(inputs, original, movable, scope)
    now = local_now()
    current_minute = now.hour * 60 + now.minute + int(bool(now.second or now.microsecond))
    unclocked = {
        i["local_date"]
        for key, items in after.items()
        if key not in movable
        for i in items
        if i.get("start_minute") is None or i.get("end_minute") is None
    }
    for key in movable:
        for i in after[key]:
            start, end, local = i.get("start_minute"), i.get("end_minute"), i["local_date"]
            calculation = calculate_day(inputs["settings"], date.fromisoformat(local))
            if local < str(now.date()) or (
                local == str(now.date()) and start is not None and start < current_minute
            ):
                issues.append({"code": "clock_in_past", "task_id": key[1], "local_date": local})
            if local in unclocked:
                issues.append(
                    {"code": "reserved_clock_unknown", "task_id": key[1], "local_date": local}
                )
            if (
                not str(scope.from_date) <= local <= str(scope.until_date)
                or calculation["state"] != "known"
                or start is None
                or end is None
                or not 0 <= start < end <= 1440
                or end - start != i["planned_minutes"]
            ):
                issues.append({"code": "clock_conflict", "task_id": key[1], "local_date": local})
    for dep in inputs["dependencies"]:
        key, previous = (dep["goal_id"], dep["task_id"]), (dep["goal_id"], dep["predecessor_id"])
        if not ({key, previous} & movable) or key not in after or previous not in after:
            continue
        first = min(after[key], key=lambda i: (i["local_date"], i["order"]))
        last = max(after[previous], key=lambda i: (i["local_date"], i["order"]))
        if last["local_date"] == first["local_date"] and (
            last.get("end_minute") is None
            or first.get("start_minute") is None
            or last["end_minute"] > first["start_minute"]
        ):
            issues.append({"code": "clock_dependency_conflict", "task_id": key[1]})
    return issues


class RecoveryService:
    def __init__(self, service):
        self.service = service

    def diagnose(self, body: DiagnoseRecovery):
        scope = RecoveryDiagnosisScope.model_validate(
            body.model_dump(exclude={"expected_revision"})
        )
        with self.service.database.read() as connection:
            if revision(connection) != body.expected_revision:
                raise AppError("REVISION_CONFLICT", "数据已变化，请刷新并重新读取诊断。", 409)
            return diagnosis_in(connection, scope)

    def option(self, connection, scope, strategy, inputs=None, diagnosis=None, clock_as_of=None):
        inputs = inputs or load_inputs(connection)
        check_scope(inputs, scope)
        observation = RecoveryDiagnosisScope.model_validate(
            scope.model_dump(exclude={"recover_task_ids"})
        )
        diagnosis = diagnosis or diagnosis_in(connection, observation, inputs)
        movable, reasons = movable_tasks(inputs, scope, diagnosis)
        original = {g["id"]: g["snapshot"] for g in inputs["goals"]}
        before, days = allocations_by_task(original), date_capacities(inputs, scope)
        clock_as_of = clock_as_of or local_now().isoformat()
        plans, issues = arrange_clocks(inputs, scope, movable, days, strategy, clock_as_of)
        if not issues:
            issues = validate_clocks(inputs, scope, plans, movable, days)
        if issues:
            plans = copy.deepcopy(original)
            issues += validate_adjustment(inputs, scope, plans, set(), days)
            issues = list({canonical(issue): issue for issue in issues}.values())
        after, selected = allocations_by_task(plans), {str(key) for key in scope.goal_ids}
        goals = {g["id"]: g for g in inputs["goals"]}
        differences = [
            {
                "goal_id": key[0],
                "goal_title": goals[key[0]]["title"],
                "task_id": key[1],
                "title": inputs["tasks"][key[1]]["title"],
                "status": inputs["tasks"][key[1]]["status"],
                "reason": reasons[key],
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
                "goal_id": key,
                "base_plan_id": goals[key]["current_plan_version_id"],
                "snapshot": plans[key],
            }
            for key in sorted(selected)
            if not issues and canonical(original[key]) != canonical(plans[key])
        ]
        changes = {
            **scope.model_dump(mode="json"),
            "strategy": strategy,
            "clock_as_of": clock_as_of,
            "input_digest": diagnosis["diagnosis_digest"],
            "plans": updates,
        }
        return {
            "option_id": identifier(),
            "payload_digest": digest(changes),
            "changes": changes,
            "title": "尽早恢复" if strategy == "earliest" else "分散投入",
            "description": "优先使用近期可核对空档。"
            if strategy == "earliest"
            else "在可用日期内分散完整分钟，降低每日集中投入。",
            "impact": {
                "tasks": differences,
                "days": list(days.values()),
                "issues": issues,
                "diagnosis": diagnosis,
                "changed_goals": len(updates),
                "changed_tasks": sum(t["changed"] for t in differences),
                "preserved_tasks": sum(not t["changed"] for t in differences),
                "total_minutes": sum(t["minutes"] for t in differences),
                "complete": not issues,
                "budgets_changed": False,
            },
            "assumptions": [
                "采用已保存且覆盖明确的窗口、固定安排及已确认净预算；未保存时间草案保持。",
                "过去任务只按你的明确选择恢复；其他目标和受保护任务保持。",
                "完整工作量、期限、实际分钟、任务状态和独立验收保持，旧计划版本可追溯。",
                "本地有限策略未找到完整方案时全部原安排保持，不宣称证明无解或全局最优。",
                "若仍无法安排，请另行核对时间来源、期限或目标范围；本次不会自动延期、缩水或增加预算。",
            ],
        }

    def preview(self, key: str, body: CreateRecoveryProposal):
        scope = RecoveryScope.model_validate(
            body.model_dump(
                exclude={"expected_revision", "replaces_proposal_id", "diagnosis_digest"}
            )
        )
        observation = RecoveryDiagnosisScope.model_validate(
            scope.model_dump(exclude={"recover_task_ids"})
        )

        def apply(connection, _action_id, current):
            inputs = load_inputs(connection)
            diagnosis = diagnosis_in(connection, observation, inputs)
            if body.diagnosis_digest != diagnosis["diagnosis_digest"]:
                raise AppError(
                    "PROPOSAL_CONTENT_CHANGED", "诊断依据已变化，请重新读取并核对过去任务。", 409
                )
            options = []
            clock_as_of = local_now().isoformat()
            for strategy in ("earliest", "spread"):
                option = self.option(connection, scope, strategy, inputs, diagnosis, clock_as_of)
                if not any(
                    o["impact"]["complete"] == option["impact"]["complete"]
                    and canonical(o["changes"]["plans"]) == canonical(option["changes"]["plans"])
                    and canonical(o["impact"]["issues"]) == canonical(option["impact"]["issues"])
                    for o in options
                ):
                    options.append(option)
            if body.replaces_proposal_id:
                old = self.service.get_proposal(connection, str(body.replaces_proposal_id))
                if (
                    old["kind"] != "plan_recovery"
                    or old["base_revision"] != current
                    or old["state"] not in {"pending", "needs_input", "expired"}
                ):
                    raise AppError(
                        "RECOVERY_PREVIEW_UNSUPPORTED", "原恢复预览已处理，请退出后重新生成。", 409
                    )
                connection.execute(
                    "UPDATE proposals SET state='superseded' WHERE id=?", (old["id"],)
                )
            missing = (
                []
                if any(o["impact"]["complete"] and o["changes"]["plans"] for o in options)
                else ["feasible_recovery"]
            )
            return {
                "proposal": self.service.store_proposal(
                    connection, "plan_recovery", current, options, missing
                )
            }

        return self.service.command(
            key,
            "/api/plan-recovery-proposals",
            body.model_dump(mode="json"),
            "plan_recovery_preview",
            apply,
            expected_revision=body.expected_revision,
        )

    def apply(self, connection, action_id, changes):
        scope = RecoveryScope.model_validate(
            {key: changes[key] for key in RecoveryScope.model_fields}
        )
        if changes.get("strategy") not in {"earliest", "spread"}:
            raise AppError("PROPOSAL_CONTENT_CHANGED", "恢复策略已变化，请重新预览。", 409)
        rebuilt = self.option(
            connection, scope, changes["strategy"], clock_as_of=changes.get("clock_as_of")
        )
        if (
            rebuilt["payload_digest"] != digest(changes)
            or not changes["plans"]
            or not rebuilt["impact"]["complete"]
        ):
            raise AppError(
                "PROPOSAL_CONTENT_CHANGED", "安排或来源依据已变化，请重新读取诊断并预览。", 409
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
                    "确认中断后的恢复安排",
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
