"""Behavioral checks for the read-only job summary."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import job_summary_service as service


def room(ident, name, area=15, kind="comfort", state="done", kw=1.2, level="First Floor", use_id="house_bedroom"):
    return {"room_id": ident, "name": name, "display_name": name, "area_m2": area, "level": level,
            "kind": kind, "state": state, "included": kind == "comfort", "final_kw": kw,
            "phase1_kw": kw, "use": {"taxonomy_id": use_id, "taxonomy_label": use_id}}


class SummaryTests(unittest.TestCase):
    def summary(self, rooms=(), status=None, final=2.4, base=None, result=None, drawing=None, supervisor=None,
                calculation=None, review_dir="/tmp/review", failure=None):
        peak = lambda value: {"included_scope_peak": {"final_design_total_kw": value, "sensible_kw": 2,
                 "latent_kw": .4, "month": "January", "display_hour": 15}} if value is not None else {}
        plan = {"status": {"phase2_complete": True, **(status or {})}, "rooms": list(rooms),
                "final_report": peak(final), "phase1_report": peak(base), "room_use_options": {"house_bedroom": "Bedroom"}}
        sources = ((service.job_plan_service, "get", plan),
                   (service.result_status_service, "gather", result or {}),
                   (service.drawing_tasks_service, "status", drawing or {}),
                   (service.phase1_supervisor_service, "status", supervisor or {}),
                   (service.calculation_service._JOB, "status", calculation or {}))
        patches = [patch.object(obj, method, side_effect=RuntimeError("broken") if failure == method
                         else None, return_value=value) for obj, method, value in sources]
        with patches[0], patches[1], patches[2], patches[3], patches[4], \
             patch.object(service.contractor_report, "ducted", return_value={"suggested": "1 × 10 kW"}):
            return service.get(None, {"id": "job", **({"review_dir": review_dir} if review_dir else {})})

    def test_summary_during_first_read_is_not_an_error(self):
        """A job whose PDF is still being read has no packet: that is a normal state, not an error."""
        project = {"id": "job", "name": "House.pdf"}
        summary = service.get(None, project)
        self.assertIs(summary["reading"], True)
        self.assertEqual(summary["sources_failed"], [])
        self.assertEqual(summary["answer"]["state"], "none")
        self.assertEqual(summary["answer"]["note"], "Archie is still reading the drawings.")
        self.assertEqual(summary["todos"], [])
        self.assertIsNot(self.summary(review_dir="/tmp/review").get("reading"), True)
        # The route that serves it must not refuse the job either (it raised "Analyse the PDF before saving...").
        from backend import web_app
        request = type("Request", (), {"path": "/api/job-summary?project_id=job", "_identity": lambda self: None})()
        with patch.object(web_app, "project_by_id", return_value=project), \
             patch.object(web_app.security, "require_project_role", return_value="viewer"):
            body = web_app.api_job_summary(request)
        self.assertIs(body["reading"], True)
        self.assertEqual(body["project_id"], "job")

    def test_a_first_read_that_stopped_says_so_instead_of_reading_for_ever(self):
        with tempfile.TemporaryDirectory() as root:
            web = type("Web", (), {"WEB_REVIEW": Path(root)})()
            project = {"id": "job", "name": "House.pdf"}
            self.assertIs(service.get(web, project)["read_failed"], False)   # no folder yet: still starting
            folder = Path(root) / "job"
            folder.mkdir()
            self.assertIs(service.get(web, project)["read_failed"], False)   # a folder but no run record
            (folder / "new_job_job.json").write_text(json.dumps({"status": "failed", "error": "x"}))
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["new_job_job.json"])
            summary = service.get(web, project)
            self.assertIs(summary["reading"], True)
            self.assertIs(summary["read_failed"], True)
            self.assertEqual(summary["answer"]["note"], "Reading the PDF stopped.")
            self.assertEqual(summary["sources_failed"], [])

    def test_summary_carries_the_calculations_view_updating_flag(self):
        with patch.object(service.calculation_service, "view_updating", return_value=True) as asked:
            self.assertIs(self.summary([room("bed", "Bedroom 1")])["view_updating"], True)
            asked.assert_called_once()
            self.assertIs(self.summary([room("bed", "Bedroom 1")], review_dir=None)["view_updating"], False)
        with patch.object(service.calculation_service, "view_updating", return_value=False):
            self.assertIs(self.summary([room("bed", "Bedroom 1")])["view_updating"], False)

    def test_a_view_saved_while_the_summary_is_read_still_counts_as_updating(self):
        """Fix wave C (scratch clone, Turramurra): the summary read the old saved view, the worker saved the new one
        before the summary asked view_updating, and the page got the old 14.48 kW with view_updating false. Whether the
        figures may be old is asked before they are read."""
        saved = {"now": False}
        with patch.object(service.calculation_service, "view_updating", side_effect=lambda _project: not saved["now"]):
            # The worker saves the new view while this request reads the plan.
            summary = self.summary_with_plan_hook([room("bed", "Bedroom 1")], lambda: saved.update(now=True))
        self.assertIs(summary["view_updating"], True)

    def test_a_report_written_while_the_summary_is_read_counts_as_updating(self):
        """Codex (fix wave C re-review), the other ordering: the summary starts with the view matching the report; the
        worker writes the new report; the plan still gets the old saved view (the worker is saving the new one) and the
        calculation is done by the time its status is read. The old total mustn't come back as current."""
        written = {"now": False}
        with patch.object(service.calculation_service, "view_updating", side_effect=lambda _project: written["now"]):
            # The new report lands while this request reads the plan; the new view isn't saved yet.
            summary = self.summary_with_plan_hook([room("bed", "Bedroom 1")], lambda: written.update(now=True))
        self.assertIs(summary["view_updating"], True)

    def summary_with_plan_hook(self, rooms, hook):
        sources = ((service.result_status_service, "gather", {}), (service.drawing_tasks_service, "status", {}),
                   (service.phase1_supervisor_service, "status", {}), (service.calculation_service._JOB, "status", {}))
        plan = {"status": {"phase2_complete": True}, "rooms": list(rooms), "room_use_options": {},
                "final_report": {"included_scope_peak": {"final_design_total_kw": 2.4}}, "phase1_report": {}}
        patches = [patch.object(obj, method, return_value=value) for obj, method, value in sources]
        patches.append(patch.object(service.job_plan_service, "get", side_effect=lambda *_: (hook(), plan)[1]))
        patches.append(patch.object(service.contractor_report, "ducted", return_value={"suggested": "1 × 10 kW"}))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return service.get(None, {"id": "job", "review_dir": "/tmp/review"})

    def test_normal_rooms_have_no_room_todos(self):
        rooms = [room("bed", "Bedroom 1"), room("wir", "WIR", 2.9, "not_cooled", "not_cooled", None, use_id="robe"),
                 room("ens", "Ensuite", 5, "not_cooled", "not_cooled", None, use_id="bathroom"),
                 room("bal", "Balcony", 10, "not_cooled", "not_cooled", None, use_id="outdoor")]
        summary = self.summary(rooms)
        self.assertEqual(summary["todos"], [])
        self.assertEqual(summary["completeness"]["level"], "complete")

    def test_room_rules_and_saved_impact(self):
        rooms = [room("area", "Office", None, state="needs_area", kw=None),
                 room("wait", "Kitchen", 20, state="finding_surfaces", kw=None),
                 room("out", "Balcony", 11, kw=2.1, use_id="outdoor"),
                 room("small", "Bedroom 1", 3, kw=1.5),
                 room("robe", "WIR", 28.6, "not_cooled", "not_cooled", None, use_id="robe"),
                 room("large", "Living", 22, "not_cooled", "not_cooled", None, use_id="living"),
                 room("wet", "Ensuite", 21, "not_cooled", "not_cooled", None, use_id="bathroom"),
                 room("tiny", "Study", 1, kw=None, use_id="study")]
        summary = self.summary(rooms)
        kinds = {row["kind"] for row in summary["todos"]}
        self.assertTrue({"room_area", "room_not_counted", "outdoor_cooled", "room_size", "large_not_cooled"} <= kinds)
        self.assertEqual(summary["todos"][0]["severity"], "blocks")
        outdoor = next(row for row in summary["todos"] if row["kind"] == "outdoor_cooled")
        self.assertEqual(outdoor["impact"]["kw"], 2.1)
        self.assertIsNone(next(row for row in summary["todos"] if row["id"] == "size:tiny")["impact"])
        self.assertIn("WIR (28.6 m²)", next(row for row in summary["todos"] if row["id"] == "size:small")["detail"])
        self.assertIn("Bedroom 1 (3.0 m²)", next(row for row in summary["todos"] if row["id"] == "size:robe")["detail"])

    def test_other_sources_all_rules(self):
        summary = self.summary([room("office", "Office")], drawing={"unresolved": [
            {"task": "P0_room_outlines", "target": "room-dining-page-9"},
            {"task": "P0_room_outlines", "target": "room-corridor-page-9"}],
            "recovery": {"action": "retry"}}, supervisor={"exceptions": [
                {"kind": "room_area", "room": "Study", "message": "Area missing"},
                {"kind": "roof", "room": "Office"}, {"kind": "roof", "room": "Kitchen"}],
                "recovery_project_id": "job"}, result={"items": [
                    {"kind": "to_find", "topic": "Equipment with no room", "text": "Missing equipment"},
                    {"kind": "placeholder", "topic": "Equipment", "text": "Generic value"},
                    {"kind": "to_find", "topic": "PDF review", "text": "3 findings"},
                    {"kind": "not_set", "topic": "Site", "text": "Address unset"},
                    {"kind": "assumed", "topic": "Weather", "text": "AI picked"},
                    {"kind": "typical", "topic": "Bedroom", "text": "Typical values"}]},
                    status={"weather_ai_pick": "Sydney"})
        kinds = {row["kind"] for row in summary["todos"]}
        self.assertTrue({"drawing_task", "model_gap", "equipment", "drawing_findings", "site", "weather"} <= kinds)
        self.assertEqual(next(row for row in summary["todos"] if row["kind"] == "drawing_task")["actions"][0]["body"], {"action": "retry"})
        self.assertEqual(next(row for row in summary["todos"] if row["kind"] == "drawing_findings")["title"],
                         "3 findings from the drawings could change the load")
        self.assertIn("typical values", summary["completeness"]["text"])

    def test_one_finding_that_sets_an_input_is_a_plain_question(self):
        summary = self.summary([room("office", "Office")], result={"items": [
            {"kind": "to_find", "topic": "PDF review", "text": "1 finding(s) from the drawings could set people, lights or equipment"}]})
        item = next(row for row in summary["todos"] if row["kind"] == "drawing_findings")
        self.assertEqual(item["title"], "1 finding from the drawings could change the load")
        self.assertEqual(item["detail"], "It would set people, lights, equipment or room areas. Accept or reject it under "
                                         "“What the AI is doing” on the Read page.")
        self.assertEqual(item["actions"][0]["label"], "See the finding")

    SITE = {"kind": "not_set", "topic": "Site", "text": "The site address isn't confirmed."}
    WEATHER = {"kind": "assumed", "topic": "Weather", "text": "Design days for Sydney, picked by the AI", "location": "Sydney"}
    PLACES = {"address": "27 Kurrajong Close, Pennant Hills NSW 2120", "weather_locations": ["Melbourne", "Sydney"]}

    def site_todos(self, items, status):
        summary = self.summary([room("office", "Office")], result={"items": items}, status=status)
        return [row for row in summary["todos"] if row["kind"] in {"site", "weather"}]

    def test_site_and_weather_are_one_card_answered_on_the_spot(self):
        [item] = self.site_todos([self.SITE, self.WEATHER], self.PLACES)
        self.assertEqual((item["id"], item["kind"], item["title"]), ("site", "site", "Confirm the site"))
        self.assertEqual(item["detail"], "Archie found these on the drawings. Change them if they're wrong, then confirm.")
        self.assertEqual(item["actions"], [{"type": "site", "label": "Confirm site", "phase": "full",
                                            "address": "27 Kurrajong Close, Pennant Hills NSW 2120",
                                            "weather": "Sydney", "weather_locations": ["Melbourne", "Sydney"]}])

    def test_only_the_address_open(self):
        [item] = self.site_todos([self.SITE], self.PLACES)
        self.assertEqual(item["title"], "Confirm the site address")
        self.assertEqual(item["actions"][0], {"type": "site", "label": "Confirm the address", "phase": "full",
                                              "address": "27 Kurrajong Close, Pennant Hills NSW 2120"})

    def test_only_the_weather_open(self):
        [item] = self.site_todos([self.WEATHER], self.PLACES)
        self.assertEqual(item["title"], "Confirm the weather location")
        self.assertEqual(item["actions"][0], {"type": "site", "label": "Confirm the weather", "phase": "full",
                                              "weather": "Sydney", "weather_locations": ["Melbourne", "Sydney"]})

    def test_a_found_address_is_offered_when_none_is_typed(self):
        [item] = self.site_todos([self.SITE], {"address": "", "found_site": "27 Kurrajong Close"})
        self.assertEqual(item["actions"][0]["address"], "27 Kurrajong Close")

    def test_a_chosen_weather_location_is_not_asked_again(self):
        self.assertEqual(self.site_todos([self.WEATHER], {**self.PLACES, "weather_location": "Sydney"}), [])

    def test_before_the_full_load_the_confirm_updates_the_building_load(self):
        summary = self.summary([room("office", "Office")], result={"items": [self.SITE]},
                               status={**self.PLACES, "phase2_complete": False})
        self.assertEqual(next(row for row in summary["todos"] if row["kind"] == "site")["actions"][0]["phase"], "phase1_base_room")

    def test_without_the_location_list_the_weather_stays_a_link(self):
        [item] = self.site_todos([self.WEATHER], {"weather_ai_pick": "Sydney"})
        self.assertEqual((item["kind"], item["actions"][0]["type"]), ("weather", "link"))

    def test_no_findings_item_without_an_open_input_finding(self):
        summary = self.summary([room("office", "Office")], result={"items": []})
        self.assertFalse([row for row in summary["todos"] if row["kind"] == "drawing_findings"])

    def test_stale_is_first_and_phase_depends_on_status(self):
        for phase2, expected in ((True, "full"), (False, "phase1_base_room")):
            with self.subTest(phase2=phase2):
                summary = self.summary([room("a", "Office", None, state="needs_area")],
                                       status={"result_stale": True, "phase2_complete": phase2})
                self.assertEqual(summary["answer"]["state"], "stale")
                self.assertEqual(summary["todos"][0]["id"], "stale")
                self.assertEqual(summary["todos"][0]["actions"][0]["phase"], expected)

    def test_a_job_with_a_final_result_updates_the_full_load_before_phase2_is_complete(self):
        # Mosman, 2026-11-29: results ready, Phase 2 not marked complete; "Update the load" only rebuilt the building
        # load, so the final total on screen stayed out of date.
        summary = self.summary([room("a", "Office")], status={"result_stale": True, "phase2_complete": False,
                                                                 "results_ready": True})
        self.assertEqual(summary["todos"][0]["id"], "stale")
        self.assertEqual(summary["todos"][0]["actions"][0]["phase"], "full")

    def test_a_building_only_load_offers_the_full_load_first(self):
        # 9 Dec 2026: five saved jobs stopped at the building load with no button for the step that adds people,
        # lights and appliances; on copies, the full load made every one of them ready.
        with patch.object(service.calculation_service, "full_load_possible", return_value=True):
            summary = self.summary([room("a", "Office", kw=.8)], final=None, base=1.1, status={"phase2_complete": False})
        first = summary["todos"][0]
        self.assertEqual((first["id"], first["kind"], first["severity"]), ("full_load", "update_load", "blocks"))
        self.assertEqual(first["actions"][0], {"type": "recalculate", "phase": "full", "label": "Work out the full load"})
        self.assertIn("people, lights and appliances", first["detail"])

    def test_no_full_load_step_while_calculating_or_once_the_full_load_exists(self):
        for kwargs in ({"final": None, "base": 1.1, "calculation": {"status": "running"}}, {"final": 2.4, "base": 1.1}):
            with self.subTest(**{key: str(value) for key, value in kwargs.items()}):
                self.assertNotIn("full_load", [row["id"] for row in self.summary([room("a", "Office")], **kwargs)["todos"]])

    def test_the_full_load_step_follows_the_full_run_s_own_room_rule(self):
        # Codex review: the full run refuses ("No room has an area yet") unless a room has a resolved use and area
        # and isn't marked not cooled, so the button is offered only when that run's own rule finds one.
        for possible in (True, False):
            with self.subTest(possible=possible), \
                    patch.object(service.calculation_service, "full_load_possible", return_value=possible) as asked:
                summary = self.summary([room("a", "Office", kw=.8)], final=None, base=1.1)
                self.assertEqual("full_load" in [row["id"] for row in summary["todos"]], possible)
                asked.assert_called_once()

    def test_a_joined_room_is_done_only_when_every_piece_is(self):
        # Codex review: the joined row copied its first piece's state, hiding a second piece that still needs an area.
        plan = {"rooms": [room("a", "Living A", kw=1.0), {**room("b", "Living B", None, state="needs_area", kw=None), "included": True}],
                "joined_rooms": [{"id": "join-1", "name": "Living", "member_ids": ["a", "b"], "cooled": True, "final_kw": 1.0}]}
        joined = next(row for row in service._display_rooms(plan) if row["room_id"] == "join-1")
        self.assertEqual(joined["state"], "needs_area")
        plan["rooms"][1] = room("b", "Living B", kw=0.5)
        self.assertEqual(next(row for row in service._display_rooms(plan) if row["room_id"] == "join-1")["state"], "done")

    def test_a_room_marked_not_cooled_is_not_a_cooled_room_left_out(self):
        # Full sample-house run, 10 Dec 2026: the drawing's labels "BED 2" etc. duplicated traced bedrooms; the to-do's own
        # "Not a cooled room" answer left them counted as cooled rooms left out, so the job could never be ready.
        duplicate = {**room("dup", "BED 2", kw=None, state="left_out"), "included": False, "cooled_choice": False}
        left_out = {**room("stair", "Stair", kw=None, state="left_out"), "included": False, "cooled_choice": None}
        summary = self.summary([room("bed", "Bedroom 2"), duplicate])
        self.assertNotIn("not-counted:dup", [todo["id"] for todo in summary["todos"]])
        self.assertEqual(summary["answer"]["rooms_found"], 1)
        self.assertNotIn("aren't counted", summary["completeness"]["text"])
        self.assertNotIn("isn't counted", summary["completeness"]["text"])
        # A room the room selection left out, with no answer from the person, is still a cooled room not counted.
        summary = self.summary([room("bed", "Bedroom 2"), left_out])
        self.assertIn("not-counted:stair", [todo["id"] for todo in summary["todos"]])

    def test_a_joined_room_with_a_piece_still_missing_its_area_isnt_counted(self):
        # Codex review, 10 Dec 2026 (already so on main): a join counted as soon as it had a load figure.
        rooms = [room("b", "Living B", kw=2.0), {**room("c", "Living C", None, kw=None, state="needs_area"), "included": True}]
        with patch.object(service.job_plan_service, "get", return_value={
                "status": {"phase2_complete": True}, "rooms": rooms, "room_use_options": {},
                "final_report": {"included_scope_peak": {"final_design_total_kw": 2.0}}, "phase1_report": {},
                "joined_rooms": [{"id": "join-1", "name": "Living", "member_ids": ["b", "c"], "cooled": True,
                                  "final_kw": 2.0}]}), \
             patch.object(service.result_status_service, "gather", return_value={}), \
             patch.object(service.drawing_tasks_service, "status", return_value={}), \
             patch.object(service.phase1_supervisor_service, "status", return_value={}), \
             patch.object(service.calculation_service._JOB, "status", return_value={}), \
             patch.object(service.contractor_report, "ducted", return_value={"suggested": "1 × 10 kW"}):
            summary = service.get(None, {"id": "job"})
        self.assertEqual(summary["answer"]["rooms_counted"], 0)
        self.assertFalse(summary["answer"]["ready_for_sizing"])
        self.assertEqual([(row["name"], row["why"]) for row in summary["answer"]["rooms_not_counted"]], [("Living", "needs_area")])

    def test_a_room_marked_not_cooled_isnt_asked_for_its_area(self):
        duplicate = {**room("dup", "BED 2", None, state="needs_area", kw=None), "included": False, "cooled_choice": False}
        summary = self.summary([room("bed", "Bedroom 2"), duplicate])
        self.assertNotIn("area:dup", [todo["id"] for todo in summary["todos"]])

    def test_a_cooled_joined_room_is_cooled_whatever_its_first_piece_was_answered(self):
        # The joined room's own cooled answer decides, not one piece's (a joined row copies its first piece's fields).
        first = {**room("a", "Living A", kw=None, state="left_out"), "included": False, "cooled_choice": False}
        plan = {"rooms": [first, room("b", "Living B", kw=None, state="finding_surfaces")],
                "joined_rooms": [{"id": "join-1", "name": "Living", "member_ids": ["a", "b"], "cooled": True}]}
        joined = next(row for row in service._display_rooms(plan) if row["room_id"] == "join-1")
        self.assertTrue(service._cooled(joined))

        # Codex review: a not-cooled piece must not hide a cooled piece that still needs an area.
        plan = {"rooms": [{**room("a", "Living A", kw=None, state="not_cooled"), "included": False, "cooled_choice": False},
                          room("b", "Living B", kw=2.0),
                          {**room("c", "Living C", None, kw=None, state="needs_area"), "included": True}],
                "joined_rooms": [{"id": "join-1", "name": "Living", "member_ids": ["a", "b", "c"], "cooled": True,
                                  "final_kw": 2.0}]}
        joined = next(row for row in service._display_rooms(plan) if row["room_id"] == "join-1")
        self.assertEqual(joined["state"], "needs_area")
        plan["rooms"][2] = room("c", "Living C", kw=0.5)
        self.assertEqual(next(row for row in service._display_rooms(plan) if row["room_id"] == "join-1")["state"], "done")

        # Codex review: a piece the drawings call not cooled but the person marked cooled still counts in the join.
        plan = {"rooms": [room("a", "Living A", kw=2.0),
                          {**room("b", "Robe", None, kind="not_cooled", state="needs_area", kw=None), "included": True,
                           "cooled_choice": True}],
                "joined_rooms": [{"id": "join-1", "name": "Living", "member_ids": ["a", "b"], "cooled": True, "final_kw": 2.0}]}
        self.assertEqual(next(row for row in service._display_rooms(plan) if row["room_id"] == "join-1")["state"], "needs_area")
    def test_the_job_page_saves_its_uncounted_count_for_the_jobs_list(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "hourly_ai_preliminary_load_report.json").write_text("{}")
            rooms = [room("bed", "Bedroom 1"), {**room("wir", "Wir", None, state="needs_area", kw=None), "included": True}]
            with patch.object(service.calculation_service, "full_load_possible", return_value=False):
                self.summary(rooms, review_dir=folder)
            project = {"id": "job", "review_dir": folder}
            self.assertEqual(service.saved_uncounted(project), 1)
            first = Path(folder, service.VERDICT_FILE).stat().st_ino
            with patch.object(service.calculation_service, "full_load_possible", return_value=False):
                self.summary(rooms, review_dir=folder)  # the page polls again, nothing changed
            self.assertEqual(Path(folder, service.VERDICT_FILE).stat().st_ino, first)
            Path(folder, service.VERDICT_FILE).unlink()
            self.summary(rooms, review_dir=folder, failure="get")  # the room list couldn't be read: nothing saved
            self.assertIsNone(service.saved_uncounted(project))
            self.assertFalse(Path(folder, service.VERDICT_FILE).exists())

    def test_an_out_of_date_load_says_so_instead_of_counting_every_room_as_uncounted(self):
        summary = self.summary([room("bed", "Bedroom 1", state="finding_surfaces", kw=None),
                                room("liv", "Living", state="finding_surfaces", kw=None)],
                               status={"results_ready": True, "result_stale": True})
        self.assertEqual(summary["answer"]["state"], "stale")
        self.assertTrue(summary["completeness"]["text"].startswith("Out of date: update the load to count the rooms."),
                        summary["completeness"]["text"])

    def test_a_room_needing_an_area_points_to_a_likely_duplicate_with_another_spelling(self):
        # Full sample-house run, 10 Dec 2026: the drawing's labels "BED 2" and "MASTER BED" (no area) duplicated the traced
        # "Bedroom 2" and "Master Bedroom"; the hint only matched identical names.
        rooms = [{**room("b2", "BED 2", None, state="needs_area", kw=None), "level": "FIRST"},
                 {**room("mb", "MASTER BED", None, state="needs_area", kw=None), "level": "FIRST"},
                 {**room("b3", "BED 3", None, state="needs_area", kw=None), "level": "FIRST"},
                 {**room("bedroom-2", "Bedroom 2", 12.3), "level": "FIRST"},
                 {**room("master", "Master Bedroom", 17.7), "level": "FIRST"},
                 {**room("bedroom-1", "Bedroom 1", 11.6), "level": "FIRST"}]
        details = {todo["id"]: todo["detail"] for todo in self.summary(rooms)["todos"] if todo["kind"] == "room_area"}
        self.assertIn("Bedroom 2 on the FIRST is 12.3 m²; if this is the same room, mark it not cooled.", details["area:b2"])
        self.assertIn("Master Bedroom on the FIRST is 17.7 m²; if this is the same room", details["area:mb"])
        self.assertNotIn("same room", details["area:b3"])  # no bedroom 3 traced: no guess

    def test_answer_states_and_failures(self):
        building = self.summary([room("a", "Office", kw=.8)], final=None, base=1.1)
        self.assertEqual((building["answer"]["state"], building["answer"]["total_kw"],
                          building["answer"]["suggested_system"]), ("building_only", 1.1, None))
        none = self.summary(final=None, base=None, review_dir=None)
        self.assertEqual((none["answer"]["state"], none["answer"]["total_kw"]), ("none", None))
        working = self.summary(calculation={"status": "running"})
        self.assertEqual(working["answer"]["state"], "working")
        failed = self.summary([room("a", "Office", None, state="needs_area")], failure="gather")
        self.assertIn("result_status_service", failed["sources_failed"])
        self.assertIn("room_area", [row["kind"] for row in failed["todos"]])

    def test_wording_rounds_and_counts_plainly(self):
        summary = self.summary([room("bal", "Balcony", 16.7, kw=0.26915, use_id="house_living"),
                                room("x", "Study", state="finding_surfaces", kw=None)],
                               result={"items": [{"kind": "to_find", "topic": "Equipment with no room",
                                                  "text": "1 item(s). The drawings don't show which room."}]})
        balcony = next(row for row in summary["todos"] if row["id"] == "outdoor:bal")
        self.assertEqual(balcony["impact"], {"kw": 0.27, "text": "Adds 0.3 kW to the total now"})
        equipment = next(row for row in summary["todos"] if row["kind"] == "equipment")
        self.assertTrue(equipment["detail"].startswith("1 item. "))
        self.assertIn("1 cooled room isn't counted yet (1 has walls still being worked out)", summary["completeness"]["text"])
        # One list behind every screen's count: the room, why, and a plain reason.
        self.assertEqual([(row["name"], row["why"]) for row in summary["answer"]["rooms_not_counted"]],
                         [("Study", "finding_surfaces")])
        self.assertEqual(summary["answer"]["not_counted_text"], "1 has walls still being worked out")
        self.assertEqual(service._plain_count("76 finding(s) to review"), "76 findings to review")

    def test_a_room_left_out_and_too_small_is_one_row(self):
        summary = self.summary([room("m", "Master bedroom", 3.6, state="finding_surfaces", kw=None)])
        rows = [row for row in summary["todos"] if row["room"] and row["room"]["room_id"] == "m"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Master bedroom (3.6 m²) isn't in the total yet")
        self.assertIn("usually 9 m²", rows[0]["detail"])
        self.assertEqual([action["type"] for action in rows[0]["actions"]], ["link", "rename", "use", "cooled"])

    def test_a_kitchen_left_uncooled_names_the_open_plan_exception(self):
        summary = self.summary([room("k", "Kitchen", 29.2, "not_cooled", "not_cooled", None, use_id="house_living")])
        row = next(row for row in summary["todos"] if row["id"] == "kitchen-not-cooled:k")
        self.assertIn("exhaust hood", row["detail"])
        self.assertIn("open to a cooled living or dining area", row["detail"])
        self.assertEqual(row["actions"], [{"type": "cooled", "value": True, "label": "Cool it (open plan)"}])
        self.assertFalse(any(row["kind"] == "large_not_cooled" for row in summary["todos"]))

    def test_split_grouping_and_severity_order(self):
        rooms = [room("a", "Ensuite", 2, "not_cooled", "not_cooled", None),
                 room("b", "Ensuite (1)", 4, "not_cooled", "not_cooled", None),
                 room("c", "Ensuite (2)", 5.4, "not_cooled", "not_cooled", None),
                 room("d", "Patio", 13, kw=.5, use_id="outdoor"),
                 room("e", "Deck", 16, kw=2.2, use_id="outdoor")]
        summary = self.summary(rooms)
        self.assertEqual([row["id"] for row in summary["todos"][:2]], ["outdoor:e", "outdoor:d"])
        split = [row for row in summary["todos"] if row["kind"] == "split_room"]
        self.assertEqual(len(split), 1)
        self.assertIn("11.4 m² together", split[0]["title"])

    def test_split_pieces_are_checked_on_the_plan_never_joined_blind(self):
        rooms = [room("a", "Ensuite", 2), room("b", "Ensuite (1)", 4), room("c", "Ensuite (2)", 5.4)]
        split = [row for row in self.summary(rooms)["todos"] if row["kind"] == "split_room"][0]
        self.assertEqual(split["title"], "Ensuite was read as 3 pieces (11.4 m² together)")
        self.assertEqual([action["type"] for action in split["actions"]], ["link"])
        self.assertEqual(split["actions"][0]["label"], "Check on the plan")



NO_WINDOWS = "Windows haven't been read from the drawings yet."
UNRESOLVED = ("This figure leaves out every window. Glass is usually the largest summer load, "
              "so the real answer will be much higher.")


NONE_ON_A_WALL = ("No window is on a wall yet, so the sun on the glass isn't counted. "
                  "The real answer could be much higher.")


class ReadinessTests(unittest.TestCase):
    placed = {"coverage_status": "placed"}

    def test_rule_1_nothing_to_show_while_none_or_working(self):
        self.assertEqual(service._readiness("none", None, 3), (False, ""))
        self.assertEqual(service._readiness("working", self.placed, 0), (False, ""))

    def test_rule_2_windows_not_read(self):
        self.assertEqual(service._readiness("current", None, 0), (False, NO_WINDOWS))

    def test_rule_3_every_window_left_out(self):
        self.assertEqual(service._readiness("current", {"coverage_status": "unresolved"}, 0), (False, UNRESOLVED))
        self.assertEqual(service._readiness("building_only", {}, 2), (False, UNRESOLVED))

    def test_an_old_scan_without_a_status_is_judged_by_what_it_placed(self):
        self.assertEqual(service._readiness("current", {"placed": []}, 0), (False, UNRESOLVED))
        self.assertEqual(service._readiness("current", {"placed": [{"mark": "W1"}]}, 0), (True, ""))

    def test_windows_in_the_schedule_with_none_on_a_wall_are_not_ready(self):
        # The sample house (12 Dec 2026): "needs_review" with 0 windows on walls, 13 counted with no direction to the
        # sun, was shown as "Ready for sizing".
        unplaced = {"coverage_status": "needs_review", "windows_in_schedule": 19, "placed": [], "assigned_without_wall": [{"mark": "W05"}]}
        ready, reason = service._readiness("current", unplaced, 0)
        self.assertFalse(ready)
        self.assertEqual(reason, NONE_ON_A_WALL)
        self.assertEqual(service._readiness("current", {**unplaced, "placed": [{"mark": "W01"}]}, 0), (True, ""))

    def test_rule_4_building_only(self):
        self.assertEqual(service._readiness("building_only", self.placed, 2),
                         (False, "People, lights and appliances aren't included yet."))

    def test_rule_5_uncounted_rooms(self):
        self.assertEqual(service._readiness("current", self.placed, 1), (False, "1 cooled room isn't counted yet."))
        # Out of date comes first (owner's decision, 10 Dec 2026): until the load is updated, no room counts, so a count of
        # uncounted rooms then says nothing true (Turramurra read "22 cooled rooms aren't counted yet").
        self.assertEqual(service._readiness("stale", self.placed, 3),
                         (False, "Out of date: rooms changed after it was worked out."))

    def test_rule_6_stale(self):
        self.assertEqual(service._readiness("stale", self.placed, 0),
                         (False, "Out of date: rooms changed after it was worked out."))

    def test_rule_7_ready_and_review_states_do_not_block(self):
        for status in ("placed", "needs_review", "provisional"):
            self.assertEqual(service._readiness("current", {"coverage_status": status}, 0), (True, ""))

    def test_a_shop_skips_the_window_rules(self):
        self.assertEqual(service._readiness("current", None, 0, dwelling=False), (True, ""))

    def test_unknown_room_count_skips_rule_5(self):
        self.assertEqual(service._readiness("current", self.placed, None), (True, ""))


class ReadinessInSummaryTests(unittest.TestCase):
    summary = SummaryTests.summary

    def job(self, folder, windows=None):
        root = Path(folder)
        (root / "room_use_resolution.json").write_text(json.dumps({"dwelling_context": {"is_dwelling": True}}))
        if windows is not None:
            (root / "house_windows.json").write_text(json.dumps(windows))
        return str(root)

    def test_answer_carries_readiness(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = self.summary([room("bed", "Bedroom 1")], review_dir=self.job(folder))
            self.assertEqual((missing["answer"]["ready_for_sizing"], missing["answer"]["not_ready_reason"]),
                             (False, NO_WINDOWS))
        with tempfile.TemporaryDirectory() as folder:
            ready = self.summary([room("bed", "Bedroom 1")], review_dir=self.job(folder, {"coverage_status": "placed"}))
            self.assertEqual((ready["answer"]["ready_for_sizing"], ready["answer"]["not_ready_reason"]), (True, ""))
        with tempfile.TemporaryDirectory() as folder:
            broken = Path(self.job(folder))
            (broken / "house_windows.json").write_text("{not json")
            unread = self.summary([room("bed", "Bedroom 1")], review_dir=str(broken))
            self.assertEqual(unread["answer"]["not_ready_reason"], NO_WINDOWS)

    def test_a_corrupt_drawing_list_is_never_an_error_or_a_false_ready(self):
        # The house check's fallback reads the drawing list; a broken file must not break the Jobs list, and when the
        # building can't be told apart it is checked as a house, so its load is never called ready by mistake.
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "page_inventory.json").write_text("{broken")
            self.assertEqual(service._window_state(folder), (True, None))

    def test_a_house_without_a_room_use_file_still_gets_the_window_rules(self):
        # Same test as the windows scan itself: with no saved room-use answer, bedroom labels on the pages make it a house.
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "page_inventory.json").write_text(json.dumps({"pages": {
                "3": {"title": "Proposed dwelling - ground floor plan"}}}))
            self.assertEqual(service._window_state(folder), (True, None))
            house = self.summary([room("bed", "Bedroom 1")], review_dir=folder)
            self.assertEqual(house["answer"]["not_ready_reason"], NO_WINDOWS)


