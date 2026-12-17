import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import internal_gains_resolution_service as gains, job_files, vision_extraction_service as vision


def _replace_then_other_write(real_replace, other=b"another request's bytes"):
    """os.replace that lands this writer's file, then lets another request replace the same file."""
    def replace(src, dst):
        real_replace(src, dst)
        Path(dst).write_bytes(other)
    return replace


class NoteWriteRaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.value = {"records": [{"room_id": "a", "n": 1}]}
        self.own = json.dumps(self.value, indent=2, allow_nan=False).encode("utf-8")

    def _check(self, module, writer):
        name = "internal_gains_resolution.json"
        with job_files.tracking_writes({name}) as writes, \
                patch.object(module.os, "replace", _replace_then_other_write(os.replace)):
            writer(self.root / name, self.value)
        self.assertEqual(writes[name], self.own)
        self.assertEqual((self.root / name).read_bytes(), b"another request's bytes")

    def test_gains_write_records_own_bytes_not_a_later_write(self):
        self._check(gains, gains._write)

    def test_vision_write_records_own_bytes_not_a_later_write(self):
        self._check(vision, vision._atomic_json)

    def test_untracked_write_is_a_no_op_and_bytes_unchanged(self):
        path = self.root / "internal_gains_resolution.json"
        gains._write(path, self.value)
        self.assertEqual(path.read_bytes(), self.own)
        vision._atomic_json(self.root / "vision_response.json", self.value)
        self.assertEqual((self.root / "vision_response.json").read_bytes(), self.own)


if __name__ == "__main__":
    unittest.main()
