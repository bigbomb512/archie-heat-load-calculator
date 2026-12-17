#!/usr/bin/env python3
"""Job workspace backend: job setup, typed room areas and heights, and the job status the screens read."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import job_service, reviewer_room_geometry_service


class JobServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.project = {"id": "job", "name": "Corner cafe.pdf", "review_dir": str(self.root), "reasoning_packet": "x"}

    def tearDown(self):
        self.temp.cleanup()

    def test_guided_stage_gate_requires_a_current_complete_phase1_and_phase2_report(self):
        from backend import ai_preliminary_service, autonomous_tasks_service
        model = {
            "room_scope": {"status": "confirmed", "candidates": [
                {"key": "room-1", "label": "Shop", "area_m2": 40, "include": True, "status": "calculated"}]},
            "phase1_base_room_load_report": {"status": "draft", "blocked_reasons": [], "phase1_coverage": {"complete": True}},
            "phase1_base_room_load_report_stale": False,
            "hourly_ai_preliminary_load_report": {"included_scope_peak": {"final_design_total_kw": 20}},
        }
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
             patch.object(autonomous_tasks_service, "_task_progress", return_value={"waiting": 0, "blocked": 0, "total": 0}), \
             patch.object(ai_preliminary_service, "get", return_value=model):
            ready = job_service.status(SimpleNamespace(), self.project)
            model["phase1_base_room_load_report_stale"] = True
            stale_base = job_service.status(SimpleNamespace(), self.project)
        self.assertEqual((ready["stage"], ready["phase1_complete"], ready["phase2_complete"], ready["results_ready"]),
                         ("results", True, True, True))
        self.assertEqual((stale_base["stage"], stale_base["phase1_complete"]), ("phase1", False))

    def test_a_missing_area_is_not_a_needs_you_item_while_area_work_is_waiting(self):
        from backend import ai_preliminary_service, autonomous_tasks_service
        model = {"room_scope": {"status": "confirmed", "candidates": [
            {"key": "shop", "label": "Shop", "area_m2": None, "include": True, "status": "area_pending"}]}}
        area_task = {"task": "P0_room_sizes", "status": "waiting_for_reply", "reply_attempts": []}
        with patch.object(autonomous_tasks_service, "_all_current", side_effect=[[area_task], []]), \
             patch.object(autonomous_tasks_service, "_task_progress", return_value={"waiting": 0, "blocked": 0, "total": 0}), \
             patch.object(ai_preliminary_service, "get", return_value=model):
            working = job_service.status(SimpleNamespace(), self.project)
            finished = job_service.status(SimpleNamespace(), self.project)
        self.assertEqual(working["needs_you"]["phase1"], 0)
        self.assertEqual(finished["needs_you"]["phase1"], 1)

    def test_jobs_list_facts_are_saved_and_reused_after_a_restart_until_a_result_file_changes(self):
        # The first jobs list after a server restart re-read every job's large result files (~5 s on 26 jobs).
        (self.root / "ai_preliminary_input_set.json").write_text(json.dumps({"input_fingerprint": "fp-1"}))
        job_service._RESULT_FACTS.clear()
        self.assertEqual(job_service._saved_result_facts(self.root)["current_fingerprint"], "fp-1")
        self.assertTrue((self.root / job_service.RESULT_FACTS_FILE).is_file())
        job_service._RESULT_FACTS.clear()                      # a server restart
        with patch.object(job_service, "_read", wraps=job_service._read) as read:
            self.assertEqual(job_service._saved_result_facts(self.root)["current_fingerprint"], "fp-1")
        self.assertEqual([call.args[0].name for call in read.call_args_list], [job_service.RESULT_FACTS_FILE])
        (self.root / "ai_preliminary_input_set.json").write_text(json.dumps({"input_fingerprint": "fp-2-changed"}))
        job_service._RESULT_FACTS.clear()
        self.assertEqual(job_service._saved_result_facts(self.root)["current_fingerprint"], "fp-2-changed")
        # A saved file of another format version is not trusted.
        saved = json.loads((self.root / job_service.RESULT_FACTS_FILE).read_text())
        saved["schema"], saved["facts"]["current_fingerprint"] = -1, "stale"
        (self.root / job_service.RESULT_FACTS_FILE).write_text(json.dumps(saved))
        job_service._RESULT_FACTS.clear()
        self.assertEqual(job_service._saved_result_facts(self.root)["current_fingerprint"], "fp-2-changed")

    def test_project_list_summary_reads_saved_artifacts_without_a_freshness_rebuild(self):
        from backend import autonomous_tasks_service
        fingerprint = "saved-input-fingerprint"
        (self.root / "ai_preliminary_input_set.json").write_text(json.dumps({"input_fingerprint": fingerprint}))
        (self.root / "phase1_base_room_load_report.json").write_text(json.dumps({
            "preliminary_input_set_fingerprint": fingerprint,
            "phase1_coverage": {"complete": True}, "blocked_reasons": [],
        }))
        (self.root / "hourly_ai_preliminary_load_report.json").write_text(json.dumps({
            "preliminary_input_set_fingerprint": fingerprint,
            "included_scope_peak": {"final_design_total_kw": 18.4},
            "equipment_catalogue_hash": __import__("ai.equipment_catalogue", fromlist=["current_hash"]).current_hash(),
            "equipment_coverage": {"coverage_complete": True},
        }))
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
             patch.object(autonomous_tasks_service, "_task_progress", return_value={"waiting": 0, "blocked": 0}), \
             patch("backend.ai_preliminary_service.get", side_effect=AssertionError("must not rebuild the model")):
            summary = job_service.project_list_summary(SimpleNamespace(), self.project)
        self.assertEqual(summary["stage"], "results")
        self.assertTrue(summary["phase1_complete"])
        self.assertTrue(summary["phase2_complete"])
        self.assertTrue(summary["results_ready"])


    def test_weather_choice_gives_the_ai_picks_distance_only_for_a_confirmed_site_position(self):
        from ai import design_weather
        from backend import weather_pick_service
        table = {"source": "test", "locations": {"Sydney": {"db": 32}, "Melbourne": {"db": 34}}}
        with TemporaryDirectory() as folder, \
                patch.object(design_weather, "load_table", return_value=table), \
                patch.object(weather_pick_service, "effective", return_value=("Sydney", "picked by the AI")):
            root = Path(folder)
            turramurra = {"confirmed_address": "Turramurra NSW", "location": {"latitude_deg": -33.733, "longitude_deg": 151.129}}
            (root / "site_location_resolution.json").write_text(json.dumps(turramurra), encoding="utf-8")
            near = job_service._weather_choice(root, {}, "")
            self.assertEqual(near["weather_ai_pick"], "Sydney")
            self.assertTrue(14 <= near["weather_ai_distance_km"] <= 18, near["weather_ai_distance_km"])
            self.assertFalse(near["weather_ai_far"])
            # Albury is far from the Sydney point, so the pick is flagged.
            albury = {"confirmed_address": "Albury NSW", "location": {"latitude_deg": -36.08, "longitude_deg": 146.92}}
            (root / "site_location_resolution.json").write_text(json.dumps(albury), encoding="utf-8")
            self.assertTrue(job_service._weather_choice(root, {}, "")["weather_ai_far"])
            # An unconfirmed site has no distance.
            (root / "site_location_resolution.json").write_text(json.dumps({**turramurra, "confirmed_address": ""}), encoding="utf-8")
            unconfirmed = job_service._weather_choice(root, {}, "")
            self.assertIsNone(unconfirmed["weather_ai_distance_km"])
            self.assertFalse(unconfirmed["weather_ai_far"])
        with TemporaryDirectory() as folder, \
                patch.object(design_weather, "load_table", return_value=table), \
                patch.object(weather_pick_service, "effective", return_value=("Melbourne", "")):
            (Path(folder) / "site_location_resolution.json").write_text(json.dumps(turramurra), encoding="utf-8")
            chosen = job_service._weather_choice(Path(folder), {"weather_location": "Melbourne"}, "")
            self.assertEqual((chosen["weather_ai_pick"], chosen["weather_ai_distance_km"]), ("", None))

    def test_job_setup_saves_known_fields_and_refuses_unknown_choices(self):
        saved = job_service.save_job_setup(self.project, {"name": "  Corner   cafe ", "address": "1 Main St, Ryde NSW",
                                                          "building_type": "food_tenancy", "above": "floor", "edited_by": "Sam"})
        self.assertEqual((saved["name"], saved["address"], saved["building_type"], saved["above"], saved["updated_by"]),
                         ("Corner cafe", "1 Main St, Ryde NSW", "food_tenancy", "floor", "Sam"))
        self.assertEqual(job_service.job_setup(self.project)["address"], "1 Main St, Ryde NSW")
        with self.assertRaisesRegex(ValueError, "building type"):
            job_service.save_job_setup(self.project, {"building_type": "spaceship"})
        with self.assertRaisesRegex(ValueError, "above the tenancy"):
            job_service.save_job_setup(self.project, {"above": "sky"})
        kept = job_service.save_job_setup(self.project, {})
        self.assertEqual(kept["building_type"], "food_tenancy")

    def test_an_address_confirmed_on_review_stays_confirmed_until_it_changes(self):
        saved = job_service.save_job_setup(self.project, {"address": "27 Kurrajong Close, Pennant Hills NSW 2120",
                                                          "address_confirmed": True})
        self.assertIs(saved["address_confirmed"], True)
        # Saving Job details with the same address keeps the mark; a different address needs confirming again.
        self.assertIs(job_service.save_job_setup(self.project, {"address": "27  Kurrajong Close, Pennant Hills NSW 2120"})["address_confirmed"], True)
        self.assertIs(job_service.save_job_setup(self.project, {"address": "29 Kurrajong Close, Pennant Hills NSW 2120"})["address_confirmed"], False)
        self.assertIs(job_service.save_job_setup(self.project, {"address": "", "address_confirmed": True})["address_confirmed"], False)

    def test_the_answer_for_whats_above_is_applied_to_every_open_roof_question(self):
        job_service.save_job_setup(self.project, {"above": "roof"})
        records = [{"task": "P5_roof", "target": "shop", "status": "needs_contractor_answer"},
                   {"task": "P5_roof", "target": "bar", "status": "needs_contractor_answer"},
                   {"task": "P5_roof", "target": "kitchen", "status": "applied"}]
        posts = []
        from backend import autonomous_tasks_service, calculation_extraction_service
        with patch.object(autonomous_tasks_service, "_all_current", return_value=records), \
             patch.object(autonomous_tasks_service, "post", side_effect=lambda web, project, data, **_kwargs: posts.append(data)), \
             patch.object(calculation_extraction_service, "post"):
            answered = job_service.apply_roof_answer(SimpleNamespace(), self.project)
        self.assertEqual(answered, 2)
        self.assertEqual([(row["target"], row["answer"]) for row in posts], [("shop", "roof_directly_above"), ("bar", "roof_directly_above")])

    def test_project_roof_answer_updates_only_unknown_hand_trace_roofs_and_preserves_edges(self):
        job_service.save_job_setup(self.project, {"above": "floor"})
        hand = {"trace_id": "hand", "room_id": "shop", "declaration_source": "reviewer", "roof": "unknown",
                "edges": [{"index": 0, "boundary": "mall"}], "openings": [{"opening_id": "w", "edge_index": 0}],
                "openings_none_edges": [1]}
        already_answered = {**hand, "trace_id": "answered", "roof": "exposed", "roof_source": "reviewer"}
        ai_trace = {**hand, "trace_id": "ai", "declaration_source": "ai_determined"}
        calls = []
        from backend import autonomous_tasks_service, calculation_extraction_service
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
             patch.object(reviewer_room_geometry_service, "current_records", return_value=[hand, already_answered, ai_trace]), \
             patch.object(reviewer_room_geometry_service, "post", side_effect=lambda _web, _project, payload, **_kwargs: calls.append(payload)), \
             patch.object(calculation_extraction_service, "post") as rebuild:
            answered = job_service.apply_roof_answer(SimpleNamespace(), self.project)
            rebuild.assert_called_once()
            rebuild.reset_mock()
            job_service.apply_roof_answer(SimpleNamespace(), self.project, defer_evidence_rebuild=True)
            rebuild.assert_not_called()
        self.assertEqual(answered, 2)
        self.assertEqual(calls[0]["roof"], "not_exposed")
        self.assertEqual(calls[0]["reviewer"], "Answered on the Project tab")
        self.assertTrue(calls[0]["confirm_roof"])
        self.assertEqual(calls[0]["edges"], hand["edges"])
        self.assertEqual(calls[0]["openings"], hand["openings"])
        self.assertEqual(calls[0]["openings_none_edges"], [1])
        self.assertEqual({row["trace_id"] for row in calls}, {"hand", "ai"})

    def test_project_not_sure_keeps_p5_behavior_but_does_not_change_trace(self):
        job_service.save_job_setup(self.project, {"above": "not_sure"})
        from backend import autonomous_tasks_service
        posts = []
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[
                {"task": "P5_roof", "target": "shop", "status": "needs_contractor_answer"}]), \
             patch.object(autonomous_tasks_service, "post", side_effect=lambda _web, _project, payload, **_kwargs: posts.append(payload)), \
             patch.object(reviewer_room_geometry_service, "current_records", return_value=[
                 {"trace_id": "hand", "room_id": "shop", "roof": "unknown", "edges": [], "openings": []}]), \
             patch.object(reviewer_room_geometry_service, "post") as classify:
            self.assertEqual(job_service.apply_roof_answer(SimpleNamespace(), self.project), 1)
        self.assertEqual(posts[0]["answer"], "not_sure")  # existing P5 behavior remains
        classify.assert_not_called()

    def test_typed_areas_are_set_cleared_and_checked(self):
        job_service.save_area_override(self.project, {"room_id": "room-use:unassigned-level:kitchen", "label": "Kitchen",
                                                      "area_m2": 104.94, "edited_by": "Sam"})
        rows = job_service.area_overrides(self.root)
        self.assertEqual([(row["room_id"], row["area_m2"], row["edited_by"]) for row in rows],
                         [("room-use:unassigned-level:kitchen", 104.94, "Sam")])
        job_service.save_area_override(self.project, {"room_id": "room-use:unassigned-level:kitchen", "area_m2": 99})
        self.assertEqual([row["area_m2"] for row in job_service.area_overrides(self.root)], [99.0])
        job_service.save_area_override(self.project, {"room_id": "room-use:unassigned-level:kitchen", "area_m2": None})
        self.assertEqual(job_service.area_overrides(self.root), [])
        for bad in (0, -3, 25000, "12"):
            with self.assertRaisesRegex(ValueError, "area in m²"):
                job_service.save_area_override(self.project, {"room_id": "r", "area_m2": bad})
        with self.assertRaisesRegex(ValueError, "name"):
            job_service.save_area_override(self.project, {"area_m2": 10})

    def test_a_typed_area_wins_in_the_area_lookup_and_keeps_a_traced_room_outline(self):
        traced = {"room-use:unassigned-level:shop": {"room_id": "room-use:unassigned-level:shop", "room_label": "Shop",
                                                     "area_m2": 201.3, "trace_id": "t1", "edges": [{"index": 0, "boundary": "mall"}],
                                                     "declaration_source": "ai_determined"}}
        job_service.save_area_override(self.project, {"room_id": "room-use:unassigned-level:shop", "label": "Shop", "area_m2": 216.1})
        job_service.save_area_override(self.project, {"room_id": "room-use:unassigned-level:store", "label": "Store", "area_m2": 6})
        with patch.object(reviewer_room_geometry_service, "current_artifact_input", return_value={"records": [], "rooms": []}):
            base = reviewer_room_geometry_service.current_traced_areas(self.root)
        self.assertEqual(base["room-use:unassigned-level:store"]["area_source"], "edited")
        self.assertTrue(base["room-use:unassigned-level:store"]["area_only"])
        merged = reviewer_room_geometry_service.apply_area_overrides(traced, job_service.area_overrides(self.root))
        self.assertEqual(merged["room-use:unassigned-level:shop"]["area_m2"], 216.1)
        self.assertEqual(merged["room-use:unassigned-level:shop"]["area_source"], "edited")
        self.assertNotIn("area_only", merged["room-use:unassigned-level:shop"])
        self.assertEqual(traced["room-use:unassigned-level:shop"]["area_m2"], 201.3)  # input not changed
        self.assertEqual(base["room-use:unassigned-level:shop"]["area_m2"], 216.1)
        self.assertEqual(merged["room-use:unassigned-level:shop"]["edges"], [{"index": 0, "boundary": "mall"}])

    def test_status_counts_typed_areas_at_once_and_reads_the_site_from_the_drawings(self):
        tasks = [{"task": "P1_site", "target": "project", "status": "below_accuracy_bar",
                  "applied_value": {"site_text": "TENANCY 7, CENTRAL MALL"}},
                 {"task": "P0_wall_styles", "target": "b1", "status": "waiting_for_reply"}]
        model = {"room_scope": {"status": "confirmed", "candidates": [
                    {"key": "k", "label": "Kitchen", "area_m2": None, "include": False, "status": "no_area"},
                    {"key": "s", "label": "Shop", "area_m2": 216.1, "include": True, "status": "calculated",
                     "area_quality_label": "AI-determined (below accuracy bar)"}]},
                 "hourly_ai_preliminary_load_report": {"included_scope_peak": {"final_design_total_kw": 34.1}}}
        from backend import ai_preliminary_service, autonomous_tasks_service
        with patch.object(autonomous_tasks_service, "_all_current", return_value=tasks), \
             patch.object(ai_preliminary_service, "get", return_value=model):
            first = job_service.status(SimpleNamespace(), self.project)
            job_service.save_area_override(self.project, {"room_id": "k", "label": "Kitchen", "area_m2": 104.9})
            job_service.save_job_setup(self.project, {"address": "1 Main St", "above": "floor"})
            second = job_service.status(SimpleNamespace(), self.project)
        self.assertEqual(first["found_site"], "TENANCY 7, CENTRAL MALL")
        self.assertEqual(first["rooms"], {"total": 2, "included": 1, "with_area": 1})
        self.assertEqual(second["rooms"], {"total": 2, "included": 2, "with_area": 2})
        self.assertEqual((second["address"], second["above"], second["results_ready"]), ("1 Main St", "floor", True))
        self.assertEqual(second["area_overrides"][0]["area_m2"], 104.9)

    def test_status_passes_the_saved_envelope_through(self):
        shop = "room-use:unassigned-level:shop"
        model = {"room_scope": {"status": "confirmed", "candidates": [
            {"key": shop, "label": "Shop", "level": "Ground", "area_m2": 20, "include": True, "status": "calculated"}]}}
        envelope = {shop: {"has_outline": True, "roof": "not_exposed", "edges": [], "openings": [], "window_count": 0}}
        from backend import ai_preliminary_service, autonomous_tasks_service
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
             patch.object(ai_preliminary_service, "get", return_value=model), \
             patch.object(job_service, "envelope_rooms", return_value=envelope):
            status = job_service.status(SimpleNamespace(), self.project)
        self.assertEqual(status["envelope"], envelope)
    def test_typed_heights_are_saved_by_the_ceiling_identity_and_checked(self):
        saved = job_service.save_height_override(self.project, {"room_key": "room-use:unassigned-level:kitchen", "label": "Kitchen",
                                                                 "ceiling_height_mm": 3200})
        self.assertEqual(saved["room_id"], "room:unassigned-level:kitchen")
        self.assertEqual([(row["room_id"], row["room_key"], row["ceiling_height_mm"]) for row in job_service.height_overrides(self.root)],
                         [("room:unassigned-level:kitchen", "room-use:unassigned-level:kitchen", 3200)])
        for bad in (1000, 20000, "3.2"):
            with self.assertRaisesRegex(ValueError, "ceiling height"):
                job_service.save_height_override(self.project, {"label": "Kitchen", "ceiling_height_mm": bad})
        with self.assertRaisesRegex(ValueError, "room"):
            job_service.save_height_override(self.project, {"ceiling_height_mm": 3000})
        job_service.save_height_override(self.project, {"label": "Kitchen", "ceiling_height_mm": None})
        self.assertEqual(job_service.height_overrides(self.root), [])

    def test_a_typed_height_wins_in_the_ceiling_resolver_and_leaves_no_record_for_a_missing_room(self):
        from ai import ai_preliminary, ceiling_volume_resolution
        building = {"spaces": [{"name": "Kitchen", "level_name": "Unassigned level"}]}
        pack = ai_preliminary.load_pack()
        before = ceiling_volume_resolution.resolve(building, {}, {"rooms": []}, {}, pack, {}, None)
        kitchen = next(row for row in before["records"] if row["room_id"] == "room:unassigned-level:kitchen")
        self.assertEqual(kitchen["origin"], "preliminary_fallback")
        job_service.save_height_override(self.project, {"label": "Kitchen", "ceiling_height_mm": 3600})
        job_service.save_height_override(self.project, {"label": "Old store", "ceiling_height_mm": 3000})
        after = job_service.drop_typed_height_stubs(ceiling_volume_resolution.resolve(
            building, {}, {"rooms": []}, {}, pack, {}, job_service.with_typed_heights(before, self.root)))
        kitchen = next(row for row in after["records"] if row["room_id"] == "room:unassigned-level:kitchen")
        self.assertEqual((kitchen["ceiling_height_mm"], kitchen["origin"], kitchen["status"]), (3600.0, "contractor_override", "resolved"))
        self.assertNotIn("room:unassigned-level:old-store", [row["room_id"] for row in after["records"]])
        checked = ceiling_volume_resolution.validate(after)
        self.assertEqual(checked["fingerprint"], after["fingerprint"])
        self.assertIs(job_service.with_typed_heights(before, self.root / "none"), before)

    def test_clearing_a_typed_height_brings_back_the_drawing_height_and_keeps_other_overrides(self):
        # Codex review, 9 Dec 2026: a cleared typed height stayed in the model as a contractor override.
        from ai import ai_preliminary, ceiling_volume_resolution
        building = {"spaces": [{"name": "Kitchen", "level_name": "Unassigned level"},
                               {"name": "Hall", "level_name": "Unassigned level"}]}
        pack = ai_preliminary.load_pack()
        resolve = lambda existing: job_service.drop_typed_height_stubs(ceiling_volume_resolution.resolve(
            building, {}, {"rooms": []}, {}, pack, {}, job_service.with_typed_heights(existing, self.root)))
        first = ceiling_volume_resolution.resolve(building, {}, {"rooms": []}, {}, pack, {}, None)
        default = next(row for row in first["records"] if row["room_id"] == "room:unassigned-level:kitchen")["ceiling_height_mm"]
        hall = next(row for row in first["records"] if row["room_id"] == "room:unassigned-level:hall")
        hall["override"] = {"height_mm": 2900.0, "reviewer": "Engineer", "note": "Checked on site.", "updated_at": ""}
        job_service.save_height_override(self.project, {"label": "Kitchen", "ceiling_height_mm": 3600})
        typed = resolve(first)
        job_service.save_height_override(self.project, {"label": "Kitchen", "ceiling_height_mm": None})
        cleared = resolve(typed)
        rows = {row["room_id"]: row for row in cleared["records"]}
        self.assertEqual((rows["room:unassigned-level:kitchen"]["ceiling_height_mm"], rows["room:unassigned-level:kitchen"]["origin"]),
                         (default, "preliminary_fallback"))
        self.assertEqual((rows["room:unassigned-level:hall"]["ceiling_height_mm"], rows["room:unassigned-level:hall"]["origin"]),
                         (2900.0, "contractor_override"))

    def test_status_reports_heights_per_room_and_flags_typed_inputs_newer_than_the_result(self):
        model = {"room_scope": {"status": "confirmed", "candidates": [
                    {"key": "room-use:unassigned-level:kitchen", "label": "Kitchen", "level": "Unassigned level", "area_m2": 100, "include": True},
                    {"key": "room-use:unassigned-level:shop", "label": "Shop", "level": "Unassigned level", "area_m2": 200, "include": True}]},
                 "hourly_ai_preliminary_load_report": {"included_scope_peak": {"final_design_total_kw": 30.0}}}
        (self.root / "ceiling_volume_resolution.json").write_text(json.dumps({"records": [
            {"room_id": "room:unassigned-level:shop", "ceiling_height_mm": 2700.0, "origin": "preliminary_fallback"}]}))
        report = self.root / "hourly_ai_preliminary_load_report.json"
        report.write_text("{}")
        import os
        os.utime(report, (1_000_000, 1_000_000))
        from backend import ai_preliminary_service, autonomous_tasks_service
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
             patch.object(ai_preliminary_service, "get", return_value=model):
            first = job_service.status(SimpleNamespace(), self.project)
            job_service.save_height_override(self.project, {"label": "Kitchen", "ceiling_height_mm": 3200})
            second = job_service.status(SimpleNamespace(), self.project)
        self.assertFalse(first["result_stale"])
        self.assertEqual(first["room_heights"], {"room-use:unassigned-level:shop": {"ceiling_height_mm": 2700.0, "origin": "preliminary_fallback"}})
        self.assertTrue(second["result_stale"])
        self.assertEqual(second["stage"], "phase1")          # no Phase 1 result here; the out-of-date result is flagged
        self.assertEqual(second["room_heights"]["room-use:unassigned-level:kitchen"], {"ceiling_height_mm": 3200, "origin": "edited"})

    def test_the_saved_page_selection_is_returned_so_unticked_pages_stay_unticked(self):
        from backend import web_app
        self.assertIsNone(web_app.selected_pages(self.project))
        (self.root / "reviewed_decisions.json").write_text(json.dumps({"pages": [
            {"page": 21, "decision": "Confirm as detected"}, {"page": 20, "decision": "Confirm as floor plan"},
            {"page": "x"}, "bad", {"page": 20}]}))
        self.assertEqual(web_app.selected_pages(self.project), [20, 21])
        (self.root / "reviewed_decisions.json").write_text("{broken")
        self.assertIsNone(web_app.selected_pages(self.project))

    def test_traced_rooms_give_their_area_at_once_and_a_typed_area_still_wins(self):
        square = [[0, 0], [1000, 0], [1000, 500], [0, 500], [0, 0]]  # 1000 × 500 px at 10 mm/px = 50 m²
        (self.root / "reviewer_room_geometry.json").write_text(json.dumps({"records": [
            {"room_id": "k", "page": 20, "points_image_px": square, "calibration": {"status": "agreed", "mm_per_px": 10}},
            {"room_id": "s", "page": 20, "points_image_px": square, "calibration": {"status": "unresolved", "mm_per_px": None}},
            {"room_id": "b", "page": 20, "points_image_px": square[:3], "calibration": {"status": "agreed", "mm_per_px": 10}},
            {"room_id": "o", "page": 21, "points_image_px": square, "calibration": {"status": "declared_scale_rejected", "mm_per_px": 10},
             "declaration_source": "ai_determined"}]}))
        traced = job_service.traced_rooms(self.root)
        self.assertEqual(traced, {"k": {"area_m2": 50.0, "pages": [20], "source": "traced"},
                                  "o": {"area_m2": 50.0, "pages": [21], "source": "ai_determined"}})
        model = {"room_scope": {"status": "confirmed", "candidates": [
            {"key": "k", "label": "Kitchen", "area_m2": None, "include": False},
            {"key": "o", "label": "Office", "area_m2": None, "include": False}]}}
        from backend import ai_preliminary_service, autonomous_tasks_service
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
             patch.object(ai_preliminary_service, "get", return_value=model):
            job_service.save_area_override(self.project, {"room_id": "o", "label": "Office", "area_m2": 12})
            status = job_service.status(SimpleNamespace(), self.project)
        self.assertEqual(status["rooms"], {"total": 2, "included": 2, "with_area": 2})

    def test_envelope_summary_reads_wall_lengths_sources_roof_and_no_glazing_directly(self):
        points = [[0, 0], [400, 0], [400, 500], [0, 500], [0, 0]]
        (self.root / "reviewer_room_geometry.json").write_text(json.dumps({"records": [{
            "trace_id": "t", "room_id": "shop", "page": 20, "points_image_px": points,
            "calibration": {"status": "agreed", "mm_per_px": 10},
            "edges": [{"index": 0, "boundary": "mall"}], "edge_sources": {"0": "ai_determined"},
            "roof": "not_exposed", "roof_source": "reviewer", "openings": [{"edge_index": 0}],
            "openings_none_edges": [1],
        }]}))
        room = job_service.envelope_rooms(self.root)["shop"]
        self.assertEqual(room["edges"][0], {"trace_id": "t", "page": 20, "index": 0, "boundary": "mall",
                                             "length_m": 4.0, "source": "ai_determined"})
        self.assertEqual((room["roof"], room["roof_source"], room["window_count"], room["no_glazing_edges"]),
                         ("not_exposed", "reviewer", 1, [{"trace_id": "t", "index": 1}]))

    def test_below_accuracy_bar_is_scoped_to_each_rooms_own_trace_sources(self):
        square = [[0, 0], [400, 0], [400, 500], [0, 500], [0, 0]]
        (self.root / "reviewer_room_geometry.json").write_text(json.dumps({"records": [
            {"trace_id": "shop-trace", "room_id": "shop", "points_image_px": square,
             "calibration": {"mm_per_px": 10}, "edges": [{"index": 0, "boundary": "external"}],
             "edge_sources": {"0": "ai_fallback"}, "roof": "unknown"},
            {"trace_id": "kitchen-trace", "room_id": "kitchen", "points_image_px": square,
             "calibration": {"mm_per_px": 10}, "edges": [{"index": 0, "boundary": "external"}],
             "edge_sources": {"0": "reviewer"}, "roof": "not_exposed", "roof_source": "reviewer"},
        ]}))
        rooms = job_service.envelope_rooms(self.root)
        self.assertTrue(rooms["shop"]["below_accuracy_bar"])
        self.assertFalse(rooms["kitchen"]["below_accuracy_bar"])

    def test_status_before_the_drawings_are_prepared(self):
        project = {**self.project, "reasoning_packet": ""}
        from backend import autonomous_tasks_service
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[]):
            status = job_service.status(SimpleNamespace(), project)
        self.assertEqual((status["stage"], status["drawings_confirmed"], status["results_ready"], status["rooms"]["total"]),
                         ("drawings", False, False, 0))


if __name__ == "__main__":
    unittest.main()