class ViewUpdatingTests(unittest.TestCase):
    """calculation_service.view_updating compares the saved view with the newest calculation report: true while the view
    is older, whatever process is or isn't alive (fix wave C). The report here is written when the run finished."""

    def setUp(self):
        import subprocess, sys, time, os
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.project = {"id": "job", "review_dir": str(self.root)}
        self.sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(self.sleeper.wait)
        self.addCleanup(self.sleeper.kill)
        self.addCleanup(self.dir.cleanup)
        self.finished = time.time() - 5
        self.os = os

    def write_job(self, name, status="done", pid=None, finished=True):
        pid = self.sleeper.pid if pid is None else pid
        if name == "calculation_job.json" and status == "done":
            self.write_report()
        from datetime import datetime, timezone
        record = {"status": status, "pid": pid, "worker_pid": pid}
        if finished:
            record["finished_at"] = datetime.fromtimestamp(self.finished).astimezone().isoformat(timespec="seconds")
        (self.root / name).write_text(json.dumps(record), encoding="utf-8")

    def write_report(self, name="hourly_ai_preliminary_load_report.json"):
        path = self.root / name
        path.write_text("{}", encoding="utf-8")
        self.os.utime(path, (self.finished, self.finished))

    def write_view(self, age):
        path = self.root / ".workspace_view.cache"
        path.write_text("{}", encoding="utf-8")
        stamp = self.finished + age
        self.os.utime(path, (stamp, stamp))

    def test_calculation_done_with_its_worker_alive_and_view_older_than_the_run(self):
        self.write_job("calculation_job.json")
        self.write_view(-60)
        self.assertTrue(service.calculation_service.view_updating(self.project))

    def test_no_saved_view_yet_counts_as_updating(self):
        self.write_job("calculation_job.json")
        self.assertTrue(service.calculation_service.view_updating(self.project))

    def test_view_written_after_the_run_is_not_updating(self):
        self.write_job("calculation_job.json")
        self.write_view(+3)
        self.assertFalse(service.calculation_service.view_updating(self.project))

    def test_a_view_older_than_the_report_is_updating_whoever_is_alive(self):
        """Fix wave C ruling: the pilot's old figures were taken as current because the calculation's worker had exited
        while a range run lived on. Before: False here."""
        self.write_job("assumption_range_job.json", status="running")
        self.write_job("drawing_tasks_job.json", status="running")
        self.write_job("calculation_job.json", pid=2 ** 22 + 12345)
        self.write_view(-60)
        self.assertTrue(service.calculation_service.view_updating(self.project))

    def test_range_run_alive_and_calculation_never_run(self):
        self.write_job("assumption_range_job.json", status="running")
        self.assertFalse(service.calculation_service.view_updating(self.project))

    def test_dead_worker_with_an_old_view_is_still_updating(self):
        """Fix wave C ruling: a worker that exited without saving its view leaves the old figures, not current ones.
        Before: False here."""
        self.sleeper.kill()
        self.sleeper.wait()
        self.write_job("calculation_job.json")
        self.write_view(-60)
        self.assertTrue(service.calculation_service.view_updating(self.project))

    def test_a_phase_one_report_newer_than_the_view_is_updating(self):
        self.write_view(-60)
        self.write_report("phase1_base_room_load_report.json")
        self.assertTrue(service.calculation_service.view_updating(self.project))

    def test_a_calculation_still_running_is_the_working_state_not_updating(self):
        self.write_job("calculation_job.json", status="running", finished=False)
        self.assertFalse(service.calculation_service.view_updating(self.project))


if __name__ == "__main__":
    unittest.main()
