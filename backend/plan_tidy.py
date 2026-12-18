"""Display-only tidy of one floor's traced room shapes (first-run plan, Phase 5, Task 5.1).

Traced outlines wobble: walls a degree or two off square, small gaps between rooms that share a wall, 100 mm steps
where one straight wall was traced in two pieces. This tidies the points the plan draws. Stored traces, areas and the
load never see it.

Points are moved, never added or removed: windows are drawn on an outline by edge number (`edge_index`), so every
edge has to keep its number. A step that is straightened leaves a zero-length edge behind.
"""
import math

ALIGN_DEG = 4.0          # an edge within this of a main direction is turned onto it
CORNER_MM = 200.0        # corners of neighbouring rooms closer than this become one corner
GAP_MM = 300.0           # parallel neighbouring walls closer than this meet on the gap's centre line
STEP_MM = 150.0          # a step or spike shorter than this is taken out
MAX_AREA_CHANGE = 0.03   # a room whose tidied area differs more than this keeps its traced shape

_H, _V, _S = "h", "v", "s"


def tidy_floor(rooms, mm_per_px):
    """[{"id", "points": [[x, y], ...], "window_edges": {edge numbers}}] in image pixels -> the same ids, in order,
    with tidied points."""
    try:
        mm_per_px = float(mm_per_px)
    except (TypeError, ValueError):
        return rooms
    shapes = [[[float(x), float(y)] for x, y in row.get("points") or []] for row in rooms]
    if not math.isfinite(mm_per_px) or mm_per_px <= 0 or not any(len(points) >= 3 for points in shapes):
        return rooms
    # A trace that ends on a copy of its first point is tidied without the copy, which is put back afterwards.
    closed = [len(points) >= 4 and points[-1] == points[0] for points in shapes]
    open_shapes = [points[:-1] if shut else points for points, shut in zip(shapes, closed)]
    theta = _main_direction(open_shapes)
    # A room whose shared-wall tidy changes it too much falls back to its own straightened shape, then to its trace.
    # Edges that hold a window keep their length: a step taken out there would draw the window at zero length.
    keep = [{edge for edge in row.get("window_edges") or () if isinstance(edge, int)} for row in rooms]
    shared = _tidy(open_shapes, theta, mm_per_px, keep, with_neighbours=True)
    alone = _tidy(open_shapes, theta, mm_per_px, keep, with_neighbours=False)
    out = []
    for row, original, shut, kept_edges, *choices in zip(rooms, shapes, closed, keep, shared, alone):
        tidied = original
        if len(original) >= 3:
            for points in choices:
                candidate = [_rotate(point, theta) for point in points]
                if shut:
                    candidate.append(list(candidate[0]))
                if _acceptable(original, candidate, kept_edges):
                    tidied = candidate
                    break
        out.append({**row, "points": tidied})
    return out


def _tidy(shapes, theta, mm_per_px, keep, with_neighbours):
    """Every room's points turned onto the floor's main directions and tidied, still in that turned frame."""
    turned = [[_rotate(point, -theta) for point in points] for points in shapes]
    px = lambda mm: mm / mm_per_px
    kinds = [_edge_kinds(points) if len(points) >= 3 else [] for points in turned]
    locked = [[[False, False] for _ in points] for points in turned]
    for points, kind, lock in zip(turned, kinds, locked):
        _straighten(points, kind, lock)
    if with_neighbours:
        _close_gaps(turned, kinds, px(GAP_MM))
        _share_corners(turned, locked, px(CORNER_MM))
    for points, kind, kept in zip(turned, kinds, keep):
        _take_out_steps(points, kind, px(STEP_MM), kept)
    return turned


def _rotate(point, angle):
    c, s = math.cos(angle), math.sin(angle)
    return [point[0] * c - point[1] * s, point[0] * s + point[1] * c]


def _edges(points):
    return [(i, (i + 1) % len(points)) for i in range(len(points))]


