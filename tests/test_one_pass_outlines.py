"""One pass over a vector plan page: enclosed areas named by the room names printed inside them (plan
docs/superpowers/plans/2026-11-30-one-pass-room-outlines.md, Task 1)."""

import unittest

from shapely import to_wkb

from ai import one_pass_outlines as op
from ai import room_outline as ro
from tests.test_room_outline import MM_PER_PX, VIEWPORT, WALL, filled, two_room_plan
from tests.test_room_outline import line as ro_line


def walls_of(objects):
    return ro.wall_geometry(objects, [ro.style_id(WALL)], VIEWPORT)


def open_plan():
    """One 9.7 m x 5.7 m area (inside faces): the two-room plan without its partition."""
    return [item for index, item in enumerate(two_room_plan()) if index not in (4, 5)]


def trace(objects, labels):
    return op.trace_page(walls_of(objects), VIEWPORT, MM_PER_PX, labels, [])


class OnePassTraceTests(unittest.TestCase):
    def test_one_label_per_area_names_each_room(self):
        result = trace(two_room_plan(), [("BED 1", (350, 400)), ("BATH", (850, 400))])
        self.assertEqual([(room.name, room.source) for room in result.rooms], [("BATH", "label"), ("BED 1", "label")])
        self.assertEqual((result.unnamed, result.ambiguous, result.unplaced), ([], [], []))
        bed = next(room for room in result.rooms if room.name == "BED 1")
        self.assertAlmostEqual(ro.area_m2(bed.polygon, MM_PER_PX), 28.5, delta=0.5)

    def test_an_area_without_a_label_is_unnamed(self):
        result = trace(two_room_plan(), [("BED 1", (350, 400))])
        self.assertEqual([room.name for room in result.rooms], ["BED 1"])
        self.assertEqual(len(result.unnamed), 1)
        self.assertAlmostEqual(ro.area_m2(result.unnamed[0], MM_PER_PX), 25.9, delta=0.5)

    def test_two_names_in_one_area_are_split(self):
        objects = open_plan()
        whole = ro.enclosed_rooms(walls_of(objects), VIEWPORT, MM_PER_PX)[0]
        result = trace(objects, [("LIVING", (250, 400)), ("DINING", (900, 400))])
        self.assertEqual([(room.name, room.source) for room in result.rooms], [("DINING", "split"), ("LIVING", "split")])
        self.assertAlmostEqual(sum(room.polygon.area for room in result.rooms), whole.area, delta=whole.area * 0.01)
        self.assertEqual((result.unnamed, result.ambiguous), ([], []))

    def test_names_too_close_to_split_are_ambiguous(self):
        result = trace(open_plan(), [("LIVING", (500, 400)), ("DINING", (530, 400))])
        self.assertEqual(result.rooms, [])
        self.assertEqual([names for names, _polygon in result.ambiguous], [["DINING", "LIVING"]])

    def test_a_repeated_name_is_numbered(self):
        objects = two_room_plan()
        # A wall across the left room makes three areas; "BED" is printed in the two left ones.
        objects.append(filled([(115, 300), (615, 300), (615, 315), (115, 315)]))
        result = trace(objects, [("BED", (350, 500)), ("BED", (350, 200)), ("BATH", (850, 400))])
        self.assertEqual([room.name for room in result.rooms], ["BATH", "BED (1)", "BED (2)"])
        top = next(room for room in result.rooms if room.name == "BED (1)")
        self.assertLess(top.polygon.centroid.y, 300)

    def test_a_label_outside_every_area_reaches_the_nearest_or_is_unplaced(self):
        # 250 mm from the left room's inside face, outside its wall: within reach. Far outside the plan: unplaced.
        result = trace(two_room_plan(), [("BALCONY", (350, 90)), ("GARDEN", (1300, 900))])
        self.assertEqual([room.name for room in result.rooms], ["BALCONY"])
        self.assertEqual(result.unplaced, ["GARDEN"])

    def test_the_same_input_gives_the_same_result(self):
        labels = [("LIVING", (250, 400)), ("DINING", (900, 400))]
        first, second = trace(open_plan(), labels), trace(open_plan(), list(reversed(labels)))
        self.assertEqual([(room.name, to_wkb(room.polygon)) for room in first.rooms],
                         [(room.name, to_wkb(room.polygon)) for room in second.rooms])

    def test_walls_drawn_as_two_lines_in_an_unchosen_pen_still_enclose_the_room(self):
        double = (0.3, 0.0, None)
        outer = [(100, 100), (600, 100), (600, 500), (100, 500)]
        inner = [(115, 115), (585, 115), (585, 485), (115, 485)]
        objects = [ro_line(a, b, double) for ring in (outer, inner) for a, b in zip(ring, ring[1:] + ring[:1])]
        walls, segments = op.page_walls(objects, [], VIEWPORT, MM_PER_PX)
        result = op.trace_page(walls, VIEWPORT, MM_PER_PX, [("STUDY", (350, 300))], segments)
        self.assertEqual([room.name for room in result.rooms], ["STUDY"])
        self.assertAlmostEqual(ro.area_m2(result.rooms[0].polygon, MM_PER_PX), 17.4, delta=1.0)

    def test_no_walls_means_nothing_traced(self):
        result = op.trace_page(None, VIEWPORT, MM_PER_PX, [("BED 1", (350, 400))], [])
        self.assertEqual((result.rooms, result.unnamed, result.ambiguous, result.unplaced), ([], [], [], ["BED 1"]))


if __name__ == "__main__":
    unittest.main()
