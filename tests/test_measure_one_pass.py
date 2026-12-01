"""Scoring the one-pass trace against an approved room scope (plan Task 2)."""

import unittest

from tools import measure_one_pass as m


def measured(*rooms, level="Ground Floor"):
    return {"pages": {"3": {"level": level, "rooms": [{"name": name, "area_m2": area} for name, area in rooms]}}}


class ScoreTests(unittest.TestCase):
    def test_score_counts_a_room_within_15_percent(self):
        scope = [{"label": "Kitchen", "level": "Ground Floor", "area_m2": 20.0, "include": True},
                 {"label": "Study", "level": "Ground Floor", "area_m2": 10.0, "include": True}]
        result = m.score_against_scope(measured(("Kitchen", 22.0), ("Study", 13.0)), scope)
        self.assertEqual((result["matched"], result["within_15pct"], result["total_m2"]), (2, 1, 35.0))

    def test_a_missing_room_is_listed(self):
        scope = [{"label": "Media", "level": "Ground Floor", "area_m2": 24.0, "include": True},
                 {"label": "Driveway", "level": "Unassigned level", "area_m2": 985.8, "include": False}]
        result = m.score_against_scope(measured(("Kitchen", 22.0)), scope)
        self.assertEqual((result["matched"], result["missing"]), (0, ["Media (Ground Floor)"]))

    def test_names_match_without_case_or_spacing(self):
        scope = [{"label": "Master Bedroom", "level": "First Floor", "area_m2": 22.6, "include": True}]
        result = m.score_against_scope(measured(("MASTER  BEDROOM", 22.0), level="FIRST FLOOR"), scope)
        self.assertEqual((result["matched"], result["within_15pct"]), (1, 1))

    def test_each_traced_room_matches_one_scope_room(self):
        scope = [{"label": "Sitting", "level": "Ground Floor", "area_m2": 26.6, "include": True},
                 {"label": "Sitting", "level": "Ground Floor", "area_m2": 23.3, "include": True}]
        result = m.score_against_scope(measured(("Sitting (1)", 26.0)), scope)
        self.assertEqual((result["matched"], result["missing"]), (1, ["Sitting (Ground Floor)"]))


if __name__ == "__main__":
    unittest.main()
