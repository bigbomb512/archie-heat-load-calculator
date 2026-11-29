"""Jobs can run, recover and chain across process boundaries."""

import os
from pathlib import Path
import signal
import tempfile
import time
import unittest
from unittest.mock import patch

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