def _main_direction(shapes):
    """The floor's main direction (radians, 0 to 90 degrees): the length-weighted 1-degree histogram's peak, refined to
    the weighted median of the edges near it. The second main direction is square to it."""
    angles = []
    for points in shapes:
        if len(points) < 3:
            continue
        for i, j in _edges(points):
            dx, dy = points[j][0] - points[i][0], points[j][1] - points[i][1]
            length = math.hypot(dx, dy)
            if length > 0:
                angles.append((math.degrees(math.atan2(dy, dx)) % 90.0, length))
    if not angles:
        return 0.0
    bins = [0.0] * 90
    for angle, length in angles:
        bins[int(angle) % 90] += length
    peak = max(range(90), key=lambda b: bins[b]) + 0.5
    near = sorted(((angle - peak + 45.0) % 90.0 - 45.0, length) for angle, length in angles)
    near = [(offset, length) for offset, length in near if abs(offset) <= 1.5]
    half, total = sum(length for _, length in near) / 2, 0.0
    for offset, length in near:
        total += length
        if total >= half:
            return math.radians((peak + offset) % 90.0)
    return math.radians(peak)


def _edge_kinds(points):
    kinds = []
    for i, j in _edges(points):
        dx, dy = points[j][0] - points[i][0], points[j][1] - points[i][1]
        if dx == 0 and dy == 0:
            kinds.append(_S)
            continue
        angle = abs(math.degrees(math.atan2(dy, dx))) % 180.0
        off_h = min(angle, 180.0 - angle)
        kinds.append(_H if off_h <= ALIGN_DEG else _V if abs(90.0 - angle) <= ALIGN_DEG else _S)
    return kinds


def _runs(kinds, wanted):
    """Runs of consecutive edges of one kind, cyclic: lists of edge numbers."""
    n = len(kinds)
    if n == 0 or all(kind == wanted for kind in kinds):
        return [list(range(n))] if n and kinds[0] == wanted else []
    start = next(i for i in range(n) if kinds[i] != wanted)
    runs, current = [], []
    for step in range(1, n + 1):
        edge = (start + step) % n
        if kinds[edge] == wanted:
            current.append(edge)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def _run_vertices(points, run):
    return sorted({vertex for edge in run for vertex in (edge, (edge + 1) % len(points))})


def _straighten(points, kinds, locked):
    """Turn each nearly-square run of edges onto its main direction, on the run's length-weighted mean line."""
    for kind, axis in ((_H, 1), (_V, 0)):
        for run in _runs(kinds, kind):
            weight = total = 0.0
            for edge in run:
                a, b = points[edge], points[(edge + 1) % len(points)]
                length = math.hypot(b[0] - a[0], b[1] - a[1])
                total += length * (a[axis] + b[axis]) / 2
                weight += length
            if weight <= 0:
                continue
            value = total / weight
            for vertex in _run_vertices(points, run):
                points[vertex][axis] = value
                locked[vertex][axis] = True


def _lines(shapes, kinds, kind, axis):
    """Every straightened wall of one direction: (value, low, high, room, vertices)."""
    other = 1 - axis
    lines = []
    for room, (points, room_kinds) in enumerate(zip(shapes, kinds)):
        for run in _runs(room_kinds, kind):
            vertices = _run_vertices(points, run)
            along = [points[vertex][other] for vertex in vertices]
            lines.append((points[vertices[0]][axis], min(along), max(along), room, vertices))
    return lines


