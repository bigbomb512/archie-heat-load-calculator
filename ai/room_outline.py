"""Automatic room outlines from a plan page's vector drawing (Card P, task P0).

Deterministic first, AI only for judgement calls:

1. Every stroked or filled shape on the page is grouped by drawing style
   (line weight, stroke colour, fill colour).
2. Hatch and floor-tile grids are found automatically (many long parallel lines
   at a regular spacing) and removed.
3. Which remaining styles are *walls* differs between drawing offices, so it is
   decided per drawing by a small vision task (`wall_style_prompt`): the plan
   is rendered with each style in its own colour and the AI names the wall
   styles. Tests and offline runs may pass the wall styles directly.
4. The wall styles are merged, door-sized gaps are closed, and each open area
   enclosed by walls (not touching the plan edge) becomes a candidate room,
   with furniture islands filled in.
5. Room labels are matched to candidate rooms; the area uses a calibration
   from a printed dimension (never the declared scale alone).

Open-plan areas (no wall between two rooms, or a doorway to outside) are left
for the outline-and-snap step, which refines an AI-sketched outline onto the
drawing's real lines.
"""

from collections import Counter, defaultdict
import hashlib
import json
import math
import re

import numpy
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.validation import make_valid


MIN_ROOM_M2 = 1.0


def minimum_room_area(label):
    """Conservative draft sanity floor; undersized traces need another area basis."""
    name = str(label or "").casefold()
    if re.search(r"\b(?:bedroom|bed|br|master bedroom)\b", name):
        return 6.0
    if re.search(r"\b(?:bathroom|bath|ensuite|ens|shower|wc)\b", name):
        return 2.5
    return MIN_ROOM_M2
# A room known only from a note or finish legend (no printed label) whose outline stays under this is taken as not on the
# plan and removed, labelled (user decision 2026-11-02; Happy Cap's copied "DRINK BAR AREA" note gave a 0.58 m² Bar).
# Rooms with a printed label are never removed for size.
NOTE_ONLY_MIN_M2 = 2.0
DEFAULT_DOOR_GAP_MM = 1000.0
DEFAULT_NOTCH_MM = 250.0  # partitions jutting into a room leave notches thinner than this
HATCH_MIN_LINES = 20
HATCH_MIN_GAPS = 8
HATCH_REGULARITY = 0.5


def _grey(colour):
    if isinstance(colour, (tuple, list)) and colour:
        return round(float(colour[0]), 2)
    if isinstance(colour, (int, float)):
        return round(float(colour), 2)
    return None


def style_key(raw):
    """Stable style identity: line weight, stroke grey level, fill grey level (or None)."""
    fill = bool(raw.get("fill"))
    return (round(float(raw.get("linewidth") or 0), 2), _grey(raw.get("stroking_color")),
            _grey(raw.get("non_stroking_color")) if fill else None)


def style_id(key):
    return "style-" + hashlib.sha256(json.dumps(list(key)).encode()).hexdigest()[:10]


def extract_page_objects(pdf_page, image_px_per_pt):
    """Vector objects of a pdfplumber page in image pixels, with their style."""
    objects = []
    # Some PDFs place the page box away from (0, 0); shapes are reported in the
    # same absolute coordinates, so measure them from the page box origin.
    origin_x, origin_y = (float(value) for value in (getattr(pdf_page, "bbox", None) or (0, 0, 0, 0))[:2])
    for kind, group in (("line", pdf_page.lines), ("curve", pdf_page.curves), ("rect", pdf_page.rects)):
        for raw in group:
            points = [((float(x) - origin_x) * image_px_per_pt, (float(y) - origin_y) * image_px_per_pt) for x, y in raw.get("pts", [])]
            points = [point for index, point in enumerate(points) if index == 0 or point != points[index - 1]]
            if len(points) < 2:
                continue
            key = style_key(raw)
            objects.append({"kind": kind, "style": key, "style_id": style_id(key), "points": points,
                            "filled": bool(raw.get("fill"))})
    return objects


def _regular_spacing(values):
    values = sorted(values)
    if len(values) < HATCH_MIN_GAPS + 2:
        return False
    gaps = [b - a for a, b in zip(values, values[1:]) if b - a > 2]
    if len(gaps) < HATCH_MIN_GAPS:
        return False
    most_common = Counter(round(gap / 2) * 2 for gap in gaps).most_common(1)[0][1]
    return most_common / len(gaps) >= HATCH_REGULARITY


def hatch_styles(objects, min_length_px=40):
    """Styles drawn as regular grids of parallel lines (floor tiles, hatching)."""
    by_style = defaultdict(list)
    for item in objects:
        if item["kind"] == "line" and len(item["points"]) == 2 and not item["filled"]:
            by_style[item["style"]].append(item["points"])
    hatch = set()
    for key, lines in by_style.items():
        if len(lines) < HATCH_MIN_LINES:
            continue
        horizontal = [(a[1] + b[1]) / 2 for a, b in lines if abs(a[1] - b[1]) < 0.5 and abs(a[0] - b[0]) > min_length_px]
        vertical = [(a[0] + b[0]) / 2 for a, b in lines if abs(a[0] - b[0]) < 0.5 and abs(a[1] - b[1]) > min_length_px]
        if _regular_spacing(horizontal) or _regular_spacing(vertical):
            hatch.add(key)
    return hatch


def style_summary(objects, viewport=None, mm_per_px=None):
    """One row per non-hatch style, for the wall-style task and for diagnostics."""
    area = box(*viewport) if viewport else None
    hatch = hatch_styles(objects)
    rows = {}
    for item in objects:
        geometry = LineString(item["points"])
        if area is not None and not geometry.intersects(area):
            continue
        row = rows.setdefault(item["style_id"], {"style_id": item["style_id"], "style": list(item["style"]),
                                                  "hatch": item["style"] in hatch, "count": 0, "length_px": 0.0})
        row["count"] += 1
        row["length_px"] += geometry.length
    result = sorted(rows.values(), key=lambda row: -row["length_px"])
    for row in result:
        row["length_px"] = round(row["length_px"], 1)
        if mm_per_px:
            row["length_m"] = round(row["length_px"] * mm_per_px / 1000.0, 1)
    return result


def grow_plan_viewport(viewport, objects, image_size, min_length_px, max_rounds=10):
    """The plan window grown to take in the whole of every drawn line that crosses its edge.

    The window comes from the densest cluster of drawing on the sheet, which reaches only about a third of the sheet
    width each way; a long shop plan ran past it (Casa Nova, 2026-10-23: the right fifth of the floor was cut off, and
    areas touching the cut edge are never rooms, so the dining area and kitchen were lost). Hatching, short marks, lines
    touching the sheet border and the title-block band don't grow it."""
    from ai.vector_geometry import in_title_block_band, near_sheet_edge
    hatch = hatch_styles(objects)
    lines = []
    for item in objects:
        if item["style"] in hatch or len(item.get("points") or []) < 2:
            continue
        line = LineString(item["points"])
        bounds = list(line.bounds)
        if line.length >= min_length_px and not near_sheet_edge(bounds, image_size) \
                and not in_title_block_band(bounds, image_size):
            lines.append(line)
    left, top, right, bottom = (float(value) for value in viewport)
    for _round in range(max_rounds):
        edge = box(left, top, right, bottom).exterior
        grown = [left, top, right, bottom]
        for line in lines:
            if line.intersects(edge):
                x0, y0, x1, y1 = line.bounds
                grown = [min(grown[0], x0), min(grown[1], y0), max(grown[2], x1), max(grown[3], y1)]
        if grown == [left, top, right, bottom]:
            break
        pad = 10.0
        left, top = max(0.0, grown[0] - pad), max(0.0, grown[1] - pad)
        right, bottom = min(float(image_size[0]), grown[2] + pad), min(float(image_size[1]), grown[3] + pad)
    return (round(left, 2), round(top, 2), round(right, 2), round(bottom, 2))


# A filled shape is a wall (solid poché) only when it is wall-thin: its area over half its perimeter.
MAX_FILLED_WALL_MM = 400.0


def wall_geometry(objects, wall_style_ids, viewport=None, line_half_width_px=1.0, mm_per_px=None):
    """Union of all objects drawn in the chosen wall styles.

    With mm_per_px, a filled shape thicker than MAX_FILLED_WALL_MM is left out: it is a floor fill or a solid block,
    not a wall. On the Turramurra house (2026-11-20) the wall-style task chose the white floor fill drawn under the
    whole ground floor, which, taken as a wall, left no room enclosed."""
    wanted = set(wall_style_ids)
    area = box(*viewport) if viewport else None
    parts = []
    for item in objects:
        if item["style_id"] not in wanted:
            continue
        line = LineString(item["points"])
        if area is not None and not line.intersects(area):
            continue
        if item["filled"] and len(item["points"]) >= 3:
            polygon = Polygon(item["points"]).buffer(0)
            if not polygon.is_empty and polygon.area > 0:
                if mm_per_px and polygon.length and 2 * polygon.area / polygon.length * mm_per_px > MAX_FILLED_WALL_MM:
                    continue
                parts.append(polygon)
                continue
        parts.append(line.buffer(line_half_width_px))
    return unary_union(parts) if parts else None


# Walls found by their shape: two parallel drawn lines a wall's thickness apart, whatever pen drew them.
PAIRED_WALL_MIN_MM = 60.0       # a 70 mm stud partition's two faces
PAIRED_WALL_MAX_MM = 350.0      # a 260-300 mm cavity or masonry wall, with drawing tolerance
PAIRED_WALL_MIN_RUN_MM = 300.0  # the two faces run side by side at least this far
PAIRED_WALL_MIN_LINE_MM = 250.0


def _straight_segments(objects, mm_per_px, min_mm, skip_styles=()):
    """Straight pieces of the drawn, unfilled lines at least min_mm long, as (start, end)."""
    result = []
    for item in objects:
        if item["filled"] or item["style"] in skip_styles:
            continue
        for start, end in zip(item["points"], item["points"][1:]):
            if math.dist(start, end) * mm_per_px >= min_mm:
                result.append((start, end))
    return result


def paired_wall_geometry(objects, viewport, mm_per_px):
    """Walls found by shape: each drawn line paired with the nearest parallel line 60-350 mm away that runs beside it
    for at least 300 mm; the band between the two is wall.

    Which pen draws walls differs between offices, and some draw walls in the same pen as dimension lines, so no style
    choice can pick them out (the Turramurra house, 2026-11-20: its wall faces share a pen with 2,146 m of dimension
    and grid lines). A wall's two faces drawn side by side are the same on every drawing. Hatch and tile grids are left
    out first; door gaps are closed afterwards by enclosed_rooms as for any walls."""
    if not objects or not mm_per_px:
        return None
    area = box(*viewport) if viewport else None
    segments = _straight_segments(objects, mm_per_px, PAIRED_WALL_MIN_LINE_MM, hatch_styles(objects))
    if area is not None:
        segments = [segment for segment in segments if LineString(segment).intersects(area)]
    low, high, run = (value / mm_per_px for value in (PAIRED_WALL_MIN_MM, PAIRED_WALL_MAX_MM, PAIRED_WALL_MIN_RUN_MM))
    by_angle = defaultdict(list)      # half-degree direction buckets
    for start, end in segments:
        angle = math.degrees(math.atan2(end[1] - start[1], end[0] - start[0])) % 180.0
        by_angle[int(round(angle * 2)) % 360].append((start, end))
    bands = []
    for bucket, group in by_angle.items():
        theta = math.radians(bucket / 2.0)
        along, across = (math.cos(theta), math.sin(theta)), (-math.sin(theta), math.cos(theta))
        rows = sorted(((start[0] * across[0] + start[1] * across[1] + end[0] * across[0] + end[1] * across[1]) / 2.0,
                       *sorted((start[0] * along[0] + start[1] * along[1], end[0] * along[0] + end[1] * along[1])))
                      for start, end in group)
        for index, (offset, first, last) in enumerate(rows):
            best = None
            for other_offset, other_first, other_last in rows[index + 1:]:
                gap = other_offset - offset
                if gap > high:
                    break
                if gap < low:
                    continue
                begin, finish = max(first, other_first), min(last, other_last)
                if finish - begin >= run:
                    best = (other_offset, begin, finish)
                    break            # the nearest parallel face is this wall's other face
            if best is None:
                continue
            other_offset, begin, finish = best
            point = lambda t, o: (along[0] * t + across[0] * o, along[1] * t + across[1] * o)
            bands.append(Polygon([point(begin, offset), point(finish, offset),
                                  point(finish, other_offset), point(begin, other_offset)]).buffer(1.0, join_style=2))
    return unary_union(bands) if bands else None


def wall_face_segments(walls, mm_per_px, min_mm=PAIRED_WALL_MIN_RUN_MM):
    """The straight edges of a wall shape (its faces), as LineStrings for snapping outlines onto."""
    result = []
    if walls is None or walls.is_empty:
        return result
    for polygon in getattr(walls, "geoms", [walls]):
        if not hasattr(polygon, "exterior"):
            continue
        for ring in [polygon.exterior, *polygon.interiors]:
            coords = list(ring.coords)
            result.extend(LineString([start, end]) for start, end in zip(coords, coords[1:])
                          if math.dist(start, end) * mm_per_px >= min_mm)
    return result


