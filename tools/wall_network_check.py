#!/usr/bin/env python3
"""How close is one wall network per floor to the rooms traced one by one? (first-run plan, Phase 8, free first step)

    python3 tools/wall_network_check.py JOB_FOLDER [JOB_FOLDER ...]

Reads each job's saved room outlines (read-only) and, per plan page, builds one network of walls from them: room edges
running the same way within WALL_GAP_MM of each other become one wall on their middle line, and walls are stretched
CORNER_SNAP_MM at each end so near-misses meet. The enclosed spaces of that network are then compared with the traced
rooms: reproduced (one space, area within AREA_MATCH_PCT), wrong size (one space, area off by more), merged (one space holds several rooms), split (a room spans
several spaces), or missing. It measures only; no tracing changes.
"""

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

CORNER_SNAP_MM = 200.0        # the design's merge tolerance
WALL_GAP_MM = 200.0           # edges this close on the same line are one wall (the design's limit)
SAME_WAY_DEG = 5.0
AREA_MATCH_PCT = 5.0
MIN_SPACE_M2 = 0.5


def _ring(points):
    points = [tuple(map(float, point)) for point in points or []]
    return points[:-1] if len(points) > 1 and points[0] == points[-1] else points


def _segments(rooms):
    for room in rooms:
        ring = _ring(room["points"])
        for i in range(len(ring)):
            a, b = ring[i], ring[(i + 1) % len(ring)]
            if a != b:
                yield room["id"], a, b


def _walls(rooms, mm_per_px):
    """[(LineString, {room ids}, sides)]: room edges grouped into walls, each placed on its edges' middle line; sides
    is the set of sides (+1, -1) the rooms on that wall lie on, so a wall with both has rooms either side of it."""
    centres = {room["id"]: Polygon(_ring(room["points"])).centroid for room in rooms if len(_ring(room["points"])) >= 3}
    gap, snap = WALL_GAP_MM / mm_per_px, CORNER_SNAP_MM / mm_per_px
    groups = []          # [angle, normal offset, [start, end] along the line, ids, [(offset, length)]]
    for room_id, a, b in sorted(_segments(rooms), key=lambda row: -math.dist(row[1], row[2])):
        angle = math.atan2(b[1] - a[1], b[0] - a[0]) % math.pi
        ux, uy = math.cos(angle), math.sin(angle)
        offset = -uy * a[0] + ux * a[1]
        start, end = sorted((ux * a[0] + uy * a[1], ux * b[0] + uy * b[1]))
        ends = (offset, -uy * b[0] + ux * b[1])
        for group in groups:
            turn = abs(group[0] - angle)
            if min(turn, math.pi - turn) > math.radians(SAME_WAY_DEG):
                continue
            gx, gy = math.cos(group[0]), math.sin(group[0])
            g_ends = (-gy * a[0] + gx * a[1], -gy * b[0] + gx * b[1])
            g_offset = sum(g_ends) / 2
            g_start, g_end = sorted((gx * a[0] + gy * a[1], gx * b[0] + gy * b[1]))
            # Both ends of every face within the limit of every other: no chaining, and no faces that splay apart.
            faces = [o for row in group[6] for o in row] + list(g_ends)
            # Every face in a wall within the limit of every other, not just of the moving middle (no chaining).
            if max(faces) - min(faces) <= gap + 1e-6 and g_start <= group[2][1] + snap and g_end >= group[2][0] - snap:
                group[2] = [min(group[2][0], g_start), max(group[2][1], g_end)]
                group[3].add(room_id)
                group[5].add(_side(centres.get(room_id), group[0], g_offset))
                group[4].append((g_offset, end - start))
                group[6].append(g_ends)
                total = sum(length for _, length in group[4])
                group[1] = sum(o * length for o, length in group[4]) / total
                break
        else:
            middle = sum(ends) / 2
            groups.append([angle, middle, [start, end], {room_id}, [(middle, end - start)],
                           {_side(centres.get(room_id), angle, middle)}, [ends]])
    walls = []
    for angle, offset, (start, end), ids, _, sides, _ in groups:
        ux, uy = math.cos(angle), math.sin(angle)
        point = lambda along: (ux * along - uy * offset, uy * along + ux * offset)
        walls.append((LineString([point(start - snap), point(end + snap)]), ids, sides))
    return walls


def _side(centre, angle, offset):
    if centre is None:
        return 0
    return 1 if -math.sin(angle) * centre.x + math.cos(angle) * centre.y > offset else -1


