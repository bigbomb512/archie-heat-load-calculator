import unittest

from tools.local_trace_check import classify, name_key


def box(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


class ClassifyTests(unittest.TestCase):
    def test_a_room_inside_its_space_agrees(self):
        result = classify([{"name": "Bed", "outline": box(0, 0, 300, 400)}], [box(0, 0, 301.5, 402)],
                          [("BED", (150, 200))])
        self.assertEqual(result["Bed"]["result"], "agrees")
        self.assertGreater(result["Bed"]["iou"], 0.98)

    def test_a_space_much_bigger_than_the_room_differs(self):
        result = classify([{"name": "Bed", "outline": box(0, 0, 300, 400)}], [box(0, 0, 390, 400)],
                          [("BED", (150, 200))])
        self.assertEqual(result["Bed"]["result"], "differs")
        self.assertAlmostEqual(result["Bed"]["area_ratio"], 1.3, places=3)

    def test_two_names_in_one_space_are_shared(self):
        rooms = [{"name": "Kitchen", "outline": box(0, 0, 300, 400)}, {"name": "Dining", "outline": box(300, 0, 600, 400)}]
        result = classify(rooms, [box(0, 0, 600, 400)], [("KITCHEN", (150, 200)), ("DINING", (450, 200))])
        self.assertEqual(result["Kitchen"]["result"], "space_shared")
        self.assertEqual(result["Dining"]["result"], "space_shared")

    def test_the_same_name_twice_is_not_shared(self):
        result = classify([{"name": "Bed", "outline": box(0, 0, 300, 400)}], [box(0, 0, 300, 400)],
                          [("BED", (100, 200)), ("BED", (200, 200))])
        self.assertEqual(result["Bed"]["result"], "agrees")

    def test_a_name_on_a_wall_is_in_no_space(self):
        result = classify([{"name": "Bed", "outline": box(0, 0, 300, 400)}], [box(0, 0, 300, 400)],
                          [("BED", (300, 200))])
        self.assertEqual(result["Bed"]["result"], "name_not_in_space")

    def test_a_room_without_a_printed_name(self):
        result = classify([{"name": "Hall", "outline": box(0, 0, 300, 400)}], [box(0, 0, 300, 400)], [])
        self.assertEqual(result["Hall"]["result"], "no_name_on_plan")
        self.assertIsNone(result["Hall"]["iou"])

    def test_names_match_however_printed(self):
        self.assertEqual(name_key("Bed 2"), name_key("BED 2"))
        self.assertEqual(name_key("Bed 2"), name_key("B E D 2"))
        self.assertEqual(name_key("Wir (1)"), name_key("WIR"))
        self.assertNotEqual(name_key("Bed 2"), name_key("Bed 3"))

    def test_a_room_in_parts_is_compared_whole(self):
        rooms = [{"name": "Wir", "outline": box(0, 0, 100, 100)}, {"name": "Wir", "outline": box(100, 0, 200, 100)}]
        result = classify(rooms, [box(0, 0, 200, 100)], [("WIR", (50, 50))])
        self.assertEqual(result["Wir"]["result"], "agrees")


if __name__ == "__main__":
    unittest.main()
