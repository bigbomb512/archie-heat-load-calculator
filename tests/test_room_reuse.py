"""A recalculation reuses a room's saved hours when nothing it reads has changed, and gives exactly the same report.

User, 19 Dec 2026: a contractor fixing a few values shouldn't wait for every room to be worked out again."""

import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai import ai_preliminary, hourly_loads, internal_gains_resolution, room_use_resolution


def _input_set(rooms=(("Shop", 150), ("Office", 20), ("Store", 12))):
    building = {"spaces": [{"name": name, "level_name": "Ground", "area_m2": area,
                            "evidence": [{"page": 2, "excerpt": name.upper()}]} for name, area in rooms]}
    proposal = {"rooms": [{"kind": "room", "label": name, "level_name": "Ground", "area_m2": area,
                           "preliminary_profile_id": "retail", "page": 2} for name, area in rooms]}
    use = room_use_resolution.resolve(building, proposal=proposal, source_fingerprints={})
    gains = internal_gains_resolution.resolve(building, proposal=proposal, room_use=use, pack=ai_preliminary.load_pack(),
                                              source_fingerprints={"proposal": "a"})
    return ai_preliminary.assemble(building, preliminary_proposal=proposal, room_use_resolution=use,
                                   internal_gains_resolution=gains)


def _same(test, first, second):
    test.assertEqual(json.dumps(first, sort_keys=True), json.dumps(second, sort_keys=True))


class CountingRooms:
    """Counts the rooms actually worked out (not reused)."""
    def __init__(self):
        self.count = 0
        self.original = hourly_loads.calculate_room_hours

    def __call__(self, *args, **kwargs):
        self.count += 1
        return self.original(*args, **kwargs)


