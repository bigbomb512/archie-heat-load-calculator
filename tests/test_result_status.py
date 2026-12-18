#!/usr/bin/env python3
"""What in a result is still assumed, a placeholder or still to find."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend import job_service, result_status_service as status, skill_workflow_service


def write(root, name, value):
    (Path(root) / name).write_text(json.dumps(value))


class GatherTests(unittest.TestCase):
    def test_every_kind_of_gap_is_found_and_ordered_to_find_first(self):
        with tempfile.TemporaryDirectory() as folder:
            write(folder, "hourly_ai_preliminary_load_report.json", {
                "design_conditions_basis": {"design_day": {"site_specific": False}, "sun": {"site_specific": False}, "site": {"confirmed": False}},
                "included_scope_peak": {"components": {"glazing_solar": {"total_kw": 2}}}})
            write(folder, "internal_gains_resolution.json", {"records": [
                {"room_id": "r:shop", "original_label": "Shop", "status": "provisional", "fields": {
                    "occupancy_count": {"origin": "controlled_preliminary_profile"}, "lighting_load_w": {"origin": "unresolved"},
                    "equipment": {"origin": "direct_project_evidence"}}},
                {"room_id": "r:kitchen", "original_label": "Kitchen", "status": "provisional", "fields": {
                    "occupancy_count": {"origin": "contractor_override"}, "lighting_load_w": {"origin": "contractor_override"},
                    "equipment": {"origin": "direct_project_evidence"}}},
                {"room_id": "r:cool", "original_label": "Coolroom", "status": "excluded", "fields": {"occupancy_count": {"origin": "unresolved"}}}],
                "schedules": [{"room_id": "r:shop", "origin": "controlled_preliminary_profile"}, {"room_id": "r:kitchen", "origin": "direct_project_evidence"}]})
            write(folder, "page_extraction.json", {"equipment_appliances": {"run": "r1", "findings": [
                {"id": "eq:fridge", "value": {"code": "E21", "name": "UB FRIDGE"}}, {"id": "eq:oven", "value": {"code": "E06", "name": "COMBI OVEN", "under_hood": True}},
                {"id": "eq:tv", "value": {"name": "TV"}}]}})
            write(folder, "page_extraction_decisions.json", {"equipment_appliances": {
                "eq:fridge": {"status": "accepted", "run": "r1", "value": {"code": "E21", "name": "UB FRIDGE", "rated_input_w": 350, "heat_to_space_factor": 1.0}},
                "eq:oven": {"status": "accepted", "run": "r1", "value": {"code": "E06", "name": "COMBI OVEN", "rated_input_w": 18000, "heat_to_space_factor": 0.3}}}})
            write(folder, "exhaust_answers.json", {"rooms": {"Kitchen": {"lps": 1200, "method": "through_space", "method_assumed": True}}})
            review = {"answers": {"information_needs:needs:1": {"target": "Tenancy", "field": "operating_hours"}}, "findings": [
                {"id": "information_needs:needs:0", "subskill_id": "information_needs", "field": "needs",
                 "value": {"target": "E06 Combi oven", "field": "rated_input_w", "why": "No rating printed.", "where_to_look": "spec sheet"}},
                {"id": "information_needs:needs:1", "subskill_id": "information_needs", "field": "needs", "value": {"target": "Tenancy", "field": "operating_hours"}},
                {"id": "lighting_evidence:lighting:0", "subskill_id": "lighting_evidence", "field": "lighting", "status": "proposed"}]}
            empty_sheet = {"hash": "t", "records": [], "patterns": {}, "waiting": [], "diagnostics": [], "error": ""}
            with patch.object(skill_workflow_service, "get", return_value=review), patch.object(job_service, "job_setup", return_value={"above": ""}), \
                    patch("ai.equipment_catalogue.load_typical", return_value=empty_sheet):
                result = status.gather(None, {"id": "j", "review_dir": folder})
        items = result["items"]
        texts = {(row["kind"], row["topic"]): row for row in items}
        self.assertEqual([row["kind"] for row in items], sorted((row["kind"] for row in items), key=status.ORDER.get))
        self.assertIn(("to_find", "E06 Combi oven"), texts)                         # unanswered need
        self.assertNotIn(("to_find", "Tenancy"), texts)                             # answered need
        self.assertIn("1 finding(s)", texts[("to_find", "PDF review")]["text"])
        # No rooms are known here: the fridge and TV get generic values but no room; the oven (cooking) has no value.
        self.assertEqual(texts[("to_find", "Equipment with no room")]["detail"], "E21 UB FRIDGE, TV")
        self.assertEqual(texts[("to_find", "Equipment with no value")]["detail"], "E06 COMBI OVEN")
        self.assertEqual({row["topic"] for row in items if row["kind"] == "not_set"}, {"Site", "Roof"})
        self.assertIn("1200 L/s assumed", texts[("assumed", "Kitchen")]["text"])
        shop = [row["text"] for row in items if row["topic"] == "Shop"]
        self.assertTrue(any("people (typical density), lighting (typical W/m²)" in text for text in shop))
        self.assertTrue(any("Opening hours are typical" in text for text in shop))
        self.assertFalse(any(row["topic"] in {"Kitchen", "Coolroom"} and row["kind"] == "typical" for row in items))
        self.assertNotIn(("placeholder", "Equipment"), texts)
        self.assertIn(("typical", "Windows"), texts)
        self.assertEqual({row["topic"] for row in items if row["kind"] == "placeholder"} - {"Equipment"}, {"Weather", "Sun"})

    def test_findings_that_set_no_input_are_not_to_find(self):
        # The sample house (16 Dec 2026): sheet identities, revision records, naming notes and site clues. None of
        # them changes the load, so none is on the to-find list; they stay in the AI detail on the Read page.
        def rows(subskill, field, count):
            return [{"id": f"{subskill}:{field}:{index}", "subskill_id": subskill, "field": field, "status": "proposed"}
                    for index in range(count)]
        findings = (rows("page_inventory", "sheet_identity", 9) + rows("revision_history", "revision", 10)
                    + rows("room_identity_use", "naming_note", 7) + rows("site_clue_extraction", "site", 3))
        result = self._gather_with_findings(findings)
        self.assertFalse([row for row in result["items"] if row["topic"] == "PDF review"])

    def test_an_open_finding_that_sets_an_input_is_still_to_find(self):
        findings = [{"id": "occupancy_seating:occupancy:0", "subskill_id": "occupancy_seating", "field": "occupancy", "status": "proposed"},
                    {"id": "occupancy_seating:occupancy:1", "subskill_id": "occupancy_seating", "field": "occupancy", "status": "accepted"},
                    {"id": "page_inventory:sheet_identity:0", "subskill_id": "page_inventory", "field": "sheet_identity", "status": "proposed"}]
        items = [row for row in self._gather_with_findings(findings)["items"] if row["topic"] == "PDF review"]
        self.assertEqual(len(items), 1)
        self.assertIn("1 finding(s)", items[0]["text"])

    def test_open_area_and_outline_findings_are_still_to_find(self):
        # Accepting these applies room areas or outlines (skill_workflow_service.decide), so they change the load.
        findings = [{"id": "scanned_printed_areas:pages:0", "subskill_id": "scanned_printed_areas", "field": "pages", "status": "proposed"},
                    {"id": "room_boundaries_areas:rooms:0", "subskill_id": "room_boundaries_areas", "field": "rooms", "status": "proposed"},
                    {"id": "room_boundaries_areas:rooms:1", "subskill_id": "room_boundaries_areas", "field": "rooms", "status": "accepted"}]
        items = [row for row in self._gather_with_findings(findings)["items"] if row["topic"] == "PDF review"]
        self.assertEqual(len(items), 1)
        self.assertIn("2 finding(s)", items[0]["text"])

    def _gather_with_findings(self, findings):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(skill_workflow_service, "get", return_value={"answers": {}, "findings": findings}), \
                patch.object(job_service, "job_setup", return_value={"above": "roof"}):
            return status.gather(None, {"id": "j", "review_dir": folder})

    def test_a_room_topped_up_to_its_equipment_allowance_is_listed_as_typical(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(skill_workflow_service, "get", return_value={}), \
                patch.object(job_service, "job_setup", return_value={"above": "roof"}):
            write(folder, "hourly_ai_preliminary_load_report.json", {"scenario_results": [{"rooms": [
                {"name": "Shop", "hours": [{"contributions": [{"inputs": {"sources": [
                    {"name": "POS"}, {"name": "Typical equipment allowance top-up (listed items are below the room's typical level)"}]}}]}]},
                {"name": "Kitchen", "hours": [{"contributions": [{"inputs": {"sources": [{"name": "Combi oven"}]}}]}]}]}]})
            result = status.gather(None, {"id": "j", "review_dir": folder})
        topped = [row for row in result["items"] if "topped up" in row["text"]]
        self.assertEqual([(row["kind"], row["topic"]) for row in topped], [("typical", "Shop")])

    def test_design_days_from_the_nearest_listed_location_are_named(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(skill_workflow_service, "get", return_value={}), \
                patch.object(job_service, "job_setup", return_value={"above": "roof"}):
            write(folder, "hourly_ai_preliminary_load_report.json", {"design_conditions_basis": {"design_day": {
                "site_specific": True, "origin": "design_temperature_table_nearest_location", "location": "Sydney",
                "distance_km": 14.4, "far_from_site": False, "label": "Summer design days for Sydney"}}})
            result = status.gather(None, {"id": "j", "review_dir": folder})
        weather = [row for row in result["items"] if row["topic"] == "Weather"]
        self.assertEqual([row["kind"] for row in weather], ["assumed"])
        self.assertIn("Sydney, the nearest listed location (14.4 km)", weather[0]["text"])

    def test_a_summer_only_job_says_the_other_months_are_not_checked(self):
        for calculated, expected in ((False, ["assumed"]), (True, [])):
            with tempfile.TemporaryDirectory() as folder, patch.object(skill_workflow_service, "get", return_value={}), \
                    patch.object(job_service, "job_setup", return_value={"above": "roof"}):
                write(folder, "hourly_ai_preliminary_load_report.json", {"design_conditions_basis": {
                    "design_day": {"site_specific": True, "origin": "design_temperature_table_chosen_location",
                                   "months": {"calculated": calculated, "label": "Only the summer design day"}},
                    "sun": {"site_specific": True}}})
                result = status.gather(None, {"id": "j", "review_dir": folder})
            seasons = [row for row in result["items"] if row["topic"] == "Seasons"]
            self.assertEqual([row["kind"] for row in seasons], expected)
            self.assertFalse([row for row in result["items"] if row["topic"] == "Sun"])
        with tempfile.TemporaryDirectory() as folder, patch.object(skill_workflow_service, "get", return_value={}), \
                patch.object(job_service, "job_setup", return_value={"above": "roof"}):
            write(folder, "hourly_ai_preliminary_load_report.json", {"design_conditions_basis": {"design_day": {
                "site_specific": True, "months": {"calculated": True, "warning": "NASA POWER's grid square likely runs hotter"}}}})
            result = status.gather(None, {"id": "j", "review_dir": folder})
        self.assertIn("grid square", next(row for row in result["items"] if row["topic"] == "Seasons")["text"])

    def test_a_job_with_nothing_calculated_or_answered_gives_only_what_it_can(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(skill_workflow_service, "get", return_value={}), \
                patch.object(job_service, "job_setup", return_value={"above": "roof"}):
            result = status.gather(None, {"id": "j", "review_dir": folder})
        self.assertEqual((result["items"], result["calculated"]), ([], False))


class GlassAndRoofTests(unittest.TestCase):
    """The glass and roof lines name what the calculation used (the contractor's report prints them beside its tables)."""

    def gather(self, glazing_source, dwelling, roof=False, above=""):
        with tempfile.TemporaryDirectory() as folder, patch.object(skill_workflow_service, "get", return_value={}), \
                patch.object(job_service, "job_setup", return_value={"above": above}):
            write(folder, "hourly_ai_preliminary_load_report.json", {
                "included_scope_peak": {"components": {"glazing_solar": {"total_kw": 2}}}})
            surfaces = [{"kind": "roof", "boundary_method": "external"}] if roof else []
            write(folder, "ai_preliminary_input_set.json", {
                "room_use_resolution": {"dwelling_context": {"is_dwelling": dwelling}},
                "material": {"hourly_load_model": {"rooms": [{"room_id": "r1", "name": "Living", "cooling_load": {
                    "envelope_surfaces": surfaces, "glazing_surfaces": [{"source": glazing_source}]}}]}}})
            return {row["topic"]: row["text"] for row in status.gather(None, {"id": "j", "review_dir": folder})["items"]}

    def test_a_house_without_a_certificate_names_the_nathers_default_window(self):
        items = self.gather("NatHERS default window ALM-002-01 A, Aluminium B, single clear: U 6.7, SHGC 0.7", True)
        self.assertIn("NatHERS default window", items["Windows"])
        self.assertNotIn("U 5.8", items["Windows"])

    def test_a_shop_on_the_packs_glass_still_says_generic_single_glazing(self):
        self.assertIn("U 5.8, SHGC 0.45", self.gather("AI preliminary assumption pack au-preliminary-v3: retail", False)["Windows"])

    def test_glass_read_from_a_certificate_needs_no_line(self):
        self.assertNotIn("Windows", self.gather("NatHERS certificate (page 20): 3 window(s) in Living", True))

    def test_the_tenancy_roof_question_only_applies_to_a_tenancy_without_roofs(self):
        self.assertIn("Roof", self.gather("x", False))
        self.assertNotIn("Roof", self.gather("x", True))                 # a house's levels decide its roof
        self.assertNotIn("Roof", self.gather("x", False, roof=True))     # roofs are already in the model


class TypedSiteAddressTests(unittest.TestCase):
    """An address typed on the check screen is the user's own confirmation: no "isn't confirmed" line for it. The
    calculation's own site basis (design_conditions_basis) is left as it is."""

    def site_lines(self, project, confirmed_address, setup=None):
        with tempfile.TemporaryDirectory() as folder:
            if setup is not None:
                write(folder, "job_setup.json", setup)
            write(folder, "hourly_ai_preliminary_load_report.json", {"design_conditions_basis": {
                "site": {"confirmed": False, "address": confirmed_address, "basis": "", "label": "Site location not confirmed"}}})
            if confirmed_address:
                write(folder, "site_location_resolution.json", {"schema_version": 1, "confirmed_address": confirmed_address})
            with patch.object(skill_workflow_service, "get", return_value={}):
                items = status.gather(None, {"id": "j", "review_dir": folder, **project})["items"]
        return [row["text"] for row in items if row["topic"] == "Site"]

    def test_typed_address_has_no_unconfirmed_line(self):
        self.assertEqual(self.site_lines({"start_status": "started"}, "12 Smith St, Pennant Hills NSW 2120"), [])

    def test_address_left_to_archie_still_needs_confirming(self):
        self.assertEqual(self.site_lines({"start_status": "started"}, ""), ["The site address isn't confirmed."])

    def test_address_confirmed_on_review_needs_no_confirming(self):
        # Review's "Confirm site" (PR D): an older job too. The mark is in job_setup.json, which no load reads.
        self.assertEqual(self.site_lines({}, "", setup={"address": "27 Kurrajong Close, Pennant Hills NSW 2120",
                                                         "address_confirmed": True}), [])

    def test_a_blank_address_is_never_confirmed(self):
        self.assertEqual(self.site_lines({}, "", setup={"address": "", "address_confirmed": True}),
                         ["The site address isn't confirmed."])

    def test_older_job_is_unchanged(self):
        # A job from before the check screen keeps the line until its site is located, as it always did.
        self.assertEqual(self.site_lines({}, "12 Smith St, Pennant Hills NSW 2120"), ["The site address isn't confirmed."])


if __name__ == "__main__":
    unittest.main()
