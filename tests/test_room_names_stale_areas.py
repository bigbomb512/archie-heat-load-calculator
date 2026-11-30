"""A room-names reply whose areas changed after the question was asked is refused, not a crash of the whole job
(an all-luna Mosman run, 2026-11-30: 31 areas asked about, fewer found when the reply was applied)."""

import unittest
from unittest.mock import patch

from backend import autonomous_tasks_service as tasks


class StaleAreasTests(unittest.TestCase):
    def apply(self, found, names, splits=()):
        record = {"packet": {"page": 5, "calibration": {"mm_per_px": 10.0}, "area_count": 3}, "run_id": "r"}
        with patch.object(tasks, "_p0_context", return_value={}), \
                patch.object(tasks, "_p0_walls_areas", return_value=(None, ["area"] * found, [])):
            return tasks._apply_p0_room_names(None, {"id": "p"}, "/x", record, {"names": names, "splits": list(splits)})

    def test_fewer_areas_than_the_question_showed_is_a_refusal(self):
        with self.assertRaisesRegex(ValueError, r"enclosed areas changed after the question was asked \(3 then, 2 now\)"):
            self.apply(2, {0: "Lounge", 2: "Study"})

    def test_an_area_number_past_the_areas_found_is_a_refusal(self):
        with self.assertRaisesRegex(ValueError, "enclosed areas changed"):
            self.apply(3, {0: "Lounge"}, [{"area_index": 5, "line": [], "rooms": []}])


if __name__ == "__main__":
    unittest.main()
