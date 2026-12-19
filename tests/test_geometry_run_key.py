"""The draft geometry reads only the room list kept in the run file (room_proposal.base_proposal), so writing the run
file's other parts doesn't make it build again (19 Dec 2026: 2.6 s on every Turramurra update)."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from backend import ai_preliminary_service as service


def _paths(folder):
    root = Path(folder)
    return {"root": root, "run": root / "ai_preliminary_run.json", "vision": root / "vision_response.json",
            "building": root / "building_evidence.json"}


class GeometryRunKeyTests(unittest.TestCase):
    def test_other_run_fields_leave_the_key_alone(self):
        with TemporaryDirectory() as folder:
            paths = _paths(folder)
            paths["run"].write_text(json.dumps({"local_room_inference_proposal": {"rooms": [{"label": "Kitchen"}]}, "status": "a"}))
            before = service._geometry_input_signature(paths)
            paths["run"].write_text(json.dumps({"local_room_inference_proposal": {"rooms": [{"label": "Kitchen"}]}, "status": "b", "assumptions": [1]}))
            self.assertEqual(service._geometry_input_signature(paths), before)

    def test_a_changed_room_list_changes_the_key(self):
        for field in ("local_room_inference_proposal", "manual_placeholder_proposal", "manual_placeholder_entities"):
            with self.subTest(field), TemporaryDirectory() as folder:
                paths = _paths(folder)
                paths["run"].write_text(json.dumps({field: {"rooms": [{"label": "Kitchen"}]}}))
                before = service._geometry_input_signature(paths)
                paths["run"].write_text(json.dumps({field: {"rooms": [{"label": "Kitchen"}, {"label": "Study"}]}}))
                self.assertNotEqual(service._geometry_input_signature(paths), before)

    def test_a_missing_or_broken_run_file_has_a_key_of_its_own(self):
        with TemporaryDirectory() as folder:
            paths = _paths(folder)
            missing = service._geometry_input_signature(paths)
            paths["run"].write_text("{broken")
            broken = service._geometry_input_signature(paths)
            paths["run"].write_text(json.dumps({}))
            self.assertEqual(len({missing, broken, service._geometry_input_signature(paths)}), 3)

    def test_the_run_key_covers_everything_the_geometry_reads_from_the_run_file(self):
        # base_proposal is the geometry's only reader of the run file; this pins that the key tracks its fields.
        import inspect
        from backend import room_proposal
        source = inspect.getsource(room_proposal.base_proposal)
        for field in service._GEOMETRY_RUN_FIELDS:
            self.assertIn(f'"{field}"', source)
        self.assertEqual(source.count('run.get("'), len(service._GEOMETRY_RUN_FIELDS))


class SkillManifestStampTests(unittest.TestCase):
    # Every calculation ends by stamping skill_workflow_run.json (take_in_downstream: downstream_taken_in_at,
    # updated_at). Nothing reads either stamp, but the geometry signature changed with them, so the first status check
    # after each calculation rebuilt the draft geometry only to fingerprint it (Turramurra, 19 Dec 2026: 4.8 s).
    def _manifest(self, paths, **fields):
        (paths["root"] / "skill_workflow_run.json").write_text(json.dumps(
            {"run_id": "r1", "source_fingerprint": "s1", "subskills": {"room_boundaries_areas": {"status": "completed"}},
             **fields}))

    def test_the_calculation_stamps_leave_the_key_alone(self):
        with TemporaryDirectory() as folder:
            paths = _paths(folder)
            self._manifest(paths, updated_at=1.0, downstream_taken_in_at=1.0)
            before = service._geometry_input_signature(paths)
            self._manifest(paths, updated_at=2.0, downstream_taken_in_at=2.0)
            self.assertEqual(service._geometry_input_signature(paths), before)

    def test_anything_else_in_the_manifest_changes_the_key(self):
        with TemporaryDirectory() as folder:
            paths = _paths(folder)
            self._manifest(paths, updated_at=1.0)
            before = service._geometry_input_signature(paths)
            self._manifest(paths, updated_at=1.0, run_id="r2")
            self.assertNotEqual(service._geometry_input_signature(paths), before)

    def test_a_broken_manifest_has_a_key_of_its_own(self):
        with TemporaryDirectory() as folder:
            paths = _paths(folder)
            self._manifest(paths)
            good = service._geometry_input_signature(paths)
            (paths["root"] / "skill_workflow_run.json").write_text("{broken")
            self.assertNotEqual(service._geometry_input_signature(paths), good)


class TypedAreaTests(unittest.TestCase):
    def test_a_typed_area_is_not_a_geometry_input(self):
        # The draft geometry is built from the drawings, traces and room list (room_proposal, current_artifact_input,
        # the skill proposals); none reads room_area_overrides.json. A typed area changes the room's area in the
        # traced-area records (apply_area_overrides) and the proposal, not the geometry, so it mustn't make the
        # geometry and its fingerprint be worked out again (Turramurra, 19 Dec 2026: geometry identical after a
        # typed area and a typed height).
        with TemporaryDirectory() as folder:
            paths = _paths(folder)
            before = service._geometry_input_signature(paths)
            (Path(folder) / "room_area_overrides.json").write_text(json.dumps({"overrides": [{"room_id": "a", "area_m2": 30}]}))
            self.assertEqual(service._geometry_input_signature(paths), before)


if __name__ == "__main__":
    unittest.main()
