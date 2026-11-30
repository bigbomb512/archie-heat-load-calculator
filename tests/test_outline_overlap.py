"""AI room outlines that can't be right are left out of the load (user decisions 2026-11-30)."""

import unittest
from unittest.mock import patch

from ai import reviewer_room_geometry as geometry
from backend import job_summary_service, reviewer_room_geometry_service

SCALE = 100.0      # mm per pixel: 10 px = 1 m, so a 10 x 10 px square is 1 m²


def square(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]


def outline(trace_id, points, room=None, source="ai_determined", page=3, label=None, scale=SCALE):
    return {"trace_id": trace_id, "room_id": room or trace_id, "room_label": label or trace_id, "page": page,
            "points_image_px": points, "declaration_source": source,
            "calibration": {"mm_per_px": scale} if scale else {}}


class SizeLimitTests(unittest.TestCase):
    def test_a_house_room_bigger_than_its_type_allows_is_left_out(self):
        # 70 x 70 px = 49 m²: over a bedroom's 40 m², under a living room's 80 m².
        rows = [outline("bed", square(0, 0, 70, 70), label="Bed 4"),
                outline("living", square(200, 0, 70, 70), label="Living")]
        flagged = geometry.outlines_to_leave_out(rows, house=True)
        self.assertEqual(set(flagged), {"bed"})
        self.assertEqual((flagged["bed"]["reason"], flagged["bed"]["area_m2"], flagged["bed"]["limit_m2"]),
                         ("too_big", 49.0, 40.0))

    def test_sizes_are_only_judged_in_a_house(self):
        rows = [outline("bed", square(0, 0, 70, 70), label="Bed 4")]
        self.assertEqual(geometry.outlines_to_leave_out(rows, house=False), {})

    def test_an_outline_without_a_scale_is_not_judged_by_size(self):
        rows = [outline("bed", square(0, 0, 700, 700), label="Bed 4", scale=None)]
        self.assertEqual(geometry.outlines_to_leave_out(rows, house=True), {})

    def test_a_reviewer_outline_is_never_too_big(self):
        rows = [outline("bed", square(0, 0, 70, 70), label="Bed 4", source="reviewer")]
        self.assertEqual(geometry.outlines_to_leave_out(rows, house=True), {})

    def test_room_type_limits_follow_the_agreed_table(self):
        cases = {"Bed 4": 40, "Master Bedroom": 40, "Ens (2)": 20, "L'DRY": 20, "WC": 20, "WIR": 30, "Walk in robe": 30,
                 "Pantry": 25, "Cellar": 50, "Storage (2)": 50, "Kitchen": 40, "Dining": 50, "Living": 80,
                 "HOME THEATRE": 80, "Entry (2)": 40, "STAIR": 40, "Office": 30, "Balcony (1)": 50, "Garage": 80,
                 "Pool": 120, "Living / Dining / Kitchen": 170, "Kitchen & Dining": 90}
        for label, limit in cases.items():
            with self.subTest(label=label):
                self.assertEqual(geometry.house_room_limit_m2(label), limit)


