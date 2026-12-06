"""Read-only unified search across current goals, tasks and records.

One keyword is looked up with literal ``instr`` containment (no FTS, no word
segmentation, no online service) and returned in three independently paginated
groups read inside a single read transaction. Nothing here writes actions,
proposals or revisions; the default results always reflect the current material.
"""

from backend.app.service import revision

# Excerpt: at most 160 characters IN TOTAL, ellipses included. A query of up to
# 120 characters must always fit whole, so the hit is never truncated away.
EXCERPT_LIMIT = 160

GROUPS = ("goals", "tasks", "records")

# A record's raw text is stale once ANY revision supersedes it — even a revision
# whose fact has not been confirmed yet. Superseded raw text never participates.
# A failed recognition still leaves the raw text usable, so it stays searchable;
# the user can always trace the old wording from the record detail view.
CURRENT_RAW_TEXT = (
    "NOT EXISTS (SELECT 1 FROM records child WHERE child.supersedes_record_id = r.id)"
)

# Tasks and records associated with a deleted (archived) goal leave the default
# results; records with no goal link stay searchable.
ARCHIVED_GOAL_EXCLUDED = "(g.id IS NULL OR g.status != 'archived')"


def excerpt(text: str, query: str) -> str:
    """A short, plain-text window around the first literal hit of ``query``.

    The whole snippet — ellipses included — is at most ``EXCERPT_LIMIT``
    characters. When the text is longer, a window is chosen that contains the
    full hit: the query is never cut in half. The query itself is treated as
    ordinary characters, so ``%`` and ``_`` carry no wildcard meaning.
    """

    hit = text.find(query)
    if hit < 0:
        return text[:EXCERPT_LIMIT] + ("…" if len(text) > EXCERPT_LIMIT else "")
    if len(text) <= EXCERPT_LIMIT:
        return text
    # A long query must survive whole. Queries reach 120 chars, so once the hit
    # can no longer fit beside a 40-char context window, only the hit is kept.
    if len(query) + 1 > EXCERPT_LIMIT - 40:
        start = hit
        end = min(len(text), hit + EXCERPT_LIMIT)
        snippet = text[start:end]
        prefix = "…" if start > 0 else ""
        if end < len(text):
            # Trim one character so the trailing ellipsis still fits the budget.
            snippet = snippet[: EXCERPT_LIMIT - len(prefix) - 1]
            return prefix + snippet + "…"
        return (prefix + snippet)[:EXCERPT_LIMIT]
    # Reserve room for the ellipsis marks before laying out the snippet body.
    leading_needed = hit > 0
    trailing_needed = hit + len(query) < len(text)
    body = EXCERPT_LIMIT - int(leading_needed) - int(trailing_needed)
    context = min(40, hit)
    start = hit - context
    end = start + body
    if end > len(text):
        end = len(text)
        start = max(0, end - body)
    snippet = text[start:end]
    return ("…" if start > 0 else "") + snippet + ("…" if end < len(text) else "")


def _group(
    connection, total_sql: str, page_sql: str, params: dict, offset: int, limit: int
) -> dict:
    total = connection.execute(total_sql, params).fetchone()[0]
    if offset >= total:
        return {"items": [], "total": total, "offset": offset, "limit": limit}
    rows = connection.execute(page_sql, params | {"limit": limit, "offset": offset}).fetchall()
    return {"items": rows, "total": total, "offset": offset, "limit": limit}


def _goal_group(connection, query: str, offset: int, limit: int) -> dict:
    where = (
        "g.status != 'archived' AND ("
        "instr(g.title, :query) > 0 OR "
        "instr(g.description, :query) > 0 OR "
        "instr(g.success_criteria, :query) > 0)"
    )
    matched = (
        "CASE WHEN instr(g.title, :query) > 0 THEN 'title' "
        "WHEN instr(g.description, :query) > 0 THEN 'description' "
        "ELSE 'success_criteria' END"
    )
    # The excerpt must come from the field that actually matched, in the same
    # order as matched_field, so it always contains the user's query.
    match_text = (
        "CASE WHEN instr(g.title, :query) > 0 THEN g.title "
        "WHEN instr(g.description, :query) > 0 THEN g.description "
        "ELSE g.success_criteria END"
    )
    params = {"query": query}
    group = _group(
        connection,
        f"SELECT count(*) FROM goals g WHERE {where}",
        f"SELECT g.id, g.title, g.status, g.deadline, {matched} AS matched_field, "
        f"{match_text} AS match_text FROM goals g WHERE {where} "
        "ORDER BY g.updated_at DESC, g.id DESC LIMIT :limit OFFSET :offset",
        params,
        offset,
        limit,
    )
    group["items"] = [
        {
            "id": row["id"],
            "title": row["title"],
            "status": row["status"],
            "deadline": row["deadline"],
            "excerpt": excerpt(row["match_text"], query),
            "matched_field": row["matched_field"],
        }
        for row in group["items"]
    ]
    return group


