"""Unit tests for riputils.parsers.common."""
from __future__ import annotations

import unittest
from pathlib import Path

from riputils.domain.source import SegmentMapKey, SourceFileKey
from riputils.parsers.common import (
    build_stream_match_keys,
    format_duration,
    format_size_human,
    normalize_drive_spec,
    normalize_segment_map,
    parse_duration_seconds,
    parse_episode_spec,
    parse_size_bytes,
    parse_size_mb,
    strip_html_tags,
)


class TestParsersCommon(unittest.TestCase):
    def test_duration_parsing_and_formatting(self) -> None:
        self.assertEqual(parse_duration_seconds("1:29:14"), 5354)
        self.assertEqual(parse_duration_seconds("07:20"), 440)
        self.assertEqual(parse_duration_seconds("45"), 45)
        self.assertEqual(parse_duration_seconds("0:01:10.500"), 70)
        self.assertEqual(parse_duration_seconds(""), 0)
        self.assertEqual(parse_duration_seconds(None), 0)
        self.assertEqual(parse_duration_seconds("bad"), 0)
        self.assertEqual(format_duration(5354), "1:29:14")
        self.assertEqual(format_duration(0), "0:00:00")

    def test_size_parsing_and_formatting(self) -> None:
        self.assertEqual(parse_size_bytes("2 GB"), 2 * 1024**3)
        self.assertAlmostEqual(parse_size_mb("1.5 GB"), 1536.0)
        self.assertEqual(parse_size_bytes("512 KB"), 512 * 1024)
        self.assertEqual(parse_size_bytes(""), 0)
        self.assertEqual(format_size_human(2 * 1024**3), "2.0 GB")
        self.assertEqual(format_size_human(61 * 1024**2), "61.0 MB")

    def test_episode_spec_single_vs_range(self) -> None:
        single = parse_episode_spec("2", "27")
        self.assertTrue(single.is_single_episode)
        self.assertEqual(single.season, 2)
        self.assertEqual(single.episode, 27)

        special = parse_episode_spec(None, "13")
        self.assertTrue(special.is_single_episode)
        self.assertEqual(special.season, 0)
        self.assertEqual(special.episode, 13)

        ep_range = parse_episode_spec("3", "27-38")
        self.assertFalse(ep_range.is_single_episode)
        self.assertEqual(ep_range.episode, 27)
        self.assertEqual(ep_range.end_episode, 38)
        self.assertEqual(ep_range.raw_text, "27-38")

    def test_segment_map_and_drive_normalization(self) -> None:
        self.assertEqual(normalize_segment_map(" 2, 3 , 4 "), ("2", "3", "4"))
        self.assertEqual(normalize_segment_map(""), ())
        keys = build_stream_match_keys("00029.M2TS", "29")
        self.assertEqual(
            keys,
            (
                SegmentMapKey(source_file="00029.m2ts", segments=("29",)),
                SourceFileKey(source_file="00029.m2ts"),
            ),
        )
        code, mount = normalize_drive_spec("d:\\")
        self.assertEqual(code, "D:")
        self.assertEqual(mount, Path("D:\\"))

    def test_strip_html_tags(self) -> None:
        self.assertEqual(strip_html_tags("<p>Bluey &amp; <b>Bingo</b>\n play.</p>"), "Bluey &amp; Bingo play.")


if __name__ == "__main__":
    unittest.main()