class OverlapRuleTests(unittest.TestCase):
    def test_an_outline_taking_in_two_rooms_is_left_out_and_the_rooms_inside_are_kept(self):
        rows = [outline("big", square(0, 0, 100, 100)), outline("a", square(10, 10, 20, 20)), outline("b", square(50, 50, 20, 20))]
        flagged = geometry.outlines_to_leave_out(rows)
        self.assertEqual(set(flagged), {"big"})
        self.assertEqual((flagged["big"]["reason"], flagged["big"]["contains"]), ("contains", 2))

    def test_of_two_overlapping_rooms_of_similar_size_the_bigger_outline_is_left_out(self):
        # Vaucluse: one space read twice, as a 7.3 m² "Toilet" and a 2.4 m² "Powder room" inside it.
        rows = [outline("toilet", square(0, 0, 27, 27), label="Toilet"), outline("powder", square(2, 2, 15, 16), label="Powder room")]
        flagged = geometry.outlines_to_leave_out(rows)
        self.assertEqual(set(flagged), {"toilet"})
        self.assertEqual((flagged["toilet"]["reason"], flagged["toilet"]["with"], flagged["toilet"]["part_of"]),
                         ("overlaps", "Powder room", False))

    def test_a_much_smaller_outline_inside_a_room_is_taken_as_part_of_it(self):
        # Pymble: a 2.1 m² "Bar" inside a 30.3 m² Kitchen; the kitchen must stay.
        rows = [outline("kitchen", square(0, 0, 55, 55), label="Kitchen"), outline("bar", square(5, 5, 14, 15), label="Bar")]
        flagged = geometry.outlines_to_leave_out(rows)
        self.assertEqual(set(flagged), {"bar"})
        self.assertTrue(flagged["bar"]["part_of"])
        self.assertIn("lies inside Kitchen, so it is taken as part of that room",
                      geometry.leave_out_sentence({**flagged["bar"]}))

    def test_more_than_thirty_percent_of_the_smaller_room_is_an_overlap(self):
        # A 10 x 3.1 strip of a 10 x 10 room (31 %) is an overlap; a 10 x 3.0 strip (30 %) is not.
        rows = [outline("a", square(0, 0, 10, 10)), outline("b", square(0, 6.9, 10, 12)),
                outline("d", square(100, 0, 10, 10)), outline("c", square(100, 7, 10, 12))]
        flagged = geometry.outlines_to_leave_out(rows)
        self.assertEqual(set(flagged), {"b"})
        self.assertAlmostEqual(flagged["b"]["share"], 0.31, places=2)

    def test_when_the_bigger_outline_is_a_reviewers_the_ai_one_is_left_out(self):
        rows = [outline("hand", square(0, 0, 20, 20), source="reviewer"), outline("ai", square(2, 2, 10, 10))]
        self.assertEqual(set(geometry.outlines_to_leave_out(rows)), {"ai"})

    def test_two_reviewer_outlines_are_never_left_out(self):
        rows = [outline("a", square(0, 0, 20, 20), source="reviewer"), outline("b", square(2, 2, 10, 10), source="reviewer")]
        self.assertEqual(geometry.outlines_to_leave_out(rows), {})

    def test_parts_of_one_room_are_not_other_rooms(self):
        rows = [outline("part-1", square(0, 0, 10, 10), room="living"), outline("part-2", square(5, 0, 10, 10), room="living")]
        self.assertEqual(geometry.outlines_to_leave_out(rows), {})

    def test_outlines_on_different_plans_never_overlap(self):
        rows = [outline("a", square(0, 0, 10, 10), page=2), outline("b", square(0, 0, 10, 10), page=3)]
        self.assertEqual(geometry.outlines_to_leave_out(rows), {})

    def test_an_outline_already_too_big_is_not_also_counted_as_overlapping(self):
        # The 49 m² "Bed 4" is out for its size; the small room it covered stays.
        rows = [outline("bed", square(0, 0, 70, 70), label="Bed 4"), outline("ens", square(10, 10, 20, 20), label="Ens")]
        flagged = geometry.outlines_to_leave_out(rows, house=True)
        self.assertEqual({key: value["reason"] for key, value in flagged.items()}, {"bed": "too_big"})

    def test_the_reasons_read_plainly(self):
        self.assertEqual(
            geometry.leave_out_sentence({"room_label": "Office", "page": 4, "reason": "too_big", "area_m2": 248.9, "limit_m2": 30}),
            "The AI's outline of Office on page 4 measures 249 m², over the 30 m² limit for a room named Office, so it "
            "is left out of the load. Check the outline.")
        self.assertIn("takes in 3 other rooms",
                      geometry.leave_out_sentence({"room_label": "Cellar", "page": 2, "reason": "contains", "contains": 3}))
        self.assertIn("overlaps Kitchen by 100 % of the smaller room",
                      geometry.leave_out_sentence({"room_label": "Living", "page": 3, "reason": "overlaps", "share": 1.0,
                                                   "with": "Kitchen"}))


class LeftOutOfTheLoadTests(unittest.TestCase):
    def records(self, rows, house):
        # A separate job root per case: with the geometry memo (#57) one root's result would be reused.
        root = f"/x-{'house' if house else 'other'}"
        paths = {"root": root, "artifact": f"{root}/a.json"}
        with patch.object(reviewer_room_geometry_service, "_read", return_value={"records": rows}), \
                patch.object(reviewer_room_geometry_service.reviewer_room_geometry, "validate_artifact", side_effect=lambda value: value), \
                patch.object(reviewer_room_geometry_service.reviewer_room_geometry, "active_records", side_effect=lambda value, *_a, **_k: value["records"]), \
                patch.object(reviewer_room_geometry_service, "_source_pdf_fingerprint", return_value=""), \
                patch.object(reviewer_room_geometry_service, "_vector_page_fingerprints", return_value={}), \
                patch.object(reviewer_room_geometry_service, "_rooms", return_value=[]), \
                patch.object(reviewer_room_geometry_service, "_is_house", return_value=house), \
                patch.object(reviewer_room_geometry_service, "_trace_with_current_room", side_effect=lambda row, *_a: row):
            return [row["trace_id"] for row in reviewer_room_geometry_service.current_records(paths)]

    def test_current_records_leave_out_the_flagged_outlines(self):
        rows = [outline("office", square(0, 0, 160, 160), label="Office"), outline("bed", square(300, 0, 30, 30), label="Bed 2")]
        self.assertEqual(self.records(rows, house=True), ["bed"])
        self.assertEqual(self.records(rows, house=False), ["office", "bed"])

    def test_the_job_summary_asks_to_check_each_left_out_outline(self):
        conflict = {"trace_id": "t1", "room_label": "Office", "page": 4, "reason": "too_big", "area_m2": 248.9, "limit_m2": 30,
                    "message": "The AI's outline of Office on page 4 measures 249 m² …"}
        items = job_summary_service._other_items({}, {}, {}, [], {}, [conflict])
        item = next(row for row in items if row["kind"] == "outline_overlap")
        self.assertEqual((item["title"], item["step"], item["severity"]), ("Check the outline of Office", "rooms", "check"))
        self.assertEqual(item["detail"], conflict["message"])

    def test_no_to_do_when_the_outlines_cannot_be_read(self):
        with patch.object(reviewer_room_geometry_service, "outline_overlaps", side_effect=OSError("missing")):
            self.assertEqual(job_summary_service._outline_overlaps("/missing"), [])


if __name__ == "__main__":
    unittest.main()
