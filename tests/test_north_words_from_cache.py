"""North-arrow words come from the job's saved page words, so a fresh process doesn't parse the PDF again (2026-11-30)."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ai import autonomous_tasks as a


class FakeText:
    def __init__(self, root, source):
        pass

    def words(self, number):
        return [{"text": "NORTH", "bbox": [10, 80, 30, 90]}, {"text": "ELEVATION", "bbox": [0, 0, 1, 1]},
                {"text": "North", "bbox": [50, 50, 70, 60]}, {"text": "x", "bbox": [0, 0, 1, 1]}]

    def size(self, number):
        return (100.0, 100.0)


class NorthWordsTests(unittest.TestCase):
    def test_saved_words_are_used_without_parsing_the_pdf(self):
        with TemporaryDirectory() as folder:
            pdf = Path(folder) / "set.pdf"
            pdf.write_bytes(b"%PDF-1")
            with patch("backend.pdf_page_text_cache.PdfText", FakeText), \
                    patch.object(a, "_read_north_word_points", side_effect=AssertionError("parsed")):
                self.assertEqual(a.north_word_points(pdf, 1, folder), [(0.6, 0.55)])

    def test_a_cache_failure_reads_the_page_as_before(self):
        with TemporaryDirectory() as folder:
            pdf = Path(folder) / "set.pdf"
            pdf.write_bytes(b"%PDF-2")
            with patch("backend.pdf_page_text_cache.PdfText", side_effect=OSError("no cache")), \
                    patch.object(a, "_read_north_word_points", return_value=[(0.5, 0.5)]) as read:
                self.assertEqual(a.north_word_points(pdf, 1, folder), [(0.5, 0.5)])
                self.assertEqual(read.call_count, 1)


if __name__ == "__main__":
    unittest.main()