class RoomReuseTests(unittest.TestCase):
    def test_a_second_run_reuses_every_room_and_gives_the_same_report(self):
        input_set = _input_set()
        fresh = ai_preliminary.calculate(copy.deepcopy(input_set))
        store = hourly_loads.RoomStore()
        first = ai_preliminary.calculate(copy.deepcopy(input_set), room_store=store)
        counter = CountingRooms()
        with patch.object(hourly_loads, "calculate_room_hours", counter):
            second = ai_preliminary.calculate(copy.deepcopy(input_set), room_store=store)
        _same(self, fresh, first)
        _same(self, fresh, second)
        self.assertEqual(counter.count, 0)

    def test_after_one_room_changes_only_that_room_is_worked_out_and_the_report_matches_a_full_run(self):
        store = hourly_loads.RoomStore()
        ai_preliminary.calculate(_input_set(), room_store=store)
        edited = _input_set((("Shop", 150), ("Office", 26), ("Store", 12)))
        fresh = ai_preliminary.calculate(copy.deepcopy(edited))
        counter = CountingRooms()
        with patch.object(hourly_loads, "calculate_room_hours", counter):
            reused = ai_preliminary.calculate(copy.deepcopy(edited), room_store=store)
        _same(self, fresh, reused)
        days = len([row for row in edited["material"]["design_day_scenarios"]["scenarios"]
                    if row["scenario_id"] == "ai_preliminary_cooling_day"
                    or row["scenario_id"].startswith("ai_preliminary_month_") or row["scenario_id"] == "ai_preliminary_humid_day"])
        self.assertGreater(counter.count, 0)
        self.assertLessEqual(counter.count, days)   # the Office alone, once per design day

    def test_other_rooms_entries_in_the_shared_lists_dont_make_a_room_look_changed(self):
        # Turramurra, 19 Dec 2026: one room's edit renamed and reordered entries for other rooms in the schedule
        # library and the preliminary policy's surface list, and every room was worked out again.
        store = hourly_loads.RoomStore()
        input_set = _input_set()
        ai_preliminary.calculate(copy.deepcopy(input_set), room_store=store)
        moved = copy.deepcopy(input_set)
        library = moved["material"]["schedule_library"]
        extra = copy.deepcopy(library["schedules"][0])
        extra["schedule_id"] = "equipment-zone-another-room-source-1"
        library["schedules"].insert(0, extra)
        policy = moved["material"]["preliminary_policy"]
        policy["surface_ids"] = ["ai-preliminary-surface-another-room", *reversed(policy.get("surface_ids", []))]
        fresh = ai_preliminary.calculate(copy.deepcopy(moved))
        counter = CountingRooms()
        with patch.object(hourly_loads, "calculate_room_hours", counter):
            reused = ai_preliminary.calculate(copy.deepcopy(moved), room_store=store)
        _same(self, fresh, reused)
        self.assertEqual(counter.count, 0)

    def test_a_change_to_a_rooms_own_schedule_reworks_it(self):
        store = hourly_loads.RoomStore()
        input_set = _input_set()
        ai_preliminary.calculate(copy.deepcopy(input_set), room_store=store)
        changed = copy.deepcopy(input_set)
        room = changed["material"]["hourly_load_model"]["rooms"][0]
        people = room["schedule_assignments"]["people"]
        schedule = next(row for row in changed["material"]["schedule_library"]["schedules"] if row["schedule_id"] == people)
        for profile in schedule["day_profiles"].values():
            profile["values"] = [min(1.0, value + 0.1) for value in profile["values"]]
        fresh = ai_preliminary.calculate(copy.deepcopy(changed))
        counter = CountingRooms()
        with patch.object(hourly_loads, "calculate_room_hours", counter):
            reused = ai_preliminary.calculate(copy.deepcopy(changed), room_store=store)
        _same(self, fresh, reused)
        self.assertGreater(counter.count, 0)

    def test_a_reused_room_cannot_be_changed_by_what_the_report_does_with_it(self):
        store = hourly_loads.RoomStore()
        input_set = _input_set()
        first = ai_preliminary.calculate(copy.deepcopy(input_set), room_store=store)
        first["scenario_results"][0]["rooms"][0]["peak"] = "changed by the report"
        second = ai_preliminary.calculate(copy.deepcopy(input_set), room_store=store)
        self.assertNotEqual(second["scenario_results"][0]["rooms"][0]["peak"], "changed by the report")

    def test_the_store_keeps_only_the_last_runs_rooms_and_round_trips_through_text(self):
        store = hourly_loads.RoomStore()
        ai_preliminary.calculate(_input_set(), room_store=store)
        used = len(store.saved())
        ai_preliminary.calculate(_input_set((("Shop", 150), ("Office", 26), ("Store", 12))), room_store=store)
        self.assertEqual(len(store.saved()), used)
        again = hourly_loads.RoomStore(json.loads(json.dumps(store.saved())))
        counter = CountingRooms()
        with patch.object(hourly_loads, "calculate_room_hours", counter):
            ai_preliminary.calculate(_input_set((("Shop", 150), ("Office", 26), ("Store", 12))), room_store=again)
        self.assertEqual(counter.count, 0)

    def test_a_change_to_the_calculation_code_reworks_every_room(self):
        store = hourly_loads.RoomStore()
        ai_preliminary.calculate(_input_set(), room_store=store)
        counter = CountingRooms()
        with patch.object(hourly_loads, "_code_fingerprint", return_value="another version"), \
             patch.object(hourly_loads, "calculate_room_hours", counter):
            ai_preliminary.calculate(_input_set(), room_store=store)
        self.assertGreater(counter.count, 0)

    def test_a_result_that_cannot_be_saved_is_used_as_worked_out_and_not_saved(self):
        store = hourly_loads.RoomStore()
        self.assertFalse(store.put("k", {"value": float("nan")}))
        self.assertFalse(store.put("k", {"value": {1, 2}}))
        self.assertEqual(store.saved(), {})

    def test_rooms_linked_by_coupling_or_transfer_air_are_never_reused(self):
        room = {"room_id": "a", "cooling_load": {"envelope_surfaces": [{"room_coupling": {"enabled": True}}]}}
        plain = {"room_id": "b", "cooling_load": {"envelope_surfaces": []}}
        transfer = {"room_id": "c", "cooling_load": {},
                    "unapproved_components": [{"component_type": "transfer_air", "calculation_status": "calculated"}]}
        placeholder = {"room_id": "d", "cooling_load": {},
                       "unapproved_components": [{"component_type": "transfer_air", "calculation_status": "not_assessed"}]}
        self.assertFalse(hourly_loads._reusable_rooms([room, plain]))
        self.assertEqual(hourly_loads._reusable_rooms([plain, transfer, placeholder]), {"b", "d"})


class SavedFileTests(unittest.TestCase):
    def test_the_job_folders_zip_round_trips_and_a_damaged_one_reworks_every_room(self):
        from backend import ai_preliminary_service as service
        with TemporaryDirectory() as folder:
            paths = {"root": Path(folder)}
            store = service._room_hours_store(paths, "full")
            ai_preliminary.calculate(_input_set(), room_store=store)
            service._save_room_hours_store(paths, "full", store)
            self.assertTrue((Path(folder) / "room_hours_full.zip").exists())
            self.assertFalse(list(Path(folder).glob("*.json")))   # not part of the job's saved state
            again = service._room_hours_store(paths, "full")
            counter = CountingRooms()
            with patch.object(hourly_loads, "calculate_room_hours", counter):
                ai_preliminary.calculate(_input_set(), room_store=again)
            again.file.close()
            self.assertEqual(counter.count, 0)
            (Path(folder) / "room_hours_full.zip").write_bytes(b"not a zip")
            damaged = service._room_hours_store(paths, "full")
            counter = CountingRooms()
            with patch.object(hourly_loads, "calculate_room_hours", counter):
                ai_preliminary.calculate(_input_set(), room_store=damaged)
            self.assertGreater(counter.count, 0)


if __name__ == "__main__":
    unittest.main()
