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

from collections import defaultdict

from shapely.geometry import Polygon
from shapely.ops import unary_union

from tools.room_boxes import rough_box, squared_box

ROOM_MOVE_PCT = 15.0
MAIN_OUTPUT = Path.home() / "Documents" / "GitHub" / "archie-heat-load-calculator" / "output"


def _key(label):
    return re.sub(r"[^a-z0-9]+", " ", str(label or "").lower()).strip()


def _open_ring(points):
    return points[:-1] if len(points) > 1 and list(points[0]) == list(points[-1]) else points


def _edges(points):
    """[(a, b, outward facing in radians)] for an open ring; outward from the ring's own winding, as the app does."""
    ring = _open_ring(points)
    twice_area = sum(ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1]
                     for i in range(len(ring)))
    sign = 1 if twice_area > 0 else -1
    rows = []
    for i in range(len(ring)):
        a, b = ring[i], ring[(i + 1) % len(ring)]
        rows.append((a, b, math.atan2(-(b[0] - a[0]) * sign, (b[1] - a[1]) * sign)))
    return rows


def _turn(left, right):
    turn = abs(left - right) % (2 * math.pi)
    return min(turn, 2 * math.pi - turn)


def _to_segment(point, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = 0.0 if not length else max(0.0, min(1.0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / length))
    return math.dist(point, (a[0] + t * dx, a[1] + t * dy))


def _closest(edge, candidates):
    """Index of the candidate edge that faces the same way (within 45 degrees) and lies nearest to `edge`'s middle.
    Facing, not just direction: a recessed wall must not hand its window to the opposite wall, which faces the other
    way to the sun. Distance to the whole segment: a wall traced in two pieces is still one wall."""
    a, b, facing = edge
    middle = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    return min(range(len(candidates)), key=lambda i: (_turn(candidates[i][2], facing) > math.radians(45),
                                                      _to_segment(middle, candidates[i][0], candidates[i][1])))


def _carried_edges(old_points, old_edges, new_points):
    """Each new edge takes the boundary (outside, inside, next tenancy...) of the old edge facing the same way nearest
    to it, so an outside wall stays an outside wall."""
    boundary = {edge.get("index"): edge.get("boundary", "unknown") for edge in old_edges or [] if isinstance(edge, dict)}
    old = _edges(old_points)
    edges = []
    for i, edge in enumerate(_edges(new_points)):
        source = _closest(edge, old) if old else None
        edges.append({"index": i, "boundary": boundary.get(source, "unknown"), "from": source})
    return edges


def _nearest_edge(old_points, index, new_points):
    """The new edge a window or a no-glazing mark on old edge `index` moves to."""
    old = _edges(old_points)
    return _closest(old[index % len(old)], _edges(new_points))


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


def _signed_area(points):
    ring = _open_ring(points)
    return sum(ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1]
               for i in range(len(ring))) / 2


def _wound_like(points, like):
    """`points` wound the same way as `like`: the app reads a trace wound the other way as having no area
    (ai/geometry_resolution.py, polygon_area), and every saved trace is wound its way."""
    if len(points) < 3 or len(like) < 3 or _signed_area(points) * _signed_area(like) >= 0:
        return points
    closed = len(points) > 1 and list(points[0]) == list(points[-1])
    ring = list(reversed(_open_ring(points)))
    return ring + [ring[0]] if closed else ring


def _cut_back(box, cooled_area, like):
    """`box` less `cooled_area`: its largest remaining piece, closed as `like` is; `like` itself when nothing is left."""
    rest = Polygon(box).buffer(0).difference(cooled_area)
    pieces = [rest] if rest.geom_type == "Polygon" else [g for g in getattr(rest, "geoms", []) if g.geom_type == "Polygon"]
    pieces = [piece.simplify(0) for piece in pieces if piece.area > 0]
    if not pieces:
        return like
    biggest = max(pieces, key=lambda piece: piece.area)
    if biggest.interiors:
        return like          # a cooled room lies inside it: a trace can't hold a hole, so it stays as traced
    corners = [[float(x), float(y)] for x, y in list(biggest.exterior.coords)[:-1]]
    return corners + [corners[0]] if len(like) > 1 and list(like[0]) == list(like[-1]) else corners


