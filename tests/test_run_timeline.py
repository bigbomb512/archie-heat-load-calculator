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
        self.assertEqual(data["total_s"], 206.0)  # page reading at 21:47:54 to 21:51:20
        self.assertEqual(data["stages"][2]["start_s"], 52.0)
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
        self.assertIn("Total 3 min 26 s", text)
        self.assertIn("pass1", text)
        self.assertLess(text.index("new_job"), text.index("page_inventory"))

    def test_the_read_starts_at_start_not_at_upload(self):
        # Since the check screen (PR A), the upload's free local read can sit for any time before Start; the read's
        # clock starts with page reading or the first AI call.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "new_job_job.json", {"started_at": "2026-12-17T10:00:00+11:00", "seconds": 8})
            write(root, "page_preparation_job.json", {"started_at": "2026-12-17T10:00:02+11:00", "seconds": 15})
            write(root, "page_inventory_job.json", {"started_at": "2026-12-17T10:30:00+11:00", "seconds": 45})
            (root / "ai_usage.jsonl").write_text(json.dumps(usage("2026-12-17T10:30:02+11:00", 40, "pass1")) + "\n")
            data = run_timeline.timeline(root)
            self.assertEqual(data["total_s"], 45.0)
            self.assertEqual([row["name"] for row in data["stages"]], ["page_inventory"])
            # Started 5 minutes after upload: the wait still isn't counted.
            write(root, "page_inventory_job.json", {"started_at": "2026-12-17T10:05:00+11:00", "seconds": 45})
            (root / "ai_usage.jsonl").write_text(json.dumps(usage("2026-12-17T10:05:02+11:00", 40, "pass1")) + "\n")
            self.assertEqual(run_timeline.timeline(root)["total_s"], 45.0)

    def test_work_after_a_long_quiet_gap_is_not_part_of_the_read(self):
        # The demo job's load was worked out again by hand nine hours later; the read ends at the first 10-minute lull.
        write(self.root, "calculation_job.json", {"step_label": "Calculating", "started_at": "2026-12-08T06:00:00+11:00",
                                                  "finished_at": "2026-12-08T06:00:23+11:00"})
        data = run_timeline.timeline(self.root)
        self.assertEqual(data["total_s"], 206.0)
        self.assertEqual([row["name"] for row in data["later"]], ["calculation"])
        self.assertNotIn("calculation", [row["name"] for row in data["stages"] + data["critical_path"]])

    def test_empty_folder(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertEqual(run_timeline.timeline(Path(empty))["total_s"], 0)


if __name__ == "__main__":
    unittest.main()


class UsualMinutesTests(unittest.TestCase):
    """The check screen and Read page say "Usually about N minutes": the median of the last 5 finished reads on this
    computer, rounded up; 5 without any (first-run plan, Task 6.5)."""

    def job(self, root, name, day, seconds, tracing="done"):
        folder = root / name
        folder.mkdir()
        start = f"2026-12-{day:02d}T10:00:00+11:00"
        write(folder, "new_job_job.json", {"status": "done", "started_at": start, "seconds": 5})
        write(folder, "drawing_tasks_job.json", {"status": tracing, "started_at": start, "seconds": seconds})

    def test_median_of_the_last_five_finished_reads_rounded_up(self):
        from backend import read_timeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.job(root, "oldest", 1, 3600)                    # sixth newest: left out
            for day, seconds in ((2, 60), (3, 120), (4, 600), (5, 241), (6, 300)):
                self.job(root, f"job{day}", day, seconds)
            self.job(root, "still-tracing", 7, 30, tracing="running")
            self.assertEqual(read_timeline.usual_minutes(root), 5)   # median 241 s -> 5 min

    def test_no_finished_reads_says_five(self):
        from backend import read_timeline
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(read_timeline.usual_minutes(Path(tmp)), 5)
            self.assertEqual(read_timeline.usual_minutes(Path(tmp) / "missing"), 5)

    def test_both_screens_get_the_number(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from backend import job_start_service, new_job_service, read_timeline, web_app
        request = SimpleNamespace(path="/api/x?project_id=p1", _identity=lambda: None)
        with patch.object(web_app, "project_by_id", return_value={"id": "p1", "review_dir": "/nowhere"}), \
                patch.object(web_app.security, "require_project_role", return_value="editor"), \
                patch.object(read_timeline, "usual_minutes", return_value=9), \
                patch.object(job_start_service, "check", return_value={"state": "ready", "pages": []}), \
                patch.object(new_job_service, "status", return_value={"status": "running"}):
            self.assertEqual(web_app.api_job_check(request)["usual_minutes"], 9)
            self.assertEqual(web_app.api_new_job_status(request)["usual_minutes"], 9)


class UsualMinutesReviewTests(unittest.TestCase):
    """Codex review, 18 Dec 2026: one bad job folder must never break the two endpoints, the cache must notice any
    change to a read, and "last" means the read that ran last, not the job uploaded last."""

    def job(self, root, name, upload_day, read_day, minutes):
        folder = root / name
        folder.mkdir()
        start = f"2026-12-{read_day:02d}T10:00:00+11:00"
        write(folder, "new_job_job.json", {"status": "done", "started_at": f"2026-12-{upload_day:02d}T09:00:00+11:00", "seconds": 5})
        write(folder, "page_inventory_job.json", {"status": "done", "started_at": start, "seconds": 30})
        write(folder, "drawing_tasks_job.json", {"status": "done", "started_at": start, "seconds": minutes * 60})
        return folder

    def test_a_corrupt_folder_is_skipped(self):
        from backend import read_timeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for day in (2, 3, 4):
                self.job(root, f"ok{day}", day, day, 3)
            bad = self.job(root, "bad-cost", 5, 5, 30)
            (bad / "ai_usage.jsonl").write_text(json.dumps({"at": "2026-12-05T10:00:00+11:00", "seconds": 60, "cost_usd": "unknown"}))
            huge = self.job(root, "huge", 6, 6, 30)
            write(huge, "page_preparation_job.json", {"started_at": "2026-12-06T10:00:00+11:00", "seconds": 1e300})
            (huge / "ai_usage.jsonl").write_text('{"at": "2026-12-06T10:00:00+11:00", "seconds": NaN}\n')
            raw = self.job(root, "bad-bytes", 7, 7, 30)
            (raw / "ai_usage.jsonl").write_bytes(b"\xff\xfe{not text")
            # Each odd folder is measured where its files allow it (a bad cost counts as none; a bad duration, line or
            # byte is skipped) or left out; none of them raises.
            minutes = read_timeline.usual_minutes(root, count=9)
            self.assertIn(minutes, range(3, 31))

    def test_an_unreadable_folder_leaves_the_others(self):
        # Codex re-check: a folder that can't be entered made the whole history fall back to 5.
        import os
        from backend import read_timeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.job(root, "ok", 2, 2, 9)
            locked = self.job(root, "locked", 3, 3, 1)
            os.chmod(locked, 0)
            try:
                self.assertEqual(read_timeline.usual_minutes(root), 9)
            finally:
                os.chmod(locked, 0o755)

    def test_a_filesystem_error_while_listing_never_escapes(self):
        from unittest.mock import patch
        from backend import read_timeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.job(root, "ok", 2, 2, 9)
            with patch.object(Path, "glob", side_effect=OSError(5, "Input/output error")):
                self.assertIn(read_timeline.usual_minutes(root), (5, 9))

    def test_the_cache_notices_a_later_stage(self):
        from backend import read_timeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = self.job(root, "one", 2, 2, 2)
            self.assertEqual(read_timeline.usual_minutes(root), 2)  # page reading and tracing from 10:00, tracing to 10:02
            write(folder, "phase1_supervisor_job.json", {"status": "done", "started_at": "2026-12-02T10:02:00+11:00", "seconds": 420})
            self.assertEqual(read_timeline.usual_minutes(root), 9)  # the check ends at 10:09

    def test_last_means_the_reads_that_ran_last(self):
        from backend import read_timeline
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.job(root, "uploaded-first-read-last", 1, 18, 20)
            for day, minutes in zip((2, 3, 4, 5, 6), (1, 1, 1, 10, 10)):
                self.job(root, f"job{day}", day, day, minutes)
            # The last five reads to run: 20, 10, 10, 1, 1 minutes -> median 10.
            self.assertEqual(read_timeline.usual_minutes(root), 10)