# How many unchosen line styles may be tried when the chosen wall styles enclose too few rooms.
WALL_STYLE_TRIES = 6
# An added style must enclose at least this much more floor (a style that only redraws walls adds next to nothing).
MIN_MORE_FLOOR_M2 = 1.0


# No room in a house encloses more than this (#58's largest limit is 170 m², a combined living/dining/kitchen). A wall
# style whose lines enclose more draws something else: on the Mosman house (2026-11-30) the style added to complete
# the walls was the sheet's frame, enclosing about 1,165 m², and the naming step gave real names to the pieces.
HOUSE_MAX_ENCLOSED_M2 = 250.0


def complete_wall_styles(objects, viewport, mm_per_px, chosen, expected_rooms, summary=None, tries=WALL_STYLE_TRIES,
                         max_room_m2=None):
    """The chosen wall styles, plus any unchosen style that the drawing needs to enclose its rooms.

    The wall styles are picked per drawing by a vision task, which sometimes leaves one out: on Butcher Buffet
    (2026-10-18) Gemini left out the heavy outline of the main walls (8 long polylines), so no room was enclosed and
    every room fell back to an outline sketched by eye (9-26% off). When the chosen styles enclose fewer rooms than
    the plan has room names, unchosen non-hatch styles are tried, heaviest line first. One is kept if the walls then
    enclose at least MIN_MORE_FLOOR_M2 more floor without losing an area: floor that was open to the plan edge
    (Butcher Buffet's buffet stations, part of the Shop) is then enclosed and can be named, which counting rooms
    alone missed. With max_room_m2 (a house), a style is never added if it encloses an area bigger than that.
    Returns (styles, added styles)."""
    chosen = list(chosen or [])
    if not objects or expected_rooms <= 0:
        return chosen, []

    def rooms_for(styles):
        return enclosed_rooms(wall_geometry(objects, styles, viewport), viewport, mm_per_px)

    current = rooms_for(chosen)
    if len(current) >= expected_rooms:
        return chosen, []
    hatch = {row["style_id"] for row in (summary or []) if row.get("hatch")}
    weight, length = {}, defaultdict(float)
    for item in objects:
        style = item["style_id"]
        weight[style] = max(weight.get(style, 0), (item.get("style") or (0,))[0] or 0)
        length[style] += sum(math.dist(a, b) for a, b in zip(item["points"], item["points"][1:]))
    candidates = sorted((style for style in weight if style not in chosen and style not in hatch and weight[style] > 0),
                        key=lambda style: (-weight[style], -length[style]))[:tries]
    more_floor_px = MIN_MORE_FLOOR_M2 * 1e6 / mm_per_px ** 2
    added = []
    # Two passes: a style can enclose nothing until another is added (a counter line closes an area only once the
    # main walls are in), so styles turned down in the first pass are tried once more.
    for _pass in range(2):
        if _pass and not added:
            break                       # nothing changed in the first pass: a second would give the same answers
        for style in [style for style in candidates if style not in added]:
            trial = rooms_for(chosen + added + [style])
            if max_room_m2 is not None and any(room.area > max_room_m2 * 1e6 / mm_per_px ** 2 for room in trial):
                continue
            if (len(trial) >= len(current)
                    and sum(room.area for room in trial) >= sum(room.area for room in current) + more_floor_px):
                added.append(style)
                current = trial
    return chosen + added, added


def prune_wall_styles(objects, viewport, mm_per_px, chosen, *, max_room_m2=HOUSE_MAX_ENCLOSED_M2):
    """The chosen wall styles without those whose lines enclose an impossible room; returns (kept, removed).

    For a house: while any enclosed area is bigger than max_room_m2, the one style whose removal most reduces the floor
    in such areas, without losing a plausible area (1 m² to max_room_m2), is taken out. A choice that encloses nothing
    too big is returned unchanged."""
    kept = list(chosen or [])
    removed = []
    if not objects or not kept:
        return kept, removed
    limit_px = max_room_m2 * 1e6 / mm_per_px ** 2
    one_m2_px = 1e6 / mm_per_px ** 2

    def score(styles):
        areas = [room.area for room in enclosed_rooms(wall_geometry(objects, styles, viewport), viewport, mm_per_px)]
        return sum(area for area in areas if area > limit_px), sum(1 for area in areas if one_m2_px < area <= limit_px)

    too_big, plausible = score(kept)
    while too_big > 0 and len(kept) > 1:
        best = None
        for style in kept:
            trial_big, trial_plausible = score([other for other in kept if other != style])
            if trial_big < too_big and trial_plausible >= plausible and (best is None or trial_big < best[1]):
                best = (style, trial_big, trial_plausible)
        if best is None:
            break
        kept.remove(best[0])
        removed.append(best[0])
        too_big, plausible = best[1], best[2]
    return kept, removed


def _fill_notches(polygon, radius_px):
    """Fill inward notches narrower than 2 × radius; corners stay square (mitre joins)."""
    if radius_px <= 0:
        return polygon
    closed = polygon.buffer(radius_px, join_style=2).buffer(-radius_px, join_style=2)
    if closed.geom_type != "Polygon" or closed.is_empty or not closed.contains(polygon.representative_point()):
        return polygon
    return Polygon(closed.exterior)


def enclosed_rooms(walls, viewport, mm_per_px, door_gap_mm=DEFAULT_DOOR_GAP_MM, min_room_m2=MIN_ROOM_M2,
                   notch_mm=DEFAULT_NOTCH_MM):
    """Open areas fully enclosed by walls once door-sized gaps are closed.

    `mm_per_px` only sizes the gap closing and the minimum area here; reported
    areas are recomputed by the caller from a printed-dimension calibration.

    A partition that juts into a room from its wall cuts a thin notch into the
    outline; notches narrower than `notch_mm` are filled (the floor continues
    on both sides of the partition), so they don't become extra wall edges.
    """
    if walls is None or walls.is_empty:
        return []
    radius = (door_gap_mm / mm_per_px) / 2.0
    closed = walls.buffer(radius, join_style=2).buffer(-radius, join_style=2)
    plan = box(*viewport)
    edge = plan.exterior.buffer(2.0)
    # Closing the door gaps can leave a self-touching wall shape that GEOS can't subtract ("side location conflict":
    # set 17's ground floor with an added line style, 2026-11-15); the wall shape is repaired first.
    if not closed.is_valid:
        closed = make_valid(closed).buffer(0)
    try:
        free = plan.difference(closed)
    except GEOSException:
        free = plan.difference(make_valid(closed).buffer(0))
    rooms = []
    for part in getattr(free, "geoms", [free]):
        if part.is_empty or part.intersects(edge):
            continue
        outline = Polygon(part.exterior)  # furniture and fixtures inside are part of the floor
        outline = _fill_notches(outline, notch_mm / mm_per_px / 2.0)
        if outline.area * mm_per_px ** 2 / 1e6 < min_room_m2:
            continue
        rooms.append(outline)
    return sorted(rooms, key=lambda polygon: -polygon.area)


OPEN_FLOOR_OPENING_MM = 4000.0    # openings up to this wide (bifold and stacking doors) are closed for the footprint
OPEN_FLOOR_MAX_OPEN_MM = 5000.0    # at most this much of a recovered floor's edge has no wall (one wide opening)
OPEN_FLOOR_MAX_M2 = 80.0
OPEN_FLOOR_NAME_CLEAR_MM = 600.0  # a name this close to an area is the naming step's to place, not an unenclosed floor


def _parts(geometry):
    return [part for part in getattr(geometry, "geoms", [geometry]) if part.geom_type == "Polygon" and not part.is_empty]


def unenclosed_named_floor(walls, areas, labels, viewport, mm_per_px, door_gap_mm=DEFAULT_DOOR_GAP_MM,
                           opening_mm=OPEN_FLOOR_OPENING_MM, min_room_m2=MIN_ROOM_M2, max_room_m2=OPEN_FLOOR_MAX_M2):
    """Floor under a printed room name that no area holds: it opens to the outside through an opening wider than a
    door, or a narrow aisle in it was closed as if it were a doorway. The Turramurra kitchen (2026-11-21) is both: a
    0.97 m aisle between the bench and the island, open to the alfresco through bifold doors. enclosed_rooms dropped
    it, so its name fell to the AI's corner sketch and was drawn as a thin strip.

    The floor around the name is taken from the walls as drawn (no gap closing), within the building's footprint (the
    walls and rooms with openings up to opening_mm closed), less the areas already found; slivers thinner than a wall
    (a doorway into a neighbouring room) are shaved off. It is kept only when it is room-sized, no more than
    one wide opening's worth of its edge (OPEN_FLOOR_MAX_OPEN_MM) has no wall, and it holds no other room's name:
    floor that leaks out through gaps runs along many metres of open edge (an ensuite reaching out to the AC units,
    a shop's storeroom taking the shop floor, 6-24 m on the 2026-11 house sets; the Turramurra kitchen has 4.7 m).
    Returns new polygons."""
    if walls is None or walls.is_empty or not labels:
        return []
    radius = (door_gap_mm / mm_per_px) / 2.0
    closed = walls.buffer(radius, join_style=2).buffer(-radius, join_style=2)
    if not closed.is_valid:
        closed = make_valid(closed).buffer(0)
    taken = unary_union(areas) if areas else Polygon()
    reach = OPEN_PLAN_LABEL_REACH_MM / mm_per_px      # a name printed this close to an area belongs to it
    shell = (opening_mm / mm_per_px) / 2.0
    sliver = (PAIRED_WALL_MAX_MM / mm_per_px) / 2.0 + 1.0
    clear = OPEN_FLOOR_NAME_CLEAR_MM / mm_per_px
    try:
        footprint = unary_union([closed, taken]).buffer(shell, join_style=2).buffer(-shell, join_style=2)
        footprint = unary_union([Polygon(part.exterior) for part in _parts(footprint)])
        inside = box(*viewport).intersection(footprint).difference(taken.buffer(1.0))
        # The floor with door gaps closed, as enclosed_rooms sees it; the walls as drawn only where that closing
        # filled the floor under the name (a narrow aisle), as drawn walls let the floor run on through doorways.
        floors = (inside.difference(closed), inside.difference(walls))
    except GEOSException:
        return []
    wall_zone = walls.buffer(3.0)
    found = []
    for _name, point in labels:
        spot = Point(point)
        if any(area.distance(spot) <= clear for area in [*areas, *found]):
            continue
        taken_now = unary_union(found) if found else None
        part = None
        for floor in floors:
            pieces = _parts(floor.difference(taken_now) if taken_now is not None else floor)
            part = next((piece for piece in pieces if piece.buffer(0.5).contains(spot)), None)
            if part is not None:
                break
        if part is None:
            continue
        opened = _parts(part.buffer(-sliver, join_style=2).buffer(sliver, join_style=2).intersection(part))
        if not opened:
            continue
        part = min(opened, key=lambda piece: piece.distance(spot))
        if part.distance(spot) > reach:
            continue
        outline = _fill_notches(Polygon(part.exterior), DEFAULT_NOTCH_MM / mm_per_px / 2.0)
        size = outline.area * mm_per_px ** 2 / 1e6
        if not min_room_m2 <= size <= max_room_m2:
            continue
        open_edge = outline.exterior.length - outline.exterior.intersection(wall_zone).length
        if open_edge * mm_per_px > OPEN_FLOOR_MAX_OPEN_MM:
            continue
        if len({other.casefold() for other, other_point in labels
                if outline.buffer(reach).contains(Point(other_point))}) > 1:
            continue
        found.append(outline)
    return found


def area_m2(polygon, mm_per_px):
    return polygon.area * mm_per_px ** 2 / 1e6


def assign_labels(rooms, labels):
    """Match each label point to the smallest room containing it.

    Returns (matched, ambiguous, unmatched): a room holding two or more labels
    is ambiguous (an open plan to be split by the outline-and-snap step).
    """
    holders = defaultdict(list)
    unmatched = []
    for label in labels:
        point = Point(label["point"])
        containing = [index for index, room in enumerate(rooms) if room.contains(point)]
        if not containing:
            unmatched.append(label)
            continue
        holders[min(containing, key=lambda index: rooms[index].area)].append(label)
    matched, ambiguous = [], []
    for index, held in holders.items():
        if len(held) == 1:
            matched.append({"label": held[0]["text"], "room_index": index, "polygon": rooms[index]})
        else:
            ambiguous.append({"labels": [row["text"] for row in held], "room_index": index, "polygon": rooms[index]})
    return matched, ambiguous, unmatched


def outline_record(label, polygon, calibration, page, evidence):
    """An outline in the shape of a reviewer trace record's geometry fields."""
    points = [[round(x, 2), round(y, 2)] for x, y in polygon.exterior.coords]
    return {"room_label": label, "page": page, "points_image_px": points,
            "area_m2": round(area_m2(polygon, calibration["mm_per_px"]), 3),
            "calibration": calibration, "method": "enclosed_walls", "evidence": evidence}