def _close_gaps(shapes, kinds, gap):
    """Parallel walls of different rooms, overlapping along their length and closer than a wall's thickness, meet on
    the gap's centre line. A group that would join two walls of one room, or span more than a gap, is left alone."""
    for kind, axis in ((_H, 1), (_V, 0)):
        lines = _lines(shapes, kinds, kind, axis)
        parent = list(range(len(lines)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i, a in enumerate(lines):
            for j in range(i + 1, len(lines)):
                b = lines[j]
                if a[3] != b[3] and abs(a[0] - b[0]) <= gap and min(a[2], b[2]) - max(a[1], b[1]) > 0:
                    parent[find(i)] = find(j)
        groups = {}
        for i in range(len(lines)):
            groups.setdefault(find(i), []).append(lines[i])
        for group in groups.values():
            rooms = [line[3] for line in group]
            values = [line[0] for line in group]
            if len(group) < 2 or len(set(rooms)) < len(rooms) or max(values) - min(values) > gap:
                continue
            centre = (max(values) + min(values)) / 2
            for _, _, _, room, vertices in group:
                for vertex in vertices:
                    shapes[room][vertex][axis] = centre


def _share_corners(shapes, locked, reach):
    """Corners of different rooms closer than `reach` become one: a coordinate a straight wall fixes stays; a free one
    moves to the fixed value nearby, or to the group's mean."""
    corners = [(room, vertex) for room, points in enumerate(shapes) for vertex in range(len(points))
               if len(points) >= 3]
    parent = list(range(len(corners)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (room_a, vertex_a) in enumerate(corners):
        a = shapes[room_a][vertex_a]
        for j in range(i + 1, len(corners)):
            room_b, vertex_b = corners[j]
            b = shapes[room_b][vertex_b]
            if room_a != room_b and math.hypot(a[0] - b[0], a[1] - b[1]) <= reach:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(corners)):
        groups.setdefault(find(i), []).append(corners[i])
    for group in groups.values():
        rooms = [room for room, _ in group]
        if len(group) < 2 or len(set(rooms)) < len(rooms):
            continue
        for axis in (0, 1):
            values = [shapes[room][vertex][axis] for room, vertex in group]
            if max(values) - min(values) > reach:
                continue
            fixed = [shapes[room][vertex][axis] for room, vertex in group if locked[room][vertex][axis]]
            target = sum(fixed) / len(fixed) if fixed else sum(values) / len(values)
            for room, vertex in group:
                if not locked[room][vertex][axis]:
                    shapes[room][vertex][axis] = target


def _take_out_steps(points, kinds, short, keep=frozenset()):
    """A short edge between two parallel runs going the same way is a step in one straight wall: the shorter run moves
    onto the longer one's line. A short spike (two short edges meeting at a sharp point) is pulled back to its base.
    Points stay; the step's edge becomes zero length."""
    n = len(points)
    if n < 4:
        return
    length = lambda edge: math.hypot(points[(edge + 1) % n][0] - points[edge][0],
                                     points[(edge + 1) % n][1] - points[edge][1])
    for kind, axis in ((_H, 1), (_V, 0)):
        runs = _runs(kinds, kind)
        run_of = {edge: index for index, run in enumerate(runs) for edge in run}
        for edge in range(n):
            if length(edge) == 0 or length(edge) > short or kinds[edge] == kind or edge in keep:
                continue
            before, after = (edge - 1) % n, (edge + 1) % n
            if before not in run_of or after not in run_of or run_of[before] == run_of[after]:
                continue
            other = 1 - axis
            way_before = points[(before + 1) % n][other] - points[before][other]
            way_after = points[(after + 1) % n][other] - points[after][other]
            if way_before * way_after <= 0:
                continue
            first, second = runs[run_of[before]], runs[run_of[after]]
            longer, move = (first, second) if sum(map(length, first)) >= sum(map(length, second)) else (second, first)
            value = points[_run_vertices(points, longer)[0]][axis]
            moved = _run_vertices(points, move)
            # Moving the run changes the length of every edge it joins: never one that holds a window.
            touched = {e for vertex in moved for e in ((vertex - 1) % n, vertex)} - set(move)
            if touched & keep:
                continue
            for vertex in moved:
                points[vertex][axis] = value
    for vertex in range(n):
        before, after = (vertex - 1) % n, vertex
        if before in keep or after in keep:
            continue
        if 0 < length(before) <= short and 0 < length(after) <= short:
            a, p, b = points[(vertex - 1) % n], points[vertex], points[(vertex + 1) % n]
            u, v = (a[0] - p[0], a[1] - p[1]), (b[0] - p[0], b[1] - p[1])
            cos = (u[0] * v[0] + u[1] * v[1]) / (math.hypot(*u) * math.hypot(*v))
            if cos > math.cos(math.radians(45)):
                points[vertex] = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]


def _signed_area(points):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1])) / 2


def _acceptable(original, tidied, window_edges=()):
    before, after = abs(_signed_area(original)), abs(_signed_area(tidied))
    if before <= 0 or abs(after - before) / before > MAX_AREA_CHANGE:
        return False
    # A window's edge keeps at least half its length, whichever step moved it.
    edge = lambda points, i: math.dist(points[i], points[(i + 1) % len(points)])
    if any(0 <= i < len(original) and edge(tidied, i) < edge(original, i) / 2 for i in window_edges):
        return False
    from shapely.geometry import Polygon
    # A tidy that makes a valid outline cross itself is undone.
    return Polygon(tidied).is_valid or not Polygon(original).is_valid
