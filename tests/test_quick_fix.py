"""Quick fixes (backend/quick_fix_service.py): checked before anything is saved, applied through the existing routes,
and read by the calculation (blinds and awnings on the windows, cooled or not in the room selection)."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import calculation_service, need_answers_service, quick_fix_service as fix
from tests import test_draft_reference_rooms as reference


ROOMS = [{"room_id": "room-use:ground:bed-1", "label": "Bed 1", "name": "Bed 1", "level": "Ground", "area_m2": 12.0,
          "use_id": "house_bedroom", "people": 1, "kind": "comfort", "can_cool": True, "cooled": True},
         {"room_id": "room-use:ground:ens", "label": "Ens", "name": "Ens", "level": "Ground", "area_m2": 36.0,
          "use_id": "house_wet", "people": 0, "kind": "comfort", "can_cool": True, "cooled": True}]


class SaveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = {"id": "j", "review_dir": str(self.root)}
        screen = {"rooms": ROOMS, "uses": {"house_bedroom": "House bedroom", "garage": "Garage", "house_wet": "Wet area"}}
        for target, name, value in ((fix, "get", screen), (fix, "_apply_use", None), (need_answers_service, "apply", {})):
            patch.object(target, name, return_value=value).start()
        self.area = patch("backend.job_service.save_area_override").start()
        self.addCleanup(patch.stopall)

    def stored(self):
        return json.loads((self.root / fix.FILE).read_text())

    def test_the_set_15_garage_is_renamed_reused_and_left_uncooled_in_one_save(self):
        result = fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:ens", "name": "Garage", "use": "garage",
                                                         "cooled": False}]})
        room = self.stored()["rooms"]["room-use:ground:ens"]
        self.assertEqual((room["name"], room["cooled"], room["label"]), ("Garage", False, "Ens"))
        fix._apply_use.assert_called_once()
        self.assertEqual(fix._apply_use.call_args.args[2:4], ("room-use:ground:ens", "garage"))
        self.assertEqual(fix.cooled_choices(self.root), {"room-use:ground:ens": False})
        self.assertEqual(fix.display_names(self.root), {"room-use:ground:ens": "Garage"})
        self.assertTrue(any("not cooled" in text for text in result["applied"]))

    def test_area_and_people_go_through_the_existing_routes(self):
        fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:bed-1", "area_m2": 14.5, "people": 2}]})
        self.assertEqual(self.area.call_args.args[1]["area_m2"], 14.5)
        self.assertEqual(self.area.call_args.args[1]["room_id"], "room-use:ground:bed-1")
        sent = need_answers_service.apply.call_args.args[2]
        self.assertEqual((sent["kind"], sent["room"], sent["value"]), ("occupancy", "Bed 1", 2))

    def test_a_ceiling_height_goes_through_the_typed_heights(self):
        # The Rooms step keeps its changes for one Apply (19 Dec 2026), so the quick-fix save takes a room's ceiling
        # height too, saved as the Rooms step's height form saved it (job_service.save_height_override).
        with patch("backend.job_service.save_height_override") as height:
            result = fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:bed-1", "ceiling_height_mm": 2950}]})
        sent = height.call_args.args[1]
        self.assertEqual((sent["room_key"], sent["label"], sent["level_name"], sent["ceiling_height_mm"]),
                         ("room-use:ground:bed-1", "Bed 1", "Ground", 2950))
        self.assertIn("Bed 1 ceiling height: 2.95 m.", result["applied"])

    def test_a_ceiling_height_outside_1_8_to_15_m_saves_nothing(self):
        with patch("backend.job_service.save_height_override") as height:
            for bad in (1799, 15001, "3m", None, True):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:bed-1", "name": "Main"},
                                                            {"room_id": "room-use:ground:ens", "ceiling_height_mm": bad}]})
            height.assert_not_called()
        self.assertFalse((self.root / fix.FILE).exists())

    def test_one_bad_value_saves_nothing(self):
        for bad in ({"room_id": "room-use:ground:bed-1", "name": "Bed one", "area_m2": 0},
                    {"room_id": "room-use:ground:bed-1", "people": -1},
                    {"room_id": "room-use:ground:bed-1", "name": "  "},
                    {"room_id": "room-use:ground:bed-1", "use": "not_a_use"},
                    {"room_id": "room-use:ground:bed-1", "cooled": "no"},
                    {"room_id": "nowhere", "name": "X"}):
            with self.subTest(change=bad), self.assertRaises(ValueError):
                fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:bed-1", "name": "Main bedroom"}, bad]})
            self.assertFalse((self.root / fix.FILE).exists())
            self.area.assert_not_called()
        with self.assertRaisesRegex(ValueError, "where the glass"):
            fix.save(None, self.project, {"windows": [{"room": "Bed 1", "glass": {"u_value_w_m2k": 4.0, "shgc": 0.5}}]})
        with self.assertRaises(ValueError):
            fix.save(None, self.project, {"windows": [{"room": "Bed 1", "shade": {"kind": "awning", "depth_m": 30}}]})
        with self.assertRaises(ValueError):
            fix.save(None, self.project, {"windows": [{"room": "Kitchen", "blinds": "none"}]})

    def test_window_answers_are_stored_cleared_and_given_to_the_glass_answers(self):
        fix.save(None, self.project, {"windows": [
            {"room": "bed 1", "glass": {"preset": "nathers_hinged"}, "blinds": "venetian_light",
             "shade": {"kind": "awning", "depth_m": 0.9, "gap_m": 0.3}},
            {"room": "*", "blinds": "roller_dark"}]})
        windows = self.stored()["windows"]
        self.assertEqual(windows["Bed 1"], {"blinds": "venetian_light", "shade": {"kind": "awning", "depth_m": 0.9, "gap_m": 0.3}})
        self.assertEqual(windows["*"], {"blinds": "roller_dark"})
        glazing = json.loads((self.root / "glazing_answers.json").read_text())
        self.assertEqual((glazing["rooms"]["Bed 1"]["u_value_w_m2k"], glazing["rooms"]["Bed 1"]["shgc"]), (6.7, 0.57))
        fix.save(None, self.project, {"windows": [{"room": "Bed 1", "glass": "drawings", "blinds": "drawings", "shade": "drawings"}]})
        self.assertNotIn("Bed 1", self.stored()["windows"])
        self.assertEqual(json.loads((self.root / "glazing_answers.json").read_text())["rooms"], {})
        fix.save(None, self.project, {"windows": [{"room": "Bed 1", "shade": "none"}]})
        self.assertEqual(self.stored()["windows"]["Bed 1"], {"shade": None})

    def test_naming_a_room_back_to_its_label_removes_the_display_name(self):
        fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:bed-1", "name": "Main bedroom"}]})
        fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:bed-1", "name": "Bed 1"}]})
        self.assertEqual(fix.display_names(self.root), {})


class ApplyWindowsTests(unittest.TestCase):
    def test_the_rooms_answer_wins_field_by_field_over_every_window(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / fix.FILE).write_text(json.dumps({"windows": {
                "*": {"blinds": "roller_dark", "shade": {"kind": "eave", "depth_m": 0.6}},
                "Bed 1": {"blinds": "none"}, "Living": {"shade": None}}}))
            proposal = {"openings": [{"owner_room_label": "BED 1", "internal_shade": {"kind": "venetian"}},
                                     {"owner_room_label": "Living", "shade": {"kind": "awning", "depth_m": 2}},
                                     {"owner_room_label": "Hall"}]}
            bed, living, hall = fix.apply_windows(folder, proposal)["openings"]
        self.assertNotIn("internal_shade", bed)                       # "no blinds" removes the drawing's blind
        self.assertEqual(bed["shade"]["kind"], "eave")                # every window's eave still applies
        self.assertNotIn("shade", living)                             # "no shade" removes the drawn awning
        self.assertEqual(living["internal_shade"]["kind"], "roller")
        self.assertEqual((hall["internal_shade"]["colour"], hall["shade"]["depth_m"]), ("dark", 0.6))

    def test_without_answers_the_proposal_is_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            proposal = {"openings": [{"owner_room_label": "Bed 1", "shade": {"kind": "awning", "depth_m": 1}}]}
            self.assertEqual(fix.apply_windows(folder, json.loads(json.dumps(proposal))), proposal)


class ThroughTheCalculationTests(unittest.TestCase):
    """A blind and an awning entered as quick fixes reach the draft's glass, as on a schedule or a drawing."""

    def test_a_blind_and_an_awning_entered_as_fixes_reach_the_glass(self):
        case = next(row for row in reference.SUITE["cases"] if row["case_id"] == "A_west_shop")
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / fix.FILE).write_text(json.dumps({"windows": {"Shop": {
                "blinds": "venetian_light", "shade": {"kind": "awning", "depth_m": 1.2, "gap_m": 0.2}}}}))
            proposal = fix.apply_windows(folder, reference.proposal(case))
        model = reference.ai_preliminary.assemble({"spaces": []}, preliminary_proposal=proposal, site_location=reference.SITE,
                                                   design_weather_table=reference.DESIGN_TABLE, monthly_climate_table=reference.MONTHLY_TABLE)
        glazing = model["material"]["hourly_load_model"]["rooms"][0]["cooling_load"]["glazing_surfaces"][0]
        # 12 Dec 2026: inside blinds are recorded but not counted (the contractor's practice); the awning still counts.
        self.assertEqual(glazing["internal_shade"]["kind"], "venetian")
        self.assertEqual(glazing["window"]["internal_shading_factor"], 1.0)
        self.assertEqual(glazing["shade"]["depth_m"], 1.2)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / fix.FILE).write_text(json.dumps({"windows": {"Shop": {"shade": {"kind": "awning", "depth_m": 1.2, "gap_m": 0.2}}}}))
            awning_only = fix.apply_windows(folder, reference.proposal(case))
        awning_model = reference.ai_preliminary.assemble({"spaces": []}, preliminary_proposal=awning_only, site_location=reference.SITE,
                                                         design_weather_table=reference.DESIGN_TABLE, monthly_climate_table=reference.MONTHLY_TABLE)
        _plain_model, plain = reference.run(case)
        shaded = reference.ai_preliminary.calculate(model)
        gain = lambda report: sum(reference.room_hour(report, 1, hour, "Shop")["glazing_solar"]["heat_gain_sensible_kw"]
                                  for hour in range(24))
        self.assertLess(gain(shaded), gain(plain))                                   # the awning's shadow
        self.assertAlmostEqual(gain(shaded), gain(reference.ai_preliminary.calculate(awning_model)), places=6)   # the blind adds nothing


