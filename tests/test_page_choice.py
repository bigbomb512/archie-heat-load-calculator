"""Which pages the user chose on the check screen (backend/page_choice.py), and every AI reader that asks it."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import page_choice


def jobs(root, **record):
    """The saved jobs list holding this folder's job (start_status / start_pages for one that went through Start)."""
    return patch("backend.web_app.load_projects", return_value={"p1": {"id": "p1", "review_dir": str(root), **record}})


STARTED = {"start_status": "started", "start_pages": [1]}


def two_page_pdf(root):
    from PIL import Image
    pdf = root / "set.pdf"
    Image.new("RGB", (842, 595), "white").save(pdf, save_all=True, append_images=[Image.new("RGB", (842, 595), "white")])
    return pdf


class ChosenPagesTests(unittest.TestCase):
    def test_rules(self):
        self.assertIsNone(page_choice.chosen_pages({"id": "old"}))
        self.assertIsNone(page_choice.chosen_pages({"id": "old", "start_pages": [1]}))        # no start_status: old job
        self.assertEqual(page_choice.chosen_pages({"start_status": "started", "start_pages": [3, 1]}), {1, 3})
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "reviewed_decisions.json").write_text(json.dumps({"pages": [
                {"page": 1, "decision": "Confirm as floor plan"}, {"page": 2, "decision": "Discard"}]}))
            self.assertEqual(page_choice.chosen_pages({"start_status": "started", "review_dir": folder}), {1})
            self.assertIsNone(page_choice.chosen_pages({"start_status": "awaiting_start"}))
        with tempfile.TemporaryDirectory() as folder:
            with jobs(folder, **STARTED):
                self.assertEqual(page_choice.chosen_pages_for_folder(folder), {1})
            with jobs(folder):
                self.assertIsNone(page_choice.chosen_pages_for_folder(folder))
            with patch("backend.web_app.load_projects", return_value={}):
                self.assertIsNone(page_choice.chosen_pages_for_folder(folder))


class CertificateTests(unittest.TestCase):
    """Item 1: the certificate reader (P8) takes titles from page_inventory.json too."""

    def packets(self, **record):
        from backend import autonomous_tasks_service
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pdf = two_page_pdf(root)
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(pdf), "drawing_set": {"pages": [
                {"page": 1, "title": "Ground Floor Plan"}, {"page": 2, "title": "GSPublisherVersion"}]}}))
            # The page reading still lists the skipped certificate page.
            (root / "page_inventory.json").write_text(json.dumps({"pages": {"2": {"title": "BASIX CERTIFICATE"}}}))
            (root / "room_use_resolution.json").write_text(json.dumps({"dwelling_context": {"is_dwelling": True}}))
            with jobs(root, **record):
                return [(task, target) for task, target, *_ in autonomous_tasks_service._p8_packets(root)]

    def test_skipped_certificate_in_the_page_reading_gets_no_task(self):
        self.assertEqual(self.packets(**STARTED), [])

    def test_old_job_unchanged(self):
        self.assertEqual(self.packets(), [("P8_glazing_certificate", "page-2")])


class TitleTranscriptionTests(unittest.TestCase):
    """Item 5: S3 picks image-only pages, from word counts or, without them, by scanning the whole PDF."""

    def pages(self, **record):
        from backend import autonomous_tasks_service
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pdf = two_page_pdf(root)
            # No structured_content word counts: the PDF itself is scanned for pages without text.
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(pdf), "drawing_set": {"pages": [
                {"page": 1, "title": ""}, {"page": 2, "title": ""}]}}))
            with jobs(root, **record):
                return sorted({packet["page"] for _task, _target, packet, *_ in autonomous_tasks_service._s3_packets(root)})

    def test_skipped_page_gets_no_title_task_from_the_pdf_fallback(self):
        self.assertEqual(self.pages(**STARTED), [1])

    def test_old_job_unchanged(self):
        self.assertEqual(self.pages(), [1, 2])


