"""A typed area makes the model out of date (19 Dec 2026). On a shop (Happy Cap, Melrose Park copy) an area typed in
the Rooms step or the needs list (job_service.save_area_override) changed no freshness fingerprint: the next
calculation kept the old area and the old kW (Dining doubled to 10.87 m², the load stayed 3.3715 kW on 5.44 m²).
Houses were caught only because their window step rewrote a watched file; typed heights had the same gap (9 Dec)."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from backend import ai_preliminary_service as service


def _overrides(folder, rows):
    (Path(folder) / "room_area_overrides.json").write_text(json.dumps({"schema_version": 1, "overrides": rows}))


class TypedAreaFreshnessTests(unittest.TestCase):
    def test_a_job_without_typed_areas_has_no_key(self):
        with TemporaryDirectory() as folder:
            self.assertEqual(service._area_fingerprint({"root": Path(folder)}), {})
            _overrides(folder, [])
            self.assertEqual(service._area_fingerprint({"root": Path(folder)}), {})

    def test_a_typed_area_has_a_key_that_follows_its_value(self):
        with TemporaryDirectory() as folder:
            _overrides(folder, [{"room_id": "room-use:ground:dining", "area_m2": 10.87}])
            first = service._area_fingerprint({"root": Path(folder)})
            self.assertEqual(set(first), {"room_area_overrides"})
            _overrides(folder, [{"room_id": "room-use:ground:dining", "area_m2": 12.0}])
            self.assertNotEqual(service._area_fingerprint({"root": Path(folder)}), first)

    def test_clearing_every_typed_area_is_a_change_too(self):
        self.assertIn("room_area_overrides", service.OPTIONAL_SOURCES)

    def test_an_area_typed_during_a_rebuild_is_marked_against_its_own_key(self):
        self.assertEqual(service.PERSON_ANSWER_FILES["room_area_overrides.json"], "room_area_overrides")


if __name__ == "__main__":
    unittest.main()