class CooledChoiceTests(unittest.TestCase):
    def test_a_saved_choice_decides_the_room_unless_the_request_chooses(self):
        scope = {"candidates": [{"key": "a", "status": "calculated", "area_m2": 10, "include": True},
                                {"key": "b", "status": "calculated", "area_m2": 10, "include": True},
                                {"key": "c", "status": "needs_use", "area_m2": None}]}
        rows = {row["key"]: row["include"] for row in calculation_service._rows(scope, {**{"a": False, "c": True}, **{}})}
        self.assertEqual(rows, {"a": False, "b": True, "c": False})        # a room with no area can't be cooled by a tick
        rows = {row["key"]: row["include"] for row in calculation_service._rows(scope, {**{"a": False}, **{"a": True}})}
        self.assertTrue(rows["a"])


if __name__ == "__main__":
    unittest.main()


TRACE = {"trace_id": "t1", "room_id": "room-use:ground:bed-1", "page": 2, "points_image_px": [[0, 0], [100, 0], [100, 50], [0, 50], [0, 0]],
         "calibration": {"status": "calibrated", "mm_per_px": 40}, "edges": [{"index": 0, "boundary": "external"}],
         "openings": [{"opening_id": "w1", "mark": "W01", "edge_index": 0, "width_m": 1.0, "sill_height_m": 0.9, "head_height_m": 2.1}]}


