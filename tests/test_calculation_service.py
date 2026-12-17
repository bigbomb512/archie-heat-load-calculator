#!/usr/bin/env python3
"""Calculate as one server-side job: answers, model, rooms, calculate; inputs prepared when missing."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from tests import user_calculation_lock
from backend import ai_preliminary_service, calculation_service as service, drawing_tasks_service as drawings, job_service

SCOPE = {"candidate_fingerprint": "fp", "candidates": [
    {"key": "kitchen", "area_m2": 104.9, "include": True, "status": "calculated"},
    {"key": "shop", "area_m2": 216.1, "include": True, "status": "calculated"},
    {"key": "store", "area_m2": None, "include": False, "status": "no_area"}]}


class FakeWeb:
    def __init__(self, root):
        self.project = {"id": "job", "review_dir": str(root), "reasoning_packet": "x"}
        self.updated = 0

    def project_by_id(self, project_id):
        return dict(self.project)

    def update_project(self, project):
        self.updated += 1


def finish(project, seconds=5):
    deadline = time.monotonic() + seconds
    while service._JOB.key(project) in service._RUNNING and time.monotonic() < deadline:
        time.sleep(0.01)
    return service.status(None, project)


class CalculationJobTests(unittest.TestCase):
    def setUp(self):
        user_calculation_lock.isolate(self)
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "hourly_ai_preliminary_load_report.json").write_text(json.dumps({"included_scope_peak": {"final_design_total_kw": 34.4}}))
        self.web = FakeWeb(self.root)
        self.calls = []
        self.ready_patch = patch.object(service, "phase1_readiness", return_value={"ready": True, "reasons": [], "usable_rooms": ["shop"], "exceptions": []})
        self.ready_patch.start()
        self.addCleanup(self.ready_patch.stop)

    def tearDown(self):
        service._RUNNING.clear()
        self.temp.cleanup()

    def test_handoff_sends_new_questions_then_restarts_affected_review(self):
        with patch.object(drawings, "_waiting", return_value=[{"task": "P8_glazing_certificate", "target": "page-3"}]), \
                patch.object(drawings, "start") as start, \
                patch.object(service, "_phase1_drawing_problems", return_value=[]), \
                patch("backend.job_progress.stage_blocker", return_value=""), \
                patch("backend.ai_provider.configured", return_value=True):
            service.maybe_start_phase1(self.web, self.web.project)
        start.assert_called_once_with(self.web, self.web.project, then_skills=True)

    def test_handoff_runs_one_automatic_follow_up_pass_then_leaves_the_button(self):
        waiting = [[{"task": "P8_glazing_certificate", "target": "page-3"}],
                   [{"task": "P0_outline_corners", "target": "room-family-page-6"}]]
        with patch.object(drawings, "_waiting", side_effect=lambda root: waiting[0]), \
                patch.object(drawings, "start") as start, \
                patch.object(service, "_phase1_drawing_problems", return_value=["drawings"]), \
                patch("backend.job_progress.stage_blocker", return_value=""), \
                patch("backend.ai_provider.configured", return_value=True):
            service.maybe_start_phase1(self.web, self.web.project)
            service.maybe_start_phase1(self.web, self.web.project)     # the same questions: not sent twice
            waiting.pop(0)
            service.maybe_start_phase1(self.web, self.web.project)     # new questions after the pass: no loop
        self.assertEqual(start.call_count, 1)

    def patches(self, assemble_errors=()):
        errors = list(assemble_errors)

        def assemble(web, project):
            self.calls.append("model")
            if errors:
                raise errors.pop(0)

        return [patch.object(ai_preliminary_service, "_assemble", side_effect=assemble),
                patch.object(ai_preliminary_service, "_room_scope_state", return_value=SCOPE),
                patch.object(ai_preliminary_service, "_confirm_room_scope",
                             side_effect=lambda paths, data: self.calls.append(("rooms", data["reviewer"], data["candidate_fingerprint"], data["rows"]))),
                patch.object(ai_preliminary_service, "_calculate", side_effect=lambda web, project, scope="full": self.calls.append(("calculate", scope))),
                patch.object(job_service, "apply_roof_answer", side_effect=lambda web, project: self.calls.append("answers")),
                patch.object(service, "_resolve_inputs", side_effect=lambda web, project_id: self.calls.append("inputs"))]

    def run_job(self, data, assemble_errors=()):
        active = self.patches(assemble_errors)
        for item in active:
            item.start()
        try:
            started = service.start(self.web, self.web.project, data)
            return started, finish(self.web.project)
        finally:
            for item in active:
                item.stop()

    def test_the_steps_run_in_order_with_the_persons_room_choices_and_report_the_total(self):
        job_service.save_job_setup(self.web.project, {"above": "floor"})
        started, done = self.run_job({"include": {"shop": False, "store": True}, "reviewer": "Sam"})
        self.assertEqual(started["status"], "running")
        self.assertEqual(done["status"], "done")
        self.assertEqual((done["total_kw"], done["inputs_resolved"], done["requested_by"]), (34.4, False, "Sam"))
        self.assertEqual(self.calls[0], "answers")
        self.assertEqual(self.calls[1], "model")
        rooms = self.calls[2]
        self.assertEqual(rooms[:3], ("rooms", "Sam", "fp"))
        # Shop unticked; the store has no area, so it can't be cooled even when ticked; the kitchen keeps the default.
        self.assertEqual(rooms[3], [{"key": "kitchen", "include": True, "reason": ""},
                                    {"key": "shop", "include": False, "reason": "Excluded by room selection."},
                                    {"key": "store", "include": False, "reason": "AI could not resolve a supported room use or area."}])

    def test_a_houses_windows_are_placed_on_the_current_rooms_before_the_model_is_built(self):
        # The sample house's full run (12 Dec 2026): the window step last ran before the rooms were finished, so the load
        # used 0 of 19 windows on walls (18 once placed on the finished rooms) and still said "Ready for sizing".
        from backend import house_windows_service
        with patch.object(house_windows_service, "apply", side_effect=lambda web, project, root: self.calls.append(("windows", str(root)))):
            _, done = self.run_job({})
        self.assertEqual(done["status"], "done")
        names = [call if isinstance(call, str) else call[0] for call in self.calls]
        self.assertLess(names.index("windows"), names.index("model"))
        self.assertEqual(self.calls[names.index("windows")][1], str(self.root))

    def test_missing_reviewer_defaults_to_operator(self):
        job_service.save_job_setup(self.web.project, {"above": "floor"})
        _, done = self.run_job({"include": {"shop": False, "store": True}})
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["requested_by"], "Operator")
        rooms = next(call for call in self.calls if isinstance(call, tuple) and call[0] == "rooms")
        self.assertEqual(rooms[1], "Operator")
        self.assertEqual(self.calls[3], ("calculate", "full"))
        self.assertEqual(self.web.updated, 1)

    def test_missing_inputs_are_prepared_on_the_server_then_the_steps_run_again(self):
        _, done = self.run_job({}, assemble_errors=[ValueError("Missing required artifacts: room_use_resolution.")])
        self.assertEqual(done["status"], "done")
        self.assertTrue(done["inputs_resolved"])
        self.assertEqual([call if isinstance(call, str) else call[0] for call in self.calls],
                         ["model", "inputs", "model", "rooms", "calculate"])

    def test_other_errors_fail_the_job_with_their_reason_and_skip_the_resolver(self):
        _, failed = self.run_job({}, assemble_errors=[ValueError("Analyse the PDF before assembling an AI preliminary model.")])
        self.assertEqual((failed["status"], failed["step"]), ("failed", "model"))
        self.assertIn("Analyse the PDF", failed["error"])
        self.assertNotIn("inputs", self.calls)

    def test_phase_one_calculates_from_ai_resolved_rooms_without_waiting_for_manual_room_confirmation(self):
        _, done = self.run_job({"phase": "phase1_base_room"})
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["phase"], "phase1_base_room")
        self.assertNotIn("rooms", [call[0] if isinstance(call, tuple) else call for call in self.calls])
        self.assertIn(("calculate", "phase1_base_room"), self.calls)

    def test_current_input_set_skips_the_extra_assembly(self):
        from backend import skill_workflow_service
        (self.root / "ai_preliminary_input_set.json").write_text(json.dumps({"material": {"hourly_load_model": {"rooms": []}}}))
        with patch.object(ai_preliminary_service, "_stale_reasons", return_value=[]), \
                patch.object(skill_workflow_service, "take_in_downstream"):
            _, done = self.run_job({})
        self.assertEqual(done["status"], "done")
        self.assertNotIn("model", self.calls)

    def test_a_finished_calculation_records_the_review_it_used_as_current(self):
        from backend import skill_workflow_service
        (self.root / "skill_workflow_run.json").write_text(json.dumps({"run_id": "r7", "scope": "phase1_envelope"}))
        with patch.object(skill_workflow_service, "take_in_downstream") as take_in:
            _, done = self.run_job({"include": {"shop": False, "store": True}})
        self.assertEqual(done["status"], "done")
        take_in.assert_called_once()
        self.assertEqual(take_in.call_args.args[1], "r7")

    def test_a_calculation_that_stops_after_rebuilding_the_model_still_takes_in_the_review(self):
        # Turramurra (2026-11-18): the model was rebuilt from the review's answers, then the calculation failed
        # ("Missing required artifacts: hourly load model"), and the review looked out of date.
        from backend import skill_workflow_service
        (self.root / "skill_workflow_run.json").write_text(json.dumps({"run_id": "r8", "scope": "phase1_envelope"}))
        with patch.object(skill_workflow_service, "take_in_downstream") as take_in:
            _, failed = self.run_job({}, assemble_errors=[ValueError("Analyse the PDF before assembling an AI preliminary model.")])
        self.assertEqual(failed["status"], "failed")
        take_in.assert_called_once()
        self.assertEqual(take_in.call_args.args[1], "r8")

    def test_the_jobs_phase_one_note_is_added_to_the_reports_own_note_not_written_over_it(self):
        own = "Shop: every wall and the ceiling face conditioned space, so its envelope load is 0 kW."
        (self.root / "phase1_base_room_load_report.json").write_text(json.dumps({"phase1_automation_note": own,
                                                                                 "included_scope_peak": {"final_design_total_kw": 0.0}}))
        with patch.object(service, "phase1_readiness", return_value={"ready": True, "reasons": [], "usable_rooms": ["shop"], "exceptions": ["Store"]}):
            self.run_job({"phase": "phase1_base_room"})
        saved = json.loads((self.root / "phase1_base_room_load_report.json").read_text())
        self.assertEqual(saved["phase1_automation_note"], "Unresolved or excluded rooms: Store. " + own)

    def test_input_resolution_never_starts_a_skills_run_with_or_without_consent(self):
        from backend import model_input_resolution_service, skill_workflow_service
        for consent in (False, True):
            (self.root / "vision_extraction_settings.json").write_text(json.dumps({"owner_opt_in": consent}))
            (self.root / "skill_workflow_run.json").unlink(missing_ok=True)
            with patch.object(skill_workflow_service, "post") as start, \
                    patch.object(model_input_resolution_service, "post", return_value={}) as resolve:
                service._resolve_inputs(self.web, "job")
            start.assert_not_called()
            resolve.assert_called_once_with(self.web, self.web.project, {"action": "resolve"})
            resolve.reset_mock()

    def test_input_resolution_waits_for_an_already_running_pdf_review(self):
        import threading
        from backend import model_input_resolution_service, skill_workflow_service
        run = threading.Event()
        run.set()
        skill_workflow_service._RUNNING.add("job")
        (self.root / "skill_workflow_run.json").write_text(json.dumps({"scope": "pdf_review", "status": "running"}))

        def finish_review():
            time.sleep(0.04)
            skill_workflow_service._RUNNING.discard("job")
            run.clear()

        thread = threading.Thread(target=finish_review)
        thread.start()
        try:
            with patch.object(skill_workflow_service, "post") as start, \
                    patch.object(model_input_resolution_service, "post", side_effect=lambda *_args: self.calls.append("resolved")):
                service._resolve_inputs(self.web, "job")
            self.assertFalse(run.is_set())
            self.assertIn("resolved", self.calls)
            start.assert_not_called()
        finally:
            thread.join()
            skill_workflow_service._RUNNING.discard("job")

    def test_no_cooled_room_with_an_area_stops_before_calculating(self):
        _, failed = self.run_job({"include": {"kitchen": False, "shop": False}})
        self.assertEqual(failed["status"], "failed")
        self.assertIn("No room has an area", failed["error"])
        self.assertNotIn("calculate", self.calls)

    def test_two_project_entries_on_one_folder_share_one_run(self):
        import threading
        gate = threading.Event()
        twin = {**self.web.project, "id": "job-copy"}            # a second entry pointing at the same folder
        active = self.patches()
        for item in active:
            item.start()
        try:
            with patch.object(job_service, "apply_roof_answer", side_effect=lambda web, project: gate.wait(5)):
                job_service.save_job_setup(self.web.project, {"above": "floor"})
                first = service.start(self.web, self.web.project, {})
                second = service.start(self.web, twin, {})
                gate.set()
                done = finish(self.web.project)
        finally:
            for item in active:
                item.stop()
        self.assertTrue(second["deduplicated"])
        self.assertEqual(second["job_id"], first["job_id"])
        self.assertEqual(done["status"], "done")

    def test_a_run_owned_by_another_live_server_process_is_joined_not_replaced(self):
        import os
        from backend import job_runner
        (self.root / service.JOB_FILE).write_text(json.dumps({"job_id": "other", "status": "running", "step": "model", "pid": os.getpid() + 100000}))
        with patch.object(job_runner, "_process_alive", side_effect=lambda pid: pid == os.getpid() + 100000):
            self.assertEqual(service.status(None, self.web.project)["status"], "running")
            joined = service.start(self.web, self.web.project, {})
        self.assertTrue(joined["deduplicated"])
        self.assertEqual(joined["job_id"], "other")
        with patch.object(job_runner, "_process_alive", return_value=False):
            self.assertEqual(service.status(None, self.web.project)["status"], "interrupted")

    def test_bad_room_choices_are_refused_and_a_restart_shows_interrupted(self):
        with self.assertRaisesRegex(ValueError, "true or false"):
            service.start(self.web, self.web.project, {"include": {"shop": "no"}})
        (self.root / service.JOB_FILE).write_text(json.dumps({"job_id": "old", "status": "running", "step": "calculate"}))
        self.assertEqual(service.status(None, self.web.project)["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()


class FullLoadPossible(unittest.TestCase):
    """The summary offers "Work out the full load" only when the full run's own rule (_rows) would include a room."""

    def check(self, candidates, cooled=None, input_set=None, stale=()):
        from backend import ai_preliminary_service, quick_fix_service
        compact = {"input_set": {"rooms": []} if input_set is None else input_set}
        with patch.object(ai_preliminary_service, "_paths", return_value={"current_set": "set", "root": "/tmp/x"}), \
                patch.object(ai_preliminary_service, "_file_derived", return_value=compact), \
                patch.object(ai_preliminary_service, "_stale_reasons", return_value=list(stale)), \
                patch.object(ai_preliminary_service, "_room_scope_state", return_value={"candidates": candidates}), \
                patch.object(quick_fix_service, "cooled_choices", return_value=cooled or {}):
            return service.full_load_possible({"id": "p", "review_dir": "/tmp/x"})

    def test_a_room_with_resolved_use_and_area_is_enough(self):
        self.assertTrue(self.check([{"key": "a", "status": "calculated", "area_m2": 12.0}]))

    def test_unresolved_rooms_or_rooms_marked_not_cooled_are_not(self):
        self.assertFalse(self.check([{"key": "a", "status": "needs_use", "area_m2": 20.0},
                                     {"key": "b", "status": "calculated", "area_m2": None}]))
        self.assertFalse(self.check([{"key": "a", "status": "calculated", "area_m2": 12.0}], cooled={"a": False}))

    def test_out_of_date_inputs_offer_it_because_the_run_rebuilds_them_first(self):
        # Codex review: a correction saved since the last rebuild can make a room calculable; the run sees it.
        self.assertTrue(self.check([{"key": "a", "status": "needs_use", "area_m2": None}], stale=["quick_fixes"]))

    def test_no_model_yet_says_no_and_unreadable_files_let_the_run_say_why(self):
        self.assertFalse(self.check([], input_set={}))
        from backend import ai_preliminary_service
        with patch.object(ai_preliminary_service, "_paths", side_effect=OSError("gone")):
            self.assertTrue(service.full_load_possible({"id": "p", "review_dir": "/tmp/x"}))