def network(rooms, mm_per_px):
    """rooms: [{"id", "points" (image px)}]. Returns the walls, the network's spaces, and how the rooms compare."""
    walls = _walls(rooms, mm_per_px)
    px2_per_m2 = (1000.0 / mm_per_px) ** 2
    thin = 150.0 / mm_per_px
    spaces = [space for space in polygonize(unary_union([line for line, _, _ in walls]))
              if space.area / px2_per_m2 >= MIN_SPACE_M2 and not space.buffer(-thin).is_empty]
    outcome = {"reproduced": [], "wrong_size": [], "merged": [], "split": [], "missing": []}
    shapes = {}
    for room in rooms:
        ring = _ring(room["points"])
        shape = Polygon(ring).buffer(0) if len(ring) >= 3 else None
        if shape is None or shape.area <= 0:
            outcome["missing"].append(room["id"])
        else:
            shapes[room["id"]] = shape
    # A room drawn inside a bigger one (a WIR inside its bedroom) owns its own area; the bigger room keeps the rest.
    own = {}
    for room_id, shape in shapes.items():
        smaller = [other for key, other in shapes.items() if key != room_id and other.area < shape.area
                   and other.intersection(shape).area >= 0.8 * other.area]
        own[room_id] = shape.difference(unary_union(smaller)) if smaller else shape
    holders = defaultdict(list)
    for index, space in enumerate(spaces):
        holders[index] = [room_id for room_id, shape in own.items() if shape.intersection(space).area >= 0.5 * space.area]
    for room_id, shape in shapes.items():
        # A piece of the room: a space lying at least half inside it. A room cut into many small pieces is split; a
        # neighbour's space that only overlaps its edge isn't a piece of it.
        parts = sorted((index for index, space in enumerate(spaces) if shape.intersection(space).area >= 0.5 * space.area),
                       key=lambda index: -shape.intersection(spaces[index]).area)
        if not parts:
            outcome["missing"].append(room_id)
        elif len(parts) > 1:
            outcome["split"].append(room_id)
        elif len(holders[parts[0]]) > 1:
            outcome["merged"].append(room_id)
        elif abs(spaces[parts[0]].area - shape.area) / shape.area * 100 <= AREA_MATCH_PCT:
            outcome["reproduced"].append(room_id)
        else:
            outcome["wrong_size"].append(room_id)
    return {"walls": [list(line.coords) for line, _, _ in walls], "spaces": [list(space.exterior.coords) for space in spaces],
            "shared_walls": sum(1 for _, ids, sides in walls if len(ids) > 1 and {1, -1} <= sides), "rooms": outcome,
            **{key: len(value) for key, value in outcome.items()}}


def page_report(records):
    """The check for one page's saved trace records; a page whose traces carry no scale is skipped."""
    scales = [float(row.get("calibration", {}).get("mm_per_px") or 0) for row in records]
    scales = sorted(scale for scale in scales if scale > 0 and math.isfinite(scale))
    if not scales:
        return {"skipped": "no scale on this page"}
    rooms = [{"id": f"{row.get('room_label') or row.get('room_id')} ({row.get('trace_id')})",
              "points": row.get("points_image_px")} for row in records]
    result = network(rooms, scales[len(scales) // 2])
    return {key: result[key] for key in ("reproduced", "wrong_size", "merged", "split", "missing", "shared_walls")} | \
        {"traced": len(rooms), "spaces": len(result["spaces"]), "rooms": result["rooms"]}


def job_report(folder):
    data = json.loads((Path(folder) / "reviewer_room_geometry.json").read_text(encoding="utf-8"))
    pages = defaultdict(list)
    for row in data.get("records") or []:
        if isinstance(row, dict) and isinstance(row.get("page"), int):
            pages[row["page"]].append(row)
    return {page: page_report(rows) for page, rows in sorted(pages.items())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("jobs", nargs="+", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    if args.json:
        # Not inside the saved jobs' output folder at all (web_review, and web_projects.json beside it), with paths
        # taken both as written and with links followed: a linked web_review would otherwise hide its parent.
        targets = {args.json.absolute(), args.json.resolve()}
        jobs = {form for job in args.jobs for form in (job.absolute(), job.resolve())}
        roots = {job.parent.parent if job.parent.name == "web_review" else job for job in jobs}
        if any("web_review" in target.parts or any(target == root or root in target.parents for root in roots)
               for target in targets):
            parser.error("--json must not be inside the saved jobs' output folder")
    everything = {}
    for folder in args.jobs:
        try:
            report = job_report(folder)
        except Exception as error:      # one job's failure never hides the others'
            report = {"error": f"{type(error).__name__}: {error}"[:300]}
        everything[folder.name] = report
        print(folder.name[:60])
        for page, row in (report.items() if "error" not in report else [("-", report)]):
            if "skipped" in row or "error" in row:
                print(f"  page {page}: {row.get('skipped') or row.get('error')}")
            else:
                print(f"  page {page}: {row['traced']} traced, {row['spaces']} spaces; reproduced {row['reproduced']}, "
                      f"wrong size {row['wrong_size']}, merged {row['merged']}, split {row['split']}, missing {row['missing']}; "
                      f"{row['shared_walls']} shared walls")
    if args.json:
        args.json.write_text(json.dumps(everything, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
