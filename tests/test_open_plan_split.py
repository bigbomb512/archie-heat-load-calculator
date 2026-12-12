"""An open-plan area the AI outlined as one room, with several room names printed in it, is split among those names
(the sample house's full run, 11 Dec 2026: Kitchen, Dining and Family outlined as one 70 m² Family, then redrawn from
drawn corners around the whole area again, which left Family with no floor)."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from shapely.geometry import Polygon

from backend import autonomous_tasks_service as tasks

# 50 mm/px: the area is 12.6 m x 6.4 m, with KITCHEN, DINING and FAMILY printed left to right.
OPEN_PLAN = [(0, 0), (252, 0), (252, 128), (0, 128)]
PRINTED = [("Kitchen", (40, 60)), ("Dining", (126, 60)), ("Family", (210, 60))]


def _rooms_for(root, level):
    from backend import room_proposal
    def rooms(_paths):
        return [{"label": row["label"], "level_name": row["level_name"]} for row in room_proposal.use_named_rooms(root)]
    return rooms


class UnnamedSpaceSplitTests(unittest.TestCase):
    def apply(self, root, spaces, labels, traced=()):
        record = {"run_id": "run-1", "quality_label": "AI-determined", "accuracy": {"auto_apply": True},
                  "packet": {"page": 3, "calibration": {"status": "agreed", "mm_per_px": 50.0}}}
        saved = {}
        with patch.object(tasks, "_p0_context", return_value={}), \
                patch.object(tasks, "_p0_label_points", return_value=labels), \
                patch.object(tasks, "_p0_page_room_text", return_value=[name for name, _point in labels]), \
                patch.object(tasks, "_p0_is_raster", return_value=True), \
                patch.object(tasks, "_p0_walls_areas", return_value=(None, [], [])), \
                patch.object(tasks.reviewer_room_geometry_service, "current_records", return_value=list(traced)), \
                patch.object(tasks.reviewer_room_geometry_service, "_rooms", side_effect=_rooms_for(root, "Ground Floor")), \
                patch.object(tasks, "_page_level", return_value="Ground Floor"), \
                patch.object(tasks, "_outline_plan_level", return_value="Ground Floor"), \
                patch.object(tasks, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                patch.object(tasks.reviewer_room_geometry_service, "persist_ai_determined_traces",
                             side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows, kwargs=kwargs) or []):
            tasks._apply_p0_unnamed_space(None, {"id": "job", "review_dir": str(root)}, root, record, spaces)
        return saved, record

    def test_an_open_plan_space_named_after_one_printed_room_is_split_among_all_printed_in_it(self):
        from backend import room_proposal
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            saved, record = self.apply(root, [{"room": "Family", "reason": "open plan", "points": OPEN_PLAN}], PRINTED)
            labels = [row["label"] for row in saved["rows"]]
            self.assertEqual(sorted(labels), ["Dining", "Family", "Kitchen"])
            pieces = [row["polygon"] for row in saved["rows"]]
            self.assertAlmostEqual(sum(piece.area for piece in pieces), Polygon(OPEN_PLAN).area, delta=1)
            for first in range(3):          # side by side: no floor counted twice
                for second in range(first + 1, 3):
                    self.assertLess(pieces[first].intersection(pieces[second]).area, 1)
            for name, point in PRINTED:     # each piece holds its own printed name
                piece = pieces[labels.index(name)]
                self.assertTrue(piece.buffer(1).contains(Polygon([point, (point[0] + 1, point[1]), (point[0], point[1] + 1)])))
            self.assertEqual(record["validation"]["spaces"][0]["split_among"], ["Dining", "Family", "Kitchen"])
            self.assertEqual(sorted(row["label"] for row in room_proposal.use_named_rooms(root)), ["Dining", "Family", "Kitchen"])
            self.assertTrue(all(row.get("named_on_plan") for row in room_proposal.use_named_rooms(root)))
            for name in ("Dining", "Family", "Kitchen"):
                self.assertIn(name, saved["kwargs"]["replace_room_labels"])

    def test_a_printed_room_already_traced_is_not_a_piece_of_the_split(self):
        family = {"room_label": "Family", "page": 3, "points_image_px": [[168, 0], [252, 0], [252, 128], [168, 128], [168, 0]]}
        with TemporaryDirectory() as temporary:
            saved, _record = self.apply(Path(temporary), [{"room": "Kitchen", "reason": "open plan", "points": OPEN_PLAN}],
                                        PRINTED, traced=[family])
        self.assertEqual(sorted(row["label"] for row in saved["rows"]), ["Dining", "Kitchen"])
        for row in saved["rows"]:
            self.assertLess(row["polygon"].intersection(Polygon(family["points_image_px"])).area, 1)

    def test_a_use_named_space_holding_two_printed_rooms_is_not_split(self):
        # As before: "Bedroom" around BED 2 and BED 3 keeps its name and is flagged for review (walled rooms aren't cut).
        with TemporaryDirectory() as temporary:
            saved, record = self.apply(Path(temporary), [{"room": "Bedroom", "reason": "bed", "points": OPEN_PLAN}],
                                       [("Bed 2", (40, 60)), ("Bed 3", (210, 60))])
        self.assertEqual([row["label"] for row in saved["rows"]], ["Bedroom"])
        self.assertNotIn("split_among", record["validation"]["spaces"][0])


class OutlineStepSplitTests(unittest.TestCase):
    def apply(self, validated, labels, saved_records=(), asked=("Kitchen", "Dining", "Family")):
        record = {"run_id": "run-2", "quality_label": "AI-determined", "accuracy": {"auto_apply": True},
                  "packet": {"page": 3, "room_names": list(asked), "dwelling": True,
                             "calibration": {"status": "agreed", "mm_per_px": 50.0}, "wall_style_ids": [], "raster_mode": True}}
        saved = {}
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(tasks, "_p0_context", return_value={}), \
                    patch.object(tasks, "_p0_label_points", return_value=labels), \
                    patch.object(tasks, "_p0_page_room_text", return_value=[name for name, _point in labels]), \
                    patch.object(tasks, "_p0_walls_areas", return_value=(None, [], [])), \
                    patch.object(tasks, "_tenancy_polygon", return_value=None), \
                    patch.object(tasks, "_page_level", return_value="Ground Floor"), \
                    patch.object(tasks, "_outline_plan_level", return_value="Ground Floor"), \
                    patch.object(tasks.reviewer_room_geometry_service, "_rooms", side_effect=_rooms_for(root, "Ground Floor")), \
                    patch.object(tasks.reviewer_room_geometry_service, "current_records", return_value=list(saved_records)), \
                    patch.object(tasks, "_p0_trace_rows", side_effect=lambda _root, _record, polygons: polygons), \
                    patch.object(tasks.reviewer_room_geometry_service, "persist_ai_determined_traces",
                                 side_effect=lambda web, project, rows, *args, **kwargs: saved.update(rows=rows, kwargs=kwargs) or []):
                tasks._apply_p0_outlines(None, {"id": "job", "review_dir": str(root)}, root, record, validated)
        return saved, record

    def test_several_rooms_given_the_same_open_plan_outline_are_split_once(self):
        # The run's outline step gave Kitchen, Dining and Family the identical outline of the whole area.
        validated = [{"room": name, "points": OPEN_PLAN, "open_sides": "open to the others"} for name in ("Dining", "Kitchen", "Family")]
        saved, record = self.apply(validated, PRINTED)
        labels = [row["label"] for row in saved["rows"]]
        self.assertEqual(sorted(labels), ["Dining", "Family", "Kitchen"])
        self.assertAlmostEqual(sum(row["polygon"].area for row in saved["rows"]), Polygon(OPEN_PLAN).area, delta=1)
        self.assertTrue(all(row.get("split_among") == ["Dining", "Family", "Kitchen"] for row in record["validation"]))

    def test_a_room_drawn_round_a_printed_room_outlined_in_the_same_reply_is_not_split(self):
        # A Corridor drawn round the Powder room, which the reply outlines too: the corridor stays one room.
        corridor = [(0, 0), (200, 0), (200, 100), (0, 100)]
        powder = [(10, 10), (50, 10), (50, 50), (10, 50)]
        validated = [{"room": "Corridor", "points": corridor, "open_sides": ""},
                     {"room": "Powder room", "points": powder, "open_sides": ""}]
        saved, record = self.apply(validated, [("Corridor", (150, 50)), ("Powder room", (30, 30))],
                                   asked=("Corridor", "Powder room"))
        self.assertEqual(sorted(row["label"] for row in saved["rows"]), ["Corridor", "Powder room"])
        self.assertFalse(any(row.get("split_among") for row in record["validation"]))

    def test_a_room_round_a_traced_room_is_not_split(self):
        # A Dining drawn round a walled Bar traced earlier: the bar is taken off (as before), the dining stays whole.
        bar = {"room_label": "Bar", "page": 3, "method": "enclosed_walls",
               "points_image_px": [[10, 10], [50, 10], [50, 50], [10, 50], [10, 10]]}
        saved, record = self.apply([{"room": "Dining", "points": OPEN_PLAN, "open_sides": ""}],
                                   [("Dining", (126, 60)), ("Bar", (30, 30))], saved_records=[bar], asked=("Dining",))
        self.assertEqual([row["label"] for row in saved["rows"]], ["Dining"])
        self.assertIn("Bar", saved["rows"][0].get("conflict", ""))
        self.assertFalse(any(row.get("split_among") for row in record["validation"]))


# Codex review, 11 Dec 2026: a 72 m² area with Kitchen, Dining and Family printed in it, 24 m² each.
R = [(0, 0), (240, 0), (240, 120), (0, 120)]
R_PRINTED = [("Kitchen", (40, 60)), ("Dining", (120, 60)), ("Family", (200, 60))]


def _trace(label, points, method="ai_outline_snapped"):
    return {"room_label": label, "page": 3, "method": method, "points_image_px": [list(p) for p in points] + [list(points[0])]}


class OutlineStepReviewTests(unittest.TestCase):
    apply = OutlineStepSplitTests.apply

    def test_asking_again_after_a_split_saves_the_room_less_its_traced_neighbours(self):
        kitchen = _trace("Kitchen", [(0, 0), (80, 0), (80, 120), (0, 120)])
        dining = _trace("Dining", [(80, 0), (160, 0), (160, 120), (80, 120)])
        saved, _record = self.apply([{"room": "Family", "points": R, "open_sides": "open to dining"}], R_PRINTED,
                                    saved_records=[kitchen, dining], asked=("Family",))
        self.assertEqual([row["label"] for row in saved["rows"]], ["Family"])
        self.assertAlmostEqual(saved["rows"][0]["polygon"].area, 80 * 120, delta=1)

    def test_another_outline_in_the_reply_is_taken_off_before_the_split(self):
        validated = [{"room": "Kitchen", "points": [(0, 0), (80, 0), (80, 120), (0, 120)], "open_sides": ""},
                     {"room": "Family", "points": R, "open_sides": ""}]
        saved, _record = self.apply(validated, R_PRINTED)
        by_label = {}
        for row in saved["rows"]:
            by_label.setdefault(row["label"], []).append(row["polygon"])
        self.assertEqual(sorted(by_label), ["Dining", "Family", "Kitchen"])
        kitchen = Polygon(validated[0]["points"])
        for name in ("Dining", "Family"):
            self.assertLess(sum(piece.intersection(kitchen).area for piece in by_label[name]), 1)

    def test_a_traced_room_printed_just_outside_its_trace_is_not_cut_again(self):
        dining = _trace("Dining", [(80, 0), (160, 0), (160, 58), (80, 58)])
        saved, _record = self.apply([{"room": "Family", "points": R, "open_sides": ""}], R_PRINTED,
                                    saved_records=[dining], asked=("Family",))
        self.assertNotIn("Dining", [row["label"] for row in saved["rows"]])
        self.assertNotIn("Dining", saved["kwargs"]["replace_room_labels"])

    def test_near_identical_outlines_are_split_together(self):
        printed = [("Kitchen", (40, 60)), ("Dining", (100, 60)), ("Family", (220, 60))]
        validated = [{"room": "Kitchen", "points": [(0, 0), (200, 0), (200, 120), (0, 120)], "open_sides": ""},
                     {"room": "Family", "points": R, "open_sides": ""}]
        saved, _record = self.apply(validated, printed)
        self.assertEqual(sorted({row["label"] for row in saved["rows"]}), ["Dining", "Family", "Kitchen"])
        self.assertAlmostEqual(sum(row["polygon"].area for row in saved["rows"]), Polygon(R).area, delta=1)


def _rect(a, b):
    return [(a, 0), (b, 0), (b, 120), (a, 120)]


class OutlineStepSecondReviewTests(unittest.TestCase):
    """Codex's second review, 11 Dec 2026."""
    apply = OutlineStepSplitTests.apply

    def test_two_overlapping_outlines_each_holding_several_rooms_are_not_split(self):
        printed = [("Kitchen", (20, 60)), ("Dining", (50, 60)), ("Family", (190, 60)), ("Living", (220, 60))]
        validated = [{"room": "Kitchen", "points": _rect(0, 160), "open_sides": ""},
                     {"room": "Family", "points": _rect(80, 240), "open_sides": ""}]
        saved, record = self.apply(validated, printed, asked=("Kitchen", "Dining", "Family", "Living"))
        self.assertGreaterEqual(sum(row["polygon"].area for row in saved["rows"]), Polygon(_rect(0, 240)).area - 1)
        self.assertFalse(any(row.get("split_among") for row in record["validation"]))

    def test_an_absorbed_outline_of_a_traced_room_does_not_replace_its_trace(self):
        family = _trace("Family", _rect(160, 240))
        validated = [{"room": "Kitchen", "points": R, "open_sides": ""}, {"room": "Family", "points": R, "open_sides": ""}]
        saved, _record = self.apply(validated, R_PRINTED, saved_records=[family], asked=("Kitchen",))
        self.assertEqual(sorted(row["label"] for row in saved["rows"]), ["Dining", "Kitchen"])
        self.assertNotIn("Family", saved["kwargs"]["replace_room_labels"])

    def test_a_trimmed_outline_gets_no_corner_redraw(self):
        living = _trace("Living", _rect(0, 200))
        saved, record = self.apply([{"room": "Kitchen", "points": R, "open_sides": ""}],
                                   [("Living", (100, 60)), ("Kitchen", (220, 60))], saved_records=[living], asked=("Kitchen",))
        self.assertAlmostEqual(saved["rows"][0]["polygon"].area, 40 * 120, delta=1)
        records = {"P0_room_outlines": {"status": "below_accuracy_bar", "validation": record["validation"]}}
        with patch.object(tasks, "_current_task", side_effect=lambda root, task, target: records.get(task)), \
                patch.object(tasks, "rooms_not_on_plan", return_value=set()):
            self.assertEqual(tasks._corner_subjects(Path("/x"), 3), [])

    def test_a_traced_room_wholly_inside_is_left_to_the_nested_subtraction(self):
        bar = _trace("Bar", [(10, 10), (30, 10), (30, 30), (10, 30)], method="enclosed_walls")
        saved, _record = self.apply([{"room": "Family", "points": R, "open_sides": ""}],
                                    [*R_PRINTED, ("Bar", (20, 20))], saved_records=[bar], asked=("Family",))
        kitchen = next(row for row in saved["rows"] if row["label"] == "Kitchen")
        self.assertEqual(len(kitchen["polygon"].interiors), 0)
        self.assertIn("Bar", kitchen.get("conflict", ""))