def wall_style_prompt(summary):
    """Text for the wall-style vision task; the rendered image carries the colours."""
    legend = "\n".join(f"{index + 1}. {row['style_id']} — {row['count']} shapes, {row.get('length_m', row['length_px'])} "
                       f"{'m' if 'length_m' in row else 'px'} drawn" for index, row in enumerate(summary) if not row["hatch"])
    return ("The image is one architectural floor plan with every drawing style shown in its own colour; the legend "
            "numbers match the colours. Which numbers are **walls** (including the tenancy boundary, partitions and "
            "shopfront lines)? Do not include furniture, joinery, shelving, equipment, dimensions, text, door swings "
            "or floor patterns. Reply with JSON only: {\"wall_styles\": [int], \"uncertain\": [int], \"notes\": string}.\n\n"
            + legend)


def validate_wall_style_reply(reply, summary):
    """Map the AI's legend numbers back to style IDs; reject unknown numbers."""
    if not isinstance(reply, dict) or not isinstance(reply.get("wall_styles"), list):
        raise ValueError("Wall-style reply must contain a wall_styles list.")
    numbered = [row for row in summary if not row["hatch"]]
    chosen = []
    for number in reply["wall_styles"]:
        if type(number) is not int or not 1 <= number <= len(numbered):
            raise ValueError(f"Wall-style reply names an unknown legend number: {number!r}.")
        chosen.append(numbered[number - 1]["style_id"])
    if not chosen:
        raise ValueError("Wall-style reply names no wall styles.")
    return sorted(set(chosen))


# --- AI naming and open-plan splits -------------------------------------------------

NOT_A_ROOM = "not_a_room"
# Names for a room the drawings don't name (2026-10-23: Casa Nova's main dining space has no printed label, so it never
# became a room). Each maps onto a room-use category (config/au_room_use_taxonomy_v1.json) by its alias.
USE_ROOM_NAMES = ("Dining", "Shop", "Kitchen", "Bar", "Office", "Store", "Toilet", "Corridor")
# A house's rooms besides those (offered only when the drawings show a dwelling; 2026-10-30).
HOUSE_ROOM_NAMES = ("Bedroom", "Living", "Family", "Bathroom", "Ensuite", "Laundry", "Garage", "Study", "Entry", "Balcony", "Cellar")


# Shop-only names a house never has (house set 18, 2026-11-01: a whole lower-ground floor was named "Shop").
SHOP_ONLY_ROOM_NAMES = ("Shop", "Bar")


def _room_names_for_context(dwelling=False):
    if not dwelling:
        return USE_ROOM_NAMES
    return tuple(name for name in USE_ROOM_NAMES if name not in SHOP_ONLY_ROOM_NAMES) + HOUSE_ROOM_NAMES

COLOURS = [(230, 25, 75), (60, 180, 75), (0, 130, 200), (245, 130, 48), (145, 30, 180),
           (70, 240, 240), (240, 50, 230), (160, 160, 0), (250, 150, 190), (0, 128, 128),
           (170, 110, 40), (128, 0, 0), (0, 0, 128), (128, 128, 128)]


def render_candidate_areas(page_image, areas, viewport, max_side=1536):
    """Plan image with each candidate area tinted and numbered (1-based)."""
    from PIL import ImageDraw
    image = page_image.convert("RGB")
    draw = ImageDraw.Draw(image, "RGBA")
    for index, polygon in enumerate(areas):
        red, green, blue = COLOURS[index % len(COLOURS)]
        draw.polygon(list(polygon.exterior.coords), fill=(red, green, blue, 70), outline=(red, green, blue, 255))
        point = polygon.representative_point()
        draw.rectangle([point.x - 22, point.y - 18, point.x + 22, point.y + 18], fill=(255, 255, 255, 230), outline=(0, 0, 0, 255))
        draw.text((point.x - 8, point.y - 8), str(index + 1), fill=(0, 0, 0, 255))
    left, top, right, bottom = viewport
    crop = image.crop((int(left), int(top), int(right), int(bottom)))
    factor = min(1.0, max_side / max(crop.size))
    if factor < 1.0:
        crop = crop.resize((int(crop.size[0] * factor), int(crop.size[1] * factor)))
    return crop, {"offset_px": [left, top], "factor": factor}


UNNAMED_SPACE_MIN_M2 = 4.0


def render_traced_rooms(page_image, rooms, viewport, max_side=1536):
    """Plan image with each traced room tinted and named: [(label, polygon)], for the floor-with-no-room check."""
    from PIL import ImageDraw
    from shapely.ops import polylabel
    image = page_image.convert("RGB")
    draw = ImageDraw.Draw(image, "RGBA")
    for index, (label, polygon) in enumerate(rooms):
        red, green, blue = COLOURS[index % len(COLOURS)]
        draw.polygon(list(polygon.exterior.coords), fill=(red, green, blue, 90), outline=(red, green, blue, 255))
    for label, polygon in rooms:
        point = polylabel(polygon, tolerance=2) if polygon.is_valid else polygon.representative_point()
        draw.text((point.x, point.y), str(label).upper(), fill=(0, 0, 0, 255), font_size=40, anchor="mm",
                  stroke_width=5, stroke_fill=(255, 255, 255, 255))
    left, top, right, bottom = viewport
    crop = image.crop((int(left), int(top), int(right), int(bottom)))
    factor = min(1.0, max_side / max(crop.size))
    if factor < 1.0:
        crop = crop.resize((int(crop.size[0] * factor), int(crop.size[1] * factor)))
    return crop, {"offset_px": [left, top], "factor": factor}


def unnamed_space_prompt(traced_names, dwelling=False):
    shown = ", ".join(traced_names) if traced_names else "none yet"
    return ("The image is one architectural floor plan. The tinted, named areas are the rooms found so far ("
            f"{shown}). Look for floor inside this tenancy that is not tinted and is big enough to be a room (about "
            f"{UNNAMED_SPACE_MIN_M2:g} m² or more): drawings often leave the main dining or sales area, a corridor or "
            "a store unlabelled. Outline each such space as the corner points of its floor, in order, following the "
            "inside face of walls and the drawn boundary (shopfront glazing, tenancy line, counter edge) where there "
            f"is no wall, and name it by its use with one of: {', '.join(_room_names_for_context(dwelling))}. Don't outline tinted "
            "rooms, the footpath, mall or outdoor seating outside the shopfront, voids, shafts or joinery. If there "
            "is no such space, return an empty list. Give coordinates in image pixels. Reply with JSON only:\n"
            "{\"spaces\": [{\"room\": string, \"points_px\": [[x, y], ...], \"reason\": string}]}")


REPAIR_KEEP_SHARE = 0.05


def outline_parts(page_points, room):
    """The valid floor pieces of an AI outline, and whether it had to be repaired.

    An outline drawn around a room inside another (a bar in a dining area) often crosses itself; it is split where it
    crosses and the pieces are kept as parts of the same room, instead of refusing the reply (Casa Nova, 2026-10-24:
    the Dining outline was refused twice and the dining area never traced). Slivers under 5% of the whole are dropped.
    An outline with no area is still refused."""
    from shapely.validation import make_valid
    polygon = Polygon(page_points)
    if polygon.is_valid and polygon.area > 0:
        return [list(polygon.exterior.coords)[:-1]], False
    fixed = make_valid(polygon)
    pieces = [part for part in getattr(fixed, "geoms", [fixed]) if part.geom_type == "Polygon" and part.area > 0]
    pieces += [inner for part in getattr(fixed, "geoms", [fixed]) if part.geom_type == "MultiPolygon" for inner in part.geoms]
    total = sum(piece.area for piece in pieces)
    kept = [piece for piece in pieces if total > 0 and piece.area >= REPAIR_KEEP_SHARE * total]
    if not kept:
        raise ValueError(f"The outline for {room} has no area.")
    return [list(piece.exterior.coords)[:-1] for piece in sorted(kept, key=lambda piece: -piece.area)], True


TENANCY_MIN_M2 = 5.0
TENANCY_CLIP_TOLERANCE_MM = 300.0


def tenancy_outline_prompt(dwelling=False):
    if dwelling:
        return ("The image is one architectural floor plan. Outline the house on this level (the building footprint). "
                "Give the corner points in order around it, following the outside face of the external walls. Leave out "
                "everything outside the house. Give coordinates in image pixels. Reply with JSON only:\n"
                "{\"points_px\": [[x, y], ...], \"evidence\": string}")
    return ("The image is one architectural floor plan. Outline this tenancy: the floor that belongs to the shop or "
            "restaurant, inside its shopfront glazing and its outer walls. Give the corner points in order around it, "
            "following the inside face of the outer walls and the shopfront glazing line; around a curved shopfront, use "
            "enough points to follow the curve. Leave out everything outside: the footpath, mall, outdoor seating and "
            "planters beyond the shopfront, neighbouring tenancies, stairs and services outside the walls. Give "
            "coordinates in image pixels. Reply with JSON only:\n"
            "{\"points_px\": [[x, y], ...], \"evidence\": string}")


def validate_tenancy_outline_reply(reply, transform):
    """The tenancy's floor outline in page pixels, one polygon (the largest piece when the AI's outline crossed
    itself)."""
    if not isinstance(reply, dict) or not isinstance(reply.get("points_px"), list) or len(reply["points_px"]) < 3:
        raise ValueError("The reply must give the tenancy outline as at least three corner points.")
    parts, repaired = outline_parts([_to_page(point, transform) for point in reply["points_px"]], "the tenancy")
    return {"points": parts[0], "repaired": repaired, "evidence": str(reply.get("evidence", ""))[:300]}


def clip_to_tenancy(polygon, tenancy, mm_per_px, min_m2=MIN_ROOM_M2):
    """The pieces of an AI-drawn room outline inside the tenancy (with a small allowance so walls aren't shaved), so
    a room can't spill onto the paving, a mall or a neighbour (Casa Nova, 2026-10-24: the Dining outline ran out over
    the outdoor seating). No tenancy outline: the room as drawn."""
    if tenancy is None or tenancy.is_empty:
        return [polygon]
    inside = polygon.intersection(tenancy.buffer(TENANCY_CLIP_TOLERANCE_MM / mm_per_px, join_style=2))
    return [part for part in getattr(inside, "geoms", [inside])
            if part.geom_type == "Polygon" and not part.is_empty and area_m2(part, mm_per_px) >= min_m2]


# --- Corner picking (2026-10-24) ------------------------------------------------------------
# Freehand outlines in pixel coordinates drift (Casa Nova: rooms and the tenancy ran over the paving and cut across the
# curved shopfront). The AI's sketch only finds the area; it then picks numbered corners the drawing really has, and the
# outline is built from those exact points.
CORNER_LIMIT = 80
CORNER_MARGIN_MM = 3000.0
CORNER_AREA_TOLERANCE = 0.4
# (merge distance, shortest wall segment, shortest other segment), in mm: relaxed in turn until the corners fit.
CORNER_PASSES = ((300.0, 300.0, 1000.0), (500.0, 500.0, 2000.0), (800.0, 1000.0, 3000.0), (1200.0, 1500.0, 5000.0))


