"""Saved content fingerprints follow the files they describe."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ai import ai_preliminary
from backend import ai_preliminary_service, fingerprint_cache, job_files
from backend.job_runner import BackgroundJob


class FingerprintCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "artifact.json"
        self.path.write_text('{"value": 1}', encoding="utf-8")

    def test_a_saved_fingerprint_is_reused_only_while_the_file_is_unchanged(self):
        fingerprint_cache.store(self.path, False, "saved")
        self.assertEqual(fingerprint_cache.lookup(self.path, False), "saved")
        self.path.write_text('{"value": 22}', encoding="utf-8")
        self.assertIsNone(fingerprint_cache.lookup(self.path, False))

    def test_the_cache_does_not_change_the_job_signature(self):
        before = job_files.signature(self.root)
        fingerprint_cache.store(self.path, False, "saved")
        self.assertEqual(job_files.signature(self.root), before)
        fingerprint_cache.warm(self.root)
        self.assertEqual(job_files.signature(self.root), before)

    def test_two_processes_storing_at_once_leave_a_valid_cache(self):
        script = (
            "from pathlib import Path; import sys; "
            "from backend import fingerprint_cache; "
            "root = Path(sys.argv[1]); prefix = sys.argv[2]; "
            "[(root / f'{prefix}-{i}.json').write_text('{}') for i in range(200)]; "
            "[fingerprint_cache.store(root / f'{prefix}-{i}.json', False, f'{prefix}-{i}') for i in range(200)]"
        )
        processes = [subprocess.Popen([sys.executable, "-c", script, str(self.root), prefix])
                     for prefix in ("a", "b")]
        for process in processes:
            self.assertEqual(process.wait(timeout=30), 0)
        cache = json.loads((self.root / fingerprint_cache.CACHE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(cache["version"], 1)
        for prefix in ("a", "b"):
            for i in range(200):
                self.assertEqual(fingerprint_cache.lookup(self.root / f"{prefix}-{i}.json", False),
                                 f"{prefix}-{i}")

    def test_a_copied_job_folder_does_not_reuse_entries_from_another_path(self):
        fingerprint_cache.store(self.path, False, "saved-from-original")
        copied = self.root.parent / (self.root.name + "-copy")
        self.addCleanup(shutil.rmtree, copied)
        shutil.copytree(self.root, copied, copy_function=shutil.copy2)
        cache = json.loads((copied / fingerprint_cache.CACHE_NAME).read_text(encoding="utf-8"))
        self.assertIn("artifact.json|False", cache["entries"])
        self.assertIsNone(fingerprint_cache.lookup(copied / "artifact.json", False))

    def test_the_saved_value_equals_ai_preliminary_fingerprint(self):
        artifact = {"z": [3, 2], "fingerprint": "saved-value"}
        self.path.write_text(json.dumps(artifact), encoding="utf-8")
        self.assertEqual(ai_preliminary_service._file_fingerprint(self.path, {}),
                         ai_preliminary.fingerprint(artifact))
        self.assertEqual(fingerprint_cache.lookup(self.path, False), ai_preliminary.fingerprint(artifact))
        self.assertEqual(ai_preliminary_service._file_fingerprint(self.path, {}, use_saved=True),
                         "saved-value")
        self.assertEqual(fingerprint_cache.lookup(self.path, True), "saved-value")

    def test_a_worker_run_warms_the_fingerprints_of_files_it_changed(self):
        job = BackgroundJob("fixture_job.json", [("work", "Working")], "fixture", "Interrupted",
                            entry="tests.fixtures_job_worker:QUICK_JOB")
        project = {"id": "fixture", "review_dir": str(self.root)}
        def work(web, project_id, step):
            self.path.write_text('{"value": 3}', encoding="utf-8")
            return {}

        with patch.dict(os.environ, {"ARCHIE_JOBS_OUT_OF_PROCESS": "1", "ARCHIE_JOB_WORKER": "1"}):
            record = job._create(project, {})
            job._run(None, project, record["job_id"], {}, work)
        self.assertEqual(fingerprint_cache.lookup(self.path, False),
                         ai_preliminary.fingerprint({"value": 3}))
        self.assertEqual(fingerprint_cache.lookup(self.path, True),
                         ai_preliminary.fingerprint({"value": 3}))


if __name__ == "__main__":
    unittest.main()
