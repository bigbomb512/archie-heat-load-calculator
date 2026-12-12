"""The "why this use" sentence on a room card is read by contractors: plain words, no internal terms (polish, 12 Dec 2026).
The full sample-house run showed "House room label retained as house living in the evidenced dwelling context."."""
import ast
import unittest
from pathlib import Path

from ai import room_use_resolution

JARGON = ("controlled", "taxonomy", "evidenced", "retained", "dwelling context", "override.")


class RoomUseWordingTests(unittest.TestCase):
    def test_house_room_sentence(self):
        result = room_use_resolution.score_use_evidence("Kitchen", "house_living", {}, dwelling=True)
        self.assertEqual(result["rationale"], "Named Kitchen on the drawings, in a house: used as house living.")

    def test_no_internal_terms_in_reason_sentences(self):
        # Every string that can end up in a room's "rationale" (the sentence on the room card); error messages and
        # docstrings aren't shown there.
        tree = ast.parse(Path(room_use_resolution.__file__).read_text())
        values = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                names = [target.id for target in node.targets if isinstance(target, ast.Name)]
                names += [item.id for target in node.targets if isinstance(target, ast.Tuple) for item in target.elts if isinstance(item, ast.Name)]
                if "rationale" in names:
                    values.append(node.value)
            elif isinstance(node, ast.Dict):
                values += [value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant) and key.value == "rationale"]
        sentences = [item.value for value in values for item in ast.walk(value) if isinstance(item, ast.Constant) and isinstance(item.value, str) and " " in item.value]
        self.assertGreater(len(sentences), 10)
        offending = [text for text in sentences if any(word in text.casefold() for word in JARGON)]
        self.assertEqual(offending, [])

if __name__ == "__main__":
    unittest.main()
