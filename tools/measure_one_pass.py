#!/usr/bin/env python3
"""Measure the one-pass room trace on a saved job copy, without asking the AI (plan
docs/superpowers/plans/2026-11-30-one-pass-room-outlines.md, Task 2: Gate 1).

Each main plan page is traced with the job's own saved wall-style answer and the room names printed in its text layer
(one_pass_outlines.printed_labels), and the rooms are reported; with --scope,
they are scored against an approved room scope (room_scope_confirmation.json rows with include: true).

Usage:
    PYTHONPATH=. python3 tools/measure_one_pass.py <job copy folder> [--scope <room_scope_confirmation.json>]

Run it on copies only: reading a page caches its analysis in the job folder.
"""

import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai import one_pass_outlines, room_outline  # noqa: E402
from ai.page_inventory import level_key  # noqa: E402

OVERSIZED_M2 = 250.0     # room_outline.HOUSE_MAX_ENCLOSED_M2 once PR #59 is merged
WITHIN = 0.15            # a scope room's area counts as matched within 15 %


def _name_key(name):
    return " ".join(re.sub(r"\s*\(\d+\)$", "", str(name)).casefold().split())


def measure_page(root, page):
    """One page's trace, or {"skipped": reason}."""
    from backend import autonomous_tasks_service as tasks
    context = tasks._p0_context(root, page)
    calibration, error = tasks._p0_calibration_ready(root, page, context)
    if not calibration:
        return {"skipped": f"no calibration: {error}"}
    raster = tasks._p0_is_raster(root, page, context, calibration)
    if raster:
        return {"skipped": "raster page"}
    styles = tasks._p0_wall_style_records(root, page)
    if not styles or any(row.get("status") not in {"applied", "below_accuracy_bar"} for row in styles):
        return {"skipped": "no wall-style answer"}
    wall_style_ids = tasks._page_wall_style_ids(root, page, styles)[0]
    if not wall_style_ids:
        return {"skipped": "no wall styles chosen"}
    wall_style_ids, _added = tasks._completed_wall_styles(root, page, context, calibration, wall_style_ids)
    mm_per_px = context.get("declared_mm_per_px") or calibration["mm_per_px"]
    walls, segments = one_pass_outlines.page_walls(context["objects"], wall_style_ids, context["viewport"], mm_per_px)
    spatial = next((row for row in json.loads((root / "spatial_ocr.json").read_text()).get("pages", [])
                    if row.get("page") == page), {})
    labels, markers = one_pass_outlines.printed_labels(spatial, float(context.get("image_scale") or 1.0))
    result = one_pass_outlines.trace_page(walls, context["viewport"], mm_per_px, labels, segments, markers)
    area = lambda polygon: round(room_outline.area_m2(polygon, calibration["mm_per_px"]), 2)
    every = [area(room.polygon) for room in result.rooms] + [area(polygon) for polygon in result.unnamed] + \
            [area(polygon) for _reason, polygon in result.set_aside] + \
            [area(polygon) for _names, polygon in result.ambiguous]
    return {"level": tasks._page_level(root, page),
            "rooms": [{"name": room.name, "area_m2": area(room.polygon), "source": room.source} for room in result.rooms],
            "unnamed": [area(polygon) for polygon in result.unnamed],
            "set_aside": [{"reason": reason, "area_m2": area(polygon)} for reason, polygon in result.set_aside],
            "ambiguous": [{"names": names, "area_m2": area(polygon)} for names, polygon in result.ambiguous],
            "unplaced": result.unplaced, "printed_names": sorted({name for name, _point in labels}),
            "oversized": sum(1 for value in every if value > OVERSIZED_M2)}


def measure(job_root):
    from backend import autonomous_tasks_service as tasks
    root = Path(job_root)
    pages = {}
    for row in tasks._p0_main_geometry_pages(root):
        pages[str(row["page"])] = measure_page(root, row["page"])
    traced = [page for page in pages.values() if "rooms" in page]
    named = sum(len(page["rooms"]) for page in traced)
    total = named + sum(len(page["unnamed"]) + len(page["ambiguous"]) for page in traced)
    return {"pages": pages, "named_share": round(named / total, 3) if total else 0.0}


def score_against_scope(measured, scope_rows):
    """Each included scope room matched by level and name (case, spacing and a trailing " (n)" ignored) to a traced room
    on that level, the closest in area; counted when within 15 %."""
    available = {}
    for page in measured["pages"].values():
        for room in page.get("rooms", []):
            available.setdefault((level_key(page["level"]), _name_key(room["name"])), []).append(room["area_m2"])
    matched, within, missing, total = [], 0, [], 0.0
    for row in (row for row in scope_rows if row.get("include")):
        reference = float(row.get("area_m2") or 0)
        options = available.get((level_key(row.get("level")), _name_key(row.get("label"))), [])
        if not options:
            missing.append(f"{row.get('label')} ({row.get('level')})")
            continue
        best = min(options, key=lambda value: abs(value - reference))
        options.remove(best)
        close = reference > 0 and abs(best - reference) <= WITHIN * reference
        within += close
        total += best
        matched.append({"room": row.get("label"), "level": row.get("level"), "reference_m2": reference,
                        "traced_m2": best, "within_15pct": close})
    return {"matched": len(matched), "within_15pct": within, "total_m2": round(total, 2), "missing": missing,
            "rooms": matched}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("job_root")
    parser.add_argument("--scope")
    args = parser.parse_args(argv)
    measured = measure(args.job_root)
    if args.scope:
        measured["scope"] = score_against_scope(measured, json.loads(Path(args.scope).read_text())["rows"])
    print(json.dumps(measured, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
