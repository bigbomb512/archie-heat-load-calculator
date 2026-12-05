"""A main plan the first PDF analysis didn't pick gets its page image rendered, so its linework is read and its room
outlines aren't refused (Mosman's second floor in two runs, 2026-11-30)."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend import autonomous_tasks_service as tasks


class RenderMissingPlanPagesTests(unittest.TestCase):
    def job(self, folder, preparation="done"):
        root = Path(folder)
        (root / "page_inventory.json").write_text(json.dumps({"pages": {
            "4": {"title": "FIRST FLOOR", "level": "First Floor"}, "5": {"title": "SECOND FLOOR", "level": "Second Floor"}}}))
        (root / "vector_geometry.json").write_text(json.dumps({"geometry_key_points": {"pages": [
            {"page": 4, "coordinate_systems": {"image_px": {"image_width": 100}}}]}}))
        (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(root / "set.pdf")}))
        (root / "page_preparation_job.json").write_text(json.dumps({"status": preparation}))
        shots = root / "chatgpt_packet" / "screenshots"
        shots.mkdir(parents=True)
        (shots / "page_004_floor_plan.png").write_bytes(b"png")
        return root, shots

    def run_top_up(self, root, shots):
        def render(_ai_input, image, target, dpi):
            target.write_bytes(b"png")
            return {"ok": True, "status": "rendered_high_res", "quality": "high_res", "reason": ""}
        with patch("ai.page_inventory.main_plan_pages", return_value={"first": [4], "second": [5]}), \
                patch("ai.chatgpt_packet.render_high_res_page", side_effect=render) as rendered, \
                patch("ai.vector_geometry.extract_pages", side_effect=lambda _a, _s, refs: [{"page": ref["page"]} for ref in refs]):
            added = tasks._add_main_plan_linework(root)
        return added, rendered

    def test_a_plan_page_without_an_image_is_rendered_and_read(self):
        with TemporaryDirectory() as folder:
            root, shots = self.job(folder)
            added, rendered = self.run_top_up(root, shots)
            self.assertEqual(added, [5])
            self.assertEqual(rendered.call_count, 1)
            self.assertTrue((shots / "page_005_floor_plan.png").exists())
            pages = [row["page"] for row in json.loads((root / "vector_geometry.json").read_text())["geometry_key_points"]["pages"]]
            self.assertEqual(sorted(pages), [4, 5])

    def test_nothing_is_rendered_while_preparation_is_still_running(self):
        with TemporaryDirectory() as folder:
            root, shots = self.job(folder, preparation="running")
            added, rendered = self.run_top_up(root, shots)
            self.assertEqual((added, rendered.call_count), ([], 0))

    def test_a_plan_page_with_its_image_is_not_rendered_again(self):
        with TemporaryDirectory() as folder:
            root, shots = self.job(folder)
            (shots / "page_005_floor_plan.png").write_bytes(b"png")
            added, rendered = self.run_top_up(root, shots)
            self.assertEqual((added, rendered.call_count), ([5], 0))


if __name__ == "__main__":
    unittest.main()
