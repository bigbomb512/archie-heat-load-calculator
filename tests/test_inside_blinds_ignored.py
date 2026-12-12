"""Inside blinds and curtains don't change the load on any path (mechanical contractor via the owner, 12 Dec 2026).
Codex review of the first change: a saved or reviewed internal shading factor still cut the solar gain."""
import unittest
from pathlib import Path

from ai import glazing_angle, glazing_calculation, opening_solar_resolution


class InsideBlindsIgnoredTests(unittest.TestCase):
    def test_policy_is_off(self):
        self.assertFalse(glazing_angle.INSIDE_SHADING_COUNTED)

    def test_manual_and_saved_windows_ignore_an_internal_factor(self):
        # The solar formula stays plain arithmetic (its analytical benchmark passes a 0.75 inside factor); the hourly
        # step and reviewed windows pass it the counted factor, 1.0 whatever was recorded.
        self.assertEqual(glazing_calculation.counted_internal_factor(0.5), 1.0)
        self.assertEqual(glazing_calculation.counted_internal_factor(1.0), 1.0)
        with self.assertRaises(ValueError):
            glazing_calculation.counted_internal_factor(1.5)                                             # still checked
        self.assertEqual(glazing_calculation.manual_solar_transmission(500, 1.8, 0.5, 0.5, 1.0), 0.225)  # outside shade counts
        from ai import hourly_loads
        source = Path(hourly_loads.__file__).read_text() + Path(glazing_calculation.__file__).read_text()
        self.assertEqual(source.count('counted_internal_factor(window["internal_shading_factor"])'), 2)

    def test_opening_solar_resolution_ignores_an_internal_factor(self):
        shading = opening_solar_resolution._shading_for({"internal_shading_factor": 0.5, "internal_shade": {"kind": "curtain"}})
        self.assertEqual(shading["internal_factor"], 1.0)


if __name__ == "__main__":
    unittest.main()
