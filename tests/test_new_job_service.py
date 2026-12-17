import tempfile
import threading
import time
import unittest
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import new_job_service


def _wait_until_finished(web, project, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        job = new_job_service._JOB.status(new_job_service._with_folder(web, project))
        if job.get("status") not in {"queued", "running"}:
            return job
        time.sleep(0.02)
    raise AssertionError("the new-job run did not finish")


class NewJobServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.projects = {"p1": {"id": "p1", "name": "Shop fit-out.pdf", "analysed": False}}
        self.analysed = threading.Event()
        sheets = [{"page": 1, "type": "cover", "relevant": False, "selected_by_default": False},
                  {"page": 2, "type": "floor_plan", "plan_role": "main_floor_plan", "relevant": True},
                  {"page": 3, "type": "reflected_ceiling_plan", "relevant": True},
                  {"page": 4, "type": "elevation", "relevant": False, "selected_by_default": True}]

        def analyse_project(project):
            self.projects[project["id"]] = {**project, "analysed": True, "packet": "packet.json",
                                            "review_dir": str(Path(self.tmp.name) / project["id"]), "pages": 4}
            self.analysed.set()
            return self.projects[project["id"]]

        self.web = SimpleNamespace(
            WEB_REVIEW=self.tmp.name,
            project_by_id=lambda project_id: dict(self.projects[project_id]),
            analyse_project=analyse_project,
            analysis_response=lambda project: {"sheets": sheets},
            awaiting_start=lambda project: project.get("start_status") == "awaiting_start")

    def test_failed_preparation_resumes_saved_page_choices_even_when_a_packet_exists(self):
        root = Path(self.tmp.name) / "p1"
        root.mkdir()
        saved = [{"page": 3, "decision": "Keep as reference", "note": "Selected previously"}]
        (root / "reviewed_decisions.json").write_text(json.dumps({"pages": saved}))
        self.projects["p1"].update(review_dir=str(root), reasoning_packet="prepared")
        state = {"status": "failed", "error": "Checks stopped"}
        def start(web, project, data):
            self.assertEqual(data["pages"], saved)
            state.update(status="running")
            return state
        with patch.object(new_job_service.page_preparation_service, "status", side_effect=lambda *args: dict(state)), \
                patch.object(new_job_service.page_preparation_service, "start", side_effect=start) as prepare:
            result = new_job_service.start(self.web, self.projects["p1"], {"action": "resume"})
        prepare.assert_called_once()
        self.assertEqual(result["state"], "running")

    def test_restart_during_preparation_keeps_the_users_page_choice(self):
        # The server restarted while preparation was still saving the page choice (no reviewed_decisions.json yet):
        # the interrupted run's own page rows (the user's skips from Start) are used again, not the default pages.
        root = Path(self.tmp.name) / "p1"
        root.mkdir()
        self.projects["p1"].update(review_dir=str(root), start_status="started")
        rows = [{"page": 2, "detected_type": "floor_plan", "decision": "Confirm as floor plan", "scale_confirmed": False, "note": ""},
                {"page": 3, "detected_type": "reflected_ceiling_plan", "decision": "Discard", "scale_confirmed": False, "note": ""}]
        state = {"status": "interrupted", "error": "Preparing the pages stopped", "page_rows": rows}
        sent = []
        with patch.object(new_job_service.page_preparation_service, "status", side_effect=lambda *args: dict(state)), \
                patch.object(new_job_service.page_preparation_service, "start",
                             side_effect=lambda web, project, data: sent.append(data) or {}):
            new_job_service.start(self.web, self.projects["p1"], {"action": "resume"})
        self.assertEqual([data["pages"] for data in sent], [rows])

    def test_restart_during_preparation_of_an_old_job_still_uses_the_default_pages(self):
        # A job from before the check screen (no start_status) resumes with the default pages, as it always did.
        root = Path(self.tmp.name) / "p1"
        root.mkdir()
        self.projects["p1"].update(review_dir=str(root))
        self.projects["p1"].pop("start_status", None)
        rows = [{"page": 2, "detected_type": "floor_plan", "decision": "Confirm as floor plan", "scale_confirmed": False, "note": ""}]
        state = {"status": "interrupted", "error": "Preparing the pages stopped", "page_rows": rows}
        sent = []
        with patch.object(new_job_service.page_preparation_service, "status", side_effect=lambda *args: dict(state)), \
                patch.object(new_job_service.page_preparation_service, "start",
                             side_effect=lambda web, project, data: sent.append(data) or {}):
            new_job_service.start(self.web, self.projects["p1"], {"action": "resume"})
        self.assertEqual([data["pages"] for data in sent], [new_job_service.default_pages(self.web, self.projects["p1"])])

    def test_default_pages_follow_the_workspace_choice(self):
        pages = new_job_service.default_pages(self.web, self.projects["p1"])
        self.assertEqual([(row["page"], row["decision"]) for row in pages],
                         [(2, "Confirm as floor plan"), (3, "Confirm as RCP"), (4, "Keep as reference")])

    def test_run_job_without_project_uses_the_new_jobs_folder(self):
        expected = str(Path(self.tmp.name) / "p1")

        def analyse(project):
            self.assertEqual(project["review_dir"], expected)
            self.projects["p1"] = {**project, "analysed": True, "packet": "packet.json",
                                    "reasoning_packet": "prepared"}

        self.web.analyse_project = analyse
        result = new_job_service.run_job(self.web, "p1", lambda _step: None, {}, project=None)
        self.assertEqual(result, {})
        self.assertTrue(Path(expected).is_dir())

    def test_start_reads_the_pdf_then_prepares_the_default_pages(self):
        with patch.object(new_job_service.page_preparation_service, "start",
                          return_value={"job_id": "prep-1"}) as prepare, \
             patch.object(new_job_service.page_preparation_service, "status", return_value={"status": "none"}):
            new_job_service.start(self.web, self.projects["p1"])
            job = _wait_until_finished(self.web, self.projects["p1"])
        self.assertTrue(self.analysed.is_set())
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["preparation_job_id"], "prep-1")
        sent = prepare.call_args.args[2]
        self.assertEqual([row["page"] for row in sent["pages"]], [2, 3, 4])
        self.assertEqual(sent["requested_by"], "New job")

    def test_an_analysed_job_is_not_read_again_and_a_prepared_one_is_left_alone(self):
        self.projects["p1"] = {**self.projects["p1"], "analysed": True, "packet": "packet.json"}
        with patch.object(new_job_service.page_preparation_service, "start", return_value={}) as prepare, \
             patch.object(new_job_service.page_preparation_service, "status", return_value={"status": "none"}):
            new_job_service.start(self.web, self.projects["p1"])
            _wait_until_finished(self.web, self.projects["p1"])
            self.assertFalse(self.analysed.is_set())
            self.assertEqual(prepare.call_count, 1)
            ready = {**self.projects["p1"], "reasoning_packet": "packet.json"}
            result = new_job_service.start(self.web, ready)
        self.assertEqual(prepare.call_count, 1)
        self.assertEqual((result["state"], result["drawings_ready"]), ("done", True))

    def test_a_failed_reading_is_reported_with_its_reason(self):
        def broken(project):
            raise RuntimeError("The PDF could not be opened.")
        self.web.analyse_project = broken
        with patch.object(new_job_service.page_preparation_service, "status", return_value={"status": "none"}):
            new_job_service.start(self.web, self.projects["p1"])
            _wait_until_finished(self.web, self.projects["p1"])
            result = new_job_service.status(self.web, self.projects["p1"])
        self.assertEqual(result["state"], "failed")
        self.assertIn("could not be opened", result["error"])

    def test_status_says_running_while_page_preparation_runs(self):
        with patch.object(new_job_service.page_preparation_service, "status",
                          return_value={"status": "running", "step_label": "Preparing the drawings"}):
            result = new_job_service.status(self.web, {**self.projects["p1"], "analysed": True, "packet": "p"})
        self.assertEqual((result["state"], result["step_label"]), ("running", "Preparing the drawings"))

    def _recording_web(self):
        calls = []
        original = self.web.analyse_project

        def analyse(project, start_ai=True):
            calls.append(start_ai)
            return original(project)

        self.web.analyse_project = analyse
        return calls

    def test_awaiting_job_reads_pdf_without_ai(self):
        calls = self._recording_web()
        self.projects["p1"]["start_status"] = "awaiting_start"
        with patch.object(new_job_service.page_preparation_service, "start") as prepare:
            result = new_job_service.run_job(self.web, "p1", lambda _step: None, {}, project=self.projects["p1"])
        self.assertEqual(calls, [False])
        prepare.assert_not_called()
        self.assertEqual(result, {"awaiting_start": True})

    def test_old_job_without_start_status_runs_as_before(self):
        calls = self._recording_web()
        with patch.object(new_job_service.page_preparation_service, "start", return_value={"job_id": "prep-1"}) as prepare:
            result = new_job_service.run_job(self.web, "p1", lambda _step: None, {}, project=self.projects["p1"])
        self.assertEqual(calls, [True])
        self.assertEqual([row["page"] for row in prepare.call_args.args[2]["pages"]], [2, 3, 4])
        self.assertEqual(result, {"preparation_job_id": "prep-1"})

    def test_status_reports_awaiting_start_only_for_held_jobs(self):
        with patch.object(new_job_service.page_preparation_service, "status", return_value={"status": "none"}):
            old = new_job_service.status(self.web, self.projects["p1"])
            held = new_job_service.status(self.web, {**self.projects["p1"], "start_status": "awaiting_start"})
        self.assertIs(old["awaiting_start"], False)
        self.assertIs(held["awaiting_start"], True)

    def test_interrupted_local_read_restarts_local_read_only(self):
        calls = self._recording_web()
        project = {**self.projects["p1"], "start_status": "awaiting_start"}
        self.projects["p1"] = project
        folder = new_job_service._with_folder(self.web, project)
        Path(folder["review_dir"]).mkdir(parents=True, exist_ok=True)
        new_job_service._JOB.path(folder).write_text(json.dumps({"job_id": "old", "status": "running"}))
        with patch.object(new_job_service.page_preparation_service, "start") as prepare, \
             patch.object(new_job_service.page_preparation_service, "status", return_value={"status": "none"}):
            self.assertEqual(new_job_service.status(self.web, project)["state"], "failed")
            new_job_service.start(self.web, project, {"action": "retry"})
            job = _wait_until_finished(self.web, project)
        self.assertEqual(job["status"], "done")
        self.assertEqual(calls, [False])
        prepare.assert_not_called()

    def test_upload_marks_new_job_awaiting_start(self):
        from backend import web_app
        saved = []
        with tempfile.TemporaryDirectory() as uploads, \
             patch.object(web_app, "read_pdf_upload", return_value=("plan.pdf", b"%PDF-1.4")), \
             patch.object(web_app, "UPLOADS", Path(uploads)), \
             patch.object(web_app, "pdf_page_count", return_value=3), \
             patch.object(web_app, "update_project", side_effect=saved.append):
            web_app.api_upload(SimpleNamespace())
        self.assertEqual(saved[0]["start_status"], "awaiting_start")
        self.assertTrue(web_app.awaiting_start(saved[0]))
        self.assertFalse(web_app.awaiting_start({"id": "old"}))


if __name__ == "__main__":
    unittest.main()
