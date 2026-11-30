"""Level spellings used to match pages from the same drawing set."""

import unittest

from ai.page_inventory import level_key


class LevelKeyTests(unittest.TestCase):
    def test_level_spellings_from_real_runs_group(self):
        spellings = {
            "lower ground": ("LGF", "L.G.F.", "Lower Ground", "Lower Ground Floor"),
            "upper ground": ("UGF", "Upper Ground"),
            "basement": ("B", "Basement", "BSMT"),
            "first": ("FIRST FL", "First Floor", "1st"),
            "second": ("SECOND FLR", "Second Floor", "2nd"),
            "third": ("THIRD FLOOR", "Third Floor", "3rd"),
        }
        for expected, names in spellings.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(level_key(name), expected)

        self.assertEqual(level_key("Level 1"), "level 1")
        self.assertNotEqual(level_key("Level 1"), level_key("First Floor"))


if __name__ == "__main__":
    unittest.main()
