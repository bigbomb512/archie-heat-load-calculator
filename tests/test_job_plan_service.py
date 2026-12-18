import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import ai_preliminary_service, job_files, job_plan_service, job_service

SQUARE = [[0, 0], [100, 0], [100, 100], [0, 100], [0, 0]]


def _trace(room_id, label, status, source="ai_determined", **extra):
    return {"room_id": room_id, "room_label": label, "page": 1, "points_image_px": SQUARE,
            "declaration_source": source, "calibration": {"status": status}, **extra}


class JobPlanServiceTests(unittest.TestCase):
    def plan(self, candidates, traces=(), traced_areas=None, uses=(), base=None, final=None, status=None,
             tasks=(), stale=False):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "room_use_resolution.json").write_text(json.dumps({"records": list(uses)}))
        project = {"id": "j", "review_dir": str(root)}
        status = {"phase1_complete": True, "results_ready": False, "result_stale": False,
                  "area_overrides": [], **(status or {})}
        model = {"room_scope": {"candidates": candidates},
                 "phase1_base_room_load_report": base or {},
                 "phase1_base_room_load_report_stale": stale,
                 "hourly_ai_preliminary_load_report": final or {}}
        g = job_plan_service.reviewer_room_geometry_service
        with patch.object(job_plan_service.job_service, "status", return_value=status), \
             patch.object(job_plan_service.ai_preliminary_service, "get", return_value=model), \
             patch.object(g, "current_artifact_input", return_value={"records": list(traces)}), \
             patch.object(g, "current_traced_areas", return_value=traced_areas or {}), \
             patch.object(g, "_paths", return_value={}), \
             patch.object(g, "_page_context", return_value=[{"page": 1, "image_width_px": 100, "image_height_px": 100}]), \
             patch("backend.autonomous_tasks_service._all_current", return_value=list(tasks)):
            result = job_plan_service.get(SimpleNamespace(), project)
        return result, {row["room_id"]: row for row in result["rooms"]}

    def test_outline_line_style_follows_how_the_scale_was_checked(self):
        candidates = [{"key": key, "label": key.title(), "include": True, "status": "calculated"}
                      for key in ("shop", "bar", "store", "office")]
        traces = [_trace("shop", "Shop", "agreed"),
                  _trace("bar", "Bar", "declared_scale_rejected"),
                  _trace("store", "Store", "declared_scale_only"),
                  _trace("office", "Office", "", source="reviewer")]
        result, _ = self.plan(candidates, traces)
        styles = {row["room_id"]: row["line_style"] for row in result["outlines"]}
        self.assertEqual(styles, {"shop": "solid", "bar": "solid", "store": "dashed", "office": "solid"})

    def test_plan_draws_tidied_outlines_and_leaves_the_traces_alone(self):
        # First-run plan, Task 5.1: the drawing is squared up; the stored trace (and so the area and load) is not.
        wobbly = [[0, 0], [400, 0], [408, 300], [0, 300], [0, 0]]
        candidates = [{"key": "bed", "label": "Bed", "include": True, "status": "calculated"}]
        trace = _trace("bed", "Bed", "agreed", points_image_px=[list(point) for point in wobbly],
                       calibration={"status": "agreed", "mm_per_px": 10})
        result, _ = self.plan(candidates, [trace])
        drawn = result["outlines"][0]["points"]
        self.assertEqual(len(drawn), len(wobbly))
        self.assertTrue(all(a[0] == b[0] or a[1] == b[1] for a, b in zip(drawn, drawn[1:])), drawn)
        self.assertEqual(trace["points_image_px"], wobbly)

    def test_an_edge_holding_a_saved_window_keeps_its_length(self):
        step = [[0, 0], [400, 0], [400, 300], [300, 300], [300, 310], [0, 310]]
        candidates = [{"key": "bed", "label": "Bed", "include": True, "status": "calculated"}]
        trace = _trace("bed", "Bed", "agreed", trace_id="t-bed", points_image_px=step,
                       calibration={"status": "agreed", "mm_per_px": 10})
        windows = {"placed": [{"mark": "W17", "trace_id": "t-bed", "edge_index": 3, "tag_position": {"page": 1, "x": 300, "y": 305}}]}
        with patch.object(job_plan_service, "_read_windows", return_value=windows):
            result, _ = self.plan(candidates, [trace])
        drawn = result["outlines"][0]["points"]
        self.assertEqual((drawn[3][1], drawn[4][1]), (300, 310))

    def test_a_room_narrower_than_600_mm_everywhere_is_a_sliver(self):
        # The sample house's Alfresco: a strip a few hundred millimetres deep is drawn as its numbered marker only.
        candidates = [{"key": key, "label": key.title(), "include": True, "status": "calculated"} for key in ("strip", "bed")]
        scale = {"status": "agreed", "mm_per_px": 10}
        traces = [_trace("strip", "Strip", "agreed", points_image_px=[[0, 0], [500, 0], [500, 50], [0, 50]], calibration=scale),
                  _trace("bed", "Bed", "agreed", points_image_px=[[0, 100], [400, 100], [400, 400], [0, 400]], calibration=scale)]
        result, _ = self.plan(candidates, traces)
        slivers = {row["room_id"]: row["sliver"] for row in result["outlines"]}
        self.assertEqual(slivers, {"strip": True, "bed": False})

    def test_area_basis_labels_area_only_estimates_and_remainders(self):
        candidates = [{"key": "a", "label": "A", "include": True, "status": "calculated"},
                      {"key": "b", "label": "B", "include": True, "status": "calculated"},
                      {"key": "c", "label": "C", "include": True, "status": "calculated", "area_m2": 9,
                       "area_origin": "pdf_evidence"},
                      {"key": "d", "label": "D", "include": True, "status": "calculated", "area_m2": 30,
                       "area_origin": "reviewer_traced"},
                      {"key": "e", "label": "E", "include": True, "status": "calculated", "area_m2": 20,
                       "area_origin": "ai_determined"}]
        traced = {"a": {"area_m2": 12, "area_source": "AI estimate from the plan"},
                  "b": {"area_m2": 30, "area_source": "tenancy area remainder"}}
        _, rooms = self.plan(candidates, traced_areas=traced)
        self.assertEqual([rooms[key]["area_basis"] for key in "abcde"],
                         ["estimate", "remainder", "printed", "measured", "ai_outline"])
        self.assertEqual(rooms["a"]["area_label"], "AI estimate from the plan")

    def test_room_kind_comes_from_the_room_use_scope_not_the_name(self):
        candidates = [{"key": "shop", "label": "Shop", "include": True, "status": "calculated"}]
        uses = [{"room_id": "cold", "original_label": "Store 2", "space_scope": "refrigeration_process"},
                {"room_id": "shop", "original_label": "Shop", "space_scope": "comfort_hvac"}]
        traced = {"cold": {"area_m2": 7.5, "area_source": "ai_determined", "calibration_status": "agreed"}}
        result, rooms = self.plan(candidates, [_trace("cold", "Store 2", "agreed")], traced, uses)
        self.assertEqual((rooms["cold"]["kind"], rooms["cold"]["state"], rooms["cold"]["area_m2"]),
                         ("refrigeration", "sized_separately", 7.5))
        self.assertFalse(rooms["cold"]["included"])
        self.assertEqual(rooms["shop"]["kind"], "comfort")
        self.assertEqual(result["outlines"][0]["kind"], "refrigeration")

    def test_each_room_carries_the_name_it_shows_when_nobody_renamed_it(self):
        # The Rooms tab offers "Use the drawing's name" only when the shown name differs from this one, so Turramurra's
        # two Storage rooms, shown with their levels, are never offered a bare "Storage".
        candidates = [{"key": "sb", "label": "Storage", "include": True, "status": "calculated", "level": "Basement"},
                      {"key": "sf", "label": "Storage", "include": True, "status": "calculated", "level": "First Floor"},
                      {"key": "bed", "label": "Bedroom 2", "include": True, "status": "calculated", "level": "First Floor"}]
        _, rooms = self.plan(candidates)
        self.assertEqual({key: (row["display_name"], row["default_name"]) for key, row in rooms.items()},
                         {"sb": ("Storage (Basement)", "Storage (Basement)"),
                          "sf": ("Storage (First Floor)", "Storage (First Floor)"),
                          "bed": ("Bedroom 2", "Bedroom 2")})

    def test_a_room_that_isnt_cooled_says_so_rather_than_waiting_for_a_load(self):
        candidates = [{"key": "ens", "label": "Ensuite", "include": True, "status": "calculated", "area_m2": 8.2}]
        uses = [{"room_id": "ens", "original_label": "Ensuite", "space_scope": "not_cooled"}]
        _, rooms = self.plan(candidates, uses=uses)
        self.assertEqual((rooms["ens"]["kind"], rooms["ens"]["state"], rooms["ens"]["included"]), ("not_cooled", "not_cooled", False))

    def test_room_without_an_area_is_being_found_then_typed_never_left_out(self):
        bar = {"key": "bar", "label": "Bar", "include": False, "status": "no_area", "level": "Unassigned level"}
        waiting = [{"task": "P0_room_sizes", "status": "waiting_for_reply", "reply_attempts": []}]
        _, rooms = self.plan([bar], tasks=waiting)
        self.assertEqual(rooms["bar"]["state"], "finding_area")
        self.assertEqual(rooms["bar"]["level"], "")
        _, rooms = self.plan([bar], tasks=[])
        self.assertEqual(rooms["bar"]["state"], "needs_area")

    def test_phase1_load_shows_only_from_a_current_unblocked_result_that_included_the_room(self):
        candidates = [{"key": "shop", "label": "Shop", "include": True, "status": "calculated", "area_m2": 50},
                      {"key": "bar", "label": "Bar", "include": True, "status": "calculated", "area_m2": 10}]
        base = {"room_peaks": [{"room_id": "m1", "name": "Shop", "design_total_kw": 2.5},
                               {"room_id": "m2", "name": "Bar", "design_total_kw": 0.4}],
                "phase1_coverage": {"rooms_included": ["Shop"]}}
        _, rooms = self.plan(candidates, base=base)
        self.assertEqual((rooms["shop"]["phase1_kw"], rooms["shop"]["w_m2"], rooms["shop"]["state"]), (2.5, 50.0, "done"))
        self.assertEqual((rooms["bar"]["phase1_kw"], rooms["bar"]["state"]), (None, "finding_surfaces"))
        _, rooms = self.plan(candidates, base={**base, "blocked_reasons": ["No wall resolved."]})
        self.assertIsNone(rooms["shop"]["phase1_kw"])
        _, rooms = self.plan(candidates, base=base, stale=True)
        self.assertEqual((rooms["shop"]["phase1_kw"], rooms["shop"]["state"]), (None, "finding_surfaces"))

    def test_final_room_load_needs_a_current_full_result(self):
        candidates = [{"key": "shop", "label": "Shop", "include": True, "status": "calculated", "area_m2": 50}]
        final = {"room_peaks": [{"room_id": "m1", "name": "Shop", "design_total_kw": 9.1}]}
        _, rooms = self.plan(candidates, final=final, status={"results_ready": True})
        self.assertEqual((rooms["shop"]["final_kw"], rooms["shop"]["final_w_m2"]), (9.1, 182.0))
        _, rooms = self.plan(candidates, final=final, status={"results_ready": True, "result_stale": True})
        self.assertIsNone(rooms["shop"]["final_kw"])


    def test_a_room_in_a_current_full_load_is_done_even_when_the_building_load_is_out_of_date(self):
        # 10 Dec 2026, sample house copy: "Work out the full load" rebuilt the inputs (so the building load went out
        # of date) and calculated only the full load; every room then read "isn't in the total yet" though the total
        # included it.
        candidates = [{"key": "shop", "label": "Shop", "include": True, "status": "calculated", "area_m2": 50},
                      {"key": "bar", "label": "Bar", "include": True, "status": "calculated", "area_m2": 10}]
        base = {"room_peaks": [{"room_id": "m1", "name": "Shop", "design_total_kw": 2.5}],
                "phase1_coverage": {"rooms_included": ["Shop"]}}
        final = {"room_peaks": [{"room_id": "m1", "name": "Shop", "design_total_kw": 9.1}]}
        _, rooms = self.plan(candidates, base=base, final=final, stale=True, status={"results_ready": True})
        self.assertEqual((rooms["shop"]["final_kw"], rooms["shop"]["state"]), (9.1, "done"))
        self.assertEqual(rooms["bar"]["state"], "finding_surfaces")
        _, rooms = self.plan(candidates, base=base, final=final, stale=True,
                             status={"results_ready": True, "result_stale": True})
        self.assertEqual(rooms["shop"]["state"], "finding_surfaces")

    def test_a_full_load_figure_matched_only_by_a_repeated_name_doesnt_count_both_rooms(self):
        # Codex review: two "Storage" rooms, one calculated; a name match must not mark the other one counted.
        candidates = [{"key": "room-use:basement:storage", "label": "Storage", "level": "Basement", "include": True,
                       "status": "calculated", "area_m2": 12},
                      {"key": "room-use:first:storage", "label": "Storage", "level": "First", "include": True,
                       "status": "calculated", "area_m2": 9}]
        for source in ({}, {"source_room_id": "room:unassigned-level:storage"}):
            with self.subTest(source=source):
                final = {"room_peaks": [{"name": "Storage", "design_total_kw": 2.0, **source}]}
                _, rooms = self.plan(candidates, base={}, final=final, stale=True, status={"results_ready": True})
                self.assertEqual([rooms[key]["state"] for key in ("room-use:basement:storage", "room-use:first:storage")],
                                 ["finding_surfaces", "finding_surfaces"])
        spelled = [candidates[0], {**candidates[1], "label": "STORAGE"}]  # one lookup key for both spellings
        _, rooms = self.plan(spelled, base={}, final={"room_peaks": [{"name": "Storage", "design_total_kw": 2.0}]},
                             stale=True, status={"results_ready": True})
        self.assertEqual(rooms["room-use:first:storage"]["state"], "finding_surfaces")
        final = {"room_peaks": [{"name": "Storage", "design_total_kw": 2.0, "source_room_id": "room-use:first:storage"}]}
        _, rooms = self.plan(candidates, base={}, final=final, stale=True, status={"results_ready": True})
        self.assertEqual([rooms[key]["state"] for key in ("room-use:basement:storage", "room-use:first:storage")],
                         ["finding_surfaces", "done"])

    def test_each_room_carries_the_persons_cooled_answer(self):
        # Full sample-house run, 10 Dec 2026: rooms marked "Not a cooled room" still counted as cooled rooms left out.
        candidates = [{"key": key, "label": key.title(), "include": True, "status": "calculated", "area_m2": 12}
                      for key in ("bed", "dup", "store")]
        with patch("backend.quick_fix_service.cooled_choices", return_value={"dup": False, "store": True}):
            _, rooms = self.plan(candidates)
        self.assertEqual({key: rooms[key]["cooled_choice"] for key in rooms}, {"bed": None, "dup": False, "store": True})
        # Codex review: a room marked not cooled is not cooled on every screen, even with no area (no "type its area").
        candidates.append({"key": "bed-2", "label": "BED 2", "include": False, "status": "no_area"})
        with patch("backend.quick_fix_service.cooled_choices", return_value={"dup": False, "bed-2": False}):
            _, rooms = self.plan(candidates)
        self.assertEqual((rooms["dup"]["state"], rooms["bed-2"]["state"], rooms["bed"]["state"]),
                         ("not_cooled", "not_cooled", "finding_surfaces"))
        # A room the drawings call not cooled that the person marked cooled is worked out like any cooled room.
        self.assertEqual(job_plan_service._room_state({"include": False, "status": "no_area"}, "not_cooled", None, None,
                                                      False, True, cooled_choice=True), "needs_area")
        self.assertEqual(job_plan_service._room_state({}, "not_cooled", 9, None, False, True), "not_cooled")

    def test_plan_and_report_agree_on_not_cooled(self):
        # Demo job, 16 Dec 2026: the desk plan showed Ens and Wir (1) like cooled rooms while the report's map greyed
        # them. Both maps draw from this plan with one rule (plan.js notCooled) that reads each room's state: the room
        # and its outline must carry the same state from _room_state, and the person's answer must decide it.
        candidates = [{"key": "room-use:first:ens", "label": "Ens", "include": True, "status": "calculated", "area_m2": 4.2},
                      {"key": "room-use:first:wir-1", "label": "Wir (1)", "include": True, "status": "calculated", "area_m2": 4.2},
                      {"key": "room-use:first:wir", "label": "Wir", "include": True, "status": "calculated", "area_m2": 0.5},
                      {"key": "room-use:first:robe", "label": "Robe", "include": True, "status": "calculated", "area_m2": 3.0},
                      {"key": "room-use:first:bed-2", "label": "Bed 2", "include": True, "status": "calculated", "area_m2": 13.7}]
        uses = [{"room_id": key, "original_label": label, "space_scope": scope}
                for key, label, scope in (("room-use:first:ens", "Ens", "not_cooled"),
                                          ("room-use:first:wir-1", "Wir (1)", "not_cooled"),
                                          ("room-use:first:wir", "Wir", "comfort_hvac"),
                                          ("room-use:first:robe", "Robe", "not_cooled"),
                                          ("room-use:first:bed-2", "Bed 2", "comfort_hvac"))]
        traces = [_trace(row["key"], row["label"], "declared_scale_only") for row in candidates]
        # Wir marked "Not a cooled room" (the demo job's own answer); Robe switched to "Cool it".
        with patch("backend.quick_fix_service.cooled_choices",
                   return_value={"room-use:first:wir": False, "room-use:first:robe": True}):
            result, rooms = self.plan(candidates, traces, uses=uses)
        outlines = {row["room_id"]: row for row in result["outlines"]}
        for key, room in rooms.items():
            self.assertEqual(outlines[key]["state"], room["state"], key)
        not_cooled = {key for key, room in rooms.items() if room["state"] == "not_cooled"}
        self.assertEqual(not_cooled, {"room-use:first:ens", "room-use:first:wir-1", "room-use:first:wir"})
        self.assertEqual({key for key, room in rooms.items() if room["included"] is False}, not_cooled)
        # The person's "Cool it" wins over the drawings' "not cooled": the room is worked out as a cooled room.
        self.assertNotEqual(rooms["room-use:first:robe"]["state"], "not_cooled")
        self.assertTrue(rooms["room-use:first:robe"]["included"])

