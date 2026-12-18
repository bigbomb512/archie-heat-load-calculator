#!/usr/bin/env python3
"""How many traced rooms could the local wall step outline on its own? (first-run plan, Phase 8, approach A, step 1)

    python3 tools/local_trace_check.py JOB_ID [JOB_ID ...] [--output ~/Documents/GitHub/archie-heat-load-calculator/output]

For each saved job, on a copy (never the job itself) with AI calls made to raise, every plan page that has accepted room
traces is replayed through today's local wall step, exactly as autonomous_tasks_service._p0_followup_packets runs it:
the saved wall styles, completed; the walls and enclosed spaces (_p0_walls_areas); the printed room names
(_p0_label_points). Each traced room is then classified:

    agrees              its printed name sits in a space that matches its accepted outline (overlap >= 90%, area
                        within 5%)
    differs             its name sits in a space of its own, but the space doesn't match
    space_shared        its space also holds another room's name (an open plan the local step didn't split)
    name_not_in_space   its name is printed, but in no enclosed space
    no_name_on_plan     no printed name was found for it on the page

Pages the local step can't run on (scanned, no wall styles, no scale) are listed with the reason.
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

AGREE_IOU = 0.90
AGREE_AREA = 0.05
MAIN_OUTPUT = Path.home() / "Documents" / "GitHub" / "archie-heat-load-calculator" / "output"
RESULTS = ("agrees", "differs", "space_shared", "name_not_in_space", "no_name_on_plan")


def name_key(name):
    """"Bed 2", "BED 2" and "B E D 2" alike; the app's "(1)" for a repeated name dropped ("Wir (1)" is "WIR")."""
    text = re.sub(r"\s*\(\d+\)\s*$", "", str(name or ""))
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _polygon(points):
    ring = [tuple(map(float, point)) for point in points or []]
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) < 3:
        return None
    shape = Polygon(ring)
    shape = shape if shape.is_valid else shape.buffer(0)
    return shape if shape.area > 0 else None


def classify(rooms, spaces, labels):
    """rooms: [{"name", "outline"}] (a room traced in parts appears once per part); spaces: [ring]; labels:
    [(name, (x, y))]. Returns {room name: {"result", "iou", "area_ratio"}}."""
    shapes = [shape for shape in (_polygon(ring) for ring in spaces) if shape is not None]
    # Each printed name goes to the smallest space holding it, as room_outline.assign_labels does.
    holders = defaultdict(set)
    home = []
    for name, point in labels:
        inside = [index for index, shape in enumerate(shapes) if shape.contains(Point(point))]
        index = min(inside, key=lambda i: shapes[i].area) if inside else None
        home.append((name_key(name), index))
        if index is not None:
            holders[index].add(name_key(name))
    outlines = defaultdict(list)
    for room in rooms:
        shape = _polygon(room.get("outline"))
        if shape is not None:
            outlines[room["name"]].append(shape)
    result = {}
    for name, parts in outlines.items():
        key = name_key(name)
        printed = [index for label_key, index in home if label_key == key]
        row = {"iou": None, "area_ratio": None}
        if not printed:
            row["result"] = "no_name_on_plan"
        elif all(index is None for index in printed):
            row["result"] = "name_not_in_space"
        else:
            held = {index for index in printed if index is not None}
            if any(holders[index] - {key} for index in held):
                row["result"] = "space_shared"
            else:
                traced, local = unary_union(parts), unary_union([shapes[index] for index in held])
                union = traced.union(local).area
                row["iou"] = round(traced.intersection(local).area / union, 4) if union else 0.0
                row["area_ratio"] = round(local.area / traced.area, 4)
                row["result"] = "agrees" if row["iou"] >= AGREE_IOU and abs(row["area_ratio"] - 1) <= AGREE_AREA \
                    else "differs"
        result[name] = row
    return result


def replay_page(root, page):
    """{"spaces", "labels"} from today's local wall step on one page of a job copy, or {"skipped": reason}."""
    from backend import autonomous_tasks_service as tasks
    root = Path(root)
    try:
        context = tasks._p0_context(root, page)
        calibration, _error = tasks._p0_calibration_ready(root, page, context)
        if not calibration:
            return {"skipped": "no calibration"}
        if tasks._p0_is_raster(root, page, context, calibration):
            return {"skipped": "raster"}
        styles = tasks._p0_wall_style_records(root, page)
        wall_style_ids, _borrowed = tasks._page_wall_style_ids(root, page, styles) if styles else ([], [])
        if not wall_style_ids:
            return {"skipped": "no wall styles"}
        wall_style_ids, _added = tasks._completed_wall_styles(root, page, context, calibration, wall_style_ids)
        _walls, areas, _segments = tasks._p0_walls_areas(root, page, context, calibration, wall_style_ids, False)
        labels = tasks._p0_label_points(root, page, context)
    except Exception as error:          # the page is reported; the job's other pages still run
        return {"skipped": f"{type(error).__name__}: {error}"[:300]}
    return {"spaces": [[list(point) for point in area.exterior.coords] for area in areas],
            "labels": [(name, (float(x), float(y))) for name, (x, y) in labels]}


