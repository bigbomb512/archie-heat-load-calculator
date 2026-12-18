import json
import tempfile
import unittest
from pathlib import Path

from tools.replay_corner_picks import questions, same_outline, summarise


def _question(root, name, reply, images=1):
    run = root / "ai_tasks" / "P0_outline_corners" / name / "runs" / "r1"
    run.mkdir(parents=True)
    (run / "prompt.md").write_text(f"Pick the corners of {name}.", encoding="utf-8")
    for index in range(images):
        (run / f"image-{index + 1}.png").write_bytes(b"png")
    (run / "record.json").write_text(json.dumps({"reply": reply}), encoding="utf-8")
    (run.parent.parent / "current.json").write_text(json.dumps({"run_path": "runs/r1"}), encoding="utf-8")


class SameOutlineTests(unittest.TestCase):
    def test_same_corners_from_another_start_or_direction(self):
        self.assertTrue(same_outline([1, 2, 3, 4], [3, 4, 1, 2]))
        self.assertTrue(same_outline([1, 2, 3, 4], [4, 3, 2, 1]))

    def test_a_different_corner_is_different(self):
        self.assertFalse(same_outline([1, 2, 3, 4], [1, 2, 3, 5]))
        self.assertFalse(same_outline([1, 2, 3, 4], [1, 3, 2, 4]))
        self.assertFalse(same_outline([1, 2, 3, 4], [1, 2, 3]))

    def test_no_answer_matches_nothing(self):
        self.assertFalse(same_outline(None, [1, 2, 3]))
        self.assertFalse(same_outline([], []))


class QuestionTests(unittest.TestCase):
    def test_reads_each_questions_current_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _question(root, "room-bed-page-4", '{"corners": [4, 5, 6], "missing_sides": ""}', images=2)
            _question(root, "room-hall-page-4", "not json")
            rows = questions(root)
        self.assertEqual([row["name"] for row in rows], ["room-bed-page-4", "room-hall-page-4"])
        self.assertEqual(rows[0]["saved"], [4, 5, 6])
        self.assertEqual(len(rows[0]["images"]), 2)
        self.assertIsNone(rows[1]["saved"])


class SummaryTests(unittest.TestCase):
    def test_counts_matches_thinking_time_and_cost_per_setting(self):
        results = [{"setting": "default", "same_as_saved": True, "reasoning_tokens": 1000, "seconds": 10, "cost_usd": 0.002},
                   {"setting": "low", "same_as_saved": False, "reasoning_tokens": 100, "seconds": 3, "cost_usd": 0.0005},
                   {"setting": "low", "same_as_saved": True, "reasoning_tokens": 200, "seconds": 5, "cost_usd": 0.0005}]
        summary = summarise(results)
        self.assertEqual(summary["default"], {"questions": 1, "same_as_saved": 1, "reasoning_tokens": 1000,
                                              "seconds": 10, "cost_usd": 0.002})
        self.assertEqual(summary["low"]["questions"], 2)
        self.assertEqual(summary["low"]["same_as_saved"], 1)
        self.assertEqual(summary["low"]["seconds"], 8)


if __name__ == "__main__":
    unittest.main()
