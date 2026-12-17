"""The checked workspace view is reusable only for the saved job state and rules."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import ai_preliminary_service as service, job_files, job_plan_service, job_runner, job_service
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

    def test_a_job_file_progress_write_does_not_invalidate_the_saved_view(self):
        path = self.root / "calculation_job.json"
        path.write_text('{"status": "queued"}', encoding="utf-8")
        self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        saved = self.cache()["view"]
        path.write_text('{"status": "done", "step": "finished"}', encoding="utf-8")
        with patch.object(service, "_response", side_effect=AssertionError("view rebuilt")):
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True), saved)

    def test_a_supervisor_result_change_does_invalidate_the_saved_view(self):
        path = self.root / "phase1_supervisor_job.json"
        path.write_text('{"status": "running"}', encoding="utf-8")
        self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        path.write_text('{"status": "done", "result_fingerprint": "changed"}', encoding="utf-8")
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

    def test_a_worker_finishes_if_a_post_run_cache_refresh_fails(self):
        job = BackgroundJob("fixture_job.json", [("work", "Working")], "fixture", "Interrupted")
        for failed_hook in ("warm", "save_workspace_view", "_saved_result_facts"):
            with self.subTest(failed_hook=failed_hook):
                with patch.dict(os.environ, {"ARCHIE_JOB_WORKER": "1"}), \
                        patch("backend.fingerprint_cache.warm") as warm, \
                        patch.object(service, "save_workspace_view") as save, \
                        patch.object(job_service, "_saved_result_facts") as facts, \
                        patch.object(job_runner.traceback, "print_exc") as log:
                    {"warm": warm, "save_workspace_view": save,
                     "_saved_result_facts": facts}[failed_hook].side_effect = RuntimeError("cache failed")
                    record = job._create(self.project, {})
                    job._run(FakeWeb, self.project, record["job_id"], {}, lambda *_: {})
                self.assertEqual(job_runner.read_json(job.path(self.project))["status"], "done")
                save.assert_called_once_with(FakeWeb, self.project)
                facts.assert_called_once_with(self.root)
                log.assert_called_once()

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
        ProjectWeb.record = {**self.project, "review_dir": str(self.root / "moved")}
        with patch.object(service, "_response", return_value={"rebuilt": True}) as build:
            self.assertEqual(service.get(ProjectWeb, self.project, "workspace", check_freshness=True),
                             {"rebuilt": True})
        build.assert_called_once()

    def test_a_bookkeeping_change_to_the_project_record_keeps_the_saved_view(self):
        class ProjectWeb(FakeWeb):
            record = dict(self.project)

            @classmethod
            def project_by_id(cls, _project_id):
                return cls.record

        with patch.object(service, "_response", return_value={"saved": True}):
            self.assertTrue(service.save_workspace_view(ProjectWeb, self.project))
        ProjectWeb.record = {**self.project, "updated_at": "later"}
        with patch.object(service, "_response", side_effect=AssertionError("view rebuilt")):
            self.assertEqual(service.get(ProjectWeb, self.project, "workspace", check_freshness=True),
                             {"saved": True})

    def test_a_code_change_is_not_served_from_a_saved_view(self):
        with patch.object(service, "_view_code_stamp", return_value="original"), \
                patch.object(service, "_response", return_value={"saved": True}):
            self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        with patch.object(service, "_view_code_stamp", return_value="deployed"), \
                patch.object(service, "_response", return_value={"rebuilt": True}) as build:
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True),
                             {"rebuilt": True})
        build.assert_called_once()

    def test_status_returns_the_saved_view_marked_updating_while_another_process_runs_a_job(self):
        project = {**self.project, "reasoning_packet": "confirmed"}
        self.assertTrue(service.save_workspace_view(FakeWeb, project))
        saved = self.cache()["view"]
        (self.root / "calculation_job.json").write_text(
            json.dumps({"status": "running", "worker_pid": os.getpid() + 1}), encoding="utf-8")
        with patch.object(job_runner, "_process_alive", return_value=True), \
                patch.object(service, "_response", side_effect=AssertionError("view rebuilt")):
            self.assertEqual(service.get(FakeWeb, project, "workspace", check_freshness=True,
                                         while_running="saved"), {**saved, "view_updating": True})
            with service.status_poll():
                self.assertIn("rooms", job_service.status(FakeWeb, project))

    def test_a_report_built_while_a_job_runs_uses_a_fresh_view(self):
        project = {**self.project, "reasoning_packet": "confirmed"}
        (self.root / "calculation_job.json").write_text(
            json.dumps({"status": "running", "worker_pid": os.getpid() + 1}), encoding="utf-8")
        with patch.object(job_runner, "_process_alive", return_value=True):
            self.assertTrue(service.save_workspace_view(FakeWeb, project))
        with patch.object(job_runner, "_process_alive", return_value=True), \
                patch.object(service, "_response", return_value={"room_scope": {}}) as build:
            job_plan_service.get(FakeWeb, project)
        build.assert_called_once_with(FakeWeb, project, "workspace", True)

    def test_the_status_poll_returns_the_saved_view_while_a_job_runs(self):
        project = {**self.project, "reasoning_packet": "confirmed"}
        self.assertTrue(service.save_workspace_view(FakeWeb, project))
        saved = self.cache()["view"]
        (self.root / "calculation_job.json").write_text(
            json.dumps({"status": "running", "worker_pid": os.getpid() + 1}), encoding="utf-8")
        with patch.object(job_runner, "_process_alive", return_value=True), \
                patch.object(service, "_response", side_effect=AssertionError("view rebuilt")) as build:
            with service.status_poll():
                view = service.get(FakeWeb, project, "workspace", check_freshness=True)
        self.assertEqual(view, {**saved, "view_updating": True})
        build.assert_not_called()

    def test_actions_still_build_the_view_while_a_job_runs(self):
        self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        (self.root / "calculation_job.json").write_text(
            json.dumps({"status": "running", "worker_pid": os.getpid() + 1}), encoding="utf-8")
        with patch.object(job_runner, "_process_alive", return_value=True), \
                patch.object(service, "_response", return_value={"rebuilt": True}) as build:
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True),
                             {"rebuilt": True})
        build.assert_called_once_with(FakeWeb, self.project, "workspace", True)

    def test_no_saved_view_while_a_job_runs_builds_as_before(self):
        (self.root / "calculation_job.json").write_text(
            json.dumps({"status": "running", "worker_pid": os.getpid() + 1}), encoding="utf-8")
        with patch.object(job_runner, "_process_alive", return_value=True), \
                patch.object(service, "_response", return_value={"rebuilt": True}) as build:
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True,
                                         while_running="saved"), {"rebuilt": True})
        build.assert_called_once_with(FakeWeb, self.project, "workspace", True)

    def test_a_worker_step_change_refreshes_the_saved_view_at_most_every_30_s(self):
        job = BackgroundJob("fixture_job.json", [(key, key) for key in ("one", "two", "three", "four")],
                            "fixture", "Interrupted")
        clock = [0]
        refreshes = []

        def work(_web, _project_id, step):
            for second, key in ((10, "two"), (20, "three"), (41, "four"), (42, "four")):
                clock[0] = second
                step(key)
                refreshes.append((warm.call_count, save.call_count))
            return {}

        with patch.dict(os.environ, {"ARCHIE_JOB_WORKER": "1"}), \
                patch.object(job_runner.time, "monotonic", side_effect=lambda: clock[0]), \
                patch("backend.fingerprint_cache.warm", return_value=0) as warm, \
                patch.object(service, "save_workspace_view", return_value=True) as save:
            record = job._create(self.project, {})
            job._run(FakeWeb, self.project, record["job_id"], {}, work)
        self.assertEqual(refreshes, [(1, 1), (1, 1), (2, 2), (2, 2)])


class ViewOlderThanTheReportTests(unittest.TestCase):
    """Fix wave C, finding A: a saved view older than the calculation report is never served as the current figures,
    whatever is still running in the job folder. Pilot sequence: a range run writes assumption_range.json while the
    finished calculation's worker saves its view; the save gave up, the worker exited, the range kept the folder busy,
    and every status poll was served the old view as current for minutes."""

    ALIVE = 424242

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = {"id": "saved-view", "review_dir": str(self.root), "reasoning_packet": "confirmed"}
        (self.root / "building_evidence.json").write_text('{"spaces": []}', encoding="utf-8")
        alive = patch.object(job_runner, "_process_alive", side_effect=lambda pid: pid == self.ALIVE)
        alive.start()
        self.addCleanup(alive.stop)

    def job(self, name, status, pid):
        (self.root / name).write_text(json.dumps({"status": status, "pid": None, "worker_pid": pid}), encoding="utf-8")

    def old_view_then_new_report(self):
        """The view saved before the run, then the run's new report written after it."""
        self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        view = self.root / service.VIEW_CACHE_NAME
        os.utime(view, (view.stat().st_atime - 60, view.stat().st_mtime - 60))
        report = service._paths(self.project)["report"]
        report.write_text('{"included_scope_peak": {"final_design_total_kw": 15.22}}', encoding="utf-8")
        os.utime(report, (view.stat().st_mtime + 30, view.stat().st_mtime + 30))
        return json.loads(view.read_text(encoding="utf-8"))["view"]

    def test_a_range_write_while_the_view_is_saved_still_saves_it(self):
        """The view never reads the range (nor the Jobs list's and summary's own caches): writing one mustn't throw the
        finished calculation's view away."""
        for name in ("assumption_range.json", "job_summary_verdict.json", "job_list_load.json"):
            with self.subTest(name=name):
                (self.root / service.VIEW_CACHE_NAME).unlink(missing_ok=True)

                def build(*_args, name=name):
                    (self.root / name).write_text(json.dumps({"written": name}), encoding="utf-8")
                    return {"built": True}

                with patch.object(service, "_response", side_effect=build):
                    self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
                self.assertTrue((self.root / service.VIEW_CACHE_NAME).is_file())

    def test_the_status_poll_never_serves_a_view_older_than_the_report_once_the_calculation_exited(self):
        old = self.old_view_then_new_report()
        self.job("calculation_job.json", "done", pid=2 ** 22 + 1)      # its worker exited without saving the view
        self.job("assumption_range_job.json", "running", pid=self.ALIVE)  # the range keeps the folder busy
        self.assertTrue(job_runner.folder_busy(self.root))
        from backend import calculation_service
        self.assertTrue(calculation_service.view_updating(self.project))
        with patch.object(service, "_response", return_value={"fresh": True}) as build:
            with service.status_poll():
                view = service.get(FakeWeb, self.project, "workspace", check_freshness=True)
        self.assertNotEqual(view, {**old, "view_updating": True})
        self.assertEqual(view, {"fresh": True})
        build.assert_called_once_with(FakeWeb, self.project, "workspace", True)
        # The poll saved the view it built: the figures are now current, and the next poll reads them.
        self.assertFalse(calculation_service.view_updating(self.project))
        with patch.object(service, "_response", side_effect=AssertionError("view rebuilt")):
            with service.status_poll():
                self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True),
                                 {"fresh": True, "view_updating": True})

    def test_view_updating_follows_the_view_and_report_not_any_process(self):
        from backend import calculation_service
        self.old_view_then_new_report()
        self.assertTrue(calculation_service.view_updating(self.project))   # no job record, no process at all
        self.assertTrue(service.save_workspace_view(FakeWeb, self.project))
        self.assertFalse(calculation_service.view_updating(self.project))

    def test_while_the_calculation_still_saves_its_view_the_poll_says_updating(self):
        old = self.old_view_then_new_report()
        self.job("calculation_job.json", "done", pid=self.ALIVE)
        from backend import calculation_service
        with patch.object(service, "_response", side_effect=AssertionError("view rebuilt beside the worker")):
            with service.status_poll():
                view = service.get(FakeWeb, self.project, "workspace", check_freshness=True)
        self.assertEqual(view, {**old, "view_updating": True})
        self.assertTrue(calculation_service.view_updating(self.project))

    def test_a_view_built_after_the_report_with_nothing_running_is_saved(self):
        """Nothing running and the view behind the report (the in-process server never saves one): the request that builds
        it saves it, so the summary can say the figures are current."""
        self.old_view_then_new_report()
        from backend import calculation_service
        self.assertTrue(calculation_service.view_updating(self.project))
        with patch.object(service, "_response", return_value={"fresh": True}):
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True), {"fresh": True})
        self.assertFalse(calculation_service.view_updating(self.project))

    def test_a_failed_calculation_with_a_live_pid_does_not_stop_the_rebuild(self):
        """Codex (fix wave C re-review): a calculation that failed never saves the new view, whatever process its record
        names is still alive (thread mode: the server's own pid; another server process). The poll builds it."""
        for status, field in (("failed", "pid"), ("failed", "worker_pid"), ("interrupted", "pid"), ("done", "pid")):
            with self.subTest(status=status, field=field):
                self.old_view_then_new_report()
                (self.root / "calculation_job.json").write_text(json.dumps(
                    {"status": status, "pid": None, "worker_pid": None, field: self.ALIVE}), encoding="utf-8")
                with patch.object(service, "_response", return_value={"fresh": True}):
                    with service.status_poll():
                        view = service.get(FakeWeb, self.project, "workspace", check_freshness=True)
                self.assertEqual(view, {"fresh": True})

    def test_two_recoveries_at_once_build_the_view_once(self):
        """Claude M-a / Codex (fix wave C re-review): the second request waits for the first one's rebuild, then finds the
        saved view current and returns it rather than building it again."""
        import threading
        import time
        self.old_view_then_new_report()
        builds, results = [], []

        def build(*_args):
            builds.append(1)
            time.sleep(0.3)
            return {"fresh": True}

        def recover():
            results.append(service.get(FakeWeb, self.project, "workspace", check_freshness=True))
        with patch.object(service, "_response", side_effect=build):
            threads = [threading.Thread(target=recover) for _ in range(2)]
            for thread in threads:
                thread.start()
                time.sleep(0.05)
            for thread in threads:
                thread.join(10)
        self.assertEqual(results, [{"fresh": True}, {"fresh": True}])
        self.assertEqual(len(builds), 1)

    def test_a_failed_rebuild_of_a_view_behind_the_report_is_logged(self):
        """Claude M-b (fix wave C re-review): a stuck "Saving the new figures…" leaves a trace in the server log."""
        self.old_view_then_new_report()

        def build(*_args):   # a job file written while the view is built: the save gives up
            (self.root / "room_use_resolution.json").write_text("{}", encoding="utf-8")
            return {"fresh": True}
        with patch.object(service, "_response", side_effect=build), self.assertLogs(service.__name__, "WARNING") as logs:
            self.assertEqual(service.get(FakeWeb, self.project, "workspace", check_freshness=True), {"fresh": True})
        self.assertIn("not saved", "\n".join(logs.output))
        with patch.object(service, "_response", side_effect=RuntimeError("model broke")), \
                self.assertLogs(service.__name__, "WARNING") as logs:
            with self.assertRaisesRegex(RuntimeError, "model broke"):
                service.get(FakeWeb, self.project, "workspace", check_freshness=True)
        self.assertIn("model broke", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
