"""Read-only context candidates for the current item; no writes, no model calls.

R1 §3–§4: eligibility plus deterministic literal matching, ambiguity groups and a
verification endpoint that rebuilds everything from the current database snapshot.
"""

import unicodedata

from backend.app.errors import AppError
from backend.app.memory_context_models import MemoryContextPreview, MemoryContextVerify
from backend.app.memory_service import DEFINITION, current_memory
from backend.app.service import digest, revision

PAGE_MAX = 5

REASON_DETAIL = {
    "goal_eligible_only": "本目标范围，资格通过，相关性由你判断",
    "global_eligible_only": "全局范围，资格通过，相关性由你判断",
    "context_equal": "触发语境与当前表达一致",
    "context_contained": "当前表达包含触发语境",
}


def normalize(text: str) -> str:
    """R1 fixed order: NFKC → fold Unicode whitespace runs and trim → casefold."""
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def request_digest_of(body) -> str:
    return digest(
        {
            "request_id": str(body.request_id),
            "goal_id": str(body.goal_id),
            "task_id": str(body.task_id) if body.task_id else None,
            "expression": body.expression,
            "expected_revision": body.expected_revision,
        }
    )


class MemoryContextService:
    def __init__(self, service):
        self.service = service

    def _scope(self, connection, goal_id: str, task_id: str | None):
        goal = connection.execute(
            "SELECT id,title,status FROM goals WHERE id=?", (goal_id,)
        ).fetchone()
        if not goal:
            raise AppError("NOT_FOUND", "目标不存在。", 404)
        if goal["status"] != "active":
            raise AppError("MEMORY_CONTEXT_SCOPE_INVALID", "只能为进行中的目标读取候选。")
        task_row = None
        if task_id:
            task_row = connection.execute(
                "SELECT id,title,status,goal_id FROM tasks WHERE id=?", (task_id,)
            ).fetchone()
            if not task_row:
                raise AppError("NOT_FOUND", "任务不存在。", 404)
            if task_row["goal_id"] != goal_id:
                raise AppError("MEMORY_SCOPE_MISMATCH", "任务不属于这个目标。")
            if task_row["status"] == "dropped":
                raise AppError("MEMORY_CONTEXT_SCOPE_INVALID", "已放弃的任务不能作为当前事项。")
        return {
            "goal_id": goal_id,
            "goal_title": goal["title"],
            "task_id": task_id,
            "task_title": task_row["title"] if task_row else None,
            "task_status": task_row["status"] if task_row else None,
        }

    def _item(self, memory, definition, reason, ambiguity):
        return {
            "memory_id": memory["id"],
            "version": memory["version"],
            "basis_digest": memory["basis_digest"],
            "kind": memory["kind"],
            "scope": memory["scope"],
            "goal_id": memory["goal_id"],
            "content": memory["content"],
            "context": memory["context"],
            "original_misunderstanding": memory["original_misunderstanding"],
            "source": memory["source"],
            "match_reason": {"code": reason, "detail": REASON_DETAIL[reason]},
            "ambiguity": ambiguity,
        }

    def _collect(self, connection, goal_id: str, expression: str):
        """Eligible items with match reasons and ambiguity groups, in R1's stable order."""
        normalized_expression = normalize(expression)
        if not normalized_expression:
            return [], 0
        matched, goal_items, global_items = [], [], []
        for row in connection.execute(
            "SELECT id FROM memories ORDER BY updated_at DESC, id DESC"
        ):
            try:
                memory = current_memory(connection, row["id"])
            except AppError:
                continue
            if memory["state"] == "deleted" or memory["disabled"]:
                continue
            if memory["effective_state"] != "confirmed":
                continue
            if connection.execute(
                "SELECT redacted FROM memory_versions WHERE memory_id=? AND version=?",
                (memory["id"], memory["version"]),
            ).fetchone()["redacted"]:
                continue  # a redacted current version has no eligible正文, in preview or verify
            definition = {name: memory[name] for name in DEFINITION}
            if memory["kind"] == "contextual_correction":
                if definition["scope"] == "goal" and definition["goal_id"] != goal_id:
                    continue  # goal-scoped corrections never cross their own goal
                if definition["original_misunderstanding"] is None:
                    continue
                normalized_context = normalize(definition["context"] or "")
                if not normalized_context:
                    continue
                if normalized_expression == normalized_context:
                    reason = "context_equal"
                elif normalized_context in normalized_expression:
                    reason = "context_contained"
                else:
                    continue
                matched.append(
                    {
                        "memory": memory,
                        "definition": definition,
                        "reason": reason,
                        "normalized_context": normalized_context,
                        "ambiguity": None,
                    }
                )
            elif memory["scope"] == "goal":
                if definition["goal_id"] == goal_id:
                    goal_items.append(
                        {
                            "memory": memory,
                            "definition": definition,
                            "reason": "goal_eligible_only",
                            "ambiguity": None,
                        }
                    )
            else:
                global_items.append(
                    {
                        "memory": memory,
                        "definition": definition,
                        "reason": "global_eligible_only",
                        "ambiguity": None,
                    }
                )
        groups: dict[str, list] = {}
        for entry in matched:
            groups.setdefault(entry["normalized_context"], []).append(entry)
        for members in groups.values():
            distinct = {member["definition"]["content"].strip() for member in members}
            if len(distinct) < 2:
                continue
            group_id = digest(members[0]["normalized_context"])
            group_members = sorted(
                (
                    {
                        "memory_id": member["memory"]["id"],
                        "version": member["memory"]["version"],
                        "basis_digest": member["memory"]["basis_digest"],
                        "context": member["normalized_context"],
                        "content": member["definition"]["content"].strip(),
                    }
                    for member in members
                ),
                key=lambda member: member["memory_id"],
            )
            group_digest = digest(group_members)
            for member in members:
                member["ambiguity"] = {
                    "group_id": group_id,
                    "member_count": len(members),
                    "distinct_correction_count": len(distinct),
                    "ambiguity_digest": group_digest,
                }
        matched.sort(
            key=lambda entry: (entry["memory"]["updated_at"], entry["memory"]["id"]), reverse=True
        )
        matched.sort(key=lambda entry: entry["normalized_context"])
        # R1 tiers: matched corrections, then this goal's backgrounds/preferences, then global.
        goal_items.sort(
            key=lambda entry: (entry["memory"]["updated_at"], entry["memory"]["id"]), reverse=True
        )
        global_items.sort(
            key=lambda entry: (entry["memory"]["updated_at"], entry["memory"]["id"]), reverse=True
        )
        ordered = [
            self._item(entry["memory"], entry["definition"], entry["reason"], entry["ambiguity"])
            for entry in matched
        ]
        ordered += [
            self._item(entry["memory"], entry["definition"], entry["reason"], None)
            for entry in goal_items
        ]
        ordered += [
            self._item(entry["memory"], entry["definition"], entry["reason"], None)
            for entry in global_items
        ]
        return ordered, len(ordered)

    def preview(self, body: MemoryContextPreview):
        with self.service.database.read() as connection:
            current = revision(connection)
            scope = self._scope(
                connection, str(body.goal_id), str(body.task_id) if body.task_id else None
            )
            if body.expected_revision != current:
                raise AppError(
                    "MEMORY_CONTEXT_STALE",
                    "材料已变化，请重新读取候选。",
                    409,
                    details={"current_revision": current},
                )
            items, total = self._collect(connection, str(body.goal_id), body.expression)
            page = items[body.offset : body.offset + body.limit]
            following = body.offset + body.limit
            return {
                "request_id": str(body.request_id),
                "request_digest": request_digest_of(body),
                "revision": current,
                "scope": scope,
                "items": page,
                "eligible_total": total,
                "offset": body.offset,
                "limit": body.limit,
                "next_offset": following if following < total else None,
            }

    def _exclusion_reason(self, connection, memory_id: str) -> str:
        try:
            memory = current_memory(connection, memory_id)
        except AppError as error:
            return "not_found" if error.code == "NOT_FOUND" else "no_longer_eligible"
        if memory["state"] == "deleted":
            return "deleted"
        if memory["effective_state"] == "needs_review":
            return "needs_review"
        if memory["disabled"]:
            return "disabled"
        if memory["kind"] == "contextual_correction":
            if memory["original_misunderstanding"] is None:
                return "correction_incomplete"
            return "no_longer_matched"
        return "no_longer_eligible"

    def verify(self, body: MemoryContextVerify):
        with self.service.database.read() as connection:
            current = revision(connection)
            result = {
                "request_id": str(body.request_id),
                "request_digest": body.request_digest,
                "revision": current,
            }

            def failed(reason: str):
                return result | {
                    "ok": False,
                    "selected": [],
                    "failures": [{"memory_id": None, "reason_code": reason}],
                }

            if request_digest_of(body) != body.request_digest:
                return failed("request_changed")
            try:
                self._scope(
                    connection, str(body.goal_id), str(body.task_id) if body.task_id else None
                )
            except AppError:
                return failed("scope_changed")
            if body.expected_revision != current:
                return failed("revision_changed")
            items, _total = self._collect(connection, str(body.goal_id), body.expression)
            by_id = {item["memory_id"]: item for item in items}
            failures, chosen = [], []
            for selection in body.selections:
                memory_id = str(selection.memory_id)
                item = by_id.get(memory_id)
                if item is None:
                    failures.append(
                        {
                            "memory_id": memory_id,
                            "reason_code": self._exclusion_reason(connection, memory_id),
                        }
                    )
                    continue
                if selection.version != item["version"]:
                    failures.append({"memory_id": memory_id, "reason_code": "version_changed"})
                    continue
                if selection.basis_digest != item["basis_digest"]:
                    failures.append({"memory_id": memory_id, "reason_code": "basis_changed"})
                    continue
                group = item["ambiguity"]
                if (group is None) != (selection.ambiguity_digest is None) or (
                    group is not None
                    and selection.ambiguity_digest != group["ambiguity_digest"]
                ):
                    failures.append({"memory_id": memory_id, "reason_code": "ambiguity_changed"})
                    continue
                chosen.append((item, group["group_id"] if group else None))
            counted: dict[str, int] = {}
            for _item, group in chosen:
                if group:
                    counted[group] = counted.get(group, 0) + 1
            repeated = {group for group, count in counted.items() if count > 1}
            if repeated:
                repeated_ids = [
                    item["memory_id"] for item, group in chosen if group in repeated
                ]
                chosen = [entry for entry in chosen if entry[1] not in repeated]
                failures.extend(
                    {"memory_id": memory_id, "reason_code": "ambiguity_multiple_selected"}
                    for memory_id in repeated_ids
                )
            if failures:
                return result | {"ok": False, "selected": [], "failures": failures}
            return result | {
                "ok": True,
                "selected": [item for item, _group in chosen],
                "failures": [],
            }
