"""A resolution file whose content hasn't changed apart from its time stamp isn't rewritten (19 Dec 2026): each
stamp-only rewrite made every later step and the draft geometry look out of date during one load update."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from backend import ai_preliminary_service as service


class UnchangedWritesTests(unittest.TestCase):
    def _saved(self, folder, name, value):
        path = Path(folder) / name
        service._write(path, value)
        os.utime(path, ns=(1_000_000_000, 1_000_000_000))
        return path

    def test_a_stamp_only_change_leaves_the_file_alone(self):
        with TemporaryDirectory() as folder:
            path = self._saved(folder, "room_use_resolution.json", {"records": [1], "updated_at": "a"})
            service._write(path, {"records": [1], "updated_at": "b"})
            self.assertEqual(path.stat().st_mtime_ns, 1_000_000_000)
            self.assertEqual(json.loads(path.read_text())["updated_at"], "a")

    def test_a_real_change_is_written(self):
        with TemporaryDirectory() as folder:
            path = self._saved(folder, "airflow_resolution.json", {"records": [1], "updated_at": "a"})
            service._write(path, {"records": [2], "updated_at": "b"})
            self.assertEqual(json.loads(path.read_text()), {"records": [2], "updated_at": "b"})

    def test_other_files_are_always_written(self):
        with TemporaryDirectory() as folder:
            path = self._saved(folder, "ai_preliminary_model.json", {"records": [1], "updated_at": "a"})
            service._write(path, {"records": [1], "updated_at": "b"})
            self.assertEqual(json.loads(path.read_text())["updated_at"], "b")

    def test_an_unreadable_saved_file_is_replaced(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "value_resolution.json"
            path.write_text("{broken")
            service._write(path, {"records": [], "updated_at": "b"})
            self.assertEqual(json.loads(path.read_text())["updated_at"], "b")


if __name__ == "__main__":
    unittest.main()