def corner_candidates(objects, wall_style_ids, region, mm_per_px, limit=CORNER_LIMIT, with_kinds=False):
    """Drawn corners inside `region` (page pixels), numbered top-to-bottom, left-to-right: the ends of wall segments
    and of long segments of any other non-hatch style (the shopfront glazing is often not a wall style), and points
    about every metre along curves and along curves drawn as many short segments."""
    hatch = hatch_styles(objects)
    walls = set(wall_style_ids or [])
    left, top, right, bottom = region

    def inside(point):
        return left <= point[0] <= right and top <= point[1] <= bottom

    def along(line, step):
        count = max(1, int(line.length / step))
        return [line.coords[0], line.coords[-1],
                *(line.interpolate(index * line.length / count).coords[0] for index in range(1, count))]
    on_curves = set()

    def turning(line):
        coords = list(line.coords)
        turns = []
        for a, b, c in zip(coords, coords[1:], coords[2:]):
            first = math.atan2(b[1] - a[1], b[0] - a[0])
            second = math.atan2(c[1] - b[1], c[0] - b[0])
            turns.append(abs(math.degrees((second - first + math.pi) % (2 * math.pi) - math.pi)))
        return turns

    def bends(line):
        """A smooth curve: no single turn above 25° and at least 8° of turning in all. A straight wall drawn as short
        pieces doesn't bend and a rectangle turns sharply; a 1.2 m run of Casa Nova's curved shopfront turns ~14°."""
        turns = turning(line)
        return bool(turns) and max(turns) <= 25.0 and sum(turns) >= 8.0

    def fixture(line):
        """A small round or swinging thing under 1.2 m across (a column, heater, round table or door swing): a nearly
        closed loop or one turning 45° or more. A gentle run along a curved wall is kept, however short."""
        x0, y0, x1, y1 = line.bounds
        if max(x1 - x0, y1 - y0) >= 1200.0 / mm_per_px:
            return False
        return math.dist(line.coords[0], line.coords[-1]) < 0.3 * line.length or sum(turning(line)) >= 45.0

    def gather(merge_mm, wall_mm, other_mm):
        from shapely.ops import linemerge
        found, short = [], {}
        # Curves keep a fixed 1 m minimum in every pass (thinning spaces their points out instead): Casa Nova's curved
        # shopfront is made of 1.2 m runs between mullions, which a stricter minimum dropped.
        step, curve_min = max(1000.0, 2 * merge_mm) / mm_per_px, 1000.0 / mm_per_px
        for item in objects:
            points = [(float(x), float(y)) for x, y in item.get("points") or []]
            if item["style"] in hatch or len(points) < 2:
                continue
            shortest = (wall_mm if item["style_id"] in walls else other_mm) / mm_per_px
            for start, end in zip(points, points[1:]):
                if math.dist(start, end) >= shortest:
                    found.extend((start, end))
                else:
                    # ends rounded to the pixel, so segments that meet within a pixel join into one chain
                    a, b = (round(start[0]), round(start[1])), (round(end[0]), round(end[1]))
                    if a != b:
                        short.setdefault(item["style_id"], []).append(LineString([a, b]))
            line = LineString(points)
            curvy = (item["kind"] == "curve" or len(points) > 6) and bends(line)
            if curvy and line.length >= curve_min and not fixture(line):
                sampled = along(line, step)
                on_curves.update(sampled)
                found.extend(sampled)
        # A curve drawn as many separate short segments (Casa Nova's curved shopfront and arched bar wall): join the
        # touching segments of one style and take points along each chain long enough to count.
        for pieces in short.values():
            merged = linemerge(pieces)
            for chain in getattr(merged, "geoms", [merged]):
                if chain.geom_type != "LineString" or chain.length < curve_min or fixture(chain):
                    continue
                if len(chain.coords) > 2 and bends(chain):
                    sampled = along(chain, step)
                    on_curves.update(sampled)
                    found.extend(sampled)
                else:
                    found.extend((chain.coords[0], chain.coords[-1]))     # a straight run: its two ends are corners
        merged, cell = [], max(1.0, merge_mm / mm_per_px)
        grid = {}
        for point in (point for point in found if inside(point)):
            key = (int(point[0] // cell), int(point[1] // cell))
            near = [other for dx in (-1, 0, 1) for dy in (-1, 0, 1) for other in grid.get((key[0] + dx, key[1] + dy), [])]
            if any(math.dist(point, other) <= cell for other in near):
                continue
            grid.setdefault(key, []).append(point)
            merged.append(point)
        return merged

    corners = []
    for merge_mm, wall_mm, other_mm in CORNER_PASSES:
        corners = gather(merge_mm, wall_mm, other_mm)
        if len(corners) <= limit:
            break
    band = 400.0 / mm_per_px   # rows of about 0.4 m, so neighbouring numbers read in order
    ordered = sorted(corners, key=lambda point: (round(point[1] / band), point[0]))
    if with_kinds:   # which points lie along a curve (a merged point counts when it is within a merge distance of one)
        reach = CORNER_PASSES[0][0] / mm_per_px
        kinds = ["curve" if point in on_curves or any(math.dist(point, other) <= reach for other in on_curves) else "corner"
                 for point in ordered]
        return ordered, kinds
    return ordered


def corner_region(sketch_polygon, viewport, mm_per_px, margin_mm=CORNER_MARGIN_MM):
    """The sketch's area plus a margin, inside the plan window."""
    margin = margin_mm / mm_per_px
    x0, y0, x1, y1 = sketch_polygon.bounds
    left, top, right, bottom = viewport
    return (max(left, x0 - margin), max(top, y0 - margin), min(right, x1 + margin), min(bottom, y1 + margin))


def render_numbered_corners(page_image, corners, region, sketch_points=None, max_side=1536, kinds=None):
    """The region of the plan with each corner marked and numbered (1-based) and the sketch drawn faintly; points along
    a curve (kinds "curve") are green."""
    from PIL import ImageDraw
    left, top, right, bottom = region
    crop = page_image.convert("RGB").crop((int(left), int(top), int(right), int(bottom)))
    factor = min(1.0, max_side / max(crop.size))
    if factor < 1.0:
        crop = crop.resize((int(crop.size[0] * factor), int(crop.size[1] * factor)))
    transform = {"offset_px": [int(left), int(top)], "factor": factor}

    def at(point):
        return ((point[0] - int(left)) * factor, (point[1] - int(top)) * factor)
    draw = ImageDraw.Draw(crop, "RGBA")
    if sketch_points and len(sketch_points) >= 3:
        draw.line([at(point) for point in [*sketch_points, sketch_points[0]]], fill=(230, 25, 75, 110), width=3)
    for index, point in enumerate(corners):
        x, y = at(point)
        curve = bool(kinds) and kinds[index] == "curve"
        dot, ink = ((0, 160, 60, 255), (0, 120, 40, 255)) if curve else ((0, 90, 220, 255), (0, 60, 180, 255))
        draw.ellipse([x - 5, y - 5, x + 5, y + 5], fill=dot)
        label = str(index + 1)
        draw.rectangle([x + 5, y - 22, x + 8 + 11 * len(label), y - 2], fill=(255, 255, 255, 230))
        draw.text((x + 6, y - 22), label, fill=ink, font_size=18)
    return crop, transform


def corner_outline_prompt(subject, count):
    return (f"The image is part of an architectural floor plan. Drawn corners of walls, glazing and other lines are "
            f"marked with blue dots numbered 1 to {count}. The faint red line is a rough sketch of {subject}. List the "
            f"numbers of the corners around {subject}'s floor, in order around it, following the inside face of walls "
            "and the shopfront glazing, or the drawn boundary (counter edge, tenancy line) where there is no wall; "
            "green points lie along curved walls or glazing: where the outline follows a curve, list every green point "
            "along it in order, never cutting straight across. Skip numbers that are not on its outline. If a side has "
            "no numbered corner, describe that side in missing_sides. Reply with JSON only:\n"
            "{\"corners\": [int, ...], \"missing_sides\": string}")


def validate_corner_outline_reply(reply, corners, sketch_points, subject, sketch_area=None, max_area=None,
                                  min_area=None, check_area_tolerance=True):
    """The outline built from the picked corners (pieces, if it crosses itself), checked against the sketch's area."""
    if not isinstance(reply, dict) or not isinstance(reply.get("corners"), list):
        raise ValueError("The reply must list the corner numbers in order around the outline.")
    picked = []
    for number in reply["corners"]:
        if type(number) is not int or not 1 <= number <= len(corners):
            raise ValueError(f"Corner {number!r} is not one of the numbered corners 1 to {len(corners)}.")
        if not picked or picked[-1] != number:
            picked.append(number)
    if len(picked) > 1 and picked[0] == picked[-1]:
        picked.pop()
    if len(set(picked)) < 3:
        raise ValueError("List at least three different corners around the outline.")
    parts, repaired = outline_parts([tuple(corners[number - 1]) for number in picked], subject)
    built = sum(Polygon(part).area for part in parts)
    if sketch_area is None and sketch_points and len(sketch_points) >= 3:
        sketch_area = Polygon(sketch_points).buffer(0).area
    def area_feedback():
        reference = sketch_area or min_area or max_area
        label = "sketched area" if sketch_area else "minimum area" if min_area else "tenancy area"
        amount = f"{built / reference:.0%} of the {label}"
        if sketch_points and len(sketch_points) >= 3:
            from shapely.ops import unary_union
            sketch = Polygon(sketch_points).buffer(0)
            if not sketch.is_empty:
                missing = sketch.difference(unary_union([Polygon(part) for part in parts]))
                pieces = [piece for piece in getattr(missing, "geoms", [missing]) if piece.geom_type == "Polygon" and not piece.is_empty]
                if pieces:
                    largest = max(pieces, key=lambda piece: piece.area)
                    dx = largest.centroid.x - sketch.centroid.x
                    dy = largest.centroid.y - sketch.centroid.y
                    side = ("right" if dx > 0 else "left") if abs(dx) >= abs(dy) else ("bottom" if dy > 0 else "top")
                    near = sorted(range(len(corners)), key=lambda index: largest.distance(Point(corners[index])))[:2]
                    amount += f"; the {side} of the sketch near corners {', '.join(str(index + 1) for index in near)} is uncovered"
        return amount
    if check_area_tolerance and sketch_area and abs(built - sketch_area) > CORNER_AREA_TOLERANCE * sketch_area:
        raise ValueError(f"The listed corners enclose {area_feedback()}; list the corners all the way around {subject}, "
                         "following its walls and glazing.")
    if min_area and built < min_area:
        raise ValueError(f"The listed corners enclose too little of {subject}'s sketched floor ({area_feedback()}); "
                         f"list the corners all the way around {subject}, following its walls and glazing.")
    if max_area and built > 1.1 * max_area:
        raise ValueError(f"The listed corners enclose {area_feedback()}, more than the whole tenancy; list only the "
                         f"corners around {subject}.")
    return {"corners": picked, "parts": parts, "repaired": repaired,
            "missing_sides": str(reply.get("missing_sides", ""))[:300]}


def validate_unnamed_space_reply(reply, traced_names, transform, dwelling=False):
    """The untinted spaces the AI outlined, named by their use; none is a valid answer. A name already traced on the
    plan is refused (that room is tinted; its floor isn't missing)."""
    if not isinstance(reply, dict) or not isinstance(reply.get("spaces"), list):
        raise ValueError("The reply must contain a spaces list (empty when every room is tinted).")
    allowed = {name.casefold(): name for name in _room_names_for_context(dwelling)}
    traced = {str(name).casefold() for name in traced_names}
    spaces = []
    for row in reply["spaces"]:
        room = str((row or {}).get("room", "")).strip()
        if room.casefold() not in allowed:
            raise ValueError(f"Name each space with one of: {', '.join(_room_names_for_context(dwelling))} (got {room!r}).")
        if room.casefold() in traced:
            raise ValueError(f"{room} is already a tinted room; outline only floor that isn't tinted, with a use "
                             "name no tinted room has.")
        points = row.get("points_px")
        if not isinstance(points, list) or len(points) < 3:
            raise ValueError(f"The outline for {room} needs at least three corner points.")
        parts, repaired = outline_parts([_to_page(point, transform) for point in points], room)
        spaces.extend({"room": allowed[room.casefold()], "points": part, "reason": str(row.get("reason", ""))[:300],
                       **({"repaired": True} if repaired else {})} for part in parts)
    return spaces


def note_only_text(notes, then):
    """The sentence telling the AI which listed rooms are only mentioned in a note or legend (they may be copied
    boilerplate). notes: {room: the note line}."""
    if not notes:
        return ""
    quoted = "; ".join(f'{room} ("{text}")' for room, text in sorted(notes.items()))
    return (f"Only mentioned in a general note or finish legend, not labelled on the plan: {quoted}. Such a room may not "
            f"be in this tenancy at all; {then} ")


def room_naming_prompt(room_names, area_count, notes=None, dwelling=False):
    rooms = ", ".join(room_names)
    return ("The image is one architectural floor plan. Enclosed areas are tinted and numbered 1 to "
            f"{area_count}. This tenancy's rooms are: {rooms}. "
            + note_only_text(notes, "give an area that name only if what is drawn in it shows that use.")
            + "Name each numbered area using that list, judging from "
            "what is drawn in it (equipment, furniture, doors, signage, text). A room can sit inside another one (a bar "
            "walled off in the middle of a dining area): name it as that room. Buffet, servery and self-serve stations "
            "that customers walk up to belong to the dining or shop area they face, even when walls enclose them on "
            "three sides; a kitchen is the back-of-house area where food is prepared and cooked. Furniture or joinery drawn "
            "as a closed outline inside a room (a kitchen island, a bench) is part of the room it stands in: give it "
            "that room's name. If an area is not a room (a void, "
            "planter, duct, shaft or outside space) say \"not_a_room\". If one numbered area contains **two** of the "
            "rooms with no wall between them, give a split: a line in image pixels drawn along the drawn feature that "
            "separates them (counter edge, floor-finish change, bulkhead), and one point inside each room. "
            "A room may cover more than one numbered area; give each of them the same name. "
            "If an area is a room but none of those names fits (drawings often leave the main dining or sales space "
            f"unlabelled), name it by its use with one of: {', '.join(_room_names_for_context(dwelling))}. Answer every numbered area. "
            "Use only these names. Reply with JSON only:\n"
            "{\"areas\": [{\"number\": int, \"room\": string}],\n"
            " \"splits\": [{\"number\": int, \"line_px\": [[x, y], ...], \"rooms\": [{\"room\": string, \"point_px\": [x, y]}],"
            " \"feature\": string}]}")


def _to_page(point, transform):
    factor = transform["factor"]
    return (point[0] / factor + transform["offset_px"][0], point[1] / factor + transform["offset_px"][1])


def _allow_page_room(room, row, allowed, on_page_text=(), page=None):
    row = row or {}
    if room.casefold() in allowed:
        return allowed[room.casefold()]
    from ai.room_inference import plausible_room_label
    if not plausible_room_label(room) or len(room) > 60:
        return None
    printed = any(re.search(r"(?<![\w])" + re.escape(room) + r"(?![\w])", str(text), re.I)
                  for text in on_page_text)
    quote = str(row.get("evidence_excerpt") or "").strip()
    cited = page is not None and row.get("source_page") == page and quote and room.casefold() in quote.casefold()
    if not printed and not cited:
        return None
    allowed[room.casefold()] = room
    return room


def validate_naming_reply(reply, area_count, room_names, transform, require_all=False, dwelling=False,
                          on_page_text=(), page=None):
    """Check the AI's naming/split reply and convert image points back to page pixels. A room the drawings don't name
    may be named by its use (USE_ROOM_NAMES). With require_all, every numbered area must be answered, so a room-sized
    space can't be left out silently (replies saved before 2026-10-23 didn't have to)."""
    if not isinstance(reply, dict) or not isinstance(reply.get("areas"), list):
        raise ValueError("Naming reply must contain an areas list.")
    allowed = {name.casefold(): name for name in _room_names_for_context(dwelling)}
    allowed.update({name.casefold(): name for name in room_names})
    names, used = {}, Counter()
    for row in reply["areas"]:
        number = row.get("number") if isinstance(row, dict) else None
        if type(number) is not int or not 1 <= number <= area_count:
            raise ValueError(f"Naming reply refers to an unknown area: {number!r}.")
        room = str(row.get("room", "")).strip()
        if room != NOT_A_ROOM and _allow_page_room(room, row, allowed, on_page_text, page) is None:
            raise ValueError(f"Naming reply uses a room name that is not in the room list: {room!r}.")
        names[number - 1] = NOT_A_ROOM if room == NOT_A_ROOM else allowed[room.casefold()]
        if room != NOT_A_ROOM:
            used[allowed[room.casefold()]] += 1
    splits = []
    for row in reply.get("splits", []) or []:
        number = row.get("number") if isinstance(row, dict) else None
        if type(number) is not int or not 1 <= number <= area_count:
            raise ValueError(f"Split refers to an unknown area: {number!r}.")
        line = row.get("line_px")
        rooms = row.get("rooms")
        if not isinstance(line, list) or len(line) < 2 or not isinstance(rooms, list) or len(rooms) != 2:
            raise ValueError("Each split needs a line of at least two points and exactly two rooms.")
        converted = []
        for item in rooms:
            room = str((item or {}).get("room", "")).strip()
            if _allow_page_room(room, item, allowed, on_page_text, page) is None:
                raise ValueError(f"Split uses a room name that is not in the room list: {room!r}.")
            converted.append({"room": allowed[room.casefold()], "point": _to_page(item["point_px"], transform)})
            used[allowed[room.casefold()]] += 1
        splits.append({"area_index": number - 1, "line": [_to_page(point, transform) for point in line],
                       "rooms": converted, "feature": str(row.get("feature", ""))[:200]})
    for split in splits:
        named = names.pop(split["area_index"], None)
        if named and named != NOT_A_ROOM:
            used[named] -= 1  # the split's two rooms replace the area's single name
    # A room may span several enclosed areas (partial walls); those areas are
    # merged. A room may not be both split out of one area and named elsewhere.
    split_rooms = {item["room"] for split in splits for item in split["rooms"]}
    clashes = sorted(room for room in split_rooms if room in set(names.values()))
    if clashes or any(sum(item["room"] == room for split in splits for item in split["rooms"]) > 1 for room in split_rooms):
        raise ValueError("A room split out of one area cannot also be given to another area: " + ", ".join(clashes or sorted(split_rooms)) + ".")
    if require_all:
        answered = set(names) | {split["area_index"] for split in splits}
        missing = [index + 1 for index in range(area_count) if index not in answered]
        if missing:
            raise ValueError("Answer every numbered area (a listed room, a room named by its use, or not_a_room); "
                             "missing: " + ", ".join(str(number) for number in missing) + ".")
    return names, splits


def snap_polyline(points, segments, max_offset_px, max_angle_deg=3):
    """Move each polyline segment onto the nearest drawn line running the same way.

    A segment is snapped only to a drawn line within `max_offset_px` and within
    `max_angle_deg` of its direction; otherwise it keeps the AI's position and
    is reported as unsnapped.
    """
    snapped_segments, report = [], []
    for start, end in zip(points, points[1:]):
        angle = math.atan2(end[1] - start[1], end[0] - start[0])
        middle = Point((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
        best = None
        for candidate in segments:
            (x1, y1), (x2, y2) = candidate.coords[0], candidate.coords[-1]
            other = math.atan2(y2 - y1, x2 - x1)
            if abs((angle - other + math.pi / 2) % math.pi - math.pi / 2) > math.radians(max_angle_deg):
                continue
            distance = candidate.distance(middle)
            if distance <= max_offset_px and (best is None or distance < best[0]):
                best = (distance, candidate)
        if best is None:
            snapped_segments.append((start, end))
            report.append({"snapped": False})
            continue
        line = best[1]
        project = lambda point: line.interpolate(line.project(Point(point)))
        # Shift the AI segment onto the drawn line, keeping the AI's extent.
        shift_start, shift_end = project(start), project(end)
        snapped_segments.append(((shift_start.x, shift_start.y), (shift_end.x, shift_end.y)))
        report.append({"snapped": True, "offset_px": round(best[0], 1)})
    merged = [snapped_segments[0][0]] + [segment[1] for segment in snapped_segments]
    return merged, report


def split_area(polygon, line_points, room_points):
    """Cut `polygon` with a polyline extended to its boundary; name each piece by the point it contains."""
    from shapely.ops import split
    line = LineString(line_points)
    # Extend both ends well past the polygon so the cut reaches its edges.
    (x1, y1), (x2, y2) = line.coords[0], line.coords[1]
    (x3, y3), (x4, y4) = line.coords[-2], line.coords[-1]
    reach = max(polygon.bounds[2] - polygon.bounds[0], polygon.bounds[3] - polygon.bounds[1])
    def extend(ax, ay, bx, by):
        length = math.hypot(bx - ax, by - ay) or 1.0
        return (bx + (bx - ax) / length * reach, by + (by - ay) / length * reach)
    start = extend(x2, y2, x1, y1)
    end = extend(x3, y3, x4, y4)
    cut = LineString([start] + list(line.coords) + [end])
    pieces = [piece for piece in split(polygon, cut).geoms if piece.area > 0]
    if len(pieces) != 2:
        raise ValueError(f"The split line must divide the area into exactly two parts (got {len(pieces)}).")
    named = {}
    for item in room_points:
        holder = [piece for piece in pieces if piece.contains(Point(item["point"]))]
        if len(holder) != 1:
            raise ValueError(f"The point for {item['room']} is not inside exactly one part of the split area.")
        named[item["room"]] = holder[0]
    if len(set(map(id, named.values()))) != 2:
        raise ValueError("Both rooms of a split must be in different parts.")
    return named


# Splitting an open-plan area among the rooms printed in it.
OPEN_PLAN_MIN_GAP_MM = 600.0       # two room names closer than this across a cut are not split apart
OPEN_PLAN_FEATURE_TOL_MM = 120.0   # a drawn line this close to a cut runs along it
OPEN_PLAN_LABEL_REACH_MM = 300.0   # a room name printed this close to an area belongs to it


def _axis_lines(segments, axis):
    """(position, start, end) of the segments within 2 degrees of vertical (axis 0) or horizontal (axis 1)."""
    lines = []
    for start, end in segments:
        dx, dy = abs(end[0] - start[0]), abs(end[1] - start[1])
        if axis == 0 and dx <= dy * 0.035:
            lines.append(((start[0] + end[0]) / 2.0, min(start[1], end[1]), max(start[1], end[1])))
        elif axis == 1 and dy <= dx * 0.035:
            lines.append(((start[1] + end[1]) / 2.0, min(start[0], end[0]), max(start[0], end[0])))
    return sorted(lines)


def _cut_score(polygon, axis, position, lines, tolerance):
    """How good a straight cut is: the share of it running along drawn lines (a counter edge, a wall stub, a step),
    plus a bonus for a short cut across a narrow neck (a wide opening between two rooms)."""
    x0, y0, x1, y1 = polygon.bounds
    cut = (LineString([(position, y0 - 1), (position, y1 + 1)]) if axis == 0
           else LineString([(x0 - 1, position), (x1 + 1, position)])).intersection(polygon)
    length = cut.length
    if length <= 0:
        return None
    zone = cut.buffer(tolerance)
    covered = 0.0
    for line_position, start, end in lines:
        if abs(line_position - position) <= tolerance:
            drawn = (LineString([(position, start), (position, end)]) if axis == 0
                     else LineString([(start, position), (end, position)]))
            covered += drawn.intersection(zone).length
    span = (y1 - y0) if axis == 0 else (x1 - x0)
    return min(covered / length, 1.0) + 0.6 * (1.0 - length / span)


def _halves(polygon, axis, position):
    x0, y0, x1, y1 = polygon.bounds
    margin = 10.0
    if axis == 0:
        return (polygon.intersection(box(x0 - margin, y0 - margin, position, y1 + margin)),
                polygon.intersection(box(position, y0 - margin, x1 + margin, y1 + margin)))
    return (polygon.intersection(box(x0 - margin, y0 - margin, x1 + margin, position)),
            polygon.intersection(box(x0 - margin, position, x1 + margin, y1 + margin)))


def _polygons(geometry):
    return [part for part in getattr(geometry, "geoms", [geometry]) if part.geom_type == "Polygon" and part.area > 0]


def split_open_plan(polygon, labels, segments, mm_per_px):
    """Divide one enclosed area among the rooms printed in it, with straight cuts square to the drawing.

    labels is [(room name, (x, y))]: where each room's name is printed. The area is cut in two, between two groups of
    names, along the cut that best follows a drawn line (a counter edge, a wall stub, a step) or crosses the narrowest
    neck; each side is cut again until every piece holds one name. Pieces holding no name join the neighbour they
    share most edge with. The pieces cover the area exactly once: no gaps and no overlaps, so the plan reads as rooms
    side by side (the Turramurra house's sitting, entry, dining and living, 2026-11-20, which were drawn one by one
    as overlapping triangles). Returns [(room name, polygon)]; one name or none returns the area whole."""
    if len(labels) <= 1:
        return [(labels[0][0] if labels else None, polygon)]
    lines = [_axis_lines(segments, 0), _axis_lines(segments, 1)]
    gap, tolerance = OPEN_PLAN_MIN_GAP_MM / mm_per_px, OPEN_PLAN_FEATURE_TOL_MM / mm_per_px

    def divide(shape, names):
        if len(names) <= 1:
            return [(names[0][0] if names else None, shape)]
        best = None
        for axis in (0, 1):
            ordered = sorted(names, key=lambda item: item[1][axis])
            for index in range(len(ordered) - 1):
                low, high = ordered[index][1][axis], ordered[index + 1][1][axis]
                if high - low < gap:
                    continue
                positions = {(low + high) / 2.0} | {line[0] for line in lines[axis] if low + gap / 2 < line[0] < high - gap / 2}
                balance = min(index + 1, len(ordered) - index - 1) / len(ordered)
                for position in sorted(positions):
                    score = _cut_score(shape, axis, position, lines[axis], tolerance)
                    if score is not None and (best is None or score + 0.05 * balance > best[0]):
                        best = (score + 0.05 * balance, axis, position, ordered[:index + 1], ordered[index + 1:])
        if best is None:          # names too close together to cut between: the first keeps the area
            return [(names[0][0], shape)]
        _score, axis, position, first, second = best
        pieces = []
        for half, group in zip(_halves(shape, axis, position), (first, second)):
            for part in _polygons(half):
                inside = [item for item in group if part.buffer(1.0).contains(Point(item[1]))]
                pieces.extend(divide(part, inside) if inside else [(None, part)])
        return pieces

    pieces = divide(polygon, list(labels))
    named = [[name, shape] for name, shape in pieces if name]
    if not named:
        return [(None, polygon)]
    unjoined = []
    for name, orphan in [(name, shape) for name, shape in pieces if not name]:
        neighbour = max(named, key=lambda row: row[1].buffer(2.0).intersection(orphan).area)
        merged = unary_union([neighbour[1], orphan.buffer(0.5, join_style=2)]).buffer(-0.5, join_style=2)
        if merged.geom_type == "Polygon" and neighbour[1].buffer(2.0).intersects(orphan):
            neighbour[1] = merged
        else:                     # never lose floor: a piece that can't join a neighbour stays as its own area
            unjoined.append((None, orphan))
    # One room's name may be printed twice (pieces of one room on both sides of a cut): its pieces are joined.
    joined = {}
    for name, shape in named:
        joined[name] = unary_union([joined[name], shape]) if name in joined else shape
    result = []
    for name, shape in joined.items():
        result.extend((name, part) for part in _polygons(shape))
    return result + unjoined


def labels_in_area(polygon, labels, mm_per_px):
    """The printed room names inside an area, or within OPEN_PLAN_LABEL_REACH_MM of it (a name printed over a counter
    line), each name once."""
    reach = OPEN_PLAN_LABEL_REACH_MM / mm_per_px
    found, seen = [], set()
    for name, point in labels:
        if name.casefold() in seen:
            continue
        if polygon.distance(Point(point)) <= reach:
            inside = point if polygon.contains(Point(point)) else \
                polygon.exterior.interpolate(polygon.exterior.project(Point(point))).coords[0]
            found.append((name, tuple(inside)))
            seen.add(name.casefold())
    return found


SQUARE_MAX_DEG = 6.0          # an edge this close to the drawing's horizontal or vertical is meant to be square
SQUARE_MAX_AREA_CHANGE = 0.15


def square_polygon(polygon, max_deg=SQUARE_MAX_DEG):
    """An AI-drawn outline with its nearly horizontal and nearly vertical edges made exactly so.

    Each such edge is replaced by a horizontal or vertical line through its middle, and the corners are rebuilt where
    neighbouring lines meet; real diagonal walls (more than max_deg off) keep their direction. A picked or sketched
    outline is a few pixels off at each corner, which drew rooms with slightly slanted sides (the Turramurra house,
    2026-11-20). The outline is returned unchanged when squaring would make it invalid or change its area by more than
    SQUARE_MAX_AREA_CHANGE."""
    if polygon is None or polygon.is_empty or polygon.geom_type != "Polygon":
        return polygon
    points = list(polygon.exterior.coords)[:-1]
    if len(points) < 3:
        return polygon
    lines = []                    # (point on the line, direction)
    for start, end in zip(points, points[1:] + points[:1]):
        dx, dy = end[0] - start[0], end[1] - start[1]
        middle = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        angle = math.degrees(math.atan2(dy, dx)) % 180.0
        if min(angle, 180.0 - angle) <= max_deg:
            lines.append((middle, (1.0, 0.0)))
        elif abs(angle - 90.0) <= max_deg:
            lines.append((middle, (0.0, 1.0)))
        else:
            length = math.hypot(dx, dy) or 1.0
            lines.append((middle, (dx / length, dy / length)))
    corners = []
    for index, (point, direction) in enumerate(lines):
        previous_point, previous_direction = lines[index - 1]
        cross = previous_direction[0] * direction[1] - previous_direction[1] * direction[0]
        if abs(cross) < 1e-9:     # two parallel edges in a row: keep the original corner between them
            corners.append(points[index])
            continue
        t = ((point[0] - previous_point[0]) * direction[1] - (point[1] - previous_point[1]) * direction[0]) / cross
        corners.append((previous_point[0] + t * previous_direction[0], previous_point[1] + t * previous_direction[1]))
    squared = Polygon(corners)
    if not squared.is_valid or squared.is_empty or polygon.area <= 0:
        return polygon
    if abs(squared.area - polygon.area) > SQUARE_MAX_AREA_CHANGE * polygon.area:
        return polygon
    return squared


def drawn_segments(objects, style_ids, min_length_px=10):
    """Straight segments of the given styles, for snapping."""
    wanted = set(style_ids)
    segments = []
    for item in objects:
        if item["style_id"] not in wanted:
            continue
        for start, end in zip(item["points"], item["points"][1:]):
            if math.dist(start, end) >= min_length_px:
                segments.append(LineString([start, end]))
    return segments


# --- Packets: wall styles and dimension reading -------------------------------------

def render_styles(objects, summary, viewport, max_side=1536, max_styles=14):
    """Plan redrawn on white with each non-hatch style in its own colour, plus a numbered legend."""
    from PIL import Image, ImageDraw
    numbered = [row for row in summary if not row["hatch"]][:max_styles]
    colour_of = {row["style_id"]: COLOURS[index % len(COLOURS)] for index, row in enumerate(numbered)}
    left, top, right, bottom = viewport
    factor = min(1.0, (max_side - 260) / max(right - left, bottom - top))
    width, height = int((right - left) * factor), int((bottom - top) * factor)
    image = Image.new("RGB", (width + 260, max(height, 40 + 28 * len(numbered))), "white")
    draw = ImageDraw.Draw(image)
    to_image = lambda point: ((point[0] - left) * factor, (point[1] - top) * factor)
    for item in objects:
        colour = colour_of.get(item["style_id"])
        if colour is None:
            continue
        points = [to_image(point) for point in item["points"]]
        if item["filled"] and len(points) >= 3:
            draw.polygon(points, fill=colour)
        else:
            draw.line(points, fill=colour, width=2)
    for index, row in enumerate(numbered):
        y = 20 + 28 * index
        draw.rectangle([width + 20, y, width + 50, y + 18], fill=colour_of[row["style_id"]])
        draw.text((width + 60, y + 3), f"{index + 1}  ({row['count']} shapes)", fill=(0, 0, 0))
    return image, numbered


def dimension_line_candidates(objects, walls, viewport, limit=3, min_length_px=300):
    """Long thin straight lines terminated by ticks: likely dimension lines.

    Ticks (obliques, arrows or dots, filled or stroked) are small shapes on the
    line near each end. The measured span runs between the two tick centres,
    because the drawn line usually overshoots its termination points.
    """
    left, top, right, bottom = viewport
    small = []
    for item in objects:
        xs = [point[0] for point in item["points"]]
        ys = [point[1] for point in item["points"]]
        extent = max(max(xs) - min(xs), max(ys) - min(ys))
        if 3 <= extent <= 30:
            small.append(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))
    small_xy = numpy.array(small, dtype=float).reshape(-1, 2)
    candidates = []
    for item in objects:
        if item["filled"] or item["style"][0] > 0.3 or len(item["points"]) != 2:
            continue
        (x1, y1), (x2, y2) = item["points"]
        length = math.dist((x1, y1), (x2, y2))
        horizontal, vertical = abs(y1 - y2) < 0.5, abs(x1 - x2) < 0.5
        if length < min_length_px or not (horizontal or vertical):
            continue
        line = LineString(item["points"])
        if walls is not None and line.intersection(walls).length > 0.2 * length:
            continue
        along = (lambda point: point[0]) if horizontal else (lambda point: point[1])
        low, high = sorted((along((x1, y1)), along((x2, y2))))
        # Only points in the line's box (6 px around it) can be within 6 px: a plan has thousands of small shapes.
        nearby = numpy.flatnonzero((small_xy[:, 0] >= min(x1, x2) - 6) & (small_xy[:, 0] <= max(x1, x2) + 6)
                                   & (small_xy[:, 1] >= min(y1, y2) - 6) & (small_xy[:, 1] <= max(y1, y2) + 6))
        on_line = [small[index] for index in nearby if line.distance(Point(small[index])) <= 6]
        start_ticks = [along(point) for point in on_line if abs(along(point) - low) <= 20]
        end_ticks = [along(point) for point in on_line if abs(along(point) - high) <= 20]
        if not start_ticks or not end_ticks:
            continue
        span = (sum(end_ticks) / len(end_ticks)) - (sum(start_ticks) / len(start_ticks))
        if span <= 0.8 * length:
            continue
        edge_distance = min(abs(y1 - top), abs(bottom - y1)) if horizontal else min(abs(x1 - left), abs(right - x1))
        start_points = [point for point in on_line if abs(along(point) - low) <= 20]
        end_points = [point for point in on_line if abs(along(point) - high) <= 20]
        centre = lambda points: [sum(point[axis] for point in points) / len(points) for axis in (0, 1)]
        candidates.append({"points": [(x1, y1), (x2, y2)],
                           "tick_centres_image_px": [centre(start_points), centre(end_points)],
                           "length_px": length, "span_px": span, "edge_distance_px": edge_distance})
    candidates.sort(key=lambda row: (-row["span_px"], row["edge_distance_px"]))
    chosen = []
    for row in candidates:
        if all(LineString(row["points"]).distance(LineString(other["points"])) > 20 for other in chosen):
            chosen.append(row)
        if len(chosen) == limit:
            break
    return chosen


def dimension_prompt():
    return ("The image is a crop of an architectural plan. One dimension line is highlighted in red. What number is "
            "printed for that dimension line (the dimension text that sits on or beside it, in millimetres)? Read only "
            "what is printed; if unreadable return {\"value_mm\": null, \"printed_text\": \"\"} so another line can be checked. Reply with JSON only: {\"value_mm\": int|null, "
            "\"printed_text\": string}")


def calibration_from_dimension(value_mm, length_px, declared_mm_per_px, tolerance=0.02):
    """Printed-dimension calibration; must agree with the declared drawing scale within 2 %."""
    if not isinstance(value_mm, (int, float)) or value_mm <= 0 or length_px <= 0:
        raise ValueError("A positive printed dimension and line length are required.")
    mm_per_px = value_mm / length_px
    difference = abs(mm_per_px / declared_mm_per_px - 1) if declared_mm_per_px else None
    if difference is None or difference > tolerance:
        raise ValueError(f"The printed dimension gives {mm_per_px:.4f} mm/px, which does not agree with the declared "
                         f"scale ({declared_mm_per_px} mm/px) within {tolerance:.0%}.")
    return {"mm_per_px": mm_per_px, "status": "agreed", "dimension_value_mm": value_mm,
            "scale_difference": round(difference, 5), "method": "ai_read_printed_dimension"}


# --- Full-room AI outlines (open plans with no enclosing walls) ---------------------

def outline_prompt(room_names, references=(), notes=None, dwelling=False):
    """The outline request. references: the other sheets sent after the plan (image 2, 3, ...) that mention the room
    names, as {"page", "rooms"}: the plan to draw on often has no room names, so without them the AI guesses which
    space is which and draws only the obvious ones. A sheet may mention a name only in a note with an arrow to the area
    (Butcher Buffet: "ceiling in bar area"), so the prompt doesn't promise labels."""
    rooms = ", ".join(room_names)
    caution = note_only_text(notes, "if you can't see it on the plan, put it under not_drawn rather than drawing a guess.")
    shape = (caution + "Give each outline as the corner points of the room's floor, in order around the room, following the inside "
             "face of walls where there are walls, and the drawn boundary (tenancy line, counter edge, floor-finish "
             "change) where there is no wall. A room inside another room (e.g. a bar in a dining area) is drawn on its "
             "own, and the larger room is drawn around its whole space; the inner room's area is taken off it. Name the "
             "drawn feature you followed for any side without a wall. Where no name is printed, recognise a room by "
             "what is drawn in it: cooking equipment and benches for a kitchen, insulated panel rooms with shelving for "
             "a coolroom or freezer, tables and seats for a dining area or shop. Also draw any other room-sized space "
             "inside the tenancy that none of the listed names covers (drawings often leave the main dining or sales "
             f"area unlabelled), naming it by its use with one of: {', '.join(_room_names_for_context(dwelling))}. Draw every room in the "
             "list; if a room really is not on ")
    if not references:
        return ("The image is one architectural floor plan. Draw the outline of each of these rooms: " + rooms + ". "
                + shape + "this plan, put it under not_drawn with the reason. Give coordinates in image pixels. "
                "Reply with JSON only:\n" + OUTLINE_REPLY_FORMAT)
    sheets = " ".join(f"Image {index + 2} is page {row['page']} of the same set, which mentions {', '.join(row['rooms'])} "
                      "(as a room label, or in a note with an arrow to the area)." for index, row in enumerate(references))
    return ("Image 1 is an architectural floor plan. Draw the outline of each of these rooms on image 1: " + rooms + ". "
            "Image 1 may not print the room names. " + sheets + " The other images show the same floor; use them only "
            "to find where each room is, then draw it on image 1. Give every coordinate on image 1 only. "
            + shape + "image 1, put it under not_drawn with the reason. Reply with JSON only:\n" + OUTLINE_REPLY_FORMAT)


OUTLINE_REPLY_FORMAT = ("{\"rooms\": [{\"room\": string, \"points_px\": [[x, y], ...], \"open_sides\": string}], "
                        "\"not_drawn\": [{\"room\": string, \"reason\": string}]}")


def outline_omissions(reply, room_names, outlines):
    """The listed rooms an outline reply neither drew nor explained under not_drawn, and the explained ones
    ({room: reason}). An explanation needs a reason; a bare name doesn't count."""
    drawn = {row["room"].casefold() for row in outlines}
    explained = {}
    for row in (reply.get("not_drawn") if isinstance(reply, dict) and isinstance(reply.get("not_drawn"), list) else []):
        room, reason = str((row or {}).get("room", "")).strip(), str((row or {}).get("reason", "")).strip()
        if room and reason:
            explained[room.casefold()] = reason[:300]
    omitted = [name for name in room_names if name.casefold() not in drawn and name.casefold() not in explained]
    return omitted, {name: explained[name.casefold()] for name in room_names if name.casefold() in explained
                     and name.casefold() not in drawn}


def subtract_nested(polygons, inside_share=0.8):
    """Each polygon less the other outlines lying inside it (at least inside_share of their area): a bar drawn
    inside the dining area is not counted twice. Returns [(net polygon, [names taken off])] in the same order;
    polygons is [(name, polygon)]."""
    result = []
    for index, (_name, outer) in enumerate(polygons):
        net, taken = outer, []
        for other, (inner_name, inner) in enumerate(polygons):
            if other == index or inner.area <= 0 or inner.area >= outer.area:
                continue
            if outer.intersection(inner).area >= inside_share * inner.area:
                net = net.difference(inner)
                taken.append(inner_name)
        result.append((net, taken))
    return result


def same_space(first, second, share=0.8):
    """Two outlines that mostly cover each other are one space under two names (set 15's first floor: Living drawn over
    the walled Rumpus), unlike a bar inside a dining area, which covers only a small part of it."""
    overlap = first.intersection(second).area
    return first.area > 0 and second.area > 0 and overlap >= share * first.area and overlap >= share * second.area


def without_overlaps(piece, others, inside_share=0.8, ignore_share=0.02):
    """piece less the floor other traced rooms already cover, so no floor is counted twice; None when it is one of them
    (same_space). A piece mostly inside a larger room stays whole: it is a room within that room. Touching rooms whose
    outlines differ by a wall's thickness aren't changed. others is [(name, polygon)]."""
    net = piece
    for _name, other in others:
        overlap = piece.intersection(other).area
        if overlap <= ignore_share * piece.area:
            continue
        if same_space(piece, other, inside_share):
            return None
        if overlap < inside_share * piece.area:
            net = net.difference(other)
    return net


def faces_drawn_wall(edge, room_points, segments, mm_per_px, start_mm=450, reach_m=30):
    """Whether, looking outward from a room side (from a quarter, half and three-quarters along it), a drawn wall
    line is met every time within reach_m: the side faces more of the building (a dining area, a store room) rather
    than the outside of the plan, where a glazed shopfront or an outer wall drawn without wall lines looks onto
    nothing."""
    (x1, y1), (x2, y2) = edge
    length = math.dist(edge[0], edge[1])
    if length <= 0 or not mm_per_px:
        return False
    nx, ny = -(y2 - y1) / length, (x2 - x1) / length
    if Polygon(room_points).contains(Point((x1 + x2) / 2 + nx * 3, (y1 + y2) / 2 + ny * 3)):
        nx, ny = -nx, -ny          # point the normal away from the room
    start, reach = start_mm / mm_per_px, reach_m * 1000 / mm_per_px
    for share in (0.25, 0.5, 0.75):
        x, y = x1 + (x2 - x1) * share, y1 + (y2 - y1) * share
        ray = LineString([(x + nx * start, y + ny * start), (x + nx * reach, y + ny * reach)])
        if not any(segment.intersects(ray) for segment in segments):
            return False
    return True


def wall_coverage(edge, segments, mm_per_px, max_offset_mm=400, max_angle_deg=8):
    """The share (0-1) of a room side with a drawn wall line running along it: parallel within max_angle_deg and
    within max_offset_mm. An open side (a counter edge, a floor-finish change) has little or none."""
    (x1, y1), (x2, y2) = edge
    length = math.dist(edge[0], edge[1])
    if length <= 0 or not mm_per_px:
        return 0.0
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    angle = math.atan2(uy, ux)
    spans = []
    for segment in segments:
        coords = list(segment.coords)
        (a1, b1), (a2, b2) = coords[0], coords[-1]
        turn = abs(((math.atan2(b2 - b1, a2 - a1) - angle + math.pi / 2) % math.pi) - math.pi / 2)
        if math.degrees(turn) > max_angle_deg:
            continue
        offsets = (abs((a1 - x1) * uy - (b1 - y1) * ux), abs((a2 - x1) * uy - (b2 - y1) * ux))
        if max(offsets) * mm_per_px > max_offset_mm:
            continue
        low, high = sorted(((a1 - x1) * ux + (b1 - y1) * uy, (a2 - x1) * ux + (b2 - y1) * uy))
        low, high = max(0.0, low), min(length, high)
        if high > low:
            spans.append((low, high))
    covered, reach = 0.0, 0.0
    for low, high in sorted(spans):       # merge overlaps so double wall lines aren't counted twice
        low = max(low, reach)
        if high > low:
            covered += high - low
            reach = high
    return min(1.0, covered / length)


def outline_wall_review(points, segments, mm_per_px, open_sides=""):
    """Flag Turramurra-style slanted Dining/Kitchen edges when expected walls are absent.

    The reply may identify open plan sides by compass direction; those sides are excluded.
    With too little wall evidence to judge a room, leave it for the other checks.
    """
    # Door openings dominate small rooms, so two unwalled edges there are weak evidence.
    if not segments or not mm_per_px or len(points) < 3 or Polygon(points).area * mm_per_px ** 2 < 8_000_000:
        return ""
    wording = str(open_sides).casefold()
    if re.search(r"\ball sides\b[^.;]*\b(open|no wall)\b", wording):
        return ""
    bounds = Polygon(points).bounds
    edges = list(zip(points, [*points[1:], points[0]]))
    measured = []
    for start, end in edges:
        length = math.dist(start, end)
        if length * mm_per_px < 800:
            continue
        mx, my = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
        distances = {"west": abs(mx - bounds[0]), "east": abs(mx - bounds[2]),
                     "north": abs(my - bounds[1]), "south": abs(my - bounds[3])}
        side = min(distances, key=distances.get)
        side_word = {"west": "(?:west|left)", "east": "(?:east|right)",
                     "north": "(?:north|top)", "south": "(?:south|bottom)"}[side]
        if re.search(r"\b" + side_word + r"\s+(?:side|edge)\b[^.;]*\b(open|no wall|joinery|counter|floor.finish|balcony edge|tenancy line)\b", wording):
            continue
        # The broad 400 mm / 8 degree snap allowance can make a trapezoid look walled.
        measured.append((length, wall_coverage((start, end), segments, mm_per_px,
                                               max_offset_mm=150, max_angle_deg=3)))
    if len(measured) < 2:
        return ""
    total = sum(length for length, _ in measured)
    covered = sum(length * share for length, share in measured) / total
    poor = sum(share < 0.35 for _, share in measured)
    if (covered < 0.35 and sum(share >= 0.5 for _, share in measured) < 2) or (poor >= 2 and poor >= len(measured) / 2):
        return f"Outline edges follow only {covered:.0%} of nearby drawn walls; review the room boundary."
    return ""


def outline_printed_label(points, room, labels, page_names):
    """Resolve Turramurra's Media/Family and Bedroom/Bedroom 5 swaps from labels inside the floor."""
    polygon = Polygon(points)
    inside = {name for name, point in labels if polygon.contains(Point(point))}
    if not inside or room.casefold() in {name.casefold() for name in inside}:
        return room, ""
    printed_on_page = {str(name).casefold() for name in page_names}
    if len(inside) == 1 and room.casefold() not in printed_on_page:
        return next(iter(inside)), ""
    return room, f"Outline for {room} contains printed label(s) {', '.join(sorted(inside))}, but not its own; review the room name."


def _printed_name_kind(name):
    """("room", display name) or ("marker", word) for a name printed_room_names knows, else ("", "")."""
    from ai import printed_room_names
    known = printed_room_names._PHRASES.get(printed_room_names._compact(name))
    return (known[0], known[1]) if known else ("", "")


def names_from_printed_labels(names, areas, labels):
    """The room-naming answer, with an area named after a room printed elsewhere given the one name printed inside it.

    names: {area index: name}; areas: the enclosed areas; labels: [(name, (x, y))] where room names are printed. A
    label belongs to the smallest area holding it, as in assign_labels. An area's name changes only when that area
    holds exactly one printed name, the AI's name is printed on the plan but none of its labels is in this area, and
    no other area holding that label was given it. Sample house, 18 Dec 2026: the box holding STUDY was named Family,
    and the Study's outline was then thrown away as "the same space as Family" seven times and left out of the load.
    Returns (names, notes)."""
    held = defaultdict(list)
    for name, point in labels:
        spot = Point(point)
        containing = [index for index, area in enumerate(areas) if area.contains(spot)]
        if containing:
            held[min(containing, key=lambda index: areas[index].area)].append(name)
    printed = {str(name).casefold() for name, _point in labels}
    named_holder = {str(names[index]).casefold() for index in held if index in names
                    if str(names[index]).casefold() in {str(name).casefold() for name in held[index]}}
    result, notes = dict(names), []
    for index, name in names.items():
        inside = {str(label).casefold(): label for label in held.get(index, [])}
        if (name == NOT_A_ROOM or len(inside) != 1 or str(name).casefold() in inside
                or str(name).casefold() not in printed):
            continue
        key, label = next(iter(inside.items()))
        kind, meaning = _printed_name_kind(label)
        if key in named_holder or kind == "marker" or (meaning and meaning == _printed_name_kind(name)[1]):
            continue   # a void, lift or stair isn't a room to name; "Wir" for "Walk in robe" is the same room
        result[index] = label
        notes.append(f"Area {index + 1}: named {label}, the name printed inside it, not {name}, which is printed elsewhere.")
    return result, notes


REPEATED_OUTLINE_OVERLAP = 0.5


def validate_outline_reply(reply, room_names, transform, dwelling=False, on_page_text=(), page=None,
                           diagnostics=None):
    """The drawn outlines, for the listed rooms and for spaces no listed name covers, named by their use
    (USE_ROOM_NAMES). Each room is checked on its own: one unusable outline or unlisted name is reported in
    `diagnostics` (not_drawn / extra_rooms) instead of refusing the rooms drawn well (Turramurra, 2026-11-26)."""
    if not isinstance(reply, dict) or not isinstance(reply.get("rooms"), list):
        raise ValueError("Outline reply must contain a rooms list.")
    # A space no printed name covers may still be named by its use (USE_ROOM_NAMES), or by a name printed on this page.
    allowed = {name.casefold(): name for name in _room_names_for_context(dwelling)}
    allowed.update({name.casefold(): name for name in room_names})
    notes = diagnostics if diagnostics is not None else {}
    notes.setdefault("not_drawn", [])
    notes.setdefault("extra_rooms", [])
    outlines, drawn = [], {}
    for row in reply["rooms"]:
        if not isinstance(row, dict):
            raise ValueError("Each outline room must be an object.")
        room = str(row.get("room", "")).strip()
        if _allow_page_room(room, row, allowed, on_page_text, page) is None:
            # Not applied, but kept for the reviewer: one unlisted name used to throw away every other room on the page.
            notes["extra_rooms"].append({"room": room, "reason": "Not in the room list, not a use name and not printed on this page."})
            continue
        try:
            points = row.get("points_px")
            if not isinstance(points, list) or len(points) < 3:
                raise ValueError(f"The outline for {room} needs at least three corner points.")
            parts, repaired = outline_parts([_to_page(point, transform) for point in points], room)
        except (ValueError, TypeError, KeyError, IndexError, GEOSException) as error:
            notes["not_drawn"].append({"room": allowed[room.casefold()], "reason": str(error)})
            continue
        for part in parts:
            # A name given again is another part of that room ("Bedrooms" over four bedrooms, set 15 2026-11-07, where
            # refusing it lost the whole ground floor); the same outline given again is dropped.
            polygon = Polygon(part).buffer(0)
            earlier = drawn.setdefault(room.casefold(), [])
            if any(polygon.intersection(other).area > REPEATED_OUTLINE_OVERLAP * min(polygon.area, other.area) for other in earlier):
                continue
            earlier.append(polygon)
            outlines.append({"room": allowed[room.casefold()], "points": part, "open_sides": str(row.get("open_sides", ""))[:300],
                             **({"repaired": True} if repaired else {})})
    if not outlines:
        detail = notes["not_drawn"][0]["reason"] if notes["not_drawn"] else "No listed room has a valid outline."
        raise ValueError(f"Outline reply has no usable rooms. {detail}")
    drawn_names = {row["room"].casefold() for row in outlines}
    notes["not_drawn"] = [row for row in notes["not_drawn"] if row["room"].casefold() not in drawn_names]
    return outlines


def _line_intersection(a1, a2, b1, b2):
    (x1, y1), (x2, y2), (x3, y3), (x4, y4) = a1, a2, b1, b2
    denominator = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denominator) < 1e-9:
        return None
    t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denominator
    return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))