class OpenInformationNeedsTests(unittest.TestCase):
    def test_counts_only_unanswered_undecided_needs_of_the_current_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(job_service.open_information_needs(root), 0)
            (root / "skill_workflow_run.json").write_text(json.dumps({"run_id": "r1"}))
            proposals = root / "skill_workflow_runs" / "r1" / "proposals"
            proposals.mkdir(parents=True)
            (proposals / "information_needs.json").write_text(json.dumps(
                {"proposal_fields": {"needs": [{"target": "Shop"}, {"target": "Bar"}, {"target": "Kitchen"}]}}))
            self.assertEqual(job_service.open_information_needs(root), 3)
            (root / "information_answers.json").write_text(json.dumps({"answers": {"information_needs:needs:0": {}}}))
            (root / "skill_review_decisions.json").write_text(json.dumps(
                {"decisions": {"information_needs:needs:1": {"status": "rejected"}}}))
            self.assertEqual(job_service.open_information_needs(root), 1)


class CachedFreshnessTests(unittest.TestCase):
    def test_source_fingerprints_are_worked_out_again_after_any_saved_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.json").write_text("{}")
            paths = {"root": root}
            calls = []
            with patch.object(ai_preliminary_service, "_sources", side_effect=lambda _: calls.append(1) or {"x": str(len(calls))}):
                first = ai_preliminary_service._current_sources(paths)
                again = ai_preliminary_service._current_sources(paths)
                staged = root / "a.json.stage"
                staged.write_text('{"changed": true}')
                os.replace(staged, root / "a.json")
                changed = ai_preliminary_service._current_sources(paths)
            self.assertEqual((first, again, changed, len(calls)), ({"x": "1"}, {"x": "1"}, {"x": "2"}, 2))

    def test_signature_covers_nested_json_and_extra_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "runs").mkdir()
            (root / "runs" / "p.json").write_text("{}")
            pdf = root / "set.pdf"
            pdf.write_bytes(b"%PDF")
            before = job_files.signature(root, [str(pdf)])
            pdf.write_bytes(b"%PDF-changed")
            self.assertNotEqual(before, job_files.signature(root, [str(pdf)]))
            self.assertIn(str(root / "runs" / "p.json"), {row[0] for row in before})



