"""job_files.disk_memo: values that survive a server restart (2026-11-29)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import job_files


class DiskMemoTests(unittest.TestCase):
    def setUp(self):
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        patcher = patch.dict(os.environ, {"ARCHIE_CACHE_DIR": cache.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_saved_value_is_reused_for_the_same_key_and_recomputed_for_a_new_one(self):
        calls = []

        def compute(value):
            def run():
                calls.append(value)
                return {"rooms": [value]}
            return run

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(job_files.disk_memo(root, "rooms", [1, 2], compute("a")), {"rooms": ["a"]})
            self.assertEqual(job_files.disk_memo(root, "rooms", [1, 2], compute("b")), {"rooms": ["a"]})
            self.assertEqual(job_files.disk_memo(root, "rooms", [1, 3], compute("c")), {"rooms": ["c"]})
            self.assertEqual(calls, ["a", "c"])

    def test_the_job_folder_is_never_changed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job_files.disk_memo(root, "rooms", [1], lambda: [1])
            self.assertEqual(list(root.iterdir()), [])
            self.assertTrue(job_files.cache_path(root, "rooms").exists())

    def test_an_unreadable_cache_is_recomputed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = job_files.cache_path(root, "rooms")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("not json")
            self.assertEqual(job_files.disk_memo(root, "rooms", [1], lambda: [7]), [7])


if __name__ == "__main__":
    unittest.main()
