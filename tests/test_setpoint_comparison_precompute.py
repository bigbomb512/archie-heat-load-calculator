"""The setpoint comparison is worked out when a full load is saved, not on the Report page's first view (Task 3.5:
the comparison took about 15 s on the sample house and its section said "Loading…" all that time)."""

import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from backend import ai_preliminary_service, job_runner, setpoint_comparison_service as service
from backend.job_runner import BackgroundJob
from tests.test_setpoint_comparison_service import comparison, report


class SavingAResultSchedulesThePrecompute(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = {"id": "house", "review_dir": str(self.root)}
        self.hooks = [mock.patch("backend.fingerprint_cache.warm"),
                      mock.patch.object(ai_preliminary_service, "save_workspace_view"),
                      mock.patch("backend.job_service._saved_result_facts"),
                      mock.patch("backend.calculation_service.maybe_start_phase1")]
        for hook in self.hooks:
            hook.start()
            self.addCleanup(hook.stop)

    def finish(self, file_name, fields, work=lambda *_: {}, worker="1"):
        job = BackgroundJob(file_name, [("work", "Working")], "fixture", "Interrupted")
        with mock.patch.dict(os.environ, {"ARCHIE_JOB_WORKER": worker}), \
                mock.patch.object(service, "precompute_in_background") as precompute:
            record = job._create(self.project, fields)
            job._run(None, self.project, record["job_id"], fields, work)
        return precompute

    def test_a_finished_full_load_schedules_the_comparison(self):
        precompute = self.finish("calculation_job.json", {"phase": "full"})
        precompute.assert_called_once_with(self.project)

    def test_it_is_scheduled_after_the_view_is_saved(self):
        """Fix wave C ruling (finding B): the comparison was started alongside the view save and competed with it, so the
        page's wait for the new figures could run out. It now starts once the view is saved. Before: ["comparison",
        "view"]."""
        order = []
        ai_preliminary_service.save_workspace_view.side_effect = lambda *_: order.append("view")
        job = BackgroundJob("calculation_job.json", [("work", "Working")], "fixture", "Interrupted")
        with mock.patch.dict(os.environ, {"ARCHIE_JOB_WORKER": "1"}), \
                mock.patch.object(service, "precompute_in_background", side_effect=lambda *_: order.append("comparison")):
            record = job._create(self.project, {"phase": "full"})
            job._run(None, self.project, record["job_id"], {"phase": "full"}, lambda *_: {})
        self.assertEqual(order, ["view", "comparison"])

    def test_only_a_finished_full_load_schedules_it(self):
        self.finish("calculation_job.json", {"phase": "phase1_base_room"}).assert_not_called()
        self.finish("drawing_tasks_job.json", {}).assert_not_called()

        def fail(*_):
            raise ValueError("No room has an area yet.")

        self.finish("calculation_job.json", {"phase": "full"}, work=fail).assert_not_called()

    def test_a_failing_schedule_does_not_fail_the_saved_load(self):
        job = BackgroundJob("calculation_job.json", [("work", "Working")], "fixture", "Interrupted")
        with mock.patch.dict(os.environ, {"ARCHIE_JOB_WORKER": "1"}), \
                mock.patch.object(service, "precompute_in_background", side_effect=OSError("no fork")), \
                mock.patch.object(job_runner.traceback, "print_exc"):
            record = job._create(self.project, {"phase": "full"})
            job._run(None, self.project, record["job_id"], {"phase": "full"}, lambda *_: {})
        self.assertEqual(job_runner.read_json(job.path(self.project))["status"], "done")


class TheSavedComparisonKeepsTheSavedView(unittest.TestCase):
    def test_saving_the_comparison_does_not_make_the_saved_view_out_of_date(self):
        """The view never reads the comparison; a comparison saved during or after the view save mustn't discard it."""
        with tempfile.TemporaryDirectory() as folder:
            project = {"id": "house", "review_dir": folder}
            (Path(folder) / "building_evidence.json").write_text('{"spaces": []}', encoding="utf-8")
            web = type("Web", (), {"safe_link": staticmethod(lambda path: str(path))})
            self.assertTrue(ai_preliminary_service.save_workspace_view(web, project))
            saved = json.loads((Path(folder) / ai_preliminary_service.VIEW_CACHE_NAME).read_text())["view"]
            (Path(folder) / service.CACHE_NAME).write_text('{"version": 1}', encoding="utf-8")
            with mock.patch.object(ai_preliminary_service, "_response", side_effect=AssertionError("view rebuilt")):
                self.assertEqual(ai_preliminary_service.get(web, project, "workspace", check_freshness=True), saved)


class PrecomputeRunsInItsOwnProcess(unittest.TestCase):
    def test_it_starts_a_detached_process_that_records_no_job(self):
        """Not a *_job.json run: a live job process makes the job "busy" and the pages would wait for the saved view."""
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(service.subprocess, "Popen") as popen:
            service.precompute_in_background({"id": "house", "review_dir": folder})
            command = popen.call_args.args[0]
            self.assertEqual(command[:3], [sys.executable, "-m", "backend.setpoint_comparison_service"])
            self.assertIn(folder, command)
            self.assertTrue(popen.call_args.kwargs.get("start_new_session"))
            self.assertEqual(list(Path(folder).glob("*_job.json")), [])

    def test_the_process_saves_the_comparison_the_page_then_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            project = {"id": "house", "review_dir": folder}
            paths = ai_preliminary_service._paths(project)
            base = report()
            paths["report"].write_text(json.dumps(base))
            paths["current_set"].write_text(json.dumps({"input_fingerprint": "set-a"}))
            with mock.patch.object(service.setpoint_comparison, "compare", return_value=comparison(base)) as compare:
                service.main(["--review-dir", folder])
                self.assertEqual(compare.call_count, 1)
                self.assertEqual(service.get(project)["status"], "calculated")
                self.assertEqual(compare.call_count, 1)


class AViewDuringThePrecomputeWaitsForIt(unittest.TestCase):
    def test_the_page_waits_for_the_running_precompute_instead_of_calculating_again(self):
        with tempfile.TemporaryDirectory() as folder:
            project = {"id": "house", "review_dir": folder}
            paths = ai_preliminary_service._paths(project)
            base = report()
            paths["report"].write_text(json.dumps(base))
            paths["current_set"].write_text(json.dumps({"input_fingerprint": "set-a"}))
            with mock.patch.object(service.setpoint_comparison, "compare", return_value=comparison(base)):
                expected = service.get(project)
            (Path(folder) / service.CACHE_NAME).rename(Path(folder) / "saved.json")
            # Another process (the precompute) holds the comparison's file lock and saves it a moment later.
            handle = (Path(folder) / service.LOCK_NAME).open("a+b")
            fcntl.flock(handle, fcntl.LOCK_EX)

            def finish():
                time.sleep(0.3)
                (Path(folder) / "saved.json").rename(Path(folder) / service.CACHE_NAME)
                fcntl.flock(handle, fcntl.LOCK_UN)
                handle.close()

            threading.Thread(target=finish).start()
            with mock.patch.object(service.setpoint_comparison, "compare", side_effect=AssertionError("calculated twice")):
                self.assertEqual(service.get(project), expected)


if __name__ == "__main__":
    unittest.main()


class AHungPrecomputeHoldsNothingUp(unittest.TestCase):
    """Fix wave C, finding C: the comparison's file lock had no deadline, so a hung precompute process would hang the
    Report's comparison request and the report package (get(full=True)) with it."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = temporary.name
        self.project = {"id": "house", "review_dir": self.folder}
        paths = ai_preliminary_service._paths(self.project)
        self.base = report()
        paths["report"].write_text(json.dumps(self.base))
        paths["current_set"].write_text(json.dumps({"input_fingerprint": "set-a"}))
        # The hung precompute: another holder of the comparison's file lock that never lets go.
        handle = (Path(self.folder) / service.LOCK_NAME).open("a+b")
        fcntl.flock(handle, fcntl.LOCK_EX)
        self.addCleanup(handle.close)
        wait = mock.patch.object(service, "LOCK_WAIT_S", 0.3)
        wait.start()
        self.addCleanup(wait.stop)

    def run_with_limit(self, call):
        result = {}
        thread = threading.Thread(target=lambda: result.setdefault("value", call()), daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "still waiting for the lock")
        return result["value"]

    def test_the_page_gets_a_plain_not_ready_reason(self):
        with mock.patch.object(service.setpoint_comparison, "compare", side_effect=AssertionError("worked out twice")):
            answer = self.run_with_limit(lambda: service.get(self.project))
        self.assertEqual(answer["status"], "not_calculated")
        self.assertIn("still being worked out", answer["reason"])

    def test_the_report_package_works_it_out_itself(self):
        with mock.patch.object(service.setpoint_comparison, "compare", return_value=comparison(self.base)) as compare:
            answer = self.run_with_limit(lambda: service.get(self.project, full=True))
        self.assertEqual(answer, comparison(self.base))
        compare.assert_called_once()


class ThePrecomputeProcessEnds(unittest.TestCase):
    def test_the_process_has_a_time_limit(self):
        """A hung precompute is ended by the system (SIGALRM's default action), which also lets go of its file lock."""
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(service.signal, "alarm") as alarm, \
                mock.patch.object(service.os, "nice"), mock.patch.object(service, "get"):
            with mock.patch.object(sys, "argv", ["setpoint_comparison_service", "--review-dir", folder]):
                service.main()
        alarm.assert_called_once_with(service.PRECOMPUTE_TIMEOUT_S)

    def test_each_run_starts_a_new_log(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(service.subprocess, "Popen"):
            log = Path(folder) / service.LOG_NAME
            log.write_text("an earlier run's output\n" * 1000)
            service.precompute_in_background({"id": "house", "review_dir": folder})
            self.assertEqual(log.read_text(), "")
