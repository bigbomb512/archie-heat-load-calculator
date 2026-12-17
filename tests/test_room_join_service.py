import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import (ai_preliminary_service as loads, contractor_report, job_plan_service, need_answers_service,
                     job_summary_service, quick_fix_service, room_join_service as joins)


class JoinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = {"id": "job", "review_dir": str(self.root)}
        self.rooms = [{"room_id": "a", "label": "Ensuite (1)", "name": "Ensuite (1)", "level": "First Floor",
                       "area_m2": 8, "use_id": "bathroom", "cooled": True, "people": 2},
                      {"room_id": "b", "label": "Ensuite (2)", "name": "Ensuite (2)", "level": "First Floor",
                       "area_m2": 4, "use_id": "study", "cooled": False, "people": 1}]
        (self.root / "internal_gains_resolution.json").write_text(json.dumps({"records": [
            {"room_id": "a", "override": {"occupancy_count": {"value": 3, "reviewer": "old"}}},
            {"room_id": "b", "equipment": [{"origin": "typical_home_value", "name": "Fixed appliance"}],
             "override": {"occupancy_count": {"value": 1, "reviewer": "old"}}}]}))
        (self.root / "room_use_resolution.json").write_text(json.dumps({"records": [
            {"room_id": "a"}, {"room_id": "b"}]}))

    def test_validation(self):
        with patch.object(quick_fix_service, "get", return_value={"rooms": self.rooms, "uses": {"bathroom": "Bathroom"}}):
            for ids in ([], ["a"], ["a", "a"], ["a", "missing"]):
                with self.subTest(ids=ids), self.assertRaises(ValueError):
                    joins.join(None, self.project, {"room_ids": ids}, "Tester")
            with self.assertRaises(ValueError):
                joins.join(None, self.project, {"room_ids": ["a", "b"], "cooled": "yes"}, "Tester")
            with self.assertRaises(ValueError):
                joins.split(None, self.project, "missing", "Tester")
        with patch.object(quick_fix_service, "get", return_value={"rooms": [self.rooms[0], {**self.rooms[1], "level": "Ground"}], "uses": {}}):
            with self.assertRaises(ValueError):
                joins.join(None, self.project, {"room_ids": ["a", "b"]}, "Tester")

    def test_join_split_moves_people_and_restores_overrides(self):
        calls = []
        def save(_web, _project, data, _reviewer):
            calls.append(data)
            return {"applied": ["use and cooled unified"]}
        with patch.object(quick_fix_service, "get", return_value={"rooms": self.rooms, "uses": {"bathroom": "Bathroom"}}), \
             patch.object(quick_fix_service, "save", side_effect=save), \
             patch.object(need_answers_service, "apply", side_effect=lambda _web, _project, data: calls.append(data)), \
             patch.object(joins, "_apply_internal", side_effect=lambda *args: calls.append((args[2], args[3], args[4]))), \
             patch.object(joins, "_clear_internal", side_effect=lambda *args: calls.append((args[2], args[3], "clear"))), \
             patch.object(joins, "_restore_use", side_effect=lambda *args: calls.append((args[2], "restore-use"))):
            result = joins.join(None, self.project, {"room_ids": ["a", "b"], "people": 4}, "Tester")
            record = result["join"]
            self.assertEqual((record["name"], record["primary_id"], record["member_ids"]), ("Ensuite", "a", ["a", "b"]))
            self.assertEqual(calls[0]["rooms"], [{"room_id": "a", "cooled": True, "use": "bathroom"},
                                                   {"room_id": "b", "cooled": True, "use": "bathroom"}])
            self.assertTrue(any(isinstance(call, dict) and call.get("room") == "Ensuite (1)" and call.get("value") == 4 for call in calls))
            self.assertTrue(any(isinstance(call, dict) and call.get("room") == "Ensuite (2)" and call.get("value") == 0 for call in calls))
            self.assertIn(("b", "equipment", []), calls)
            self.assertEqual(joins.read(self.root)[0]["id"], record["id"])
            with self.assertRaises(ValueError):
                joins.join(None, self.project, {"room_ids": ["a", "b"]}, "Tester")
            with patch.object(joins, "_record", return_value={"override": {
                    "occupancy_count": {"note": f"room join {record['id']}"},
                    "equipment": {"note": f"room join {record['id']}"}}}):
                joins.split(None, self.project, record["id"], "Tester")
            self.assertEqual(joins.read(self.root), [])
            self.assertIn(("b", "occupancy_count", 1), calls)
            self.assertIn(("a", "occupancy_count", "clear"), calls)
            self.assertIn(("b", "equipment", "clear"), calls)

    def test_failed_join_changes_nothing(self):
        """A join that fails part-way (pilot, 16 Dec 2026: Wir, Wir (1), Wir (2)) leaves every saved file as it was."""
        (self.root / "quick_fixes.json").write_text(json.dumps({"version": 1, "rooms": {"a": {"label": "Ensuite (1)", "name": "Main ensuite"}}, "windows": {}}))
        names = ("quick_fixes.json", "room_use_resolution.json", "internal_gains_resolution.json")
        before = {name: (self.root / name).read_bytes() for name in names}

        def use(_web, _project, room_id, use, _reviewer):   # what the real use override does: rewrite the use file
            path = self.root / "room_use_resolution.json"
            data = json.loads(path.read_text())
            data["records"] = [{**row, "override": {"taxonomy_id": use}} if row["room_id"] == room_id else row for row in data["records"]]
            path.write_text(json.dumps(data))

        def answer(_web, _project, data):
            if data["room"] == "Ensuite (2)":
                raise ValueError("Choose the room this answer is for.")
            path = self.root / "internal_gains_resolution.json"
            path.write_text(path.read_text().replace('"value": 3', f'"value": {data["value"]}'))
        with patch.object(quick_fix_service, "get", return_value={"rooms": self.rooms, "uses": {"bathroom": "Bathroom"}}), \
             patch.object(quick_fix_service, "_apply_use", side_effect=use), \
             patch.object(need_answers_service, "apply", side_effect=answer):
            with self.assertRaisesRegex(ValueError, "Choose the room this answer is for."):
                joins.join(None, self.project, {"room_ids": ["a", "b"], "people": 4}, "Tester")
        self.assertEqual({name: (self.root / name).read_bytes() for name in names}, before)
        self.assertFalse((self.root / "room_joins.json").exists())
        self.assertEqual(joins.read(self.root), [])
        events = [json.loads(line) for line in (self.root / "audit_log.jsonl").read_text().splitlines()]
        self.assertEqual((events[-1]["action"], events[-1]["affected_ids"]), ("room_join_rolled_back", ["a", "b"]))

    def _failing_join(self, answer=None, audit=None, put_back=None):
        """Join a and b with the use and people steps writing their files, as the real services do."""
        def use(_web, _project, room_id, use, _reviewer):
            path = self.root / "room_use_resolution.json"
            data = json.loads(path.read_text())
            data["records"] = [{**row, "override": {"taxonomy_id": use}} if row["room_id"] == room_id else row for row in data["records"]]
            path.write_text(json.dumps(data))
        patches = [patch.object(quick_fix_service, "get", return_value={"rooms": self.rooms, "uses": {"bathroom": "Bathroom"}}),
                   patch.object(quick_fix_service, "_apply_use", side_effect=use),
                   patch.object(need_answers_service, "apply", side_effect=answer or (lambda *_args: None)),
                   patch.object(joins, "_apply_internal")]
        if audit:
            patches.append(patch.object(joins.productization, "append_audit_event", side_effect=audit))
        if put_back:
            patches.append(patch.object(joins, "_put_back", side_effect=put_back))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return lambda: joins.join(None, self.project, {"room_ids": ["a", "b"], "people": 4}, "Tester")

    def test_failed_join_keeps_a_concurrent_edit(self):
        """Another request (the room-use page, an answer) writes the use or people file while the join runs, without the
        job lock the join holds; the join's rollback must not undo that edit along with its own.
        Fix wave C ruling (finding E): the rollback puts back the join's own rooms (a, b) to what they were before the
        join and leaves every other room as it is now. Before, the whole file was kept as the other request left it,
        including room a's use; now a and b are the join's to undo, and the other request's edit is on room c."""
        uses = self.root / "room_use_resolution.json"
        uses.write_text(json.dumps({"records": [{"room_id": "a"}, {"room_id": "b"}, {"room_id": "c"}]}))
        concurrent = {"room_id": "c", "override": {"taxonomy_id": "study", "reviewer": "Someone else"}}

        def answer(_web, _project, data):
            if data["room"] == "Ensuite (2)":
                current = json.loads(uses.read_text())   # lands between the join's save and its failure
                current["records"] = [concurrent if row["room_id"] == "c" else row for row in current["records"]]
                uses.write_text(json.dumps(current))
                raise ValueError("Choose the room this answer is for.")
        run = self._failing_join(answer=answer)
        with self.assertRaisesRegex(ValueError, "Choose the room this answer is for."):
            run()
        self.assertEqual(json.loads(uses.read_text())["records"], [{"room_id": "a"}, {"room_id": "b"}, concurrent])
        self.assertFalse((self.root / "quick_fixes.json").exists())
        self.assertFalse((self.root / "room_joins.json").exists())
        events = [json.loads(line) for line in (self.root / "audit_log.jsonl").read_text().splitlines()]
        self.assertEqual(events[-1]["action"], "room_join_rolled_back")
        self.assertIn("room_use_resolution.json", events[-1]["remediation"])

    def test_an_unrelated_edit_made_during_a_join_step_survives_the_rollback(self):
        """Codex P1 (fix wave C): another user's save to an unrelated room lands while one of the join's own steps runs;
        the next step fails. The rollback undoes the join's rooms only, so the other user's save stays."""
        uses = self.root / "room_use_resolution.json"
        gains = self.root / "internal_gains_resolution.json"
        uses.write_text(json.dumps({"records": [{"room_id": "a"}, {"room_id": "b"}, {"room_id": "c"}]}))
        data = json.loads(gains.read_text())
        data["records"].append({"room_id": "c"})
        gains.write_text(json.dumps(data))
        other_use = {"room_id": "c", "override": {"taxonomy_id": "study", "reviewer": "Someone else"}}
        other_gains = {"room_id": "c", "override": {"occupancy_count": {"value": 2, "reviewer": "Someone else"}}}

        def answer(_web, _project, data):
            if data["room"] == "Ensuite (1)":
                # The join's people answer for a, and meanwhile another user's saves to room c in both files.
                current = json.loads(gains.read_text())
                current["records"] = [other_gains if row["room_id"] == "c" else
                                      {**row, "override": {"occupancy_count": {"value": data["value"], "reviewer": "Tester"}}}
                                      if row["room_id"] == "a" else row for row in current["records"]]
                gains.write_text(json.dumps(current))
                current = json.loads(uses.read_text())
                current["records"] = [other_use if row["room_id"] == "c" else row for row in current["records"]]
                uses.write_text(json.dumps(current))
                return
            raise ValueError("Choose the room this answer is for.")
        run = self._failing_join(answer=answer)
        with self.assertRaisesRegex(ValueError, "Choose the room this answer is for."):
            run()
        self.assertEqual(json.loads(uses.read_text())["records"], [{"room_id": "a"}, {"room_id": "b"}, other_use])
        records = {row["room_id"]: row for row in json.loads(gains.read_text())["records"]}
        self.assertEqual(records["c"], other_gains)
        self.assertEqual(records["a"]["override"], {"occupancy_count": {"value": 3, "reviewer": "old"}})

    def _use_artifact(self, dwelling, uses):
        """A room-use file the real validator accepts: {room id: taxonomy id}."""
        from ai import room_use_resolution as resolution
        categories = resolution.load_taxonomy()["categories"]
        records = [{"room_id": room_id, "taxonomy_id": use, "space_scope": categories[use]["space_scope"],
                    "preliminary_profile_id": categories[use].get("profile_id", ""),
                    "status": "excluded" if categories[use]["space_scope"] in resolution.EXCLUDED_SCOPES else "resolved"}
                   for room_id, use in uses.items()]
        return resolution.validate({**resolution.empty_room_use_resolution(), "records": records,
                                    "dwelling_context": {"is_dwelling": dwelling}})

    def _join_whose_use_step_resolves_the_house_as_not_a_dwelling(self, meanwhile=None):
        """Codex (fix wave C re-review): the house's uses are saved with the dwelling flag. The join's use step finds the
        file stale and resolves it again, now as not a dwelling (the file's metadata changed during the join), then the
        people step fails. Merging a's and b's house uses back into that file breaks the validator."""
        from ai import room_use_resolution as resolution
        from backend.vision_extraction_service import _atomic_json
        uses = self.root / "room_use_resolution.json"
        uses.write_text(json.dumps(self._use_artifact(True, {"a": "house_wet", "b": "house_bedroom", "c": "house_living"})))
        before = uses.read_bytes()

        def use(_web, _project, room_id, _use, _reviewer):   # the stale recovery's resolve, then the override
            _atomic_json(uses, self._use_artifact(False, {"a": "storage", "b": "residential", "c": "residential"}))

        def answer(_web, _project, _data):
            if meanwhile:
                meanwhile(uses)
            raise ValueError("Choose the room this answer is for.")
        run = self._failing_join(answer=answer)
        with patch.object(quick_fix_service, "_apply_use", side_effect=use):
            with self.assertRaisesRegex(ValueError, "Choose the room this answer is for."):
                run()
        resolution.validate(json.loads(uses.read_text()))      # the job can still read its uses
        events = [json.loads(line) for line in (self.root / "audit_log.jsonl").read_text().splitlines()]
        return uses, before, events[-1]

    def test_a_rollback_that_would_break_the_use_file_puts_the_whole_file_back_when_only_the_join_wrote_it(self):
        uses, before, event = self._join_whose_use_step_resolves_the_house_as_not_a_dwelling()
        self.assertEqual(uses.read_bytes(), before)
        self.assertIn("Put back: ", event["remediation"])
        self.assertIn("room_use_resolution.json", event["remediation"])

    def test_a_rollback_that_would_break_the_use_file_keeps_another_change_and_says_so(self):
        other = self._use_artifact(False, {"a": "storage", "b": "residential", "c": "office"})
        uses, _before, event = self._join_whose_use_step_resolves_the_house_as_not_a_dwelling(
            meanwhile=lambda path: path.write_text(json.dumps(other)))     # another request, after the join's write
        self.assertEqual(json.loads(uses.read_text()), other)
        self.assertIn("Not put back", event["remediation"])
        self.assertIn("room_use_resolution.json", event["remediation"].split("Not put back")[1])

    def test_a_failing_steps_own_partial_write_is_undone(self):
        """Codex P2 (fix wave C): the use step saves a's use, then fails on b before the step ends. Nobody else wrote;
        a's change is the join's own and is undone."""
        uses = self.root / "room_use_resolution.json"
        before = json.loads(uses.read_text())

        def use(_web, _project, room_id, use, _reviewer):
            if room_id == "b":
                raise ValueError("Room-use action references an unknown room.")
            data = json.loads(uses.read_text())
            data["records"] = [{**row, "override": {"taxonomy_id": use}} if row["room_id"] == room_id else row for row in data["records"]]
            uses.write_text(json.dumps(data))
        with patch.object(quick_fix_service, "get", return_value={"rooms": self.rooms, "uses": {"bathroom": "Bathroom"}}), \
             patch.object(quick_fix_service, "_apply_use", side_effect=use), \
             patch.object(need_answers_service, "apply"):
            with self.assertRaisesRegex(ValueError, "unknown room"):
                joins.join(None, self.project, {"room_ids": ["a", "b"], "people": 4}, "Tester")
        self.assertEqual(json.loads(uses.read_text()), before)

    def test_failure_after_the_join_is_written_removes_it(self):
        def audit(_root, **event):
            if event["action"] == "room_joined":
                raise OSError("audit log is read-only")
            recorded.append(event)
        recorded = []
        before = (self.root / "room_use_resolution.json").read_bytes()
        run = self._failing_join(audit=audit)
        with self.assertRaisesRegex(OSError, "audit log is read-only"):
            run()
        self.assertFalse((self.root / "room_joins.json").exists())
        self.assertFalse((self.root / "quick_fixes.json").exists())
        self.assertEqual((self.root / "room_use_resolution.json").read_bytes(), before)
        self.assertEqual([event["action"] for event in recorded], ["room_join_rolled_back"])

    def test_one_failed_restore_neither_hides_the_error_nor_stops_the_rest(self):
        real = joins._put_back

        def put_back(path, content):
            if path.name == "quick_fixes.json":
                raise OSError("disk full")
            real(path, content)
        before = (self.root / "room_use_resolution.json").read_bytes()
        run = self._failing_join(answer=lambda _web, _project, data: (_ for _ in ()).throw(ValueError("Choose the room this answer is for.")),
                                 put_back=put_back)
        with self.assertRaisesRegex(ValueError, "Choose the room this answer is for."):
            run()
        self.assertEqual((self.root / "room_use_resolution.json").read_bytes(), before)
        events = [json.loads(line) for line in (self.root / "audit_log.jsonl").read_text().splitlines()]
        self.assertEqual(events[-1]["action"], "room_join_rolled_back")
        self.assertIn("quick_fixes.json", events[-1]["remediation"])

    def test_join_of_three_pieces_succeeds(self):
        """The demo job's walk-in robe: three pieces, one name. "Wir" has no area or use, so the answer form's room list
        leaves it out; its people answer must still reach its own internal-gains record, by room id."""
        rooms = [{"room_id": "room-use:first:wir", "label": "Wir", "name": "Wir", "level": "First",
                  "area_m2": None, "use_id": "", "cooled": False, "people": None},
                 {"room_id": "room-use:first:wir-1", "label": "Wir (1)", "name": "Wir (1)", "level": "First",
                  "area_m2": 4.2, "use_id": "house_service", "cooled": False, "people": None},
                 {"room_id": "room-use:first:wir-2", "label": "Wir (2)", "name": "Wir (2)", "level": "First",
                  "area_m2": 2.64, "use_id": "house_service", "cooled": False, "people": None}]
        ids = [row["room_id"] for row in rooms]
        (self.root / "internal_gains_resolution.json").write_text(json.dumps({"records": [{"room_id": ident} for ident in ids]}))
        (self.root / "room_use_resolution.json").write_text(json.dumps({"records": [{"room_id": ident} for ident in ids[1:]]}))
        answered = []
        with patch.object(quick_fix_service, "get", return_value={"rooms": rooms, "uses": {"house_service": "Service"}}), \
             patch.object(quick_fix_service, "_apply_use"), \
             patch.object(need_answers_service, "options", return_value={"rooms": [{"label": "Wir (1)", "level": "First"},
                                                                                   {"label": "Wir (2)", "level": "First"}]}), \
             patch.object(need_answers_service, "_internal_gains_override",
                          side_effect=lambda _web, _project, room, field, value, *_rest: answered.append((room["room_id"], field, value))):
            result = joins.join(None, self.project, {"room_ids": ids}, "Tester")
        record = result["join"]
        self.assertEqual((record["name"], record["primary_id"], record["member_ids"]), ("Wir", "room-use:first:wir-1", ids))
        self.assertEqual(joins.read(self.root)[0]["id"], record["id"])
        self.assertEqual(sorted(answered), sorted((ident, "occupancy_count", 0) for ident in ids))
        self.assertEqual(set(quick_fix_service.read(self.root)["rooms"]), set(ids))

    def test_simultaneous_peak_and_month(self):
        def room(ident, values):
            return {"room_id": ident, "name": ident, "peak": {"design_total_kw": max(values)},
                    "hours": [{"hour": h, "design_total_kw": value,
                               "components": {"people": {"total_kw": value, "sensible_kw": value, "latent_kw": 0}}}
                              for h, value in enumerate(values)]}
        jan = {"scenario_id": "jan", "representative_month": "January", "rooms": [room("1", [5, 0] + [0]*22), room("2", [0, 4] + [0]*22)]}
        feb = {"scenario_id": "feb", "representative_month": "February", "rooms": [room("1", [3, 0] + [0]*22), room("2", [3, 0] + [0]*22)]}
        report = {"scenario_results": [jan, feb], "included_scope_peak": {"scenario_id": "jan"},
                  "room_identities": {"1": "a", "2": "b"}, "room_joins": [{"id": "join:x", "name": "Ensuite", "member_ids": ["a", "b"]}]}
        rows = loads._room_peaks(report)
        group = next(row for row in rows if row.get("source_room_id") == "join:x")
        self.assertEqual((group["design_total_kw"], group["month"], group["hour"]), (6, "February", 0))
        self.assertLess(group["design_total_kw"], 9)
        self.assertEqual(group["components"]["people"]["total_kw"], 6)
        self.assertTrue(all(row.get("join_id") == "join:x" for row in rows if row.get("source_room_id") in {"a", "b"}))

    def test_fingerprint_changes_on_join_and_split(self):
        path = self.root / "room_joins.json"
        before = loads._file_fingerprint(path, {})
        joins._write(self.root, [{"id": "join:x"}])
        after_join = loads._file_fingerprint(path, {})
        joins._write(self.root, [])
        self.assertNotEqual(before, after_join)
        self.assertNotEqual(after_join, loads._file_fingerprint(path, {}))

    def test_api_rejects_running_calculation_and_unknown_action(self):
        with patch("backend.calculation_service._JOB.status", return_value={"status": "running"}):
            with self.assertRaisesRegex(ValueError, "calculation is running"):
                joins.api(None, self.project, {"action": "join", "room_ids": ["a", "b"]}, "Tester")
        with patch("backend.calculation_service._JOB.status", return_value={"status": "idle"}):
            with self.assertRaisesRegex(ValueError, "join or split"):
                joins.api(None, self.project, {"action": "unknown"}, "Tester")

    def test_occupancy_answer_accepts_zero(self):
        with patch.object(need_answers_service, "options", return_value={"rooms": [{"label": "Ensuite (2)", "level": "First Floor"}]}), \
             patch.object(need_answers_service, "_internal_gains_override") as apply:
            answer = need_answers_service.apply(None, self.project, {"kind": "occupancy", "room": "Ensuite (2)",
                                                                      "value": 0, "reviewer": "Tester"})
        self.assertTrue(answer["applied"])
        self.assertEqual(apply.call_args.args[4], 0)

    def test_summary_action_and_contractor_one_row(self):
        rooms = [{"room_id": key, "name": name, "level": "First Floor", "area_m2": 4,
                  "kind": "not_cooled", "state": "not_cooled", "included": False, "final_kw": None}
                 for key, name in (("a", "Ensuite"), ("b", "Ensuite (1)"))]
        item = next(row for row in job_summary_service._room_items(rooms, "final_kw") if row["kind"] == "split_room")
        # Joining happens on the Rooms page beside the plan, never blind from the to-do list (freeze fixes, 2026-12-08).
        self.assertEqual(item["actions"], [{"type": "link", "step": "rooms", "label": "Check on the plan"}])
        plan = {"rooms": [{**row, "join_id": "join:x", "join_name": "Ensuite"} for row in rooms],
                "joined_rooms": [{"id": "join:x", "name": "Ensuite", "member_ids": ["a", "b"],
                                  "area_m2": 8, "final_kw": 3, "cooled": True}]}
        self.assertFalse(any(row["kind"] == "split_room" for row in job_summary_service._room_items(job_summary_service._display_rooms(plan), "final_kw")))
        report = {"room_peaks": [{"source_room_id": "join:x", "name": "Ensuite", "design_total_kw": 3,
                                  "sensible_kw": 2, "hour": 15, "own_peak": {"month": "January"}}],
                  "scenario_results": [{"representative_month": "January", "rooms": [
                      {"name": "Ensuite", "peak": {"design_total_kw": 1, "sensible_kw": 1}},
                      {"name": "Ensuite (1)", "peak": {"design_total_kw": 2, "sensible_kw": 1}}]}]}
        plan["rooms"] = [{**row, "final_kw": 1} for row in plan["rooms"]]
        sizing = contractor_report.room_sizing(report, plan["rooms"])
        self.assertEqual([row["name"] for row in sizing], ["Ensuite"])
        inputs = {"material": {"hourly_load_model": {"rooms": [
            {"name": "Ensuite", "area_m2": 4, "occupancy": 1, "cooling_load": {"lighting_w_m2": 5, "outside_air_lps": 2}},
            {"name": "Ensuite (1)", "area_m2": 6, "occupancy": 0, "cooling_load": {"lighting_w_m2": 10, "outside_air_lps": 3}}]}}}
        values, _equipment = contractor_report.room_values(inputs, plan["rooms"])
        self.assertEqual(len(values), 1)
        self.assertEqual((values[0]["area_m2"], values[0]["lighting_w_m2"], values[0]["outside_air_lps"]), (10, 8, 5))

    def test_plan_projects_join_and_member_outlines(self):
        joins._write(self.root, [{"id": "join:x", "name": "Ensuite", "level": "First Floor",
                                  "member_ids": ["a", "b"], "primary_id": "a"}])
        (self.root / "room_use_resolution.json").write_text(json.dumps({"records": [
            {"room_id": "a", "taxonomy_id": "house_wet", "taxonomy_label": "House wet area", "space_scope": "not_cooled"}]}))
        candidates = [{"key": key, "label": f"Ensuite ({index})", "level": "First Floor",
                       "area_m2": area, "include": True} for index, (key, area) in enumerate((("a", 8), ("b", 4)), 1)]
        report = {"room_peaks": [{"source_room_id": "join:x", "name": "Ensuite", "design_total_kw": 3}]}
        trace = {"room_id": "a", "room_label": "Ensuite (1)", "page": 1,
                 "points_image_px": [[0, 0], [10, 0], [10, 10], [0, 10]]}
        g = job_plan_service.reviewer_room_geometry_service
        with patch.object(job_plan_service.job_service, "status", return_value={"area_overrides": [], "results_ready": True, "result_stale": False}), \
             patch.object(job_plan_service.ai_preliminary_service, "get", return_value={
                 "room_scope": {"candidates": candidates}, "hourly_ai_preliminary_load_report": report}), \
             patch.object(g, "current_artifact_input", return_value={"records": [trace]}), \
             patch.object(g, "current_traced_areas", return_value={}), \
             patch.object(g, "_paths", return_value={}), \
             patch.object(g, "_page_context", return_value=[]), \
             patch("backend.autonomous_tasks_service._all_current", return_value=[]):
            plan = job_plan_service.get(SimpleNamespace(), self.project)
        self.assertEqual(plan["joined_rooms"][0]["area_m2"], 12)
        self.assertEqual(plan["joined_rooms"][0]["final_kw"], 3)
        self.assertEqual(plan["joined_rooms"][0]["final_w_m2"], 250)
        self.assertTrue(all(row["join_id"] == "join:x" for row in plan["rooms"]))
        self.assertTrue(all(row["use"]["taxonomy_id"] == "house_wet" for row in plan["rooms"]))
        self.assertEqual(plan["outlines"][0]["join_name"], "Ensuite")


if __name__ == "__main__":
    unittest.main()
