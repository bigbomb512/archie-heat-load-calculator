"""Where a job's read spent its time (first-run plan, Phase 6, Task 6.1); printed by tools/run_timeline.py.

Prints each stage (the folder's *_job.json files) and every AI call (ai_usage.jsonl: start offset, seconds, purpose,
model, output and reasoning tokens, cost), then the total and the critical path. Read-only. The read starts with page
reading or the first AI call (not at upload: the check screen waits for Start) and ends at the first quiet gap of over
10 minutes; anything after it is listed as later work and not counted.

The critical path walks back from the last thing to finish: each step is whatever finished latest before it started
(2 s of slack for timestamps kept to the second); a tie goes to the later start, the more specific of the two. Gaps
between steps are waiting nobody's call explains.
"""
import json
import math
from datetime import datetime, timedelta
from pathlib import Path

SLACK_S = 2.0
QUIET_S = 600.0  # a lull this long ends the read: what follows is later work (a load worked out again by hand)


def _time(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else None


def _stages(root):
    rows = []
    for path in sorted(root.glob("*_job.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        start = _time(data.get("started_at") or data.get("queued_at"))
        end = _time(data.get("finished_at") or data.get("completed_at"))
        if start and end is None and isinstance(data.get("seconds"), (int, float)):
            end = start + timedelta(seconds=float(data["seconds"]))
        if start and end and end >= start:
            rows.append({"kind": "stage", "name": path.name[:-len("_job.json")], "label": data.get("step_label", ""),
                         "start": start, "end": end, "status": data.get("status", "")})
    return rows


def _calls(root):
    rows = []
    try:
        lines = (root / "ai_usage.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        start = _time(entry.get("at")) if isinstance(entry, dict) else None
        seconds = entry.get("seconds") if start else None
        if not isinstance(seconds, (int, float)) or seconds < 0:
            continue
        rows.append({"kind": "call", "name": str(entry.get("purpose") or "?"), "model": entry.get("model", ""),
                     "start": start, "end": start + timedelta(seconds=float(seconds)), "ok": entry.get("ok", True),
                     "output_tokens": entry.get("output_tokens") or 0,
                     "reasoning_tokens": entry.get("reasoning_output_tokens") or 0,
                     "cost_usd": float(entry.get("cost_usd") or 0)})
    return rows


def _critical_path(items):
    if not items:
        return []
    latest = lambda rows: max(rows, key=lambda row: (row["end"], row["start"]))
    path = [latest(items)]
    while True:
        current = path[-1]
        limit = current["start"] + timedelta(seconds=SLACK_S)
        before = [row for row in items if row is not current and row["end"] <= limit and row["start"] < current["start"]]
        if not before:
            return path[::-1]
        path.append(latest(before))


def timeline(root):
    """{"stages", "calls", "critical_path", "total_s", "cost_usd"}; offsets in seconds from the first start."""
    root = Path(root)
    stages, calls = _stages(root), _calls(root)
    items = sorted(stages + calls, key=lambda row: row["start"])
    # The read starts with page reading or the first AI call: since the check screen (PR A) the upload's free local
    # read can sit any length of time before Start. Work that finished before then isn't part of the read.
    starts = [row["start"] for row in items if row["kind"] == "call" or row["name"] == "page_inventory"]
    if starts:
        begin = min(starts)
        items = [row for row in items if row["end"] > begin]
    if not items:
        return {"stages": [], "calls": [], "critical_path": [], "later": [], "total_s": 0, "cost_usd": 0.0}
    read, later, reach = [], [], None
    for row in items:
        if reach is not None and (later or (row["start"] - reach).total_seconds() > QUIET_S):
            later.append(row)
            continue
        read.append(row)
        reach = row["end"] if reach is None else max(reach, row["end"])
    stages = [row for row in read if row["kind"] == "stage"]
    calls = [row for row in read if row["kind"] == "call"]
    items = read
    zero = min(starts) if starts else min(row["start"] for row in items)
    offset = lambda row: {**{key: value for key, value in row.items() if key not in ("start", "end")},
                          "start_s": round((row["start"] - zero).total_seconds(), 1),
                          "end_s": round((row["end"] - zero).total_seconds(), 1),
                          "seconds": round((row["end"] - row["start"]).total_seconds(), 1)}
    by_start = lambda rows: sorted(rows, key=lambda row: (row["start"], row["end"]))
    return {"stages": [offset(row) for row in by_start(stages)],
            "calls": [offset(row) for row in by_start(calls)],
            "critical_path": [offset(row) for row in _critical_path(items)],
            "later": [offset(row) for row in by_start(later)],
            "total_s": round((max(row["end"] for row in items) - zero).total_seconds(), 1),
            "cost_usd": round(sum(row["cost_usd"] for row in calls), 6)}


USUAL_FALLBACK_MIN = 5
_USUAL_CACHE = {}


def _status(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def usual_minutes(review_root, count=5):
    """"Usually about N minutes" (first-run plan, Task 6.5): the median of the last `count` finished reads in
    `review_root` (the new job and the tracing both done), measured as timeline() does, rounded up to whole minutes;
    USUAL_FALLBACK_MIN without any. Worked out again only when a job's status files change."""
    try:
        folders = [entry for entry in Path(review_root).iterdir() if (entry / "new_job_job.json").is_file()]
    except OSError:
        return USUAL_FALLBACK_MIN
    stamp = lambda path: path.stat().st_mtime_ns if path.is_file() else 0
    signature = tuple(sorted((folder.name, stamp(folder / "new_job_job.json"), stamp(folder / "drawing_tasks_job.json"))
                             for folder in folders))
    key = str(Path(review_root).resolve())
    if _USUAL_CACHE.get(key, (None,))[0] == signature:
        return _USUAL_CACHE[key][1]
    finished = []
    for folder in folders:
        new_job = _status(folder / "new_job_job.json")
        started = _time(new_job.get("started_at"))
        if started and new_job.get("status") == "done" and _status(folder / "drawing_tasks_job.json").get("status") == "done":
            finished.append((started, folder))
    seconds = sorted(total for total in (timeline(folder)["total_s"] for _, folder in
                                         sorted(finished, key=lambda row: row[0], reverse=True)[:count]) if total > 0)
    if not seconds:
        minutes = USUAL_FALLBACK_MIN
    else:
        middle = len(seconds) // 2
        median = seconds[middle] if len(seconds) % 2 else (seconds[middle - 1] + seconds[middle]) / 2
        minutes = max(1, math.ceil(median / 60))
    _USUAL_CACHE[key] = (signature, minutes)
    return minutes