def simplify_rooms(records, cooled, others="rough", cooled_shape="square", in_use=None):
    """(new records, counts): cooled rooms (by room id, or by name) squared, others rough; a trace without an area is
    kept as saved. others="keep" leaves every room that isn't cooled exactly as traced; cooled_shape="keep" leaves every
    cooled room exactly as traced. Counts also how many rooms overlap another that didn't before, which a squared L can do to the room in its notch."""
    cooled_names = {_key(value) for value in cooled}
    rows, counts = [], {"squared": 0, "rough": 0, "unchanged": 0}

    def is_cooled(row):
        return row.get("room_id") in cooled or _key(row.get("room_label")) in cooled_names

    def cooled_outline(row):
        points = row.get("points_image_px") or []
        return points if cooled_shape == "keep" else squared_box(points)
    # others="rough-clipped" / "square-clipped": a box cut back wherever it would cover a cooled room on its page, so the app never
    # has to drop the cooled room for an overlap.
    cooled_areas = defaultdict(list)
    clipped = others in {"rough-clipped", "square-clipped"}
    if clipped:
        for row in records:
            if in_use is not None and row.get("trace_id") not in in_use:
                continue          # an out-of-date trace the app ignores: only traces in use cut a rough box back
            ring = cooled_outline(row) if is_cooled(row) else []
            if len(ring) >= 3 and Polygon(ring).buffer(0).area > 0:
                cooled_areas[row.get("page")].append(Polygon(ring).buffer(0))
    for row in records:
        points = row.get("points_image_px") or []
        kind = "squared" if is_cooled(row) else "rough"
        kept = (kind == "rough" and others == "keep") or (kind == "squared" and cooled_shape == "keep")
        if kept:
            new = points
        elif kind == "squared":
            new = squared_box(points)
        else:
            # "square-clipped": the room's own area as a box (squared_box), so it can't outgrow a size limit the app
            # sets for its room type, as a bounding box can.
            new = squared_box(points) if others == "square-clipped" else rough_box(points)
            if clipped and new is not points and cooled_areas.get(row.get("page")):
                new = _cut_back(new, unary_union(cooled_areas[row.get("page")]), points)
        if new is not points:
            new = _wound_like(new, points)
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
        if isinstance(row.get("openings_none_edges"), list):
            simpler["openings_none_edges"] = sorted({_nearest_edge(points, index, new) for index in row["openings_none_edges"]
                                                     if type(index) is int})
        if isinstance(row.get("openings"), list):
            simpler["openings"] = [{**opening, "edge_index": _nearest_edge(points, opening["edge_index"], new)}
                                   if isinstance(opening, dict) and type(opening.get("edge_index")) is int else opening
                                   for opening in row["openings"]]
            if "openings_none_edges" in simpler:
                # Two old walls can land on one box edge: a window there beats "no glass" (a bigger load, never smaller).
                glazed = {opening.get("edge_index") for opening in simpler["openings"] if isinstance(opening, dict)}
                simpler["openings_none_edges"] = [index for index in simpler["openings_none_edges"] if index not in glazed]
        if "openings_none_edges" in simpler:
            # The app records "no glass" only on outside or mall walls; a mark that lands elsewhere is dropped (more
            # glass, never less).
            boundaries = {edge["index"]: edge["boundary"] for edge in simpler["edges"]}
            simpler["openings_none_edges"] = [index for index in simpler["openings_none_edges"]
                                              if boundaries.get(index) in {"external", "mall"}]
        rows.append(simpler)
    # Only overlaps the boxes made: a WIR traced inside its bedroom overlapped before.
    new_pairs = _overlap_pairs(rows) - _overlap_pairs(records)
    counts["overlapping"] = len({index for pair in new_pairs for index in pair})
    return rows, counts


