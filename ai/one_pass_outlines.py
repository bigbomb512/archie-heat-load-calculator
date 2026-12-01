"""One pass over a vector plan page: the enclosed areas, each named by the room name printed inside it.

The walls are closed at doorways and the enclosed areas found (room_outline.enclosed_rooms), floor under a printed
name that no area holds is added (unenclosed_named_floor), and each area takes the name printed in it. An area with
two or more names is divided among them (split_open_plan). Nothing here asks the AI: what the pass can't settle is
returned as unnamed areas, ambiguous areas and unplaced names, for one leftover question.

Plan: docs/superpowers/plans/2026-11-30-one-pass-room-outlines.md (Task 1). On 29-30 Nov 2026 every outline failure
found came from drawing steps overwriting each other, not from reading the lines; this pass is deterministic, so the
same page gives the same rooms whichever model chose the wall styles.
"""

from collections import namedtuple

from shapely.geometry import Point

from ai import room_outline

PageRoom = namedtuple("PageRoom", "name polygon source")            # source: "label", "split" or "open_floor"
PageResult = namedtuple("PageResult", "rooms unnamed ambiguous unplaced")


def _spot(polygon):
    point = polygon.representative_point() if polygon.is_empty else polygon.centroid
    return (round(point.y, 1), round(point.x, 1))


def _owners(areas, labels, mm_per_px):
    """{area index: [(name, point)]} and the names no area holds: a name belongs to the smallest area containing it,
    else to the nearest within OPEN_PLAN_LABEL_REACH_MM."""
    reach = room_outline.OPEN_PLAN_LABEL_REACH_MM / mm_per_px
    owned, unplaced = {}, []
    for name, point in sorted(labels, key=lambda row: (str(row[0]), tuple(row[1]))):
        spot = Point(point)
        inside = [index for index, area in enumerate(areas) if area.contains(spot)]
        if inside:
            owner = min(inside, key=lambda index: areas[index].area)
        else:
            near = sorted((area.distance(spot), index) for index, area in enumerate(areas))
            owner = near[0][1] if near and near[0][0] <= reach else None
        if owner is None:
            unplaced.append(name)
        else:
            owned.setdefault(owner, []).append((name, tuple(point)))
    return owned, unplaced


def _numbered(rooms):
    """A name printed in two or more areas is numbered " (1)", " (2)" top to bottom, then left to right, as
    _number_repeated_house_bedrooms numbers the bedrooms of a plan that prints no numbers."""
    groups = {}
    for room in rooms:
        groups.setdefault(room.name.casefold(), []).append(room)
    result = []
    for group in groups.values():
        if len(group) == 1:
            result.extend(group)
            continue
        for number, room in enumerate(sorted(group, key=lambda row: _spot(row.polygon)), start=1):
            result.append(room._replace(name=f"{room.name} ({number})"))
    return result


def page_walls(objects, wall_style_ids, viewport, mm_per_px):
    """(walls, segments) for trace_page: the chosen wall pens plus walls found by their shape (two parallel faces a
    wall's thickness apart), always. _p0_walls_areas adds the paired walls only when the pens enclose fewer areas than
    the plan has names; on the Turramurra ground floor they enclose 15 areas for 15 names, but the main rooms (Media,
    Entry, Study, Living, Dining, Sitting) sat 3-7 m from any of them; with paired walls 12 of 15 names are placed
    (Gate 1, 2026-12-01). segments are the drawn straight lines an open-plan cut may follow, as _split_open_plan_areas
    gathers them."""
    from shapely.ops import unary_union
    pens = room_outline.wall_geometry(objects, wall_style_ids or [], viewport, mm_per_px=mm_per_px)
    paired = room_outline.paired_wall_geometry(objects, viewport, mm_per_px)
    parts = [geometry for geometry in (pens, paired) if geometry is not None and not geometry.is_empty]
    walls = unary_union(parts) if parts else None
    segments = room_outline._straight_segments(objects, mm_per_px, room_outline.PAIRED_WALL_MIN_RUN_MM,
                                               room_outline.hatch_styles(objects))
    if walls is not None:
        segments += [tuple(line.coords) for line in room_outline.wall_face_segments(walls, mm_per_px)]
    return walls, segments


def trace_page(walls, viewport, mm_per_px, labels, segments):
    """The page's rooms from its walls and printed room names.

    walls: the wall geometry in page-image pixels (room_outline.wall_geometry, plus paired walls); viewport: the plan's
    (x0, y0, x1, y1) in the same pixels; labels: [(room name, (x, y))] as _p0_label_points gives them; segments: the
    drawn lines an open-plan cut may follow (room_outline.split_open_plan). Returns a PageResult; the same input
    always gives the same result, in the same order."""
    labels = [(str(name), tuple(point)) for name, point in labels or [] if str(name).strip()]
    if walls is None or walls.is_empty:
        return PageResult([], [], [], sorted(name for name, _point in labels))
    areas = room_outline.enclosed_rooms(walls, viewport, mm_per_px)
    found = len(areas)
    areas += room_outline.unenclosed_named_floor(walls, areas, labels, viewport, mm_per_px)
    owned, unplaced = _owners(areas, labels, mm_per_px)
    rooms, unnamed, ambiguous = [], [], []
    for index, area in enumerate(areas):
        names = room_outline.labels_in_area(area, owned.get(index, []), mm_per_px)
        if not names:
            unnamed.append(area)
        elif len(names) == 1:
            rooms.append(PageRoom(names[0][0], area, "label" if index < found else "open_floor"))
        else:
            pieces = room_outline.split_open_plan(area, sorted(names), segments, mm_per_px)
            named = {name for name, _piece in pieces if name}
            if len(pieces) < 2 or named != {name for name, _point in names}:
                # Names too close to cut between, or a name the cuts left without floor: the area isn't guessed.
                ambiguous.append((sorted(name for name, _point in names), area))
                continue
            for name, piece in pieces:
                (rooms.append(PageRoom(name, piece, "split")) if name else unnamed.append(piece))
    rooms = sorted(_numbered(rooms), key=lambda room: (room.name, _spot(room.polygon)))
    return PageResult(rooms, sorted(unnamed, key=_spot), sorted(ambiguous, key=lambda row: _spot(row[1])), sorted(unplaced))
