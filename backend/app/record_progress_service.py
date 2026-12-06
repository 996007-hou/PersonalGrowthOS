"""Seven-day actual minutes, with missing data and undated facts kept explicit."""

from datetime import timedelta

from backend.app.errors import AppError
from backend.app.service import revision


def totals(rows):
    known = [row["duration_minutes"] for row in rows if row["duration_minutes"] is not None]
    return {
        "records_count": len(rows),
        "actual_minutes": sum(known) if known else None,
        "unknown_duration_count": len(rows) - len(known),
        "zero_records_count": known.count(0),
    }


def progress(service, start, goal_id=None):
    try:
        end = start + timedelta(days=6)
    except OverflowError as error:
        raise AppError("VALIDATION_ERROR", "日期范围超出支持范围。") from error
    with service.database.read() as connection:
        where, parameters = "f.valid=1", []
        if goal_id:
            where += " AND f.goal_id=?"
            parameters.append(goal_id)
        where += " AND (f.occurred_on BETWEEN ? AND ? OR f.occurred_on IS NULL)"
        parameters.extend((start.isoformat(), end.isoformat()))
        rows = connection.execute(
            "SELECT f.occurred_on,f.duration_minutes FROM fact_events f "
            "JOIN records r ON r.id=f.record_id "
            "WHERE "
            + where
            + " AND NOT EXISTS (SELECT 1 FROM records child WHERE child.supersedes_record_id=r.id)",
            parameters,
        ).fetchall()
        days = [
            {
                "local_date": (start + timedelta(days=index)).isoformat(),
                **totals(
                    [
                        row
                        for row in rows
                        if row["occurred_on"] == (start + timedelta(days=index)).isoformat()
                    ]
                ),
            }
            for index in range(7)
        ]
        return {
            "from_date": start.isoformat(),
            "until_date": end.isoformat(),
            "days": days,
            "summary": totals([row for row in rows if row["occurred_on"] is not None]),
            "undated": totals([row for row in rows if row["occurred_on"] is None]),
            "revision": revision(connection),
        }
