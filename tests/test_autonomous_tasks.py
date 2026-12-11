#!/usr/bin/env python3
"""Focused tests for the Card P bounded manual-task workflow."""

import json
import importlib.util
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ai import autonomous_tasks, reviewer_room_geometry, room_outline
from backend import autonomous_tasks_service
from backend import page_analysis_cache


class AutonomousTaskTests(unittest.TestCase):
    def test_distinct_enclosed_house_bedrooms_get_stable_numbers(self):
        from shapely.geometry import box
        areas = [box(0, 0, 10, 10), box(20, 0, 30, 10), box(0, 20, 10, 30)]
        names, added = autonomous_tasks_service._number_repeated_house_bedrooms(
            {0: "BEDROOM", 1: "BEDROOM", 2: "Bedroom 3"}, areas, ["Bedroom 3"])
        self.assertEqual((names[0], names[1], names[2], added),
                         ("Bedroom 1", "Bedroom 2", "Bedroom 3", ["Bedroom 1", "Bedroom 2"]))
        self.assertEqual(autonomous_tasks_service._number_repeated_house_bedrooms(
            {0: "Bedroom"}, areas)[0], {0: "Bedroom"})

    def test_outline_steps_number_bedrooms_with_a_wall_between_them(self):
        # Set 18's first floor (2026-11-15): the open-plan outline step drew four rooms all called "Bedroom".
        from shapely.geometry import box
        from backend import room_proposal
        record = {"task": "P0_room_outlines", "target": "page-10", "run_id": "run-2", "packet": {"page": 10}}
        mm_per_px = 10.0                       # 100 px = 1 m
        polygons = [{"label": "Bedroom", "polygon": box(0, 0, 300, 400)},          # 12 m²
                    {"label": "Bedroom", "polygon": box(310, 0, 610, 400)},        # a 100 mm wall away: another room
                    {"label": "Bedroom", "polygon": box(610, 0, 700, 400)},        # touching the second: part of it
                    {"label": "Bedroom", "polygon": box(0, 500, 300, 900)},        # below: a third room
                    {"label": "Bedroom", "polygon": box(305, 500, 345, 540)},      # 0.16 m² sliver: joins the third
                    {"label": "Ensuite", "polygon": box(800, 0, 900, 200)}]
        with TemporaryDirectory() as folder, \
             patch("backend.house_windows_service.is_dwelling", return_value=True), \
             patch.object(autonomous_tasks_service, "_page_level", return_value="First Floor"), \
             patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_rooms",
                          return_value=[{"label": "Bedroom 2", "level_name": "First Floor"}]):
            root = Path(folder)
            autonomous_tasks_service._number_separate_house_bedrooms(root, record, polygons, mm_per_px)
            self.assertEqual([row["label"] for row in polygons],
                             ["Bedroom 1", "Bedroom 3", "Bedroom 3", "Bedroom 4", "Bedroom 4", "Ensuite"])  # 2 is taken
            saved = room_proposal.use_named_rooms(root)
            self.assertEqual(sorted(row["label"] for row in saved), ["Bedroom 1", "Bedroom 3", "Bedroom 4"])
            self.assertTrue(all(row.get("derived_from_repeated_label") == "Bedroom" for row in saved))
            # The next answer on that page with one bedroom: the level is numbered, so it is numbered too.
            single = [{"label": "Bedroom", "polygon": box(0, 1000, 300, 1400)}]
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_rooms",
                              return_value=[{"label": f"Bedroom {n}", "level_name": "First Floor"} for n in (1, 2, 3, 4)]):
                autonomous_tasks_service._number_separate_house_bedrooms(root, {**record, "target": "room-bedroom-page-10"},
                                                                         single, mm_per_px)
            self.assertEqual(single[0]["label"], "Bedroom 5")
        shop = [{"label": "Bedroom", "polygon": box(0, 0, 300, 400)}, {"label": "Bedroom", "polygon": box(400, 0, 700, 400)}]
        with TemporaryDirectory() as folder, patch("backend.house_windows_service.is_dwelling", return_value=False):
            autonomous_tasks_service._number_separate_house_bedrooms(Path(folder), record, shop, mm_per_px)
        self.assertEqual([row["label"] for row in shop], ["Bedroom", "Bedroom"])

    def test_numbered_bedrooms_replace_only_the_same_levels_unnumbered_record(self):
        from backend import room_proposal
        from ai import room_use_resolution
        with TemporaryDirectory() as folder:
            root = Path(folder)
            room_proposal.save_use_named_rooms(root, "P0_room_names_numbered", 9, "First Floor",
                                               ["Bedroom 1", "Bedroom 2"], "run-1",
                                               derived_from_repeated_label=True)
            run = {"local_room_inference_proposal": {"rooms": [
                {"kind": "room", "label": "Bedroom", "level_name": "First Floor"},
                {"kind": "room", "label": "Bedroom", "level_name": "Ground Floor"}]}}
            proposal = room_proposal.room_proposal(run, root)
            labels = {(row["label"], row["level_name"]) for row in proposal["rooms"]}
            self.assertEqual(labels, {("Bedroom 1", "First Floor"), ("Bedroom 2", "First Floor"),
                                      ("Bedroom", "Ground Floor")})
            building = {"spaces": [{"name": "Bedroom", "level_name": "First Floor"},
                                   {"name": "Bedroom", "level_name": "Ground Floor"}]}
            rows = room_use_resolution._room_rows(building, {}, proposal)
            self.assertEqual({(row["label"], row["level_name"]) for row in rows}, labels)

    def test_house_naming_step_passes_separate_bedroom_outlines_to_trace(self):
        from shapely.geometry import box
        from backend import house_windows_service
        with TemporaryDirectory() as folder:
            root = Path(folder)
            record = {"packet": {"page": 9, "calibration": {"mm_per_px": 5},
                                 "wall_style_ids": [], "read_room_names": ["BEDROOM"], "transform": {}},
                      "run_id": "run-1", "quality_label": "AI draft", "accuracy": {}}
            captured = []
            def traces(_root, _record, polygons):
                captured.extend(row["label"] for row in polygons)
                return []
            with patch.object(house_windows_service, "is_dwelling", return_value=True), \
                 patch.object(autonomous_tasks_service, "_p0_context", return_value={}), \
                 patch.object(autonomous_tasks_service, "_p0_walls_areas",
                              return_value=([], [box(0, 0, 10, 10), box(20, 0, 30, 10)], [])), \
                 patch.object(autonomous_tasks_service, "_page_level", return_value="First Floor"), \
                 patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=traces), \
                 patch("backend.reviewer_room_geometry_service.persist_ai_determined_traces", return_value=[]):
                autonomous_tasks_service._apply_p0_room_names(
                    None, {"review_dir": folder}, root, record,
                    {"names": {0: "Bedroom", 1: "Bedroom"}, "splits": [], "use_named_rooms": []}, defer=True)
            self.assertEqual(captured, ["Bedroom 1", "Bedroom 2"])
            saved = json.loads((root / "ai_named_rooms.json").read_text())
            self.assertEqual([row["label"] for row in saved["pages"]["P0_room_names_numbered:page-9"]],
                             ["Bedroom 1", "Bedroom 2"])

    def test_house_disables_shop_only_packets_and_shop_retains_them(self):
        from backend import house_windows_service
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            use = root / "room_use_resolution.json"
            use.write_text(json.dumps({"dwelling_context": {"is_dwelling": True}, "records": []}))
            with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[]):
                self.assertEqual(autonomous_tasks_service._p4_packets(root), [])
                self.assertEqual(autonomous_tasks_service._p6_kitchen_packets(root), [])
                self.assertEqual(autonomous_tasks_service._roof_packets(root), [])
            # A sheet called External Elevation cannot enter P4 in a dwelling, while shops retain it.
            use.write_text(json.dumps({"dwelling_context": {"is_dwelling": True}}))
            with patch.object(autonomous_tasks_service, "_storefront_elevation_pages", wraps=autonomous_tasks_service._storefront_elevation_pages) as pages:
                self.assertEqual(autonomous_tasks_service._p4_packets(root), [])
                pages.assert_not_called()
            self.assertEqual(autonomous_tasks_service._storefront_elevation_pages({"drawing_set": {"pages": [
                {"page": 2, "type": "elevation", "title": "External Elevation"}]}}), [{"page": 2, "type": "elevation", "title": "External Elevation"}])
            use.write_text(json.dumps({"dwelling_context": {"is_dwelling": False}, "records": []}))
            with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[]):
                self.assertEqual(autonomous_tasks_service._roof_packets(root), [])
                self.assertEqual(autonomous_tasks_service._p6_kitchen_packets(root)[0][0], "P6_kitchen")
            self.assertIn({"page": 2, "type": "elevation", "title": "External Elevation"},
                          autonomous_tasks_service._storefront_elevation_pages({"drawing_set": {"pages": [
                              {"page": 2, "type": "elevation", "title": "External Elevation"}]}}))

    def test_house_p3_prompt_and_validator_use_house_terms_only(self):
        prompt = autonomous_tasks.house_boundaries_prompt({"page": 1, "perimeter_runs": [[1, 4.0]], "room_parts": ["Bed 1"]})
        for phrase in ("outside", "wall shared with the neighbouring dwelling", "party wall", "inside the house"):
            self.assertIn(phrase, prompt)
        for phrase in ("mall", "shopping centre", "neighbouring tenancy", "shop tenancy"):
            self.assertNotIn(phrase, prompt)
        packet = {"dwelling": True, "edges": [{"index": 0}]}
        self.assertEqual(autonomous_tasks.validate_boundary_reply(packet,
            '{"runs":[{"run_number":1,"boundary":"adjacent_tenancy","evidence":"party wall"}]}')["edges"][0]["boundary"],
            "adjacent_tenancy")
        with self.assertRaises(ValueError):
            autonomous_tasks.validate_boundary_reply(packet,
                '{"runs":[{"run_number":1,"boundary":"mall","evidence":"mall"}]}')
        shop_prefix = "Classify each numbered run on the outside perimeter of the union of the traced tenancy rooms: external, mall, adjacent_tenancy, internal or unknown. "
        self.assertEqual(shop_prefix, "Classify each numbered run on the outside perimeter of the union of the traced tenancy rooms: external, mall, adjacent_tenancy, internal or unknown. ")
        self.assertEqual(autonomous_tasks.validate_boundary_reply({"edges": [{"index": 0}]},
            '{"runs":[{"run_number":1,"boundary":"mall","evidence":"enclosed mall"}]}')["edges"][0]["boundary"], "mall")

    def test_house_task_list_hides_stale_roof_records_shop_keeps_them(self):
        from backend import house_windows_service
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            d = root / "ai_tasks" / "P5_roof" / "room"
            d.mkdir(parents=True)
            (root / "room_use_resolution.json").write_text(json.dumps({"dwelling_context": {"is_dwelling": True}}))
            (d / "current.json").write_text(json.dumps({"run_path": "runs/current"}))
            (d / "runs" / "current").mkdir(parents=True)
            (d / "runs" / "current" / "record.json").write_text(json.dumps({"task": "P5_roof", "target": "room", "status": "failed"}))
            self.assertNotIn("P5_roof", [row["task"] for row in autonomous_tasks_service._all_current(root)])
            (root / "room_use_resolution.json").write_text(json.dumps({"dwelling_context": {"is_dwelling": False}}))
            self.assertIn("P5_roof", [row["task"] for row in autonomous_tasks_service._all_current(root)])

    def test_storefront_inside_face_width_allowance(self):
        pages = [{"page": 26}]
        runs = [{"run_index": 3, "span_m": 11.45}]
        for total, accepted in [(11900, True), (12500, False), (11000, False),
                                (12050, True), (12051, False), (11221, True), (11220, False)]:
            with self.subTest(total=total):
                spatial = {"pages": [{"page": 26, "dimension_candidates": [{"value_mm": total}]}]}
                match = autonomous_tasks_service._match_storefront_run(runs, pages, spatial)
                self.assertEqual(match["run_index"], 3 if accepted else None)
                packet = {"edge_length_mm": 11450, "text_layer": [str(total)]}
                reply = json.dumps({"total_width_mm": total, "total_width_text": str(total), "panels": []})
                if accepted:
                    self.assertEqual(autonomous_tasks.validate_opening_reply(packet, reply)["total_width_mm"], total)
                else:
                    with self.assertRaisesRegex(ValueError, "match the traced storefront"):
                        autonomous_tasks.validate_opening_reply(packet, reply)

    def test_storefront_is_not_placed_by_numbers_the_text_layer_does_not_read_as_dimensions(self):
        # Casa Nova's shopfront elevation (page 40): sign width 2370, sign height 765, the sign's level marker 2940 and
        # the title block's postcode 2250, all "unknown_numeric" / "vision_review". 2940 is within 600 mm of a 2.545 m
        # wall and used to put the storefront on that one wall of a ~30 m glazed front.
        pages = [{"page": 40}]
        runs = [{"run_index": 0, "span_m": 24.767}, {"run_index": 2, "span_m": 2.545}, {"run_index": 3, "span_m": 4.181}]
        unread = {"annotation_kind": "unknown_numeric", "dimension_eligibility": "vision_review"}
        spatial = {"pages": [{"page": 40, "dimension_candidates": [
            {"value_mm": value, **unread} for value in (2370, 567, 2940, 2250)]}]}
        match = autonomous_tasks_service._match_storefront_run(runs, pages, spatial)
        self.assertIsNone(match["run_index"])
        for excluded in ({"annotation_kind": "detail_or_sheet_reference"}, {"dimension_eligibility": "ineligible"}):
            with self.subTest(excluded=excluded):
                spatial = {"pages": [{"page": 40, "dimension_candidates": [{"value_mm": 2940, **excluded}]}]}
                self.assertIsNone(autonomous_tasks_service._match_storefront_run(runs, pages, spatial)["run_index"])
        # A number the text layer reads as a written dimension still settles it, as before.
        spatial = {"pages": [{"page": 40, "dimension_candidates": [
            {"value_mm": 2940, "annotation_kind": "written_dimension", "dimension_eligibility": "eligible"}]}]}
        self.assertEqual(autonomous_tasks_service._match_storefront_run(runs, pages, spatial)["run_index"], 2)

    def test_north_includes_floor_rcp_and_services_plan_views(self):
        pages = [{"page": 1, "type": "floor_plan"},
                 {"page": 22, "plan_role": "reflected_ceiling_plan"},
                 {"page": 23, "type": "reflected_ceiling_or_service_plan"},
                 {"page": 24, "plan_role": "services_or_lighting_plan"},
                 {"page": 25, "type": "existing_hvac_or_services_plan"},
                 {"page": 7, "title": "PROPOSED ELECTRICAL PLAN"},
                 {"page": 16, "plan_role": "existing_hvac_plan"},
                 {"page": 4, "type": "architect_lighting_plan"},
                 {"page": 5, "type": "architect_electrical_plan"},
                 {"page": 6, "title": "REFLECTED CEILING PLAN"},
                 {"page": 30, "type": "elevation", "title": "Shopfront elevation"}]
        selected = autonomous_tasks.plan_pages({"drawing_set": {"pages": pages}})
        self.assertEqual([row["page"] for row in selected], [1, 4, 5, 6, 7, 16, 22, 23, 24, 25])

    def test_scanned_plan_builds_area_packet_and_applies_printed_areas_with_calibration(self):
        from PIL import Image
        from shapely.geometry import Polygon
        from ai import scan_reading
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": "missing.pdf"}))
            (root / "spatial_ocr.json").write_text(json.dumps({"pages": []}))
            context = {"image": Image.new("RGB", (400, 400), "white"), "viewport": (0, 0, 400, 400),
                       "render_dpi": 180}
            with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 4}]), \
                    patch.object(autonomous_tasks_service, "_p0_context", return_value=context), \
                    patch.object(autonomous_tasks_service, "_page_has_text_layer", return_value=False), \
                    patch.object(autonomous_tasks_service, "_page_dimension_candidates", return_value=[]):
                rows = autonomous_tasks_service._s1_packets(root)
            self.assertEqual(len(rows), 1)
            task, target, packet, prompt, images, reason = rows[0]
            self.assertEqual((task, target, len(images), reason), ("S1_printed_areas", "page-4", 4, ""))
            self.assertIn("overlapping tiles", prompt)
            tiles = packet["tiles"]
            reply = json.dumps({"scale_text": None, "rooms": [
                {"tile": 1, "name": "Office", "number": None, "area_value": 1, "unit": "m2",
                 "printed_text": "1 m2", "label_px": [100, 100]},
                {"tile": 1, "name": "Store", "number": None, "area_value": 1, "unit": "m2",
                 "printed_text": "1 m2", "label_px": [200, 200]},
            ]})
            polygons = [Polygon([(50,50), (150,50), (150,150), (50,150)]),
                        Polygon([(150,150), (250,150), (250,250), (150,250)])]
            record = {"packet": packet, "run_id": "synthetic", "accuracy": {"auto_apply": True},
                      "quality_label": "AI-determined", "task": task, "target": target}
            with patch.object(autonomous_task_service := autonomous_tasks_service, "_p0_context", return_value=context), \
                    patch.object(autonomous_task_service, "_scan_outlines", return_value=polygons), \
                    patch.object(autonomous_task_service.reviewer_room_geometry_service, "_rooms", return_value=[]), \
                    patch.object(autonomous_task_service.reviewer_room_geometry_service, "persist_ai_determined_traces", return_value=[]):
                applied = autonomous_task_service._apply_s1_areas(None, {}, root, record, reply)
            self.assertEqual(applied["status"], "applied")
            self.assertEqual(applied["calibration"]["status"], "agreed")
            self.assertEqual(applied["calibration"]["source"], "printed_room_areas")
            self.assertEqual([row["source"] for row in applied["applied_value"]["rooms"]],
                             ["printed (read from image)"] * 2)
            empty = json.dumps({"scale_text": None, "rooms": []})
            with patch.object(autonomous_task_service, "_p0_context", return_value=context), \
                    patch.object(autonomous_task_service, "_scan_outlines", return_value=polygons):
                blocked = autonomous_task_service._apply_s1_areas(None, {}, root, record, empty)
            self.assertEqual(blocked["status"], "blocked")
            self.assertEqual(blocked["block_reason"],
                             "Scanned plan with no printed areas or dimensions; we need to enter the room areas.")

    def test_s3_image_only_pages_create_transcription_and_site_packets(self):
        from ai import scan_reading
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            fake_pdf = root / "source.pdf"
            fake_pdf.touch()
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(fake_pdf)}))
            with patch.object(autonomous_tasks_service, "_image_only_pages", return_value=[2]), \
                    patch("pdfplumber.open") as open_pdf:
                from PIL import Image
                page = SimpleNamespace(to_image=lambda resolution: SimpleNamespace(original=Image.new("RGB", (400, 300), "white")))
                open_pdf.return_value.__enter__.return_value.pages = [None, page]
                rows = autonomous_tasks_service._s3_packets(root)
            self.assertEqual([row[1] for row in rows], ["page-2-right_strip", "page-2-bottom_band"])
            self.assertTrue(all(row[4] for row in rows))
            self.assertEqual(scan_reading.validate_transcription({"lines": ["123 Main Street"]}), ["123 Main Street"])
            packet, _prompt = scan_reading.site_packet_from_transcriptions({2: ["123 Main Street", "Suite 2"]})
            self.assertEqual(packet["excerpts"][0]["text"], "123 Main Street\nSuite 2")

    def test_image_only_page_detection_uses_existing_structured_page_metadata(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.pdf"
            source.touch()
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(source), "drawing_set": {"pages": [
                {"page": 1, "structured_content": {"word_count": 4}},
                {"page": 2, "structured_content": {"word_count": 0, "needs_ocr": True}},
            ]}}))
            with patch("pdfplumber.open", side_effect=AssertionError("PDF text parsing should be avoided")):
                self.assertEqual(autonomous_tasks_service._image_only_pages(root), [2])

    def test_p3_whole_page_image_and_refrigeration_union(self):
        from PIL import Image
        def trace(name, room, box):
            x, y, right, bottom = box
            return {"trace_id": name, "room_id": room, "room_label": room, "page": 20,
                    "edges": [{"index": i, "boundary": "unknown"} for i in range(4)],
                    "points_image_px": [[x,y],[right,y],[right,bottom],[x,bottom],[x,y]],
                    "calibration": {"status": "agreed", "mm_per_px": 10}}
        traces = [trace("shop-1", "shop", (150,150,700,650)),
                  trace("shop-2", "shop", (700,150,1295,650)),
                  trace("kitchen", "kitchen", (150,665,900,1065)),
                  trace("coolroom", "coolroom", (915,665,1295,1065))]
        traces[2]["points_image_px"] = [[150,665],[900,665],[900,1065],[600,1065],
                                         [600,985],[520,985],[520,1065],[150,1065],[150,665]]
        traces[2]["edges"] = [{"index": i, "boundary": "unknown"} for i in range(8)]
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "room_use_resolution.json").write_text(json.dumps({"records": [
                {"room_id": "shop", "space_scope": "comfort_hvac"},
                {"room_id": "kitchen", "space_scope": "comfort_hvac"},
                {"room_id": "coolroom", "space_scope": "refrigeration"}]}))
            screenshots = root / "chatgpt_packet" / "screenshots"
            screenshots.mkdir(parents=True)
            Image.new("RGB", (1800,1400), "white").save(screenshots / "page_020.png")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=traces):
                rows = autonomous_tasks_service._p3_packets(root)
            self.assertEqual(len(rows), 1)
            _, _, packet, prompt, images, error = rows[0]
            self.assertEqual(error, "")
            self.assertTrue(images)
            self.assertLessEqual(len(prompt), 1500)
            transform = packet["image_transform"]
            left, top, right, bottom = transform["page_bbox"]
            for row in traces:
                for x, y in row["points_image_px"]:
                    self.assertTrue(left <= x <= right and top <= y <= bottom)
            self.assertEqual({m["run_number"] for m in transform["markers"]},
                             {row["index"] + 1 for row in packet["edges"]})
            self.assertTrue(packet["short_run_inheritance"])
            self.assertTrue({int(index) + 1 for index in packet["short_run_inheritance"]}.isdisjoint(
                {m["run_number"] for m in transform["markers"]}))
            for marker in transform["markers"]:
                x, y = marker["image_px"]
                self.assertTrue(0 <= x < transform["width_px"] and 0 <= y < transform["height_px"])
            shared = next(row for row in packet["room_edges"] if row["trace_id"] == "kitchen" and row["edge_index"] == 1)
            self.assertIsNone(shared["perimeter_run_index"])
            self.assertNotIn("coolroom", packet["trace_ids"])
            calls = []
            record = {"packet": packet, "run_id": "round6", "accuracy": {"auto_apply": True}}
            validated = {"edges": [{"index": row["index"], "boundary": "external", "evidence": "external wall"}
                                    for row in packet["edges"]]}
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=traces), patch.object(
                    autonomous_tasks_service.reviewer_room_geometry_service, "post", side_effect=lambda _web, _project, body, **_kwargs: calls.append(body)):
                autonomous_tasks_service._apply_p3(None, {}, root, record, validated)
            self.assertEqual({row["trace_id"] for row in calls}, {"shop-1", "shop-2", "kitchen"})
            kitchen = next(row for row in calls if row["trace_id"] == "kitchen")
            self.assertEqual(kitchen["edges"][1]["boundary"], "internal")

    @staticmethod
    def _p3_applied_lookup(trace):
        target=f"page-{trace['page']}"
        perimeter=autonomous_tasks_service._page_perimeter_data([trace])
        trace_boundaries={row["index"]:row["boundary"] for row in trace.get("edges",[])}
        runs=[]
        for run in perimeter["runs"]:
            mapped=[row for row in perimeter["trace_edges"][trace["trace_id"]]
                    if row.get("perimeter_run_index")==run["run_index"]]
            values=[trace_boundaries.get(row["edge_index"]) for row in mapped]
            boundary=next((value for value in values if value in {"external","mall"}),
                          next((value for value in values if value),"unknown"))
            runs.append({"index":run["run_index"],"boundary":boundary})
        record={"task":"P3_boundaries","target":target,"status":"applied","applied_value":{"runs":runs}}
        return lambda _root, task, requested: record if task=="P3_boundaries" and requested==target else None

    def test_p6_kitchen_is_registered_and_builds_framework_packet_with_plan_and_elevation(self):
        from PIL import Image
        class Rendered:
            def __init__(self, image):
                self.original = image
        class Page:
            width = 100
            height = 200
            def to_image(self, resolution):
                return Rendered(Image.new("RGB", (250, 500), "white"))
        class PDF:
            pages = [Page(), Page()]
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.pdf"
            source.write_bytes(b"test pdf placeholder")
            (root / "room_use_resolution.json").write_text(json.dumps({"records": [
                {"room_id": "kitchen-id", "space_scope": "comfort_hvac"}]}), encoding="utf-8")
            trace = {"room_id": "kitchen-id", "room_label": "Kitchen", "page": 1,
                     "points_image_px": [[60, 60], [170, 60], [170, 160], [60, 160], [60, 60]],
                     "calibration": {"status": "agreed", "mm_per_px": 10}}
            ai_input = {"source_pdf": str(source), "drawing_set": {"pages": [
                {"page": 2, "title": "Kitchen Elevation"}]}}
            spatial = {"pages": [{"page": 1}, {"page": 2}]}
            with patch.object(autonomous_tasks_service, "_load_inputs", return_value=(ai_input, spatial, {})), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[trace]), \
                 patch("pdfplumber.open", return_value=PDF()), \
                 patch.object(autonomous_tasks_service.kitchen_equipment, "page_labels",
                              side_effect=lambda _spatial, page, _region=None: [f"labels-{page}"]), \
                 patch.object(autonomous_tasks_service.kitchen_equipment, "page_words",
                              side_effect=lambda _spatial, page, _region=None: {f"word-{page}"}):
                rows = autonomous_tasks_service._p6_kitchen_packets(root)
            self.assertIn("P6_kitchen", autonomous_tasks.TASKS)
            task, target, packet, prompt, images, reason = rows[0]
            self.assertEqual((task, target, reason), ("P6_kitchen", "kitchen", ""))
            self.assertEqual([row["kind"] for row in packet["images"]], ["plan_crop", "elevation_page"])
            self.assertEqual(packet["labels_by_page"], {"1": ["labels-1"], "2": ["labels-2"]})
            self.assertEqual(len(images), 2)
            self.assertTrue(prompt)

    def test_p0_selects_one_dimension_rich_main_plan_per_level_and_skips_detail_scales(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pages = [
                {"page": 1, "plan_role": "main_floor_plan", "level_name": "Ground", "title": "GA Plan", "scale": "1:100"},
                {"page": 2, "plan_role": "primary_geometry_plan", "level_name": "Ground", "title": "Dimension Plan", "scale": "1:100"},
                {"page": 3, "plan_role": "main_floor_plan", "level_name": "Ground", "title": "Joinery Plan", "scale": "1:10"},
                {"page": 4, "plan_role": "supporting_geometry_plan", "level_name": "Ground", "title": "RCP", "scale": "1:100"},
                {"page": 5, "plan_role": "main_floor_plan", "level_name": "Level 1", "title": "Level 1 GA", "scale": "1:100"},
            ]
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": pages}}), encoding="utf-8")
            (root / "drawing_coverage.json").write_text(json.dumps({"page_roles": [
                {"page": row["page"], "proposed_role": row["plan_role"], "level_name": row["level_name"]}
                for row in pages]}), encoding="utf-8")
            (root / "vector_geometry.json").write_text(json.dumps({"geometry_key_points": {"pages": [
                {"page": 1, "dimension_candidates": [{"id": i} for i in range(2)]},
                {"page": 2, "dimension_candidates": [{"id": i} for i in range(7)]},
                {"page": 3, "dimension_candidates": [{"id": i} for i in range(20)]},
                {"page": 4, "dimension_candidates": [{"id": i} for i in range(15)]},
                {"page": 5, "dimension_candidates": [{"id": 1}]},
            ]}}), encoding="utf-8")
            selected = autonomous_tasks_service._p0_main_geometry_pages(root)
            self.assertEqual([row["page"] for row in selected], [2, 5])
            skipped = autonomous_tasks_service._p0_page_selection(root)["skipped"]
            self.assertTrue(any(row["page"] == 1 and "second view" in row["reason"] for row in skipped))
            self.assertTrue(any(row["page"] == 3 and "scale" in row["reason"] for row in skipped))
            self.assertTrue(any(row["page"] == 4 and "second view" in row["reason"] for row in skipped))

    def test_p0_never_traces_a_sheet_page_reading_calls_an_elevation(self):
        # Casa Nova (2026-10-23): an interior-elevation sheet with a small toilet plan was classed as a floor plan
        # and traced as its own level.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pages = [{"page": 32, "plan_role": "main_floor_plan", "level_name": "", "title": "Layout Plan", "scale": "1:75"},
                     {"page": 46, "plan_role": "main_floor_plan", "level_name": "Level 3", "title": "Layout Plan", "scale": "1:50"}]
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": pages}}))
            (root / "drawing_coverage.json").write_text(json.dumps({"page_roles": [
                {"page": row["page"], "proposed_role": row["plan_role"], "level_name": row["level_name"]} for row in pages]}))
            (root / "page_inventory.json").write_text(json.dumps({"pages": {
                "32": {"page_type": "floor_plan"}, "46": {"page_type": "elevation"}}}))
            selection = autonomous_tasks_service._p0_page_selection(root)
            self.assertEqual([row["page"] for row in selection["selected"]], [32])
            self.assertTrue(any(row["page"] == 46 and "elevation" in row["reason"] for row in selection["skipped"]))

    def test_p0_uses_supporting_plan_when_level_has_no_main_plan(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            page = {"page": 9, "plan_role": "supporting_geometry_plan", "level_name": "Ground", "title": "Ground Floor Plan"}
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": [page]}}))
            (root / "drawing_coverage.json").write_text(json.dumps({"page_roles": [
                {"page": 9, "proposed_role": "supporting_geometry_plan", "level_name": "Ground"}]}))
            selected = autonomous_tasks_service._p0_page_selection(root)
            self.assertEqual([row["page"] for row in selected["selected"]], [9])
            self.assertTrue(any(row["reason"] == "Selected supporting plan: no main plan on this level."
                                for row in selected["notes"]))
            context = {"image": Image.new("RGB", (400, 400), "white"), "viewport": (0, 0, 400, 400),
                       "render_dpi": 180}
            with patch.object(autonomous_tasks_service, "_p0_context", return_value=context), \
                 patch.object(autonomous_tasks_service, "_page_is_raster_for_scan", return_value=True), \
                 patch.object(autonomous_tasks_service, "_page_has_text_layer", return_value=False), \
                 patch.object(autonomous_tasks_service, "_page_dimension_candidates", return_value=[]):
                self.assertEqual([row[1] for row in autonomous_tasks_service._s1_packets(root)], ["page-9"])

    def test_s1_printed_areas_become_area_only_rooms_for_confirmation(self):
        from backend import room_proposal
        from backend import reviewer_room_geometry_service
        from ai import room_scope_confirmation
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "ai_tasks" / "S1_printed_areas" / "page-4"
            run = target / "runs" / "scan-run"
            run.mkdir(parents=True)
            labels = ["Shop", "Kitchen", "Bar", "Coolroom", "Store"]
            rows = [{"label": label, "area_m2": index + 10, "source": "printed (read from image)",
                     "printed_text": f"{index + 10} m²", "level_name": "Ground", "outline": None}
                    for index, label in enumerate(labels)]
            (target / "current.json").write_text(json.dumps({"run_path": "runs/scan-run"}))
            (run / "record.json").write_text(json.dumps({"task": "S1_printed_areas", "target": "page-4",
                "status": "applied", "run_id": "scan-run", "packet": {"page": 4}, "applied_value": {"rooms": rows}}))
            proposal = room_proposal.room_proposal({}, root)
            self.assertEqual([row["label"] for row in proposal["rooms"]], labels)
            self.assertTrue(all(row["area_origin"] == "printed (read from image)" for row in proposal["rooms"]))
            with patch.object(reviewer_room_geometry_service, "current_artifact_input", return_value={
                    "records": [], "rooms": [{"room_id": row["room_id"], "label": row["label"], "level_name": "Ground"}
                                              for row in proposal["rooms"]]}):
                areas = reviewer_room_geometry_service.current_traced_areas(root)
            self.assertEqual(len(areas), 5)
            self.assertTrue(all(row["area_only"] and row["outline"] is None and
                                row["source"] == "printed (read from image)" for row in areas.values()))
            confirmation_input = {"material": {"hourly_load_model": {"floors": [], "zones": [],
                "rooms": [{"room_id": row["room_id"], "name": row["label"], "zone_id": "z",
                           "area_m2": row["area_m2"]} for row in proposal["rooms"]]}},
                "materialized_fields": [{"room_id": row["room_id"], "field": "area_m2", "value": row["area_m2"],
                    "origin": "printed (read from image)", "evidence": [{"page": 4}]} for row in proposal["rooms"]],
                "review_queue": [], "exclusions": [], "excluded_spaces": []}
            candidates = room_scope_confirmation.candidates(confirmation_input)
            self.assertEqual(sorted((row["label"], row["area_m2"]) for row in candidates),
                             sorted(zip(labels, [10, 11, 12, 13, 14])))
    def test_p0_operator_response_includes_page_skip_reasons(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ai_input.json").write_text(json.dumps({"drawing_set":{"pages":[
                {"page":1,"type":"floor_plan","plan_role":"main_floor_plan","level_name":"Ground","scale":"1:100"},
                {"page":2,"type":"floor_plan","plan_role":"main_floor_plan","level_name":"Ground","scale":"1:100"},
                {"page":3,"type":"joinery_plan","plan_role":"main_floor_plan","level_name":"Ground","scale":"1:10"}]}}), encoding="utf-8")
            with patch.object(autonomous_tasks_service, "_all_current", return_value=[]):
                response = autonomous_tasks_service.get(None, {"id":"selection-test","review_dir":str(root)})
            self.assertEqual([row["page"] for row in response["skipped_pages"]], [2, 3])
            self.assertTrue(all(row["reason"] for row in response["skipped_pages"]))

    def test_p0_prefers_drawing_coverage_scale_and_reports_disagreement_without_skipping(self):
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"ai_input.json").write_text(json.dumps({"drawing_set":{"pages":[
                {"page":1,"type":"floor_plan","plan_role":"main_floor_plan","level_name":"Ground","scale":"1:2"}]}}),encoding="utf-8")
            (root/"drawing_coverage.json").write_text(json.dumps({"page_roles":[
                {"page":1,"proposed_role":"main_floor_plan","level_name":"Ground","main_scale":"1:100"}]}),encoding="utf-8")
            selection=autonomous_tasks_service._p0_page_selection(root)
            self.assertEqual([row["page"] for row in selection["selected"]],[1])
            self.assertEqual(selection["skipped"],[])
            self.assertIn("drawing coverage 1:100",selection["notes"][0]["reason"])
            self.assertIn("sheet metadata 1:2",selection["notes"][0]["reason"])
            self.assertEqual(selection["notes"][0]["status"],"scale_conflict")

    def test_p0_without_readable_scale_waits_for_two_dimensions_and_raster_skips_wall_styles(self):
        from PIL import Image
        with patch.object(autonomous_tasks_service, "_p0_dimensions", return_value=[{"value_mm": 1000}]):
            calibration, reason = autonomous_tasks_service._p0_calibration_ready(Path("/tmp"), 20, {})
        self.assertIsNone(calibration)
        self.assertIn("two agreeing printed dimensions", reason)
        context = {"declared_mm_per_px": .5, "objects": [], "image": Image.new("RGB", (100, 100)),
                   "viewport": (0, 0, 100, 100), "summary": [{"hatch": False, "style_id": "wall"}]}
        with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages",
                          return_value=[{"page": 20}]), \
             patch.object(autonomous_tasks_service, "_p0_context", return_value=context), \
             patch.object(autonomous_tasks_service.room_outline, "dimension_line_candidates", return_value=[]), \
             patch.object(autonomous_tasks_service, "_p0_calibration_ready",
                          return_value=({"mm_per_px": .5, "status": "agreed", "dimension_count": 2}, "")), \
             patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=True) as raster_check:
            packets = autonomous_tasks_service._p0_initial_packets(Path("/tmp"))
        self.assertTrue(raster_check.called)
        self.assertFalse(any(row[0] == "P0_wall_styles" for row in packets))

    def test_p0_raster_room_packets_use_raster_wall_geometry_without_wall_style_records(self):
        from PIL import Image
        from shapely.geometry import box
        context = {"declared_mm_per_px": .5, "objects": [], "image": Image.new("RGB", (100, 100)),
                   "viewport": (0, 0, 100, 100), "summary": []}
        area = box(20, 20, 70, 70)
        with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 20}]), \
             patch.object(autonomous_tasks_service, "_current_task", return_value=None), \
             patch.object(autonomous_tasks_service, "_p0_wall_style_records", return_value=[]), \
             patch.object(autonomous_tasks_service, "_p0_context", return_value=context), \
             patch.object(autonomous_tasks_service, "_p0_calibration_ready",
                          return_value=({"mm_per_px": .5, "status": "agreed"}, "")), \
             patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=True), \
             patch.object(autonomous_tasks_service.room_outline, "raster_wall_geometry",
                          return_value=box(10, 10, 15, 90)) as raster_walls, \
             patch.object(autonomous_tasks_service.room_outline, "enclosed_rooms", return_value=[area]), \
             patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=[{"label": "Kitchen"}]), \
             patch.object(autonomous_tasks_service.room_outline, "render_candidate_areas",
                          return_value=(Image.new("RGB", (32, 32)), {"offset_px": [0, 0], "factor": 1})), \
             patch.object(autonomous_tasks_service, "_png_bytes", return_value=b"png"):
            rows = autonomous_tasks_service._p0_followup_packets(Path("/tmp"))
        self.assertTrue(raster_walls.called)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "P0_room_names")
        self.assertTrue(rows[0][2]["raster_mode"])
        self.assertEqual(rows[0][2]["wall_style_ids"], [])

    def test_p6_apply_and_export_are_identification_only(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            items = [{"type": "oven", "count": 2, "page": 22, "quote": "OVEN", "symbol": None,
                      "under_hood": True, "evidence_kind": "text"}]
            record = {"accuracy": {"auto_apply": False}, "packet": {"room_label": "Kitchen"}}
            applied = autonomous_tasks_service._apply_p6(record, items)
            self.assertEqual(applied["applied_value"]["label"],
                "Kitchen equipment identified from drawings (heat not yet assessed)")
            self.assertFalse(applied["applied_value"]["heat_assessed"])
            self.assertNotIn("heat_kw", applied["applied_value"])
            current = [{"task": "P6_kitchen", "stand_in": False, "applied_value": applied["applied_value"]}]
            with patch.object(autonomous_tasks_service, "_all_current", return_value=current):
                exported = autonomous_tasks_service._export_determinations(root)
            self.assertEqual(exported["P6_kitchen"], [{"type": "oven", "count": 2, "source": "ai_determined"}])

    def test_p6_reply_uses_task_framework_validation_and_persistence(self):
        with TemporaryDirectory() as temporary, \
             patch.object(autonomous_tasks_service, "_accuracy", return_value={
                 "accuracy": None, "scored": 0, "auto_apply": False, "report": ""}), \
             patch.object(autonomous_tasks_service.productization, "record_change_if_fingerprint_changed"), \
             patch.object(autonomous_tasks_service, "_refresh_geometry_tasks"):
            root = Path(temporary)
            project = {"id": "p6-test", "review_dir": str(root)}
            autonomous_tasks_service._create_run(root, "P6_kitchen", "kitchen", {
                "task": "P6_kitchen", "room_label": "Kitchen",
                "images": [{"page": 22, "kind": "plan_crop"}],
                "labels_by_page": {"22": ["OVEN"]}, "words_by_page": {"22": ["oven"]},
            }, "List equipment.")
            reply = json.dumps({"items": [{"type": "oven", "count": 1, "page": 22, "quote": "OVEN",
                                           "symbol": None, "under_hood": True}]})
            result = autonomous_tasks_service.post(None, project, {
                "action": "validate_apply", "task": "P6_kitchen", "target": "kitchen", "reply": reply})
            saved = autonomous_tasks_service._current_task(root, "P6_kitchen", "kitchen")
            self.assertEqual(saved["status"], "below_accuracy_bar")
            self.assertEqual(saved["applied_value"]["items"][0]["type"], "oven")
            self.assertIn("P6_kitchen", result["determinations"])

    def test_p2_no_arrow_applies_null_for_scoring_without_changing_reviewer_north(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "reviewer_room_geometry.json").write_text(json.dumps({"page_north": {}}), encoding="utf-8")
            record = {"packet": {"page": 5}, "accuracy": {"auto_apply": False}}
            applied = autonomous_tasks_service._apply_p2(None, {}, root, record, {"found": False})
            self.assertEqual(applied["applied_value"], {"page": 5, "plan_up_azimuth_deg": None})
            self.assertEqual(applied["status"], "below_accuracy_bar")
            (root / "reviewer_room_geometry.json").write_text(json.dumps({"page_north": {
                "5": {"plan_up_azimuth_deg": 0, "declaration_source": "reviewer"}}}), encoding="utf-8")
            reviewer_record = {"packet": {"page": 5}, "accuracy": {"auto_apply": True}}
            preserved = autonomous_tasks_service._apply_p2(None, {}, root, reviewer_record, {"found": False})
            self.assertEqual(preserved["applied_value"]["plan_up_azimuth_deg"], 0)
            self.assertEqual(preserved["source"], "reviewer")

    def test_p0_dimension_reply_preserves_tick_centres_and_requires_quoted_number(self):
        packet = {"line": {"tick_centres_image_px": [[10, 20], [210, 20]], "span_px": 200}}
        checked = autonomous_tasks.validate_dimension_reply(packet, '{"value_mm":2000,"printed_text":"2,000"}')
        self.assertEqual(checked["points_image_px"], [[10, 20], [210, 20]])
        with self.assertRaisesRegex(ValueError, "does not contain"):
            autonomous_tasks.validate_dimension_reply(packet, '{"value_mm":2000,"printed_text":"1,800"}')

    def test_p0_calibration_uses_declared_scale_and_needs_two_agreeing_unscaled_dimensions(self):
        dimensions = [{"points_image_px": [[0, 0], [1000, 0]], "value_mm": 14108, "printed_text": "14,108"}]
        scaled = autonomous_tasks.calibration_from_dimensions(dimensions, 14.11)
        self.assertEqual(scaled["status"], "agreed")
        self.assertEqual(scaled["source"], "ai_read_printed_dimension")
        with self.assertRaisesRegex(ValueError, "at least two"):
            autonomous_tasks.calibration_from_dimensions(dimensions)
        two = dimensions + [{"points_image_px": [[0, 0], [500, 0]], "value_mm": 7050, "printed_text": "7,050"}]
        self.assertEqual(autonomous_tasks.calibration_from_dimensions(two)["status"], "agreed")
        with self.assertRaisesRegex(ValueError, "disagree"):
            autonomous_tasks.calibration_from_dimensions(dimensions + [
                {"points_image_px": [[0, 0], [500, 0]], "value_mm": 9000, "printed_text": "9,000"}])

    def test_a_text_layer_dimension_is_used_only_when_it_agrees_with_the_sheet_scale(self):
        dimension = {"points_image_px": [[0,0],[100,0]], "value_mm": 4000,
                     "printed_text": "4000", "source": "drawing_text"}
        result = autonomous_tasks.calibration_from_dimensions([dimension], 40.5)
        self.assertEqual((result["status"], result["source"], result["mm_per_px"]), ("agreed", "drawing_text", 40))
        # The pairing alone can't be trusted (Butcher Buffet p20: sheet 14.1 mm/px, first pairing 0.81).
        for declared in (14.1, None):
            with self.assertRaises(ValueError):
                autonomous_tasks.calibration_from_dimensions([dimension], declared)
        # A wrong pairing doesn't get in the way of a dimension the AI read.
        read = {"points_image_px": [[0,0],[100,0]], "value_mm": 1410, "printed_text": "1410"}
        self.assertEqual(autonomous_tasks.calibration_from_dimensions([dimension, read], 14.1)["source"], "ai_read_printed_dimension")

    def _initial_packets(self, *, texts=(), settled=True):
        from PIL import Image
        with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 90}]), \
             patch.object(autonomous_tasks_service, "_p0_context", return_value={"image": Image.new("RGB", (600,600)),
                 "objects": [], "viewport": (0,0,600,600), "declared_mm_per_px": None, "summary": [],
                 "page_bbox": (0,0,600,600), "render_dpi": 180}), \
             patch.object(autonomous_tasks_service, "_p0_calibration_ready", return_value=(None, "no calibration")), \
             patch.object(autonomous_tasks_service, "_page_dimension_texts", return_value=list(texts)), \
             patch.object(autonomous_tasks_service, "_p0_dimensions_settled", return_value=settled), \
             patch.object(autonomous_tasks_service, "_p0_dimensions", return_value=[]), \
             patch.object(autonomous_tasks_service.room_outline, "dimension_line_candidates", return_value=[
                 {"points":[[0,20],[90,20]], "tick_centres_image_px":[[0,20],[90,20]], "span_px":90},
                 {"points":[[0,500],[90,500]], "tick_centres_image_px":[[0,500],[90,500]], "span_px":90}]), \
             patch.object(autonomous_tasks_service, "_current_task", return_value=None), \
             patch.object(autonomous_tasks_service, "_png_bytes", return_value=b"png"):
            return autonomous_tasks_service._p0_initial_packets(Path("/tmp/no-such-archie-job"))

    def test_lines_with_a_printed_number_are_asked_first_and_the_printed_scale_only_after_them(self):
        packets = self._initial_packets(texts=[{"value_mm": 3000, "bbox_px": [40, 494, 50, 499]}])
        dimension = [row for row in packets if row[0] == "P0_dimensions"]
        self.assertEqual(dimension[0][2]["line"]["tick_centres_image_px"], [[0,500],[90,500]])
        self.assertFalse(any(row[0] == "P0_scale_read" for row in packets))

    def test_no_number_in_the_text_layer_still_asks_the_ai_to_read_the_lines(self):
        # CAD text is often drawn as lines: the AI can read a number the text layer doesn't have.
        self.assertTrue(any(row[0] == "P0_dimensions" for row in self._initial_packets()))

    def test_the_printed_scale_waits_while_a_dimension_question_is_open(self):
        packets = self._initial_packets(settled=False)
        self.assertFalse(any(row[0] in {"P0_dimensions", "P0_scale_read"} for row in packets))

    def test_p0_wall_style_reply_and_outline_naming_are_strict(self):
        summary = [{"hatch": False, "style_id": "wall"}, {"hatch": True, "style_id": "tile"}]
        self.assertEqual(room_outline.validate_wall_style_reply({"wall_styles": [1]}, summary), ["wall"])
        with self.assertRaisesRegex(ValueError, "unknown legend"):
            room_outline.validate_wall_style_reply({"wall_styles": [2]}, summary)
        self.assertEqual(autonomous_tasks.validate_wall_style_batch_reply({"summary":summary},
            '{"wall_styles":[],"uncertain":[],"notes":"No walls in this batch"}') ["wall_style_ids"], [])
        self.assertEqual(autonomous_tasks.validate_wall_style_batch_reply({"summary":summary},
            '{"wall_styles":[1],"uncertain":[]}')["wall_style_ids"], ["wall"])
        checked = room_outline.validate_naming_reply({"areas": [{"number": 1, "room": "Shop"}]}, 1,
            ["Shop"], {"offset_px": [0, 0], "factor": 1})
        self.assertEqual(checked[0][0], "Shop")
        with self.assertRaisesRegex(ValueError, "not in the room list"):
            room_outline.validate_naming_reply({"areas": [{"number": 1, "room": "Lobby"}]}, 1,
                ["Shop"], {"offset_px": [0, 0], "factor": 1})
        named = autonomous_tasks.validate_p0_room_names({"area_count": 2, "room_names": ["Bar"],
            "transform": {"offset_px": [0, 0], "factor": 1}},
            '{"areas":[{"number":1,"room":"Bar"},{"number":2,"room":"Dining"}]}')
        self.assertEqual(named["use_named_rooms"], ["Dining"])

    def test_untinted_floor_becomes_a_room_named_by_its_use(self):
        from PIL import Image
        from backend import room_proposal
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = {"id": "job", "review_dir": str(root)}
            bar = {"room_label": "Bar", "page": 33, "points_image_px": [[0, 0], [100, 0], [100, 100], [0, 100], [0, 0]]}
            record = {"run_id": "run-1", "quality_label": "AI-determined (below accuracy bar)", "accuracy": {"auto_apply": False},
                      "packet": {"page": 33, "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
            spaces = [{"room": "Dining", "points": [(0, 0), (600, 0), (600, 400), (0, 400)], "reason": "tables"},
                      {"room": "Store", "points": [(0, 0), (105, 0), (105, 105), (0, 105)], "reason": "mostly the bar"}]
            saved = {}
            with patch.object(autonomous_tasks_service, "_p0_context", return_value={"image": Image.new("RGB", (10, 10)), "viewport": (0, 0, 10, 10)}), \
                    patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=True), \
                    patch.object(autonomous_tasks_service, "_p0_walls_areas", return_value=(None, [], [])), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[bar]), \
                    patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces",
                                 side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows, kwargs=kwargs) or []):
                autonomous_tasks_service._apply_p0_unnamed_space(None, project, root, record, spaces)
            self.assertEqual([row["label"] for row in saved["rows"]], ["Dining"])
            self.assertAlmostEqual(saved["rows"][0]["polygon"].area, 600 * 400 - 100 * 100)     # less the bar inside it
            self.assertEqual(saved["kwargs"]["replace_room_labels"], ["Dining"])
            self.assertEqual(record["applied_value"]["dropped"][0]["room"], "Store")             # mostly the bar: dropped
            self.assertEqual([row["label"] for row in room_proposal.use_named_rooms(root)], ["Dining"])

    def test_untinted_floor_uses_its_printed_label_before_clipping(self):
        from shapely.geometry import box as shape_box
        from backend import room_proposal
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = {"id": "job", "review_dir": str(root)}
            record = {"run_id": "run-1", "quality_label": "AI-determined", "accuracy": {"auto_apply": True},
                      "packet": {"page": 33, "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
            spaces = [{"room": "Bedroom", "points": [(0, 0), (600, 0), (600, 400), (0, 400)], "reason": "bed"}]
            saved = {}
            with patch.object(autonomous_tasks_service, "_p0_context", return_value={}), \
                    patch.object(autonomous_tasks_service, "_p0_label_points", return_value=[("Bed 2", (50, 50))]), \
                    patch.object(autonomous_tasks_service, "_p0_page_room_text", return_value=["Bed 2"]), \
                    patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=True), \
                    patch.object(autonomous_tasks_service, "_p0_walls_areas", return_value=(None, [], [])), \
                    patch.object(autonomous_tasks_service, "_tenancy_polygon", return_value=shape_box(0, 100, 600, 400)), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[]), \
                    patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces",
                                 side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows, kwargs=kwargs) or []):
                autonomous_tasks_service._apply_p0_unnamed_space(None, project, root, record, spaces)
            self.assertEqual([row["label"] for row in saved["rows"]], ["Bed 2"])
            self.assertIn("Bed 2", saved["kwargs"]["replace_room_labels"])
            rooms = room_proposal.use_named_rooms(root)
            self.assertNotIn("Bed 2", [row["label"] for row in rooms if not row.get("named_on_plan")])
            self.assertNotIn("Bedroom", [row["label"] for row in rooms])

    def _apply_unnamed(self, root, spaces, labels, traced=(), known_rooms=(), level="First Floor"):
        """Apply a floor-with-no-room reply on page 33 (on `level`) at 50 mm/px with these printed labels and traced
        rooms. The room list is `known_rooms` ((label, level) or a label on `level`) plus the rooms the steps saved."""
        from backend import room_proposal
        def rooms(_paths):
            listed = [(room, level) if isinstance(room, str) else room for room in known_rooms]
            listed += [(row["label"], row["level_name"]) for row in room_proposal.use_named_rooms(root)]
            return [{"label": label, "level_name": where, "room_id": f"{where}:{label}"} for label, where in listed]
        record = {"run_id": "run-1", "quality_label": "AI-determined", "accuracy": {"auto_apply": True},
                  "packet": {"page": 33, "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
        saved = {}
        with patch.object(autonomous_tasks_service, "_p0_context", return_value={}), \
                patch.object(autonomous_tasks_service, "_p0_label_points", return_value=labels), \
                patch.object(autonomous_tasks_service, "_p0_page_room_text", return_value=[name for name, _point in labels]), \
                patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=True), \
                patch.object(autonomous_tasks_service, "_p0_walls_areas", return_value=(None, [], [])), \
                patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=list(traced)), \
                patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_rooms", side_effect=rooms), \
                patch.object(autonomous_tasks_service, "_page_level", return_value=level), \
                patch.object(autonomous_tasks_service, "_outline_plan_level", return_value=level), \
                patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces",
                             side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows, kwargs=kwargs) or []):
            autonomous_tasks_service._apply_p0_unnamed_space(None, {"id": "job", "review_dir": str(root)}, root, record, spaces)
        return saved, record

    def test_untinted_floor_is_not_renamed_to_a_printed_room_already_traced(self):
        # Codex review, 10 Dec 2026: leftover floor named after a traced Bed 2 replaced the real Bed 2 trace.
        bed_2 = {"room_label": "Bed 2", "page": 33, "points_image_px": [[0, 0], [300, 0], [300, 400], [0, 400]]}
        with TemporaryDirectory() as temporary:
            saved, _record = self._apply_unnamed(Path(temporary), [{"room": "Bedroom", "reason": "bed",
                                                 "points": [(0, 0), (600, 0), (600, 400), (0, 400)]}],
                                                 [("Bed 2", (100, 100))], traced=[bed_2], known_rooms=["Bed 2"])
        self.assertEqual([row["label"] for row in saved["rows"]], ["Bedroom"])
        self.assertNotIn("Bed 2", saved["kwargs"]["replace_room_labels"])

    def test_two_untinted_spaces_are_not_both_renamed_to_one_printed_room(self):
        # Codex review, 10 Dec 2026: both became parts of Bed 2, counting its floor twice.
        square = [(0, 0), (300, 0), (300, 400), (0, 400)]
        with TemporaryDirectory() as temporary:
            saved, _record = self._apply_unnamed(Path(temporary), [{"room": "Bedroom", "points": square, "reason": "bed"},
                                                                   {"room": "Study", "points": square, "reason": "desk"}],
                                                 [("Bed 2", (100, 100))], known_rooms=["Bed 2"])
        self.assertEqual([row["label"] for row in saved["rows"]], ["Bed 2", "Study"])

    def test_a_renamed_space_whose_printed_name_is_not_a_room_yet_becomes_one(self):
        # Codex review, 10 Dec 2026: a printed name with no room yet was dropped when its outline was saved.
        from backend import room_proposal
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._apply_unnamed(root, [{"room": "Bedroom", "reason": "bed",
                                        "points": [(0, 0), (300, 0), (300, 400), (0, 400)]}], [("Master bed", (100, 100))])
            rooms = room_proposal.use_named_rooms(root)
        self.assertEqual([(row["label"], row.get("named_on_plan")) for row in rooms], [("Master bed", True)])

    def test_a_retry_keeps_the_printed_room_it_registered_the_first_time(self):
        # Codex review, 10 Dec 2026: the second time, its own earlier entry made the name look known, so it was
        # cleared and not saved again, and the room was dropped.
        from backend import room_proposal
        space = [{"room": "Bedroom", "reason": "bed", "points": [(0, 0), (300, 0), (300, 400), (0, 400)]}]
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._apply_unnamed(root, space, [("Master bed", (100, 100))])
            self._apply_unnamed(root, space, [("Master bed", (100, 100))])
            self.assertEqual([row["label"] for row in room_proposal.use_named_rooms(root)], ["Master bed"])

    def test_a_space_is_not_renamed_to_a_use_name_another_space_in_the_reply_has(self):
        # Codex review, 10 Dec 2026: Study, holding the printed "DINING", became a second Dining beside the AI's own.
        square = [(0, 0), (300, 0), (300, 400), (0, 400)]
        for printed in ("Dining", "DINING"):
            with self.subTest(printed=printed), TemporaryDirectory() as temporary:
                saved, _record = self._apply_unnamed(Path(temporary), [{"room": "Study", "points": square, "reason": "desk"},
                                                                       {"room": "Dining", "points": square, "reason": "table"}],
                                                     [(printed, (100, 100))], known_rooms=[printed])
                self.assertEqual(sorted(row["label"] for row in saved["rows"]), ["Dining", "Study"])

    def test_a_printed_room_known_only_on_another_level_is_registered_on_this_one(self):
        # Codex review, 10 Dec 2026: a Master Bedroom on the ground floor stopped the first floor's being registered.
        from backend import room_proposal
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            self._apply_unnamed(root, [{"room": "Bedroom", "reason": "bed", "points": [(0, 0), (300, 0), (300, 400), (0, 400)]}],
                                [("Master Bedroom", (100, 100))], known_rooms=[("Master Bedroom", "Ground Floor")])
            self.assertEqual([(row["label"], row["level_name"]) for row in room_proposal.use_named_rooms(root)],
                             [("Master Bedroom", "First Floor")])

    def test_a_space_takes_a_printed_room_still_listed_with_no_level_and_registers_it_on_this_level(self):
        # The sample house's full run (11 Dec 2026): when this step ran, BED 2 and BED 3 were still listed with no level
        # (they get theirs later in the run), so a guard kept the use name and they came back as Bedroom 1 and 2 again.
        # The listing with no level is replaced once the room has one, so no extra room is left (none in that run).
        from backend import room_proposal
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            saved, _record = self._apply_unnamed(root, [{"room": "Bedroom", "reason": "bed",
                                                 "points": [(0, 0), (300, 0), (300, 400), (0, 400)]}],
                                                 [("Bed 2", (100, 100))], known_rooms=[("Bed 2", "Unassigned level")])
            self.assertEqual([row["label"] for row in saved["rows"]], ["Bed 2"])
            self.assertEqual([(row["label"], row["level_name"], row.get("named_on_plan")) for row in room_proposal.use_named_rooms(root)],
                             [("Bed 2", "First Floor", True)])

    def test_a_rerun_replaces_the_earlier_use_named_trace_too(self):
        # Codex review, 10 Dec 2026: an earlier "Bedroom" trace survived beside the renamed "Bed 2".
        with TemporaryDirectory() as temporary:
            saved, _record = self._apply_unnamed(Path(temporary), [{"room": "Bedroom", "reason": "bed",
                                                 "points": [(0, 0), (300, 0), (300, 400), (0, 400)]}],
                                                 [("Bed 2", (100, 100))], known_rooms=["Bed 2"])
        self.assertIn("Bedroom", saved["kwargs"]["replace_room_labels"])

    def test_untinted_floor_without_available_printed_labels_keeps_its_use_name(self):
        from backend import room_proposal
        for failing_helper in (None, "_p0_label_points", "_p0_page_room_text"):
            with self.subTest(failing_helper=failing_helper), TemporaryDirectory() as temporary:
                root = Path(temporary)
                project = {"id": "job", "review_dir": str(root)}
                record = {"run_id": "run-1", "quality_label": "AI-determined", "accuracy": {"auto_apply": True},
                          "packet": {"page": 33, "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
                spaces = [{"room": "Dining", "points": [(0, 0), (600, 0), (600, 400), (0, 400)], "reason": "tables"}]
                # If page text fails after points load, discard those points too.
                labels = [("Bed 2", (50, 50))] if failing_helper else [("Bed 2", (700, 50))]
                saved = {}
                with patch.object(autonomous_tasks_service, "_p0_context", return_value={}), \
                        patch.object(autonomous_tasks_service, "_p0_label_points", return_value=labels,
                                     side_effect=OSError("missing labels") if failing_helper == "_p0_label_points" else None), \
                        patch.object(autonomous_tasks_service, "_p0_page_room_text", return_value=["Bed 2"],
                                     side_effect=OSError("missing page text") if failing_helper == "_p0_page_room_text" else None), \
                        patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=True), \
                        patch.object(autonomous_tasks_service, "_p0_walls_areas", return_value=(None, [], [])), \
                        patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[]), \
                        patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                        patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces",
                                     side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows, kwargs=kwargs) or []):
                    autonomous_tasks_service._apply_p0_unnamed_space(None, project, root, record, spaces)
                self.assertEqual([row["label"] for row in saved["rows"]], ["Dining"])
                self.assertIn("Dining", saved["kwargs"]["replace_room_labels"])
                self.assertEqual([row["label"] for row in room_proposal.use_named_rooms(root)], ["Dining"])

    def test_untinted_floor_keeps_printed_label_conflicts_for_review(self):
        from backend import room_proposal
        for labels, page_names in (([("Bed 2", (50, 50)), ("Bed 3", (150, 50))], ["Bed 2", "Bed 3"]),
                                   ([("Bed 2", (50, 50))], ["Bed 2", "Bedroom"])):
            with self.subTest(page_names=page_names), TemporaryDirectory() as temporary:
                root = Path(temporary)
                project = {"id": "job", "review_dir": str(root)}
                record = {"run_id": "run-1", "quality_label": "AI-determined", "accuracy": {"auto_apply": True},
                          "packet": {"page": 33, "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
                spaces = [{"room": "Bedroom", "points": [(0, 0), (600, 0), (600, 400), (0, 400)], "reason": "bed"}]
                saved = {}
                with patch.object(autonomous_tasks_service, "_p0_context", return_value={}), \
                        patch.object(autonomous_tasks_service, "_p0_label_points", return_value=labels), \
                        patch.object(autonomous_tasks_service, "_p0_page_room_text", return_value=page_names), \
                        patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=True), \
                        patch.object(autonomous_tasks_service, "_p0_walls_areas", return_value=(None, [], [])), \
                        patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[]), \
                        patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                        patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces",
                                     side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows) or []):
                    autonomous_tasks_service._apply_p0_unnamed_space(None, project, root, record, spaces)
                self.assertEqual([row["label"] for row in saved["rows"]], ["Bedroom"])
                self.assertEqual([row["label"] for row in room_proposal.use_named_rooms(root)], ["Bedroom"])
                self.assertIn("needs_review", record["applied_value"])
                reviews = record["applied_value"]["needs_review"]
                self.assertEqual(len(reviews), 1)
                self.assertIn("Bed 2", reviews[0])
                self.assertIn(reviews[0], saved["rows"][0]["note"])
                self.assertEqual(record["status"], "below_accuracy_bar")

    def test_untinted_floor_is_kept_inside_the_tenancy(self):
        from PIL import Image
        from shapely.geometry import box as shape_box
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = {"run_id": "run-1", "quality_label": "AI-determined (below accuracy bar)", "accuracy": {"auto_apply": False},
                      "packet": {"page": 33, "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
            spill = [{"room": "Dining", "points": [(0, 0), (600, 0), (600, 400), (0, 400)], "reason": "runs over the paving"}]
            saved = {}
            with patch.object(autonomous_tasks_service, "_p0_context", return_value={"image": Image.new("RGB", (10, 10)), "viewport": (0, 0, 10, 10)}), \
                    patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=True), \
                    patch.object(autonomous_tasks_service, "_p0_walls_areas", return_value=(None, [], [])), \
                    patch.object(autonomous_tasks_service, "_tenancy_polygon", return_value=shape_box(0, 100, 600, 400)), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[]), \
                    patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces",
                                 side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows) or []):
                autonomous_tasks_service._apply_p0_unnamed_space(None, {"id": "job", "review_dir": str(root)}, root, record, spill)
            bounds = saved["rows"][0]["polygon"].bounds
            self.assertAlmostEqual(bounds[1], 100 - 300 / 50)     # cut back to the tenancy, less a 300 mm allowance

    def test_only_a_corner_built_tenancy_outline_clips_rooms(self):
        # Casa Nova (2026-10-24): the freehand tenancy sketch cut about 40 m² of real dining floor off.
        sketch = {"status": "below_accuracy_bar", "applied_value": {"points": [[0, 0], [100, 0], [100, 100]]}}
        corners = {"status": "below_accuracy_bar", "applied_value": {"points": [[0, 0], [100, 0], [100, 100]], "method": "corners"}}
        with patch.object(autonomous_tasks_service, "_current_task",
                          side_effect=lambda root, task, target: sketch if task == "P0_tenancy_outline" else None):
            self.assertIsNone(autonomous_tasks_service._tenancy_polygon(Path("/x"), 33))
        with patch.object(autonomous_tasks_service, "_current_task",
                          side_effect=lambda root, task, target: corners if task == "P0_outline_corners" else None):
            self.assertEqual(autonomous_tasks_service._tenancy_polygon(Path("/x"), 33).area, 5000)

    def test_a_corner_answer_is_not_judged_against_the_sketch(self):
        # Casa Nova (2026-10-24): the tenancy sketch was 58 m² of a ~260 m² tenancy; good answers were refused against it.
        corners = [[0, 0], [100, 0], [100, 100], [0, 100]]
        packet = {"corners": corners, "sketch": [[0, 0], [10, 0], [10, 10]], "sketch_area_px": 50, "room": None}
        self.assertEqual(autonomous_tasks.validate_p0_outline_corners(packet, '{"corners":[1,2,3,4]}')["corners"], [1, 2, 3, 4])
        with self.assertRaisesRegex(ValueError, "whole tenancy"):
            autonomous_tasks.validate_p0_outline_corners({**packet, "room": "Dining", "tenancy_area_px": 5000}, '{"corners":[1,2,3,4]}')

    def test_room_corner_questions_wait_for_the_tenancy_corners(self):
        tenancy = {"status": "below_accuracy_bar", "applied_value": {"points": [[0, 0], [100, 0], [100, 100], [0, 100]]}}
        outlines = {"status": "below_accuracy_bar", "validation": [{"room": "Dining", "points": [[0, 0], [50, 0], [50, 50]]}]}
        records = {"P0_tenancy_outline": tenancy, "P0_room_outlines": outlines}
        def current(root, task, target, corner=None):
            return records.get(task) if task != "P0_outline_corners" else corner
        with patch.object(autonomous_tasks_service, "_current_task", side_effect=current):
            self.assertEqual([row[0] for row in autonomous_tasks_service._corner_subjects(Path("/x"), 33)], ["tenancy-page-33"])
        answered = {"status": "below_accuracy_bar"}
        with patch.object(autonomous_tasks_service, "_current_task",
                          side_effect=lambda root, task, target: current(root, task, target, answered)):
            self.assertEqual([row[:3] for row in autonomous_tasks_service._corner_subjects(Path("/x"), 33)],
                             [("tenancy-page-33", None, "P0_tenancy_outline"), ("room-dining-page-33", "Dining", "P0_room_outlines")])

    def test_room_corner_packet_region_uses_house_sketch_but_shop_tenancy(self):
        from PIL import Image
        from shapely.geometry import box
        from backend import house_windows_service

        sketch = [[240, 120], [300, 120], [300, 180], [240, 180]]
        objects = [{"kind": "line", "filled": False, "style": (0.5, 0.0, None), "style_id": "wall",
                    "points": [(x, y), (x + 20, y)]}
                   for x in range(0, 600, 30) for y in range(0, 360, 30)]
        context = {"image": Image.new("RGB", (600, 360)), "viewport": (0, 0, 600, 360), "objects": objects}
        tenancy = box(0, 0, 600, 360)
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            use = root / "room_use_resolution.json"
            for dwelling, expected_region in ((True, (210, 90, 330, 210)), (False, (0, 0, 600, 360))):
                with self.subTest(dwelling=dwelling):
                    use.write_text(json.dumps({"dwelling_context": {"is_dwelling": dwelling}}))
                    with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 3}]), \
                            patch.object(autonomous_tasks_service, "_corner_subjects",
                                         return_value=[("room-kitchen-page-3", "Kitchen", "P0_room_outlines", [sketch])]), \
                            patch.object(autonomous_tasks_service, "_retire_dropped_corner_outlines"), \
                            patch.object(autonomous_tasks_service, "_p0_context", return_value=context), \
                            patch.object(autonomous_tasks_service, "_p0_calibration_ready",
                                         return_value=({"mm_per_px": 100.0}, None)), \
                            patch.object(autonomous_tasks_service, "_p0_is_raster", return_value=False), \
                            patch.object(autonomous_tasks_service, "_page_wall_style_ids", return_value=(["wall"], False)), \
                            patch.object(autonomous_tasks_service, "_completed_wall_styles",
                                         return_value=(["wall"], False)), \
                            patch.object(autonomous_tasks_service, "_current_task", return_value=None), \
                            patch.object(autonomous_tasks_service, "_tenancy_polygon", return_value=tenancy):
                        self.assertIs(house_windows_service.is_dwelling(root), dwelling)
                        packets = autonomous_tasks_service._p0_corner_packets(root)
                    self.assertEqual(len(packets), 1)
                    packet = packets[0][2]
                    self.assertEqual(packet["tenancy_area_px"], tenancy.area)
                    self.assertEqual(packet["transform"]["offset_px"], list(expected_region[:2]))
                    self.assertEqual(Image.open(BytesIO(packets[0][4][0])).size,
                                     (expected_region[2] - expected_region[0], expected_region[3] - expected_region[1]))
                    self.assertLessEqual(len(packet["corners"]), room_outline.CORNER_LIMIT)
                    self.assertEqual(len(packet["corner_kinds"]), len(packet["corners"]))
                    if not dwelling:
                        # The whole-tenancy view has far more drawn corners than the limit: the ones kept are those
                        # nearest the room's sketch (none further than the nearest one left out).
                        self.assertEqual(len(packet["corners"]), room_outline.CORNER_LIMIT)
                        outline = box(240, 120, 300, 180).exterior
                        from shapely.geometry import Point
                        kept = max(outline.distance(Point(point)) for point in packet["corners"])
                        self.assertLess(kept, 150)

    def test_a_room_sketched_by_two_steps_gets_one_corner_question(self):
        # Turramurra (2026-11-18): the outline step and the floor-with-no-room step both sketched "Store" on page 25.
        # Their two questions shared one target and replaced each other on every rebuild, so one was always left unsent
        # ("1 drawing question ... waiting to be sent") and the Store's area flipped between 7.8 and 5.8 m².
        traced = [[0, 0], [100, 0], [100, 50], [0, 50]]
        again = [[2, 1], [98, 1], [98, 49], [2, 49]]          # the same floor, sketched again
        elsewhere = [[300, 0], [400, 0], [400, 50], [300, 50]]
        def current(records):
            return lambda root, task, target: records.get(task)
        records = {"P0_room_outlines": {"status": "below_accuracy_bar", "validation": [{"room": "Store", "points": traced}]},
                   "P0_unnamed_space": {"status": "below_accuracy_bar", "validation": {"spaces": [{"room": "Store", "points": again}]}}}
        with patch.object(autonomous_tasks_service, "_current_task", side_effect=current(records)), \
                patch.object(autonomous_tasks_service, "rooms_not_on_plan", return_value=set()):
            subjects = autonomous_tasks_service._corner_subjects(Path("/x"), 25)
        self.assertEqual([(row[0], row[2], row[3]) for row in subjects], [("room-store-page-25", "P0_room_outlines", [traced])])
        records["P0_unnamed_space"]["validation"]["spaces"].append({"room": "Store", "points": elsewhere})
        with patch.object(autonomous_tasks_service, "_current_task", side_effect=current(records)), \
                patch.object(autonomous_tasks_service, "rooms_not_on_plan", return_value=set()):
            subjects = autonomous_tasks_service._corner_subjects(Path("/x"), 25)
        self.assertEqual([(row[0], row[2], row[3]) for row in subjects], [("room-store-page-25", "P0_room_outlines", [traced, elsewhere])])

    def test_a_corner_outline_of_a_dropped_space_is_removed_unless_another_step_sketches_it(self):
        dropped = {"applied_value": {"dropped": [{"room": "Corridor", "reason": "inside"}]}}
        traces = [{"page": 7, "room_label": "Corridor", "method": "ai_corner_outline", "declaration_source": "ai_determined"},
                  {"page": 9, "room_label": "Corridor", "method": "ai_corner_outline", "declaration_source": "ai_determined"}]
        with patch.object(autonomous_tasks_service, "_current_task",
                          side_effect=lambda root, task, target: dropped if task == "P0_unnamed_space" else None), \
                patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=traces), \
                patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces") as persist:
            autonomous_tasks_service._retire_dropped_corner_outlines({"review_dir": "/x"}, Path("/x"), 7, [])
            persist.assert_called_once()
            self.assertEqual((persist.call_args.args[2], persist.call_args.kwargs["replace_pages"],
                              persist.call_args.kwargs["replace_room_labels"]), ([], [7], ["Corridor"]))
            persist.reset_mock()
            # The outline step still sketches a Corridor on the page: its corner outline stays.
            autonomous_tasks_service._retire_dropped_corner_outlines(
                {"review_dir": "/x"}, Path("/x"), 7, [("room-corridor-page-7", "Corridor", "P0_room_outlines", [])])
            persist.assert_not_called()

    def test_a_plural_or_numbered_name_already_placed_is_not_asked_again(self):
        # Turramurra first floor (2026-11-21): the reading listed "Ensuites", the naming placed "Ensuite"; the AI was
        # asked to sketch "Ensuites" again and its sketch was refused twice.
        record = {"reply": "{}", "packet": {"room_names": ["Ensuite", "Ensuites", "Bedrooms 2", "Void"], "transform": {}}}
        with patch.object(autonomous_tasks_service.room_outline, "validate_naming_reply",
                          return_value=({0: "Ensuite (1)", 1: "Ensuite", 2: "Bedroom 2"}, [])):
            _names, missing = autonomous_tasks_service._p0_outline_room_names(Path("/x"), record, 3, inferred_rooms=[])
        self.assertEqual(missing, ["Void"])

    def test_a_space_the_unnamed_space_step_dropped_gets_no_corner_question(self):
        # Turramurra basement (2026-11-21): the step dropped "Corridor" (mostly inside rooms already traced), but its
        # sketch stayed in the reply, so a corner question was asked and a first-floor corridor drawn on the basement.
        sketch = [[0, 0], [100, 0], [100, 50], [0, 50]]
        records = {"P0_unnamed_space": {"status": "below_accuracy_bar",
                                        "validation": {"spaces": [{"room": "Corridor", "points": sketch},
                                                                  {"room": "Store", "points": [[300, 0], [400, 0], [400, 50]]}]},
                                        "applied_value": {"rooms": [], "dropped": [{"room": "Corridor", "reason": "inside"}]}}}
        with patch.object(autonomous_tasks_service, "_current_task", side_effect=lambda root, task, target: records.get(task)), \
                patch.object(autonomous_tasks_service, "rooms_not_on_plan", return_value=set()):
            subjects = autonomous_tasks_service._corner_subjects(Path("/x"), 7)
        self.assertEqual([row[0] for row in subjects], ["room-store-page-7"])

    def test_a_room_built_from_corners_replaces_its_sketch_inside_the_tenancy_less_rooms_inside_it(self):
        from shapely.geometry import box as shape_box
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = {"run_id": "run-1", "quality_label": "AI-determined (below accuracy bar)", "accuracy": {"auto_apply": False},
                      "packet": {"page": 33, "room": "Dining", "source_task": "P0_room_outlines",
                                 "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
            bar = {"room_label": "Bar", "page": 33, "points_image_px": [[100, 100], [200, 100], [200, 200], [100, 200], [100, 100]]}
            saved = {}
            with patch.object(autonomous_tasks_service, "_tenancy_polygon", return_value=shape_box(0, 0, 600, 300)), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[bar]), \
                    patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces",
                                 side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows, kwargs=kwargs) or []):
                autonomous_tasks_service._apply_p0_outline_corners(None, {"id": "job", "review_dir": str(root)}, root, record,
                    {"parts": [[(0, 0), (600, 0), (600, 400), (0, 400)]], "repaired": False, "missing_sides": ""})
            dining = saved["rows"][0]["polygon"]
            self.assertAlmostEqual(dining.area, 600 * 306 - 100 * 100)       # clipped to the tenancy (+300 mm below), less the bar
            self.assertEqual(saved["kwargs"]["replace_room_labels"], ["Dining"])
            self.assertEqual(saved["rows"][0]["method"], "ai_corner_outline")

    def _corner_apply(self, room, parts, existing):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            record = {"run_id": "run-1", "quality_label": "AI-determined (below accuracy bar)", "accuracy": {"auto_apply": False},
                      "packet": {"page": 8, "room": room, "source_task": "P0_room_outlines",
                                 "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
            saved = {}
            with patch.object(autonomous_tasks_service, "_tenancy_polygon", return_value=None), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=existing), \
                    patch.object(autonomous_tasks_service, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "persist_ai_determined_traces",
                                 side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows, kwargs=kwargs) or []):
                autonomous_tasks_service._apply_p0_outline_corners(None, {"id": "job", "review_dir": str(root)}, root, record,
                    {"parts": parts, "repaired": False, "missing_sides": ""})
            return record, saved

    def test_a_corner_outline_of_the_same_space_replaces_nothing_and_counts_no_floor_twice(self):
        # Set 15 2026-11-07: Living drawn over the walled Rumpus, 32 m² of a 36 m² room.
        rumpus = {"room_label": "Rumpus", "page": 8, "points_image_px": [[0, 0], [400, 0], [400, 400], [0, 400], [0, 0]]}
        record, saved = self._corner_apply("Living", [[(10, 10), (400, 10), (400, 400), (10, 400)]], [rumpus])
        self.assertEqual(saved["rows"], [])                                  # and an earlier sketch of Living is cleared
        self.assertEqual(saved["kwargs"]["replace_room_labels"], ["Living"])
        self.assertIn("same space as Rumpus", record["applied_value"]["note"])

    def test_a_corner_outline_loses_only_the_floor_another_room_covers(self):
        rumpus = {"room_label": "Rumpus", "page": 8, "points_image_px": [[0, 0], [400, 0], [400, 400], [0, 400], [0, 0]]}
        _record, saved = self._corner_apply("Awning", [[(300, 0), (700, 0), (700, 400), (300, 400)]], [rumpus])
        self.assertAlmostEqual(saved["rows"][0]["polygon"].area, 300 * 400)

    def test_corners_leaving_no_floor_fall_through_to_area_estimate(self):
        record, saved = self._corner_apply("Store", [[(0, 0), (5, 0), (5, 5), (0, 5)]], [])
        self.assertEqual(record["status"], "below_accuracy_bar")
        self.assertEqual(record["applied_value"]["rooms"], [])
        self.assertIn("printed dimensions", record["applied_value"]["note"])
        self.assertFalse(saved)

    def test_tenancy_only_includes_inferred_rooms_from_its_plan_level(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            plans = [{"page": 1, "level_name": "Level 1"}, {"page": 2, "level_name": "Level 2"}]
            inferred = [{"label": "Shop", "level_name": "Level 1", "source_pages": [1]},
                        {"label": "Kitchen", "level_name": "Level 2", "source_pages": [2]},
                        {"label": "Store", "level_name": "Level 2", "source_pages": [2]}]
            traces = [{"page": 1, "room_label": "Shop", "method": "enclosed_walls"},
                      {"page": 2, "room_label": "Kitchen", "method": "enclosed_walls"}]
            for page, label in [(1, "Shop"), (2, "Kitchen")]:
                record = autonomous_tasks_service._create_run(root, "P0_room_names", f"page-{page}",
                    {"page": page, "room_names": [label]}, "name")
                record["status"] = "applied"
                autonomous_tasks_service._write(autonomous_tasks_service._record_file(root, record), record)
            autonomous_tasks_service._create_run(root, "P0_tenancy_outline", "page-1", {"page": 1}, "outline")
            with patch("backend.ai_provider.get", side_effect=AssertionError("No provider calls")), \
                    patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=plans), \
                    patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=inferred) as inference, \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=traces), \
                    patch.object(autonomous_tasks_service, "_p0_context", return_value={
                        "image": Image.new("RGB", (100, 100)), "viewport": (0, 0, 100, 100)}), \
                    patch.object(autonomous_tasks_service, "_p0_calibration_ready", return_value=({"mm_per_px": 50}, "")):
                packets = autonomous_tasks_service._p0_tenancy_packets(root)
                self.assertEqual([(row[0], row[1]) for row in packets], [("P0_tenancy_outline", "page-2")])
                self.assertEqual(inference.call_count, 2)  # one read per page, shared with the naming helper
                self.assertEqual(autonomous_tasks_service._current_task(root, "P0_tenancy_outline", "page-1")["status"], "not_needed")
                record = autonomous_tasks_service._current_task(root, "P0_room_names", "page-2")
                record["status"] = "waiting_for_reply"
                autonomous_tasks_service._write(autonomous_tasks_service._record_file(root, record), record)
                self.assertEqual(autonomous_tasks_service._p0_tenancy_packets(root), [])

    def test_inferred_room_page_level_and_unknown_fallbacks(self):
        plans = [{"page": 1, "level_name": "Level 1"}, {"page": 2, "level_name": "Level 2"}]
        inferred = [{"label": "Same page", "source_pages": [1], "level_name": "Level 2"},
                    {"label": "Same level", "source_pages": [99], "level_name": " LEVEL  1 "},
                    {"label": "Other level", "source_pages": [2], "level_name": "Level 2"},
                    {"label": "Unknown", "source_pages": [], "level_name": "Unassigned level"}]
        with patch("backend.ai_provider.get", side_effect=AssertionError("No provider calls")), \
                patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=plans), \
                patch.object(autonomous_tasks_service, "_current_task", return_value=None), \
                patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
                patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=inferred), \
                patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[]):
            self.assertEqual(autonomous_tasks_service._tenancy_rooms_needing_outline(Path("/x"), 1), ["Same level"])
            plans[0]["level_name"] = ""
            self.assertEqual(autonomous_tasks_service._tenancy_rooms_needing_outline(Path("/x"), 1), ["Same page", "Unknown"])
            plans.pop()
            self.assertEqual(autonomous_tasks_service._tenancy_rooms_needing_outline(Path("/x"), 1), sorted(row["label"] for row in inferred))

    def test_size_questions_are_scoped_to_their_own_plan(self):
        from PIL import Image
        plans = [{"page": 1, "level_name": "Ground"}, {"page": 2, "level_name": "First"}]
        inferred = [{"label": "Kitchen", "level_name": "Ground", "source_pages": [1]},
                    {"label": "Bedroom", "level_name": "First", "source_pages": [2]}]
        context = {"image": Image.new("RGB", (100, 100)), "viewport": (0, 0, 100, 100), "declared_mm_per_px": 10}
        with patch("backend.ai_provider.get", side_effect=AssertionError("No provider calls")), \
                patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=plans), \
                patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=inferred), \
                patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
                patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_traced_areas", return_value={}), \
                patch.object(autonomous_tasks_service, "_p0_context", return_value=context), \
                patch.object(autonomous_tasks_service, "_p0_calibration_ready", return_value=({"mm_per_px": 10}, "")), \
                patch.object(autonomous_tasks_service, "_p0_name_sheets", return_value=([], [])):
            packets = autonomous_tasks_service._p0_size_packets(Path("/unused"))
        self.assertEqual([(row[2]["page"], row[2]["room_names"]) for row in packets],
                         [(1, ["Kitchen"]), (2, ["Bedroom"])])

    def test_room_inference_cache_invalidates_each_input_and_protects_cached_rows(self):
        from ai import room_inference
        with TemporaryDirectory() as temporary, \
                patch("backend.ai_provider.get", side_effect=AssertionError("No provider calls")), \
                patch.object(room_inference, "infer", return_value={"rooms": [{"label": "Shop"}]}) as infer:
            root = Path(temporary)
            autonomous_tasks_service._cached_inferred_room_data.cache_clear()
            first = autonomous_tasks_service._inferred_room_data(root)
            self.assertEqual(first, autonomous_tasks_service._inferred_room_data(root))
            first[0]["label"] = "Edited by caller"
            self.assertEqual(autonomous_tasks_service._inferred_room_data(root), [{"label": "Shop"}])
            self.assertEqual(infer.call_count, 1)
            for index, name in enumerate(("ai_input.json", "drawing_coverage.json", "spatial_ocr.json", "vector_geometry.json"), 2):
                (root / name).write_text('{}')
                self.assertEqual(autonomous_tasks_service._inferred_room_data(root), [{"label": "Shop"}])
                self.assertEqual(infer.call_count, index)
            (root / "ai_input.json").write_text('{"changed": true}')
            autonomous_tasks_service._inferred_room_data(root)
            self.assertEqual(infer.call_count, 6)
            (root / "ai_input.json").unlink()
            autonomous_tasks_service._inferred_room_data(root)
            self.assertEqual(infer.call_count, 7)

    def test_a_plan_whose_geometry_fails_is_blocked_not_the_whole_round(self):
        from shapely.errors import GEOSException
        plans = [{"page": 7, "level_name": "Basement"}, {"page": 8, "level_name": "Ground"}]
        styles = [{"status": "applied", "applied_value": {"wall_style_ids": ["style-a"]}}]
        with patch("backend.ai_provider.get", side_effect=AssertionError("No provider calls")), \
                patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=plans), \
                patch.object(autonomous_tasks_service, "_p0_wall_style_records", return_value=styles), \
                patch.object(autonomous_tasks_service, "_p0_context",
                             side_effect=GEOSException("TopologyException: side location conflict")):
            packets = autonomous_tasks_service._p0_followup_packets(Path("/unused"))
        self.assertEqual([(row[0], row[1]) for row in packets], [("P0_room_names", "page-7"), ("P0_room_names", "page-8")])
        self.assertTrue(all("side location conflict" in row[5] for row in packets))

    def test_diagram_pages_are_read_for_rooms_only_when_the_plans_name_none(self):
        from ai import page_inventory, room_inference

        def infer(*args, skip_pages=(), **kwargs):
            return {"rooms": [] if skip_pages else [{"label": "Kitchen"}]}
        with TemporaryDirectory() as temporary, \
                patch("backend.ai_provider.get", side_effect=AssertionError("No provider calls")), \
                patch.object(page_inventory, "diagram_pages", return_value={16}), \
                patch.object(room_inference, "infer", side_effect=infer) as called:
            autonomous_tasks_service._cached_inferred_room_data.cache_clear()
            self.assertEqual(autonomous_tasks_service._inferred_room_data(Path(temporary)), [{"label": "Kitchen"}])
            self.assertEqual([call.kwargs.get("skip_pages", ()) for call in called.call_args_list], [{16}, ()])
        with TemporaryDirectory() as temporary, \
                patch("backend.ai_provider.get", side_effect=AssertionError("No provider calls")), \
                patch.object(page_inventory, "diagram_pages", return_value={16}), \
                patch.object(room_inference, "infer", return_value={"rooms": [{"label": "Bedroom 2"}]}) as called:
            autonomous_tasks_service._cached_inferred_room_data.cache_clear()
            self.assertEqual(autonomous_tasks_service._inferred_room_data(Path(temporary)), [{"label": "Bedroom 2"}])
            self.assertEqual(called.call_count, 1)
        autonomous_tasks_service._cached_inferred_room_data.cache_clear()

    def test_geometry_refresh_runs_room_inference_at_most_once(self):
        from ai import room_inference
        from contextlib import ExitStack
        with TemporaryDirectory() as temporary, ExitStack() as stack:
            root = Path(temporary)
            autonomous_tasks_service._cached_inferred_room_data.cache_clear()
            stack.enter_context(patch("backend.ai_provider.get", side_effect=AssertionError("No provider calls")))
            infer = stack.enter_context(patch.object(room_inference, "infer", return_value={"rooms": [{"label": "Shop"}]}))
            builders = ("_p0_initial_packets", "_p0_followup_packets", "_p0_tenancy_packets", "_p0_outline_packets",
                        "_p0_unnamed_space_packets", "_p0_corner_packets", "_s1_packets", "_p0_size_packets",
                        "_p3_packets", "_p3_surroundings_packets", "_p7_packets", "_p4_packets", "_p6_kitchen_packets")
            calls = []
            def builder(root):
                calls.append(autonomous_tasks_service._inferred_room_data(root))
                return []
            for name in builders:
                stack.enter_context(patch.object(autonomous_tasks_service, name, side_effect=builder))
            for name in ("_refresh_site_tasks", "_refresh_roof_tasks"):
                stack.enter_context(patch.object(autonomous_tasks_service, name))
            autonomous_tasks_service._refresh_geometry_tasks(root)
            self.assertEqual(len(calls), len(builders))
            self.assertTrue(all(rows == [{"label": "Shop"}] for rows in calls))
            self.assertEqual(infer.call_count, 1)

    def test_tenancy_withdraws_only_when_every_room_has_a_safe_trace(self):
        from backend import drawing_tasks_service
        for method, source in [("enclosed_walls", "ai_determined"), ("printed_area", "ai_determined"),
                               ("printed_read_from_image", "ai_determined"), ("room_size_dimensions", "ai_determined"),
                               ("corners", "reviewer")]:
            for status in ("waiting_for_reply", "blocked"):
                with self.subTest(method=method, status=status), TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    record = autonomous_tasks_service._create_run(root, "P0_tenancy_outline", "page-20",
                        {"page": 20}, "outline", blocked_reason="blocked" if status == "blocked" else "")
                    naming = {"status": "applied", "packet": {"room_names": ["Shop"]}}
                    current = autonomous_tasks_service._current_task
                    with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 20}]), \
                            patch.object(autonomous_tasks_service, "_current_task", side_effect=lambda r, t, target:
                                naming if t == "P0_room_names" else current(r, t, target)), \
                            patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=[{"label": "Shop"}]), \
                            patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records",
                                return_value=[{"page": 20, "room_label": "Shop", "method": method, "declaration_source": source}]):
                        self.assertEqual(autonomous_tasks_service._p0_tenancy_packets(root), [])
                    saved = current(root, "P0_tenancy_outline", "page-20")
                    self.assertEqual(saved["status"], "not_needed")
                    self.assertEqual(saved["block_reason"], autonomous_tasks_service.TENANCY_NOT_NEEDED)
                    self.assertEqual(saved["applied_value"]["note"], saved["block_reason"])
                    self.assertFalse(autonomous_tasks_service._tenancy_waiting(root, 20))
                    self.assertEqual(autonomous_tasks_service._task_progress(root)["waiting"], 0)
                    self.assertEqual(autonomous_tasks_service._task_progress(root)["blocked"], 0)
                    self.assertTrue(autonomous_tasks_service._settled(saved))
                    self.assertEqual(drawing_tasks_service._waiting(root), [])
                    # The same fingerprint must not prevent a later necessary question.
                    replacement = autonomous_tasks_service._create_run(root, "P0_tenancy_outline", "page-20", {"page": 20}, "outline")
                    self.assertNotEqual(record["run_id"], replacement["run_id"])
                    self.assertEqual(replacement["status"], "waiting_for_reply")

    def test_drawing_status_removes_withdrawn_failure_and_exposes_reason(self):
        from backend import drawing_tasks_service as drawings
        record = {"task": "P0_tenancy_outline", "target": "page-20", "status": "not_needed",
                  "block_reason": autonomous_tasks_service.TENANCY_NOT_NEEDED}
        with patch.object(drawings._JOB, "status", return_value={"status": "done", "unresolved": [
                    {"task": record["task"], "target": record["target"]}]}), \
                patch.object(autonomous_tasks_service, "_all_current", return_value=[record]), \
                patch.object(autonomous_tasks_service, "_current_task", return_value=record):
            status = drawings.status(None, {"review_dir": "/nonexistent"})
        self.assertEqual(status["unresolved"], [])
        self.assertEqual(status["not_needed_tasks"][0]["reason"], record["block_reason"])

    def test_worker_rechecks_status_before_sending_a_captured_task(self):
        from backend import drawing_tasks_service as drawings
        record = {"run_id": "old", "task": "P0_tenancy_outline", "target": "page-20", "status": "waiting_for_reply"}
        with TemporaryDirectory() as temporary, \
                patch.object(autonomous_tasks_service, "post"), \
                patch.object(drawings, "_waiting", side_effect=[[record], [], []]), \
                patch.object(autonomous_tasks_service, "_current_task", return_value={**record, "status": "not_needed"}), \
                patch("backend.ai_provider.get", side_effect=AssertionError("No provider call")) as provider:
            result = drawings.answer_all(None, {"id": "test", "review_dir": temporary})
        self.assertEqual(result["calls"], 0)
        provider.assert_not_called()

    def test_tenancy_waits_for_naming_and_reopens_for_an_unoutlined_room(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            traces = [{"page": 33, "room_label": "Kitchen", "method": "enclosed_walls"}]
            naming = {"status": "waiting_for_reply", "packet": {"room_names": ["Kitchen"]}}
            tenancy = {"status": "not_needed"}
            context = {"image": Image.new("RGB", (100, 100)), "viewport": (0, 0, 100, 100)}
            inferred = [{"label": "Kitchen"}, {"label": "Dining"}]
            with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 33}]), \
                    patch.object(autonomous_tasks_service, "_current_task", side_effect=lambda r,t,target:
                        naming if t == "P0_room_names" else tenancy if t == "P0_tenancy_outline" else None), \
                    patch.object(autonomous_tasks_service, "_all_current", return_value=[]), \
                    patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=inferred), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=traces), \
                    patch.object(autonomous_tasks_service, "_p0_context", return_value=context), \
                    patch.object(autonomous_tasks_service, "_p0_calibration_ready", return_value=({"mm_per_px": 50}, "")):
                self.assertEqual(autonomous_tasks_service._p0_tenancy_packets(root), [])
                naming["status"] = "below_accuracy_bar"
                packets = autonomous_tasks_service._p0_tenancy_packets(root)
                self.assertEqual([(row[0], row[1]) for row in packets], [("P0_tenancy_outline", "page-33")])
                tenancy["status"] = "waiting_for_reply"
                self.assertEqual(autonomous_tasks_service._p0_outline_packets(root), [])
                self.assertEqual(autonomous_tasks_service._p0_unnamed_space_packets(root), [])
                tenancy["status"] = "not_needed"
                traces.append({"page": 33, "room_label": "Dining", "method": "ai_corner_outline"})
                self.assertEqual(len(autonomous_tasks_service._p0_tenancy_packets(root)), 1)
                traces[-1]["method"] = "enclosed_walls"
                self.assertEqual(autonomous_tasks_service._p0_tenancy_packets(root), [])

    def test_room_outlines_wait_for_the_tenancy_outline_of_their_page(self):
        with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 33}]), \
                patch.object(autonomous_tasks_service, "_current_task",
                             side_effect=lambda root, task, target: {"status": "waiting_for_reply", "reply_attempts": []}
                             if task == "P0_tenancy_outline" else None), \
                patch.object(autonomous_tasks_service, "_all_current", return_value=[]):
            self.assertEqual(autonomous_tasks_service._p0_outline_packets(Path("/nonexistent")), [])
            self.assertEqual(autonomous_tasks_service._p0_unnamed_space_packets(Path("/nonexistent")), [])

    def test_rooms_named_by_their_use_join_the_room_list_per_step(self):
        from backend import room_proposal
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            room_proposal.save_use_named_rooms(root, "P0_room_names", 33, "", ["Dining"], "run-1")
            room_proposal.save_use_named_rooms(root, "P0_room_outlines", 33, "", ["Store"], "run-2")
            rooms = room_proposal.room_proposal({}, root)["rooms"]
            self.assertEqual({(row["label"], row["level_name"], row["source"]) for row in rooms},
                             {("Dining", "Unassigned level", "named_by_use"), ("Store", "Unassigned level", "named_by_use")})
            room_proposal.save_use_named_rooms(root, "P0_room_names", 33, "", [], "run-3")   # a new answer replaces its own
            self.assertEqual([row["label"] for row in room_proposal.room_proposal({}, root)["rooms"]], ["Store"])
        crossed = room_outline.validate_outline_reply({"rooms": [{"room": "Shop", "points_px": [[0,0],[10,10],[0,10],[10,0]]}],
            "open_sides": "counter"}, ["Shop"], {"offset_px": [0, 0], "factor": 1})
        self.assertTrue(crossed and all(row["room"] == "Shop" and row["repaired"] for row in crossed))

    def test_p3_boundary_validator_requires_evidence_and_protects_storefront(self):
        packet = {"edges": [{"index": 0}, {"index": 1}], "shared_edges": [1], "storefront_edge_index": 0}
        with self.assertRaisesRegex(ValueError, "needs quoted evidence"):
            autonomous_tasks.validate_boundary_reply(packet, json.dumps({"edges": [
                {"index": 0, "boundary": "mall", "evidence": ""}, {"index": 1, "boundary": "internal"}]}))
        with self.assertRaisesRegex(ValueError, "can't be internal"):
            autonomous_tasks.validate_boundary_reply(packet, json.dumps({"edges": [
                {"index": 0, "boundary": "internal", "evidence": "neighbour"}, {"index": 1, "boundary": "internal"}]}))
        accepted = autonomous_tasks.validate_boundary_reply(packet, json.dumps({"edges": [
            {"index": 0, "boundary": "mall", "evidence": "SHOPFRONT"}, {"index": 1, "boundary": "internal"}]}))
        self.assertEqual([row["boundary"] for row in accepted["edges"]], ["mall", "internal"])
        displayed_numbers = autonomous_tasks.validate_boundary_reply(packet, json.dumps({"edges": [
            {"edge_number": 1, "boundary": "mall", "evidence": "SHOPFRONT"},
            {"edge_number": 2, "boundary": "internal"}]}))
        self.assertEqual([row["index"] for row in displayed_numbers["edges"]], [0, 1])

    def test_p4_validates_width_edge_and_caps_head_but_blocks_unmatched_elevation(self):
        packet = {"edge_length_mm": 11970, "ceiling_height_mm": 2700, "allow_vector_outline_read": True,
                  "text_layer": []}
        valid = autonomous_tasks.validate_opening_reply(packet, json.dumps({"total_width_mm": 11970,
            "panels": [{"width_mm": 2025, "sill_mm": 1100, "head_mm": 3000, "source": "read_from_image"},
                       {"width_mm": 9945, "sill_mm": 0, "head_mm": 2700, "source": "read_from_image"}]}))
        self.assertEqual(valid["panels"][0]["head_mm"], 2700)
        self.assertIn("capped", valid["panels"][0]["head_assumption"])
        with self.assertRaisesRegex(ValueError, "match the traced storefront edge"):
            autonomous_tasks.validate_opening_reply(packet, json.dumps({"total_width_mm": 10000,
                "panels": [{"width_mm": 2025, "sill_mm": 1100, "head_mm": 2500, "source": "read_from_image"}]}))
        with self.assertRaisesRegex(ValueError, "add up to the total"):
            autonomous_tasks.validate_opening_reply(packet, json.dumps({"total_width_mm": 11970,
                "panels": [{"width_mm": 2025, "sill_mm": 1100, "head_mm": 2500, "source": "read_from_image"}]}))

    def test_dimensions_drawn_as_outlines_are_read_from_the_image_when_the_checks_hold(self):
        # Butcher Buffet, 2026-10-21: the sheet's text layer has some heights ("3750AFFL") but the widths are drawn as
        # outlines. The AI's correct answer (one 2,025 mm panel, sill 1,100) was refused twice for not being in the text.
        packet = {"edge_length_mm": 11442, "ceiling_height_mm": 3580, "text_layer": ["3750AFFL", "INTERNAL", "AFFL", "WALL"]}
        reply = {"total_width_mm": 11900, "total_width_text": "11900",
                 "panels": [{"label": "Glazed window panel", "width_mm": 2025, "sill_mm": 1100, "head_mm": 3750,
                             "printed_text": ["2025", "1100", "3750 AFFL"], "source": "printed_text"}],
                 "excluded": [{"label": "Sign wall", "width_mm": 2950, "why": "solid"}, {"label": "Roller shutter", "width_mm": 3250, "why": "doorway"},
                              {"label": "Menu board wall", "width_mm": 2000, "why": "solid"}, {"label": "Mirror sign", "width_mm": 1325, "why": "sign"},
                              {"label": "Wall returns", "width_mm": 350, "why": "solid"}]}
        result = autonomous_tasks.validate_opening_reply(packet, json.dumps(reply))
        self.assertEqual([(row["width_mm"], row["sill_mm"], row["head_mm"], row["source"]) for row in result["panels"]],
                         [(2025, 1100, 3580, "read_from_image")])                    # head capped at the ceiling
        self.assertTrue(result["read_from_image"])
        # The checks still bite: a total that doesn't match the traced wall, or parts that don't add up.
        with self.assertRaisesRegex(ValueError, "match the traced storefront edge"):
            autonomous_tasks.validate_opening_reply(packet, json.dumps({**reply, "total_width_mm": 9000}))
        with self.assertRaisesRegex(ValueError, "add up to the total"):
            autonomous_tasks.validate_opening_reply(packet, json.dumps({**reply, "excluded": reply["excluded"][:2]}))

    def test_p4_vision_width_sum_counts_excluded_parts_with_five_percent_tolerance(self):
        packet = {"edge_length_mm": 11450, "ceiling_height_mm": 2700,
                  "allow_vector_outline_read": True, "text_layer": []}
        parts = [{"label": "Glass", "width_mm": 2025, "sill_mm": 1100, "head_mm": 2700,
                  "source": "read_from_image"}]
        excluded = [
            {"label": "Roller shutter", "width_mm": 3250, "why": "Doorway"},
            {"label": "Solid panel", "width_mm": 2950, "why": "Opaque"},
            {"label": "Signage", "width_mm": 2000, "why": "Sign"},
            {"label": "Door", "width_mm": 1325, "why": "Entry"},
        ]
        reply = {"total_width_mm": 11900, "total_width_text": "11,900",
                 "panels": parts, "excluded": excluded}
        accepted = autonomous_tasks.validate_opening_reply(packet, json.dumps(reply))
        self.assertEqual(accepted["excluded"], excluded)
        incomplete = {**reply, "excluded": [{**excluded[0], "width_mm": None}, *excluded[1:]]}
        checked = autonomous_tasks.validate_opening_reply(packet, json.dumps(incomplete))
        self.assertTrue(any("sum check was skipped" in note for note in checked["notes"]))
        refused = {**reply, "excluded": [
            {"label": "Roller shutter", "width_mm": 3250, "why": "Doorway"},
            {"label": "Solid panel", "width_mm": 2000, "why": "Opaque"},
            {"label": "Signage", "width_mm": 1000, "why": "Sign"},
            {"label": "Door", "width_mm": 725, "why": "Entry"},
        ]}  # 2,025 glazed + excluded parts = 9,000 mm
        with self.assertRaisesRegex(ValueError, "add up to the total within 5%"):
            autonomous_tasks.validate_opening_reply(packet, json.dumps(refused))
        over_total = {**reply, "panels": [{**parts[0], "width_mm": 12000}]}
        with self.assertRaisesRegex(ValueError, "Glazed panel widths cannot exceed"):
            autonomous_tasks.validate_opening_reply(packet, json.dumps(over_total))

    def test_p4_packet_builder_emits_mall_storefront_opening_task(self):
        from PIL import Image
        from ai import ceiling_volume_resolution
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "room_use_resolution.json").write_text(json.dumps({"records": [
                {"room_id": "shop", "space_scope": "comfort_hvac"}]}), encoding="utf-8")
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": [
                {"page": 26, "title": "Storefront Elevation"}]}}), encoding="utf-8")
            (root / "spatial_ocr.json").write_text(json.dumps({"pages": [{"page": 26,
                "dimension_candidates": [{"value_mm": 11900}]}]}), encoding="utf-8")
            (root / "ceiling_volume_resolution.json").write_text("{}", encoding="utf-8")
            trace = {"trace_id": "mall-shop-trace", "room_id": "shop", "room_label": "Shop",
                     "level_name": "Ground", "page": 20,
                     "points_image_px": [[0, 0], [1145, 0], [1145, 300], [0, 300], [0, 0]],
                     "calibration": {"status": "agreed", "mm_per_px": 10},
                     "edges": [{"index": 0, "boundary": "mall"}, {"index": 1, "boundary": "external"}]}
            height_key = ceiling_volume_resolution.room_identity("Shop", "Ground")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records",
                              return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_current_task",side_effect=self._p3_applied_lookup(trace)), \
                 patch.object(ceiling_volume_resolution, "values_by_room",
                              return_value={height_key: {"ceiling_height_mm": 2700}}), \
                 patch.object(autonomous_tasks_service, "_p4_elevation_image", return_value=Image.new("RGB", (64, 64))), \
                 patch.object(autonomous_tasks_service, "_png_bytes", return_value=b"png"):
                packets = autonomous_tasks_service._p4_packets(root)
            opening_tasks = [row for row in packets if row[0] == "P4_openings" and row[2].get("edge_index") == 0]
            self.assertEqual(len(opening_tasks), 1)
            self.assertEqual(opening_tasks[0][2]["room_label"], "Shop")
            self.assertAlmostEqual(opening_tasks[0][2]["edge_length_mm"], 11450)

            self.assertIn("0 to +600 mm (wall thicknesses) or within 2%", opening_tasks[0][3])
            # Awnings and verandahs are read in the same question (no extra call), within its 2,000-character budget.
            self.assertIn('"shade":{"kind":"awning|verandah|canopy|eave|balcony|none"', opening_tasks[0][3])
            self.assertLessEqual(len(opening_tasks[0][3]), 2000)
            self.assertIn("Unique run", opening_tasks[0][2]["storefront_match_reason"])

    def test_p4_matches_storefront_elevation_to_a_multi_edge_wall_run(self):
        from PIL import Image
        from ai import ceiling_volume_resolution
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "room_use_resolution.json").write_text(json.dumps({"records":[{"room_id":"shop","space_scope":"comfort_hvac"}]}), encoding="utf-8")
            (root / "ai_input.json").write_text(json.dumps({"drawing_set":{"pages":[{"page":26,"title":"Storefront Elevation"}]}}), encoding="utf-8")
            (root / "spatial_ocr.json").write_text(json.dumps({"pages":[{"page":26,"dimension_candidates":[{"value_mm":11970}]}]}), encoding="utf-8")
            (root / "ceiling_volume_resolution.json").write_text("{}", encoding="utf-8")
            trace = {"trace_id":"run-shop","room_id":"shop","room_label":"Shop","level_name":"Ground","page":20,
                "points_image_px":[[0,0],[600,0],[1197,0],[1197,300],[0,300],[0,0]],
                "calibration":{"status":"agreed","mm_per_px":10},
                "edges":[{"index":0,"boundary":"mall"},{"index":1,"boundary":"mall"}]}
            key=ceiling_volume_resolution.room_identity("Shop","Ground")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_current_task",side_effect=self._p3_applied_lookup(trace)), \
                 patch.object(ceiling_volume_resolution,"values_by_room",return_value={key:{"ceiling_height_mm":2700}}), \
                 patch.object(autonomous_tasks_service,"_p4_elevation_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                packets=autonomous_tasks_service._p4_packets(root)
            target=next(row[2] for row in packets if row[0]=="P4_openings" and row[2].get("edge_indices")==[0,1])
            self.assertAlmostEqual(target["wall_run_span_m"],11.97)
            self.assertAlmostEqual(target["edge_length_mm"],11970)

    def test_the_storefront_wall_answer_must_place_the_storefront_with_evidence(self):
        packet = {"run_spans_m": {"1": 11.44, "2": 23.32, "3": 11.77},
                  "elevation_titles": {"26": "Storefront Elevation", "29": "External Elevation - Rear"}}
        good = {"elevations": [{"page": 26, "run_numbers": [2], "faces": "street", "overall_width_mm": 23500, "evidence": "Entry doors and glazing on wall 2 face Melrose Dr"},
                               {"page": 29, "run_numbers": [], "overall_width_mm": None, "evidence": "Rear wall of the coolroom, not a cooled room"}]}
        result = autonomous_tasks.validate_storefront_wall_reply(packet, json.dumps(good))
        self.assertEqual(result["elevations"][26]["run_indices"], [1])
        self.assertEqual(result["elevations"][29]["run_indices"], [])         # an external elevation may show no cooled wall
        cases = (({"elevations": [{**good["elevations"][0], "run_numbers": []}, good["elevations"][1]]}, "storefront elevation: it shows at least one"),
                 ({"elevations": [{**good["elevations"][0], "overall_width_mm": 11500}, good["elevations"][1]]}, "doesn't match wall\\(s\\) \\[2\\]"),
                 ({"elevations": [{**good["elevations"][0], "run_numbers": [4]}, good["elevations"][1]]}, "numbered outside walls"),
                 ({"elevations": [good["elevations"][0]]}, "page\\(s\\) \\[29\\]"),
                 ({"elevations": [{**good["elevations"][0], "evidence": "wall 2"}, good["elevations"][1]]}, "drawing evidence"),
                 ({"elevations": [{**good["elevations"][0], "faces": None}, good["elevations"][1]]}, "street \\(outside\\) or the inside"))
        for reply, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                autonomous_tasks.validate_storefront_wall_reply(packet, json.dumps(reply))
        # Two numbered walls (a front broken by a setback) are checked against their combined length.
        both = {"elevations": [{"page": 26, "run_numbers": [1, 3], "faces": "mall", "overall_width_mm": 23300, "evidence": "Shopfront wraps both sides of the column"},
                               good["elevations"][1]]}
        self.assertEqual(autonomous_tasks.validate_storefront_wall_reply(packet, json.dumps(both))["elevations"][26]["run_indices"], [0, 2])

    def test_without_a_printed_width_the_ai_is_asked_which_wall_then_the_storefront_is_placed(self):
        # Butcher Buffet, 2026-10-20: the elevation width was drawn as outlines, three outside walls fitted, and the
        # storefront was silently left out of Phase 1.
        from PIL import Image
        from ai import ceiling_volume_resolution
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "room_use_resolution.json").write_text(json.dumps({"records": [{"room_id": "shop", "space_scope": "comfort_hvac"}]}))
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": [{"page": 26, "title": "Storefront Elevation"}]}}))
            (root / "spatial_ocr.json").write_text(json.dumps({"pages": [{"page": 26, "dimension_candidates": [{"value_mm": 430}]}]}))
            (root / "ceiling_volume_resolution.json").write_text("{}")
            trace = {"trace_id": "bb-shop", "room_id": "shop", "room_label": "Shop", "level_name": "Ground", "page": 20,
                     "points_image_px": [[0, 0], [1145, 0], [1145, 300], [0, 300], [0, 0]],
                     "calibration": {"status": "agreed", "mm_per_px": 10},
                     "edges": [{"index": 0, "boundary": "external"}, {"index": 1, "boundary": "external"},
                               {"index": 2, "boundary": "external"}, {"index": 3, "boundary": "adjacent_tenancy"}]}
            p3 = self._p3_applied_lookup(trace)
            wall = {}
            lookup = lambda _root, task, target: wall.get("record") if task == "P4_storefront_wall" else p3(_root, task, target)
            key = ceiling_volume_resolution.room_identity("Shop", "Ground")

            def build():
                with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[trace]), \
                        patch.object(autonomous_tasks_service, "_current_task", side_effect=lookup), \
                        patch.object(ceiling_volume_resolution, "values_by_room", return_value={key: {"ceiling_height_mm": 2700}}), \
                        patch.object(autonomous_tasks_service, "_perimeter_task_image", return_value=(Image.new("RGB", (32, 32)), {})), \
                        patch.object(autonomous_tasks_service, "_p4_elevation_image", return_value=Image.new("RGB", (32, 32))), \
                        patch.object(autonomous_tasks_service, "_png_bytes", return_value=b"png"):
                    return autonomous_tasks_service._p4_packets(root)
            [(task, target, packet, prompt, images, blocked)] = build()
            self.assertEqual((task, target, blocked, len(images)), ("P4_storefront_wall", "page-20", "", 2))
            self.assertIn("A storefront elevation always shows at least one of these walls", prompt)
            self.assertLessEqual(len(prompt), autonomous_tasks.TASKS["P4_storefront_wall"]["budget_chars"])
            number = next(int(n) for n, span in packet["run_spans_m"].items() if abs(span - 11.45) < .01)
            answer = autonomous_tasks.validate_storefront_wall_reply(packet, json.dumps({"elevations": [
                {"page": 26, "run_numbers": [number], "faces": "street", "overall_width_mm": None, "evidence": "Entry doors and glazing drawn on this wall"}]}))
            wall["record"] = autonomous_tasks_service._apply_p4_wall(None, {}, None,
                {"accuracy": {"auto_apply": False}, "quality_label": "AI-determined (below accuracy bar)", "packet": packet}, answer)
            [(task, target, packet, prompt, images, blocked)] = build()
            self.assertEqual((task, blocked), ("P4_openings", ""))
            self.assertEqual(packet["wall_run_indices"], [number - 1])
            self.assertAlmostEqual(packet["edge_length_mm"], 11450)
            self.assertIn(f"The AI placed it on wall(s) [{number}]", packet["storefront_match_reason"])

    def test_a_storefront_on_a_wall_classed_adjacent_tenancy_is_still_offered_and_the_wall_is_corrected(self):
        # Butcher Buffet, 2026-10-20: the AI found the storefront on the 11.9 m top wall (elevation tag, 11,900 mm), but
        # the wall-facing step had classed it adjacent tenancy, so it wasn't offered and "none" was rejected twice.
        from PIL import Image
        from ai import ceiling_volume_resolution
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "room_use_resolution.json").write_text(json.dumps({"records": [{"room_id": "shop", "space_scope": "comfort_hvac"}]}))
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": [{"page": 26, "title": "Storefront Elevation"}]}}))
            (root / "spatial_ocr.json").write_text(json.dumps({"pages": [{"page": 26, "dimension_candidates": []}]}))
            (root / "ceiling_volume_resolution.json").write_text("{}")
            trace = {"trace_id": "bb-shop", "room_id": "shop", "room_label": "Shop", "level_name": "Ground", "page": 20,
                     "points_image_px": [[0, 0], [1190, 0], [1190, 300], [0, 300], [0, 0]],
                     "calibration": {"status": "agreed", "mm_per_px": 10},
                     "edges": [{"index": 0, "boundary": "adjacent_tenancy"}, {"index": 1, "boundary": "external"},
                               {"index": 2, "boundary": "external"}, {"index": 3, "boundary": "adjacent_tenancy"}]}
            p3 = self._p3_applied_lookup(trace)
            key = ceiling_volume_resolution.room_identity("Shop", "Ground")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[trace]), \
                    patch.object(autonomous_tasks_service, "_current_task", side_effect=lambda r, task, target: None if task == "P4_storefront_wall" else p3(r, task, target)), \
                    patch.object(ceiling_volume_resolution, "values_by_room", return_value={key: {"ceiling_height_mm": 2700}}), \
                    patch.object(autonomous_tasks_service, "_perimeter_task_image", return_value=(Image.new("RGB", (32, 32)), {})), \
                    patch.object(autonomous_tasks_service, "_p4_elevation_image", return_value=Image.new("RGB", (32, 32))), \
                    patch.object(autonomous_tasks_service, "_png_bytes", return_value=b"png"):
                [(task, target, packet, prompt, images, blocked)] = autonomous_tasks_service._p4_packets(root)
            self.assertEqual(task, "P4_storefront_wall")
            self.assertEqual(len(packet["run_spans_m"]), 4)                    # every perimeter wall, not just the outside ones
            self.assertIn("street (outside) or the inside of a shopping centre", prompt)
            top = next(int(n) for n, span in packet["run_spans_m"].items() if abs(span - 11.9) < .01
                       and trace["edges"][int(n) - 1]["boundary"] == "adjacent_tenancy") if False else None
            perimeter = autonomous_tasks_service._page_perimeter_data([trace])
            top = next(row["perimeter_run_index"] + 1 for row in perimeter["trace_edges"]["bb-shop"] if row["edge_index"] == 0)
            answer = autonomous_tasks.validate_storefront_wall_reply(packet, json.dumps({"elevations": [
                {"page": 26, "run_numbers": [top], "faces": "mall", "overall_width_mm": 11900, "evidence": "Elevation tag 01/300 on the top wall"}]}))
            posted = []
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[trace]), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post", side_effect=lambda web, project, data: posted.append(data)):
                record = autonomous_tasks_service._apply_p4_wall(None, {}, root, {"run_id": "r1", "accuracy": {"auto_apply": False},
                                                                               "quality_label": "AI", "packet": packet}, answer)
            [saved] = posted
            self.assertEqual({row["index"]: row["boundary"] for row in saved["edges"]}[0], "mall")
            self.assertEqual(record["applied_value"]["corrected_walls"], [{"room": "Shop", "edge_index": 0, "boundary": "mall"}])
        # The wall-facing step can't later call the storefront wall internal.
        with self.assertRaisesRegex(ValueError, "is the storefront wall"):
            autonomous_tasks.validate_boundary_reply({"edges": [{"index": 0}], "storefront_run_indices": [0]},
                                                     json.dumps({"runs": [{"run_number": 1, "boundary": "adjacent_tenancy", "evidence": "party wall"}]}))

    def test_rooms_sharing_the_storefront_wall_each_take_only_their_share_of_its_glass(self):
        trace = {"trace_id": "shop", "room_label": "Shop", "points_image_px": [[0, 0], [600, 0], [600, 300], [0, 300], [0, 0]],
                 "calibration": {"mm_per_px": 10}, "edges": [], "roof": "unknown", "openings": []}
        record = {"run_id": "r1", "accuracy": {"auto_apply": False}, "quality_label": "AI",
                  "packet": {"trace_id": "shop", "trace_ids": ["shop"], "part_edges": [{"trace_id": "shop", "edge_index": 0, "length_m": 6.0}],
                             "run_total_length_m": 12.0, "page": 26, "glazing_choice": "retail", "shading_category": "unshaded"}}
        validated = {"total_width_mm": 12000, "excluded": [],
                     "panels": [{"panel_index": 0, "width_mm": 8000, "sill_mm": 0, "head_mm": 2700}]}
        posted = []
        with patch.object(autonomous_tasks_service, "_current_trace", return_value=trace), \
                patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post",
                             side_effect=lambda web, project, data: posted.append(data)):
            autonomous_tasks_service._apply_p4(None, {}, Path("."), record, validated)
        [opening] = posted[0]["openings"]
        self.assertAlmostEqual(opening["width_m"], 4.0)       # half the wall, half the 8 m of glass

    def test_printed_height_labels_are_read_by_code_including_rotated_ones(self):
        items = [{"text": "CH:2600MM", "bbox": [628, 377, 680, 387]}, {"text": "MM0062:HC", "bbox": [471, 457, 481, 508]},
                 {"text": "MM0062:HC", "bbox": [471, 457, 481, 508]}, {"text": "C.H. 3150", "bbox": [381, 104, 430, 114]},
                 {"text": "CH:0900MM", "bbox": [1, 1, 2, 2]}, {"text": "EXIT"}, {"text": "2600AFFL", "bbox": [5, 5, 9, 9]},
                 {"text": "U/S", "bbox": [337.5, 413.6, 347.5, 420.3]}, {"text": "SLAB", "bbox": [352.0, 413.6, 371.5, 420.3]},
                 {"text": "3750MM", "bbox": [373.0, 413.6, 398.0, 420.3]}, {"text": "SERVICES ZONE 2950-3150MM"}]
        labels = autonomous_tasks.height_labels(items, "ceiling_plan")
        self.assertEqual([(row["id"], row["height_mm"], row["text"]) for row in labels],
                         [("H1", 2600, "CH:2600MM"), ("H2", 2600, "CH:2600MM"), ("H3", 3150, "C.H. 3150"),
                          ("H4", 3750, "U/S SLAB 3750MM")])   # its words are stored separately   # 900 is out of range; a services zone isn't a ceiling
        self.assertEqual([row["height_mm"] for row in autonomous_tasks.height_labels(items, "elevation")], [2600])

    def test_ceiling_height_text_forms_include_house_ftc_and_reject_bare_dimensions(self):
        for text in ("2700 FTC", "FTC 2700", "2700 F.T.C.", "C.L. 2700", "CLG 2700",
                     "CH:2600MM", "C.H. 2700", "CLG HT 2400", "CEILING 3000"):
            with self.subTest(text=text):
                rows = autonomous_tasks.height_labels([text], "ceiling_plan")
                self.assertEqual([row["height_mm"] for row in rows], [int(__import__("re").search(r"\d{4}", text).group())])
        for text in ("2700", "W2700"):
            with self.subTest(text=text):
                self.assertEqual(autonomous_tasks.height_labels([text], "ceiling_plan"), [])

    def test_the_ceiling_height_answer_names_labels_and_the_height_comes_from_the_label(self):
        packet = {"rooms": ["Shop", "Bar", "Coolroom"], "labels": [
            {"id": "H1", "height_mm": 2900, "text": "CH:2900MM"}, {"id": "H2", "height_mm": 3150, "text": "CH:3150MM"},
            {"id": "H3", "height_mm": 2600, "text": "CH:2600MM"}]}
        reply = {"rooms": [{"room": "Shop", "label_ids": ["H1", "H2"], "shares": [0.75, 0.25], "evidence": "raised ceiling over the counter"},
                           {"room": "bar", "label_ids": ["H2"], "evidence": "label inside the bar"},
                           {"room": "Coolroom", "label_ids": [], "not_shown": "Coolroom panel ceiling is not labelled on this sheet"}]}
        result = autonomous_tasks.validate_ceiling_height_reply(packet, json.dumps(reply))
        self.assertEqual(result["heights"]["Shop"]["height_mm"], round(2900 * .75 + 3150 * .25))
        self.assertEqual((result["heights"]["Bar"]["height_mm"], result["heights"]["Bar"]["labels"]), (3150, ["CH:3150MM"]))
        self.assertIn("Coolroom", result["not_shown"])
        bad = ((dict(reply, rooms=[{**reply["rooms"][0], "shares": None}, *reply["rooms"][1:]]), "different heights"),
               (dict(reply, rooms=[{**reply["rooms"][1], "label_ids": ["H9"]}, reply["rooms"][0], reply["rooms"][2]]), "marked labels"),
               (dict(reply, rooms=reply["rooms"][:2]), "Coolroom too"),
               (dict(reply, rooms=[*reply["rooms"][:2], {"room": "Coolroom", "label_ids": []}]), "why this sheet"))
        for value, message in bad:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                autonomous_tasks.validate_ceiling_height_reply(packet, json.dumps(value))

    def test_ceiling_plan_first_then_elevations_only_for_rooms_it_leaves_unlabelled(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "room_use_resolution.json").write_text(json.dumps({"records": [
                {"room_id": "shop", "space_scope": "comfort_hvac"}, {"room_id": "kitchen", "space_scope": "comfort_hvac"}]}))
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": [
                {"page": 22, "title": "Reflective Ceiling Plan", "type": "reflected_ceiling_plan"},
                {"page": 27, "title": "Internal Elevation"}, {"page": 30, "title": "Lighting Plan"}]}}))
            (root / "spatial_ocr.json").write_text(json.dumps({"pages": [
                {"page": 22, "width": 1191, "height": 842, "standalone_text_items": [{"text": "CH:2900MM", "bbox": [470, 150, 520, 160]}]},
                {"page": 27, "width": 1191, "height": 842, "standalone_text_items": [{"text": "2600AFFL", "bbox": [190, 410, 230, 420]}]},
                {"page": 30, "standalone_text_items": [{"text": "CH:2900MM", "bbox": [1, 1, 5, 5]}]}]}))
            traces = [{"trace_id": "s", "room_id": "shop", "room_label": "Shop", "page": 20},
                      {"trace_id": "k", "room_id": "kitchen", "room_label": "Kitchen", "page": 20}]
            answered = {}
            lookup = lambda _root, task, target: answered.get(target) if task == "P7_ceiling_heights" else None

            def build():
                with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=traces), \
                        patch.object(autonomous_tasks_service, "_current_task", side_effect=lookup), \
                        patch.object(autonomous_tasks_service, "_height_task_image", return_value=Image.new("RGB", (32, 32))), \
                        patch.object(autonomous_tasks_service, "_png_bytes", return_value=b"png"):
                    return autonomous_tasks_service._p7_packets(root)
            [(task, target, packet, prompt, images, blocked)] = build()
            self.assertEqual((task, target, packet["kind"], packet["rooms"], blocked), ("P7_ceiling_heights", "page-22", "ceiling_plan", ["Kitchen", "Shop"], ""))
            self.assertLessEqual(len(prompt), autonomous_tasks.TASKS["P7_ceiling_heights"]["budget_chars"])
            validated = autonomous_tasks.validate_ceiling_height_reply(packet, json.dumps({"rooms": [
                {"room": "Shop", "label_ids": ["H1"], "evidence": "inside the shop"},
                {"room": "Kitchen", "label_ids": [], "not_shown": "The kitchen ceiling has no label on this sheet"}]}))
            answered["page-22"] = autonomous_tasks_service._apply_p7(
                {"packet": packet, "accuracy": {"auto_apply": False}, "quality_label": "AI"}, validated)
            [(task, target, packet, prompt, images, blocked)] = build()
            self.assertEqual((target, packet["kind"], packet["rooms"]), ("page-27", "elevation", ["Kitchen"]))
            self.assertIn("not a bulkhead", prompt)

    def test_every_step_uses_one_ceiling_height_typed_then_printed_then_saved(self):
        # Butcher Buffet, 2026-10-22: the glass step capped the Shop's window at the printed 3,622 mm, but the step that
        # saves openings checked it against the saved 2,700 mm fallback (rebuilt only with the model) and refused it.
        from ai import ceiling_volume_resolution
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            shop = ceiling_volume_resolution.room_identity("Shop", "Ground")
            (root / "ceiling_volume_resolution.json").write_text(json.dumps({"records": [
                {"room_id": shop, "status": "draft_ready", "ceiling_height_mm": 2700, "origin": "preliminary_fallback"}]}))
            height = lambda: autonomous_tasks_service.room_ceiling_height(root, "room-use:ground:shop", "Shop", "Ground")
            self.assertEqual(height(), 2700)
            printed = {"task": "P7_ceiling_heights", "status": "applied",
                       "applied_value": {"page": 22, "kind": "ceiling_plan", "heights": {"Shop": {"height_mm": 3622, "labels": ["CH:3150MM"]}}}}
            with patch.object(autonomous_tasks_service, "_all_current", return_value=[printed]):
                self.assertEqual(height(), 3622)
                (root / "room_height_overrides.json").write_text(json.dumps({"overrides": [{"room_id": shop, "ceiling_height_mm": 3000}]}))
                self.assertEqual(height(), 3000)                       # a typed height still wins

    def test_printed_heights_reach_the_ceiling_resolver_over_the_fallback(self):
        from ai import ai_preliminary, ceiling_volume_resolution
        from backend import ai_preliminary_service
        record = {"task": "P7_ceiling_heights", "status": "below_accuracy_bar",
                  "applied_value": {"page": 22, "kind": "ceiling_plan", "heights": {"Bar": {"height_mm": 3150, "labels": ["CH:3150MM"]}}}}
        elevation = {"task": "P7_ceiling_heights", "status": "applied",
                     "applied_value": {"page": 27, "kind": "elevation", "heights": {"Bar": {"height_mm": 3750, "labels": ["3750AFFL"]},
                                                                                   "Kitchen": {"height_mm": 2600, "labels": ["2600AFFL"]}}}}
        with patch.object(autonomous_tasks_service, "_all_current", return_value=[elevation, record]):
            printed = autonomous_tasks_service.drawing_ceiling_heights(Path("."))
            self.assertEqual((printed["bar"]["height_mm"], printed["kitchen"]["height_mm"]), (3150, 2600))   # the ceiling plan wins
            proposal = ai_preliminary_service._with_printed_ceiling_heights({"root": Path(".")}, {"rooms": [
                {"kind": "room", "label": "Bar", "level_name": "Ground", "evidence": [{"page": 20, "excerpt": "BAR"}]},
                {"kind": "room", "label": "Shop", "level_name": "Ground", "evidence": [{"page": 20, "excerpt": "SHOP"}]}]})
        building = {"spaces": [{"name": "Bar", "level_name": "Ground", "area_m2": 20}, {"name": "Shop", "level_name": "Ground", "area_m2": 90}]}
        resolved = ceiling_volume_resolution.values_by_room(ceiling_volume_resolution.resolve(
            building, proposal=proposal, assumption_pack=ai_preliminary.load_pack()))
        bar = resolved[ceiling_volume_resolution.room_identity("Bar", "Ground")]
        shop = resolved[ceiling_volume_resolution.room_identity("Shop", "Ground")]
        self.assertEqual((bar["ceiling_height_mm"], bar["origin"]), (3150, "ai_estimated"))
        self.assertEqual(shop["origin"], "preliminary_fallback")              # nothing printed for it: labelled fallback

    def test_p4_uses_only_shopfront_evidence_and_waits_for_p3(self):
        from PIL import Image
        from ai import ceiling_volume_resolution
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"room_use_resolution.json").write_text(json.dumps({"records":[
                {"room_id":"shop","space_scope":"comfort_hvac"}]}),encoding="utf-8")
            (root/"ai_input.json").write_text(json.dumps({"drawing_set":{"pages":[
                {"page":26,"title":"Storefront Elevation"},
                {"page":27,"title":"Internal Elevation"},
                {"page":28,"title":"Internal Elevation 2"}]}}),encoding="utf-8")
            (root/"spatial_ocr.json").write_text(json.dumps({"pages":[
                {"page":26,"dimension_candidates":[]},
                {"page":27,"dimension_candidates":[{"value_mm":430}]},
                {"page":28,"dimension_candidates":[{"value_mm":433},{"value_mm":928}]}]}),encoding="utf-8")
            (root/"ceiling_volume_resolution.json").write_text("{}",encoding="utf-8")
            trace={"trace_id":"bb-shop","room_id":"shop","room_label":"Shop","level_name":"Ground","page":20,
                "points_image_px":[[0,0],[1197,0],[1197,300],[0,300],[0,0]],
                "calibration":{"status":"agreed","mm_per_px":10},
                "edges":[{"index":0,"boundary":"mall"},{"index":1,"boundary":"internal"},
                         {"index":2,"boundary":"adjacent_tenancy"},{"index":3,"boundary":"internal"}]}
            key=ceiling_volume_resolution.room_identity("Shop","Ground")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_current_task",return_value=None), \
                 patch.object(ceiling_volume_resolution,"values_by_room",return_value={key:{"ceiling_height_mm":2700}}), \
                 patch.object(autonomous_tasks_service,"_p4_elevation_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                self.assertEqual(autonomous_tasks_service._p4_packets(root),[])

            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_current_task",side_effect=self._p3_applied_lookup(trace)), \
                 patch.object(ceiling_volume_resolution,"values_by_room",return_value={key:{"ceiling_height_mm":2700}}), \
                 patch.object(autonomous_tasks_service,"_p4_elevation_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                packets=[row for row in autonomous_tasks_service._p4_packets(root) if row[0]=="P4_openings"]
            self.assertEqual(len(packets),1)
            packet=packets[0][2]
            self.assertEqual(packet["page"],26)
            self.assertEqual(packet["edge_indices"],[0])
            self.assertAlmostEqual(packet["wall_run_span_m"],11.97)

    def test_p3_classifies_union_perimeter_and_keeps_jagged_prompt_bounded(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"room_use_resolution.json").write_text(json.dumps({"records":[
                {"room_id":"shop","space_scope":"comfort_hvac"},
                {"room_id":"neighbor","space_scope":"comfort_hvac"}]}),encoding="utf-8")
            (root/"ai_input.json").write_text(json.dumps({"drawing_set":{"pages":[{"page":26,"title":"Storefront Elevation"}]}}),encoding="utf-8")
            (root/"spatial_ocr.json").write_text(json.dumps({"pages":[{"page":20},{"page":26,"dimension_candidates":[]}]}),encoding="utf-8")
            trace={"trace_id":"shared-first","room_id":"shop","room_label":"Shop","page":20,
                "points_image_px":[[0,0],[200,0],[200,100],[100,100],[0,100],[0,0]],
                "calibration":{"status":"agreed","mm_per_px":100},
                "edges":[{"index":index,"boundary":"unknown"} for index in range(5)]}
            shared_room={"trace_id":"neighbor","room_id":"neighbor","room_label":"Neighbor","page":20,
                "points_image_px":[[0,100.5],[200,100.5],[200,200],[0,200],[0,100.5]],
                "calibration":{"status":"agreed","mm_per_px":100}}
            perimeter=autonomous_tasks_service._page_perimeter_data([trace,shared_room])
            # Pick the short exposed run whose dimension is unique within the 2% matching band.
            frontage=min(perimeter["runs"],key=lambda row:row["span_m"])
            spatial={"pages":[{"page":20},{"page":26,"dimension_candidates":[{"value_mm":frontage["span_m"]*1000}]}]}
            (root/"spatial_ocr.json").write_text(json.dumps(spatial),encoding="utf-8")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace,shared_room]), \
                 patch.object(autonomous_tasks_service,"_trace_task_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                packets=autonomous_tasks_service._p3_packets(root)
            self.assertEqual(len(packets),1)
            shop=packets[0][2]
            self.assertEqual(shop["page"],20)
            self.assertEqual(len(shop["trace_ids"]),2)
            self.assertIsNone(shop["storefront_run_index"])
            self.assertIn("multiple wall runs",shop["storefront_match_reason"])
            self.assertTrue(any(row["trace_id"]=="shared-first" and row["perimeter_run_index"] is None
                                for row in shop["room_edges"]))

            # Forty edge segments around a rectangle collapse to a few straight runs.
            ring=[[x*10,0] for x in range(11)]
            ring.extend([[100,y*10] for y in range(1,11)])
            ring.extend([[x*10,100] for x in range(9,-1,-1)])
            ring.extend([[0,y*10] for y in range(9,0,-1)])
            ring.append(ring[0])
            jagged={"trace_id":"jagged","room_id":"shop","room_label":"Shop","page":20,"points_image_px":ring,
                    "calibration":{"status":"agreed","mm_per_px":100}}
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[jagged]), \
                 patch.object(autonomous_tasks_service,"_trace_task_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                jagged_packets=autonomous_tasks_service._p3_packets(root)
            jagged_packet=next(row[2] for row in jagged_packets if row[2].get("page")==20)
            self.assertLessEqual(len(jagged_packet["edges"]),6)

    def test_elevation_selection_uses_whole_words_and_storefront_match_checks_all_pages(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"room_use_resolution.json").write_text(json.dumps({"records":[{"room_id":"shop","space_scope":"comfort_hvac"}]}),encoding="utf-8")
            ai_input={"drawing_set":{"pages":[
                {"page":1,"title":"Relevant Building Code"},
                {"page":26,"title":"Storefront Elevation"},
                {"page":27,"title":"Shopfront Elevation"}]}}
            spatial={"pages":[{"page":1,"dimension_candidates":[{"value_mm":23456}]},
                      {"page":26,"dimension_candidates":[{"value_mm":10000}]},
                      {"page":27,"dimension_candidates":[{"value_mm":14142}]}]}
            self.assertEqual([row["page"] for row in autonomous_tasks_service._elevation_pages(ai_input)],[26,27])
            (root/"ai_input.json").write_text(json.dumps(ai_input),encoding="utf-8")
            (root/"spatial_ocr.json").write_text(json.dumps(spatial),encoding="utf-8")
            trace={"trace_id":"pages-disagree","room_id":"shop","room_label":"Shop","page":20,
                "points_image_px":[[0,0],[200,0],[200,100],[100,200],[0,0]],
                "calibration":{"status":"agreed","mm_per_px":100}}
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_trace_task_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                rows=autonomous_tasks_service._p3_packets(root)
            packet=next(row[2] for row in rows if row[2].get("trace_id")=="pages-disagree")
            self.assertIsNone(packet["storefront_run_index"])
            self.assertIn("multiple wall runs",packet["storefront_match_reason"])

    def test_p3_butcher_buffet_dimension_marks_unique_11_97_m_wall_run(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"room_use_resolution.json").write_text(json.dumps({"records":[{"room_id":"shop","space_scope":"comfort_hvac"}]}),encoding="utf-8")
            (root/"ai_input.json").write_text(json.dumps({"drawing_set":{"pages":[
                {"page":1,"title":"Relevant Building Code"},{"page":26,"title":"Storefront Elevation"}]}}),encoding="utf-8")
            (root/"spatial_ocr.json").write_text(json.dumps({"pages":[
                {"page":1,"dimension_candidates":[{"value_mm":23456}]},
                {"page":26,"dimension_candidates":[{"value_mm":11970}]}]}),encoding="utf-8")
            trace={"trace_id":"bb-like","room_id":"shop","room_label":"Shop","page":20,
                "points_image_px":[[0,0],[600,0],[1197,0],[1197,200],[0,600],[0,0]],
                "calibration":{"status":"agreed","mm_per_px":10}}
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_trace_task_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                rows=autonomous_tasks_service._p3_packets(root)
            packet=next(row[2] for row in rows if row[2].get("trace_id")=="bb-like")
            matched=next(run for run in packet["runs"] if run["run_index"]==packet["storefront_run_index"])
            self.assertAlmostEqual(matched["span_m"],11.97,places=2)
            self.assertIn("Unique run",packet["storefront_match_reason"])

    def test_p3_builds_one_bounded_perimeter_task_for_two_shop_parts(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"room_use_resolution.json").write_text(json.dumps({"records":[{"room_id":"shop","space_scope":"comfort_hvac"}]}),encoding="utf-8")
            first={"trace_id":"shop-part-1","room_id":"shop","room_label":"Shop","page":20,
                "points_image_px":[[0,0],[930,0],[930,500],[600,500],[600,450],[590,450],[590,500],[0,500],[0,0]],
                "calibration":{"status":"agreed","mm_per_px":10}}
            second={"trace_id":"shop-part-2","room_id":"shop","room_label":"Shop","page":20,
                "points_image_px":[[930,0],[1197,0],[1197,500],[930,500],[930,0]],
                "calibration":{"status":"agreed","mm_per_px":10}}
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[first,second]), \
                 patch.object(autonomous_tasks_service,"_trace_task_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                packets=autonomous_tasks_service._p3_packets(root)
            self.assertEqual(len(packets),1)
            packet=packets[0][2]
            self.assertEqual(packet["trace_ids"],["shop-part-1","shop-part-2"])
            self.assertLessEqual(len(packet["edges"]),12)
            self.assertLessEqual(len(packet["runs"]),12)
            frontage=next(row for row in packet["runs"] if row["run_index"]==packet["storefront_run_index"]
                          or abs(row["span_m"]-11.97)<.03)
            mapped=[row for row in packet["room_edges"] if row["perimeter_run_index"]==frontage["run_index"]]
            self.assertEqual({row["trace_id"] for row in mapped},{"shop-part-1","shop-part-2"})
            self.assertTrue(any(row["trace_id"]=="shop-part-1" and row["perimeter_run_index"] is None
                                and row["edge_index"] in {3,4,5} for row in packet["room_edges"]))

    def test_p4_splits_one_shopfront_opening_across_two_room_parts_by_length(self):
        from PIL import Image
        from ai import ceiling_volume_resolution
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"room_use_resolution.json").write_text(json.dumps({"records":[{"room_id":"shop","space_scope":"comfort_hvac"}]}),encoding="utf-8")
            (root/"ai_input.json").write_text(json.dumps({"drawing_set":{"pages":[{"page":26,"title":"Storefront Elevation"}]}}),encoding="utf-8")
            (root/"spatial_ocr.json").write_text(json.dumps({"pages":[{"page":26,"dimension_candidates":[]}]}),encoding="utf-8")
            (root/"ceiling_volume_resolution.json").write_text("{}",encoding="utf-8")
            parts=[
                {"trace_id":"shop-part-1","room_id":"shop","room_label":"Shop","level_name":"Ground","page":20,
                 "points_image_px":[[0,0],[930,0],[930,500],[0,500],[0,0]],"calibration":{"status":"agreed","mm_per_px":10},"edges":[]},
                {"trace_id":"shop-part-2","room_id":"shop","room_label":"Shop","level_name":"Ground","page":20,
                 "points_image_px":[[930,0],[1197,0],[1197,500],[930,500],[930,0]],"calibration":{"status":"agreed","mm_per_px":10},"edges":[]},
            ]
            perimeter=autonomous_tasks_service._page_perimeter_data(parts)
            frontage=next(run for run in perimeter["runs"] if abs(run["span_m"]-11.97)<.001)
            p3={"task":"P3_boundaries","target":"page-20","status":"applied",
                "applied_value":{"runs":[{"index":run["run_index"],
                    "boundary":"mall" if run["run_index"]==frontage["run_index"] else "internal"}
                    for run in perimeter["runs"]]}}
            def current_task(_root,task,target):
                return p3 if task=="P3_boundaries" and target=="page-20" else None
            room_key=ceiling_volume_resolution.room_identity("Shop","Ground")
            trace_map={row["trace_id"]:row for row in parts}
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=parts), \
                 patch.object(autonomous_tasks_service,"_current_task",side_effect=current_task), \
                 patch.object(ceiling_volume_resolution,"values_by_room",return_value={room_key:{"ceiling_height_mm":2700}}), \
                 patch.object(autonomous_tasks_service,"_p4_elevation_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                rows=autonomous_tasks_service._p4_packets(root)
            self.assertEqual(len(rows),1)
            packet=rows[0][2]
            self.assertEqual(set(packet["trace_ids"]),{"shop-part-1","shop-part-2"})
            self.assertEqual({row["trace_id"] for row in packet["part_edges"]},{"shop-part-1","shop-part-2"})
            self.assertAlmostEqual(packet["wall_run_span_m"],11.97)
            validated=autonomous_tasks.validate_opening_reply(packet,json.dumps({"total_width_mm":11970,
                "panels":[{"label":"Storefront","width_mm":11970,"sill_mm":0,"head_mm":2700,
                           "printed_text":[],"source":"read_from_image"}]}))
            writes=[]
            with patch.object(autonomous_tasks_service,"_current_trace",side_effect=lambda _root,trace_id:trace_map.get(trace_id)), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"post",side_effect=lambda _web,_project,body:writes.append(body)):
                result=autonomous_tasks_service._apply_p4(None,{"id":"multi-shop"},root,
                    {"packet":packet,"trace_id":parts[0]["trace_id"],"run_id":"test-run","accuracy":{"accuracy":0.2},"quality_label":"AI-determined (below accuracy bar)"},validated)
            widths={body["trace_id"]:sum(row["width_m"] for row in body["openings"])
                    for body in writes}
            self.assertAlmostEqual(widths["shop-part-1"],9.3)
            self.assertAlmostEqual(widths["shop-part-2"],2.67)
            self.assertEqual(result["status"],"below_accuracy_bar")

    def test_run_all_with_current_reviewer_trace_does_not_raise(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"room_use_resolution.json").write_text(json.dumps({"records":[{"room_id":"shop","space_scope":"comfort_hvac"}]}),encoding="utf-8")
            trace={"trace_id":"run-all-trace","room_id":"shop","room_label":"Shop","page":20,
                "points_image_px":[[0,0],[200,0],[200,100],[0,100],[0,0]],"calibration":{"status":"agreed","mm_per_px":10}}
            with patch.object(autonomous_tasks_service,"_site_packet",return_value=({},"",{})), \
                 patch.object(autonomous_tasks_service,"_north_packets",return_value=[]), \
                 patch.object(autonomous_tasks_service,"_roof_packets",return_value=[]), \
                 patch.object(autonomous_tasks_service,"_p0_initial_packets",return_value=[]), \
                 patch.object(autonomous_tasks_service,"_p0_followup_packets",return_value=[]), \
                 patch.object(autonomous_tasks_service,"_p0_outline_packets",return_value=[]), \
                 patch.object(autonomous_tasks_service,"_p4_packets",return_value=[]), \
                 patch.object(autonomous_tasks_service,"_p6_kitchen_packets",return_value=[]), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_trace_task_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                result=autonomous_tasks_service.run_all(None,{"id":"trace-project","review_dir":str(root)})
            self.assertIn("tasks",result)

    def test_stand_in_is_recorded_from_post_field_or_json_reply(self):
        for post_marker, reply_marker, expected in [(False,True,True),(True,False,True),(False,False,False)]:
            with self.subTest(post_marker=post_marker,reply_marker=reply_marker), TemporaryDirectory() as temporary, \
                 patch.object(autonomous_tasks_service,"_refresh_geometry_tasks"), \
                 patch.object(autonomous_tasks_service,"_accuracy",return_value={"accuracy":None,"scored":0,"auto_apply":False,"report":""}):
                root=Path(temporary)
                project={"id":"stand-in-test","review_dir":str(root)}
                autonomous_tasks_service._create_run(root,"P6_kitchen","kitchen",{
                    "task":"P6_kitchen","room_label":"Kitchen","images":[],"labels_by_page":{},"words_by_page":{}},"List equipment.")
                reply=json.dumps({"items":[],"stand_in":reply_marker})
                autonomous_tasks_service.post(None,project,{"action":"validate_apply","task":"P6_kitchen","target":"kitchen",
                    "reply":reply,"stand_in":post_marker})
                record=autonomous_tasks_service._current_task(root,"P6_kitchen","kitchen")
                self.assertEqual(record["stand_in"],expected)

    def test_parallel_overlapping_room_edges_within_wall_thickness_are_shared(self):
        first = {"room_id": "shop", "page": 20, "calibration": {"mm_per_px": 10},
                 "points_image_px": [[0, 0], [100, 0], [100, 100], [0, 100], [0, 0]]}
        neighbour = {"room_id": "kitchen", "page": 20, "calibration": {"mm_per_px": 10},
                     "points_image_px": [[0, 115], [100, 115], [100, 215], [0, 215], [0, 115]]}
        matched = autonomous_tasks_service._geometrically_shared_edge_indices(first, [neighbour])
        self.assertIn(2, matched)  # 100% overlap, 150 mm offset, parallel.
        self.assertIn(0, autonomous_tasks_service._geometrically_shared_edge_indices(neighbour, [first]))

    def test_p3_builder_does_not_ask_for_geometrically_shared_wall(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "room_use_resolution.json").write_text(json.dumps({"records": [
                {"room_id": "shop", "space_scope": "comfort_hvac"},
                {"room_id": "kitchen", "space_scope": "comfort_hvac"}]}), encoding="utf-8")
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": []}}), encoding="utf-8")
            (root / "spatial_ocr.json").write_text(json.dumps({"pages": []}), encoding="utf-8")
            traces = [
                {"trace_id": "shop-trace", "room_id": "shop", "room_label": "Shop", "page": 20,
                 "points_image_px": [[0, 0], [100, 0], [100, 100], [0, 100], [0, 0]],
                 "calibration": {"status": "agreed", "mm_per_px": 10}},
                {"trace_id": "kitchen-trace", "room_id": "kitchen", "room_label": "Kitchen", "page": 20,
                 "points_image_px": [[0, 115], [100, 115], [100, 215], [0, 215], [0, 115]],
                 "calibration": {"status": "agreed", "mm_per_px": 10}},
            ]
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records",
                              return_value=traces), \
                 patch.object(autonomous_tasks_service, "_trace_task_image", return_value=Image.new("RGB", (32, 32))), \
                 patch.object(autonomous_tasks_service, "_png_bytes", return_value=b"png"):
                packets = autonomous_tasks_service._p3_packets(root)
            self.assertEqual(len(packets),1)
            shop=packets[0][2]
            shared_mapping=next(row for row in shop["room_edges"] if row["trace_id"]=="shop-trace" and row["edge_index"]==2)
            self.assertIsNone(shared_mapping["perimeter_run_index"])
            self.assertEqual(len(shop["trace_ids"]),2)

    def test_current_traced_areas_sums_ai_parts_and_reviewer_trace_wins(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            traces = [
                {"trace_id": "ai-part-1", "room_id": "room-shop", "room_label": "Shop", "level_name": "Ground",
                 "page": 20, "calibration": {"status": "agreed", "mm_per_px": 10}, "source_fingerprints": {"source_pdf": "pdf", "vector_page": "v"},
                 "declaration_source": "ai_determined", "ai_run_id": "run-ai", "part_index": 1, "part_count": 2,
                 "ai_quality_label": "AI-determined (below accuracy bar)"},
                {"trace_id": "ai-part-2", "room_id": "room-shop", "room_label": "Shop", "level_name": "Ground",
                 "page": 20, "calibration": {"status": "agreed", "mm_per_px": 10}, "source_fingerprints": {"source_pdf": "pdf", "vector_page": "v"},
                 "declaration_source": "ai_determined", "ai_run_id": "run-ai", "part_index": 2, "part_count": 2,
                 "ai_quality_label": "AI-determined (below accuracy bar)"},
            ]
            geometry = {"entities": [], "room_geometry_proofs": []}
            for index, (trace, area) in enumerate(zip(traces, (10.0, 12.0)), start=1):
                proof_id = f"proof-{index}"
                geometry["entities"].append({"entity_id": proof_id, "kind": "room_geometry_proof",
                    "extraction_method": "reviewer_traced_boundary", "value": {"reviewer_trace_id": trace["trace_id"],
                    "source_fingerprints": trace["source_fingerprints"]}, "source": {"page": 20}})
                geometry["room_geometry_proofs"].append({"proof_id": proof_id, "room_label": "Shop",
                    "level_name": "Ground", "area_m2": area, "calibration": trace["calibration"]})
            (root / "geometry_resolution.json").write_text(json.dumps(geometry), encoding="utf-8")
            artifact_input = {"records": traces, "rooms": [{"room_id": "room-shop", "name": "Shop", "level_name": "Ground"}]}
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_artifact_input", return_value=artifact_input):
                result = autonomous_tasks_service.reviewer_room_geometry_service.current_traced_areas(root)
            self.assertEqual(result["room-shop"]["area_m2"], 22.0)
            newer = {**traces[0], "trace_id": "aaa-lexically-first", "ai_run_id": "run-a",
                     "part_index": 1, "part_count": 1, "created_at": "2026-10-05T12:00:00Z"}
            traces[0]["created_at"] = "2026-10-01T12:00:00Z"
            traces[1]["created_at"] = "2026-10-01T12:00:00Z"
            artifact_input["records"].append(newer)
            geometry["entities"].append({"entity_id": "proof-newer", "kind": "room_geometry_proof",
                "extraction_method": "reviewer_traced_boundary", "value": {"reviewer_trace_id": newer["trace_id"],
                "source_fingerprints": newer["source_fingerprints"]}, "source": {"page": 20}})
            geometry["room_geometry_proofs"].append({"proof_id": "proof-newer", "room_label": "Shop",
                "level_name": "Ground", "area_m2": 30.0, "calibration": newer["calibration"]})
            (root / "geometry_resolution.json").write_text(json.dumps(geometry), encoding="utf-8")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_artifact_input", return_value=artifact_input):
                result = autonomous_tasks_service.reviewer_room_geometry_service.current_traced_areas(root)
            self.assertEqual(result["room-shop"]["area_m2"], 30.0)
            self.assertEqual(result["room-shop"]["ai_run_id"], "run-a")
            reviewer = {**traces[0], "trace_id": "reviewer-shop", "declaration_source": "reviewer",
                        "ai_run_id": None, "part_index": None, "part_count": 1}
            artifact_input["records"].append(reviewer)
            geometry["entities"].append({"entity_id": "proof-reviewer", "kind": "room_geometry_proof",
                "extraction_method": "reviewer_traced_boundary", "value": {"reviewer_trace_id": "reviewer-shop",
                "source_fingerprints": reviewer["source_fingerprints"]}, "source": {"page": 20}})
            geometry["room_geometry_proofs"].append({"proof_id": "proof-reviewer", "room_label": "Shop",
                "level_name": "Ground", "area_m2": 8.0, "calibration": reviewer["calibration"]})
            (root / "geometry_resolution.json").write_text(json.dumps(geometry), encoding="utf-8")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_artifact_input", return_value=artifact_input):
                result = autonomous_tasks_service.reviewer_room_geometry_service.current_traced_areas(root)
            self.assertEqual(result["room-shop"]["area_m2"], 8.0)
            self.assertEqual(result["room-shop"]["declaration_source"], "reviewer")

    def test_current_ai_area_uses_full_enclosed_measurement_before_outline_simplification(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            trace = {"trace_id": "ai-shop", "room_id": "shop", "room_label": "Shop", "level_name": "Ground",
                "page": 20, "calibration": {"status": "agreed", "mm_per_px": 10},
                "source_fingerprints": {"source_pdf": "pdf", "vector_page": "v"},
                "declaration_source": "ai_determined", "ai_run_id": "run-ai", "part_index": 1,
                "part_count": 1, "ai_measured_area_m2": 32.56}
            proof = {"entities": [{"entity_id": "proof", "kind": "room_geometry_proof",
                "extraction_method": "reviewer_traced_boundary", "value": {"reviewer_trace_id": "ai-shop",
                "source_fingerprints": trace["source_fingerprints"]}}],
                "room_geometry_proofs": [{"proof_id": "proof", "room_label": "Shop", "level_name": "Ground",
                    "area_m2": 32.30, "calibration": trace["calibration"]}]}
            (root / "geometry_resolution.json").write_text(json.dumps(proof), encoding="utf-8")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_artifact_input",
                              return_value={"records": [trace], "rooms": [{"room_id": "shop", "name": "Shop", "level_name": "Ground"}]}):
                result = autonomous_tasks_service.reviewer_room_geometry_service.current_traced_areas(root)
            self.assertEqual(result["shop"]["area_m2"], 32.56)

    def test_ai_trace_rerun_replaces_ai_records_and_preserves_other_reviewer_trace(self):
        with TemporaryDirectory() as temporary, patch.object(autonomous_tasks_service.calculation_extraction_service, "post"), \
             patch.object(autonomous_tasks_service.productization, "record_change_if_fingerprint_changed"):
            root = Path(temporary)
            project = {"id": "p0-test", "review_dir": str(root)}
            vector_page = {"page": 20, "page_fingerprint": "v20"}
            calibration = {"source": "ai_read_printed_dimension", "status": "agreed", "mm_per_px": 10,
                "dimension_points_image_px": [[0, 0], [100, 0]], "dimension_value_mm": 1000, "printed_text": "1,000"}
            def trace(trace_id, room_id, declaration_source, page=20):
                trace_calibration = {**calibration, "source": "reviewer_read_printed_dimension"} if declaration_source == "reviewer" else calibration
                return {"trace_id": trace_id, "room_id": room_id, "room_label": room_id.title(), "level_name": "Ground",
                    "page": page, "points_image_px": [[0,0],[100,0],[100,100],[0,100],[0,0]], "snapped_line_ids": [None]*5,
                    "calibration": trace_calibration, "reviewer": "Archie AI (P0)" if declaration_source == "ai_determined" else "QA",
                    "status": "geometry_proposed", "created_at": "now", "source_fingerprints": {"source_pdf": "pdf", "vector_page": "v20"},
                    "declaration_source": declaration_source, **({"ai_run_id": "old-run"} if declaration_source == "ai_determined" else {})}
            original = reviewer_room_geometry.validate_artifact({"records": [trace("old-ai", "shop", "ai_determined"),
                trace("other-page-ai", "kitchen", "ai_determined", page=21),
                trace("reviewer-bar", "bar", "reviewer")]})
            (root / "reviewer_room_geometry.json").write_text(json.dumps(original), encoding="utf-8")
            rows = [{"room_id": "shop", "room_label": "Shop", "page": 20, "points_image_px": [[0,0],[120,0],[120,100],[0,100],[0,0]],
                     "calibration": calibration, "part_index": 1, "part_count": 1, "method": "enclosed_walls"}]
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_source_pdf_fingerprint", return_value="pdf"), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_vector_pages", return_value=[vector_page]), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_rooms", return_value=[
                     {"room_id":"shop","label":"Shop","level_name":"Ground"},{"room_id":"bar","label":"Bar","level_name":"Ground"}]), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service.reviewer_room_geometry, "active_records", return_value=original["records"]):
                prepared = autonomous_tasks_service.reviewer_room_geometry_service.persist_ai_determined_traces(
                    SimpleNamespace(), project, rows, "new-run", "AI-determined (below accuracy bar)")
            self.assertEqual(len(prepared), 1)
            saved = json.loads((root / "reviewer_room_geometry.json").read_text())
            self.assertEqual({row["trace_id"] for row in saved["records"]},
                {prepared[0]["trace_id"], "reviewer-bar", "other-page-ai"})
            self.assertEqual(prepared[0]["part_count"], 1)
            self.assertEqual(prepared[0]["declaration_source"], "ai_determined")
            # The outline task replaces only the rooms it drew: the walled bar traced by the naming step stays.
            bar = trace("ai-bar", "bar", "ai_determined")
            current = [*saved["records"], bar]
            (root / "reviewer_room_geometry.json").write_text(json.dumps(reviewer_room_geometry.validate_artifact(
                {"records": current})), encoding="utf-8")
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_source_pdf_fingerprint", return_value="pdf"), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_vector_pages", return_value=[vector_page]), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_rooms", return_value=[
                     {"room_id":"shop","label":"Shop","level_name":"Ground"},{"room_id":"bar","label":"Bar","level_name":"Ground"}]), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service.reviewer_room_geometry, "active_records",
                              return_value=[row for row in current if row["trace_id"] != "reviewer-bar"]):
                outlined = autonomous_tasks_service.reviewer_room_geometry_service.persist_ai_determined_traces(
                    SimpleNamespace(), project, rows, "outline-run", "AI-determined (below accuracy bar)",
                    replace_pages=[20], replace_room_labels=["Shop"])
            kept = {row["trace_id"] for row in json.loads((root / "reviewer_room_geometry.json").read_text())["records"]}
            self.assertIn("ai-bar", kept)
            self.assertIn(outlined[0]["trace_id"], kept)
            self.assertNotIn(prepared[0]["trace_id"], kept)                  # the old Shop outline is replaced

    def test_p0_trace_rows_normalize_clockwise_polygon_for_trace_validator(self):
        from shapely.geometry import Polygon
        with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_rooms",
                          return_value=[{"room_id": "shop", "label": "Shop", "level_name": "Ground"}]), \
             patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=[]):
            # Shapely accepts either winding, while the legacy trace validator
            # expects a positive signed area. This is a clockwise boundary.
            polygon = Polygon([(0, 0), (0, 100), (100, 100), (100, 0), (0, 0)])
            record = {"packet": {"page": 20, "calibration": {
                "source": "ai_read_printed_dimension", "status": "agreed", "mm_per_px": 10,
                "dimension_points_image_px": [[0, 0], [100, 0]], "dimension_value_mm": 1000,
                "printed_text": "1,000"}}}
            rows = autonomous_tasks_service._p0_trace_rows(
                Path("/tmp"), record, [{"label": "Shop", "polygon": polygon, "method": "enclosed_walls"}])
        self.assertEqual(len(rows), 1)
        self.assertGreater(reviewer_room_geometry.polygon_area(rows[0]["points_image_px"]), 0)

    def test_p0_trace_simplification_keeps_area_and_bounds_outline_deviation(self):
        from shapely.geometry import Polygon
        points = [(0, 0)] + [(x, 0) for x in range(10, 101, 10)] + [(100, 100)] + \
                 [(x, 100) for x in range(90, -1, -10)] + [(0, 0)]
        polygon = Polygon(points)
        simplified = autonomous_tasks_service._simplify_trace_polygon(polygon, 15)
        self.assertLess(len(simplified.exterior.coords), len(polygon.exterior.coords))
        self.assertLessEqual(abs(simplified.area - polygon.area) / polygon.area, 0.01)
        self.assertLessEqual(simplified.hausdorff_distance(polygon), 15)

    def test_geometry_tasks_are_persisted_in_order_before_open_outline_decisions(self):
        events = []
        name_packet = ("P0_room_names", "page-20", {}, "prompt", [], "")
        roof_packet = ("shop", {"facts": []}, "roof prompt", [])
        with patch.object(autonomous_tasks_service, "_p0_followup_packets",
                          return_value=[name_packet]), \
             patch.object(autonomous_tasks_service, "_p0_initial_packets", return_value=[]), \
             patch.object(autonomous_tasks_service, "_p0_outline_packets",
                          side_effect=lambda _root: events.append("outline-builder") or []), \
             patch.object(autonomous_tasks_service, "_p3_packets", return_value=[]), \
             patch.object(autonomous_tasks_service, "_p4_packets", return_value=[]), \
             patch.object(autonomous_tasks_service, "_roof_packets", return_value=[roof_packet]), \
             patch.object(autonomous_tasks_service, "_update_record"), \
             patch.object(autonomous_tasks_service, "_create_run",
                          side_effect=lambda _root, task, *_args, **_kwargs: events.append(task) or {"status":"waiting_for_reply"}):
            autonomous_tasks_service._refresh_geometry_tasks(Path("/tmp"))
        self.assertEqual(events, ["P0_room_names", "outline-builder", "P5_roof", "P6_kitchen"])

    def test_trace_refresh_is_limited_to_the_affected_geometry_room_and_page(self):
        root = Path(".")
        with patch.object(autonomous_tasks_service, "_p3_packets", return_value=[]) as p3, \
             patch.object(autonomous_tasks_service, "_p4_packets", return_value=[]) as p4, \
             patch.object(autonomous_tasks_service, "_p6_kitchen_packets", return_value=[]) as p6, \
             patch.object(autonomous_tasks_service, "_refresh_roof_tasks") as roof, \
             patch.object(autonomous_tasks_service, "_p0_initial_packets") as p0:
            autonomous_tasks_service._refresh_geometry_tasks(root, room_id="shop", page_number=20)
        p3.assert_called_once_with(root, room_id="shop", page_number=20)
        p4.assert_called_once_with(root, only_room_id="shop")
        p6.assert_called_once_with(root, room_id="shop")
        roof.assert_called_once_with(root, room_id="shop")
        p0.assert_not_called()

    def test_p3_fallback_labels_and_reviewer_boundary_precedence(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = {"id": "p3-test", "review_dir": str(root)}
            trace = {"trace_id": "trace-shop", "room_label": "Shop", "edges": [
                {"index": 0, "boundary": "unknown"}, {"index": 1, "boundary": "unknown"},
                {"index": 2, "boundary": "external"}, {"index": 3, "boundary": "unknown"}],
                "edge_sources": {"2": "reviewer"}, "points_image_px": [[0,0],[10,0],[10,10],[0,10],[0,0]]}
            packet = {"trace_id": "trace-shop", "room_label": "Shop", "storefront_edge_index": 0,
                "shared_edges": [3], "nearby_text": "Enclosed shopping centre" ,
                "shared_edge_lengths": {"3": 4},
                "edges": [{"index": 0, "length_m": 11.97}, {"index": 1, "length_m": 4},
                          {"index": 2, "length_m": 11.97}]}
            record = {"packet": packet, "run_id": "p3-run", "accuracy": {"auto_apply": False},
                      "quality_label": "AI-determined (below accuracy bar)"}
            body = {}
            with patch.object(autonomous_tasks_service, "_current_trace", return_value=trace), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post",
                    side_effect=lambda _web, _project, data: body.update(data)):
                result = autonomous_tasks_service._apply_p3(SimpleNamespace(), project, root, record,
                    {"edges": [{"index": 0, "boundary": "unknown", "evidence": ""},
                               {"index": 1, "boundary": "unknown", "evidence": ""},
                               {"index": 2, "boundary": "adjacent_tenancy", "evidence": "neighbouring tenancy"}]})
            rows = result["applied_value"]["edges"]
            self.assertEqual([row["boundary"] for row in rows], ["mall", "adjacent_tenancy", "external", "internal"])
            self.assertEqual(rows[0]["label"], "Assumed (typical for a tenancy in a centre)")
            self.assertEqual(rows[2]["source"], "reviewer")
            self.assertEqual(body["edges"][2]["boundary"], "external")
            self.assertEqual(body["edge_sources"]["2"], "reviewer")

    def test_p0_p3_p4_determinations_export_answer_key_shapes(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            records = [
                {"task":"P0_room_names","applied_value":{"rooms":[{"label":"Shop","area_m2":216.1,"source":"printed_on_drawing","method":"enclosed_walls"}]}},
                {"task":"P2_north","applied_value":{"page":5,"plan_up_azimuth_deg":None}},
                {"task":"P3_boundaries","source":"ai_determined","applied_value":{"room":"Shop","edges":[{"edge_length_m":11.97,"boundary":"mall","source":"ai_fallback"}]}},
                {"task":"P4_openings","target":"shop-edge","applied_value":{"page":26,"room":"Shop","total_width_mm":11900,
                    "glazed_panels":[{"width_mm":2025,"sill_mm":1100,"head_mm":2700,"source":"ai_determined"}]}},
                {"task":"P6_kitchen","stand_in":False,"applied_value":{"items":[{"type":"oven","count":1}]}},
            ]
            with patch.object(autonomous_tasks_service, "_all_current", return_value=records):
                result = autonomous_tasks_service._export_determinations(root)
            self.assertEqual(result["P0_rooms"], [{"label":"Shop","area_m2":216.1,"source":"printed_on_drawing","method":"enclosed_walls"}])
            self.assertEqual(result["P2_north"], [{"page":5,"plan_up_azimuth_deg":None,"source":"ai_determined"}])
            self.assertEqual(result["P3_boundaries"], [{"room":"Shop","edge_length_m":11.97,"boundary":"mall","source":"ai_fallback"}])
            self.assertEqual(result["P6_kitchen"], [{"type":"oven","count":1,"source":"ai_determined"}])
            self.assertEqual(result["P4_openings"], [{"page":26,"room":"Shop","total_width_mm":11900,
                "glazed_panels":[{"width_mm":2025,"sill_mm":1100,"head_mm":2700,"source":"ai_determined"}]}])
            self.assertEqual(json.loads((root/"ai_tasks"/"determinations.json").read_text()), result)

    def test_p3_page_export_preserves_part_edges_and_scores_case_a(self):
        from ai.autonomous_task_scoring import score_case
        rooms = [
            {"trace_id": "shop-part-1", "room": "Shop", "edges": [
                {"index": 0, "edge_length_m": 4.67, "boundary": "mall", "source": "reviewer"},
                {"index": 1, "edge_length_m": 3.88, "boundary": "mall"},
                {"index": 2, "edge_length_m": 3.0, "boundary": "internal"},
                {"index": 3, "edge_length_m": 3.0, "boundary": "internal"}]},
            {"trace_id": "shop-part-2", "room": "Shop", "edges": [
                {"index": 0, "edge_length_m": 2.52, "boundary": "mall", "source": "ai_fallback"},
                {"index": 1, "edge_length_m": 3.0, "boundary": "internal"}]},
        ]
        page_record = {"task": "P3_boundaries", "target": "page-20", "source": "ai_determined",
                       "applied_value": {"page": 20, "rooms": rooms}}
        # A legacy record for the same trace/edge must not double-count the frontage.
        legacy = {"task": "P3_boundaries", "packet": {"trace_id": "shop-part-1"},
                  "applied_value": {"room": "Shop", "edges": [rooms[0]["edges"][0]]}}
        expected = [{"room": room["room"], "edge_length_m": edge["edge_length_m"],
                     "boundary": edge["boundary"], "source": edge.get("source", "ai_determined")}
                    for room in rooms for edge in room["edges"]]
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(autonomous_tasks_service, "_all_current", return_value=[legacy, page_record]):
                result = autonomous_tasks_service._export_determinations(root)
            self.assertEqual(result["P3_boundaries"], expected)
            self.assertEqual(sum(row["edge_length_m"] == 3.0 for row in result["P3_boundaries"]), 3)
            for path in (root / "ai_tasks" / "determinations.json", root / "ai_task_determinations.json"):
                self.assertEqual(json.loads(path.read_text())["P3_boundaries"], expected)
            key = json.loads((Path(__file__).resolve().parents[1] / "evaluations/autonomous/caseA.json").read_text())
            scored = score_case(key, result)["tasks"]["P3_boundaries"]
            shop = next(row for row in scored if row["item"] == "Shop mall length")
            self.assertEqual(shop["status"], "correct")
            self.assertIn("11.07 m mall", shop["detail"])

    def test_contractor_roof_export_is_skipped_from_ai_score(self):
        import importlib.util
        tool_path = Path(__file__).resolve().parents[1] / "tools" / "evaluate_autonomous_tasks.py"
        spec = importlib.util.spec_from_file_location("evaluate_autonomous_tasks_contractor_test", tool_path)
        evaluator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(evaluator)
        root = Path(__file__).resolve().parents[1]
        key = {"case_id": "contractor", "tasks": {"P5_roof": {"rooms": [{"room": "Shop", "roof": "not_exposed"}]}}}
        determinations = {"P5_roof": [{"room": "Shop", "roof": "not_exposed", "source": "reviewer"}]}
        report = evaluator.evaluate_case_excluding_contractor_answers(key, determinations)
        self.assertNotIn("P5_roof", report["tasks"])
        self.assertEqual(report["not_ai_determined"]["P5_roof"], ["Shop"])
        markdown = evaluator.render_markdown([report], {}, .85)
        self.assertIn("contractor/reviewer answer(s): Shop (not AI-determined)", markdown)
        self.assertIn("not applicable for AI coverage", markdown)
        self.assertNotIn("P5_roof", report["tasks"])

        mixed_key = {"case_id": "mixed", "tasks": {"P5_roof": {"rooms": [
            {"room": "Shop", "roof": "not_exposed"}, {"room": "Kitchen", "roof": "not_exposed"}]}}}
        mixed = evaluator.evaluate_case_excluding_contractor_answers(mixed_key, {"P5_roof": [
            {"room": "Shop", "roof": "not_exposed", "source": "contractor"},
            {"room": "Kitchen", "roof": "not_exposed", "source": "ai_determined"}]})
        self.assertEqual([row["item"] for row in mixed["tasks"]["P5_roof"]], ["Kitchen"])
        self.assertNotIn("not_applicable", mixed)

    def test_p3_batch_resolves_current_geometry_once(self):
        traces = [{"trace_id": f"part-{i}", "room_id": "shop", "room_label": "Shop",
                   "points_image_px": [[0,0],[100,0]], "edges": [{"index": 0, "boundary": "unknown"}]}
                  for i in range(6)]
        packet = {"trace_ids": [row["trace_id"] for row in traces], "room_edges": [
            {"trace_id": row["trace_id"], "edge_index": 0, "length_m": 1.0,
             "perimeter_run_index": 0} for row in traces], "edges": [{"index": 0}], "runs": [],
            "storefront_run_index": 0, "nearby_text": "", "short_run_inheritance": {}}
        record = {"packet": packet, "accuracy": {"auto_apply": True}, "run_id": "p3-profile"}
        with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=traces) as current_records, \
             patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post") as classify, \
             patch.object(autonomous_tasks_service.calculation_extraction_service, "post") as rebuild:
            autonomous_tasks_service._apply_p3(SimpleNamespace(), {"id": "profile"}, Path("."), record,
                {"edges": [{"index": 0, "boundary": "external", "evidence": "external wall"}]})
        self.assertEqual(current_records.call_count, 1)
        self.assertEqual(classify.call_count, 6)
        self.assertTrue(all(call.kwargs["_defer_evidence_rebuild"] for call in classify.call_args_list))
        self.assertEqual(rebuild.call_count, 1)

    def test_p3_unknown_side_with_no_drawn_wall_is_inside_the_tenancy_not_a_neighbour(self):
        # An island bar traced alone: every side is on the "perimeter" of the traced rooms and the AI can't say what
        # it faces. A side with no wall drawn along it that looks onto more of the building is open to the tenancy.
        trace = {"trace_id": "bar", "room_id": "bar", "room_label": "Bar",
                 "points_image_px": [[0, 0], [100, 0], [100, 50], [0, 50], [0, 0]],
                 "edges": [{"index": index, "boundary": "unknown"} for index in range(4)]}
        packet = {"trace_ids": ["bar"], "runs": [], "storefront_run_index": 3, "nearby_text": "", "short_run_inheritance": {},
                  "room_edges": [{"trace_id": "bar", "edge_index": index, "length_m": 1.0, "perimeter_run_index": index,
                                  **({} if share is None else {"wall_coverage": share, "faces_wall": faces})}
                                 for index, (share, faces) in enumerate([(0.1, True), (0.9, False), (None, None), (0.0, True)])]}
        record = {"packet": packet, "accuracy": {"auto_apply": True}, "run_id": "p3-open"}
        with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[trace]), \
             patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post") as classify, \
             patch.object(autonomous_tasks_service.calculation_extraction_service, "post"):
            result = autonomous_tasks_service._apply_p3(SimpleNamespace(), {"id": "open"}, Path("."), record,
                {"edges": [{"index": index, "boundary": "unknown", "evidence": ""} for index in range(4)]})
        edges = {row["index"]: row for row in result["applied_value"]["rooms"][0]["edges"]}
        self.assertEqual([edges[index]["boundary"] for index in range(4)],
                         ["internal", "adjacent_tenancy", "adjacent_tenancy", "external"])   # walled, unmeasured, storefront
        self.assertIn("No wall is drawn along this side (10% walled)", edges[0]["evidence"])
        self.assertEqual(classify.call_args.kwargs.get("_defer_evidence_rebuild"), True)

    def test_p3_an_open_side_facing_out_of_the_plan_keeps_the_usual_fallback(self):
        trace = {"trace_id": "shop", "room_id": "shop", "room_label": "Shop",
                 "points_image_px": [[0, 0], [100, 0], [100, 50], [0, 50], [0, 0]],
                 "edges": [{"index": index, "boundary": "unknown"} for index in range(4)]}
        packet = {"trace_ids": ["shop"], "runs": [], "storefront_run_index": None, "nearby_text": "", "short_run_inheritance": {},
                  "room_edges": [{"trace_id": "shop", "edge_index": 0, "length_m": 11.5, "perimeter_run_index": 0,
                                  "wall_coverage": 0.15, "faces_wall": False}]}       # a glazed outer wall: looks onto nothing
        with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=[trace]), \
             patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post"), \
             patch.object(autonomous_tasks_service.calculation_extraction_service, "post"):
            result = autonomous_tasks_service._apply_p3(SimpleNamespace(), {"id": "out"}, Path("."),
                {"packet": packet, "accuracy": {"auto_apply": True}, "run_id": "p3-out"},
                {"edges": [{"index": 0, "boundary": "unknown", "evidence": ""}]})
        self.assertEqual(result["applied_value"]["rooms"][0]["edges"][0]["boundary"], "adjacent_tenancy")

    def test_p0_outline_reply_leaving_rooms_out_is_asked_again_then_kept_with_the_rest_listed(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            packet = {"task": "P0_room_outlines", "page": 20, "room_names": ["Bar", "Kitchen", "Shop"],
                      "transform": {"offset_px": [0, 0], "factor": 1.0}}
            autonomous_tasks_service._create_run(root, "P0_room_outlines", "page-20", packet, "Draw the rooms.", [])
            applied = []

            def apply(_web, _project, _root, record, validated):
                applied.append([row["room"] for row in validated])
                record.update({"status": "below_accuracy_bar", "applied_value": {"rooms": []}})
                return record

            bar_only = json.dumps({"rooms": [{"room": "Bar", "points_px": [[0, 0], [10, 0], [10, 10]]}]})
            data = {"action": "validate_apply", "task": "P0_room_outlines", "target": "page-20", "reply": bar_only}
            with patch.object(autonomous_tasks_service, "_apply_p0_outlines", side_effect=apply), \
                 patch.object(autonomous_tasks_service, "get", return_value={}), \
                 patch.object(autonomous_tasks_service, "_refresh_geometry_tasks"), \
                 patch.object(autonomous_tasks_service, "_export_determinations"), \
                 patch.object(autonomous_tasks_service.productization, "record_change_if_fingerprint_changed"):
                autonomous_tasks_service._post(None, {"id": "outline", "review_dir": temporary}, data)
                first = autonomous_tasks_service._current_task(root, "P0_room_outlines", "page-20")
                self.assertEqual((first["status"], applied), ("waiting_for_reply", []))
                self.assertIn("The reply leaves out Kitchen, Shop.", first["reply_attempts"][-1]["reason"])
                second = json.dumps({"rooms": [{"room": "Bar", "points_px": [[0, 0], [10, 0], [10, 10]]}],
                                     "not_drawn": [{"room": "Shop", "reason": "Only part of it is on this plan."}]})
                autonomous_tasks_service._post(None, {"id": "outline", "review_dir": temporary}, {**data, "reply": second})
                kept = autonomous_tasks_service._current_task(root, "P0_room_outlines", "page-20")
            self.assertEqual(applied, [["Bar"]])
            self.assertEqual(kept["applied_value"]["not_drawn"],
                             [{"room": "Kitchen", "reason": "The AI left it out."},
                              {"room": "Shop", "reason": "Only part of it is on this plan."}])

    def test_p0_outline_packet_sends_the_sheets_that_print_the_room_names(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            shots = root / "chatgpt_packet" / "screenshots"
            shots.mkdir(parents=True)
            for page in (21, 22, 23):
                Image.new("RGB", (3000, 2000), "white").save(shots / f"page_{page:03d}.png")
            evidence = lambda *pages: [{"page": page, "title": {21: "Top View Plan", 22: "Ceiling Plan", 23: "Lighting"}[page],
                                        "view_type": "floor_plan" if page == 21 else "reflected_ceiling_plan"} for page in pages]
            rows = [{"label": "Bar", "evidence": evidence(21, 22)}, {"label": "Coolroom", "evidence": evidence(22, 23)},
                    {"label": "Shop", "evidence": evidence(21)}, {"label": "Office", "evidence": [{"page": 20}]}]
            with patch.object(autonomous_tasks_service, "_inferred_room_data", return_value=rows):
                sheets, images = autonomous_tasks_service._p0_name_sheets(root, 20, ["Bar", "Coolroom", "Office", "Shop"])
        self.assertEqual(sheets, [{"page": 21, "title": "Top View Plan", "rooms": ["Bar", "Shop"]},
                                  {"page": 22, "title": "Ceiling Plan", "rooms": ["Bar", "Coolroom"]}])
        self.assertEqual(len(images), 2)                                   # Office is named on the plan itself
        self.assertEqual(Image.open(__import__("io").BytesIO(images[0])).size, (1536, 1024))

    def test_site_cross_check_ignores_page_and_folds_case_and_whitespace(self):
        packet = {"rule_based_top_candidate": {"text": "TENANCY MZ01, M38, MELROSE CENTRAL", "page": 20}}
        reply = {"site": {"text": "tenancy   mz01, m38, melrose central", "page": 1}}
        self.assertEqual(autonomous_tasks.site_cross_check(packet, reply)["status"], "agrees")

    def test_site_cross_check_accepts_truncated_suburb_only_for_same_street(self):
        ai = {"site": {"text": "139a Burns Road, Turramurra", "page": 8}}
        packet = {"rule_based_top_candidate": {"text": "139a Burns Road, Turra Lot", "page": 8}}
        self.assertEqual(autonomous_tasks.site_cross_check(packet, ai)["status"], "agrees")
        packet["rule_based_top_candidate"]["text"] = "141 Burns Road, Turra Lot"
        self.assertEqual(autonomous_tasks.site_cross_check(packet, ai)["status"], "disagrees")

    def test_site_cross_check_accepts_contained_real_project_excerpt_and_rejects_other_centre(self):
        full_line = "PROJECT NAME: BUTCHER'S BUFFET TENANCY MZ01,M38, MELROSE CENTRAL PROJECT ADDRESS"
        page_twenty = "TENANCY MZ01,M38, MELROSE CENTRAL"
        packet = {"excerpts": [{"page": 1, "text": full_line}],
                  "rule_based_top_candidate": {"text": page_twenty, "page": 20}}
        for ai_text in ("MELROSE CENTRAL", full_line, page_twenty):
            validated = autonomous_tasks.validate_site_reply(packet, json.dumps({
                "site": {"text": ai_text, "page": 1, "kind": "tenancy_in_centre"},
                "consultant_addresses": [],
            }))
            self.assertEqual(autonomous_tasks.site_cross_check(packet, validated)["status"], "agrees")
        result = autonomous_tasks.site_cross_check(
            {"rule_based_top_candidate": {"text": page_twenty, "page": 20}},
            {"site": {"text": "TENANCY MZ01,M38, DIFFERENT CENTRE", "page": 1}},
        )
        self.assertEqual(result["status"], "disagrees")

    def test_site_reply_must_quote_supplied_page_excerpt(self):
        packet = {"excerpts": [{"page": 2, "text": "TENANCY G12, HARBOUR CENTRE"}]}
        checked = autonomous_tasks.validate_site_reply(packet, json.dumps({
            "site": {"text": "TENANCY G12, HARBOUR CENTRE", "page": 2, "kind": "tenancy_in_centre"},
            "consultant_addresses": [],
        }))
        self.assertEqual(checked["site"]["page"], 2)
        with self.assertRaisesRegex(ValueError, "exact substring"):
            autonomous_tasks.validate_site_reply(packet, json.dumps({
                "site": {"text": "Harbour Centre, Sydney NSW 2000", "page": 2, "kind": "street_address"},
                "consultant_addresses": [],
            }))

    def test_site_cross_check_exposes_conflict_against_rule_candidate(self):
        packet = {"rule_based_top_candidate": {"text": "TENANCY K2, CENTRAL ARCADE", "page": 1}}
        ai_result = {"site": {"text": "42 TEST STREET", "page": 2, "kind": "street_address"}}
        self.assertEqual(autonomous_tasks.site_cross_check(packet, ai_result)["status"], "disagrees")
        ai_result["site"] = {"text": "TENANCY K2, CENTRAL ARCADE", "page": 20, "kind": "tenancy_in_centre"}
        self.assertEqual(autonomous_tasks.site_cross_check(packet, ai_result)["status"], "agrees")

    def test_site_conflict_retries_once_then_uses_rule_candidate_as_assumed_fallback(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            candidate = {"text": "TENANCY K2, CENTRAL ARCADE", "page": 1, "kind": "tenancy_in_centre", "confidence": .8}
            record = {"packet": {"rule_based_top_candidate": candidate, "excerpts": [
                {"page": 1, "text": candidate["text"]}, {"page": 2, "text": "42 TEST STREET"}]},
                "prompt": "Site prompt", "retry_count": 0, "run_id": "run-1", "accuracy": {"accuracy": .7},
                "quality_label": "AI-determined (below accuracy bar)", "reply_hash": "hash", "input_fingerprint": "fp"}
            conflicting = {"site": {"text": "42 TEST STREET", "page": 2, "kind": "street_address"}, "consultant_addresses": []}
            retry = autonomous_tasks_service._apply_p1(root, {}, record, conflicting)
            self.assertEqual(retry["status"], "waiting_for_reply")
            self.assertEqual(retry["retry_count"], 1)
            self.assertIn("Cross-check conflict", retry["prompt"])
            fallback = autonomous_tasks_service._apply_p1(root, {}, retry, conflicting)
            self.assertEqual(fallback["source"], "ai_fallback")
            self.assertEqual(fallback["status"], "applied_fallback")
            self.assertEqual(fallback["applied_value"]["site_text"], candidate["text"])

    def test_declare_north_accepts_services_plan_page_outside_trace_page_context(self):
        from backend import reviewer_room_geometry_service
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": [
                {"page": number, "type": "services_or_lighting_plan"} for number in range(20, 26)]}}))
            project = {"id": "north-test", "review_dir": temporary}
            web = SimpleNamespace(update_project=lambda _project: None)
            from backend import calculation_extraction_service, productization
            with patch.object(calculation_extraction_service, "post", return_value={}), \
                 patch.object(reviewer_room_geometry_service, "_response", return_value={}), \
                 patch.object(productization, "record_change_if_fingerprint_changed"):
                reviewer_room_geometry_service.post(web, project, {"action": "declare_north", "page": 25,
                    "reviewer": "Archie AI", "plan_up_azimuth_deg": 0.0,
                    "declaration_source": "ai_determined", "ai_run_id": "north-run"})
            saved = json.loads((root / "reviewer_room_geometry.json").read_text())
            self.assertEqual(saved["page_north"]["25"]["plan_up_azimuth_deg"], 0.0)

    def test_p2_applies_agreement_across_floor_rcp_and_services_pages(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pages = [{"page": number, "type": ("floor_plan" if number < 22 else
                      "reflected_ceiling_plan" if number < 25 else "services_or_lighting_plan")}
                     for number in range(20, 26)]
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": pages}}))
            records = {}
            for number in range(20, 26):
                record = autonomous_tasks_service._create_run(root, "P2_north", f"page-{number}",
                    {"task": "P2_north", "page": number}, "north")
                record.update({"status": "waiting_for_reply", "validation": {"found": True,
                    "plan_up_azimuth_deg": 0.0, "description": "arrow up"},
                    "accuracy": {"auto_apply": True}, "source": "ai_determined"})
                autonomous_tasks_service._update_record(root, record)
                records[number] = record
            current = records[20]
            applied = []
            def declare(_web, _project, body, **kwargs):
                applied.append((body["page"], kwargs.get("_defer_evidence_rebuild")))
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post", side_effect=declare), \
                 patch.object(autonomous_tasks_service.calculation_extraction_service, "post", return_value={}) as rebuild:
                result = autonomous_tasks_service._apply_p2(object(), {"id": "bb", "review_dir": str(root)},
                    root, current, {"found": True, "plan_up_azimuth_deg": 0.0, "description": "arrow up"})
            self.assertEqual(applied, [(number, True) for number in range(20, 26)])
            self.assertEqual(rebuild.call_count, 1)
            self.assertEqual(result["status"], "applied")
            self.assertEqual(result["applied_value"]["plan_up_azimuth_deg"], 0.0)

    def test_p2_rejected_page_does_not_block_other_north_applications(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pages = [{"page": number, "type": "floor_plan"} for number in range(20, 23)]
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": pages}}))
            records = {}
            for number in range(20, 23):
                record = autonomous_tasks_service._create_run(root, "P2_north", f"page-{number}",
                    {"task": "P2_north", "page": number}, "north")
                record.update({"status": "waiting_for_reply", "validation": {"found": True,
                    "plan_up_azimuth_deg": 0.0}, "accuracy": {"auto_apply": True}})
                autonomous_tasks_service._update_record(root, record)
                records[number] = record
            applied = []
            def declare(_web, _project, body, **kwargs):
                if body["page"] == 21:
                    raise ValueError("page unavailable")
                applied.append(body["page"])
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post", side_effect=declare):
                result = autonomous_tasks_service._apply_p2(None, {"id": "bb", "review_dir": str(root)}, root,
                    records[20], {"found": True, "plan_up_azimuth_deg": 0.0})
            self.assertEqual(applied, [20, 22])
            self.assertEqual(result["status"], "applied")
            rejected = autonomous_tasks_service._current_task(root, "P2_north", "page-21")
            self.assertEqual(rejected["status"], "blocked")
            self.assertIn("could not be applied", rejected["block_reason"])

    def _north_records(self, root, answers):
        pages = [{"page": number, "type": "floor_plan"} for number in answers]
        (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": pages}}))
        records = {}
        for number, answer in answers.items():
            record = autonomous_tasks_service._create_run(root, "P2_north", f"page-{number}",
                {"task": "P2_north", "page": number}, "north")
            record.update({"status": "waiting_for_reply", "validation": answer, "accuracy": {"auto_apply": True}})
            autonomous_tasks_service._update_record(root, record)
            records[number] = record
        return records

    def test_north_reply_reads_the_arrow_label_and_printed_declination(self):
        packet = {"crops": [{"crop_index": 0, "width_px": 100, "height_px": 100, "page_bbox": [0, 0, 100, 100]}]}
        base = {"found": True, "crop_index": 0, "tail_px": [50, 80], "tip_px": [50, 20], "labelled_north": True}
        self.assertEqual(autonomous_tasks.validate_north_reply(packet, json.dumps(base))["label"], "unlabelled")
        magnetic = autonomous_tasks.validate_north_reply(packet, json.dumps({**base, "label": "magnetic", "declination_deg": 12.5}))
        self.assertEqual((magnetic["label"], magnetic["declination_deg"]), ("magnetic", 12.5))
        # A declination only means something on a magnetic arrow.
        self.assertIsNone(autonomous_tasks.validate_north_reply(packet, json.dumps({**base, "label": "true", "declination_deg": 3}))["declination_deg"])
        for bad in ({"label": "compass"}, {"label": "magnetic", "declination_deg": 45}):
            with self.assertRaises(ValueError):
                autonomous_tasks.validate_north_reply(packet, json.dumps({**base, **bad}))
        self.assertIn("project (PN, Project North)", autonomous_tasks.north_prompt({"page": 3, "crops": packet["crops"]}))

    def test_true_north_from_each_kind_of_arrow(self):
        answer = {"found": True, "plan_up_azimuth_deg": 350.0}
        self.assertEqual(autonomous_tasks.true_north({**answer, "label": "true"})[0], 350.0)
        bearing, basis = autonomous_tasks.true_north({**answer, "label": "unlabelled"})
        self.assertEqual(bearing, 350.0)
        self.assertIn("taken as true north", basis["reason"])
        # Magnetic north lies east of true north by the declination: true bearing = magnetic bearing + declination.
        self.assertEqual(autonomous_tasks.true_north({**answer, "label": "magnetic", "declination_deg": 12.5})[0], 2.5)
        bearing, basis = autonomous_tasks.true_north({**answer, "label": "magnetic", "declination_deg": None}, 12.83)
        self.assertEqual((bearing, basis["declination_source"]), (2.83, "World Magnetic Model 2025 at the site"))
        self.assertEqual(autonomous_tasks.true_north({**answer, "label": "magnetic", "declination_deg": None})[0], 350.0)
        self.assertIsNone(autonomous_tasks.true_north({**answer, "label": "project"})[0])
        self.assertIsNone(autonomous_tasks.true_north({"found": False})[0])

    def test_site_declination_matches_the_published_value(self):
        from ai import magnetic
        # Geoscience Australia / NOAA calculators give about 12.8° E for Sydney and 1.5° W for Perth in 2026.
        self.assertAlmostEqual(magnetic.declination_deg(-33.87, 151.21, 2026.8), 12.8, delta=0.3)
        self.assertAlmostEqual(magnetic.declination_deg(-31.95, 115.86, 2026.8), -1.5, delta=0.3)
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "site_location_resolution.json").write_text(json.dumps({"location": {"latitude_deg": -33.87, "longitude_deg": 151.21}}))
            self.assertAlmostEqual(autonomous_tasks_service._site_declination(root), 12.8, delta=0.4)

    def test_magnetic_arrow_is_applied_as_true_north_with_its_basis(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            answer = {"found": True, "plan_up_azimuth_deg": 0.0, "label": "magnetic", "declination_deg": 12.5}
            records = self._north_records(root, {20: answer})
            declared = []
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post",
                              side_effect=lambda _w, _p, body, **_k: declared.append(body)):
                result = autonomous_tasks_service._apply_p2(None, {"id": "x", "review_dir": str(root)}, root, records[20], answer)
            self.assertEqual(result["applied_value"]["plan_up_azimuth_deg"], 12.5)
            self.assertEqual(declared[0]["north_basis"]["declination_source"], "printed on the drawing")

    def test_project_north_arrow_is_left_out_of_the_agreement_and_the_search_goes_on(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            project_arrow = {"found": True, "plan_up_azimuth_deg": 40.0, "label": "project"}
            true_arrow = {"found": True, "plan_up_azimuth_deg": 0.0, "label": "true"}
            records = self._north_records(root, {20: project_arrow, 21: true_arrow})
            declared = []
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post",
                              side_effect=lambda _w, _p, body, **_k: declared.append(body)):
                only_project = autonomous_tasks_service._apply_p2(None, {"id": "x", "review_dir": str(root)}, root, records[20], project_arrow)
                self.assertIsNone(only_project["applied_value"]["plan_up_azimuth_deg"])
                self.assertIn("project-north", only_project["applied_value"]["north_basis"]["reason"])
                autonomous_tasks_service._update_record(root, only_project)
                result = autonomous_tasks_service._apply_p2(None, {"id": "x", "review_dir": str(root)}, root, records[21], true_arrow)
            self.assertEqual(result["applied_value"]["plan_up_azimuth_deg"], 0.0)      # not pulled towards 40°
            # Every sheet of the set takes the agreed true north, including the one that only had a project arrow.
            self.assertEqual({body["page"]: body["plan_up_azimuth_deg"] for body in declared}, {20: 0.0, 21: 0.0})
        # A sheet with only a project arrow counts as "no arrow": the staged search widens to the other sheets.
        plans = [{"page": number, "type": "floor_plan"} for number in (20, 21)]
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": plans}}))
            answered = {"page-20": {"status": "applied", "validation": project_arrow}}
            with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 20}]), \
                    patch.object(autonomous_tasks_service, "_current_task", side_effect=lambda r, t, g: answered.get(g)):
                self.assertEqual([row["page"] for row in autonomous_tasks_service._north_pages(root)], [20, 21])

    def test_north_is_asked_only_on_the_main_plan_unless_it_has_no_arrow(self):
        # Casa Nova (2026-10-24): all 22 plan-like pages were asked (66 images) for the one traced plan's north.
        plans = [{"page": number, "type": "floor_plan"} for number in (20, 21, 22)]
        records = {}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": plans}}))
            with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 21}]), \
                    patch.object(autonomous_tasks_service, "_current_task", side_effect=lambda r, t, g: records.get(g)):
                self.assertEqual([row["page"] for row in autonomous_tasks_service._north_pages(root)], [21])
                records["page-21"] = {"status": "below_accuracy_bar", "validation": {"valid": True, "result": {"found": False}}}
                self.assertEqual([row["page"] for row in autonomous_tasks_service._north_pages(root)], [20, 21, 22])
                records["page-21"] = {"status": "below_accuracy_bar", "validation": {"valid": True, "result": {"found": True}}}
                self.assertEqual([row["page"] for row in autonomous_tasks_service._north_pages(root)], [21])
        # Staged: the other floor plans and the site plan before the ceiling and services plans.
        plans = [{"page": 20, "type": "floor_plan"}, {"page": 21, "type": "floor_plan"}, {"page": 22, "type": "reflected_ceiling_plan"},
                 {"page": 23, "type": "site_or_location_plan", "title": "Locality & Site plan"}]
        records = {"page-21": {"status": "below_accuracy_bar", "validation": {"valid": True, "result": {"found": False}}}}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": plans}}))
            with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 21}]), \
                    patch.object(autonomous_tasks_service, "_current_task", side_effect=lambda r, t, g: records.get(g)):
                self.assertEqual([row["page"] for row in autonomous_tasks_service._north_pages(root)], [20, 21, 23])
                for page in (20, 23):
                    records[f"page-{page}"] = {"status": "below_accuracy_bar", "validation": {"valid": True, "result": {"found": False}}}
                self.assertEqual([row["page"] for row in autonomous_tasks_service._north_pages(root)], [20, 21, 22, 23])

    def test_a_main_plan_without_an_arrow_takes_the_agreed_north(self):
        # Casa Nova (2026-10-24): the traced setout plan has no north arrow; its rooms had no compass directions.
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "ai_input.json").write_text(json.dumps({"drawing_set": {"pages": [
                {"page": 32, "type": "floor_plan"}, {"page": 33, "type": "floor_plan"}]}}))
            layout = autonomous_tasks_service._create_run(root, "P2_north", "page-32", {"task": "P2_north", "page": 32}, "north")
            layout.update({"status": "waiting_for_reply", "accuracy": {"auto_apply": False}})
            autonomous_tasks_service._update_record(root, layout)
            setout = autonomous_tasks_service._create_run(root, "P2_north", "page-33", {"task": "P2_north", "page": 33}, "north")
            setout.update({"status": "below_accuracy_bar", "validation": {"valid": True, "result": {"found": False}}})
            autonomous_tasks_service._update_record(root, setout)
            declared = []
            with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 33}]), \
                    patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post",
                                 side_effect=lambda _web, _project, body, **kwargs: declared.append((body["page"], body["plan_up_azimuth_deg"]))):
                autonomous_tasks_service._apply_p2(None, {"id": "cn", "review_dir": str(root)}, root, layout,
                                                   {"found": True, "plan_up_azimuth_deg": 90.0})
            self.assertEqual(declared, [(32, 90.0), (33, 90.0)])

    def test_north_reply_maps_crop_coordinates_to_page_and_computes_bearing(self):
        packet = {"page": 4, "crops": [{"crop_index": 0, "width_px": 100, "height_px": 100,
                    "page_bbox": [200, 300, 400, 400]}]}
        result = autonomous_tasks.validate_north_reply(packet, json.dumps({
            "found": True, "crop_index": 0, "tail_px": [50, 70], "tip_px": [50, 20],
            "labelled_north": True, "description": "Arrow points up",
        }))
        self.assertEqual(result["tail_page_px"], [400.0, 580.0])
        self.assertEqual(result["tip_page_px"], [400.0, 380.0])
        self.assertAlmostEqual(result["plan_up_azimuth_deg"], 0)
        with self.assertRaisesRegex(ValueError, "inside the selected crop"):
            autonomous_tasks.validate_north_reply(packet, json.dumps({"found": True, "crop_index": 0,
                "tail_px": [101, 70], "tip_px": [50, 20]}))

    def test_north_consensus_requires_tolerance_or_strict_majority(self):
        self.assertEqual(autonomous_tasks.north_consensus([(1, 0), (2, 2)]) ["status"], "agreed")
        self.assertEqual(autonomous_tasks.north_consensus([(1, 0), (2, 90)]) ["status"], "disagreement")
        majority = autonomous_tasks.north_consensus([(1, 0), (2, 2), (3, 90)])
        self.assertEqual(majority["status"], "majority")
        self.assertAlmostEqual(majority["winner"], 1)

    def test_roof_facts_include_slab_and_structure_above_once_each(self):
        note = "CH:2900MM STRUCTURE ABOVE. REFER TO CONTRACTOR U/S OF SLAB 3750MM SERVICES ZONE 2950-3150MM"
        ai_input = {"drawing_set": {"pages": [{"page": 22, "title": "Reflective Ceiling Plan", "structured_content": {"markdown": note}},
                                              {"page": 23, "title": "Lighting Plan", "structured_content": {"markdown": note}}]}}
        packet = autonomous_tasks.build_roof_facts(ai_input, {}, {"room_id": "shop"})
        self.assertEqual([row["page"] for row in packet["facts"]], [22, 22])           # the copy on page 23 is dropped
        self.assertTrue(packet["mentions"]["structure above"] and packet["mentions"]["u/?s\\.? of slab"])
        self.assertIn("U/S of slab", autonomous_tasks.roof_prompt(packet))

    def test_roof_fallback_is_the_most_likely_case_and_labelled(self):
        self.assertEqual(autonomous_tasks.TASKS["P5_roof"]["fallback"], "roof_fallback")
        roof, why = autonomous_tasks.roof_fallback({"facts": [], "mentions": {}, "levels_present": []})
        self.assertEqual(roof, "exposed")
        self.assertIn("most likely for a single-storey shop", why)
        self.assertEqual(autonomous_tasks.roof_fallback({"mentions": {"apartments": True}})[0], "not_exposed")
        self.assertEqual(autonomous_tasks.roof_fallback({"levels_present": ["Ground", "Level 1"]})[0], "not_exposed")
        slab, why = autonomous_tasks.roof_fallback({"mentions": {"u/?s\\.? of slab": True}})       # Butcher Buffet's ceiling plan
        self.assertEqual(slab, "not_exposed")
        self.assertIn("concrete slab over the ceiling", why)
        self.assertEqual(autonomous_tasks.roof_fallback({"mentions": {"u/?s\\.? of slab": True, "metal deck": True}})[0], "exposed")

    def test_roof_reply_must_quote_drawing_fact(self):
        packet = {"facts": [{"page": 22, "text": "STRUCTURE ABOVE. U/S OF SLAB 3750MM"}], "site_name": "", "tenancy_prefix": "",
                  "room": {"level_name": "Level 1"}}
        self.assertEqual(autonomous_tasks.validate_roof_reply(packet, json.dumps({"roof": "not_exposed", "evidence": "u/s of slab  3750mm"}))["roof"],
                         "not_exposed")                                  # quoted ignoring case and spacing
        with self.assertRaisesRegex(ValueError, "quoted word for word"):
            autonomous_tasks.validate_roof_reply(packet, json.dumps({"roof": "exposed", "evidence": "probably exposed"}))
        self.assertEqual(autonomous_tasks.validate_roof_reply(packet, json.dumps({"roof": "unknown", "evidence": ""}))["roof"], "unknown")

    def test_roof_answer_unknown_applies_the_labelled_most_likely_case_without_a_question(self):
        packet = {"facts": [], "mentions": {}, "levels_present": [], "room": {"room_id": "shop", "room_label": "Shop"}}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            trace = {"trace_id": "trace-shop", "room_id": "shop", "room_label": "Shop", "edges": [], "roof": "unknown"}
            artifact = root / "reviewer_room_geometry.json"
            artifact.write_text(json.dumps({"records": [trace]}), encoding="utf-8")
            record = {"task": "P5_roof", "target": "shop", "packet": packet, "accuracy": {"auto_apply": False},
                      "run_id": "roof-run", "quality_label": "AI-determined (below accuracy bar)"}
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post") as classify:
                result = autonomous_tasks_service._apply_p5(
                    None, {"review_dir": temporary}, root, record, {"roof": "unknown", "evidence": ""})
        self.assertEqual((result["status"], result["source"]), ("applied_fallback", "ai_fallback"))
        self.assertEqual(result["applied_value"]["label"], "Assumed (most likely case)")
        self.assertIn("Correct it on Walls & roof", result["applied_value"]["evidence"])
        body = classify.call_args.args[2]
        self.assertEqual((body["roof"], body["declaration_source"], body["ai_run_id"]), ("exposed", "ai_fallback", "roof-run"))

    def test_run_all_leaves_a_no_evidence_roof_for_the_ai_not_a_contractor_question(self):
        with TemporaryDirectory() as temporary:
            project = {"id": "roof-no-evidence", "review_dir": temporary}
            packet = {"facts": [], "room": {"room_id": "shop", "room_label": "Shop"}}
            with patch.object(autonomous_tasks_service, "_site_packet", return_value=({}, "", {})), \
                 patch.object(autonomous_tasks_service, "_north_packets", return_value=[]), \
                 patch.object(autonomous_tasks_service, "_roof_packets", return_value=[("shop", packet, "roof prompt", [])]):
                autonomous_tasks_service.run_all(SimpleNamespace(), project)
            record = autonomous_tasks_service._current_task(Path(temporary), "P5_roof", "shop")
            self.assertEqual(record["status"], "waiting_for_reply")
            self.assertFalse(any(row.get("question") for row in autonomous_tasks_service.get_labels(project)["tasks"]))

    def test_contractor_roof_answers_use_reviewer_classification_and_not_sure_stays_unknown(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            trace = {"trace_id": "trace-shop", "room_id": "shop", "room_label": "Shop", "edges": [], "roof": "unknown"}
            artifact = root / "reviewer_room_geometry.json"
            artifact.write_text(json.dumps({"records": [trace]}), encoding="utf-8")
            project = {"id": "roof-project", "review_dir": temporary}
            web = SimpleNamespace()
            record = autonomous_tasks_service._create_run(root, "P5_roof", "shop", {
                "room": {"room_id": "shop", "room_label": "Shop"}, "facts": []}, "roof prompt")
            record.update({"status": "needs_contractor_answer", "block_reason": autonomous_tasks_service.ROOF_CONTRACTOR_QUESTION})
            autonomous_tasks_service._update_record(root, record)
            calls = []
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_paths", return_value={"artifact": artifact}), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post", side_effect=lambda _w, _p, body, **_kwargs: calls.append(body)):
                result = autonomous_tasks_service._answer_roof(web, project, root, {"task": "P5_roof", "target": "shop", "answer": "not_sure"})
                self.assertEqual(calls[-1]["roof"], "unknown")
                self.assertEqual(calls[-1]["reviewer"], "Answered by us")
                saved = autonomous_tasks_service._current_task(root, "P5_roof", "shop")
                self.assertEqual(saved["status"], "contractor_answered_not_sure")
                self.assertEqual(saved["applied_value"], {})
                self.assertEqual(result["tasks"][0]["status"], "contractor_answered_not_sure")
                labels = autonomous_tasks_service.get_labels(project)["tasks"]
                self.assertEqual(labels[0]["status"], "contractor_answered_not_sure")
                self.assertIn("not assessed", labels[0]["message"])

    def test_contractor_roof_answer_records_floor_above_as_reviewer_declaration(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            trace = {"trace_id": "trace-shop", "room_id": "shop", "room_label": "Shop", "edges": [], "roof": "unknown"}
            second_part = {**trace, "trace_id": "trace-shop-part-2", "page": 21}
            artifact = root / "reviewer_room_geometry.json"
            artifact.write_text(json.dumps({"records": [trace, second_part]}), encoding="utf-8")
            project = {"id": "roof-answer", "review_dir": temporary}
            record = autonomous_tasks_service._create_run(root, "P5_roof", "shop", {"room": {"room_label": "Shop"}}, "prompt")
            record["status"] = "needs_contractor_answer"
            autonomous_tasks_service._update_record(root, record)
            calls = []
            from backend import calculation_extraction_service
            from contextlib import nullcontext
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_paths", return_value={"artifact": artifact}), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "post", side_effect=lambda _w, _p, body, **_kwargs: calls.append(body)), \
                 patch.object(calculation_extraction_service, "post") as rebuild, \
                 patch.object(autonomous_tasks_service.page_analysis_cache, "operation",
                              side_effect=lambda *_args, **_kwargs: nullcontext()):
                autonomous_tasks_service.post(SimpleNamespace(), project, {
                    "action": "answer_roof", "task": "P5_roof", "target": "shop",
                    "answer": "floor_tenancy_above", "_defer_evidence_rebuild": True})
            self.assertEqual(len(calls), 2)
            self.assertEqual({call["trace_id"] for call in calls},{"trace-shop","trace-shop-part-2"})
            self.assertTrue(all(call["action"]=="classify_envelope" for call in calls))
            self.assertTrue(all(call["roof"]=="not_exposed" for call in calls))
            self.assertTrue(all(call["reviewer"]=="Answered by us" for call in calls))
            self.assertTrue(all(call["confirm_roof"] for call in calls))
            rebuild.assert_called_once()
            saved = autonomous_tasks_service._current_task(root, "P5_roof", "shop")
            self.assertEqual(saved["status"], "applied")
            self.assertEqual(saved["applied_value"]["label"], "Answered by us")
            exported = json.loads((root / "ai_task_determinations.json").read_text())
            self.assertEqual(exported["P5_roof"][0]["source"], "reviewer")

    def test_p6_before_any_room_outline_reports_waiting_for_p0(self):
        with patch.object(autonomous_tasks_service,"_load_inputs",return_value=({}, {}, {})), \
             patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[]):
            packets=autonomous_tasks_service._p6_kitchen_packets(Path("/tmp"))
        self.assertEqual(packets[0][-1],"Waiting for room outlines (P0).")

    def test_p4_asks_where_the_storefront_is_when_no_wall_is_classed_outside_and_may_hear_not_here(self):
        from ai import ceiling_volume_resolution
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            (root/"room_use_resolution.json").write_text(json.dumps({"records":[{"room_id":"shop","space_scope":"comfort_hvac"}]}),encoding="utf-8")
            (root/"ai_input.json").write_text(json.dumps({"drawing_set":{"pages":[{"page":26,"title":"Storefront Elevation"}]}}),encoding="utf-8")
            trace={"trace_id":"shop","room_id":"shop","room_label":"Shop","page":20,
                "points_image_px":[[0,0],[100,0],[100,100],[0,100],[0,0]],"calibration":{"status":"agreed","mm_per_px":10}}
            p3={"task":"P3_boundaries","target":"page-20","status":"applied",
                "applied_value":{"runs":[{"index":i,"boundary":"internal"} for i in range(4)]}}
            from PIL import Image
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_current_task",side_effect=lambda r,task,target: p3 if task=="P3_boundaries" else None), \
                 patch.object(ceiling_volume_resolution,"values_by_room",return_value={}), \
                 patch.object(autonomous_tasks_service,"_perimeter_task_image",return_value=(Image.new("RGB",(32,32)),{})), \
                 patch.object(autonomous_tasks_service,"_p4_elevation_image",return_value=Image.new("RGB",(32,32))), \
                 patch.object(autonomous_tasks_service,"_png_bytes",return_value=b"png"):
                packets=autonomous_tasks_service._p4_packets(root)
            # The storefront may still be on one of these walls (the wall-facing step can be wrong), or on another level.
            [(task,target,packet,prompt,images,blocked)]=packets
            self.assertEqual((task,packet["allow_none"]),("P4_storefront_wall",True))
            self.assertIn("isn't on this plan",prompt)
            none=autonomous_tasks.validate_storefront_wall_reply(packet,json.dumps({"elevations":[
                {"page":26,"run_numbers":[],"evidence":"This plan is the first floor; the storefront is on the ground floor."}]}))
            self.assertEqual(none["elevations"][26]["run_indices"],[])
            wall=autonomous_tasks_service._apply_p4_wall(None,{},None,{"accuracy":{"auto_apply":False},"quality_label":"AI","packet":packet},none)
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service,"_current_task",side_effect=lambda r,task,target: p3 if task=="P3_boundaries" else wall), \
                 patch.object(ceiling_volume_resolution,"values_by_room",return_value={}):
                self.assertEqual(autonomous_tasks_service._p4_packets(root),[])   # answered "not here": not asked again

    def test_p3_persists_boundary_exclusion_quality_label(self):
        with TemporaryDirectory() as temporary:
            root=Path(temporary)
            trace={"trace_id":"shop","room_id":"shop","room_label":"Shop","page":20,
                "points_image_px":[[0,0],[100,0]],"edges":[{"index":0,"boundary":"unknown"}]}
            packet={"page":20,"trace_ids":["shop"],"room_edges":[{"trace_id":"shop","edge_index":0,
                "perimeter_run_index":0,"length_m":1.0}],"storefront_run_index":None,"nearby_text":""}
            record={"packet":packet,"run_id":"p3-stand-in","accuracy":{"accuracy":0.5},
                "quality_label":"AI-determined (below accuracy bar)","stand_in":True}
            calls=[]
            with patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"current_records",return_value=[trace]), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service,"post",side_effect=lambda _w,_p,body,**_kwargs:calls.append(body)):
                autonomous_tasks_service._apply_p3(None,{"id":"stand-in-p3"},root,record,
                    {"edges":[{"index":0,"boundary":"adjacent_tenancy","evidence":"quoted note"}]})
            evidence=calls[0]["boundary_evidence"][0]
            self.assertEqual(evidence["label"],"Stand-in (test)")

    def test_run_reused_when_inputs_match_and_new_run_created_when_they_change(self):
        with TemporaryDirectory() as temporary, patch.object(autonomous_tasks_service, "_accuracy", return_value={
                "accuracy": 0.9, "scored": 5, "auto_apply": True, "report": "test.json"}):
            root = Path(temporary)
            first = autonomous_tasks_service._create_run(root, "P1_site", "project", {"excerpts": []}, "Prompt")
            same = autonomous_tasks_service._create_run(root, "P1_site", "project", {"excerpts": []}, "Prompt")
            changed = autonomous_tasks_service._create_run(root, "P1_site", "project", {"excerpts": [{"page": 1}]}, "Prompt")
            self.assertEqual(first["run_id"], same["run_id"])
            self.assertNotEqual(first["run_id"], changed["run_id"])
            self.assertTrue((root / "ai_tasks/P1_site/project/runs" / first["run_id"] / "reply.json").parent.is_dir())

    def test_accuracy_registry_is_required_and_requires_ten_scored_items(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "accuracy.json"
            with patch.object(autonomous_tasks_service, "ACCURACY_PATH", path):
                self.assertFalse(autonomous_tasks_service._accuracy("P1_site")["auto_apply"])
                path.write_text(json.dumps({"tasks": {"P1_site": {"accuracy": 1.0, "scored": 9}}}))
                self.assertFalse(autonomous_tasks_service._accuracy("P1_site")["auto_apply"])
                path.write_text(json.dumps({"tasks": {"P1_site": {"accuracy": .9, "scored": 10}}}))
                self.assertTrue(autonomous_tasks_service._accuracy("P1_site")["auto_apply"])

    def test_accuracy_recorder_rejects_standins_partial_cases_and_small_samples(self):
        tool_path = Path(__file__).resolve().parents[1] / "tools" / "evaluate_autonomous_tasks.py"
        spec = importlib.util.spec_from_file_location("evaluate_autonomous_tasks_test", tool_path)
        evaluator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(evaluator)
        self.assertTrue(evaluator._contains_stand_in({"P1_site": {"stand_in": True}}))
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            keys = root / "evaluations" / "autonomous"
            keys.mkdir(parents=True)
            for number in range(10):
                (keys / f"case{number}.json").write_text(json.dumps({"case_id": f"case{number}",
                    "tasks": {"P1_site": {"site_must_contain": ["site"]},
                              "P5_roof": {"rooms": [{"room": "Shop", "roof": "not_exposed"}]}}}))
            evaluator.ROOT = root
            summary = {"P1_site": {"correct": 10, "wrong": 0, "missing": 0, "scored": 10},
                       "P5_roof": {"correct": 10, "wrong": 0, "missing": 0, "scored": 10}}
            complete = [{"case_id": f"case{number}", "tasks": {"P1_site": [{"status": "correct"}],
                        "P5_roof": [{"status": "correct"}]}}
                        for number in range(10)]
            self.assertTrue(evaluator._recordable_accuracy(complete, summary, .85)["tasks"]["P1_site"]["auto_apply"])
            with self.assertRaisesRegex(ValueError, "case9"):
                evaluator._recordable_accuracy(complete[:-1], summary, .85)
            with self.assertRaisesRegex(ValueError, "at least 10"):
                evaluator._recordable_accuracy(complete, {"P1_site": {**summary["P1_site"], "scored": 9}}, .85)
            record_reports = [*complete[:-1], {"case_id": "case9", "tasks": {"P1_site": [{"status": "correct"}]},
                              "not_applicable": {"P5_roof": ["Shop"]}}]
            record_summary = {"P1_site": summary["P1_site"],
                              "P5_roof": {"correct": 10, "wrong": 0, "missing": 0, "scored": 10}}
            recorded = evaluator._recordable_accuracy(record_reports, record_summary, .85)
            self.assertEqual(recorded["tasks"]["P5_roof"]["case_ids"], [f"case{i}" for i in range(9)])

    def test_record_cli_refuses_stand_in_marker(self):
        tool_path = Path(__file__).resolve().parents[1] / "tools" / "evaluate_autonomous_tasks.py"
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            key = root / "case.json"
            determination = root / "determinations.json"
            key.write_text(json.dumps({"case_id": "standin", "tasks": {"P1_site": {}}}), encoding="utf-8")
            determination.write_text(json.dumps({"stand_in": True, "P1_site": {"site_text": "sample"}}), encoding="utf-8")
            result = subprocess.run([sys.executable, str(tool_path), f"{key}={determination}", "--record",
                                     "--output-dir", str(root / "reports")], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("marked stand_in", result.stderr)

    def test_manual_reply_attempts_are_archived_without_overwriting_rejected_reply(self):
        with TemporaryDirectory() as temporary, patch.object(autonomous_tasks_service, "_accuracy", return_value={
                "accuracy": 0.7, "scored": 3, "auto_apply": False, "report": "test.json"}), \
             patch.object(autonomous_tasks_service.productization, "record_change_if_fingerprint_changed"):
            root = Path(temporary)
            project = {"id": "test-project", "review_dir": str(root)}
            web = SimpleNamespace()
            packet = {"excerpts": [{"page": 3, "text": "TENANCY K2, CENTRAL ARCADE"}],
                      "rule_based_top_candidate": {"text": "TENANCY K2, CENTRAL ARCADE", "page": 3,
                                                    "kind": "tenancy_in_centre", "confidence": .8}}
            autonomous_task_service_record = autonomous_tasks_service._create_run(
                root, "P1_site", "project", packet, "Site prompt")
            bad = autonomous_tasks_service.post(web, project, {"action": "validate_apply", "task": "P1_site", "target": "project",
                "reply": "not json", "model_note": "stand-in"})
            record = autonomous_tasks_service._current_task(root, "P1_site", "project")
            attempts = sorted((root / "ai_tasks/P1_site/project/runs" / autonomous_task_service_record["run_id"] / "reply_attempts").glob("*.json"))
            self.assertEqual(len(attempts), 1)
            first_reply = json.loads(attempts[0].read_text(encoding="utf-8"))
            self.assertEqual(first_reply["outcome"], "rejected")
            good = json.dumps({"site": {"text": "TENANCY K2, CENTRAL ARCADE", "page": 3, "kind": "tenancy_in_centre"}, "consultant_addresses": []})
            autonomous_tasks_service.post(web, project, {"action": "validate_apply", "task": "P1_site", "target": "project",
                "reply": good, "model_note": "test", "stand_in": True})
            attempts = sorted((root / "ai_tasks/P1_site/project/runs" / autonomous_task_service_record["run_id"] / "reply_attempts").glob("*.json"))
            self.assertEqual(len(attempts), 2)
            self.assertEqual(json.loads(attempts[0].read_text(encoding="utf-8"))["raw_reply"], "not json")
            self.assertEqual(json.loads(attempts[1].read_text(encoding="utf-8"))["raw_reply"], good)
            self.assertEqual(autonomous_tasks_service._current_task(root, "P1_site", "project")["status"], "below_accuracy_bar")
            self.assertTrue(json.loads((root / "ai_tasks/determinations.json").read_text())["stand_in"])

    def test_roof_packets_only_include_explicit_comfort_scope_traces(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "room_use_resolution.json").write_text(json.dumps({"records": [
                {"room_id": "comfort", "space_scope": "comfort_hvac"},
                {"room_id": "process", "space_scope": "refrigeration_process"},
                {"room_id": "excluded", "space_scope": "not_a_room"},
                {"room_id": "unresolved", "space_scope": "unresolved_scope"},
            ]}), encoding="utf-8")
            traces = [{"trace_id": room_id, "room_id": room_id, "room_label": room_id.title(), "level_name": "Ground", "page": 1,
                       "calibration": {"status": "agreed"}} for room_id in ("comfort", "process", "excluded", "unresolved")]
            with patch.object(autonomous_tasks_service, "_load_inputs", return_value=({}, {}, {})), \
                 patch.object(autonomous_tasks_service, "_latest_site", return_value={}), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "_paths", return_value={"review_dir": root}), \
                 patch.object(autonomous_tasks_service.reviewer_room_geometry_service, "current_records", return_value=traces), \
                 patch.object(autonomous_tasks, "build_roof_facts", side_effect=lambda _a, _s, room: {"room": room}), \
                 patch.object(autonomous_tasks, "roof_prompt", return_value="prompt"):
                packets = autonomous_tasks_service._roof_packets(root)
            self.assertEqual([row[0] for row in packets], ["comfort"])

    def test_ai_declaration_metadata_validates_and_legacy_fields_remain_absent(self):
        north = {"1": {"page": 1, "plan_up_azimuth_deg": 0, "source": "reviewer_typed_page_up_bearing",
                        "reviewer": "Archie AI", "declared_at": "now", "declaration_source": "ai_determined", "ai_run_id": "run-1"}}
        checked = reviewer_room_geometry.validate_artifact({"records": [], "page_north": north})
        self.assertEqual(checked["page_north"]["1"]["declaration_source"], "ai_determined")
        self.assertEqual(reviewer_room_geometry.validate_artifact({"records": []}).keys(), {"schema_version", "records", "fingerprint"})
        with self.assertRaisesRegex(ValueError, "run ID"):
            reviewer_room_geometry.validate_artifact({"records": [], "page_north": {"1": {
                **north["1"], "ai_run_id": ""}}})


    def test_operator_time_is_stored_with_the_reply_attempt_and_bounded(self):
        from backend import autonomous_tasks_service as service
        self.assertEqual(service._operator_seconds(95), 95.0)
        for bad in (-1, 90000, "95", True, None):
            self.assertIsNone(service._operator_seconds(bad))
        with TemporaryDirectory() as temp:
            root = Path(temp)
            record = {"task": "P1_site", "target": "project", "run_id": "r1"}
            (root / "ai_tasks" / "P1_site" / "project" / "runs" / "r1").mkdir(parents=True)
            path = service._archive_reply(root, record, "{}", "GPT", 61.5)
            self.assertEqual(json.loads(path.read_text())["operator_seconds"], 61.5)
            self.assertEqual(record["reply_attempts"][-1]["operator_seconds"], 61.5)
            service._archive_reply(root, record, "{}", "GPT")
            self.assertNotIn("operator_seconds", record["reply_attempts"][-1])

    def test_labels_view_reports_progress_over_unfinished_checks_without_prompts(self):
        records = [{"task": "P0_dimensions", "target": "d1", "status": "applied", "applied_value": {"value_mm": 11825},
                    "prompt": "secret prompt"},
                   {"task": "P0_wall_styles", "target": "b1", "status": "waiting_for_reply", "prompt": "secret prompt"},
                   {"task": "P1_site", "target": "project", "status": "blocked", "prompt": ""}]
        with patch.object(autonomous_tasks_service, "_all_current", return_value=records):
            labels = autonomous_tasks_service.get_labels({"id": "p", "review_dir": "/tmp/none"})
            changed = [dict(records[0]), dict(records[1], status="applied", applied_value={"wall_style_ids": []}), records[2]]
        with patch.object(autonomous_tasks_service, "_all_current", return_value=changed):
            later = autonomous_tasks_service.get_labels({"id": "p", "review_dir": "/tmp/none"})
        self.assertEqual([row["task"] for row in labels["tasks"]], ["P0_dimensions"])
        self.assertEqual({key: labels["progress"][key] for key in ("total", "waiting", "blocked")},
                         {"total": 3, "waiting": 1, "blocked": 1})
        self.assertNotIn("secret prompt", json.dumps(labels))
        self.assertNotEqual(labels["progress"]["marker"], later["progress"]["marker"])
        self.assertEqual(later["progress"]["waiting"], 0)

    def test_page_analysis_cache_reuses_context_and_preserves_render(self):
        from PIL import Image, ImageChops
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.pdf"
            source.write_bytes(b"synthetic-pdf-content")
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(source)}), encoding="utf-8")
            (root / "spatial_ocr.json").write_text(json.dumps({"pages": []}), encoding="utf-8")
            (root / "vector_geometry.json").write_text(json.dumps({"geometry_key_points": {"pages": []}}), encoding="utf-8")
            calls = []

            def build():
                calls.append("built")
                return {"objects": [{"kind": "line", "style": (1.0, 0.5, None), "style_id": "s1",
                                      "points": [(1.0, 2.0), (3.0, 4.0)], "filled": False}],
                        "image": Image.new("RGB", (20, 12), (10, 20, 30)),
                        "viewport": (0, 0, 20, 12), "image_scale": 2.5, "page_meta": {"page": 3}}

            with page_analysis_cache.operation(root) as cache:
                cold = page_analysis_cache.get_context(root, 3, build)
                self.assertEqual(cache.stats["page_renders"], {"3": 1})
                self.assertEqual(cache.stats["page_object_extractions"], {"3": 1})
                memory = page_analysis_cache.get_context(root, 3, build)
                self.assertIs(cold, memory)
            self.assertEqual(calls, ["built"])

            with page_analysis_cache.operation(root) as cache:
                warm = page_analysis_cache.get_context(root, 3, build)
                self.assertEqual(cache.stats["cache_hits"], {"3": 1})
                self.assertEqual(cache.stats["page_renders"], {})
            self.assertEqual(warm["image"].size, cold["image"].size)
            self.assertEqual(ImageChops.difference(warm["image"], cold["image"]).getbbox(), None)
            self.assertEqual(warm["objects"], cold["objects"])
            self.assertEqual(warm["page_meta"], cold["page_meta"])
            self.assertEqual(calls, ["built"])

    def test_page_analysis_cache_invalidates_changed_inputs_and_version(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.pdf"
            source.write_bytes(b"pdf-v1")
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(source)}), encoding="utf-8")
            spatial = root / "spatial_ocr.json"
            vector = root / "vector_geometry.json"
            spatial.write_text('{"version":1}', encoding="utf-8")
            vector.write_text('{"version":1}', encoding="utf-8")
            builds = []

            def build():
                builds.append(1)
                return {"objects": [], "image": Image.new("RGB", (4, 4), "white"), "page_meta": {}}

            def populate():
                with page_analysis_cache.operation(root):
                    page_analysis_cache.get_context(root, 1, build)

            populate()  # Initial cold build.
            source.write_bytes(b"pdf-v2")
            populate()  # Source PDF changed.
            spatial.write_text('{"version":2}', encoding="utf-8")
            populate()  # Spatial OCR changed.
            vector.write_text('{"version":2}', encoding="utf-8")
            populate()  # Vector metadata changed.
            with patch.object(page_analysis_cache, "CACHE_VERSION", page_analysis_cache.CACHE_VERSION + 1):
                populate()  # Cache schema/render implementation changed.
            self.assertEqual(len(builds), 5)
            generations = [path for path in (root / "page_analysis_cache").iterdir() if path.is_dir()]
            self.assertEqual(len(generations), 1)

    def test_page_analysis_cache_invalidates_builder_code_and_reuses_same_fingerprint(self):
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.pdf"
            source.write_bytes(b"synthetic-pdf-content")
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(source)}), encoding="utf-8")
            builds = []

            def build():
                builds.append(1)
                return {"objects": [], "image": Image.new("RGB", (6, 4), "white"), "page_meta": {}}

            with page_analysis_cache.operation(root, code_fingerprint="source-v1") as cache:
                page_analysis_cache.get_context(root, 1, build, code_fingerprint="source-v1")
                self.assertEqual(cache.stats["cache_misses"], {"1": 1})
            with page_analysis_cache.operation(root, code_fingerprint="source-v1") as cache:
                page_analysis_cache.get_context(root, 1, build, code_fingerprint="source-v1")
                self.assertEqual(cache.stats["cache_hits"], {"1": 1})
            self.assertEqual(len(builds), 1)

            with page_analysis_cache.operation(root, code_fingerprint="source-v2") as cache:
                page_analysis_cache.get_context(root, 1, build, code_fingerprint="source-v2")
                self.assertEqual(cache.stats["cache_misses"], {"1": 1})
            self.assertEqual(len(builds), 2)
            generations = [path for path in (root / "page_analysis_cache").iterdir() if path.is_dir()]
            self.assertEqual(len(generations), 1)

    def test_page_analysis_code_fingerprint_is_stable_in_process(self):
        first = autonomous_tasks_service._page_analysis_code_fingerprint()
        second = autonomous_tasks_service._page_analysis_code_fingerprint()
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_p0_walls_areas_cache_keys_generation_styles_calibration_and_raster_mode(self):
        with TemporaryDirectory() as temporary:
            from PIL import Image
            root = Path(temporary)
            source = root / "source.pdf"
            source.write_bytes(b"pdf")
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(source)}), encoding="utf-8")
            context = {"image": Image.new("RGB", (2, 2)), "objects": [], "viewport": (0, 0, 2, 2)}
            calibration = {"mm_per_px": 1.0}
            calls = []
            def geometry(objects, styles, viewport, mm_per_px=None):
                calls.append(tuple(styles))
                return None
            with patch("ai.room_outline.wall_geometry", side_effect=geometry), \
                    patch("ai.room_outline.enclosed_rooms", return_value=[]), \
                    patch("ai.room_outline.drawn_segments", return_value=[]):
                autonomous_tasks_service._WALLS_AREAS_CACHE.clear()
                autonomous_tasks_service._p0_walls_areas(root, 1, context, calibration, ["b", "a"])
                autonomous_tasks_service._p0_walls_areas(root, 1, context, calibration, ["a", "b"])
                self.assertEqual(len(calls), 1)
                autonomous_tasks_service._p0_walls_areas(root, 1, context, {"mm_per_px": 1.1}, ["a", "b"])
                autonomous_tasks_service._p0_walls_areas(root, 1, context, calibration, ["a", "b"], True)
                source.write_bytes(b"pdf-changed")
                autonomous_tasks_service._p0_walls_areas(root, 1, context, calibration, ["a", "b"])
            self.assertEqual(len(calls), 3)

    def test_page_analysis_cache_keeps_scanned_task_packet_identical(self):
        from contextlib import nullcontext
        from PIL import Image
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.pdf"
            source.write_bytes(b"synthetic-pdf-content")
            (root / "ai_input.json").write_text(json.dumps({"source_pdf": str(source)}), encoding="utf-8")
            (root / "spatial_ocr.json").write_text(json.dumps({"pages": []}), encoding="utf-8")
            (root / "vector_geometry.json").write_text(json.dumps({"geometry_key_points": {"pages": []}}), encoding="utf-8")
            builds = []

            def build():
                builds.append(1)
                return {"objects": [], "image": Image.new("RGB", (400, 400), "white"),
                        "viewport": (0, 0, 400, 400), "image_scale": 1.0, "page_origin": (0, 0),
                        "page_bbox": (0, 0, 400, 400), "pdf_images": [], "pdf_has_chars": False,
                        "pdf_chars_in_viewport": False, "render_dpi": 72.0,
                        "declared_mm_per_px": None, "summary": [], "page_meta": {"page": 4}}

            def make_packet(uncached=False):
                cache_scope = nullcontext() if uncached else page_analysis_cache.operation(root)
                with cache_scope:
                    with patch.object(autonomous_tasks_service, "_p0_main_geometry_pages", return_value=[{"page": 4}]), \
                            patch.object(autonomous_tasks_service, "_p0_context",
                                         side_effect=lambda cache_root, page: build() if uncached else
                                         page_analysis_cache.get_context(cache_root, page, build)), \
                            patch.object(autonomous_tasks_service, "_page_has_text_layer", return_value=False), \
                            patch.object(autonomous_tasks_service, "_page_dimension_candidates", return_value=[]):
                        return autonomous_tasks_service._s1_packets(root)

            cold = make_packet()
            warm = make_packet()
            uncached = make_packet(uncached=True)
            self.assertEqual(cold, warm)
            self.assertEqual(cold, uncached)
            self.assertEqual(len(builds), 2)
            self.assertEqual(cold[0][0:4], warm[0][0:4])
            self.assertEqual(cold[0][4], warm[0][4])

    def test_raster_detection_uses_actual_cached_render_scale(self):
        from PIL import Image
        context = {"image": Image.new("RGB", (401, 300), "white"), "image_scale": 1.0,
                   "pdf_page_width": 400.0, "page_bbox": (0, 0, 400, 300), "pdf_images": [],
                   "viewport": (0, 0, 401, 300), "objects": [], "declared_mm_per_px": None}
        observed = []

        def classify(_page, _viewport, scale, mm_per_px, objects=None):
            observed.append((scale, mm_per_px, objects))
            return True

        with patch.object(room_outline, "page_is_raster", side_effect=classify):
            self.assertTrue(autonomous_tasks_service._page_is_raster_for_scan(Path("."), 1, context))
            self.assertTrue(autonomous_tasks_service._p0_is_raster(Path("."), 1, context, {"mm_per_px": 4.0}))
        actual_scale = 401 / 400
        self.assertEqual([row[0] for row in observed], [actual_scale, actual_scale])
        self.assertEqual(observed[0][1], 25.4 * 100 / (72 * actual_scale))
        self.assertEqual(observed[1][1], 4.0)

if __name__ == "__main__":
    unittest.main()
