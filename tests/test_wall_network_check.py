import math
import unittest
from pathlib import Path

from tools import wall_network_check
from tools.wall_network_check import network, page_report

MM_PER_PX = 10.0          # 1 px = 10 mm: a 300 px edge is 3 m


def box(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


class WallNetworkTests(unittest.TestCase):
    def test_two_rooms_on_one_wall(self):
        result = network([{"id": "a", "points": box(0, 0, 300, 400)},
                          {"id": "b", "points": box(305, 0, 605, 400)}], MM_PER_PX)   # 50 mm apart
        self.assertEqual(result["shared_walls"], 1)
        self.assertEqual(len(result["spaces"]), 2)
        self.assertEqual(result["reproduced"], 2)

    def test_a_trace_short_of_its_neighbour_still_meets_it(self):
        result = network([{"id": "a", "points": box(0, 0, 300, 400)},
                          {"id": "b", "points": box(315, 0, 615, 400)}], MM_PER_PX)   # 150 mm short
        self.assertEqual(result["reproduced"], 2)
        self.assertEqual(result["shared_walls"], 1)

    def test_a_room_drawn_inside_another_splits_it(self):
        result = network([{"id": "big", "points": box(0, 0, 600, 600)},
                          {"id": "wir", "points": box(0, 0, 300, 300)}], MM_PER_PX)
        self.assertEqual(result["split"], 1)
        self.assertIn("wir", result["rooms"]["reproduced"])

    def test_faces_further_apart_than_the_limit_stay_two_walls(self):
        # Codex: the design merges within 200 mm; 380 mm apart are two walls and both rooms stay as traced.
        result = network([{"id": "a", "points": box(0, 0, 300, 400)},
                          {"id": "b", "points": box(338, 0, 638, 400)}], MM_PER_PX)
        self.assertEqual(result["shared_walls"], 0)
        self.assertEqual(result["reproduced"], 2)

    def test_walls_never_chain_past_the_limit(self):
        # Codex: faces at x = 300, 315, 322 joined into one wall though 300 and 322 are 220 mm apart.
        result = network([{"id": "a", "points": box(0, 0, 300, 600)}, {"id": "b", "points": box(315, 0, 615, 300)},
                          {"id": "c", "points": box(322, 300, 622, 600)}], MM_PER_PX)
        for line in result["walls"]:
            (x1, y1), (x2, y2) = line
            if abs(x1 - x2) < 1e-6 and 290 < x1 < 330:
                self.assertTrue(abs(y2 - y1) < 700)
        groups = [line for line in result["walls"] if abs(line[0][0] - line[1][0]) < 1e-6 and 290 < line[0][0] < 330]
        self.assertGreaterEqual(len(groups), 2)

    def test_a_room_cut_into_many_small_pieces_is_split(self):
        rooms = [{"id": "big", "points": box(0, 0, 2100, 600)}] + \
            [{"id": f"strip{i}", "points": box(100 * i, 0, 100 * i + 100, 600)} for i in range(21)]
        self.assertIn("big", network(rooms, MM_PER_PX)["rooms"]["split"])

    def test_neighbours_on_one_wall_are_not_split(self):
        # Codex: two big rooms traced 150 mm into each other each overlapped the other's space by 0.75 m² and counted as split.
        result = network([{"id": "a", "points": box(0, 0, 1000, 1000)},
                          {"id": "b", "points": box(985, 0, 1985, 1000)}], MM_PER_PX)
        self.assertEqual(result["reproduced"], 2)

    def test_faces_that_splay_apart_stay_two_walls(self):
        # Codex: faces 100 mm apart at one end and 800 mm at the other became one wall.
        result = network([{"id": "a", "points": box(0, 0, 300, 1000)},
                          {"id": "b", "points": [[310, 0], [610, 0], [680, 1000], [380, 1000]]}], MM_PER_PX)
        self.assertEqual(result["shared_walls"], 0)
        self.assertIn("a", result["rooms"]["reproduced"])

    def test_the_json_file_may_not_go_into_a_job(self):
        with self.assertRaises(SystemExit):
            wall_network_check.main(["/tmp/out/web_review/JOB", "--json", "/tmp/out/web_review/JOB/reviewer_room_geometry.json"])

    def test_the_json_file_may_not_go_next_to_the_jobs(self):
        # Codex: web_projects.json sits beside web_review and passed the guard.
        with self.assertRaises(SystemExit):
            wall_network_check.main(["/tmp/out/web_review/JOB", "--json", "/tmp/out/web_projects.json"])

    def test_a_linked_jobs_folder_is_still_protected(self):
        # Codex: with web_review a link elsewhere, resolving the job lost the output folder around it.
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            storage, out = Path(tmp, "storage"), Path(tmp, "out")
            (storage / "JOB").mkdir(parents=True)
            out.mkdir()
            os.symlink(storage, out / "web_review")
            with self.assertRaises(SystemExit):
                wall_network_check.main([str(out / "web_review" / "JOB"), "--json", str(out / "web_projects.json")])
            self.assertFalse((out / "web_projects.json").exists())

    def test_narrow_overlapping_neighbours_are_the_wrong_size_not_split(self):
        result = network([{"id": "a", "points": box(0, 0, 150, 400)},
                          {"id": "b", "points": box(134, 0, 284, 400)}], MM_PER_PX)
        self.assertEqual(result["split"], 0)
        self.assertEqual(result["wrong_size"], 2)

    def test_exactly_the_limit_apart_still_merges_when_turned(self):
        def turned(points, degrees=10):
            a = math.radians(degrees)
            return [[x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)] for x, y in points]
        result = network([{"id": "a", "points": turned(box(0, 0, 300, 400))},
                          {"id": "b", "points": turned(box(320, 0, 620, 400))}], MM_PER_PX)
        self.assertEqual(result["shared_walls"], 1)

    def test_same_named_rooms_are_both_counted(self):
        report = page_report([{"trace_id": "t1", "room_label": "Bedroom", "part_index": 1, "calibration": {"mm_per_px": 10},
                               "points_image_px": box(0, 0, 300, 400)},
                              {"trace_id": "t2", "room_label": "Bedroom", "part_index": 1, "calibration": {"mm_per_px": 10},
                               "points_image_px": box(1000, 0, 1300, 400)}])
        self.assertEqual(report["reproduced"], 2)

    def test_a_room_cut_into_many_spaces_is_split(self):
        rooms = [{"id": "big", "points": box(0, 0, 600, 600)}] + \
            [{"id": f"strip{i}", "points": box(100 * i, 0, 100 * i + 100, 600)} for i in range(6)]
        result = network(rooms, MM_PER_PX)
        self.assertIn("big", result["rooms"]["split"])

    def test_a_closed_trace_is_read_once(self):
        ring = box(0, 0, 300, 400)
        result = network([{"id": "a", "points": ring + [ring[0]]}], MM_PER_PX)
        self.assertEqual(result["reproduced"], 1)

    def test_a_page_without_calibration_is_skipped(self):
        report = page_report([{"trace_id": "t", "room_label": "Bed", "points_image_px": box(0, 0, 10, 10),
                               "calibration": {}}])
        self.assertEqual(report, {"skipped": "no scale on this page"})


if __name__ == "__main__":
    unittest.main()
