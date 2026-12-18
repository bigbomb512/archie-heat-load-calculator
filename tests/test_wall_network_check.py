import unittest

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

    def test_a_space_of_another_size_is_not_a_match(self):
        # Two rooms whose shared wall sits 380 mm off: the network puts it in the middle, both rooms ~6% off.
        result = network([{"id": "a", "points": box(0, 0, 300, 400)},
                          {"id": "b", "points": box(338, 0, 638, 400)}], MM_PER_PX)
        self.assertEqual(result["wrong_size"], 2)
        self.assertEqual(result["reproduced"], 0)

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
