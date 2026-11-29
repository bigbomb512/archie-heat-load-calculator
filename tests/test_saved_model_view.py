"""The checked workspace view is reusable only for the saved job state and rules."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import ai_preliminary_service as service, job_files
from backend.job_runner import BackgroundJob


class FakeWeb:
    @staticmethod
    def safe_link(path):
        return f"/artifact/{Path(path).name}"


class SavedModelViewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = {"id": "saved-view", "review_dir": str(self.root)}
        (self.root / "building_evidence.json").write_text('{"spaces": []}', encoding="utf-8")

    def cache(self):
        return json.loads((self.root / service.VIEW_CACHE_NAME).read_text(encoding="utf-8"))

    def test_a_saved_view_is_returned_while_no_file_changed(self):
        self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        saved = self.cache()
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["rules"], service.MODEL_RULES_VERSION)
        self.assertEqual(saved["signature"], [list(row) for row in job_files.signature(self.root)])
        with patch.object(service, "_response", side_effect=AssertionError("view rebuilt")):
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True), saved["view"])

    def test_any_changed_file_makes_the_server_build_the_view_again(self):
        self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        (self.root / "new_artifact.json").write_text('{"changed": true}', encoding="utf-8")
        with patch.object(service, "_response", return_value={"rebuilt": True}) as build:
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True),
                             {"rebuilt": True})
        build.assert_called_once_with(FakeWeb, self.project, "workspace", True)

    def test_a_view_saved_by_older_rules_is_ignored(self):
        self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        saved = self.cache()
        saved["rules"] = service.MODEL_RULES_VERSION - 1
        (self.root / service.VIEW_CACHE_NAME).write_text(json.dumps(saved), encoding="utf-8")
        with patch.object(service, "_response", return_value={"new_rules": True}) as build:
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True),
                             {"new_rules": True})
        build.assert_called_once_with(FakeWeb, self.project, "workspace", True)

    def test_a_view_is_not_saved_when_a_file_changes_while_it_is_built(self):
        changed = self.root / "building_evidence.json"

        def build(*_args):
            changed.write_text('{"spaces": [1]}', encoding="utf-8")
            return {"inconsistent": True}

        with patch.object(service, "_response", side_effect=build):
            self.assertFalse(service.save_workspace_view(FakeWeb, self.project))
        self.assertFalse((self.root / service.VIEW_CACHE_NAME).exists())

    def test_the_saved_view_equals_the_built_view(self):
        job = BackgroundJob("fixture_job.json", [("work", "Working")], "fixture", "Interrupted",
                            entry="tests.fixtures_job_worker:QUICK_JOB")
        def work(_web, _project_id, _step):
            (self.root / "ai_preliminary_run.json").write_text('{"status": "done"}', encoding="utf-8")
            return {}

        with patch.dict(os.environ, {"ARCHIE_JOB_WORKER": "1"}):
            record = job._create(self.project, {})
            job._run(FakeWeb, self.project, record["job_id"], {}, work)
        self.assertTrue((self.root / service.VIEW_CACHE_NAME).is_file())
        saved = service.get(FakeWeb, self.project, "workspace", check_freshness=True)
        built = service._response(FakeWeb, self.project, "workspace", True)
        self.assertEqual(json.dumps(saved, sort_keys=True), json.dumps(built, sort_keys=True))

    def test_a_changed_equipment_catalogue_is_not_served_from_a_saved_view(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        source_root = Path(temporary.name)
        catalogue = source_root / "data" / "equipment_catalogue.xlsx"
        catalogue.parent.mkdir()
        catalogue.write_bytes(b"first")
        with patch.object(service, "__file__", str(source_root / "backend" / "ai_preliminary_service.py")), \
                patch.object(service, "_view_code_stamp", return_value="code"), \
                patch.object(service, "_response", return_value={"saved": True}):
            self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
            catalogue.write_bytes(b"changed catalogue")
            with patch.object(service, "_response", return_value={"rebuilt": True}) as build:
                self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True),
                                 {"rebuilt": True})
            build.assert_called_once()

    def test_a_changed_project_record_is_not_served_from_a_saved_view(self):
        class ProjectWeb(FakeWeb):
            record = dict(self.project)

            @classmethod
            def project_by_id(cls, _project_id):
                return cls.record

        with patch.object(service, "_response", return_value={"saved": True}):
            self.assertTrue(service.save_workspace_view(ProjectWeb, self.project))
        ProjectWeb.record = {**self.project, "name": "Changed name"}
        with patch.object(service, "_response", return_value={"rebuilt": True}) as build:
            self.assertEqual(service.get(ProjectWeb, self.project, "workspace", check_freshness=True),
                             {"rebuilt": True})
        build.assert_called_once()

    def test_a_code_change_is_not_served_from_a_saved_view(self):
        with patch.object(service, "_view_code_stamp", return_value="original"), \
                patch.object(service, "_response", return_value={"saved": True}):
            self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        with patch.object(service, "_view_code_stamp", return_value="deployed"), \
                patch.object(service, "_response", return_value={"rebuilt": True}) as build:
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True),
                             {"rebuilt": True})
        build.assert_called_once()


if __name__ == "__main__":
    unittest.main()
