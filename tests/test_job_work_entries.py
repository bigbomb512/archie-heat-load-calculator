"""Job work entries can be called from a fresh worker process."""

import json
import importlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend import (calculation_service, drawing_tasks_service, new_job_service,
                     page_extraction_service, page_inventory_service,
                     page_preparation_service, phase1_supervisor_service,
                     skill_workflow_service)


class JobWorkEntryTests(unittest.TestCase):
    def test_every_job_names_its_entry(self):
        modules = (calculation_service, phase1_supervisor_service, drawing_tasks_service,
                   new_job_service, page_preparation_service, page_inventory_service,
                   page_extraction_service, skill_workflow_service)
        for module in modules:
            attribute = "_CONTROL" if module is skill_workflow_service else "_JOB"
            job = getattr(module, attribute)
            with self.subTest(module=module.__name__):
                self.assertEqual(job.entry, f"{module.__name__}:{attribute}")
                imported = importlib.import_module(job.entry.split(":", 1)[0])
                self.assertIs(getattr(imported, attribute), job)

    def test_no_job_stores_the_project_record_in_its_fields(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            pdf = root / "drawing.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            project = {"id": "p", "review_dir": folder, "pdf": str(pdf),
                       "owner_id": "private-owner", "memberships": ["private-member"]}

            class WebStub:
                def project_by_id(self, project_id):
                    return project

            web = WebStub()
            captured = {}

            def capture(module):
                def fake_start(_web, _project, fields, _work, **_kwargs):
                    captured[module.__name__] = fields
                    return {"job_id": "test"}
                return patch.object(module._JOB, "start", side_effect=fake_start)

            with capture(calculation_service):
                calculation_service.start(web, project, {"phase": "full"})
            with patch("backend.job_progress.stage_blocker", return_value=""), \
                    patch.object(phase1_supervisor_service, "source_fingerprint", return_value="source"), \
                    capture(phase1_supervisor_service):
                phase1_supervisor_service.start(web, project)
            with patch.object(drawing_tasks_service.ai_provider, "configured", return_value=True), \
                    capture(drawing_tasks_service):
                drawing_tasks_service.start(web, project)
            with patch.object(new_job_service._JOB, "status", return_value={}), \
                    patch.object(page_preparation_service, "status", return_value={}), \
                    patch.object(new_job_service, "status", return_value={}), \
                    capture(new_job_service):
                new_job_service.start(web, project)
            with capture(page_preparation_service):
                page_preparation_service.start(web, project, {"pages": [{"page": 1}]})
            with patch.object(page_inventory_service, "enabled", return_value=True), \
                    patch.object(page_inventory_service, "_provider", return_value=object()), \
                    capture(page_inventory_service):
                page_inventory_service.start(web, project)
            (root / page_inventory_service.RESULT_FILE).write_text('{"pages": {"1": {}}}')
            with patch.object(page_inventory_service, "_provider", return_value=object()), \
                    capture(page_extraction_service):
                page_extraction_service.start(web, project)

            self.assertEqual(len(captured), 7)
            for module_name, fields in captured.items():
                with self.subTest(module=module_name):
                    self.assertNotIn("project", fields)
                    json.dumps(fields)

    def test_every_job_has_a_module_level_run_job_using_only_its_fields(self):
        modules = (calculation_service, phase1_supervisor_service, drawing_tasks_service,
                   new_job_service, page_preparation_service, page_inventory_service,
                   page_extraction_service)
        for module in modules:
            with self.subTest(module=module.__name__):
                self.assertTrue(callable(module.run_job))

        with TemporaryDirectory() as folder:
            project = {"id": "p", "review_dir": folder}

            class WebStub:
                def project_by_id(self, project_id):
                    return project

            web = WebStub()
            with patch.object(calculation_service._JOB, "start", side_effect=lambda *args, **kwargs: (args[2], args[3])):
                fields, work = calculation_service.start(
                    web, project, {"phase": "full", "reviewer": "QA", "include": {"room-a": False}})
            self.assertEqual(fields["include"], {"room-a": False})
            self.assertEqual(fields["reviewer"], "QA")

            with patch("backend.job_progress.stage_blocker", return_value=""), \
                    patch.object(phase1_supervisor_service, "source_fingerprint", return_value="source"), \
                    patch.object(phase1_supervisor_service._JOB, "start", side_effect=lambda *args, **kwargs: (args[2], args[3])):
                fields, work = phase1_supervisor_service.start(web, project)
            json.dumps(fields)

            with patch.object(drawing_tasks_service.ai_provider, "configured", return_value=True), \
                    patch.object(drawing_tasks_service._JOB, "start", side_effect=lambda *args, **kwargs: (args[2], args[3])):
                fields, work = drawing_tasks_service.start(web, project)
            json.dumps(fields)


if __name__ == "__main__":
    unittest.main()
