"""Data the review desk shows: the load strip's five coverage cells and the windows drawn on the plan."""
import unittest

from backend import job_plan_service, job_summary_service as summary

ANSWER = {"state": "current", "rooms_found": 14, "rooms_counted": 14}


def cells(answer=ANSWER, todos=(), windows=None, dwelling=True, typical=False, weather="Sydney"):
    return {cell["key"]: cell for cell in summary._coverage(answer, list(todos), windows, dwelling, typical, weather)}


class CoverageTests(unittest.TestCase):
    def test_five_cells_in_order(self):
        rows = summary._coverage(ANSWER, [], {"coverage_status": "placed", "windows_in_schedule": 2,
                                              "placed": [{}, {}]}, True, False, "Sydney")
        self.assertEqual([row["key"] for row in rows], ["rooms", "names", "windows", "site", "people"])
        self.assertTrue(all(row["tone"] in {"ok", "warn", "stop", "todo"} and row["label"] and row["text"] for row in rows))

    def test_windows(self):
        none_on_walls = {"coverage_status": "needs_review", "windows_in_schedule": 19, "placed": []}
        self.assertEqual((cells(windows=none_on_walls)["windows"]["tone"], cells(windows=none_on_walls)["windows"]["text"]),
                         ("stop", "0 of 19 on walls"))
        most = {**none_on_walls, "placed": [{}] * 18}
        self.assertEqual((cells(windows=most)["windows"]["tone"], cells(windows=most)["windows"]["text"]), ("warn", "18 of 19 on walls"))
        every = {"coverage_status": "placed", "windows_in_schedule": 19, "placed": [{}] * 19}
        self.assertEqual(cells(windows=every)["windows"]["tone"], "ok")
        self.assertEqual(cells(windows=None)["windows"], {"key": "windows", "label": "Windows", "tone": "todo", "text": "Not read yet"})
        self.assertEqual(cells(windows={"coverage_status": "unresolved", "windows_in_schedule": 0})["windows"]["tone"], "stop")
        self.assertEqual(cells(windows=None, dwelling=False)["windows"]["text"], "Not checked for shops")

    def test_windows_in_rooms_that_are_not_cooled_count_as_found(self):
        # An ensuite's window is found and left out of the load on purpose: it isn't missing (12 Dec 2026).
        saved = {"coverage_status": "placed", "windows_in_schedule": 3, "placed": [{}, {}], "in_rooms_not_cooled": [{"mark": "W08"}]}
        self.assertEqual((cells(windows=saved)["windows"]["tone"], cells(windows=saved)["windows"]["text"]), ("ok", "3 of 3 on walls"))

    def test_a_window_in_a_room_not_cooled_read_on_several_sheets_counts_once(self):
        # One ensuite W4 read on three sheets is one window, as the report counts it (review of #99, 13 Dec 2026).
        saved = {"coverage_status": "placed", "windows_in_schedule": 3, "placed": [{"mark": "W1"}, {"mark": "W2"}],
                 "in_rooms_not_cooled": [{"mark": "W4"}, {"mark": "W04"}, {"mark": "W-4"}]}
        self.assertEqual(cells(windows=saved)["windows"]["text"], "3 of 3 on walls")

    def test_rooms(self):
        self.assertEqual(cells()["rooms"]["tone"], "ok")
        self.assertEqual(cells()["rooms"]["text"], "14 of 14 cooled rooms counted")
        self.assertEqual(cells({**ANSWER, "rooms_counted": 12})["rooms"]["tone"], "warn")
        self.assertEqual(cells(todos=[{"kind": "room_area"}])["rooms"]["tone"], "stop")
        self.assertEqual(cells({"state": "none"})["rooms"]["tone"], "todo")

    def test_rooms_when_out_of_date(self):
        # Polish, 12 Dec 2026: an out-of-date load hides each room's kW, so the cell read "0 of 14 cooled rooms counted"
        # as if nothing were counted. It now says how many cooled rooms there are and that updating counts them.
        stale = {"state": "stale", "rooms_found": 14, "rooms_counted": 0}
        self.assertEqual(cells(stale)["rooms"]["text"], "14 cooled rooms · update the load to count them")
        self.assertEqual(cells(stale)["rooms"]["tone"], "warn")
        self.assertEqual(cells(stale, todos=[{"kind": "room_area"}])["rooms"]["tone"], "stop")
        self.assertEqual(cells({**stale, "rooms_found": 1})["rooms"]["text"], "1 cooled room · update the load to count it")

    def test_names_site_people(self):
        self.assertEqual(cells()["names"]["tone"], "ok")
        self.assertEqual(cells(todos=[{"kind": "split_room"}, {"kind": "outline_overlap"}])["names"]["text"], "2 to confirm")
        self.assertEqual(cells()["site"]["text"], "Sydney design day")
        self.assertEqual(cells(todos=[{"kind": "weather"}])["site"]["tone"], "warn")
        self.assertEqual(cells({**ANSWER, "state": "building_only"})["people"]["tone"], "stop")
        # PR D decision, 18 Dec 2026: for a house, typical people and equipment values are the method, not a gap, so
        # the tile no longer reads as an open item that nothing on the page can close. Other buildings still check them.
        self.assertEqual(cells(typical=True)["people"]["text"], "Typical values")
        self.assertEqual(cells(typical=True)["people"]["tone"], "ok")
        self.assertEqual(cells(typical=True, dwelling=False)["people"]["text"], "Typical values, not checked")
        self.assertEqual(cells(typical=True, dwelling=False)["people"]["tone"], "todo")
        self.assertEqual(cells()["people"]["tone"], "ok")


class PlanWindowTests(unittest.TestCase):
    def test_placed_and_missing_windows(self):
        saved = {"placed": [{"mark": "W01", "trace_id": "t1", "edge_index": 4, "tag_position": {"page": 3, "x": 10, "y": 20}}],
                 "assigned_without_wall": [{"mark": "W05", "page": 3}],
                 "unplaced": [{"mark": "W07", "page": 3, "reason": "no outside wall", "tag_position": {"page": 3, "x": 5, "y": 6}},
                              {"reason": "blocked"}]}
        rows = job_plan_service._plan_windows(saved)
        self.assertEqual(rows, [
            {"mark": "W01", "page": 3, "state": "placed", "trace_id": "t1", "edge_index": 4, "tag": {"x": 10, "y": 20}},
            {"mark": "W05", "page": 3, "state": "missing", "trace_id": None, "edge_index": None, "tag": None},
            {"mark": "W07", "page": 3, "state": "missing", "trace_id": None, "edge_index": None, "tag": {"x": 5, "y": 6}}])
        self.assertEqual(job_plan_service._plan_windows(None), [])


class RejectedTagPositionTests(unittest.TestCase):
    def test_a_window_refused_by_a_full_wall_keeps_its_tag_position_for_the_plan(self):
        from ai import house_windows as hw
        from tests.test_house_windows import PlacementTests as fixture
        tags = [{"mark": "W2", "x": x, "y": 20, "page": 5, "level": "Ground Floor"} for x in (100, 300, 500, 150)]
        result = hw.place_windows(tags, fixture.schedule, [fixture.room], 10)
        refused = [row for row in result["unplaced"] if "already filled" in row["reason"]]
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["tag_position"]["page"], 5)
        self.assertEqual(refused[0]["tag_position"]["y"], 20)


if __name__ == "__main__":
    unittest.main()
