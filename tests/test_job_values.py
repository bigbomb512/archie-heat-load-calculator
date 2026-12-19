"""The job's table of values (ai/job_values.py): only the values a person can change or Archie may need help with,
each with where it came from (docs/superpowers/specs/2026-12-19-job-values-table-design.md)."""
import unittest

from ai import job_values


def _model_room(**extra):
    room = {"room_id": "room-abc", "source_room_id": "room-use:first-floor:bedroom-2", "name": "Bedroom 2",
            "area_m2": 19.31, "occupancy": 1.0, "ceiling_height_mm": 2700.0,
            "cooling_load": {
                "envelope_surfaces": [
                    {"kind": "opaque_wall", "edge_index": 2, "boundary_condition": "", "area_m2": 7.128,
                     "area_derivation": {"gross_area_m2": 9.6659}, "u_value_w_m2k": 0.3962},
                    {"kind": "opaque_wall", "edge_index": 1, "boundary_condition": "internal", "area_m2": 13.056,
                     "area_derivation": {"gross_area_m2": 13.0555}},
                    {"kind": "roof", "edge_index": None, "area_m2": 19.31},
                ],
                "glazing_surfaces": [{"edge_index": 2, "explicit_opening_area_m2": 2.5375, "glazing_value_origin": "controlled_preliminary_profile",
                                      "shading_category": "unshaded", "confidence": 0.65,
                                      "window": {"u_value_w_m2k": 6.7, "shgc": 0.7}}]}}
    room.update(extra)
    return room


def _ledger(area_origin="ai_determined", area_confidence=0.45, height_origin="preliminary_fallback"):
    return [{"room_id": "room-abc", "field": "area_m2", "value": 19.31, "origin": area_origin, "confidence": area_confidence},
            {"room_id": "room-abc", "field": "ceiling_height_mm", "value": 2700.0, "origin": height_origin, "confidence": 0.35}]


def _plan_row(**extra):
    row = {"room_id": "room-use:first-floor:bedroom-2", "name": "Bedroom 2", "level": "First Floor", "area_m2": 19.31,
           "kind": "comfort", "included": True,
           "use": {"taxonomy_id": "house_bedroom", "classification_origin": "ai_profile", "confidence_band": "low"},
           "occupancy": {"value": 1, "origin": "household_rule", "confidence": 0.7}}
    row.update(extra)
    return row


def _table(plan_rows=None, rooms=None, ledger=None, fixes=None, area_read=None, setup=None):
    return job_values.table(plan_rows or [_plan_row()], rooms or [_model_room()], ledger if ledger is not None else _ledger(),
                            fixes or {"rooms": {}, "windows": {}}, area_read or {}, setup or {})


class JobValuesTests(unittest.TestCase):
    def test_a_room_row_holds_only_the_changeable_values(self):
        row = _table()["rooms"][0]
        self.assertEqual(set(row), {"room_id", "label", "level", "name", "area_m2", "ceiling_height_mm", "use", "people",
                                    "cooled", "walls", "windows"})
        self.assertEqual(set(row["walls"][0]), {"edge", "length_m", "beyond"})
        self.assertEqual(set(row["windows"][0]), {"edge", "area_m2", "u_value", "shgc", "blinds", "shade"})
        for name in ("name", "area_m2", "ceiling_height_mm", "use", "people", "cooled"):
            self.assertLessEqual(set(row[name]), {"value", "from", "needs_help", "read"}, name)

    def test_values_and_where_they_came_from(self):
        row = _table()["rooms"][0]
        # A value Archie has is never flagged here, whatever its confidence: the job's to-do list decides what to ask.
        self.assertEqual(row["area_m2"], {"value": 19.31, "from": "ai", "needs_help": False})
        self.assertEqual(row["ceiling_height_mm"], {"value": 2700.0, "from": "default", "needs_help": False})
        self.assertEqual(row["use"], {"value": "house_bedroom", "from": "ai", "needs_help": False})
        self.assertEqual(row["people"], {"value": 1, "from": "default", "needs_help": False})
        self.assertEqual(row["cooled"], {"value": True, "from": "default", "needs_help": False})
        self.assertEqual(row["name"], {"value": "Bedroom 2", "from": "drawing", "needs_help": False})

    def test_walls_have_their_length_and_what_is_beyond(self):
        walls = _table()["rooms"][0]["walls"]
        self.assertEqual([wall["edge"] for wall in walls], [1, 2])
        self.assertEqual(walls[1]["length_m"]["value"], round(9.6659 / 2.7, 3))
        self.assertEqual(walls[1]["beyond"]["value"], "outside")
        self.assertEqual(walls[0]["beyond"]["value"], "internal")

    def test_a_typed_area_is_the_contractors_with_archies_reading_kept(self):
        row = _table(ledger=_ledger(area_origin="edited", area_confidence=1.0), area_read={"room-use:first-floor:bedroom-2": 17.31})["rooms"][0]
        self.assertEqual(row["area_m2"], {"value": 19.31, "from": "contractor", "needs_help": False, "read": 17.31})

    def test_a_drawing_area_with_high_confidence_needs_no_help(self):
        row = _table(ledger=_ledger(area_origin="pdf_evidence", area_confidence=0.9))["rooms"][0]
        self.assertEqual(row["area_m2"], {"value": 19.31, "from": "drawing", "needs_help": False})

    def test_a_person_s_cooled_choice_and_new_name(self):
        fixes = {"rooms": {"room-use:first-floor:bedroom-2": {"cooled": False, "name": "Guest room"}}, "windows": {}}
        row = _table(fixes=fixes)["rooms"][0]
        self.assertEqual(row["cooled"], {"value": False, "from": "contractor", "needs_help": False, "read": True})
        self.assertEqual(row["name"], {"value": "Guest room", "from": "contractor", "needs_help": False, "read": "Bedroom 2"})

    def test_a_room_not_cooled_keeps_only_what_turns_it_on_and_needs_no_help(self):
        row = _table(plan_rows=[_plan_row(room_id="room-use:ground:driveway", name="Driveway", area_m2=985.8, kind="other",
                                          included=False, use={}, occupancy={})])["rooms"][0]
        self.assertEqual(set(row), {"room_id", "label", "level", "name", "area_m2", "use", "cooled"})
        self.assertEqual(row["cooled"], {"value": False, "from": "default", "needs_help": False})
        self.assertFalse(any(row[name]["needs_help"] for name in ("name", "area_m2", "use", "cooled")))

    def test_a_cooled_room_still_waiting_for_its_area_needs_help(self):
        row = _table(plan_rows=[_plan_row(area_m2=None)], ledger=[])["rooms"][0]
        self.assertEqual(row["area_m2"], {"value": None, "from": "default", "needs_help": True})

    def test_window_blinds_and_shade_answers_are_the_contractors(self):
        fixes = {"rooms": {}, "windows": {"Bedroom 2": {"blinds": "venetian", "shade": {"kind": "awning", "depth_m": 0.6}}}}
        window = _table(fixes=fixes)["rooms"][0]["windows"][0]
        self.assertEqual(window["blinds"], {"value": "venetian", "from": "contractor", "needs_help": False})
        self.assertEqual(window["shade"]["from"], "contractor")
        plain = _table()["rooms"][0]["windows"][0]
        self.assertEqual(plain["blinds"], {"value": "none", "from": "default", "needs_help": False})
        self.assertEqual(plain["u_value"], {"value": 6.7, "from": "default", "needs_help": False})

    def test_job_values(self):
        job = _table(setup={"address": "139A Burns Road", "address_confirmed": True, "building_type": "house", "above": ""})["job"]
        self.assertEqual(job["address"], {"value": "139A Burns Road", "from": "contractor", "needs_help": False})
        self.assertEqual(job["above"], {"value": None, "from": "default", "needs_help": True})

    def test_every_origin_name_maps_to_one_of_four_sources(self):
        for origin in ("edited", "operator_answer", "contractor_override", "pdf_evidence", "project_evidence",
                       "ai_geometry", "ai_determined", "ai_profile", "preliminary_fallback", "household_rule", None, "unknown"):
            self.assertIn(job_values.source(origin), {"drawing", "ai", "default", "contractor"})


