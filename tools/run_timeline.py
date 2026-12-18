"""Where a job's read spent its time (first-run plan, Phase 6, Task 6.1).

    python3 tools/run_timeline.py <job folder>

Prints each stage, every AI call (start offset, seconds, purpose, model, output and thinking tokens, cost), the total
and the critical path. Read-only. How the read is measured: backend/read_timeline.py.
"""
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.read_timeline import QUIET_S, SLACK_S, timeline  # noqa: E402  (timeline is this tool's API too)


def _minutes(seconds):
    whole = int(round(seconds))
    return f"{whole // 60} min {whole % 60} s" if whole >= 60 else f"{whole} s"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not Path(argv[0]).is_dir():
        print("python3 tools/run_timeline.py <job folder>", file=sys.stderr)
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
