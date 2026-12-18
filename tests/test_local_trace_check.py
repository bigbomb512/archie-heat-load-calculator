import unittest

from tools.local_trace_check import classify


def box(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


class ClassifyTests(unittest.TestCase):
    def test_a_room_matching_a_space_agrees(self):
        result = classify([{"name": "Bed", "outline": box(0, 0, 300, 400)}], [box(0, 0, 301.5, 402)])
        self.assertEqual(result["Bed"]["result"], "agrees")
        self.assertGreater(result["Bed"]["iou"], 0.98)

    def test_a_space_much_bigger_than_the_room_differs(self):
        result = classify([{"name": "Bed", "outline": box(0, 0, 300, 400)}], [box(0, 0, 390, 400)])
        self.assertEqual(result["Bed"]["result"], "differs")
        self.assertAlmostEqual(result["Bed"]["area_ratio"], 1.3, places=3)

    def test_one_space_over_two_rooms_is_shared(self):
        rooms = [{"name": "Kitchen", "outline": box(0, 0, 300, 400)}, {"name": "Dining", "outline": box(300, 0, 600, 400)}]
        result = classify(rooms, [box(0, 0, 600, 400)])
        self.assertEqual(result["Kitchen"]["result"], "space_shared")
        self.assertEqual(result["Dining"]["result"], "space_shared")

    def test_a_room_no_space_covers_is_not_enclosed(self):
        result = classify([{"name": "Living", "outline": box(0, 0, 300, 400)}], [box(1000, 0, 1300, 400)])
        self.assertEqual(result["Living"]["result"], "not_enclosed")
        self.assertIsNone(result["Living"]["iou"])

    def test_a_room_half_covered_is_not_enclosed(self):
        result = classify([{"name": "Living", "outline": box(0, 0, 300, 400)}], [box(0, 0, 100, 400)])
        self.assertEqual(result["Living"]["result"], "not_enclosed")

    def test_a_room_in_parts_is_compared_whole(self):
        rooms = [{"name": "Wir", "outline": box(0, 0, 100, 100)}, {"name": "Wir", "outline": box(100, 0, 200, 100)}]
        result = classify(rooms, [box(0, 0, 200, 100)])
        self.assertEqual(result["Wir"]["result"], "agrees")

    def test_a_room_in_two_spaces_compares_both(self):
        rooms = [{"name": "Wir", "outline": box(0, 0, 200, 100)}]
        result = classify(rooms, [box(0, 0, 100, 100), box(100, 0, 200, 100)])
        self.assertEqual(result["Wir"]["result"], "agrees")

    def test_a_closed_ring_counts_once(self):
        ring = box(0, 0, 300, 400)
        result = classify([{"name": "Bed", "outline": ring + [ring[0]]}], [ring + [ring[0]]])
        self.assertEqual(result["Bed"]["result"], "agrees")


if __name__ == "__main__":
    unittest.main()
