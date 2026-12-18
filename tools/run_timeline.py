"""Where a job's read spent its time (first-run plan, Phase 6, Task 6.1).

    python3 tools/run_timeline.py <job folder>

Prints each stage (the folder's *_job.json files) and every AI call (ai_usage.jsonl: start offset, seconds, purpose,
model, output and reasoning tokens, cost), then the total and the critical path. Read-only. The read ends at the first
quiet gap of over 10 minutes; anything after it is listed as later work and not counted.

The critical path walks back from the last thing to finish: each step is whatever finished latest before it started
(2 s of slack for timestamps kept to the second); a tie goes to the later start, the more specific of the two. Gaps
between steps are waiting nobody's call explains.
"""
import json
import sys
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
    zero = min(row["start"] for row in items)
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


def _minutes(seconds):
    whole = int(round(seconds))
    return f"{whole // 60} min {whole % 60} s" if whole >= 60 else f"{whole} s"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not Path(argv[0]).is_dir():
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    data = timeline(argv[0])
    print("Stages")
    for row in data["stages"]:
        print(f"  {row['start_s']:7.1f} → {row['end_s']:7.1f}  {row['seconds']:6.1f} s  {row['name']}  {row['label']}")
    print("AI calls")
    for row in data["calls"]:
        print(f"  {row['start_s']:7.1f}  {row['seconds']:6.1f} s  {row['name']:<32} {row['model']:<28} "
              f"out {row['output_tokens']:>6}  thinking {row['reasoning_tokens']:>6}  US${row['cost_usd']:.4f}"
              f"{'' if row['ok'] else '  FAILED'}")
    print(f"Total {_minutes(data['total_s'])}, {len(data['calls'])} AI calls, US${data['cost_usd']:.4f}")
    if data["later"]:
        print(f"Later work, after a quiet gap of over {int(QUIET_S // 60)} min (not counted): "
              + ", ".join(f"{row['name']} at {_minutes(row['start_s'])}" for row in data["later"]))
    print("Critical path")
    previous = None
    for row in data["critical_path"]:
        wait = f"  (waited {row['start_s'] - previous:.1f} s)" if previous is not None and row["start_s"] - previous > SLACK_S else ""
        print(f"  {row['start_s']:7.1f} → {row['end_s']:7.1f}  {row['seconds']:6.1f} s  {row['name']}{wait}")
        previous = row["end_s"]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
