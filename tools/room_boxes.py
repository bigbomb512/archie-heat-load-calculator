"""Simpler room shapes for the load-only check (first-run plan, Phase 7): what a "load only" trace would give."""

from shapely import affinity
from shapely.geometry import Polygon


def _polygon(points):
    if len(points) < 3:
        return None
    polygon = Polygon(points)
    if not polygon.is_valid:
        polygon = polygon.buffer(0)
    return polygon if polygon.area > 0 else None


def _ring(polygon, like):
    """The box's corners; closed (first corner repeated) when the trace it replaces was, as saved traces are."""
    corners = [[float(x), float(y)] for x, y in list(polygon.exterior.coords)[:-1]]
    return corners + [corners[0]] if len(like) > 1 and list(like[0]) == list(like[-1]) else corners


def squared_box(points):
    """The room's smallest enclosing rectangle (so it follows the room's own walls), shrunk about its centre to the
    room's area. Unchanged when the points don't make an area."""
    polygon = _polygon(points)
    if polygon is None:
        return points
    rectangle = polygon.minimum_rotated_rectangle
    factor = (polygon.area / rectangle.area) ** 0.5
    return _ring(affinity.scale(rectangle, factor, factor, origin=rectangle.centroid), points)


def rough_box(points):
    """The room's plain bounding box, as a rough trace would give. Unchanged when the points don't make an area."""
    polygon = _polygon(points)
    if polygon is None:
        return points
    x1, y1, x2, y2 = polygon.bounds
    return _ring(Polygon([(x1, y1), (x2, y1), (x2, y2), (x1, y2)]), points)
