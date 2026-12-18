#!/usr/bin/env python3
"""Would "load only" room shapes keep the load where it is? (first-run plan, Phase 7, the free first step)

    python3 tools/load_only_check.py JOB_ID [JOB_ID ...] [--output ~/Documents/GitHub/archie-heat-load-calculator/output]

For each saved job, on two copies (never the job itself), with AI calls made to raise:
- as saved: the model is rebuilt from the saved answers and the full load calculated;
- load only: the same, after each traced room is replaced by a simpler shape (tools/room_boxes.py): a squared box of
  the same area for a room the as-saved load cools (by its id in the confirmed room list), its plain bounding box for
  any other. Windows saved on a trace move to the box edge that replaced their wall. The app's own window step
  places the windows again on the new walls.
Prints both totals, the change, any drop (on the contractor's rule, oversizing beats undersizing), and every cooled room
whose load moves more than 15%.
"""

import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shapely.geometry import Polygon

from tools.room_boxes import rough_box, squared_box

ROOM_MOVE_PCT = 15.0
MAIN_OUTPUT = Path.home() / "Documents" / "GitHub" / "archie-heat-load-calculator" / "output"


def _key(label):
    return re.sub(r"[^a-z0-9]+", " ", str(label or "").lower()).strip()


def _direction(a, b):
    return math.atan2(b[1] - a[1], b[0] - a[0]) % math.pi


def _carried_edges(old_points, old_edges, new_points):
    """Each new edge takes the boundary (outside, inside, next tenancy...) of the old edge that runs the same way
    nearest to it, so an outside wall stays an outside wall."""
    def open_ring(points):
        return points[:-1] if len(points) > 1 and list(points[0]) == list(points[-1]) else points
    old_points, new_points = open_ring(old_points), open_ring(new_points)
    boundary = {edge.get("index"): edge.get("boundary", "unknown") for edge in old_edges or [] if isinstance(edge, dict)}
    old = [(old_points[i], old_points[(i + 1) % len(old_points)], boundary.get(i, "unknown"), i) for i in range(len(old_points))]
    edges = []
    for i in range(len(new_points)):
        a, b = new_points[i], new_points[(i + 1) % len(new_points)]
        middle = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        heading = _direction(a, b)

        def score(row):
            (p, q, _, _), turn = row, abs(_direction(row[0], row[1]) - heading)
            turn = min(turn, math.pi - turn)
            return (turn > math.radians(20), math.dist(middle, ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)))
        best = min(old, key=score) if old else None
        edges.append({"index": i, "boundary": best[2] if best else "unknown", "from": best[3] if best else None})
    return edges


def _nearest_edge(old_points, index, new_points):
    """The new edge that runs the same way nearest to old edge `index` (a window moves onto it)."""
    def open_ring(points):
        return points[:-1] if len(points) > 1 and list(points[0]) == list(points[-1]) else points
    old_points, new_points = open_ring(old_points), open_ring(new_points)
    a, b = old_points[index % len(old_points)], old_points[(index + 1) % len(old_points)]
    middle, heading = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), _direction(a, b)

    def score(i):
        p, q = new_points[i], new_points[(i + 1) % len(new_points)]
        turn = abs(_direction(p, q) - heading)
        return (min(turn, math.pi - turn) > math.radians(20), math.dist(middle, ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)))
    return min(range(len(new_points)), key=score)


def _overlap_pairs(rows):
    """Pairs (i, j) of rooms on the same page where one covers more than 5% of the other (the smaller's area)."""
    shapes = []
    for index, row in enumerate(rows):
        ring = row.get("points_image_px") or []
        shape = Polygon(ring).buffer(0) if len(ring) >= 3 else None
        if shape is not None and shape.area > 0:
            shapes.append((index, row.get("page"), shape))
    pairs = set()
    for n, (i, page, shape) in enumerate(shapes):
        for j, other_page, other in shapes[n + 1:]:
            if page == other_page and shape.intersection(other).area > 0.05 * min(shape.area, other.area):
                pairs.add((i, j))
    return pairs


