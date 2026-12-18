"""Display-only tidy of traced room shapes (first-run plan, Phase 5, Task 5.1).

Scale in every case: 10 mm per image pixel.
"""
import math
import unittest

from backend import plan_tidy

MM = 10.0


def room(room_id, points):
    return {"id": room_id, "points": [list(map(float, point)) for point in points]}


def by_id(rooms):
    return {row["id"]: row["points"] for row in rooms}


def edges(points):
    return [(points[i], points[(i + 1) % len(points)]) for i in range(len(points))]


def area(points):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in edges(points))) / 2


def close(a, b, tol=1e-6):
    return abs(a - b) <= tol


class PlanTidyTests(unittest.TestCase):
    def test_nearly_square_room_becomes_square(self):
        # 4 m x 3 m with one corner 80 mm off.
        out = by_id(plan_tidy.tidy_floor([room("r", [(0, 0), (400, 0), (408, 300), (0, 300)])], MM))["r"]
        self.assertEqual(len(out), 4)
        for a, b in edges(out):
            self.assertTrue(close(a[0], b[0]) or close(a[1], b[1]), f"edge {a}->{b} is not square")

    def test_neighbours_share_an_edge(self):
        # A 120 mm gap between two rooms closes on its centre line.
        out = by_id(plan_tidy.tidy_floor([room("a", [(0, 0), (400, 0), (400, 300), (0, 300)]),
                                          room("b", [(412, 0), (800, 0), (800, 300), (412, 300)])], MM))
        self.assertTrue(close(out["a"][1][0], 406) and close(out["a"][2][0], 406), out["a"])
        self.assertTrue(close(out["b"][0][0], 406) and close(out["b"][3][0], 406), out["b"])

    def test_real_slanted_wall_stays(self):
        # The left wall runs 30 degrees off vertical; it is a real wall, not a tracing wobble.
        slanted = (173.2, 300)
        out = by_id(plan_tidy.tidy_floor([room("r", [(0, 0), (400, 0), (400, 300), slanted])], MM))["r"]
        self.assertTrue(close(out[0][0], 0) and close(out[0][1], 0), out)
        self.assertTrue(close(out[3][0], slanted[0]) and close(out[3][1], slanted[1]), out)

    def test_zigzag_between_rooms_is_removed(self):
        # The Stair/Entry case: a 100 mm step in a wall that should be straight.
        out = by_id(plan_tidy.tidy_floor([room("r", [(0, 0), (400, 0), (400, 300), (300, 300), (300, 310), (0, 310)])],
                                         MM))["r"]
        self.assertEqual(len(out), 6, "points are moved, never removed: windows are placed by edge number")
        self.assertTrue(all(close(point[1], 310) for point in out[2:]), out)

    def test_a_step_that_holds_a_window_is_kept(self):
        # Turramurra W17 sits on a 129 mm edge: taking the step out would draw the window at zero length.
        step = [(0, 0), (400, 0), (400, 300), (300, 300), (300, 310), (0, 310)]
        out = by_id(plan_tidy.tidy_floor([{**room("r", step), "window_edges": {3}}], MM))["r"]
        self.assertTrue(close(out[3][1], 300) and close(out[4][1], 310), out)

    def test_a_window_edge_stays_kept_after_another_step_is_taken_out(self):
        # Codex, 18 Dec 2026: the first step taken out forgot which edges hold windows.
        points = [(0, 0), (1000, 0), (1000, 300), (800, 300), (800, 310), (500, 310), (500, 300), (0, 300), (0, 0)]
        out = by_id(plan_tidy.tidy_floor([{**room("r", points), "window_edges": {5}}], MM))["r"]
        self.assertNotEqual(out[5], out[6], "the window's edge keeps its length")

    def test_moving_a_wall_never_collapses_a_window_edge_beside_it(self):
        # Codex re-check, 18 Dec 2026: taking out the unprotected step at edge 3 moved the run that ends at the window's
        # edge 5, collapsing it.
        points = [(0, 0), (1500, 0), (1500, 300), (1000, 300), (1000, 310), (800, 310), (800, 300), (0, 300)]
        out = by_id(plan_tidy.tidy_floor([{**room("r", points), "window_edges": {5}}], MM))["r"]
        self.assertGreater(math.dist(out[5], out[6]), 5, out)

    def test_large_area_change_keeps_original(self):
        # Closing a 140 mm gap would grow the 1 m x 1 m cupboard by 7%: it keeps its traced shape.
        cupboard = [(0, 0), (100, 0), (100, 100), (0, 100)]
        out = by_id(plan_tidy.tidy_floor([room("c", cupboard), room("big", [(114, 0), (900, 0), (900, 100), (114, 100)])],
                                         MM))
        self.assertEqual(out["c"], [list(map(float, point)) for point in cupboard])

    def test_room_too_small_to_meet_its_neighbour_is_still_squared(self):
        # The cupboard can't grow to the gap's centre line (7%), but its own 30 mm wobble is still taken out.
        out = by_id(plan_tidy.tidy_floor([room("c", [(0, 0), (100, 0), (103, 100), (0, 100)]),
                                          room("big", [(114, 0), (900, 0), (900, 100), (114, 100)])], MM))
        for a, b in edges(out["c"]):
            self.assertTrue(close(a[0], b[0]) or close(a[1], b[1]), f"edge {a}->{b} is not square")
        self.assertLess(out["c"][1][0], 105, "the cupboard's wall stays on its own line")

    def test_points_are_never_dropped_and_ids_kept(self):
        rooms = [room("a", [(0, 0), (400, 0), (401, 150), (400, 300), (0, 300)]),
                 room("b", [(410, 0), (800, 2), (800, 300), (410, 300)])]
        out = plan_tidy.tidy_floor(rooms, MM)
        self.assertEqual([row["id"] for row in out], ["a", "b"])
        self.assertEqual([len(row["points"]) for row in out], [5, 4])

    def test_rotated_plan_tidies_along_its_own_directions(self):
        # A plan drawn 20 degrees off the page axes: its walls stay on its own directions.
        turn = math.radians(20)
        spin = lambda x, y: (x * math.cos(turn) - y * math.sin(turn), x * math.sin(turn) + y * math.cos(turn))
        out = by_id(plan_tidy.tidy_floor([room("r", [spin(0, 0), spin(400, 0), spin(408, 300), spin(0, 300)])], MM))["r"]
        for a, b in edges(out):
            angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) - 20
            self.assertLess(abs(math.sin(math.radians(2 * angle))), 1e-6, f"edge {a}->{b} is off the plan's directions")
        self.assertLess(abs(area(out) - 120000) / 120000, 0.03)

    def test_outline_that_repeats_its_first_point_stays_closed(self):
        # Many saved traces end on a copy of their first point; the copy moves with it.
        out = by_id(plan_tidy.tidy_floor([room("r", [(0, 0), (400, 2), (408, 300), (0, 300), (0, 0)])], MM))["r"]
        self.assertEqual(len(out), 5)
        self.assertEqual(out[-1], out[0])
        for a, b in edges(out[:-1]):
            self.assertTrue(close(a[0], b[0]) or close(a[1], b[1]), f"edge {a}->{b} is not square")

    def test_unknown_scale_changes_nothing(self):
        rooms = [room("r", [(0, 0), (400, 0), (408, 300), (0, 300)])]
        self.assertEqual(plan_tidy.tidy_floor(rooms, 0), rooms)


if __name__ == "__main__":
    unittest.main()
