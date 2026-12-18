import math
import unittest

from shapely.geometry import Polygon

from tools.room_boxes import rough_box, squared_box


def rotate(points, degrees):
    a = math.radians(degrees)
    return [[x * math.cos(a) - y * math.sin(a), x * math.sin(a) + y * math.cos(a)] for x, y in points]


L_SHAPE = [[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2]]


class RoomBoxTests(unittest.TestCase):
    def test_squared_box_keeps_the_area(self):
        box = squared_box(L_SHAPE)
        self.assertEqual(len(box), 4)
        self.assertAlmostEqual(Polygon(box).area, 3, places=6)

    def test_squared_box_follows_the_room_walls(self):
        box = squared_box(rotate(L_SHAPE, 10))
        for (x1, y1), (x2, y2) in zip(box, box[1:] + box[:1]):
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 90
            self.assertAlmostEqual(min(abs(angle - 10), abs(angle - 100) % 90), 0, places=4)

    def test_a_rectangle_stays_itself(self):
        rect = rotate([[0, 0], [4, 0], [4, 3], [0, 3]], 10)
        self.assertLess(Polygon(squared_box(rect)).hausdorff_distance(Polygon(rect)), 1e-6)

    def test_rough_box_is_the_bounding_box(self):
        self.assertAlmostEqual(Polygon(rough_box(L_SHAPE)).area, 4)
        self.assertEqual(Polygon(rough_box(L_SHAPE)).bounds, (0, 0, 2, 2))

    def test_a_closed_trace_stays_closed(self):
        closed = L_SHAPE + [L_SHAPE[0]]
        for box in (squared_box(closed), rough_box(closed)):
            self.assertEqual(len(box), 5)
            self.assertEqual(box[0], box[-1])
        self.assertEqual(len(squared_box(L_SHAPE)), 4)

    def test_too_few_points_stay_as_they_are(self):
        self.assertEqual(squared_box([[0, 0], [1, 1]]), [[0, 0], [1, 1]])
        self.assertEqual(rough_box([[0, 0], [1, 0], [2, 0]]), [[0, 0], [1, 0], [2, 0]])


if __name__ == "__main__":
    unittest.main()