def simplify_rooms(records, cooled, others="rough"):
    """(new records, counts): cooled rooms (by room id, or by name) squared, others rough; a trace without an area is
    kept as saved. others="keep" leaves every room that isn't cooled exactly as traced. Counts also how many rooms overlap another that didn't before, which a squared L can do to the room in its notch."""
    cooled_names = {_key(value) for value in cooled}
    rows, counts = [], {"squared": 0, "rough": 0, "unchanged": 0}
    for row in records:
        points = row.get("points_image_px") or []
        kind = "squared" if row.get("room_id") in cooled or _key(row.get("room_label")) in cooled_names else "rough"
        new = points if kind == "rough" and others == "keep" else (squared_box if kind == "squared" else rough_box)(points)
        if new is points:
            counts["unchanged"] += 1
            rows.append(dict(row))
            continue
        counts[kind] += 1
        carried = _carried_edges(points, row.get("edges"), new)
        simpler = {**row, "points_image_px": new, "edges": [{"index": e["index"], "boundary": e["boundary"]} for e in carried],
                   "snapped_line_ids": [None] * len(new), "note": f"load-only check: {kind} box"}
        if isinstance(row.get("edge_sources"), dict):
            # Who decided each wall (reviewer or AI) moves with it, and only onto walls that are classified.
            old_sources = row["edge_sources"]
            simpler["edge_sources"] = {str(e["index"]): old_sources[str(e["from"])] for e in carried
                                       if e["boundary"] != "unknown" and str(e["from"]) in old_sources}
        if isinstance(row.get("openings"), list):
            simpler["openings"] = [{**opening, "edge_index": _nearest_edge(points, opening["edge_index"], new)}
                                   if isinstance(opening, dict) and type(opening.get("edge_index")) is int else opening
                                   for opening in row["openings"]]
        rows.append(simpler)
    # Only overlaps the boxes made: a WIR traced inside its bedroom overlapped before.
    new_pairs = _overlap_pairs(rows) - _overlap_pairs(records)
    counts["overlapping"] = len({index for pair in new_pairs for index in pair})
    return rows, counts


def _room_kw(components):
    return sum(float(value or 0) for value in (components or {}).values())


def compare(as_saved, load_only):
    for name, result in (("as saved", as_saved), ("load only", load_only)):
        if result.get("error") or result.get("crashed") or not isinstance(result.get("total_kw"), (int, float)):
            return {"skipped": f"{name}: {result.get('error') or result.get('crashed') or 'no total'}"[:300]}
    saved, simple = float(as_saved["total_kw"]), float(load_only["total_kw"])
    moved = []
    for name, components in sorted((as_saved.get("rooms") or {}).items()):
        before, after = _room_kw(components), _room_kw((load_only.get("rooms") or {}).get(name))
        if before > 0 and abs(after - before) / before * 100 > ROOM_MOVE_PCT:
            moved.append({"name": name, "saved_kw": round(before, 2), "load_only_kw": round(after, 2),
                          "change_pct": round((after - before) / before * 100, 1)})
    return {"kw_saved": round(saved, 2), "kw_load_only": round(simple, 2), "change_kw": round(simple - saved, 2),
            "change_pct": round((simple - saved) / saved * 100, 1) if saved else None,
            "dropped": simple < saved, "rooms_moved": moved}


def worker(job_dir, project_file, out_file, cooled_file=None, others="rough"):
    """One calculation on one copy, in its own process (as tools/compare_job_versions.py does)."""
    from backend import ai_provider

    def no_ai(*_args, **_kwargs):
        raise RuntimeError("No AI calls in the load-only check.")
    ai_provider.get = ai_provider.recorded = no_ai
    from backend import ai_preliminary_service as model, calculation_service, house_windows_service, quick_fix_service
    from tools.compare_job_versions import _report_summary

    root = Path(job_dir)
    project = json.loads(Path(project_file).read_text(encoding="utf-8"))

    class Web:
        WEB_REVIEW = str(root.parent)

        def project_by_id(self, _project_id):
            return project

        def update_project(self, updated):
            project.update(updated)
            return project

        def safe_link(self, path):
            return str(path)

        def workflow_required_artifacts(self, *_args, **_kwargs):
            return []

    web, result = Web(), {}
    try:
        if cooled_file:
            path = root / "reviewer_room_geometry.json"
            artifact = json.loads(path.read_text(encoding="utf-8"))
            artifact["records"], result["shapes"] = simplify_rooms(artifact.get("records") or [],
                                                                   set(json.loads(Path(cooled_file).read_text())), others)
            path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
        # As the app's own calculation does first (calculation_service, model_and_calculate): windows on the rooms as
        # they are now, then the model rebuilt when its inputs are out of date.
        house_windows_service.apply(web, project, root)
        model._assemble(web, project)
        paths = model._paths(project)
        scope = model._room_scope_state(paths, model._read(paths["current_set"], {}))
        rows = calculation_service._rows(scope, quick_fix_service.cooled_choices(root))
        model._confirm_room_scope(paths, {"reviewer": "Load-only check", "rows": rows,
                                          "candidate_fingerprint": scope.get("candidate_fingerprint", "")})
        result["cooled_ids"] = sorted(str(row["key"]) for row in rows if row.get("include") and row.get("key"))
        result.update(_report_summary(model._calculate(web, project, scope="full")))
    except BaseException as error:          # a job that can't be calculated is itself a finding
        result["error"] = f"{type(error).__name__}: {error}"[:400]
    Path(out_file).write_text(json.dumps(result, default=str), encoding="utf-8")