class JobPlanRouteTests(unittest.TestCase):
    """/api/job-plan is open to viewers; the drawing's render is an editor-only file (/api/artifact), so a viewer's plan
    carries no drawing rather than a broken image (first-run plan, Task 5.2)."""

    def call(self, role):
        from backend import web_app
        payload = {"pages": [{"page": 1, "preview_url": "/api/artifact?project_id=p1&artifact=s.png",
                              "preview_matches_vector_coordinates": True}], "outlines": []}
        request = SimpleNamespace(path="/api/job-plan?project_id=p1", _identity=lambda: None)
        with patch.object(web_app, "project_by_id", return_value={"id": "p1", "review_dir": "/nowhere"}), \
                patch.object(web_app.security, "require_project_role", return_value=role), \
                patch.object(job_plan_service, "get", return_value=payload):
            return web_app.api_job_plan(request)

    def test_viewer_gets_no_drawing(self):
        self.assertEqual([row["preview_url"] for row in self.call("viewer")["pages"]], [""])

    def test_editor_gets_the_drawing(self):
        self.assertEqual([row["preview_url"] for row in self.call("editor")["pages"]],
                         ["/api/artifact?project_id=p1&artifact=s.png"])


class PlanWindowSpanTests(unittest.TestCase):
    TRACE = {"trace_id": "t1", "points_image_px": [[0, 0], [100, 0], [100, 50], [0, 50]],
             "calibration": {"mm_per_px": 50}}  # edge 0 is 5 m long

    def span(self, **row):
        base = {"mark": "W1", "trace_id": "t1", "edge_index": 0, "width_m": 1.0,
                "tag_position": {"page": 1, "x": 20, "y": -8}}
        return job_plan_service._plan_windows({"placed": [{**base, **row}]}, [self.TRACE])[0].get("span")

    def test_window_is_drawn_where_its_tag_is_at_its_scheduled_width(self):
        self.assertEqual(self.span(), [0.1, 0.3])  # centred 1 m along, 1 m wide

    def test_two_windows_on_one_wall_get_their_own_places(self):
        self.assertNotEqual(self.span(), self.span(mark="W2", tag_position={"page": 1, "x": 80, "y": -8}))

    def test_window_stays_inside_its_wall(self):
        self.assertEqual(self.span(tag_position={"page": 1, "x": 99, "y": 0}), [0.8, 1.0])
        self.assertEqual(self.span(width_m=9), [0.0, 1.0])

    def test_closing_edge_and_unknown_scale(self):
        self.assertEqual(self.span(edge_index=3, tag_position={"page": 1, "x": 0, "y": 25}), [0.3, 0.7])  # 2.5 m wall, centred
        self.assertIsNone(job_plan_service._plan_windows(
            {"placed": [{"mark": "W1", "trace_id": "t1", "edge_index": 0, "width_m": 1,
                         "tag_position": {"x": 1, "y": 1}}]}, [{"trace_id": "t1", "points_image_px": [[0, 0], [1, 0], [1, 1]]}])[0].get("span"))
        self.assertIsNone(self.span(edge_index=9))


if __name__ == "__main__":
    unittest.main()
