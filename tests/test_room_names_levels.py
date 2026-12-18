"""Room naming keeps each floor's identities separate."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from shapely.geometry import box

from ai.room_use_resolution import room_identity
from backend import autonomous_tasks_service, reviewer_room_geometry_service


class RoomNamesLevelsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = {"review_dir": str(self.root)}
        self.other_id = room_identity("Storage", "First Floor")
        (self.root / "room_use_resolution.json").write_text(json.dumps({"records": [
            {"room_id": self.other_id, "original_label": "Storage", "level_name": "First Floor"}]}))
        (self.root / "vector_geometry.json").write_text(json.dumps({"geometry_key_points": {"pages": [{"page": 2}]}}))
        self.areas = [box(index * 300, 0, index * 300 + 200, 200) for index in range(10)]
        self.record = {"task": "P0_room_names", "target": "page-2", "run_id": "run-1",
                       "quality_label": "AI draft", "accuracy": {}, "packet": {"page": 2,
                       "calibration": {"mm_per_px": 10, "status": "agreed", "source": "drawing_text",
                                       "dimension_points_image_px": [[0, 0], [100, 0]],
                                       "dimension_value_mm": 1000, "printed_text": "1000"},
                       "wall_style_ids": [], "read_room_names": ["Cellar", "Storage"]}}

    def apply(self, names):
        def misplaced(rooms, level):
            resolved = original_lookup(rooms, level)
            return {key: self.other_id if key.startswith("storage") else value for key, value in resolved.items()}
        original_lookup = autonomous_tasks_service._room_ids_on_page_level
        with patch.object(autonomous_tasks_service, "_p0_context", return_value={}), \
             patch.object(autonomous_tasks_service, "_p0_walls_areas", return_value=([], self.areas, [])), \
             patch.object(autonomous_tasks_service, "_page_level", return_value="Lower Ground"), \
             patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[]), \
             patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=[]), \
             patch.object(autonomous_tasks_service, "_room_ids_on_page_level", side_effect=misplaced), \
             patch("backend.house_windows_service.is_dwelling", return_value=True), \
             patch("backend.productization.record_change_if_fingerprint_changed"):
            return autonomous_tasks_service._apply_p0_room_names(
                None, self.project, self.root, self.record,
                {"names": names, "splits": [], "use_named_rooms": []}, defer=True)

    def test_a_name_only_offered_by_the_question_is_registered_on_this_floor(self):
        # Run C on Mosman (2026-11-30): page 2 offered ["Cellar", "Storage"] (room_names) with no page-reading names.
        self.record["packet"]["read_room_names"] = []
        self.record["packet"]["room_names"] = ["Cellar", "Storage"]
        result = self.apply({0: "Cellar", **{index: "Storage" for index in range(1, 10)}})
        saved = json.loads((self.root / "reviewer_room_geometry.json").read_text())["records"]
        storage = [row for row in saved if row["room_label"].startswith("Storage")]
        self.assertEqual(len(storage), 9)
        self.assertTrue(all(row["level_name"] == "Lower Ground" for row in storage))
        self.assertEqual(result["applied_value"]["skipped_areas"], [])

    def test_a_name_from_another_floor_is_used_for_this_floor(self):
        result = self.apply({0: "Cellar", **{index: "Storage" for index in range(1, 10)}})
        saved = json.loads((self.root / "reviewer_room_geometry.json").read_text())["records"]
        storage = [row for row in saved if row["room_label"].startswith("Storage")]
        self.assertEqual(len(storage), 9)
        self.assertEqual({row["room_id"] for row in storage},
                         {room_identity(f"Storage ({number})", "Lower Ground") for number in range(1, 10)})
        self.assertTrue(all(row["level_name"] == "Lower Ground" for row in storage))
        self.assertIn(result["status"], {"applied", "below_accuracy_bar"})
        self.assertEqual(result["applied_value"]["skipped_areas"], [])

    def test_an_area_named_after_a_label_printed_elsewhere_takes_the_one_inside(self):
        # Sample house, 18 Dec 2026: the box holding STUDY was named Family, though FAMILY is printed elsewhere.
        labels = [("Cellar", (100, 100)), ("Storage", (400, 100))]   # CELLAR in area 1, STORAGE in area 2
        with patch.object(autonomous_tasks_service, "_p0_label_points", return_value=labels):
            result = self.apply({0: "Storage", 1: "Storage"})
        saved = json.loads((self.root / "reviewer_room_geometry.json").read_text())["records"]
        by_area = {round(min(x for x, _y in row["points_image_px"])): row["room_label"] for row in saved}
        self.assertEqual(by_area[0], "Cellar")
        self.assertEqual(by_area[300], "Storage")
        self.assertIn("printed inside it", " ".join(result["applied_value"]["renamed_from_printed_labels"]))

    def test_the_other_floors_room_is_untouched(self):
        before = (self.root / "room_use_resolution.json").read_bytes()
        self.apply({0: "Cellar", **{index: "Storage" for index in range(1, 10)}})
        self.assertEqual((self.root / "room_use_resolution.json").read_bytes(), before)
        saved = json.loads((self.root / "reviewer_room_geometry.json").read_text())["records"]
        self.assertNotIn(self.other_id, {row["room_id"] for row in saved})

    def test_an_unplaceable_area_is_skipped_not_the_page(self):
        with patch.object(autonomous_tasks_service, "_outline_plan_level", return_value=""):
            result = self.apply({0: "Cellar", 1: "Storage"})
        self.assertIn(result["status"], {"applied", "below_accuracy_bar"})
        self.assertEqual(result["applied_value"]["skipped_areas"], [
            {"number": 1, "room": "Cellar", "reason": "No page level for room identity."},
            {"number": 2, "room": "Storage", "reason": "No page level for room identity."}])
