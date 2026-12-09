"""Starting the building load after a saved fix rebuilds out-of-date inputs first, instead of refusing.

8 Dec 2026, reproduced on a copy of a saved job: one quick-fix save (a rename) left only "quick_fixes" out of date, and
the Fix tab's update was refused with "Rebuilding calculation inputs from the finished drawing review is required."
The calculation itself rebuilds stale inputs (run_job), but the readiness check before it refused first.
"""
import tempfile
import threading
import unittest
from unittest.mock import patch

from backend import ai_preliminary_service, calculation_service as service, skill_workflow_service

STALE = "Rebuilding calculation inputs from the finished drawing review is required."


class StartAfterFixes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = {"id": "job", "review_dir": folder.name}
        self.model = {"status": "stale"}
        self.assembled = []
        patches = [
            patch.object(service, "_phase1_drawing_problems", return_value=[]),
            patch.object(ai_preliminary_service, "get", side_effect=lambda *_a, **_k: dict(self.model)),
            patch.object(ai_preliminary_service, "_assemble", side_effect=self.assemble),
            patch.object(skill_workflow_service, "take_in_downstream"),
            patch("backend.job_runner.read_json", return_value={"run_id": "review-1"}),
            patch.object(service._JOB, "start", return_value={"status": "queued"}),
            patch.object(service._JOB, "status", return_value={"status": "done"}),
        ]
        self.mocks = {}
        for item in patches:
            self.mocks[getattr(item, "attribute", "")] = item.start()
            self.addCleanup(item.stop)

    def assemble(self, _web, _project, **_kwargs):
        self.assembled.append(_kwargs.get("source"))
        self.model = {"status": "current", "phase1_base_room_load_report": {"status": "calculated"},
                      "phase1_base_room_load_report_stale": True}

    def readiness(self, *_args):
        return ({"ready": False, "reasons": [STALE], "usable_rooms": [], "exceptions": []} if self.model["status"] == "stale"
                else {"ready": True, "reasons": [], "usable_rooms": ["bed"], "exceptions": []})

    def test_out_of_date_inputs_are_rebuilt_then_the_building_load_starts(self):
        with patch.object(service, "phase1_readiness", side_effect=self.readiness):
            result = service.start(None, self.project, {"phase": "phase1_base_room", "reviewer": "Quick fixes"})
        self.assertEqual(result, {"status": "queued"})
        self.assertEqual(self.assembled, ["phase1_start_after_fixes"])
        self.mocks["take_in_downstream"].assert_called_once_with(self.project, "review-1")

    def test_unsettled_drawings_still_refuse_and_nothing_is_rebuilt(self):
        self.mocks["_phase1_drawing_problems"].return_value = ["Prepare the drawing set first."]
        refusal = {"ready": False, "reasons": ["Prepare the drawing set first."], "usable_rooms": [], "exceptions": []}
        with patch.object(service, "phase1_readiness", return_value=refusal), \
             self.assertRaisesRegex(ValueError, "Prepare the drawing set first."):
            service.start(None, self.project, {"phase": "phase1_base_room"})
        self.assertEqual(self.assembled, [])
        self.mocks["start"].assert_not_called()

    def test_current_inputs_are_not_rebuilt(self):
        self.model = {"status": "current", "phase1_base_room_load_report": {"status": "calculated"},
                      "phase1_base_room_load_report_stale": True}
        with patch.object(service, "phase1_readiness", side_effect=self.readiness):
            service.start(None, self.project, {"phase": "phase1_base_room"})
        self.assertEqual(self.assembled, [])

    def test_a_running_calculation_is_joined_without_rebuilding(self):
        self.mocks["status"].return_value = {"status": "running"}
        with patch.object(service, "phase1_readiness", side_effect=self.readiness):
            service.start(None, self.project, {"phase": "phase1_base_room"})
        self.assertEqual(self.assembled, [])

    def test_the_readiness_check_alone_never_rebuilds(self):
        # Pages ask for readiness on every visit: only the start request may write.
        readiness = service.phase1_readiness(None, self.project)
        self.assertEqual((readiness["ready"], readiness["reasons"]), (False, [STALE]))
        self.assertEqual(self.assembled, [])



class SaveDuringRebuild(unittest.TestCase):
    """Codex review, 9 Dec 2026: the rebuild runs before the calculation is marked running, so a second quick-fix save
    (another tab) could land mid-rebuild and leave the model built from the old fix but marked current."""

    def test_a_save_waits_for_the_rebuild_then_is_refused_while_the_calculation_runs(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        project = {"id": "job", "review_dir": folder.name}
        state = {"model": "stale", "job": "none"}
        in_rebuild, release = threading.Event(), threading.Event()

        def assemble(*_args, **_kwargs):
            in_rebuild.set()
            release.wait(5)
            state["model"] = "current"

        def job_start(*_args, **_kwargs):
            state["job"] = "running"
            return {"status": "running"}

        ready = {"ready": True, "reasons": [], "usable_rooms": ["bed"], "exceptions": []}
        saved, outcome = [], {}
        with patch.object(service, "_phase1_drawing_problems", return_value=[]), \
             patch.object(ai_preliminary_service, "get", side_effect=lambda *_a, **_k: {"status": state["model"]}), \
             patch.object(ai_preliminary_service, "_assemble", side_effect=assemble), \
             patch.object(skill_workflow_service, "take_in_downstream"), \
             patch("backend.job_runner.read_json", return_value={}), \
             patch.object(service, "phase1_readiness", return_value=ready), \
             patch.object(service._JOB, "start", side_effect=job_start), \
             patch.object(service._JOB, "status", side_effect=lambda _p: {"status": state["job"]}):
            starter = threading.Thread(target=service.start, args=(None, project, {"phase": "phase1_base_room"}))
            starter.start()
            self.assertTrue(in_rebuild.wait(5))

            def save():
                try:
                    service.save_when_idle(project, lambda: saved.append("1.2 m awning"))
                except ValueError as error:
                    outcome["error"] = str(error)
            saver = threading.Thread(target=save)
            saver.start()
            saver.join(0.3)
            self.assertTrue(saver.is_alive(), "the save must wait while the inputs are being rebuilt")
            release.set()
            starter.join(5)
            saver.join(5)
        self.assertEqual(saved, [])
        self.assertEqual(outcome["error"], "A calculation is running. Wait for it to finish, then save the fixes.")

    def test_a_save_with_nothing_running_goes_through(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(service._JOB, "status", return_value={"status": "done"}):
            self.assertEqual(service.save_when_idle({"id": "job", "review_dir": folder.name}, lambda: {"applied": []}),
                             {"applied": []})

if __name__ == "__main__":
    unittest.main()