class TypedSizeTests(unittest.TestCase):
    """Typed wall lengths and window sizes (step 3, 19 Dec 2026): a length changes only that wall (user's choice)."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = {"id": "j", "review_dir": str(self.root)}
        (self.root / "reviewer_room_geometry.json").write_text(json.dumps({"records": [TRACE]}))
        patch.object(fix, "get", return_value={"rooms": ROOMS, "uses": {}}).start()
        self.addCleanup(patch.stopall)

    def proposal(self):
        return {"surfaces": [{"surface_key": "s0", "physical_type": "wall", "reviewer_trace_id": "t1", "edge_index": 0,
                              "gross_area_m2": 4.0 * 2.7},                              # drawn: 100 px × 40 mm = 4 m
                             {"surface_key": "s1", "physical_type": "wall", "reviewer_trace_id": "t1", "edge_index": 1,
                              "gross_area_m2": 2.0 * 2.7}],
                "openings": [{"opening_key": "w1", "host_surface_key": "s0", "width_m": 1.0, "height_m": 1.2,
                              "opening_area_m2": 1.2, "quantity": 1}]}

    def test_a_wall_length_and_window_size_are_kept_and_applied_to_that_wall_and_window_only(self):
        result = fix.save(None, self.project, {"wall_lengths": [{"trace_id": "t1", "edge_index": 0, "length_m": 5}],
                                               "window_sizes": [{"opening_key": "w1", "width_m": 2, "height_m": 1.5}]})
        self.assertEqual(result["applied"], ["Wall 1 of Bed 1: 5 m long.", "Window W01: 2 m wide, 1.5 m high."])
        proposal = fix.apply_sizes(self.root, self.proposal())
        wall, other = proposal["surfaces"]
        self.assertAlmostEqual(wall["gross_area_m2"], 5.0 * 2.7)                  # the height stays as it was
        self.assertEqual(wall["typed_length_m"], 5.0)
        self.assertAlmostEqual(other["gross_area_m2"], 2.0 * 2.7)                 # the other wall is as drawn
        window = proposal["openings"][0]
        self.assertEqual((window["width_m"], window["height_m"], window["opening_area_m2"]), (2.0, 1.5, 3.0))
        edge = job_service_envelope(self.root)["edges"][0]
        self.assertEqual((edge["length_m"], edge["typed_length_m"]), (4.0, 5.0))

    def test_back_as_drawn_gives_the_drawn_sizes_again(self):
        fix.save(None, self.project, {"wall_lengths": [{"trace_id": "t1", "edge_index": 0, "length_m": 5}],
                                      "window_sizes": [{"opening_key": "w1", "width_m": 2, "height_m": 1.5}]})
        fix.save(None, self.project, {"wall_lengths": [{"trace_id": "t1", "edge_index": 0, "length_m": None}],
                                      "window_sizes": [{"opening_key": "w1", "width_m": None, "height_m": None}]})
        self.assertEqual(fix.apply_sizes(self.root, self.proposal()), self.proposal())

    def test_a_wall_is_never_left_smaller_than_its_glass(self):
        fix.save(None, self.project, {"wall_lengths": [{"trace_id": "t1", "edge_index": 0, "length_m": 0.2}]})
        wall = fix.apply_sizes(self.root, self.proposal())["surfaces"][0]
        self.assertAlmostEqual(wall["gross_area_m2"], 1.2)
        self.assertIn("counted as glass only", wall["phase1_assumption"])

    def test_a_bad_size_or_unknown_wall_saves_nothing(self):
        for bad in ({"wall_lengths": [{"trace_id": "t1", "edge_index": 0, "length_m": 0}]},
                    {"wall_lengths": [{"trace_id": "t1", "edge_index": 0, "length_m": "long"}]},
                    {"wall_lengths": [{"trace_id": "t1", "edge_index": 7, "length_m": 3}]},
                    {"wall_lengths": [{"trace_id": "t1", "edge_index": "0", "length_m": 3}]},
                    {"window_sizes": [{"opening_key": "w1", "width_m": 2}]},
                    {"window_sizes": [{"opening_key": "w1", "width_m": 2, "height_m": 11}]},
                    {"window_sizes": [{"opening_key": "nowhere", "width_m": 1, "height_m": 1}]}):
            with self.subTest(change=bad), self.assertRaises(ValueError):
                fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:bed-1", "name": "Main"}], **bad})
        self.assertFalse((self.root / fix.FILE).exists())

    def test_other_quick_fixes_keep_the_typed_sizes(self):
        fix.save(None, self.project, {"wall_lengths": [{"trace_id": "t1", "edge_index": 0, "length_m": 5}]})
        fix.save(None, self.project, {"rooms": [{"room_id": "room-use:ground:bed-1", "name": "Main"}]})
        self.assertEqual(fix.read(self.root)["wall_lengths"]["t1:0"]["length_m"], 5.0)


def job_service_envelope(root):
    from backend import job_service
    return job_service.envelope_rooms(root)["room-use:ground:bed-1"]
