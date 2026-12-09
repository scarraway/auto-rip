"""Unit tests for riputils.parsers.makemkv."""
from __future__ import annotations

import unittest

from riputils.parsers.makemkv import (
    MakeMkvTrackHandle,
    extract_failing_stream,
    is_device_read_error_message,
    parse_disc_info,
    parse_drive_list,
    parse_makemkv_progress_line,
)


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

    def test_parse_makemkv_progress_line(self) -> None:
        prgv = parse_makemkv_progress_line("PRGV:32768,16384,65536")
        assert prgv is not None
        self.assertEqual(prgv.kind, "prgv")
        self.assertAlmostEqual(prgv.current_pct, 50.0)
        self.assertAlmostEqual(prgv.total_pct, 25.0)

        prgc = parse_makemkv_progress_line('PRGC:5014,0,"Saving to MKV file"')
        assert prgc is not None
        self.assertEqual(prgc.kind, "prgc")
        self.assertEqual(prgc.text, "Saving to MKV file")

        prgt = parse_makemkv_progress_line('PRGT:5018,0,"Saving 1 titles"')
        assert prgt is not None
        self.assertEqual(prgt.kind, "prgt")
        self.assertEqual(prgt.text, "Saving 1 titles")

        self.assertIsNone(parse_makemkv_progress_line('MSG:1005,0,1,"MakeMKV v1.17.7"'))
        msg = parse_makemkv_progress_line('MSG:5011,0,0,"Operation successfully completed"')
        assert msg is not None
        self.assertEqual(msg.kind, "msg")
        self.assertEqual(msg.text, "Operation successfully completed")

    def test_device_read_error_detection_and_stream_extraction(self) -> None:
        os_err = "Error 'OS error - STATUS_DEVICE_DATA_ERROR' occurred while reading '\\Device\\CdRom0' at offset '11082596352'"
        scsi_err = "Error 'Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR' occurred while reading '/BDMV/STREAM/00153.m2ts' at offset '1234'"
        ok_msg = "Operation successfully completed"

        self.assertTrue(is_device_read_error_message(os_err))
        self.assertTrue(is_device_read_error_message(scsi_err))
        self.assertFalse(is_device_read_error_message(ok_msg))

        self.assertIsNone(extract_failing_stream(os_err))
        self.assertEqual(extract_failing_stream(scsi_err), "00153.m2ts")
        self.assertIsNone(extract_failing_stream(ok_msg))


if __name__ == "__main__":
    unittest.main()
