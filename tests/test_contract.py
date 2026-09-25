"""Locks osc.tools.raw_size() against tdl's real --raw export shape (see the ponytail note in tools.py)."""
import unittest

from osc.tools import raw_size

# Media block from a real `tdl chat export --raw` (tdl 0.20.4, captured 2026-09-26).
REAL_RAW = {"Media": {"Document": {"Size": 626107601, "MimeType": "video/x-matroska"}}}


class RawSizeTest(unittest.TestCase):
    def test_parses_real_export(self):
        self.assertEqual(raw_size(REAL_RAW), 626107601)

    def test_missing_media_is_none(self):
        self.assertIsNone(raw_size({}))
        self.assertIsNone(raw_size(None))