def _task_group(connection, query: str, offset: int, limit: int) -> dict:
    where = (
        "g.status != 'archived' AND t.status != 'dropped' AND instr(t.title, :query) > 0"
    )
    joined = "FROM tasks t JOIN goals g ON g.id = t.goal_id"
    params = {"query": query}
    group = _group(
        connection,
        f"SELECT count(*) {joined} WHERE {where}",
        f"SELECT t.id, t.goal_id, g.title AS goal_title, t.title, t.status, t.due_on, "
        f"t.title AS match_text {joined} WHERE {where} "
        "ORDER BY g.updated_at DESC, t.priority DESC, t.id DESC "
        "LIMIT :limit OFFSET :offset",
        params,
        offset,
        limit,
    )
    group["items"] = [
        {
            "id": row["id"],
            "goal_id": row["goal_id"],
            "goal_title": row["goal_title"],
            "title": row["title"],
            "status": row["status"],
            "due_on": row["due_on"],
            "excerpt": excerpt(row["match_text"], query),
            "matched_field": "title",
        }
        for row in group["items"]
    ]
    return group


def _record_group(connection, query: str, offset: int, limit: int) -> dict:
    joined = (
        "FROM records r "
        "LEFT JOIN fact_events f ON f.record_id = r.id AND f.valid = 1 "
        "LEFT JOIN goals g ON g.id = COALESCE(f.goal_id, r.goal_id) "
        "LEFT JOIN tasks t ON t.id = COALESCE(f.task_id, r.task_id) "
        "LEFT JOIN goals tg ON tg.id = t.goal_id"
    )
    condition = (
        f"{CURRENT_RAW_TEXT} "
        "AND (instr(r.raw_text, :query) > 0 "
        "OR (f.id IS NOT NULL AND instr(f.statement, :query) > 0)) "
        f"AND {ARCHIVED_GOAL_EXCLUDED}"
    )
    # Contract order: raw_text wins over statement when both contain the query,
    # and the excerpt is taken from the same field that matched_field reports.
    matched = (
        "CASE WHEN instr(r.raw_text, :query) > 0 THEN 'raw_text' "
        "ELSE 'statement' END"
    )
    params = {"query": query}
    group = _group(
        connection,
        f"SELECT count(*) {joined} WHERE {condition}",
        f"SELECT r.id, COALESCE(f.goal_id, r.goal_id) AS goal_id, "
        f"COALESCE(f.task_id, r.task_id) AS task_id, g.title AS goal_title, "
        f"t.title AS task_title, r.occurred_on AS occurred_raw, "
        f"f.occurred_on AS occurred_fact, f.id AS fact_id, "
        f"r.analysis_status, CASE WHEN f.id IS NOT NULL THEN 'confirmed' "
        f"ELSE 'unconfirmed' END AS fact_state, {matched} AS matched_field, "
        f"CASE WHEN instr(r.raw_text, :query) > 0 THEN r.raw_text ELSE f.statement END "
        f"AS match_text "
        f"{joined} WHERE {condition} "
        "ORDER BY r.captured_at DESC, r.id DESC LIMIT :limit OFFSET :offset",
        params,
        offset,
        limit,
    )
    group["items"] = [
        {
            "id": row["id"],
            "goal_id": row["goal_id"],
            "task_id": row["task_id"],
            "goal_title": row["goal_title"],
            "task_title": row["task_title"],
            # A confirmed unknown date must not be inferred from the old raw text.
            "occurred_on": row["occurred_fact"] if row["fact_id"] is not None
            else row["occurred_raw"],
            "analysis_status": row["analysis_status"],
            "fact_state": row["fact_state"],
            "excerpt": excerpt(row["match_text"], query),
            "matched_field": row["matched_field"],
        }
        for row in group["items"]
    ]
    return group


def empty_groups() -> dict:
    return {name: {"items": [], "total": 0, "offset": 0, "limit": 7} for name in GROUPS}


class SearchService:
    """Literal unified search over the current material, entirely read-only."""

    def __init__(self, service) -> None:
        self.service = service

    def search(self, query, goals_offset=0, tasks_offset=0, records_offset=0, limit=7) -> dict:
        query = (query or "").strip()
        with self.service.database.read() as connection:
            if not query:
                return {
                    "query": "",
                    "groups": {
                        "goals": {"items": [], "total": 0, "offset": goals_offset, "limit": limit},
                        "tasks": {"items": [], "total": 0, "offset": tasks_offset, "limit": limit},
                        "records": {
                            "items": [],
                            "total": 0,
                            "offset": records_offset,
                            "limit": limit,
                        },
                    },
                    "revision": revision(connection),
                }
            return {
                "query": query,
                "groups": {
                    "goals": _goal_group(connection, query, goals_offset, limit),
                    "tasks": _task_group(connection, query, tasks_offset, limit),
                    "records": _record_group(connection, query, records_offset, limit),
                },
                "revision": revision(connection),
            }
