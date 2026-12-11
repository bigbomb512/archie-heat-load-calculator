import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import productization, room_comparison


def _hour(hour, total, parts):
    return {"hour": hour, "total_kw": total, "sensible_kw": total, "latent_kw": 0.0,
            "components": {name: {"sensible_kw": kw, "latent_kw": 0.0, "total_kw": kw} for name, kw in parts.items()}}


def _room(name, level, area, peak_kw, hour, parts):
    return {"room_id": name.lower(), "name": name, "level": level, "area_m2": area, "height_mm": 2700.0,
            "volume_m3": area * 2.7, "people": 2, "lighting_w_m2": 5, "equipment_w": 300.0,
            "glass_by_facing_m2": {"N": 3.0, "W": 1.5}, "external_wall_m2": 12.0, "roof_exposed": True,
            "peak": {"design_total_kw": peak_kw, "sensible_kw": peak_kw - 0.1, "latent_kw": 0.1, "hour": hour},
            "month": "January", "hours": [_hour(h, 0.5, {}) for h in range(24) if h != hour] + [_hour(hour, peak_kw, parts)]}


DETAILS = {
    "name": "Sample house", "total_kw": 17.69, "peak_month": "January", "peak_hour": 17,
    "not_cooled": ["Garage", "Laundry"],
    "engineer_rooms": [
        _room("Living", "Ground", 40.0, 3.2, 16, {"glazing_solar": 1.5, "solar": 0.2, "envelope": 0.6, "glazing_conduction": 0.3,
                                                  "people": 0.3, "lighting": 0.2, "infiltration": 0.1}),
        _room("=SUM(A1)", "First", 12.0, 1.1, 15, {"glazing_solar": 0.6, "envelope": 0.5}),
    ],
}


def _rows(text):
    return list(csv.reader(io.StringIO(text)))


class RoomComparisonSheet(unittest.TestCase):
    def setUp(self):
        self.rows = _rows(room_comparison.sheet(DETAILS))
        self.header_at = next(index for index, row in enumerate(self.rows) if row and row[0] == "Level")
        self.header = self.rows[self.header_at]

    def cell(self, room_row, column):
        return room_row[self.header.index(column)]

    def test_one_row_per_room_with_archie_inputs_and_peak(self):
        living = self.rows[self.header_at + 2]
        self.assertEqual((self.cell(living, "Room"), self.cell(living, "Level")), ("Living", "Ground"))
        self.assertEqual(self.cell(living, "Area m²"), "40.0")
        self.assertEqual(self.cell(living, "Glass by facing m²"), "N 3.0; W 1.5")
        self.assertEqual((self.cell(living, "Peak"), self.cell(living, "Archie total kW")), ("January 16:00", "3.20"))
        self.assertEqual(self.cell(living, "W/m²"), "80")

    def test_glass_with_no_recorded_facing_says_so(self):
        room = {**DETAILS["engineer_rooms"][0], "glass_by_facing_m2": {"not recorded": 2.5, "N": 1.0}}
        rows = _rows(room_comparison.sheet({**DETAILS, "engineer_rooms": [room]}))
        self.assertEqual(rows[self.header_at + 1][self.header.index("Glass by facing m²")], "N 1.0; facing not recorded 2.5")

    def test_load_parts_are_grouped_at_the_room_s_own_peak_hour(self):
        living = self.rows[self.header_at + 2]
        self.assertEqual(self.cell(living, "Sun through glass, walls and roof kW"), "1.70")
        self.assertEqual(self.cell(living, "Heat through walls, roof and windows kW"), "0.90")
        self.assertEqual(self.cell(living, "Outside air and leakage kW"), "0.10")
        self.assertEqual(self.cell(living, "Equipment and appliances kW"), "")

    def test_engineer_columns_are_blank_and_differences_are_formulas_on_the_same_row(self):
        living_index = self.header_at + 2
        living = self.rows[living_index]
        line = living_index + 1  # spreadsheet rows count from 1
        self.assertEqual((self.cell(living, "Engineer area m²"), self.cell(living, "Engineer total kW"),
                          self.cell(living, "Engineer notes")), ("", "", ""))
        area, archie_area = (chr(ord("A") + self.header.index(name)) for name in ("Engineer area m²", "Area m²"))
        self.assertEqual(self.cell(living, "Area difference %"),
                         f'=IF({area}{line}="","",ROUND(({archie_area}{line}-{area}{line})/{area}{line}*100,1))')
        load, archie = (chr(ord("A") + self.header.index(name)) for name in ("Engineer total kW", "Archie total kW"))
        self.assertEqual(self.cell(living, "Load difference %"),
                         f'=IF({load}{line}="","",ROUND(({archie}{line}-{load}{line})/{load}{line}*100,1))')

    def test_rooms_are_sorted_by_level_then_name_and_text_never_starts_a_formula(self):
        self.assertEqual([self.cell(row, "Room") for row in self.rows[self.header_at + 1:self.header_at + 3]],
                         ["'=SUM(A1)", "Living"])

    def test_building_peak_and_not_cooled_rooms_are_stated(self):
        text = "\n".join(",".join(row) for row in self.rows)
        self.assertIn("Building peak,17.69 kW,January 17:00", text)
        self.assertIn("Not cooled in Archie,Garage; Laundry", text)
        self.assertIn("each room's own worst hour", text)

    def test_a_job_with_no_room_results_gives_a_header_and_no_rows(self):
        rows = _rows(room_comparison.sheet({"name": "Empty", "total_kw": 0.0, "engineer_rooms": []}))
        header_at = next(index for index, row in enumerate(rows) if row and row[0] == "Level")
        self.assertEqual([row for row in rows[header_at + 1:] if row and row[0] != "Not cooled in Archie"], [])


