"""Small saved-text fixtures for room labels split into PDF glyph runs."""
import unittest
from pathlib import Path
from unittest.mock import patch

from ai import room_inference
from backend import autonomous_tasks_service as tasks


class HouseRoomTextRecovery(unittest.TestCase):
    def test_split_glyph_room_labels_keep_bedroom_number(self):
        expected = {'BE D R OOM 2': 'Bedroom 2', 'W IR': 'Wir',
                    'E NSU ITE': 'Ensuite', 'S T U D Y N OOK': 'Study nook',
                    'WAL K I N R O B E': 'Walk in robe'}
        for printed, name in expected.items():
            with self.subTest(printed=printed):
                self.assertEqual(room_inference.parse_room_label_item(printed)[0], name)
        for note in ('BEDROOM 2 NOTE', 'DINING KITCHEN', '2 BEDROOM'):
            with self.subTest(note=note):
                self.assertIsNone(room_inference.parse_room_label_item(note)[0])
        self.assertIn('study nook', room_inference.HOUSE_ONLY_TERMS)

    def test_text_line_bbox_is_local_to_label(self):
        items = [{'text': 'BED', 'bbox': [10, 10, 25, 20]},
                 {'text': 'ROOM', 'bbox': [26, 10, 50, 20]},
                 {'text': 'DINING', 'bbox': [100, 12, 140, 22]}]
        lines = room_inference._text_item_lines(items)
        self.assertEqual(lines[0], ('BED ROOM', [10, 10, 50, 20]))
        self.assertEqual(lines[1], ('DINING', [100, 12, 140, 22]))

    def test_house_plan_names_add_text_layer_names_only_for_dwelling(self):
        spatial = {'pages': [{'page': 9, 'width': 100, 'height': 100,
                              'standalone_text_items': [
                                  {'text': 'BE', 'bbox': [10, 10, 20, 20]},
                                  {'text': 'D', 'bbox': [21, 10, 25, 20]},
                                  {'text': 'R', 'bbox': [26, 10, 30, 20]},
                                  {'text': 'OOM', 'bbox': [31, 10, 48, 20]},
                                  {'text': '2', 'bbox': [49, 10, 53, 20]}]}]}
        with patch.object(tasks, '_inferred_rooms_for_plan', return_value=[]), \
             patch.object(tasks, '_reading_room_names', return_value=[]), \
             patch.object(tasks, '_read', return_value=spatial), \
             patch('backend.house_windows_service.is_dwelling', return_value=True):
            self.assertIn('Bedroom 2', tasks._p0_plan_names(Path('/tmp/example'), 9))
        with patch.object(tasks, '_inferred_rooms_for_plan', return_value=[]), \
             patch('backend.house_windows_service.is_dwelling', return_value=False):
            self.assertEqual(tasks._p0_plan_names(Path('/tmp/example'), 9), set())

    def test_fallback_outlines_include_names_found_after_saved_inference(self):
        inferred = [{'label': 'Bedroom 3', 'page': 9, 'area_m2': None}]
        with patch.object(tasks, '_p0_plan_names', return_value={'Bedroom 2', 'Bedroom 3'}):
            names, missing = tasks._p0_outline_room_names(
                Path('/tmp/example'), None, 0, inferred_rooms=inferred, dwelling=True)
        self.assertEqual(names, ['Bedroom 2', 'Bedroom 3'])
        self.assertEqual(missing, ['Bedroom 2', 'Bedroom 3'])

    def printed(self, items, dwelling=True, ai_names=()):
        """Patches for one house page whose text layer holds `items`; the AI's names are `ai_names`."""
        from contextlib import ExitStack
        spatial = {'pages': [{'page': 2, 'width': 1000, 'height': 1000, 'standalone_text_items': items}]}
        stack = ExitStack()
        stack.enter_context(patch.object(tasks, '_inferred_rooms_for_plan', return_value=[]))
        stack.enter_context(patch.object(tasks, '_reading_room_names', return_value=list(ai_names)))
        stack.enter_context(patch.object(tasks, '_read', return_value=spatial))
        stack.enter_context(patch.object(tasks, '_memo_by_files', side_effect=lambda _n, _r, _f, compute, *_a: compute()))
        stack.enter_context(patch('backend.house_windows_service.is_dwelling', return_value=dwelling))
        return stack

    GYM_THEATRE = [{'text': 'GYM', 'bbox': [100, 100, 130, 110]},
                   {'text': 'HOME', 'bbox': [300, 100, 330, 110]}, {'text': 'THEATRE', 'bbox': [332, 100, 380, 110]}]

    def test_printed_names_reach_a_house_plan(self):
        # Mosman's lower ground floor, 2026-12-01: the luna page reading listed neither name.
        with self.printed(self.GYM_THEATRE):
            names = tasks._p0_plan_names(Path('/tmp/example'), 2)
            labels = tasks._p0_label_points(Path('/tmp/example'), 2, {'image_scale': 2.0})
        self.assertTrue({'Gym', 'Home Theatre'} <= names)
        self.assertEqual(sorted(labels), [('Gym', (230.0, 210.0)), ('Home Theatre', (680.0, 210.0))])

    def test_a_name_already_placed_on_the_line_keeps_its_spelling(self):
        # "ENS" listed as "Ens" stays one label: a second name on the same line would split the room in two.
        with self.printed([{'text': 'ENS', 'bbox': [100, 100, 124, 110]}], ai_names=['Ens']):
            names = tasks._p0_plan_names(Path('/tmp/example'), 2)
            labels = tasks._p0_label_points(Path('/tmp/example'), 2, {'image_scale': 1.0})
        self.assertEqual(labels, [('Ens', (112.0, 105.0))])
        self.assertNotIn('Ensuite', names)

    def test_a_printed_spelling_the_names_dont_match_is_added_at_its_place(self):
        with self.printed([{'text': "L'DRY", 'bbox': [100, 100, 130, 110]}]):
            labels = tasks._p0_label_points(Path('/tmp/example'), 2, {'image_scale': 1.0})
        self.assertEqual(labels, [('Laundry', (115.0, 105.0))])

    def test_a_shop_plan_gets_no_printed_names(self):
        with self.printed(self.GYM_THEATRE, dwelling=False):
            self.assertEqual(tasks._p0_plan_names(Path('/tmp/example'), 2), set())
            self.assertEqual(tasks._p0_label_points(Path('/tmp/example'), 2, {'image_scale': 1.0}), [])

    def test_a_page_without_text_adds_nothing(self):
        with self.printed([], ai_names=['Study']):
            self.assertEqual(tasks._p0_plan_names(Path('/tmp/example'), 2), {'Study'})
            self.assertEqual(tasks._p0_label_points(Path('/tmp/example'), 2, {'image_scale': 1.0}), [])

    def test_a_printed_name_takes_the_existing_spelling(self):
        # Mosman's first floor: the page reading listed "Home office"; "STAIR HOME OFFICE" must not add "Home Office".
        with self.printed([{'text': 'STAIR HOME OFFICE', 'bbox': [100, 100, 270, 110]}], ai_names=['Home office']):
            names = tasks._p0_plan_names(Path('/tmp/example'), 2)
            labels = tasks._p0_label_points(Path('/tmp/example'), 2, {'image_scale': 1.0})
        self.assertEqual(names, {'Home office'})
        self.assertEqual([name for name, _point in labels], ['Home office'])

    def test_two_spellings_of_one_name_place_the_same_one_every_run(self):
        # "Wir" and "WIR" both listed: the line took whichever the set gave first, so runs differed (2026-12-05).
        with self.printed([{'text': 'WIR', 'bbox': [100, 100, 124, 110]}], ai_names=['Wir', 'WIR']):
            labels = tasks._p0_label_points(Path('/tmp/example'), 2, {'image_scale': 1.0})
        self.assertEqual(labels, [('WIR', (112.0, 105.0))])


if __name__ == '__main__':
    unittest.main()