def _room_kw(components):
    return sum(float(value or 0) for value in (components or {}).values())


def compare(as_saved, load_only):
    before = as_saved.get("choices") or {}
    after = load_only.get("choices")
    left_out = sorted(key for key, include in before.items() if include and not (after or {}).get(key, False)) \
        if after is not None else []
    for name, result in (("as saved", as_saved), ("load only", load_only)):
        if result.get("error") or result.get("crashed") or not isinstance(result.get("total_kw"), (int, float)):
            skipped = {"skipped": f"{name}: {result.get('error') or result.get('crashed') or 'no total'}"[:300]}
            return {**skipped, "rooms_left_out": left_out} if left_out else skipped
    saved, simple = float(as_saved["total_kw"]), float(load_only["total_kw"])
    moved = []
    for name, components in sorted((as_saved.get("rooms") or {}).items()):
        before, after = _room_kw(components), _room_kw((load_only.get("rooms") or {}).get(name))
        if before > 0 and abs(after - before) / before * 100 > ROOM_MOVE_PCT:
            moved.append({"name": name, "saved_kw": round(before, 2), "load_only_kw": round(after, 2),
                          "change_pct": round((after - before) / before * 100, 1)})
    return {"rooms_left_out": left_out, "kw_saved": round(saved, 2), "kw_load_only": round(simple, 2), "change_kw": round(simple - saved, 2),
            "change_pct": round((simple - saved) / saved * 100, 1) if saved else None,
            "dropped": simple < saved, "rooms_moved": moved}


def baseline_choices(rows):
    """{room id: cooled or not} from the as-saved confirmed room list, so the load-only run cools exactly those rooms
    (a changed area would otherwise make the app fall back to its default list)."""
    return {str(row["key"]): bool(row.get("include")) for row in rows if row.get("key")}


def worker(job_dir, project_file, out_file, cooled_file=None, others="rough", cooled_shape="square"):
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
    baseline = json.loads(Path(cooled_file).read_text(encoding="utf-8")) if cooled_file else None
    try:
        if baseline:
            path = root / "reviewer_room_geometry.json"
            artifact = json.loads(path.read_text(encoding="utf-8"))
            from backend import reviewer_room_geometry_service
            in_use = {row.get("trace_id") for row in
                      reviewer_room_geometry_service.current_records(reviewer_room_geometry_service._paths(project))}
            artifact["records"], result["shapes"] = simplify_rooms(artifact.get("records") or [],
                                                                   set(baseline["cooled"]), others, cooled_shape, in_use)
            path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
        # As the app's own calculation does first (calculation_service, model_and_calculate): windows on the rooms as
        # they are now, then the model rebuilt when its inputs are out of date.
        house_windows_service.apply(web, project, root)
        model._assemble(web, project)
        paths = model._paths(project)
        scope = model._room_scope_state(paths, model._read(paths["current_set"], {}))
        rows = calculation_service._rows(scope, baseline["choices"] if baseline else quick_fix_service.cooled_choices(root))
        result["choices"] = baseline_choices(rows)      # before confirming: confirming fails if the app drops every room
        model._confirm_room_scope(paths, {"reviewer": "Load-only check", "rows": rows,
                                          "candidate_fingerprint": scope.get("candidate_fingerprint", "")})
        result.update(_report_summary(model._calculate(web, project, scope="full")))
    except BaseException as error:          # a job that can't be calculated is itself a finding
        result["error"] = f"{type(error).__name__}: {error}"[:400]
    Path(out_file).write_text(json.dumps(result, default=str), encoding="utf-8")


def _snapshot(folder):
    return {str(path): path.stat().st_mtime_ns for path in folder.rglob("*") if path.is_file()}