def snap_polygon(points, segments, max_offset_px, max_angle_deg=8):
    """Snap each sketched edge to the nearest parallel drawn line, then rebuild the corners.

    Corners are where consecutive snapped edges meet, so a room sketched a little
    off takes its exact size from the drawing. Edges with no drawn line nearby
    keep the sketch and are counted as unsnapped.
    """
    ring = list(points)
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    edges, report = [], []
    for start, end in zip(ring, ring[1:]):
        snapped, row = snap_polyline([start, end], segments, max_offset_px, max_angle_deg)
        edges.append((snapped[0], snapped[1]))
        report.append(row[0])
    corners = []
    for index, edge in enumerate(edges):
        previous = edges[index - 1]
        corner = _line_intersection(previous[0], previous[1], edge[0], edge[1])
        original = ring[index]
        if corner is None or math.dist(corner, original) > 4 * max_offset_px:
            corner = original  # parallel neighbours or a wild intersection: keep the sketch
        corners.append(corner)
    polygon = Polygon(corners)
    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    return polygon, {"edges": len(report), "snapped_edges": sum(item["snapped"] for item in report)}


def choose_area(printed_m2=None, enclosed_m2=None, outline_m2=None, tolerance=0.05):
    """Area source in order of trust: printed on the drawing, enclosed by walls, AI outline.

    A computed area that disagrees with a printed one by more than the tolerance
    is reported; the printed value is used.
    """
    if printed_m2:
        computed = enclosed_m2 or outline_m2
        conflict = computed is not None and abs(computed / printed_m2 - 1) > tolerance
        return {"area_m2": printed_m2, "source": "printed_on_drawing",
                "conflict": (f"Measured {computed:.2f} m² differs from the printed {printed_m2} m²." if conflict else "")}
    if enclosed_m2:
        return {"area_m2": enclosed_m2, "source": "enclosed_walls", "conflict": ""}
    if outline_m2:
        return {"area_m2": outline_m2, "source": "ai_outline_snapped", "conflict": ""}
    return {"area_m2": None, "source": "none", "conflict": ""}


