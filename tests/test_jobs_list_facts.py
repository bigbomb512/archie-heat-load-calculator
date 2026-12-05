"""Saved jobs-list facts stay cheap while a worker updates result files."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend import ai_preliminary_service, fingerprint_cache, job_runner, job_service
from backend.job_runner import BackgroundJob


class JobsListFactsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.result = self.root / "ai_preliminary_input_set.json"
        self.result.write_text('{"input_fingerprint": "before"}', encoding="utf-8")
        job_service._RESULT_FACTS.clear()
        self.addCleanup(job_service._RESULT_FACTS.clear)

    def _saved_old_version(self):
        self.assertEqual(job_service._saved_result_facts(self.root)["current_fingerprint"], "before")
        self.result.write_text('{"input_fingerprint": "after-change"}', encoding="utf-8")
        job_service._RESULT_FACTS.clear()

    def test_the_jobs_list_uses_saved_facts_while_a_job_runs(self):
        self._saved_old_version()
        with patch.object(job_runner, "folder_busy", return_value=True), \
                patch.object(job_service, "_read", wraps=job_service._read) as read:
            facts = job_service._saved_result_facts(self.root)
        self.assertEqual(facts["current_fingerprint"], "before")
        self.assertEqual([call.args[0].name for call in read.call_args_list],
                         [job_service.RESULT_FACTS_FILE])

    def test_the_jobs_list_rereads_changed_results_when_no_job_runs(self):
        self._saved_old_version()
        with patch.object(job_runner, "folder_busy", return_value=False), \
                patch.object(job_service, "_read", wraps=job_service._read) as read:
            facts = job_service._saved_result_facts(self.root)
        self.assertEqual(facts["current_fingerprint"], "after-change")
        self.assertIn(self.result, [call.args[0] for call in read.call_args_list])
        saved = json.loads((self.root / job_service.RESULT_FACTS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(saved["facts"]["current_fingerprint"], "after-change")

    def test_a_worker_refreshes_the_jobs_list_facts_before_the_view(self):
        project = {"id": "fixture", "review_dir": str(self.root)}
        job = BackgroundJob("fixture_job.json", [("work", "Working")], "fixture", "Interrupted")
        calls = []

        def record(name):
            return lambda *_args: calls.append(name)

        with patch.dict(os.environ, {"ARCHIE_JOB_WORKER": "1"}), \
                patch.object(job_service, "_saved_result_facts", side_effect=record("facts")), \
                patch.object(fingerprint_cache, "warm", side_effect=record("fingerprints")), \
                patch.object(ai_preliminary_service, "save_workspace_view", side_effect=record("view")):
            job_id = job._create(project, {})["job_id"]
            job._run(None, project, job_id, {}, lambda *_args: {})
        self.assertEqual(job_runner.read_json(job.path(project))["status"], "done")
        self.assertEqual(calls, ["facts", "fingerprints", "view"])


if __name__ == "__main__":
    unittest.main()