class SkillPagesTests(unittest.TestCase):
    """Item 2: the pages the skills may see (_consented_page_ids) and the case file built from the page reading."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "drawing_coverage.json").write_text(json.dumps({"pages": [
            {"page": 1, "title": "Ground Floor Plan"}, {"page": 2, "title": "First Floor Plan"}]}))
        plan = {"page_type": "floor_plan", "title": "Plan", "information": [{"kind": "people_occupancy", "what": "Seats 40", "evidence": "note"}]}
        (self.root / "page_inventory.json").write_text(json.dumps({"pages": {"1": plan, "2": plan}}))

    def consented(self, **record):
        from backend import skill_workflow_service
        paths = skill_workflow_service._project_paths({"id": "p1", "review_dir": str(self.root)})
        with jobs(self.root, **record):
            return skill_workflow_service._consented_page_ids(paths)

    def test_skipped_page_is_not_given_to_the_skills(self):
        self.assertEqual(self.consented(**STARTED), {1})

    def test_old_job_skill_pages_unchanged(self):
        self.assertEqual(self.consented(), {1, 2})

    def case(self, **record):
        from backend import skill_case_file
        project = {"id": "p1", "review_dir": str(self.root), **record}
        case, _images = skill_case_file.build_for(("occupancy_seating",), project)
        return case

    def test_case_file_leaves_out_skipped_readings(self):
        case = self.case(**STARTED)
        self.assertEqual([line.split(" ")[0] for line in case["readings"]], ["p1"])
        self.assertEqual([line.split(" | ")[0] for line in case["page_index"]], ["1"])

    def test_old_job_case_file_unchanged(self):
        self.assertEqual([line.split(" ")[0] for line in self.case()["readings"]], ["p1", "p2"])


class PassTwoTests(unittest.TestCase):
    """Item 3: pass 2 reads only the flagged pages the user chose."""

    def flagged(self, **record):
        from backend import page_extraction_service
        with tempfile.TemporaryDirectory() as folder:
            row = {"page_type": "schedule", "information": [{"kind": "equipment_appliances", "what": "Oven", "evidence": "E1"}]}
            (Path(folder) / "page_inventory.json").write_text(json.dumps({"pages": {"1": row, "2": row}}))
            return page_extraction_service.flagged_pages({"id": "p1", "review_dir": folder, **record}, "equipment_appliances")

    def test_skipped_page_is_not_read_in_pass_two(self):
        self.assertEqual(self.flagged(**STARTED), [1])

    def test_old_job_unchanged(self):
        self.assertEqual(self.flagged(), [1, 2])



class OtherReadersTests(unittest.TestCase):
    """The provider's page groups and the weather pick's title-block lines keep only chosen pages; old jobs unchanged."""

    def groups(self, project):
        from backend import vision_extraction_service
        groups = [{"group_id": "plan_geometry", "pages": [{"page": 1}, {"page": 2}]}, {"group_id": "schedules", "pages": [{"page": 2}]}]
        with patch.object(vision_extraction_service, "select_page_groups", return_value=groups):
            return vision_extraction_service._available({}, {}, {}, project)

    def test_provider_groups(self):
        self.assertEqual(self.groups({"start_status": "started", "start_pages": [1]}),
                         [{"group_id": "plan_geometry", "pages": [{"page": 1}]}])
        self.assertEqual(len(self.groups({"id": "old"})), 2)
        self.assertEqual(len(self.groups(None)), 2)

    def clues(self, project):
        from backend import weather_pick_service
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": [
                {"page": 1, "structured_content": {"markdown": "PROJECT ADDRESS: 12 Smith St Pennant Hills"}},
                {"page": 2, "structured_content": {"markdown": "SITE ADDRESS: 99 Other Rd Hornsby NSW"}}]}}))
            return [row["text"] for row in weather_pick_service.clues(folder, project) if row["kind"] == "title block"]

    def test_weather_pick_lines(self):
        self.assertEqual(len(self.clues({"name": "x", "start_status": "started", "start_pages": [1]})), 1)
        self.assertEqual(len(self.clues({"name": "x"})), 2)


if __name__ == "__main__":
    unittest.main()