# --- Outline simplification and wall runs --------------------------------------------

def _turn_degrees(a, b, c):
    first = math.atan2(b[1] - a[1], b[0] - a[0])
    second = math.atan2(c[1] - b[1], c[0] - b[0])
    return abs((math.degrees(second - first) + 180) % 360 - 180)


def _merge_collinear(points, max_turn_deg):
    """Drop vertices where the outline barely turns (closed ring, first == last)."""
    ring = list(points[:-1])
    changed = True
    while changed and len(ring) > 3:
        changed = False
        for index in range(len(ring)):
            previous, current, following = ring[index - 1], ring[index], ring[(index + 1) % len(ring)]
            if _turn_degrees(previous, current, following) < max_turn_deg:
                del ring[index]
                changed = True
                break
    return ring + [ring[0]]


def simplify_outline(polygon, mm_per_px, jog_mm=150.0, max_area_change=0.01, max_turn_deg=5.0):
    """Reduce a measured room outline to the walls a person would trace.

    Removes hairline artefacts of gap closing and wall jogs or piers shallower
    than `jog_mm`, then merges edges that run on in nearly the same direction.
    The area may change by at most `max_area_change` (1 %); otherwise the
    tolerance is halved until it fits, and the original outline is kept if
    nothing does.
    """
    if polygon is None or polygon.is_empty or polygon.area <= 0:
        raise ValueError("A room outline with a positive area is required.")
    original_edges = len(polygon.exterior.coords) - 1
    tolerance = jog_mm / mm_per_px
    while tolerance >= 0.5:
        candidate = polygon.simplify(tolerance, preserve_topology=True)
        if candidate.geom_type == "Polygon" and not candidate.is_empty:
            points = _merge_collinear(list(candidate.exterior.coords), max_turn_deg)
            simplified = Polygon(points)
            change = abs(simplified.area / polygon.area - 1)
            if simplified.is_valid and len(points) >= 4 and change <= max_area_change:
                return simplified, {"edges_before": original_edges, "edges_after": len(points) - 1,
                                    "area_change": round(change, 5), "tolerance_mm": round(tolerance * mm_per_px, 1)}
        tolerance /= 2
    return polygon, {"edges_before": original_edges, "edges_after": original_edges, "area_change": 0.0,
                     "tolerance_mm": 0.0, "note": "No simplification kept the area within the limit."}


