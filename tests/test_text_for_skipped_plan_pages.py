"""A main plan the first PDF analysis skipped gets its text layer read, so its printed room names can be placed
(Mosman's second floor, 2026-11-30)."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend import autonomous_tasks_service as tasks


class TextForSkippedPagesTests(unittest.TestCase):
    def job(self, folder, preparation="done"):
        root = Path(folder)
        pdf = root / "set.pdf"
        pdf.write_bytes(b"%PDF-1")
        (root / "page_inventory.json").write_text(json.dumps({"pages": {
            "4": {"title": "FIRST FLOOR", "level": "First Floor"}, "5": {"title": "SECOND FLOOR", "level": "Second Floor"}}}))
        (root / "spatial_ocr.json").write_text(json.dumps({"source_pdf": str(pdf), "pages": [{"page": 4}, {"page": 6}]}))
        (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(pdf)}))
        (root / "page_preparation_job.json").write_text(json.dumps({"status": preparation}))
        return root

    def top_up(self, root, read=None):
        read = read or (lambda _function, _source, items: [{"page": item["page"], "title": item["title"],
                                                            "standalone_text_items": [{"text": "LOUNGE"}]} for item in items])
        with patch("ai.page_inventory.main_plan_pages", return_value={"first": [4], "second": [5]}), \
                patch("pdf_pipeline.page_pool.map_pdf_pages", side_effect=read) as reader:
            return tasks._add_main_plan_text(root), reader

    def pages(self, root):
        return [row["page"] for row in json.loads((root / "spatial_ocr.json").read_text())["pages"]]

    def test_a_main_plan_without_text_is_read_and_kept_in_page_order(self):
        with TemporaryDirectory() as folder:
            root = self.job(folder)
            added, reader = self.top_up(root)
            self.assertEqual(added, [5])
            self.assertEqual(reader.call_args.args[2], [{"page": 5, "type": "floor_plan", "title": "SECOND FLOOR"}])
            self.assertEqual(self.pages(root), [4, 5, 6])

    def test_nothing_is_read_while_preparation_is_running(self):
        with TemporaryDirectory() as folder:
            root = self.job(folder, preparation="running")
            added, reader = self.top_up(root)
            self.assertEqual((added, reader.call_count, self.pages(root)), ([], 0, [4, 6]))

    def test_a_pdf_failure_leaves_the_text_layer_as_it_was(self):
        with TemporaryDirectory() as folder:
            root = self.job(folder)
            def broken(*_args):
                raise RuntimeError("damaged page")
            added, _reader = self.top_up(root, broken)
            self.assertEqual((added, self.pages(root)), ([], [4, 6]))

    def test_nothing_happens_when_every_main_plan_has_text(self):
        with TemporaryDirectory() as folder:
            root = self.job(folder)
            spatial = json.loads((root / "spatial_ocr.json").read_text())
            spatial["pages"].append({"page": 5})
            (root / "spatial_ocr.json").write_text(json.dumps(spatial))
            added, reader = self.top_up(root)
            self.assertEqual((added, reader.call_count), ([], 0))


if __name__ == "__main__":
    unittest.main()
