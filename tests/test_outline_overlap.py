"""AI room outlines that lie over other rooms are left out of the load (user decision 2026-11-30)."""

import unittest
from unittest.mock import patch

from ai import reviewer_room_geometry as geometry
from backend import job_summary_service, reviewer_room_geometry_service


def square(x, y, w, h):
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]


def outline(trace_id, points, room=None, source="ai_determined", page=3, label=None):
    return {"trace_id": trace_id, "room_id": room or trace_id, "room_label": label or trace_id, "page": page,
            "points_image_px": points, "declaration_source": source}


class OverlapRuleTests(unittest.TestCase):
    def test_an_outline_taking_in_two_rooms_is_left_out_and_the_rooms_inside_are_kept(self):
        rows = [outline("big", square(0, 0, 100, 100)), outline("a", square(10, 10, 20, 20)), outline("b", square(50, 50, 20, 20))]
        flagged = geometry.overlapping_outlines(rows)
        self.assertEqual(set(flagged), {"big"})
        self.assertEqual((flagged["big"]["reason"], flagged["big"]["contains"]), ("contains", 2))

    def test_an_outline_taking_in_one_room_is_not_a_container(self):
        rows = [outline("big", square(0, 0, 100, 100)), outline("a", square(10, 10, 20, 20))]
        flagged = geometry.overlapping_outlines(rows)
        # "a" lies wholly over "big" (more than 30 % of it), so it is the one left out; "big" is 4 % overlapped.
        self.assertEqual(set(flagged), {"a"})
        self.assertEqual(flagged["a"]["reason"], "overlaps")

    def test_more_than_thirty_percent_over_another_room_is_left_out(self):
        # "a" is 10 x 10; "b" covers a 10 x 3.1 strip of it (31 %) and "c" a 10 x 3.0 strip of "d" (30 %, not more).
        rows = [outline("a", square(0, 0, 10, 10)), outline("b", square(0, 6.9, 10, 10)),
                outline("d", square(100, 0, 10, 10)), outline("c", square(100, 7, 10, 10))]
        flagged = geometry.overlapping_outlines(rows)
        self.assertIn("a", flagged)
        self.assertAlmostEqual(flagged["a"]["share"], 0.31, places=2)
        self.assertNotIn("d", flagged)

    def test_a_reviewer_outline_is_never_left_out_but_counts_as_a_neighbour(self):
        rows = [outline("hand", square(0, 0, 10, 10), source="reviewer"), outline("ai", square(2, 2, 10, 10))]
        self.assertEqual(set(geometry.overlapping_outlines(rows)), {"ai"})

    def test_parts_of_one_room_are_not_other_rooms(self):
        rows = [outline("part-1", square(0, 0, 10, 10), room="living"), outline("part-2", square(5, 0, 10, 10), room="living")]
        self.assertEqual(geometry.overlapping_outlines(rows), {})

    def test_outlines_on_different_plans_never_overlap(self):
        rows = [outline("a", square(0, 0, 10, 10), page=2), outline("b", square(0, 0, 10, 10), page=3)]
        self.assertEqual(geometry.overlapping_outlines(rows), {})

    def test_the_reason_reads_plainly(self):
        self.assertEqual(geometry.overlap_sentence({"room_label": "Office", "page": 4, "reason": "contains", "contains": 3}),
                         "The AI's outline of Office on page 4 takes in 3 other rooms, so it is left out of the load. "
                         "Check the outline.")
        self.assertIn("lies 64 % over other rooms",
                      geometry.overlap_sentence({"room_label": "WIR", "page": 4, "reason": "overlaps", "share": 0.64}))


class LeftOutOfTheLoadTests(unittest.TestCase):
    def test_current_records_leave_flagged_outlines_out(self):
        rows = [outline("big", square(0, 0, 100, 100)), outline("a", square(10, 10, 20, 20)), outline("b", square(50, 50, 20, 20))]
        paths = {"root": "/x", "artifact": "/x/a.json"}
        with patch.object(reviewer_room_geometry_service, "_read", return_value={"records": rows}), \
                patch.object(reviewer_room_geometry_service.reviewer_room_geometry, "validate_artifact", side_effect=lambda value: value), \
                patch.object(reviewer_room_geometry_service.reviewer_room_geometry, "active_records", side_effect=lambda value, *_a, **_k: value["records"]), \
                patch.object(reviewer_room_geometry_service, "_source_pdf_fingerprint", return_value=""), \
                patch.object(reviewer_room_geometry_service, "_vector_page_fingerprints", return_value={}), \
                patch.object(reviewer_room_geometry_service, "_rooms", return_value=[]), \
                patch.object(reviewer_room_geometry_service, "_trace_with_current_room", side_effect=lambda row, *_a: row):
            kept = reviewer_room_geometry_service.current_records(paths)
        self.assertEqual([row["trace_id"] for row in kept], ["a", "b"])

    def test_the_job_summary_asks_to_check_each_left_out_outline(self):
        conflict = {"trace_id": "t1", "room_label": "Office", "page": 4, "reason": "contains", "contains": 3,
                    "message": "The AI's outline of Office on page 4 takes in 3 other rooms, so it is left out of the load. "
                               "Check the outline."}
        items = job_summary_service._other_items({}, {}, {}, [], {}, [conflict])
        item = next(row for row in items if row["kind"] == "outline_overlap")
        self.assertEqual((item["title"], item["step"], item["severity"]), ("Check the outline of Office", "rooms", "check"))
        self.assertEqual(item["detail"], conflict["message"])

    def test_no_to_do_when_the_outlines_cannot_be_read(self):
        with patch.object(reviewer_room_geometry_service, "outline_overlaps", side_effect=OSError("missing")):
            self.assertEqual(job_summary_service._outline_overlaps("/missing"), [])


if __name__ == "__main__":
    unittest.main()