def wall_runs(points, mm_per_px, max_angle_deg=5.0, max_offset_mm=400.0, max_gap_mm=2000.0, min_edge_mm=500.0):
    """Group an outline's edges into straight wall runs, by line rather than by order.

    Edges of at least `min_edge_mm` that face the same way (within
    `max_angle_deg`, so they are on the same side of the room), lie within
    `max_offset_mm` of one line, and are no more than `max_gap_mm` apart along
    it form one run: for example a shopfront broken by a pier, or a wall with a
    shallow recess. Shorter edges (jogs, reveals) join the run of their longer
    neighbour. Each run reports its edge indices, direction, the summed length
    of its edges on the line, and its end-to-end span, which is what an
    elevation's printed overall dimension measures.
    """
    ring = list(points)
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    edges = [(index, ring[index], ring[index + 1]) for index in range(len(ring) - 1)]
    if not edges:
        return []
    length_mm = lambda edge: math.dist(edge[1], edge[2]) * mm_per_px
    heading = lambda edge: math.degrees(math.atan2(edge[2][1] - edge[1][1], edge[2][0] - edge[1][0])) % 360

    def offset_mm(base, point):
        (x1, y1), (x2, y2) = base[1], base[2]
        length = math.hypot(x2 - x1, y2 - y1) or 1.0
        return abs((x2 - x1) * (y1 - point[1]) - (x1 - point[0]) * (y2 - y1)) / length * mm_per_px

    def along(base, point):
        angle = math.radians(heading(base))
        return (point[0] * math.cos(angle) + point[1] * math.sin(angle)) * mm_per_px

    long_edges = sorted((edge for edge in edges if length_mm(edge) >= min_edge_mm), key=length_mm, reverse=True)
    groups = []  # each: {"base": edge, "members": [edges]}
    for edge in long_edges:
        placed = False
        for group in groups:
            base = group["base"]
            turn = abs((heading(edge) - heading(base) + 180) % 360 - 180)
            if turn > max_angle_deg or max(offset_mm(base, edge[1]), offset_mm(base, edge[2])) > max_offset_mm:
                continue
            group["members"].append(edge)
            placed = True
            break
        if not placed:
            groups.append({"base": edge, "members": [edge]})
    # Split a line group where its pieces are further apart than max_gap_mm.
    runs = []
    for group in groups:
        base = group["base"]
        members = sorted(group["members"], key=lambda edge: min(along(base, edge[1]), along(base, edge[2])))
        current, reach = [], None
        for edge in members:
            low, high = sorted((along(base, edge[1]), along(base, edge[2])))
            if current and low - reach > max_gap_mm:
                runs.append((base, current))
                current, reach = [], None
            current.append(edge)
            reach = high if reach is None else max(reach, high)
        if current:
            runs.append((base, current))
    run_of = {}
    for number, (_base, members) in enumerate(runs):
        for edge in members:
            run_of[edge[0]] = number
    # Short edges join the run of their longer neighbour (previous or next edge).
    for edge in edges:
        if edge[0] in run_of:
            continue
        neighbours = [edges[(edge[0] - 1) % len(edges)], edges[(edge[0] + 1) % len(edges)]]
        owned = [item for item in neighbours if item[0] in run_of]
        if owned:
            run_of[edge[0]] = run_of[max(owned, key=length_mm)[0]]
        else:
            runs.append((edge, [edge]))
            run_of[edge[0]] = len(runs) - 1
    result = []
    for number, (base, members) in enumerate(runs):
        indices = sorted(index for index, run in run_of.items() if run == number)
        positions = [along(base, point) for edge in members for point in (edge[1], edge[2])]
        result.append({"run_index": number, "edge_indices": indices, "direction_deg": round(heading(base), 1),
                       "length_m": round(sum(length_mm(edge) for edge in members) / 1000.0, 3),
                       "span_m": round((max(positions) - min(positions)) / 1000.0, 3),
                       "start_px": list(min((edge[1] for edge in members), key=lambda point: along(base, point))),
                       "end_px": list(max((edge[2] for edge in members), key=lambda point: along(base, point)))})
    result.sort(key=lambda row: min(row["edge_indices"]))
    for number, row in enumerate(result):
        row["run_index"] = number
    return result


