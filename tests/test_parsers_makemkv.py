"""Unit tests for riputils.parsers.makemkv."""
from __future__ import annotations

import unittest

from riputils.parsers.makemkv import MakeMkvTrackHandle, parse_disc_info, parse_drive_list


class TestParsersMakeMkv(unittest.TestCase):
    def test_parse_drive_list(self) -> None:
        stdout = "\n".join(
            [
                'DRV:0,2,999,12,"BD-RE WH16NS40","Sample Disc","D:\\"',
                'DRV:1,256,999,0,"","",""',
            ]
        )
        drives = parse_drive_list(stdout)
        self.assertEqual(len(drives), 1)
        self.assertEqual(drives[0].drive_code, "D:")
        self.assertEqual(drives[0].disc_label, "Sample Disc")
        self.assertEqual(drives[0].native_ref, 0)

    def test_parse_disc_info_tracks_and_streams(self) -> None:
        stdout = "\n".join(
            [
                'CINFO:2,0,"Sample Series"',
                'TINFO:0,9,0,"0:07:20"',
                'TINFO:0,10,0,"1.6 GB"',
                'TINFO:0,11,0,"1717986918"',
                'TINFO:0,16,0,"00029.m2ts"',
                'TINFO:0,26,0,"29"',
                'TINFO:0,27,0,"Sample_t00.mkv"',
                'SINFO:0,0,1,6201,"Video"',
                'SINFO:0,0,3,0,"und"',
                'SINFO:0,1,1,6202,"Audio"',
                'SINFO:0,1,3,0,"eng"',
                'SINFO:0,2,1,6202,"Audio"',
                'SINFO:0,2,3,0,"spa"',
                'SINFO:0,3,1,6203,"Subtitles"',
                'SINFO:0,3,3,0,"fra"',
            ]
        )
        disc = parse_disc_info(stdout)
        self.assertEqual(disc.label, "Sample Series")
        self.assertEqual(len(disc.tracks), 1)
        tr = disc.tracks[0]
        self.assertEqual(tr.duration_sec, 440)
        self.assertEqual(tr.size_bytes, 1717986918)
        self.assertEqual(tr.audio_languages, ("eng", "spa"))
        self.assertEqual(
            tr.native_handle,
            MakeMkvTrackHandle(tid=0, output_filename="Sample_t00.mkv"),
        )


if __name__ == "__main__":
    unittest.main()
