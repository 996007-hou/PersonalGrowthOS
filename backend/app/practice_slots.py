"""Clock candidates from saved constraints; manual minute budgets are not hard limits."""

from datetime import date


def union(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged = []
    for start, end in sorted(intervals):
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def practice_gaps(day: dict, goal_id: str, profile: dict | None) -> tuple[list, int]:
    active = (
        profile
        if profile and profile["from_date"] <= day["local_date"] <= profile["until_date"]
        else None
    )
    weekday = date.fromisoformat(day["local_date"]).weekday()
    windows = active["windows"][weekday] if active else [{"start": 480, "end": 1320}]
    buffer = active["buffer_minutes"] if active else 0
    occupied = [
        (max(0, event["start"] - buffer), min(1440, event["end"] + buffer))
        for event in day["events"]
        if not event.get("transparent", False)
    ]
    unclocked = 0
    for task in day["tasks"]:
        if task["goal_id"] == goal_id:
            continue
        start, end = task.get("start_minute"), task.get("end_minute")
        if start is not None and end is not None:
            occupied.append((start, end))
        else:
            unclocked += task["planned_minutes"]
    occupied = union(occupied)
    gaps = []
    for start, end in union([(window["start"], window["end"]) for window in windows]):
        cursor = start
        for busy_start, busy_end in occupied:
            if busy_end <= cursor or busy_start >= end:
                continue
            if busy_start > cursor:
                gaps.append((cursor, min(busy_start, end)))
            cursor = max(cursor, busy_end)
            if cursor >= end:
                break
        if cursor < end:
            gaps.append((cursor, end))
    return gaps, unclocked


def practice_candidates(gaps: list[tuple[int, int]], minutes: int) -> list[int]:
    candidates = []
    for preferred in (780, 1140, 540, 480):
        for start, end in gaps:
            choice = (max(start, preferred) + 9) // 10 * 10
            if choice + minutes <= end:
                if choice not in candidates:
                    candidates.append(choice)
                break
    for start, end in gaps:
        if end - start >= minutes and start not in candidates:
            candidates.append(start)
    return candidates[:3]