def _copy(source, into):
    """A disposable copy of a saved job with its absolute paths pointed at the copy (scripts/retrace_job_copy)."""
    target = into / source.name
    subprocess.run(["cp", "-c", "-R", str(source), str(target)], check=True)
    old, new = str(source).encode(), str(target).encode()
    for path in target.rglob("*.json"):
        if path.is_symlink():
            raise ValueError(f"Link in the job copy: {path}")
        content = path.read_bytes()
        if old in content:
            path.write_bytes(content.replace(old, new))
    return target


def _snapshot(folder):
    return {str(path): path.stat().st_mtime_ns for path in folder.rglob("*") if path.is_file()}


def check_job(job_id, output):
    if not Path(output).is_absolute() or Path(output).resolve() != Path(output):
        raise ValueError(f"Give --output as a plain absolute path, not {output}")
    from backend import ai_provider, reviewer_room_geometry_service

    def no_ai(*_args, **_kwargs):
        raise RuntimeError("No AI calls in the local trace check.")
    ai_provider.get = ai_provider.recorded = no_ai
    source = Path(output) / "web_review" / job_id
    before = _snapshot(source)
    pages = {}
    with tempfile.TemporaryDirectory(prefix="local-trace-") as tmp:
        root = _copy(source, Path(tmp))
        records = reviewer_room_geometry_service.current_records(reviewer_room_geometry_service._paths(
            {"id": job_id, "review_dir": str(root)}))
        by_page = defaultdict(list)
        for row in records:
            if isinstance(row.get("page"), int):
                by_page[row["page"]].append({"name": row.get("room_label") or row.get("room_id"),
                                             "outline": row.get("points_image_px")})
        for page, rooms in sorted(by_page.items()):
            replay = replay_page(root, page)
            pages[page] = replay if "skipped" in replay else {"rooms": classify(rooms, replay["spaces"], replay["labels"]),
                                                              "spaces": len(replay["spaces"])}
    if _snapshot(source) != before:
        raise RuntimeError(f"The saved job {job_id} changed during the check")
    return pages


def _counts(pages):
    counts = dict.fromkeys(RESULTS, 0)
    for row in pages.values():
        for room in (row.get("rooms") or {}).values():
            counts[room["result"]] += 1
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("jobs", nargs="+")
    parser.add_argument("--output", type=Path, default=MAIN_OUTPUT)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    if args.json:
        target = args.json.resolve()
        if "web_review" in target.parts or target == args.output.resolve() or args.output.resolve() in target.parents:
            parser.error("--json must not be inside the saved jobs' output folder")
    everything, total = {}, dict.fromkeys(RESULTS, 0)
    for job in args.jobs:
        try:
            pages = check_job(job, args.output)
        except Exception as error:      # one job's failure never hides the others'
            everything[job] = {"error": f"{type(error).__name__}: {error}"[:300]}
            print(f"{job[:48]:48}  failed: {everything[job]['error']}")
            continue
        everything[job] = pages
        counts = _counts(pages)
        for key in RESULTS:
            total[key] += counts[key]
        print(f"{job[:48]:48}  " + ", ".join(f"{key} {counts[key]}" for key in RESULTS))
        for page, row in pages.items():
            if "skipped" in row:
                print(f"    page {page}: skipped ({row['skipped']})")
            else:
                for name, room in sorted(row["rooms"].items()):
                    if room["result"] != "agrees":
                        detail = f" (overlap {room['iou']:.0%}, area x{room['area_ratio']:.2f})" if room["iou"] is not None else ""
                        print(f"    page {page}: {name}: {room['result']}{detail}")
    rooms = sum(total.values())
    print("TOTAL  " + ", ".join(f"{key} {total[key]} ({total[key] / rooms:.0%})" if rooms else f"{key} 0" for key in RESULTS))
    if args.json:
        args.json.write_text(json.dumps(everything, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