class RangeWaitsForTheSavedView(unittest.TestCase):
    """Fix wave C, finding A(3)/B: range work stays paused until the finished full load's view is saved. The calculation
    released the user-calculation lock before its worker saved the view, so a range case started beside the save and
    the page's wait for the new figures could run out."""

    def setUp(self):
        user_calculation_lock.isolate(self)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = {"id": "job", "review_dir": self.temp.name}

    def range_could_start(self):
        import fcntl
        from backend import assumption_range_service
        with assumption_range_service._USER_CALCULATION_LOCK.open("a+b") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(handle, fcntl.LOCK_UN)
            return True

    def test_range_work_stays_paused_until_the_view_is_saved(self):
        import os
        from backend import setpoint_comparison_service
        seen = {}
        fields = {"phase": "full", "include": {}, "reviewer": "Sam"}
        with patch.dict(os.environ, {"ARCHIE_JOB_WORKER": "1"}), \
                patch.object(service, "_run_calculation", return_value={}), \
                patch("backend.fingerprint_cache.warm"), \
                patch("backend.job_service._saved_result_facts"), \
                patch.object(service, "maybe_start_phase1"), \
                patch.object(setpoint_comparison_service, "precompute_in_background",
                             side_effect=lambda *_: seen.setdefault("precompute", self.range_could_start())), \
                patch.object(ai_preliminary_service, "save_workspace_view",
                             side_effect=lambda *_: seen.setdefault("view", self.range_could_start())):
            record = service._JOB._create(self.project, fields)
            service._JOB._run(None, self.project, record["job_id"], fields,
                              lambda web, project_id, step: service.run_job(web, project_id, step, fields, project=self.project))
        self.assertEqual(seen["view"], False)
        self.assertTrue(self.range_could_start())
