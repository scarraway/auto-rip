"""Unit tests for binary PGS subtitle decoding and TVMaze matching."""
from __future__ import annotations

import struct
import unittest

from riputils.parsers.pgs import (
    PGS_CLOCK_HZ,
    SEG_OBJECT_DEF,
    SEG_PALETTE_DEF,
    decode_pgs_bytes,
    decode_rle_indices,
)
from riputils.parsers.tvmaze import match_text_to_episode, parse_tvmaze_show_payload


def _pack_pgs_segment(pts_sec: int, seg_type: int, payload: bytes) -> bytes:
    header = (
        b"PG"
        + struct.pack(">II", pts_sec * PGS_CLOCK_HZ, 0)
        + bytes([seg_type])
        + struct.pack(">H", len(payload))
    )
    return header + payload


class TestParsersPgsAndTvMaze(unittest.TestCase):
    def test_decode_rle_and_pgs_packet(self) -> None:
        # 4x2 image: row 1 = [1, 1, 1, 0], row 2 = [0, 0, 2, 2]
        rle = bytes(
            [
                0x00, 0x83, 0x01,  # short color run: 3x index 1
                0x00, 0x01,        # short zero run: 1x index 0
                0x00, 0x00,        # EOL
                0x00, 0x40, 0x02,  # 14-bit zero run: 2x index 0
                0x00, 0xC0, 0x02, 0x02,  # 14-bit color run: 2x index 2
            ]
        )
        indices = decode_rle_indices(rle)
        self.assertEqual(indices, [1, 1, 1, 0, 0, 0, 2, 2])

        # Build synthetic PDS (0x14) + ODS (0x15)
        pds_payload = bytes(
            [
                0x00, 0x00,              # palette id + version
                0x01, 235, 128, 128, 255,  # entry 1: white opaque
                0x02, 80, 240, 90, 200,    # entry 2: reddish
            ]
        )
        ods_header = bytes([0x00, 0x00, 0x00, 0xC0, 0x00, 0x00, 0x10]) + struct.pack(">HH", 4, 2)
        sup_bytes = _pack_pgs_segment(12, SEG_PALETTE_DEF, pds_payload) + _pack_pgs_segment(
            12, SEG_OBJECT_DEF, ods_header + rle
        )
        frames = decode_pgs_bytes(sup_bytes)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].pts_seconds, 12)
        self.assertEqual((frames[0].width, frames[0].height), (4, 2))
        self.assertEqual(frames[0].rgba_pixels[0][3], 255)
        self.assertEqual(frames[0].rgba_pixels[3], (0, 0, 0, 0))

    def test_tvmaze_parse_and_fuzzy_match(self) -> None:
        payload = {
            "name": "Sample Show",
            "premiered": "2019-05-10",
            "_embedded": {
                "episodes": [
                    {"season": 1, "number": 1, "name": "Pilot", "summary": "<p>First day.</p>"},
                    {"season": 2, "number": 4, "name": "Sleepytime", "summary": "<p>Bingo dreams of space.</p>"},
                ]
            },
        }
        season_data = parse_tvmaze_show_payload(payload, season=2)
        self.assertEqual(season_data.show_name, "Sample Show")
        self.assertEqual(season_data.year, 2019)
        self.assertEqual(len(season_data.episodes), 1)

        exact = match_text_to_episode("THIS EPISODE OF BLUEY IS CALLED SLEEPYTIME", season_data.episodes)
        self.assertIsNotNone(exact)
        assert exact is not None
        self.assertEqual(exact[0].number, 4)
        self.assertEqual(exact[1], 1.0)


if __name__ == "__main__":
    unittest.main()
