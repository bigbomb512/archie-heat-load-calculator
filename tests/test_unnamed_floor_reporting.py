"""A plan whose room names couldn't be read is reported as a blocking item naming the pages (Mosman run C, 2026-11-30)."""

import unittest

from backend import job_summary_service


def failure(task, target, label):
    return {"task": task, "target": target, "label": label, "kind": "answer_rejected",
            "message": "The reply did not pass the drawing checks; completed tasks are kept."}


class UnnamedFloorTests(unittest.TestCase):
    def items(self, unresolved):
        return job_summary_service._other_items({"unresolved": unresolved, "recovery": {"action": "resume"}}, {}, {}, [], {})

    def test_floors_whose_room_names_failed_block_with_their_pages(self):
        items = self.items([failure("P0_room_names", "page-2", "Finding the room names"),
                            failure("P0_room_names", "page-4", "Finding the room names"),
                            failure("P0_room_names", "page-5", "Finding the room names"),
                            failure("P0_outline_corners", "room-bed-4-page-3", "Matching outlines to the drawn corners")])
        floor = next(item for item in items if item["kind"] == "unnamed_floor")
        self.assertEqual((floor["severity"], floor["title"]), ("blocks", "The rooms on plan pages 2, 4 and 5 weren't named"))
        self.assertIn("leaves out every room on them", floor["detail"])
        self.assertEqual(floor["actions"][0]["type"], "retry")
        outline = next(item for item in items if item["kind"] == "drawing_task")
        # The task label no longer appears as if it were a room.
        self.assertEqual(outline["title"], "Couldn't trace the outline of Bed 4")

    def test_one_unnamed_plan_reads_in_the_singular(self):
        floor = next(item for item in self.items([failure("P0_room_names", "page-3", "Finding the room names")])
                     if item["kind"] == "unnamed_floor")
        self.assertEqual(floor["title"], "The rooms on plan page 3 weren't named")
        self.assertIn("every room on it", floor["detail"])

    def test_no_failed_naming_means_no_floor_item(self):
        items = self.items([failure("P0_outline_corners", "room-store-page-2", "Matching outlines to the drawn corners")])
        self.assertFalse(any(item["kind"] == "unnamed_floor" for item in items))


if __name__ == "__main__":
    unittest.main()
