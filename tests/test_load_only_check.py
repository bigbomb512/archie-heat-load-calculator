import unittest
from pathlib import Path

from shapely.geometry import Polygon

from ai.reviewer_room_geometry import oriented_edge_cardinal
from tools import load_only_check
from tools.load_only_check import compare, simplify_rooms

L_SHAPE = [[0, 0], [20, 0], [20, 10], [10, 10], [10, 20], [0, 20]]


def record(label, points, edges=None, **extra):
    return {"trace_id": f"t-{label}", "room_label": label, "points_image_px": points, "calibration": {"x": 1},
            "edges": edges if edges is not None else [{"index": i, "boundary": "unknown"} for i in range(len(points))],
            **extra}


class SimplifyRoomsTests(unittest.TestCase):
    def test_cooled_rooms_are_squared_and_others_rough(self):
        rows, counts = simplify_rooms([record("BED 1", L_SHAPE), record("Garage", L_SHAPE)], {"bed 1"})
        self.assertAlmostEqual(Polygon(rows[0]["points_image_px"]).area, 300, places=4)
        self.assertAlmostEqual(Polygon(rows[1]["points_image_px"]).area, 400, places=4)
        self.assertEqual(counts, {"squared": 1, "rough": 1, "unchanged": 0, "overlapping": 0})   # overlapped as traced already
        self.assertEqual(rows[0]["calibration"], {"x": 1})
        self.assertEqual(rows[0]["trace_id"], "t-BED 1")

    def test_an_outside_wall_stays_outside(self):
        square = [[0, 0], [10, 0], [10, 10], [0, 10]]
        edges = [{"index": 0, "boundary": "external"}, {"index": 1, "boundary": "internal"},
                 {"index": 2, "boundary": "internal"}, {"index": 3, "boundary": "internal"}]
        rows, _ = simplify_rooms([record("Bed", square, edges)], set())
        new = rows[0]["points_image_px"]
        for i, edge in enumerate(rows[0]["edges"]):
            (x1, y1), (x2, y2) = new[i], new[(i + 1) % len(new)]
            bottom = abs(y1) < 1e-6 and abs(y2) < 1e-6
            self.assertEqual(edge["boundary"], "external" if bottom else "internal")
            self.assertEqual(edge["index"], i)

    def test_a_closed_trace_keeps_one_edge_per_side(self):
        square = [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]
        edges = [{"index": 0, "boundary": "external"}] + [{"index": i, "boundary": "internal"} for i in (1, 2, 3)]
        rows, _ = simplify_rooms([record("Bed", square, edges)], {"bed"})
        self.assertEqual(len(rows[0]["points_image_px"]), 5)
        self.assertEqual([edge["boundary"] for edge in rows[0]["edges"]].count("external"), 1)
        self.assertEqual(len(rows[0]["edges"]), 4)
        self.assertEqual(rows[0]["snapped_line_ids"], [None] * 5)   # one per vertex, as the app requires

    def test_who_decided_each_wall_moves_with_it(self):
        # A hexagon's six edges become four; edge_sources must name only the new, classified edges.
        hexagon = [[0, 0], [10, 0], [20, 0], [20, 10], [10, 10], [0, 10]]
        edges = [{"index": i, "boundary": b} for i, b in
                 enumerate(["external", "external", "internal", "unknown", "unknown", "internal"])]
        rows, _ = simplify_rooms([record("Bed", hexagon, edges, edge_sources={"0": "reviewer", "1": "ai_determined",
                                                                               "2": "ai_determined", "5": "reviewer"})], set())
        row = rows[0]
        boundaries = {edge["index"]: edge["boundary"] for edge in row["edges"]}
        self.assertTrue(row["edge_sources"])
        for key in row["edge_sources"]:
            self.assertNotEqual(boundaries[int(key)], "unknown")
        self.assertEqual(set(row["edge_sources"]), {str(i) for i, b in boundaries.items() if b != "unknown"})

    def test_a_window_stays_on_its_wall(self):
        # The L's edge 4 (y = 20, the top of its upright) becomes the box's top: edge 2 of 4.
        rows, _ = simplify_rooms([record("Shop", L_SHAPE, openings=[{"opening_id": "w1", "edge_index": 4, "width_m": 1.0}])],
                                 set())
        row = rows[0]
        index = row["openings"][0]["edge_index"]
        points = row["points_image_px"]
        (_, y1), (_, y2) = points[index], points[(index + 1) % len(points)]
        self.assertAlmostEqual(y1, 20)
        self.assertAlmostEqual(y2, 20)
        self.assertEqual(row["openings"][0]["width_m"], 1.0)

    def test_cooled_rooms_are_matched_by_id(self):
        rows, counts = simplify_rooms([record("Living", L_SHAPE, room_id="room-use:ground:living")],
                                      {"room-use:ground:living"})
        self.assertEqual(counts["squared"], 1)

    def test_boxes_that_cover_a_neighbour_are_counted(self):
        # A squared L covers part of the room in its notch.
        notch = [[10, 10], [20, 10], [20, 20], [10, 20]]
        _, counts = simplify_rooms([record("Shop", L_SHAPE, page=1), record("Bar", notch, page=1)], {"shop", "bar"})
        self.assertEqual(counts["overlapping"], 2)
        _, counts = simplify_rooms([record("Shop", L_SHAPE, page=1), record("Bar", notch, page=2)], {"shop", "bar"})
        self.assertEqual(counts["overlapping"], 0)

    def test_other_rooms_can_be_kept_as_traced(self):
        rows, counts = simplify_rooms([record("BED 1", L_SHAPE), record("Garage", L_SHAPE)], {"bed 1"}, others="keep")
        self.assertEqual(rows[1]["points_image_px"], L_SHAPE)
        self.assertEqual((counts["squared"], counts["rough"], counts["unchanged"]), (1, 0, 1))

    def test_an_overlap_already_traced_is_not_counted(self):
        # A WIR traced inside its bedroom overlaps before and after; only overlaps the boxes make count.
        bed = [[0, 0], [40, 0], [40, 40], [0, 40]]
        wir = [[0, 0], [10, 0], [10, 10], [0, 10]]
        _, counts = simplify_rooms([record("Bed", bed, page=1), record("Wir", wir, page=1)], {"bed", "wir"})
        self.assertEqual(counts["overlapping"], 0)

    def test_a_window_keeps_facing_the_same_way(self):
        # Codex: a window on the L's recessed wall (edge 2, facing out of the notch) moved to the opposite-facing wall.
        closed = [[0, 0], [200, 0], [200, 40], [40, 40], [40, 200], [0, 200], [0, 0]]
        row = record("Shop", closed, [{"index": i, "boundary": "external"} for i in range(6)],
                     openings=[{"opening_id": "w", "edge_index": 2, "width_m": 1.0}])
        before = oriented_edge_cardinal(closed, 2, 0)[1]
        new = simplify_rooms([row], {"shop"})[0][0]
        after = oriented_edge_cardinal(new["points_image_px"], new["openings"][0]["edge_index"], 0)[1]
        self.assertLess(min(abs(after - before), 360 - abs(after - before)), 45)

    def test_a_wall_split_in_two_keeps_its_class(self):
        # Codex: a bottom wall traced as two pieces lost "external" to the opposite wall by midpoint distance.
        closed = [[0, 0], [500, 0], [1000, 0], [1000, 100], [0, 100], [0, 0]]
        edges = [{"index": 0, "boundary": "external"}, {"index": 1, "boundary": "external"}] + \
            [{"index": i, "boundary": "internal"} for i in (2, 3, 4)]
        new = simplify_rooms([record("Bed", closed, edges)], {"bed"})[0][0]
        points = new["points_image_px"]
        for edge in new["edges"]:
            (_, y1), (_, y2) = points[edge["index"]], points[edge["index"] + 1]
            bottom = abs(y1) < 1e-6 and abs(y2) < 1e-6
            self.assertEqual(edge["boundary"], "external" if bottom else "internal", edge)

    def test_edges_without_glazing_follow_their_wall(self):
        closed = [[0, 0], [200, 0], [200, 40], [40, 40], [40, 200], [0, 200], [0, 0]]
        row = record("Shop", closed, [{"index": i, "boundary": "external"} for i in range(6)], openings_none_edges=[4, 5])
        new = simplify_rooms([row], {"shop"})[0][0]
        self.assertTrue(all(0 <= index < 4 for index in new["openings_none_edges"]))
        self.assertEqual(len(new["openings_none_edges"]), len(set(new["openings_none_edges"])))

    def test_a_round_about_output_path_is_refused(self):
        with self.assertRaises(ValueError):
            load_only_check.check("job", Path("/tmp/../tmp/nowhere-output"))

    def test_the_load_only_run_cools_the_same_rooms(self):
        self.assertEqual(load_only_check.baseline_choices([{"key": "a", "include": True}, {"key": "b", "include": False},
                                                           {"label": "no key", "include": True}]),
                         {"a": True, "b": False})

    def test_a_window_beats_a_no_glazing_mark_on_the_same_wall(self):
        closed = [[0, 0], [500, 0], [1000, 0], [1000, 100], [0, 100], [0, 0]]
        row = record("Bed", closed, [{"index": i, "boundary": "external"} for i in range(5)], openings_none_edges=[0],
                     openings=[{"opening_id": "w", "edge_index": 1, "width_m": 1.0}])
        new = simplify_rooms([row], {"bed"})[0][0]
        self.assertNotIn(new["openings"][0]["edge_index"], new["openings_none_edges"])

    def test_the_json_file_may_not_go_into_saved_jobs(self):
        with self.assertRaises(SystemExit):
            load_only_check.main(["--output", "/tmp/out", "--json", "/tmp/out/web_review/JOB/reviewer_room_geometry.json"])

    def test_a_room_the_app_left_out_is_named(self):
        result = compare({"total_kw": 10, "rooms": {}, "choices": {"living": True, "bed": True, "garage": False}},
                         {"total_kw": 9, "rooms": {}, "choices": {"living": False, "bed": True, "garage": False}})
        self.assertEqual(result["rooms_left_out"], ["living"])

    def test_no_glazing_stays_only_on_outside_walls(self):
        # Codex: a no-glazing mark on an outside piece moved onto a box edge classed inside, which the app rejects.
        closed = [[0, 0], [500, 0], [1000, 0], [1000, 100], [0, 100], [0, 0]]
        edges = [{"index": 0, "boundary": "internal"}, {"index": 1, "boundary": "external"}] + \
            [{"index": i, "boundary": "internal"} for i in (2, 3, 4)]
        new = simplify_rooms([record("Bed", closed, edges, openings_none_edges=[1])], {"bed"})[0][0]
        boundaries = {edge["index"]: edge["boundary"] for edge in new["edges"]}
        self.assertTrue(all(boundaries[index] in {"external", "mall"} for index in new["openings_none_edges"]))

    def test_rooms_are_named_even_when_the_app_leaves_out_all_of_them(self):
        result = compare({"total_kw": 10, "rooms": {}, "choices": {"living": True, "garage": False}},
                         {"error": "ValueError: Include at least one room", "choices": {"living": False, "garage": False}})
        self.assertIn("skipped", result)
        self.assertEqual(result["rooms_left_out"], ["living"])

    def test_cooled_rooms_can_be_kept_as_traced(self):
        rows, counts = simplify_rooms([record("BED 1", L_SHAPE), record("Garage", L_SHAPE)], {"bed 1"}, cooled_shape="keep")
        self.assertEqual(rows[0]["points_image_px"], L_SHAPE)
        self.assertAlmostEqual(Polygon(rows[1]["points_image_px"]).area, 400, places=4)
        self.assertEqual((counts["squared"], counts["rough"], counts["unchanged"]), (0, 1, 1))

    def test_a_rough_box_is_cut_back_from_cooled_rooms(self):
        # A garage L wraps a cooled bedroom in its notch: its rough box must not cover the bedroom.
        bed = [[10, 10], [20, 10], [20, 20], [10, 20]]
        rows, counts = simplify_rooms([record("Bed", bed, page=1), record("Garage", L_SHAPE, page=1)], {"bed"},
                                      others="rough-clipped", cooled_shape="keep")
        garage = Polygon(rows[1]["points_image_px"])
        self.assertLess(garage.intersection(Polygon(bed)).area, 1e-6)
        self.assertAlmostEqual(garage.area, 300, places=4)
        self.assertEqual(counts["overlapping"], 0)
        self.assertEqual(len(rows[1]["edges"]), len(rows[1]["points_image_px"]))   # an open ring: one edge per corner

    def test_a_squared_box_keeps_its_own_area_and_is_cut_back(self):
        # The rough box of a robe can be bigger than the app allows a robe (132 Old South Head Rd, 18 Dec 2026: a
        # 28.8 m² Wir boxed to 37.7 m², over the 30 m² limit, so the app left it out). A squared box keeps the area.
        bed = [[20, 0], [30, 0], [30, 10], [20, 10]]
        robe = [[0, 0], [20, 0], [20, 4], [4, 4], [4, 20], [0, 20]]       # 144 px², its rough box 400 px²
        rows, counts = simplify_rooms([record("Bed", bed, page=1), record("Wir", robe, page=1)], {"bed"},
                                      others="square-clipped", cooled_shape="keep")
        box = Polygon(rows[1]["points_image_px"])
        self.assertLessEqual(box.area, Polygon(robe).area + 1e-6)
        self.assertGreater(box.area, 0)
        self.assertLess(box.intersection(Polygon(bed)).area, 1e-6)
        self.assertEqual(rows[0]["points_image_px"], bed)
        self.assertEqual(counts["rough"], 1)

    def test_every_new_outline_is_wound_as_the_trace_was(self):
        # The app reads a trace wound the other way as having no area (sample house: BATH, ENS, WC, Garage...).
        def signed(points):
            ring = points[:-1] if points[0] == points[-1] else points
            return sum(ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1]
                       for i in range(len(ring)))
        bed = [[10, 10], [20, 10], [20, 20], [10, 20], [10, 10]]
        for points in (L_SHAPE + [L_SHAPE[0]], list(reversed(L_SHAPE + [L_SHAPE[0]]))):
            for others, shape in (("rough-clipped", "keep"), ("rough", "square")):
                rows, _ = simplify_rooms([record("Bed", bed, page=1), record("Garage", points, page=1)], {"bed"},
                                         others=others, cooled_shape=shape)
                for row, before in zip(rows, (bed, points)):
                    self.assertGreater(signed(row["points_image_px"]) * signed(before), 0, (others, shape, row["room_label"]))

    def test_a_cooled_room_inside_a_rough_box_is_never_covered(self):
        # Codex: a cut that would leave a hole was filled back in, covering the bedroom inside the garage.
        bed = [[3, 4], [7, 4], [7, 8], [3, 8], [3, 4]]
        garage = [[0, 0], [10, 0], [10, 10], [7, 10], [7, 3], [3, 3], [3, 10], [0, 10], [0, 0]]
        rows, _ = simplify_rooms([record("Bed", bed, page=1), record("Garage", garage, page=1)], {"bed"},
                                 others="rough-clipped", cooled_shape="keep")
        self.assertLess(Polygon(rows[1]["points_image_px"]).buffer(0).intersection(Polygon(bed)).area, 1e-6)

    def test_only_traces_in_use_cut_their_neighbours(self):
        # Codex: an out-of-date trace of the bedroom, which the app ignores, cut the garage in two.
        bed = record("Bed", [[-30, 0], [0, 0], [0, 100], [-30, 100], [-30, 0]], page=1)
        stale = {**record("Bed", [[40, 0], [50, 0], [50, 100], [40, 100], [40, 0]], page=1), "trace_id": "t-old"}
        garage = record("Garage", [[0, 0], [100, 0], [100, 100], [0, 100], [0, 0]], page=1)
        rows, _ = simplify_rooms([bed, stale, garage], {"bed"}, others="rough-clipped", cooled_shape="keep",
                                 in_use={"t-Bed", "t-Garage"})
        self.assertAlmostEqual(Polygon(rows[2]["points_image_px"]).area, 10000, places=4)

    def test_a_room_without_an_area_is_kept(self):
        rows, counts = simplify_rooms([record("Hall", [[0, 0], [5, 5]])], {"hall"})
        self.assertEqual(rows[0]["points_image_px"], [[0, 0], [5, 5]])
        self.assertEqual(counts["unchanged"], 1)

    def test_each_part_of_a_room_is_boxed(self):
        parts = [record("Wir", L_SHAPE, part_index=1, part_count=2),
                 record("Wir", [[30, 0], [40, 0], [40, 10], [30, 10]], part_index=2, part_count=2)]
        rows, counts = simplify_rooms(parts, {"wir"})
        self.assertEqual(counts["squared"], 2)
        self.assertAlmostEqual(sum(Polygon(r["points_image_px"]).area for r in rows), 400, places=4)


