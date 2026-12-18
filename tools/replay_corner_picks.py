#!/usr/bin/env python3
"""Does picking drawn corners need the model's full thinking? (first-run plan, Task 6.4) PAID: about US$0.002 a call.

    OPENROUTER_API_KEY=... python3 tools/replay_corner_picks.py JOB_ID [JOB_ID ...] --out FILE.json [--cap-usd 0.30]

Each saved corner question (ai_tasks/P0_outline_corners/*, its current run: the same prompt and images) is sent to the
model corner picks use (ai_provider.OPENROUTER_STEP_MODELS["OUTLINES"]) twice: at today's setting (the model's own
thinking) and at low thinking. Each answer is compared with the saved one: the same corners in the same order, from
any start and in either direction. Saved jobs are only read; nothing is written but --out (outside output/). Calls
stop once the money spent reaches --cap-usd.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MAIN_OUTPUT = Path.home() / "Documents" / "GitHub" / "archie-heat-load-calculator" / "output"
SETTINGS = ("default", "low")


def _corners(reply):
    try:
        value = json.loads(reply) if isinstance(reply, str) else reply
    except (TypeError, ValueError):
        return None
    corners = value.get("corners") if isinstance(value, dict) else None
    return [int(item) for item in corners] if isinstance(corners, list) and all(
        isinstance(item, int) and not isinstance(item, bool) for item in corners) else None


def same_outline(first, second):
    """The same corners in the same order around the room, from any start and in either direction."""
    if not first or not second or len(first) != len(second):
        return False
    doubled = list(first) * 2
    for candidate in (list(second), list(reversed(second))):
        if any(doubled[start:start + len(candidate)] == candidate for start in range(len(first))):
            return True
    return False


def questions(job_root):
    """[{"name", "prompt", "images", "saved"}] for each saved corner question's current run."""
    rows = []
    for folder in sorted((Path(job_root) / "ai_tasks" / "P0_outline_corners").glob("*")):
        try:
            run = folder / json.loads((folder / "current.json").read_text(encoding="utf-8"))["run_path"]
            prompt = (run / "prompt.md").read_text(encoding="utf-8")
            record = json.loads((run / "record.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        images = sorted(run.glob("image-*.png"), key=lambda path: int(path.stem.split("-")[1]))
        rows.append({"name": folder.name, "prompt": prompt, "images": [str(path) for path in images],
                     "saved": _corners(record.get("reply"))})
    return rows


def summarise(results):
    summary = {}
    for row in results:
        total = summary.setdefault(row["setting"], {"questions": 0, "same_as_saved": 0, "reasoning_tokens": 0,
                                                    "seconds": 0, "cost_usd": 0.0})
        total["questions"] += 1
        total["same_as_saved"] += 1 if row.get("same_as_saved") else 0
        total["reasoning_tokens"] += row.get("reasoning_tokens") or 0
        total["seconds"] += row.get("seconds") or 0
        total["cost_usd"] += row.get("cost_usd") or 0.0
    return summary


def _ask(question, setting):
    from backend import ai_provider
    provider = ai_provider.OpenRouterProvider(model=ai_provider.OPENROUTER_STEP_MODELS["OUTLINES"])
    provider.step = "OUTLINES"
    if setting != "default":
        provider.reasoning_effort = setting
    try:
        reply, raw = provider.propose(question["prompt"], question["images"])
    except ai_provider.InvalidProviderReply as error:
        reply, raw = None, error.args[1] if len(error.args) > 1 else {}
    usage = (raw or {}).get("usage") or {}
    corners = _corners(reply)
    return {"setting": setting, "corners": corners, "same_as_saved": same_outline(question["saved"], corners),
            "reasoning_tokens": usage.get("reasoning_output_tokens"), "output_tokens": usage.get("output_tokens"),
            "cost_usd": usage.get("cost_usd") or 0.0, "seconds": (raw or {}).get("seconds")}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("jobs", nargs="+")
    parser.add_argument("--output", type=Path, default=MAIN_OUTPUT)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cap-usd", type=float, default=0.30)
    args = parser.parse_args(argv)
    out = args.out.resolve()
    if args.output.resolve() == out or args.output.resolve() in out.parents:
        parser.error("--out must not be inside the saved jobs' output folder")
    results, spent = [], 0.0
    for job in args.jobs:
        for question in questions(args.output / "web_review" / job):
            for setting in SETTINGS:
                if spent >= args.cap_usd:
                    print(f"Stopped at the US${args.cap_usd:.2f} cap.")
                    break
                try:
                    row = _ask(question, setting)
                except Exception as error:      # one failed call is reported; the others still run
                    row = {"setting": setting, "error": f"{type(error).__name__}: {error}"[:300]}
                spent += row.get("cost_usd") or 0.0
                row.update(job=job, question=question["name"], saved=question["saved"])
                results.append(row)
                print(f"{job[:30]:30} {question['name'][:32]:32} {setting:8} "
                      f"{'same' if row.get('same_as_saved') else 'DIFFERENT':9} "
                      f"thinking {row.get('reasoning_tokens') or 0:6}  {row.get('seconds') or 0:5.1f}s  "
                      f"US${row.get('cost_usd') or 0:.4f}  {row.get('error', '')}")
    summary = summarise([row for row in results if "error" not in row])
    for setting, total in summary.items():
        print(f"{setting:8} same as saved {total['same_as_saved']}/{total['questions']}, thinking "
              f"{total['reasoning_tokens']} tokens, {total['seconds']:.0f}s, US${total['cost_usd']:.4f}")
    print(f"Spent US${spent:.4f}")
    out.write_text(json.dumps({"summary": summary, "results": results}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
