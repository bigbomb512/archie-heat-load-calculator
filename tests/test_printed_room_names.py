"""A house plan's room names read from its text layer with a fixed list of house room words (plan
docs/superpowers/plans/2026-12-05-printed-house-room-names.md, Task 1)."""

import unittest

from ai import printed_room_names as prn


def text_page(*rows):
    """A spatial_ocr page from (text, x0, top, x1, bottom) rows; a letter-spaced name is several rows on one line."""
    return {"standalone_text_items": [{"text": text, "bbox": [x0, top, x1, bottom]} for text, x0, top, x1, bottom in rows]}


def names(page, scale=1.0):
    return [name for name, _point in prn.house_room_labels(page, scale)]


class HouseRoomLabelTests(unittest.TestCase):
    def test_room_words_are_found_and_other_text_is_not(self):
        page = text_page(
            ("GYM", 100, 100, 130, 110), ("HOME THEATRE", 300, 100, 380, 110), ("WINE CELLAR", 500, 100, 570, 110),
            ("BEDROOM 5", 100, 300, 160, 310), ("L'DRY", 300, 300, 330, 310), ("LIVING 00", 500, 300, 560, 310),
            ("SHOWER", 100, 500, 140, 510), ("CHILLED CELLAR STORAGE", 300, 500, 420, 510), ("W 06", 500, 500, 520, 510),
            ("DINCEL WALL", 600, 500, 680, 510), ("OUTDOOR DINING", 100, 700, 190, 710))
        self.assertEqual(names(page), ["Bedroom 5", "Gym", "Home Theatre", "Laundry", "Living", "Wine Cellar"])

    def test_letter_spaced_names_are_rejoined(self):
        page = text_page(("W", 100, 100, 108, 110), ("IR", 110, 100, 124, 110),
                         ("BE", 300, 100, 312, 110), ("D R", 314, 100, 330, 110), ("OOM 2", 332, 100, 360, 110),
                         ("L I", 500, 100, 512, 110), ("F T", 514, 100, 526, 110))
        self.assertEqual(names(page), ["Bedroom 2", "WIR"])

    def test_a_line_of_two_phrases_gives_the_room_at_its_place(self):
        labels = prn.house_room_labels(text_page(("STAIR HOME OFFICE", 100, 100, 270, 110)))
        self.assertEqual([name for name, _point in labels], ["Home Office"])
        self.assertGreater(labels[0][1][0], 185)
        self.assertEqual(labels[0][1][1], 105.0)

    def test_master_bed_is_one_room_not_a_master_bedroom_and_a_bedroom(self):
        # The sample house's first floor (10 Dec 2026) prints "MASTER BED"; it was read as "Master Bedroom" and
        # "Bedroom" side by side, and each became a room of its own beside the printed label.
        labels = prn.house_room_labels(text_page(("MASTER BED", 100, 100, 160, 110), ("MAIN BED", 300, 100, 350, 110)))
        self.assertEqual(labels, [("Master Bedroom", (130.0, 105.0)), ("Master Bedroom", (325.0, 105.0))])

    def test_a_note_ending_in_a_slash_is_not_a_name(self):
        # Turramurra's first floor prints "GARAGE /" as the first line of a note.
        self.assertEqual(names(text_page(("GARAGE /", 100, 100, 160, 110))), [])

    def test_points_are_scaled(self):
        self.assertEqual(prn.house_room_labels(text_page(("STUDY", 100, 100, 140, 110)), scale=2.0),
                         [("Study", (240.0, 210.0))])

    def test_a_page_without_text_gives_nothing(self):
        self.assertEqual(prn.house_room_labels({}), [])


if __name__ == "__main__":
    unittest.main()
