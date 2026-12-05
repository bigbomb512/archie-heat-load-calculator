"""A room whose sketched outline is thrown away keeps the outline it already has (an all-luna Mosman run,
2026-11-30: Kitchen, Dining, Entry, Laundry and Bedroom lost their enclosed-wall outlines this way)."""

import unittest
from unittest.mock import patch

from pathlib import Path

from shapely.geometry import Polygon

from backend import autonomous_tasks_service as tasks

SQUARE = [[0, 0], [100, 0], [100, 100], [0, 100]]


def record():
    return {"packet": {"page": 3, "room_names": ["Kitchen", "Study"], "calibration": {"mm_per_px": 10.0}},
            "run_id": "r", "quality_label": "AI", "accuracy": {}}


class FailedRedrawTests(unittest.TestCase):
    def apply(self, saved, drawn_rooms):
        validated = [{"room": "Kitchen", "points": SQUARE}, {"room": "Study", "points": SQUARE}]
        clip = lambda polygon, _tenancy, _mm: [polygon] if self._room in drawn_rooms else []
        def snap(points, _segments, _px):
            return Polygon(points), {"snapped_edges": 4, "edges": 4}
        def outline_review(points, *_args):
            return ""
        calls = {}
        def persist(_web, _project, rows, *_args, replace_room_labels=None, **_kw):
            calls["replace"] = sorted(replace_room_labels)
            return []
        def wall_review(points, segments, mm, sides):
            return ""
        rows_for = lambda _root, _record, polygons: [{"room_label": row["label"]} for row in polygons]
        def clip_tracking(polygon, tenancy, mm):
            return clip(polygon, tenancy, mm)
        def snap_tracking(points, segments, px):
            return snap(points, segments, px)
        order = iter(["Kitchen", "Study"])
        def review(points, segments, mm, sides):
            self._room = next(order)
            return ""
        with patch.object(tasks, "_p0_context", return_value={}), \
                patch.object(tasks, "_p0_label_points", return_value=[]), \
                patch.object(tasks, "_p0_page_room_text", return_value=[]), \
                patch.object(tasks.room_outline, "outline_printed_label", side_effect=lambda points, room, *_a: (room, "")), \
                patch("backend.room_proposal.save_use_named_rooms"), \
                patch.object(tasks, "_outlined_names_to_add", return_value=[]), \
                patch.object(tasks.reviewer_room_geometry_service, "_rooms", return_value=[]), \
                patch.object(tasks, "_p0_walls_areas", return_value=(None, [], [])), \
                patch.object(tasks, "_tenancy_polygon", return_value=None), \
                patch.object(tasks.room_outline, "outline_wall_review", side_effect=review), \
                patch.object(tasks.room_outline, "snap_polygon", side_effect=snap_tracking), \
                patch.object(tasks.room_outline, "clip_to_tenancy", side_effect=clip_tracking), \
                patch.object(tasks.reviewer_room_geometry_service, "current_records", return_value=saved), \
                patch.object(tasks.reviewer_room_geometry_service, "_paths", return_value={}), \
                patch.object(tasks, "_p0_trace_rows", side_effect=rows_for), \
                patch.object(tasks.reviewer_room_geometry_service, "persist_ai_determined_traces", side_effect=persist), \
                patch.object(tasks, "_p0_result_rooms", return_value=[]):
            tasks._apply_p0_outlines(None, {"id": "p"}, Path("/x"), record(), validated)
        return calls["replace"]

    def test_a_thrown_away_sketch_does_not_replace_the_traced_outline(self):
        saved = [{"page": 3, "room_label": "Kitchen", "method": "enclosed_walls", "points_image_px": SQUARE + [SQUARE[0]]}]
        self.assertEqual(self.apply(saved, drawn_rooms={"Study"}), ["Study"])

    def test_a_redrawn_room_is_replaced(self):
        self.assertEqual(self.apply([], drawn_rooms={"Kitchen", "Study"}), ["Kitchen", "Study"])

    def test_this_steps_earlier_sketch_of_a_room_not_drawn_again_is_replaced(self):
        saved = [{"page": 3, "room_label": "Kitchen", "method": "ai_outline_snapped", "points_image_px": SQUARE + [SQUARE[0]]}]
        self.assertEqual(self.apply(saved, drawn_rooms={"Study"}), ["Kitchen", "Study"])


if __name__ == "__main__":
    unittest.main()