# --- Raster (scanned) plans ------------------------------------------------------------

RASTER_MAX_LINE_DENSITY = 2.0  # metres of drawn (non-hatch) line per m² of plan


def vector_line_density(objects, viewport, mm_per_px):
    """Metres of drawn, non-hatch line per square metre of plan area."""
    plan = box(*viewport)
    hatch = hatch_styles(objects)
    length = sum(LineString(item["points"]).intersection(plan).length for item in objects if item["style"] not in hatch)
    area_m2 = plan.area * mm_per_px ** 2 / 1e6
    return (length * mm_per_px / 1000.0) / area_m2 if area_m2 > 0 else 0.0


def page_is_raster(pdf_page, viewport_px, image_px_per_pt, mm_per_px, objects=None, min_cover=0.5):
    """True when the plan is a scanned image: images cover most of the plan area
    and there is little drawn line work (vector plans have about 5-6 m/m²; a
    scanned plan with vector annotations under 1). Pages with background images
    under a full vector drawing are not raster."""
    origin_x, origin_y = (float(value) for value in (getattr(pdf_page, "bbox", None) or (0, 0, 0, 0))[:2])
    plan = box(*viewport_px)
    tiles = [box((float(image["x0"]) - origin_x) * image_px_per_pt, (float(image["top"]) - origin_y) * image_px_per_pt,
                 (float(image["x1"]) - origin_x) * image_px_per_pt, (float(image["bottom"]) - origin_y) * image_px_per_pt)
             for image in getattr(pdf_page, "images", []) or []]
    if not tiles or plan.area <= 0:
        return False
    if unary_union(tiles).intersection(plan).area / plan.area < min_cover:
        return False
    objects = objects if objects is not None else extract_page_objects(pdf_page, image_px_per_pt)
    return vector_line_density(objects, viewport_px, mm_per_px) < RASTER_MAX_LINE_DENSITY


def raster_wall_geometry(page_image, viewport, mm_per_px, dark_threshold=180, min_wall_mm=60.0, cell_mm=20.0):
    """Walls from a rendered plan image: dark areas at least `min_wall_mm` thick.

    Thin lines (dimensions, grid, text, hatching) are removed by an opening of
    the dark-pixel mask; what remains is turned into rectangles in page pixels,
    so `enclosed_rooms` can be used exactly as for vector plans.
    """
    import numpy as np
    from scipy import ndimage

    left, top, right, bottom = (int(round(value)) for value in viewport)
    grey = np.asarray(page_image.convert("L").crop((left, top, right, bottom)))
    step = max(1, int(cell_mm // mm_per_px))
    cells = ndimage.minimum_filter(grey, size=step)[::step, ::step] if step > 1 else grey
    dark = cells < dark_threshold
    size = max(1, int(round(min_wall_mm / (mm_per_px * step))))
    walls = ndimage.binary_opening(dark, structure=np.ones((size, size), dtype=bool))
    rectangles, open_runs = [], {}
    for row in range(walls.shape[0] + 1):
        runs = set()
        if row < walls.shape[0]:
            line = walls[row]
            edges = np.flatnonzero(np.diff(np.concatenate(([0], line.astype(np.int8), [0]))))
            runs = {(int(edges[index]), int(edges[index + 1])) for index in range(0, len(edges), 2)}
        for run in list(open_runs):
            if run not in runs:
                start_row = open_runs.pop(run)
                rectangles.append(box(left + run[0] * step, top + start_row * step, left + run[1] * step, top + row * step))
        for run in runs:
            open_runs.setdefault(run, row)
    return unary_union(rectangles) if rectangles else None


# Same-named outlines further apart than this have a wall between them: separate rooms. The thinnest wall the wall
# finder accepts (PAIRED_WALL_MIN_MM); a kitchen island's double edge line left 55 mm between it and the kitchen floor
# around it, and 50 mm made them two kitchens (Turramurra, 2026-11-21).
SEPARATE_ROOM_GAP_MM = 60.0
SEPARATE_ROOM_MIN_M2 = 1.0       # a smaller separate piece stays part of the same-named room it is nearest


def separate_rooms(shapes, mm_per_px, min_m2=SEPARATE_ROOM_MIN_M2, gap_mm=SEPARATE_ROOM_GAP_MM):
    """Group same-named outline pieces into rooms: pieces that touch (within gap_mm) are one room; a group smaller than
    min_m2 joins the room it is nearest. Returns lists of indexes into shapes, one per room, in plan reading order
    (top to bottom in 1 m bands, then left to right) so the numbering is the same on every rebuild. One room, or
    none big enough to stand alone, gives a single group."""
    if not shapes:
        return []
    groups = []
    for index, shape in enumerate(shapes):
        touching = [group for group in groups if any(shape.distance(shapes[other]) * mm_per_px <= gap_mm for other in group)]
        merged = [index]
        for group in touching:
            merged += group
            groups.remove(group)
        groups.append(sorted(merged))
    union = lambda group: unary_union([shapes[index] for index in group])
    big = [group for group in groups if union(group).area * (mm_per_px / 1000) ** 2 >= min_m2]
    if len(big) < 2:
        return [list(range(len(shapes)))]
    for group in groups:
        if group not in big:
            nearest = min(big, key=lambda other: union(group).distance(union(other)))
            nearest += group
    band_px = 1000.0 / mm_per_px if mm_per_px > 0 else 1.0
    def reading_order(group):
        centre = union(group).centroid
        return (math.floor(centre.y / band_px), round(centre.x, 3), round(centre.y, 3))
    return [sorted(group) for group in sorted(big, key=reading_order)]