class ThirdReviewTests(unittest.TestCase):
    """Codex's third review, 11 Dec 2026."""
    apply = OutlineStepSplitTests.apply

    def test_a_room_asked_again_and_absorbed_into_a_split_still_replaces_its_old_trace(self):
        living = _trace("Living", [(0, 0), (80, 0), (80, 50), (0, 50)])
        validated = [{"room": "Living", "points": R, "open_sides": ""}, {"room": "Family", "points": R, "open_sides": ""}]
        saved, _record = self.apply(validated, R_PRINTED, saved_records=[living], asked=("Living", "Family"))
        self.assertIn("Living", saved["kwargs"]["replace_room_labels"])

    def test_no_split_when_a_piece_would_hold_no_printed_name(self):
        shape = Polygon(OPEN_PLAN)
        nameless = [("Kitchen", Polygon([(0, 0), (100, 0), (100, 128), (0, 128)])),
                    ("Dining", Polygon([(100, 0), (200, 0), (200, 128), (100, 128)])),
                    (None, Polygon([(200, 0), (252, 0), (252, 128), (200, 128)]))]
        with patch.object(tasks.room_outline, "split_open_plan", return_value=nameless):
            self.assertIsNone(tasks._split_among_printed(shape, ["Kitchen"], PRINTED, [], 50.0))


