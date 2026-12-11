import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import calculation_service, job_deletion_service, security, web_app


class JobDeletionTests(unittest.TestCase):
    """Deleting a job removes its record, folder and PDF, and only those; every refusal leaves everything in place."""

    def setUp(self):
        self._directory = TemporaryDirectory()
        self.root = Path(self._directory.name)
        self.output = self.root / "output"
        for name in ("web_review", "uploads", "backups"):
            (self.output / name).mkdir(parents=True)
        self.registry = self.output / "web_projects.json"
        self.patches = [patch.object(web_app, "ROOT", self.root), patch.object(web_app, "PROJECTS_FILE", self.registry)]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self._directory.cleanup()

    def job(self, project_id, archived=True, review_dir=None, pdf=None):
        folder = Path(review_dir) if review_dir else self.output / "web_review" / project_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "packet.json").write_text("{}")
        source = Path(pdf) if pdf else self.output / "uploads" / f"{project_id}.pdf"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b"%PDF-1.4")
        return {"id": project_id, "name": f"{project_id}.pdf", "archived": archived, "review_dir": str(folder),
                "pdf": str(source)}

    def save(self, *jobs):
        self.registry.write_text(json.dumps({job["id"]: job for job in jobs}))

    def delete(self, project_id, confirm=None):
        return job_deletion_service.delete_job(web_app, project_id, project_id if confirm is None else confirm)

    def test_deletes_record_folder_and_pdf_and_keeps_other_jobs_and_backups(self):
        gone, other = self.job("house-1794567651"), self.job("cafe-1790000000")
        backup = self.output / "backups" / "house-1794567651-before-retrace"
        backup.mkdir()
        self.save(gone, other)
        result = self.delete("house-1794567651")
        self.assertEqual(list(web_app.load_projects()), ["cafe-1790000000"])
        self.assertFalse(Path(gone["review_dir"]).exists())
        self.assertFalse(Path(gone["pdf"]).exists())
        self.assertTrue(Path(other["review_dir"]).is_dir())
        self.assertTrue(Path(other["pdf"]).is_file())
        self.assertTrue(backup.is_dir())
        self.assertEqual(result["backups_kept"], [str(backup)])
        self.assertEqual(len(result["removed"]), 2)
        self.assertEqual((result["kept_shared"], result["kept_outside"]), ([], []))

    def assert_untouched(self, job):
        self.assertIn(job["id"], web_app.load_projects())
        self.assertTrue(Path(job["review_dir"]).is_dir())
        self.assertTrue(Path(job["pdf"]).is_file())

    def test_refuses_an_active_job(self):
        job = self.job("one", archived=False)
        self.save(job)
        with self.assertRaisesRegex(ValueError, "Archive the job"):
            self.delete("one")
        self.assert_untouched(job)

    def test_refuses_without_the_confirming_id(self):
        job = self.job("one")
        self.save(job)
        for confirm in ("", "other", "ONE"):
            with self.assertRaisesRegex(ValueError, "Confirm the delete"):
                self.delete("one", confirm)
        self.assert_untouched(job)

    def test_refuses_an_unknown_job(self):
        self.save(self.job("one"))
        with self.assertRaisesRegex(ValueError, "not found"):
            self.delete("missing")

    def test_refuses_while_work_is_running(self):
        job = self.job("one")
        self.save(job)
        with patch.object(job_deletion_service, "running_work", return_value=["the load calculation"]):
            with self.assertRaisesRegex(ValueError, "while the load calculation is running"):
                self.delete("one")
        self.assert_untouched(job)

    def test_a_running_calculation_is_detected(self):
        job = self.job("one")
        self.assertEqual(job_deletion_service.running_work(job), [])
        path = calculation_service._JOB.path(job)
        path.write_text(json.dumps({"status": "running", "pid": os.getpid()}))
        key = calculation_service._JOB.key(job)
        calculation_service._JOB.running.add(key)
        try:
            self.assertIn("the load calculation", job_deletion_service.running_work(job))
        finally:
            calculation_service._JOB.running.discard(key)
        # A run left 'running' by a stopped server is interrupted, not running: it doesn't block the delete.
        self.assertEqual(job_deletion_service.running_work(job), [])

    def test_keeps_a_folder_or_pdf_another_job_uses(self):
        first = self.job("first")
        second = {**self.job("second"), "review_dir": first["review_dir"], "pdf": first["pdf"]}
        self.save(first, second)
        result = self.delete("first")
        self.assertEqual(list(web_app.load_projects()), ["second"])
        self.assertTrue(Path(first["review_dir"]).is_dir())
        self.assertTrue(Path(first["pdf"]).is_file())
        self.assertEqual(sorted(result["kept_shared"]),
                         sorted([str(Path(first["review_dir"]).resolve()), str(Path(first["pdf"]).resolve())]))
        self.assertEqual(result["removed"], [])

    def test_never_removes_files_outside_archies_folders(self):
        elsewhere = self.root / "elsewhere"
        job = self.job("one", review_dir=elsewhere / "one", pdf=elsewhere / "one.pdf")
        nested = self.job("two", review_dir=self.output / "web_review" / "deeper" / "two")
        self.save(job, nested)
        result = self.delete("one")
        self.assertTrue((elsewhere / "one").is_dir())
        self.assertTrue((elsewhere / "one.pdf").is_file())
        self.assertEqual(result["kept_outside"], [job["review_dir"], job["pdf"]])
        result = self.delete("two")
        self.assertTrue(Path(nested["review_dir"]).is_dir())
        self.assertEqual(result["kept_outside"], [nested["review_dir"]])
        self.assertEqual(result["removed"], [str(Path(nested["pdf"]).resolve())])

    def test_only_the_owner_can_delete(self):
        job = {**self.job("one"), "owner_id": "owner", "memberships": [{"user_id": "editor", "role": "editor"}]}
        self.save(job)
        def request(subject):
            identity = security.Identity(subject=subject, development=False)
            return SimpleNamespace(_identity=lambda: identity, body={"project_id": "one", "confirm": "one"})
        with patch.object(web_app, "read_json_body", side_effect=lambda request: request.body):
            with self.assertRaises(security.SecurityError):
                web_app.api_delete_job(request("editor"))
            self.assert_untouched(job)
            self.assertTrue(web_app.api_delete_job(request("owner"))["deleted"])
        self.assertEqual(web_app.load_projects(), {})


if __name__ == "__main__":
    unittest.main()