class WallGroupingTests(unittest.TestCase):
    # Casa Nova (mechanical set), 19 Dec 2026: one 4,316 m² floor had 460 wall pieces on 49 outline edges. A person
    # changes an edge, not a piece: one wall per edge and far side, its pieces' lengths added.
    def test_pieces_of_one_edge_are_one_wall(self):
        def piece(edge, gross, beyond="adjacent_tenancy"):
            return {"kind": "opaque_wall", "edge_index": edge, "boundary_condition": beyond,
                    "area_derivation": {"gross_area_m2": gross}}
        room = {"cooling_load": {"envelope_surfaces": [piece(0, 2.7), piece(0, 5.4), piece(1, 8.1),
                                                       piece(1, 2.7, "outside")]}}
        walls = job_values._walls(room, 2700)
        self.assertEqual([(wall["edge"], wall["length_m"]["value"], wall["beyond"]["value"]) for wall in walls],
                         [(0, 3.0, "adjacent_tenancy"), (1, 3.0, "adjacent_tenancy"), (1, 1.0, "outside")])


class NeedsHelpTests(unittest.TestCase):
    # Turramurra, 19 Dec 2026: a confidence rule flagged area, height and people on all 16 cooled rooms, so the flag
    # said nothing. Now it means only that Archie has no value.
    def test_only_a_missing_value_needs_help(self):
        self.assertTrue(job_values._value(None, "default")["needs_help"])
        self.assertTrue(job_values._value("unresolved", "ai")["needs_help"])
        for value in (0, 2700.0, "outside", False):
            self.assertFalse(job_values._value(value, "default")["needs_help"], value)


if __name__ == "__main__":
    unittest.main()


class TypedSizeSourceTests(unittest.TestCase):
    """Wall lengths and window sizes typed on the Rooms step (step 3) are the contractor's in the table."""

    def test_a_typed_wall_length_and_window_size_are_the_contractors(self):
        from ai import job_values
        room = {"cooling_load": {
            "envelope_surfaces": [{"kind": "opaque_wall", "edge_index": 0, "reviewer_trace_id": "t1", "area_m2": 13.5},
                                  {"kind": "opaque_wall", "edge_index": 1, "reviewer_trace_id": "t1", "area_m2": 8.1}],
            "glazing_surfaces": [{"edge_index": 0, "explicit_opening_area_m2": 4.4, "area_value_origin": "contractor_override"},
                                 {"edge_index": 0, "explicit_opening_area_m2": 2.4, "area_value_origin": "read_from_schedule"}]}}
        fixes = {"wall_lengths": {"t1:0": {"length_m": 5.0}}}
        walls = job_values._walls(room, 2700, fixes)
        self.assertEqual([(row["length_m"]["value"], row["length_m"]["from"]) for row in walls], [(5.0, "contractor"), (3.0, "ai")])
        windows = job_values._windows(room, "Bedroom 5", fixes)
        self.assertEqual([row["area_m2"]["from"] for row in windows], ["contractor", "ai"])