def _snapshot(folder):
    return {str(path): path.stat().st_mtime_ns for path in folder.rglob("*") if path.is_file()}


def _run(job_id, output, work, name, cooled_file=None, others="rough"):
    from tools.compare_job_versions import _copy_job
    into = work / name
    into.mkdir()
    job_dir, project_file = _copy_job(job_id, output, into)
    out_file = work / f"{name}.json"
    command = [sys.executable, __file__, "--worker", "--job-dir", str(job_dir), "--project", str(project_file),
               "--result", str(out_file)] + (["--cooled", str(cooled_file), "--others", others] if cooled_file else [])
    done = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=3600)
    if done.returncode or not out_file.is_file():
        return {"crashed": done.stderr[-800:]}
    return json.loads(out_file.read_text(encoding="utf-8"))


def check(job_id, output, others="rough"):
    source = Path(output) / "web_review" / job_id
    before = _snapshot(source)
    with tempfile.TemporaryDirectory(prefix="load-only-") as tmp:
        work = Path(tmp)
        as_saved = _run(job_id, output, work, "as_saved")
        cooled = work / "cooled.json"
        cooled.write_text(json.dumps(as_saved.get("cooled_ids") or sorted(as_saved.get("rooms") or {})), encoding="utf-8")
        load_only = _run(job_id, output, work, "load_only", cooled, others) if not as_saved.get("error") else {}
    if _snapshot(source) != before:
        raise RuntimeError(f"The saved job {job_id} changed during the check")
    return {"job": job_id, "shapes": load_only.get("shapes"), "saved_included": as_saved.get("included"),
            **compare(as_saved, load_only)}


def _print(row):
    if row.get("skipped"):
        print(f"{row['job'][:48]:48}  skipped: {row['skipped']}")
        return
    flag = "  DROP" if row["dropped"] else ""
    print(f"{row['job'][:48]:48}  {row['kw_saved']:6.2f} kW -> {row['kw_load_only']:6.2f} kW "
          f"({row['change_kw']:+.2f} kW, {row['change_pct']:+.1f}%){flag}   shapes {row['shapes']}")
    for room in row["rooms_moved"]:
        print(f"    {room['name']}: {room['saved_kw']} -> {room['load_only_kw']} kW ({room['change_pct']:+.1f}%)")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("jobs", nargs="*")
    parser.add_argument("--output", type=Path, default=MAIN_OUTPUT)
    parser.add_argument("--json", type=Path, help="Also save the rows here")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--job-dir", help=argparse.SUPPRESS)
    parser.add_argument("--project", help=argparse.SUPPRESS)
    parser.add_argument("--result", help=argparse.SUPPRESS)
    parser.add_argument("--cooled", help=argparse.SUPPRESS)
    parser.add_argument("--others", choices=("rough", "keep"), default="rough",
                        help="rooms that aren't cooled: a rough box (default) or kept as traced")
    args = parser.parse_args(argv)
    if args.worker:
        worker(args.job_dir, args.project, args.result, args.cooled, args.others)
        return 0
    rows = []
    for job in args.jobs:
        try:
            row = check(job, args.output, args.others)
        except Exception as error:          # one job's failure never hides the others'
            row = {"job": job, "skipped": f"{type(error).__name__}: {error}"[:300]}
        rows.append(row)
        _print(row)
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
