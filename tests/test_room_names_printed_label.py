"""The room-naming answer is checked against the names printed inside each enclosed area.

Sample house, 18 Dec 2026: the AI named the walled box holding the printed STUDY "Family", though FAMILY is printed
outside it. The Study's outline then kept coming back as "the same space as Family" and was thrown away seven times,
and the Study was left out of the load."""

import unittest

from shapely.geometry import box

from ai import room_outline


STUDY_BOX = box(1273, 981, 1523, 1187)
STAIR_BOX = box(1096, 981, 1266, 1286)
LABELS = [("Family", (1379, 732)), ("Stair", (1181, 1012)), ("Study", (1400, 1079))]


class PrintedLabelNamesTest(unittest.TestCase):
    def test_an_area_named_after_a_label_printed_elsewhere_takes_the_one_printed_inside(self):
        names, notes = room_outline.names_from_printed_labels({0: "Stair", 1: "Family"}, [STAIR_BOX, STUDY_BOX], LABELS)
        self.assertEqual(names, {0: "Stair", 1: "Study"})
        self.assertEqual(len(notes), 1)
        self.assertIn("Study", notes[0])
        self.assertIn("Family", notes[0])

    def test_a_name_with_its_own_label_inside_is_kept(self):
        labels = LABELS + [("Family", (1300, 1000))]   # FAMILY printed in this area as well
        names, notes = room_outline.names_from_printed_labels({1: "Family"}, [STAIR_BOX, STUDY_BOX], labels)
        self.assertEqual((names, notes), ({1: "Family"}, []))

    def test_a_name_not_printed_on_the_page_is_kept(self):
        # A use name ("Office") or a spelling the labels don't carry: no printed evidence against it.
        names, notes = room_outline.names_from_printed_labels({1: "Office"}, [STAIR_BOX, STUDY_BOX], LABELS)
        self.assertEqual((names, notes), ({1: "Office"}, []))

    def test_an_area_holding_two_printed_names_is_kept(self):
        labels = LABELS + [("Living", (1450, 1150))]
        names, notes = room_outline.names_from_printed_labels({1: "Family"}, [STAIR_BOX, STUDY_BOX], labels)
        self.assertEqual((names, notes), ({1: "Family"}, []))

    def test_an_area_with_no_printed_name_is_kept(self):
        names, notes = room_outline.names_from_printed_labels({1: "Family"}, [STAIR_BOX, STUDY_BOX], [("Family", (1379, 732))])
        self.assertEqual((names, notes), ({1: "Family"}, []))

    def test_not_a_room_is_kept(self):
        names, notes = room_outline.names_from_printed_labels({1: room_outline.NOT_A_ROOM}, [STAIR_BOX, STUDY_BOX], LABELS)
        self.assertEqual((names, notes), ({1: room_outline.NOT_A_ROOM}, []))

    def test_a_name_printed_twice_and_already_given_to_the_other_area_is_not_taken(self):
        other = box(1600, 981, 1800, 1187)   # STUDY is printed here too, and this area was named Study
        labels = LABELS + [("Study", (1700, 1079))]
        names, notes = room_outline.names_from_printed_labels({1: "Family", 2: "Study"}, [STAIR_BOX, STUDY_BOX, other], labels)
        self.assertEqual((names, notes), ({1: "Family", 2: "Study"}, []))

    def test_a_printed_void_or_lift_is_not_given_to_an_area(self):
        # Turramurra first floor: VOID is printed in an area the AI named Study nook; a void isn't a room to name.
        for marker in ("Void", "LIFT", "Stair"):
            labels = [("Study nook", (1181, 1012)), (marker, (1400, 1079))]
            names, notes = room_outline.names_from_printed_labels({1: "Study nook"}, [STAIR_BOX, STUDY_BOX], labels)
            self.assertEqual((names, notes), ({1: "Study nook"}, []), marker)

    def test_two_spellings_of_one_room_are_left_alone(self):
        labels = [("Walk in robe", (1181, 1012)), ("Wir", (1400, 1079))]
        names, notes = room_outline.names_from_printed_labels({1: "Walk in robe"}, [STAIR_BOX, STUDY_BOX], labels)
        self.assertEqual((names, notes), ({1: "Walk in robe"}, []))

    def test_two_swapped_names_are_both_put_right(self):
        family_box = box(1300, 700, 1450, 760)
        names, _notes = room_outline.names_from_printed_labels({0: "Study", 1: "Family"}, [family_box, STUDY_BOX], LABELS)
        self.assertEqual(names, {0: "Family", 1: "Study"})


if __name__ == "__main__":
    unittest.main()
