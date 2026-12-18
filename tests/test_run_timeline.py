"""tools/run_timeline.py: where a job's read spent its time (first-run plan, Phase 6, Task 6.1)."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools import run_timeline


def write(root, name, data):
    (root / name).write_text(json.dumps(data))


def usage(at, seconds, purpose, cost=0.001, reasoning=0):
    return {"at": at, "purpose": purpose, "provider": "openrouter", "model": "m", "ok": True, "seconds": seconds,
            "output_tokens": 100, "reasoning_output_tokens": reasoning, "cost_usd": cost}


class RunTimelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.root = Path(self.tmp.name)
        write(root, "new_job_job.json", {"step_label": "Choosing the drawing pages",
                                         "started_at": "2026-12-07T21:47:48+11:00", "finished_at": "2026-12-07T21:47:55+11:00"})
        write(root, "page_inventory_job.json", {"step_label": "Reading 9 pages",
                                                "started_at": "2026-12-07T21:47:54+11:00", "seconds": 52})
        # Another clock zone in the same job (room_inference writes UTC, with completed_at).
        write(root, "drawing_tasks_job.json", {"step_label": "Tracing",
                                               "started_at": "2026-12-07T10:48:46+00:00", "completed_at": "2026-12-07T10:51:20+00:00"})
        write(root, "broken_job.json", {"step_label": "No times"})
        (root / "ai_usage.jsonl").write_text("\n".join(json.dumps(row) for row in [
            usage("2026-12-07T21:47:56+11:00", 49.8, "pass1", cost=0.0065, reasoning=2409),
            usage("2026-12-07T21:48:50+11:00", 30.0, "drawing:P0_wall_styles"),
            usage("2026-12-07T21:50:40+11:00", 40.0, "drawing:P0_corner_snaps"),
        ]) + "\n{not json\n")

    def test_stages_in_order_and_the_total(self):
        data = run_timeline.timeline(self.root)
        self.assertEqual([row["name"] for row in data["stages"]], ["new_job", "page_inventory", "drawing_tasks"])
        self.assertEqual(data["total_s"], 212.0)  # 21:47:48 to 21:51:20
        self.assertEqual(data["stages"][2]["start_s"], 58.0)
        self.assertEqual(len(data["calls"]), 3)
        self.assertAlmostEqual(data["cost_usd"], 0.0085)

    def test_critical_path_follows_what_each_step_waited_for(self):
        data = run_timeline.timeline(self.root)
        # Back from the last thing to finish, each step is what finished latest before it started (page reading holds
        # pass1, so the stage is the step); a tie goes to the later start, the more specific of the two.
        self.assertEqual([row["name"] for row in data["critical_path"]],
                         ["new_job", "page_inventory", "drawing:P0_wall_styles", "drawing:P0_corner_snaps"])

    def test_printed_report(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(run_timeline.main([str(self.root)]), 0)
        text = out.getvalue()
        self.assertIn("Total 3 min 32 s", text)
        self.assertIn("pass1", text)
        self.assertLess(text.index("new_job"), text.index("page_inventory"))

    def test_work_after_a_long_quiet_gap_is_not_part_of_the_read(self):
        # The demo job's load was worked out again by hand nine hours later; the read ends at the first 10-minute lull.
        write(self.root, "calculation_job.json", {"step_label": "Calculating", "started_at": "2026-12-08T06:00:00+11:00",
                                                  "finished_at": "2026-12-08T06:00:23+11:00"})
        data = run_timeline.timeline(self.root)
        self.assertEqual(data["total_s"], 212.0)
        self.assertEqual([row["name"] for row in data["later"]], ["calculation"])
        self.assertNotIn("calculation", [row["name"] for row in data["stages"] + data["critical_path"]])

    def test_empty_folder(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(run_timeline.timeline(Path(empty))["total_s"], 0)


if __name__ == "__main__":
    unittest.main()