class CompareTests(unittest.TestCase):
    def test_a_drop_is_flagged_and_big_room_moves_listed(self):
        saved = {"total_kw": 10.0, "rooms": {"Bed": {"a": 1.0, "b": 1.0}, "Living": {"a": 2.0}}}
        load_only = {"total_kw": 9.5, "rooms": {"Bed": {"a": 1.2, "b": 1.2}, "Living": {"a": 2.2}}}
        result = compare(saved, load_only)
        self.assertTrue(result["dropped"])
        self.assertEqual(result["change_pct"], -5.0)
        self.assertEqual(result["change_kw"], -0.5)
        self.assertEqual([row["name"] for row in result["rooms_moved"]], ["Bed"])
        self.assertEqual(result["rooms_moved"][0]["change_pct"], 20.0)

    def test_a_rise_is_not_a_drop(self):
        self.assertFalse(compare({"total_kw": 10, "rooms": {}}, {"total_kw": 10.4, "rooms": {}})["dropped"])

    def test_a_job_that_failed_is_skipped_with_its_reason(self):
        result = compare({"error": "ValueError: no rooms"}, {"total_kw": 5, "rooms": {}})
        self.assertEqual(result, {"skipped": "as saved: ValueError: no rooms"})


if __name__ == "__main__":
    unittest.main()