class CornerSubjectTests(unittest.TestCase):
    def test_a_room_of_a_split_sketch_keeps_its_corner_outline(self):
        # Codex review, 11 Dec 2026: Family, dropped by an earlier floor-with-no-room reply, kept its corner outline
        # until the outline step's split sketch (named Family) stopped being a subject; then it was deleted.
        outlines = {"status": "below_accuracy_bar", "validation": [
            {"room": "Kitchen", "points": R, "split_among": ["Dining", "Kitchen"]},
            {"room": "Family", "points": R, "split_among": ["Dining", "Kitchen"]}]}
        unnamed = {"status": "below_accuracy_bar", "validation": {"spaces": []},
                   "applied_value": {"dropped": [{"room": "Family", "reason": "inside"}]}}
        records = {"P0_room_outlines": outlines, "P0_unnamed_space": unnamed}
        family = _trace("Family", [(160, 0), (240, 0), (240, 120), (160, 120)], method="ai_corner_outline")
        family["declaration_source"] = "ai_determined"
        persisted = []
        with patch.object(tasks, "_current_task", side_effect=lambda root, task, target: records.get(task)), \
                patch.object(tasks, "rooms_not_on_plan", return_value=set()), \
                patch.object(tasks.reviewer_room_geometry_service, "current_records", return_value=[family]), \
                patch.object(tasks.reviewer_room_geometry_service, "_paths", return_value={}), \
                patch.object(tasks.reviewer_room_geometry_service, "persist_ai_determined_traces",
                             side_effect=lambda *args, **kwargs: persisted.append(kwargs)):
            tasks._retire_dropped_corner_outlines({"id": "job"}, Path("/x"), 3, tasks._corner_subjects(Path("/x"), 3))
        self.assertEqual(persisted, [])

    def test_a_split_sketch_gets_no_corner_redraw(self):
        # Redrawing from drawn corners follows the walls round the whole area: an open side has no corners.
        unnamed = {"status": "below_accuracy_bar", "validation": {"spaces": [
            {"room": "Family", "points": OPEN_PLAN, "split_among": ["Dining", "Family", "Kitchen"]},
            {"room": "Garage", "points": [(0, 200), (100, 200), (100, 300), (0, 300)]}]}}
        records = {"P0_unnamed_space": unnamed}
        with patch.object(tasks, "_current_task", side_effect=lambda root, task, target: records.get(task)), \
                patch.object(tasks, "rooms_not_on_plan", return_value=set()):
            subjects = tasks._corner_subjects(Path("/x"), 3)
        self.assertEqual([row[1] for row in subjects], ["Garage"])


if __name__ == "__main__":
    unittest.main()
