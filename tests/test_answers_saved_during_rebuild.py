"""An answer saved while the model is being rebuilt leaves the model out of date, never current with the old answer.

Codex review, 9 Dec 2026: glass answers, typed room areas and room joins/splits are saved without the job lock. The
model's input fingerprints are taken at the end of the rebuild, so an answer saved mid-rebuild was fingerprinted as if
the model used it, and the model read "current" while built from the old answer.
"""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import ai_preliminary_service as service, calculation_service, room_join_service

SOURCES = {"quick_fixes": "qf-1", "glazing_answers": "glass-1", "construction_answers": "walls-1",
           "unconditioned_answers": "u-1", "exhaust_answers": "e-1", "hours_answers": "h-1",
           "preliminary_geometry_resolution": "geo-1", "room_use_resolution": "use-1"}


class AnswersSavedDuringRebuild(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = {"root": self.root}
        for name in ("quick_fixes.json", "glazing_answers.json", "room_area_overrides.json"):
            (self.root / name).write_text(json.dumps({"schema_version": 1}))
        patcher = patch.object(service, "_sources", side_effect=lambda _paths: dict(SOURCES))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_nothing_saved_meanwhile_keeps_the_fingerprints(self):
        started = service._person_answers_signature(self.paths)
        self.assertEqual(service._sources_unless_answered_meanwhile(self.paths, started), SOURCES)

    def test_each_answer_saved_meanwhile_marks_its_own_input_out_of_date(self):
        cases = {"quick_fixes.json": "quick_fixes", "glazing_answers.json": "glazing_answers",
                 "construction_answers.json": "construction_answers", "hours_answers.json": "hours_answers",
                 "room_area_overrides.json": "preliminary_geometry_resolution", "room_joins.json": "room_joins",
                 "room_height_overrides.json": "room_height_overrides"}
        for name, key in cases.items():
            with self.subTest(name):
                started = service._person_answers_signature(self.paths)
                (self.root / name).write_text(json.dumps({"schema_version": 1, "changed": name}))
                sources = service._sources_unless_answered_meanwhile(self.paths, started)
                self.assertEqual(sources[key], service.ANSWERED_DURING_REBUILD)
                self.assertEqual({k: v for k, v in sources.items() if k != key},
                                 {k: v for k, v in SOURCES.items() if k != key})

    def test_the_marker_never_matches_a_real_fingerprint(self):
        # So the freshness check calls the model out of date until it is rebuilt with the new answer.
        started = service._person_answers_signature(self.paths)
        (self.root / "glazing_answers.json").write_text(json.dumps({"schema_version": 1, "rooms": {"Bed 1": {}}}))
        recorded = service._sources_unless_answered_meanwhile(self.paths, started)
        with patch.object(service, "_current_sources", return_value=dict(SOURCES)):
            self.assertEqual(service._stale_reasons(self.paths, {"dependency_fingerprints": recorded}), ["glazing_answers"])


    def test_a_file_deleted_meanwhile_still_reads_out_of_date(self):
        # room_joins only has a fingerprint while its file exists: deleting it mid-rebuild must not lose the marker.
        (self.root / "room_joins.json").write_text(json.dumps({"joins": [{"id": "j1"}]}))
        started = service._person_answers_signature(self.paths)
        (self.root / "room_joins.json").unlink()
        recorded = service._sources_unless_answered_meanwhile(self.paths, started)
        with patch.object(service, "_current_sources", return_value=dict(SOURCES)):
            self.assertEqual(service._stale_reasons(self.paths, {"dependency_fingerprints": recorded}), ["room_joins"])


class TypedHeightsAreAnInput(unittest.TestCase):
    """Codex review, 9 Dec 2026, confirmed on a job copy: a typed ceiling height never made the model out of date, so an
    update could skip the rebuild and leave the height unused."""

    def test_a_typed_height_changes_the_input_fingerprints_and_none_adds_no_key(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        paths = {"root": root}
        self.assertNotIn("room_height_overrides", service._height_fingerprint(paths))
        # A legacy file with no typed heights adds no key either, so its job's results stay current.
        (root / "room_height_overrides.json").write_text(json.dumps({"schema_version": 1, "overrides": []}))
        self.assertNotIn("room_height_overrides", service._height_fingerprint(paths))
        (root / "room_height_overrides.json").write_text(json.dumps({"overrides": [{"room_id": "a", "ceiling_height_mm": 2700}]}))
        first = service._height_fingerprint(paths)["room_height_overrides"]
        (root / "room_height_overrides.json").write_text(json.dumps({"overrides": [{"room_id": "a", "ceiling_height_mm": 4000}]}))
        self.assertNotEqual(service._height_fingerprint(paths)["room_height_overrides"], first)


    def test_clearing_every_typed_height_or_join_reads_out_of_date(self):
        # Their key exists only while there is something in the file: a key the last rebuild had and that is gone now
        # means the answer was cleared, and the model must be rebuilt without it.
        paths = {"root": Path(tempfile.mkdtemp())}
        for key in ("room_height_overrides", "room_joins"):
            with self.subTest(key), patch.object(service, "_current_sources", return_value={"quick_fixes": "qf-1"}):
                previous = {"quick_fixes": "qf-1", key: "hash-of-the-old-answers"}
                self.assertEqual(service._stale_reasons(paths, {"dependency_fingerprints": previous}), [key])


class JoinSplitHoldTheJobLock(unittest.TestCase):
    """Codex review, 9 Dec 2026: a split read quick_fixes.json, a rename was saved meanwhile, and the split then wrote its
    older copy back, undoing the rename. Join and split now hold the job lock, like every quick-fix save."""

    def test_a_save_waits_for_a_split_to_finish(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        project = {"id": "job", "review_dir": folder.name}
        in_split, release, order = threading.Event(), threading.Event(), []

        def slow_split(*_args):
            in_split.set()
            release.wait(5)
            order.append("split written")
            return {"applied": []}

        with patch.object(calculation_service._JOB, "status", return_value={"status": "done"}), \
             patch.object(room_join_service, "split", side_effect=slow_split):
            splitter = threading.Thread(target=room_join_service._api,
                                        args=(None, project, {"action": "split", "join_id": "j1"}, "Rooms"))
            splitter.start()
            self.assertTrue(in_split.wait(5))
            saver = threading.Thread(target=calculation_service.save_when_idle,
                                     args=(project, lambda: order.append("rename saved")))
            saver.start()
            saver.join(0.3)
            self.assertTrue(saver.is_alive(), "a save must wait while a split reads and writes the quick fixes")
            release.set()
            splitter.join(5)
            saver.join(5)
        self.assertEqual(order, ["split written", "rename saved"])

    def test_join_and_split_are_still_refused_while_a_calculation_runs(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(calculation_service._JOB, "status", return_value={"status": "running"}), \
             self.assertRaisesRegex(ValueError, "A calculation is running. Wait for it to finish, then change the rooms."):
            room_join_service._api(None, {"id": "job", "review_dir": folder.name}, {"action": "split", "join_id": "j1"}, "Rooms")

if __name__ == "__main__":
    unittest.main()
