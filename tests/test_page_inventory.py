#!/usr/bin/env python3
"""Pass 1 of the PDF review: page readings, page roles from them, and the server job (with a stand-in AI)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from ai import page_inventory as inventory
from ai.page_role_evaluation import score
from backend import page_inventory_service as service


def reading(page_type, kind="", whole=True, level="", info=()):
    return inventory.validate_reply({"page_type": page_type, "floor_plan_kind": kind, "whole_floor": whole, "title": "",
                                     "level": level, "information": [{"kind": k, "what": w, "evidence": ""} for k, w in info]})


class ReplyTests(unittest.TestCase):
    def test_a_good_reply_is_cleaned(self):
        row = inventory.validate_reply({"page_type": "Floor_Plan", "floor_plan_kind": "proposed_layout", "whole_floor": True,
                                        "title": "  PROPOSED   FLOOR PLAN ", "drawing_number": "A-101", "level": "Ground",
                                        "information": [{"kind": "equipment_appliances", "what": "75 inch TV", "evidence": "wall elevation"}]})
        self.assertEqual((row["page_type"], row["title"], row["information"][0]["kind"]),
                         ("floor_plan", "PROPOSED FLOOR PLAN", "equipment_appliances"))
        elevation = inventory.validate_reply({"page_type": "elevation", "floor_plan_kind": "proposed_layout", "whole_floor": True})
        self.assertEqual((elevation["floor_plan_kind"], elevation["whole_floor"], elevation["information"]), ("", False, []))

    def test_replies_outside_the_vocabulary_are_refused(self):
        for bad in ([], {"page_type": "plan"}, {"page_type": "floor_plan", "floor_plan_kind": "big"},
                    {"page_type": "schedule", "information": {}}, {"page_type": "schedule", "information": ["x"]},
                    {"page_type": "schedule", "information": [{"kind": "colour", "what": "red"}]},
                    {"page_type": "schedule", "information": [{"kind": "lighting", "what": " "}]}):
            with self.assertRaises(ValueError):
                inventory.validate_reply(bad)

    def test_level_names_group_together(self):
        self.assertEqual({inventory.level_key(name) for name in ("Ground Floor", "GF", "ground", "")}, {"ground", ""})
        self.assertEqual(inventory.level_key("Ground Floor"), inventory.level_key("GF"))
        self.assertEqual(inventory.level_key("Level 01"), inventory.level_key("L1"))
        self.assertEqual(inventory.level_key("Mezzanine Level"), "mezzanine")


class PageRoleTests(unittest.TestCase):
    def test_one_or_more_main_plans_per_level_and_existing_plans_only_without_a_proposed_one(self):
        readings = {1: reading("floor_plan", "existing_or_demolition", level="Ground"),
                    2: reading("floor_plan", "proposed_layout", level="Ground Floor"),
                    3: reading("floor_plan", "dimension_setout", level="GF"),
                    4: reading("floor_plan", "proposed_layout", level="Mezzanine"),
                    5: reading("floor_plan", "partial_or_enlarged", whole=False, level="Ground"),
                    6: reading("floor_plan", "proposed_layout", whole=False)}
        self.assertEqual(inventory.main_plan_pages(readings), {"ground": [2, 3], "mezzanine": [4]})
        existing_only = {1: reading("floor_plan", "existing_or_demolition"), 2: reading("floor_plan", "furniture_or_equipment")}
        self.assertEqual(inventory.main_plan_pages(existing_only), {"": [1]})

    def test_pages_with_information_are_never_thrown_away_and_unread_pages_are_kept(self):
        readings = {1: reading("cover_or_drawing_list", info=[("location_orientation", "Melrose Central")]),
                    2: reading("render_or_photo"), 3: reading("render_or_photo", info=[("equipment_appliances", "TV")]),
                    4: reading("floor_plan", "proposed_layout"), 5: reading("reflected_ceiling_plan"), 6: None}
        packet = inventory.packet_from_readings(readings, 6)
        sheet = {"case_id": "c", "pages": {"geometry": [4], "rcp": [5], "must_keep": [1, 3, 6], "not_geometry": [1, 2]}}
        report = score(sheet, packet)
        self.assertEqual(report["totals"]["passed"], report["totals"]["facts"], report["facts"])
        self.assertEqual([row["page"] for row in packet["discarded_pages"]], [2])


class FakeReader:
    model = "fake"

    def __init__(self, replies, gate=None):
        self.replies, self.calls, self.gate = replies, [], gate

    def propose(self, prompt, image_paths=()):
        pages = [int(Path(path).stem.split("-")[1]) for path in image_paths]
        self.calls.extend(pages)
        self.batches = getattr(self, "batches", []) + [pages]
        if self.gate:
            self.gate.wait(5)
        if len(pages) > 1:
            # Several pages in one call: a page that would fail is left out of the reply (it's then read on its own).
            return {"pages": {str(page): self.replies[page] for page in pages
                              if not isinstance(self.replies[page], Exception)}}, {"provider": "fake"}
        reply = self.replies[pages[0]]
        if isinstance(reply, Exception):
            raise reply
        return reply, {"provider": "fake"}


def wait(project, seconds=10):
    deadline = time.monotonic() + seconds
    while service._JOB.key(project) in service._RUNNING and time.monotonic() < deadline:
        time.sleep(0.02)
    return service.status(None, project)


@unittest.skipUnless(shutil.which("pdftoppm"), "needs pdftoppm")
class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.pdf = root / "set.pdf"
        # A three-page PDF made with no extra tools: blank pages of different sizes (identical images share a reading).
        pages = "".join(f"{3 + i} 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 {200 + 40 * i} 100]>>endobj\n" for i in range(3))
        body = (f"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
                f"2 0 obj<</Type/Pages/Kids[3 0 R 4 0 R 5 0 R]/Count 3>>endobj\n{pages}trailer<</Root 1 0 R>>\n%%EOF\n")
        self.pdf.write_text(body)
        (root / "job").mkdir()
        self.project = {"id": "job", "pdf": str(self.pdf), "review_dir": str(root / "job")}
        self.plan = {"page_type": "floor_plan", "floor_plan_kind": "proposed_layout", "whole_floor": True,
                     "information": [{"kind": "room_geometry", "what": "Shop 120 m2", "evidence": "label"}]}
        self.schedule = {"page_type": "schedule", "information": [{"kind": "materials_construction", "what": "Glass 6.38 mm", "evidence": "row 3"}]}

    def tearDown(self):
        service._RUNNING.clear()
        service.PROVIDER_FACTORY = None
        self.temp.cleanup()

    def test_every_page_is_read_saved_and_a_repeat_run_calls_the_ai_for_nothing(self):
        reader = FakeReader({1: self.plan, 2: self.schedule, 3: {"page_type": "render_or_photo"}})
        service.PROVIDER_FACTORY = lambda: reader
        service.start(None, self.project, {"requested_by": "Sam"})
        done = wait(self.project)
        self.assertEqual((done["status"], done["read"], done["failed"], done["pages_done"]), ("done", 3, 0, 3))
        self.assertEqual(sorted(reader.calls), [1, 2, 3])
        self.assertEqual(done["main_plans"], {"": [1]})
        self.assertEqual(done["pages"][1]["information"][0]["what"], "Glass 6.38 mm")
        saved = json.loads((Path(self.project["review_dir"]) / service.RESULT_FILE).read_text())
        self.assertEqual(saved["prompt_version"], inventory.PROMPT_VERSION)
        self.assertEqual([row["page"] for row in saved["packet"]["discarded_pages"]], [3])
        service.start(None, self.project)
        again = wait(self.project)
        self.assertEqual((again["status"], again["calls"]), ("done", 0))
        self.assertEqual(sorted(reader.calls), [1, 2, 3])

    def test_partial_page_read_keeps_successes_and_retry_reads_only_the_failed_pages(self):
        reader = FakeReader({1: self.plan, 2: RuntimeError("Codex CLI failed (exit 1): usage limit reached"), 3: {"page_type": "bad"}})
        service.PROVIDER_FACTORY = lambda: reader
        service.start(None, self.project)
        partial = wait(self.project)
        self.assertEqual((partial["status"], partial["read"], partial["failed"], partial["partial"]), ("done", 1, 2, True))
        self.assertEqual(partial["problem"], "")
        self.assertIn("usage limit reached", partial["pages"][1]["reason"])
        self.assertEqual([row["status"] for row in partial["pages"]], ["read", "failed", "failed"])
        reader.replies.update({2: self.schedule, 3: {"page_type": "render_or_photo"}})
        service.start(None, self.project, {"action": "retry"})
        done = wait(self.project)
        self.assertEqual((done["status"], done["read"]), ("done", 3))
        self.assertEqual(reader.calls.count(1), 1)                     # never read again
        self.assertEqual(reader.batches[-1], [2, 3])                    # the retry reads only the failed pages, together

    def test_partial_page_read_starts_pass2_with_available_evidence(self):
        reader = FakeReader({1: self.plan, 2: RuntimeError("temporary provider error"), 3: {"page_type": "bad"}})
        service.PROVIDER_FACTORY = lambda: reader
        class Web:
            def project_by_id(self, _project_id): return service_test.project
            def selected_pages(self, _project): return None
        service_test = self
        with patch("backend.page_extraction_service.start_after_pass1") as continue_review:
            service.start(Web(), self.project)
            partial = wait(self.project)
        self.assertEqual((partial["status"], partial["read"], partial["failed"]), ("done", 1, 2))
        continue_review.assert_called_once_with(unittest.mock.ANY, self.project)

    def test_an_unreadable_batch_reply_reads_each_page_on_its_own(self):
        reader = FakeReader({1: self.plan, 2: self.schedule, 3: {"page_type": "render_or_photo"}})
        original = reader.propose

        def unreadable_batches(prompt, image_paths=()):
            if len(image_paths) > 1:
                reader.batches = getattr(reader, "batches", []) + [["batch"]]
                raise RuntimeError("The reply was not valid JSON.")
            return original(prompt, image_paths)
        reader.propose = unreadable_batches
        service.PROVIDER_FACTORY = lambda: reader
        service.start(None, self.project)
        done = wait(self.project)
        self.assertEqual((done["status"], done["read"]), ("done", 3))
        self.assertEqual(sorted(reader.calls), [1, 2, 3])                  # each page once more, on its own

    def test_transient_single_page_connection_failure_is_retried(self):
        reader = FakeReader({1: self.plan})
        original = reader.propose
        attempts = []

        def transient_once(prompt, image_paths=()):
            attempts.append(True)
            if len(attempts) == 1:
                raise RuntimeError("Remote end closed connection without response")
            return original(prompt, image_paths)

        reader.propose = transient_once
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(service, "TRANSIENT_RETRY_DELAYS", (0, 0)):
            image = Path(folder) / "p-1.png"
            image.write_bytes(b"page")
            readings, failures, calls = service.read_pages({1: image}, Path(folder) / "replies", reader,
                                                            workers=1, batch=1)
        self.assertEqual((set(readings), failures, calls, len(attempts)), ({1}, {}, 2, 2))

    def test_transient_batch_connection_failure_is_recovered_page_by_page(self):
        reader = FakeReader({1: self.plan, 2: self.schedule, 3: {"page_type": "render_or_photo"}})
        original = reader.propose
        failed_batch = []

        def transient_batch(prompt, image_paths=()):
            if len(image_paths) > 1 and not failed_batch:
                failed_batch.append(True)
                raise RuntimeError("Remote end closed connection without response")
            return original(prompt, image_paths)

        reader.propose = transient_batch
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(service, "TRANSIENT_RETRY_DELAYS", (0, 0)):
            images = {}
            for page in (1, 2, 3):
                image = Path(folder) / f"p-{page}.png"
                image.write_bytes(bytes([page]))
                images[page] = image
            readings, failures, calls = service.read_pages(images, Path(folder) / "replies", reader, workers=1, batch=3)
        self.assertEqual((set(readings), failures, calls), ({1, 2, 3}, {}, 4))

    def test_pages_are_read_several_per_call_and_cached_one_by_one(self):
        reader = FakeReader({1: self.plan, 2: self.schedule, 3: {"page_type": "render_or_photo"}})
        service.PROVIDER_FACTORY = lambda: reader
        service.start(None, self.project)
        done = wait(self.project)
        self.assertEqual((done["status"], done["read"]), ("done", 3))
        self.assertEqual(reader.batches, [[1, 2, 3]])                   # one call for three pages
        cached = [json.loads(path.read_text()) for path in (Path(self.project["review_dir"]) / service.WORK_DIR / "replies").glob("*.json")]
        self.assertEqual(sorted(row["page"] for row in cached), [1, 2, 3])
        self.assertTrue(all(row["read_with_pages"] == [1, 2, 3] for row in cached))
        with patch.dict(os.environ, {"ARCHIE_PAGE_BATCH": "1"}):
            self.assertEqual(service.batch_size(), 1)
        with patch.dict(os.environ, {"ARCHIE_PAGE_BATCH": "x"}):
            self.assertEqual(service.batch_size(), 6)                       # the default: six pages a call
        with patch.dict(os.environ, {"ARCHIE_PAGE_BATCH": "4", "ARCHIE_PASS2_BATCH": "2"}):
            self.assertEqual((service.batch_size(), service.pass2_batch_size()), (4, 2))
        with patch.dict(os.environ, {"ARCHIE_PAGE_BATCH": "3", "ARCHIE_PASS2_BATCH": ""}):
            self.assertEqual(service.pass2_batch_size(), 3)                  # falls back to the page batch

    def test_a_second_start_joins_the_running_job(self):
        gate = threading.Event()
        reader = FakeReader({1: self.plan, 2: self.schedule, 3: self.plan}, gate)
        service.PROVIDER_FACTORY = lambda: reader
        first = service.start(None, self.project)
        second = service.start(None, self.project)
        self.assertTrue(second.get("deduplicated"))
        self.assertEqual(second["job_id"], first["job_id"])
        gate.set()
        self.assertEqual(wait(self.project)["status"], "done")
        self.assertEqual(sorted(reader.calls), [1, 2, 3])

    def read_nine_page_set_with_pages_3_and_4_chosen(self, **job):
        root = Path(self.temp.name)
        pdf = root / "nine.pdf"
        pages = "".join(f"{3 + i} 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 {200 + 40 * i} 100]>>endobj\n" for i in range(9))
        kids = " ".join(f"{3 + i} 0 R" for i in range(9))
        pdf.write_text(f"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
                       f"2 0 obj<</Type/Pages/Kids[{kids}]/Count 9>>endobj\n{pages}trailer<</Root 1 0 R>>\n%%EOF\n")
        project = {**self.project, "pdf": str(pdf), **job}
        (Path(project["review_dir"]) / "reviewed_decisions.json").write_text(json.dumps(
            {"pages": [{"page": 3, "decision": "Confirm as floor plan"}, {"page": 4, "decision": "Confirm as floor plan"}]}))
        reader = FakeReader({page: self.plan for page in range(1, 10)})
        service.PROVIDER_FACTORY = lambda: reader
        from backend import web_app
        web = type("Web", (), {"project_by_id": lambda self, _id: project,
                               "selected_pages": lambda self, row: web_app.selected_pages(row)})()
        with patch("backend.page_extraction_service.start_after_pass1"):
            service.start(web, project)
            done = wait(project)
        self.assertEqual((done["status"], done["page_count"]), ("done", 9))
        return sorted(reader.calls), done

    def test_page_reading_reads_only_selected_pages(self):
        calls, done = self.read_nine_page_set_with_pages_3_and_4_chosen(start_status="started")
        self.assertEqual(calls, [3, 4])
        self.assertEqual(done["read"], 2)
        self.assertEqual([row["status"] for row in done["pages"]][2:4], ["read", "read"])

    def test_old_job_page_reading_unchanged(self):
        # A job from before the Start button (no start_status) reads every page, as it always did.
        calls, done = self.read_nine_page_set_with_pages_3_and_4_chosen()
        self.assertEqual(calls, list(range(1, 10)))
        self.assertEqual(done["read"], 9)

    def read_three_pages(self, data=None, **job):
        project = {**self.project, **job}
        reader = FakeReader({page: self.plan for page in range(1, 4)})
        service.PROVIDER_FACTORY = lambda: reader
        web = type("Web", (), {"project_by_id": lambda self, _id: project, "selected_pages": lambda self, _row: None})()
        with patch("backend.page_extraction_service.start_after_pass1"):
            service.start(web, project, data or {})
            done = wait(project)
        self.assertEqual(done["status"], "done")
        return sorted(reader.calls)

    def test_a_retry_before_the_page_choice_is_saved_reads_only_the_chosen_pages(self):
        # Start saved start_pages on the job; preparation hasn't written reviewed_decisions.json yet. A retry with no
        # pages reads the chosen page only.
        self.assertEqual(self.read_three_pages({"action": "retry"}, start_status="started", start_pages=[2]), [2])

    def test_a_started_job_with_an_empty_saved_choice_still_reads_only_its_chosen_pages(self):
        (Path(self.project["review_dir"]) / "reviewed_decisions.json").write_text(json.dumps({"pages": []}))
        self.assertEqual(self.read_three_pages({}, start_status="started", start_pages=[3]), [3])

    def test_old_job_reads_every_page_even_when_pages_are_named(self):
        # Before the check screen, page reading ignored any pages in the request and read the whole PDF.
        self.assertEqual(self.read_three_pages({"action": "start", "pages": [1]}), [1, 2, 3])

    def test_switched_off_missing_cli_and_missing_pdf(self):
        service.set_enabled(None, self.project, {"enabled": False})
        self.assertFalse(service.status(None, self.project)["enabled"])
        with self.assertRaisesRegex(ValueError, "switched off"):
            service.start(None, self.project)
        self.assertIsNone(service.start_after_analysis(None, self.project))
        service.set_enabled(None, self.project, {"enabled": True})
        with patch.dict("os.environ", {"ARCHIE_AI_PROVIDER": "", "OPENROUTER_API_KEY": ""}):
            blocked = service.start(None, self.project)
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("No OPENROUTER_API_KEY is set on this server", blocked["problem"])   # never falls back to Codex
        with patch.dict("os.environ", {"ARCHIE_PAGE_READING": "off"}):
            self.assertIsNone(service.start_after_analysis(None, self.project))
        with self.assertRaisesRegex(ValueError, "PDF isn't available"):
            service.start(None, {**self.project, "pdf": str(self.pdf) + ".missing"})

    def test_a_cli_that_isnt_signed_in_is_blocked(self):
        reader = service.CodexCliPageReader(executable="/bin/echo")
        with patch.object(service.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "Not logged in", "")):
            with self.assertRaisesRegex(service.PageReadingUnavailable, "isn't signed in"):
                reader.check_signed_in()


if __name__ == "__main__":
    unittest.main()


class UsageLimitTests(unittest.TestCase):
    def test_after_the_usage_limit_no_more_pages_are_sent_and_the_reason_says_when_to_retry(self):
        message = ("ERROR: You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), "
                   "visit https://chatgpt.com/settings/usage to purchase more credits or try again at 6:01 PM.")
        reason = service._usage_limit_message(message)
        self.assertIn("usage limit is reached; it resets at 6:01 PM", reason)
        self.assertEqual(service._usage_limit_message("Codex CLI failed: network down"), "")

        class LimitedReader:
            model, calls = "fake", []

            def propose(self, prompt, image_paths=()):
                self.calls.append(image_paths[0])
                raise service.UsageLimitReached(reason)

        with tempfile.TemporaryDirectory() as folder:
            images = {}
            for page in (1, 2, 3):
                images[page] = Path(folder) / f"p-{page}.png"
                images[page].write_bytes(bytes([page]))
            reader = LimitedReader()
            readings, failures, calls = service.read_pages(images, Path(folder) / "replies", reader, workers=1)
        self.assertEqual((readings, calls, len(reader.calls)), ({}, 1, 1))
        self.assertEqual(set(failures.values()), {reason})
