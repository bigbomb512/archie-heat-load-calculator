"""Jobs can run, recover and chain across process boundaries."""

import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from backend import job_runner, job_service, new_job_service
from backend.job_runner import BackgroundJob, _process_alive, read_json
from tests.fixtures_job_worker import QUICK_JOB, SLOW_JOB, run_job


class JobWorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = {"id": "worker-test", "review_dir": temp.name}
        self.env = patch.dict(os.environ, {"ARCHIE_JOBS_OUT_OF_PROCESS": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self._stop_workers)

    def _stop_workers(self):
        for job in (QUICK_JOB, SLOW_JOB):
            pid = read_json(job.path(self.project)).get("worker_pid")
            if pid and pid != os.getpid() and _process_alive(pid):
                os.kill(pid, signal.SIGKILL)

    def _start(self, job, **fields):
        values = {"kind": fields.pop("kind", "quick"), "review_dir": self.project["review_dir"], **fields}
        return job.start(None, self.project, values,
                         lambda web, project_id, step: run_job(web, project_id, step, values))

    def _until(self, predicate, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.02)
        self.fail("Timed out waiting for worker state")

    def test_a_job_runs_in_another_process_and_finishes(self):
        start = time.monotonic()
        self._start(QUICK_JOB)
        self.assertLess(time.monotonic() - start, 2)
        done = self._until(lambda: QUICK_JOB.status(self.project)["status"] == "done")
        self.assertTrue(done)
        record = read_json(QUICK_JOB.path(self.project))
        self.assertNotEqual(record["pid"], os.getpid())
        self.assertEqual(record["ran_in"], record["pid"])

    def test_a_worker_refreshes_the_jobs_list_facts_after_a_run(self):
        root = Path(self.project["review_dir"])
        original_popen = subprocess.Popen
        child_setup = """
import json
import sys
from pathlib import Path
from tests import fixtures_job_worker as fixture
from backend.job_worker import main

original_run = fixture.run_job
def write_result(web, project_id, step, fields):
    result = original_run(web, project_id, step, fields)
    (Path(fields["review_dir"]) / "ai_preliminary_input_set.json").write_text(
        json.dumps({"input_fingerprint": "completed-run"}), encoding="utf-8")
    return result

fixture.run_job = write_result
sys.exit(main(sys.argv[1:]))
"""

        def spawn(command, **kwargs):
            self.assertEqual(command[1:3], ["-m", "backend.job_worker"])
            return original_popen([command[0], "-c", child_setup, *command[3:]], **kwargs)

        with patch.object(job_runner.subprocess, "Popen", side_effect=spawn):
            self._start(QUICK_JOB)
        cache = root / job_service.RESULT_FACTS_FILE
        self._until(cache.is_file)
        saved = json.loads(cache.read_text(encoding="utf-8"))
        self.assertEqual(saved["facts"]["current_fingerprint"], "completed-run")
        self.assertEqual(QUICK_JOB.status(self.project)["status"], "done")

    def test_a_finished_worker_still_counts_as_busy_until_it_exits(self):
        root = Path(self.project["review_dir"])
        path = root / "calculation_job.json"
        with subprocess.Popen(["sleep", "30"]) as worker:
            path.write_text(json.dumps({"status": "done", "worker_pid": worker.pid}), encoding="utf-8")
            self.assertTrue(job_runner.folder_busy(root))
            worker.terminate()
            worker.wait()
        self.assertFalse(job_runner.folder_busy(root))

    def test_a_new_job_whose_record_has_no_folder_yet_runs_in_the_worker(self):
        root = Path(self.project["review_dir"])
        review_dir = root / "new-upload"
        review_dir.mkdir()
        saved = {"id": "new-upload", "analysed": True, "packet": "packet.json",
                 "reasoning_packet": "prepared"}
        projects_file = root / "projects.json"
        projects_file.write_text(json.dumps({"new-upload": saved}), encoding="utf-8")
        project = {**saved, "review_dir": str(review_dir)}
        def stop_worker():
            pid = read_json(new_job_service._JOB.path(project)).get("worker_pid")
            if pid and _process_alive(pid):
                os.kill(pid, signal.SIGKILL)
        self.addCleanup(stop_worker)
        original_popen = subprocess.Popen
        child_setup = (
            "import os, sys; from pathlib import Path; from backend import web_app; "
            "web_app.PROJECTS_FILE = Path(os.environ['ARCHIE_TEST_PROJECTS_FILE']); "
            "web_app.WEB_REVIEW = Path(os.environ['ARCHIE_TEST_REVIEW_BASE']); "
            "from backend.job_worker import main; sys.exit(main(sys.argv[1:]))"
        )

        def spawn(command, **kwargs):
            self.assertEqual(command[1:3], ["-m", "backend.job_worker"])
            return original_popen([command[0], "-c", child_setup, *command[3:]], **kwargs)

        with patch.dict(os.environ, {"ARCHIE_TEST_PROJECTS_FILE": str(projects_file),
                                  "ARCHIE_TEST_REVIEW_BASE": str(root)}), \
             patch.object(job_runner.subprocess, "Popen", side_effect=spawn):
            new_job_service._JOB.start(None, project, {"requested_by": "New job"}, lambda *_: {})
        final_status = self._until(lambda: (state if state["status"] not in {"running", "queued"} else None)
                                   if (state := new_job_service._JOB.status(project)) else None)
        self.assertEqual(final_status["status"], "done")
        record = read_json(new_job_service._JOB.path(project))
        self.assertNotEqual(record["pid"], os.getpid())
        self.assertEqual(record["status"], "done")

    def test_a_killed_worker_shows_interrupted_with_try_again(self):
        self._start(SLOW_JOB, kind="slow")
        pid = self._until(lambda: read_json(SLOW_JOB.path(self.project)).get("pid"))
        os.kill(pid, signal.SIGKILL)
        state = self._until(lambda: (s if s["status"] == "interrupted" else None)
                            if (s := SLOW_JOB.status(self.project)) else None, 5)
        self.assertEqual(state["recovery"]["label"], "Try again")

    def test_restart_stops_the_child_and_runs_one_replacement(self):
        first = self._start(SLOW_JOB, kind="slow")
        first_pid = self._until(lambda: read_json(SLOW_JOB.path(self.project)).get("pid"))
        restarted = SLOW_JOB.start(None, self.project,
                                   {"kind": "slow", "review_dir": self.project["review_dir"]},
                                   lambda *args: None, action="restart")
        self.assertEqual(restarted["status"], "stopping")
        seen = set()

        def replacement():
            record = read_json(SLOW_JOB.path(self.project))
            seen.add(record["job_id"])
            return record if record["job_id"] != first["job_id"] and _process_alive(record.get("pid")) else None

        second = self._until(replacement, 10)
        self.assertEqual(len(seen), 2)
        self.assertEqual(second["pid"], first_pid)

    def test_a_job_started_inside_a_worker_starts_its_own_worker(self):
        self._start(QUICK_JOB, start_slow=True)
        self._until(lambda: QUICK_JOB.status(self.project)["status"] == "done")
        quick_pid = read_json(QUICK_JOB.path(self.project))["pid"]
        slow = self._until(lambda: (r if _process_alive(r.get("pid")) else None)
                           if (r := read_json(SLOW_JOB.path(self.project))) else None)
        self.assertNotIn(slow["pid"], (os.getpid(), quick_pid))
        self._until(lambda: not _process_alive(quick_pid), 5)
        self.assertTrue(_process_alive(slow["pid"]))

    def test_a_new_server_process_sees_a_running_child(self):
        self._start(SLOW_JOB, kind="slow")
        self._until(lambda: read_json(SLOW_JOB.path(self.project)).get("pid"))
        other = BackgroundJob(SLOW_JOB.file_name, SLOW_JOB.steps, SLOW_JOB.thread_name,
                              SLOW_JOB.interrupted_message, entry=SLOW_JOB.entry)
        self.assertFalse(other.running)
        self.assertEqual(other.status(self.project)["status"], "running")

    def test_thread_mode_is_unchanged_without_the_switch(self):
        with patch.dict(os.environ, {"ARCHIE_JOBS_OUT_OF_PROCESS": "0"}):
            self._start(QUICK_JOB)
            self._until(lambda: QUICK_JOB.status(self.project)["status"] == "done")
        record = read_json(QUICK_JOB.path(self.project))
        self.assertEqual(record["pid"], os.getpid())
        self.assertEqual(record["thread_name"], QUICK_JOB.thread_name)
