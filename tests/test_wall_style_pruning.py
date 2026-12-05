"""A wall style that encloses an impossible room (a sheet frame) is never added and is taken out of a choice
(Mosman, 2026-11-30: the completion added the sheet's frame on every floor, enclosing about 1,165 m²)."""

import unittest

from ai import room_outline as ro
from tests.test_room_outline import FURNITURE, MM_PER_PX, VIEWPORT, WALL, filled, two_room_plan

OUTER = (0.48, 0.2, None)      # the house's heavy outline
FRAME = (0.7, 0.1, None)       # heavier still: the sheet frame, tried first by the completion
LIMIT = 50.0                   # the 14 x 10 m test sheet can't hold a 250 m² area; the frame encloses about 70 m²


def plan_with_frame():
    objects = [dict(item, style=OUTER, style_id=ro.style_id(OUTER)) if index < 4 else item
               for index, item in enumerate(two_room_plan())]
    t = 10
    frame = [filled([(20, 20), (1380, 20), (1380, 20 + t), (20, 20 + t)], FRAME),
             filled([(20, 980 - t), (1380, 980 - t), (1380, 980), (20, 980)], FRAME),
             filled([(20, 20), (20 + t, 20), (20 + t, 980), (20, 980)], FRAME),
             filled([(1380 - t, 20), (1380, 20), (1380, 980), (1380 - t, 980)], FRAME)]
    return objects + frame


def areas_m2(objects, styles):
    return sorted(round(ro.area_m2(room, MM_PER_PX), 1)
                  for room in ro.enclosed_rooms(ro.wall_geometry(objects, styles, VIEWPORT), VIEWPORT, MM_PER_PX))


class WallStylePruningTests(unittest.TestCase):
    def test_the_frame_encloses_an_impossible_room(self):
        objects = plan_with_frame()
        everything = [ro.style_id(WALL), ro.style_id(OUTER), ro.style_id(FRAME)]
        self.assertGreater(max(areas_m2(objects, everything)), LIMIT)

    def test_a_frame_style_is_not_added_by_the_completion_in_a_house(self):
        objects = plan_with_frame()
        summary = ro.style_summary(objects, VIEWPORT)
        styles, added = ro.complete_wall_styles(objects, VIEWPORT, MM_PER_PX, [ro.style_id(WALL)], 2, summary,
                                                max_room_m2=LIMIT)
        self.assertEqual(added, [ro.style_id(OUTER)])
        self.assertNotIn(ro.style_id(FRAME), styles)
        self.assertEqual(areas_m2(objects, styles), [25.9, 28.5])

    def test_without_a_limit_the_completion_is_unchanged(self):
        # Outside a house (no limit) the completion behaves as before and may still add the frame.
        objects = plan_with_frame()
        summary = ro.style_summary(objects, VIEWPORT)
        _styles, added = ro.complete_wall_styles(objects, VIEWPORT, MM_PER_PX, [ro.style_id(WALL)], 2, summary)
        self.assertIn(ro.style_id(FRAME), added)

    def test_a_chosen_frame_style_is_pruned(self):
        objects = plan_with_frame()
        chosen = [ro.style_id(WALL), ro.style_id(OUTER), ro.style_id(FRAME)]
        kept, removed = ro.prune_wall_styles(objects, VIEWPORT, MM_PER_PX, chosen, max_room_m2=LIMIT)
        self.assertEqual(removed, [ro.style_id(FRAME)])
        self.assertEqual(sorted(kept), sorted([ro.style_id(WALL), ro.style_id(OUTER)]))

    def test_real_walls_are_kept(self):
        objects = plan_with_frame()
        chosen = [ro.style_id(WALL), ro.style_id(OUTER)]
        self.assertEqual(ro.prune_wall_styles(objects, VIEWPORT, MM_PER_PX, chosen, max_room_m2=LIMIT), (chosen, []))

    def test_no_chosen_styles_or_no_drawing_means_no_change(self):
        self.assertEqual(ro.prune_wall_styles(plan_with_frame(), VIEWPORT, MM_PER_PX, [], max_room_m2=LIMIT), ([], []))
        self.assertEqual(ro.prune_wall_styles([], VIEWPORT, MM_PER_PX, ["x"], max_room_m2=LIMIT), (["x"], []))

    def test_a_style_whose_removal_would_lose_rooms_is_kept(self):
        # The frame alone: removing it would lose the only enclosed area, so nothing is pruned below one style.
        objects = plan_with_frame()
        kept, removed = ro.prune_wall_styles(objects, VIEWPORT, MM_PER_PX, [ro.style_id(FRAME)], max_room_m2=LIMIT)
        self.assertEqual((kept, removed), ([ro.style_id(FRAME)], []))
        self.assertNotIn(ro.style_id(FURNITURE), kept)


if __name__ == "__main__":
    unittest.main()
