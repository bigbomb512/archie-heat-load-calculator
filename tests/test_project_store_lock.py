"""Project record updates must survive concurrent server processes."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class ProjectStoreLockTests(unittest.TestCase):
    def test_two_processes_saving_one_project_keep_both_changes(self):
        script = """
import sys
from pathlib import Path
from backend import web_app

web_app.PROJECTS_FILE = Path(sys.argv[1])
n = int(sys.argv[2])
for i in range(200):
    web_app.update_project({"id": "p", f"field_{n}": i})
"""
        with TemporaryDirectory() as folder:
            projects_file = Path(folder) / "web_projects.json"

            def save(n):
                return subprocess.run(
                    [sys.executable, "-c", script, str(projects_file), str(n)],
                    capture_output=True, text=True, check=False,
                )

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(save, range(2)))
            for result in results:
                self.assertEqual(result.returncode, 0, result.stderr)
            record = json.loads(projects_file.read_text(encoding="utf-8"))["p"]
            self.assertEqual(record["field_0"], 199)
            self.assertEqual(record["field_1"], 199)


if __name__ == "__main__":
    unittest.main()