def _run(job_id, output, work, name, cooled_file=None, others="rough", cooled_shape="square"):
    from tools.compare_job_versions import _copy_job
    into = work / name
    into.mkdir()
    job_dir, project_file = _copy_job(job_id, output, into)
    if Path(json.loads(project_file.read_text(encoding="utf-8")).get("review_dir", "")).resolve() != job_dir.resolve():
        raise RuntimeError(f"The copy of {job_id} still points at the saved job; nothing was run")
    out_file = work / f"{name}.json"
    command = [sys.executable, __file__, "--worker", "--job-dir", str(job_dir), "--project", str(project_file),
               "--result", str(out_file)] + (["--cooled", str(cooled_file), "--others", others, "--cooled-shape", cooled_shape] if cooled_file else [])
    done = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=3600)
    if done.returncode or not out_file.is_file():
        return {"crashed": done.stderr[-800:]}
    return json.loads(out_file.read_text(encoding="utf-8"))


def check(job_id, output, others="rough", cooled_shape="square"):
    # The copy's paths are rewritten by plain text matching against the saved ones: a path written another way
    # (relative, "..", a link) would leave the copy pointing at the saved job, and the model would be rebuilt there.
    if not Path(output).is_absolute() or Path(output).resolve() != Path(output):
        raise ValueError(f"Give --output as a plain absolute path, not {output}")
    source = Path(output) / "web_review" / job_id
    before = _snapshot(source)
    with tempfile.TemporaryDirectory(prefix="load-only-") as tmp:
        work = Path(tmp)
        as_saved = _run(job_id, output, work, "as_saved")
        cooled = work / "cooled.json"
        choices = as_saved.get("choices") or {}
        cooled.write_text(json.dumps({"cooled": [key for key, include in choices.items() if include]
                                      or sorted(as_saved.get("rooms") or {}), "choices": choices}), encoding="utf-8")
        load_only = _run(job_id, output, work, "load_only", cooled, others, cooled_shape) if not as_saved.get("error") else {}
    if _snapshot(source) != before:
        raise RuntimeError(f"The saved job {job_id} changed during the check")
    return {"job": job_id, "shapes": load_only.get("shapes"), "saved_included": as_saved.get("included"),
            **compare(as_saved, load_only)}


def _print(row):
    if row.get("skipped"):
        print(f"{row['job'][:48]:48}  skipped: {row['skipped']}")
        if row.get("rooms_left_out"):
            print(f"    the app left out (a box now overlaps a neighbour): {', '.join(row['rooms_left_out'])}")
        return
    flag = "  DROP" if row["dropped"] else ""
    print(f"{row['job'][:48]:48}  {row['kw_saved']:6.2f} kW -> {row['kw_load_only']:6.2f} kW "
          f"({row['change_kw']:+.2f} kW, {row['change_pct']:+.1f}%){flag}   shapes {row['shapes']}")
    if row.get("rooms_left_out"):
        print(f"    the app left out (a box now overlaps a neighbour): {', '.join(row['rooms_left_out'])}")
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
    parser.add_argument("--others", choices=("rough", "rough-clipped", "square-clipped", "keep"), default="rough",
                        help="rooms that aren't cooled: a rough box (default), one cut back from cooled rooms, or kept")
    parser.add_argument("--cooled-shape", choices=("square", "keep"), default="square",
                        help="cooled rooms: a squared box (default) or kept as traced")
    args = parser.parse_args(argv)
    if args.json and (args.json.resolve() == args.output.resolve() or args.output.resolve() in args.json.resolve().parents):
        parser.error("--json must not be inside the saved jobs' folder")
    if args.worker:
        worker(args.job_dir, args.project, args.result, args.cooled, args.others, args.cooled_shape)
        return 0
    rows = []
    for job in args.jobs:
        try:
            row = check(job, args.output, args.others, args.cooled_shape)
        except Exception as error:          # one job's failure never hides the others'
            row = {"job": job, "skipped": f"{type(error).__name__}: {error}"[:300]}
        rows.append(row)
        _print(row)
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
