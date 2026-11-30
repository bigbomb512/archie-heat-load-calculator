"""The memos that keep a round of drawing questions and a model-input resolve from redoing the same work
(Mosman, 2026-11-30): each is reused only while the files it reads are unchanged."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from backend import ai_preliminary_service, autonomous_tasks_service as tasks
from backend import model_input_resolution_service, reviewer_room_geometry_service as geometry


def touch(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    later = time.time() + 5
    os.utime(path, (later, later))      # a new modification time even within the clock's resolution


class SpatialPlanNamesTests(unittest.TestCase):
    def test_names_are_parsed_once_and_again_when_the_text_layer_changes(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            touch(root / "spatial_ocr.json", {"pages": [{"page": 3, "standalone_text_items": []}]})
            with patch("ai.room_inference._spatial_label_items", return_value=[("KITCHEN", 1.0), ("DINING", 1.0)]) as parse:
                self.assertEqual(tasks._spatial_plan_names(root, 3), ["DINING", "KITCHEN"])
                self.assertEqual(tasks._spatial_plan_names(root, 3), ["DINING", "KITCHEN"])
                self.assertEqual(parse.call_count, 1)
                touch(root / "spatial_ocr.json", {"pages": [{"page": 3, "standalone_text_items": [{"text": "x"}]}]})
                tasks._spatial_plan_names(root, 3)
                self.assertEqual(parse.call_count, 2)

    def test_a_copy_is_returned_so_callers_cannot_change_the_saved_names(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            touch(root / "spatial_ocr.json", {"pages": [{"page": 1}]})
            with patch("ai.room_inference._spatial_label_items", return_value=[("BED 1", 1.0)]):
                first = tasks._spatial_plan_names(root, 1)
                first.append("CHANGED")
                self.assertEqual(tasks._spatial_plan_names(root, 1), ["BED 1"])


class GeometryMemoTests(unittest.TestCase):
    def job(self, folder):
        root = Path(folder)
        for name in geometry.GEOMETRY_READ_FILES:
            touch(root / name, {})
        touch(root / "internal_gains_resolution.json", {})
        return root, geometry._paths({"review_dir": str(root)})

    def test_current_records_are_reused_until_a_file_they_read_changes(self):
        with TemporaryDirectory() as folder:
            root, paths = self.job(folder)
            with patch.object(geometry, "_current_records", return_value=[{"trace_id": "a"}]) as build:
                geometry.current_records(paths)
                geometry.current_records(paths)
                self.assertEqual(build.call_count, 1)
                # A file an Assemble saves but these never read keeps the saved traces.
                touch(root / "internal_gains_resolution.json", {"changed": True})
                geometry.current_records(paths)
                self.assertEqual(build.call_count, 1)
                for count, name in enumerate(geometry.GEOMETRY_READ_FILES, start=2):
                    touch(root / name, {"changed": name})
                    geometry.current_records(paths)
                    self.assertEqual(build.call_count, count, name)

    def test_paths_without_an_ai_input_entry_still_work(self):
        with TemporaryDirectory() as folder:
            root, _paths = self.job(folder)
            with patch.object(geometry, "_current_records", return_value=[]) as build:
                geometry.current_records({"root": root, "artifact": root / "reviewer_room_geometry.json"})
                self.assertEqual(build.call_count, 1)

    def test_a_trace_list_passed_in_is_never_taken_from_the_memo(self):
        with TemporaryDirectory() as folder:
            _root, paths = self.job(folder)
            with patch.object(geometry, "_current_records", return_value=[]) as build:
                geometry.current_records(paths, {"records": []})
                geometry.current_records(paths, {"records": []})
                self.assertEqual(build.call_count, 2)

    def test_artifact_input_is_rebuilt_when_the_source_pdf_changes(self):
        with TemporaryDirectory() as folder:
            root, paths = self.job(folder)
            pdf = root / "drawings.pdf"
            pdf.write_bytes(b"%PDF-1")
            touch(root / "ai_input.json", {"source_pdf": str(pdf)})
            with patch.object(geometry, "_build_artifact_input", return_value={"records": []}) as build:
                geometry.current_artifact_input(root)
                geometry.current_artifact_input(root)
                self.assertEqual(build.call_count, 1)
                pdf.write_bytes(b"%PDF-1 changed")
                later = time.time() + 10
                os.utime(pdf, (later, later))
                geometry.current_artifact_input(root)
                self.assertEqual(build.call_count, 2)


class ResolveComputationTests(unittest.TestCase):
    def test_a_resolve_runs_inside_one_computation(self):
        seen = []

        def fake_post(web, project, data):
            seen.append(ai_preliminary_service._CALL_MEMO.get() is not None)
            return {}
        with patch.object(model_input_resolution_service, "_post", side_effect=fake_post):
            model_input_resolution_service.post(None, {"id": "p"}, {"action": "resolve"})
        self.assertEqual(seen, [True])
        self.assertIsNone(ai_preliminary_service._CALL_MEMO.get())


if __name__ == "__main__":
    unittest.main()