class ReportPackageCarriesTheSheet(unittest.TestCase):
    def test_the_job_report_package_writes_the_sheet_next_to_the_pdf(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        project = {"id": "job-1", "review_dir": folder.name}
        # The report's own HTML and PDF are covered elsewhere; this checks the sheet beside them.
        with patch.object(productization, "_render_browser_pdf", return_value="none"), \
                patch.object(productization, "_job_report_html", return_value="<html></html>"), \
                patch.object(productization, "_job_report_lines", return_value=["Report"]):
            result = productization.build_job_report_package(project, {**DETAILS, "generated_at": "now"}, [])
        sheet = Path(result["comparison_path"])
        self.assertEqual(sheet.name, "room_comparison.csv")
        self.assertEqual(sheet.parent, Path(result["pdf_path"]).parent)
        self.assertTrue(sheet.read_bytes().startswith(b"\xef\xbb\xbf"))  # Excel reads m² and °C correctly
        self.assertIn("room_comparison.csv", json.loads((sheet.parent / "manifest.json").read_text())["files"])


    def test_a_package_made_before_the_sheet_lists_it_once_rebuilt(self):
        # Codex review, 9 Dec 2026: the old manifest was reloaded as it was, without the sheet.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        project = {"id": "job-1", "review_dir": folder.name}
        details = {**DETAILS, "generated_at": "now"}
        with patch.object(productization, "_render_browser_pdf", return_value="none"), \
                patch.object(productization, "_job_report_html", return_value="<html></html>"), \
                patch.object(productization, "_job_report_lines", return_value=["Report"]):
            first = productization.build_job_report_package(project, details, [])
            manifest_path = Path(first["comparison_path"]).parent / "manifest.json"
            old = json.loads(manifest_path.read_text())
            manifest_path.write_text(json.dumps({**old, "files": ["manifest.json", "report.html", "report.pdf"]}))
            Path(first["comparison_path"]).unlink()
            again = productization.build_job_report_package(project, details, [])
        self.assertTrue(Path(again["comparison_path"]).is_file())
        self.assertEqual(json.loads(manifest_path.read_text())["files"].count("room_comparison.csv"), 1)
        self.assertEqual(again["manifest"]["files"].count("room_comparison.csv"), 1)

    def test_a_damaged_old_manifest_is_listed_or_replaced_not_a_crash(self):
        for broken in ({"package_version": 1, "report_fingerprint": "r"}, None, [], "[", ""):
            with self.subTest(manifest=broken):
                folder = tempfile.TemporaryDirectory()
                self.addCleanup(folder.cleanup)
                project = {"id": "job-1", "review_dir": folder.name}
                with patch.object(productization, "_render_browser_pdf", return_value="none"), \
                        patch.object(productization, "_job_report_html", return_value="<html></html>"), \
                        patch.object(productization, "_job_report_lines", return_value=["Report"]):
                    first = productization.build_job_report_package(project, {**DETAILS, "generated_at": "now"}, [])
                    manifest_path = Path(first["comparison_path"]).parent / "manifest.json"
                    manifest_path.write_text(broken if isinstance(broken, str) else json.dumps(broken))
                    again = productization.build_job_report_package(project, {**DETAILS, "generated_at": "now"}, [])
                self.assertIn("room_comparison.csv", again["manifest"]["files"])
                saved = json.loads(manifest_path.read_text())
                self.assertIn("room_comparison.csv", saved["files"])
                self.assertIn("report_fingerprint", saved)  # a whole manifest, never just a file list

if __name__ == "__main__":
    unittest.main()
