import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

from riputils.config import RipConfig, load_config
from riputils.discdb import compute_thediscdb_hash
from riputils.makemkv import parse_disc_info, parse_drive_list
from riputils.plex import match_tracks, resolve_library_target, sanitize_filename


class TestRipUtils(unittest.TestCase):
    def test_compute_bluray_and_dvd_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stream = root / "BDMV" / "STREAM"
            stream.mkdir(parents=True)
            (stream / "00002.m2ts").write_bytes(b"a" * 10)
            (stream / "00001.m2ts").write_bytes(b"b" * 20)
            (stream / "ignore.txt").write_bytes(b"c" * 99)

            h, fmt = compute_thediscdb_hash(root)
            expected = hashlib.md5(struct.pack("<qq", 20, 10)).hexdigest().upper()
            self.assertEqual(fmt, "blu-ray")
            self.assertEqual(h, expected)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vts = root / "VIDEO_TS"
            vts.mkdir()
            (vts / "VTS_01_1.VOB").write_bytes(b"x" * 100)
            (vts / "VIDEO_TS.IFO").write_bytes(b"y" * 50)
            h, fmt = compute_thediscdb_hash(root)
            expected = hashlib.md5(struct.pack("<qq", 50, 100)).hexdigest().upper()
            self.assertEqual(fmt, "dvd")
            self.assertEqual(h, expected)

    def test_parse_drive_and_disc_info(self):
        drv_out = 'DRV:0,2,999,12,"BD-RE","Sample Disc","D:"\nDRV:1,256,999,0,"","",""\n'
        drives = parse_drive_list(drv_out)
        self.assertEqual(len(drives), 1)
        self.assertEqual(drives[0]["drive"], "D:")

        info_out = "\n".join([
            'CINFO:2,0,"Sample Series"',
            'TINFO:0,9,0,"0:07:20"',
            'TINFO:0,10,0,"1.6 GB"',
            'TINFO:0,16,0,"00029.m2ts"',
            'TINFO:0,26,0,"29"',
            'TINFO:0,27,0,"Sample_t00.mkv"',
            'SINFO:0,1,1,6202,"Audio"',
            'SINFO:0,1,3,0,"eng"',
        ])
        title, titles = parse_disc_info(info_out)
        self.assertEqual(title, "Sample Series")
        self.assertEqual(len(titles), 1)
        self.assertEqual(titles[0]["audio_langs"], ["eng"])
        self.assertEqual(titles[0]["duration_sec"], 440)

    def test_match_tracks_and_existing_folder_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            tv_root = Path(tmp) / "TV Shows"
            existing = tv_root / "Bluey (2018) {tvdb-353546}"
            existing.mkdir(parents=True)
            cfg = RipConfig(
                tv_root=tv_root,
                movie_root=Path(tmp) / "Movies",
                staging_dir=Path(tmp) / "_staging",
                cache_dir=Path(tmp) / "_cache",
                makemkv_exe=None,
                plex_scanner_exe=None,
                plex_transcoder_exe=None,
            )
            media = {"title": "Bluey", "year": 2018, "type": "Series", "externalids": {"tmdb": "82728"}}
            target_dir, base_name, is_series = resolve_library_target(media, cfg)
            self.assertEqual(target_dir, existing)
            self.assertEqual(base_name, "Bluey (2018)")
            self.assertTrue(is_series)

            mak_titles = [
                {"tid": 0, "source_file": "00001.mpls", "segment_map": "1", "duration_str": "0:00:30", "duration_sec": 30, "size_str": "10 MB", "size_mb": 10.0, "out_name": "t00.mkv", "audio_langs": ["eng"]},
                {"tid": 1, "source_file": "00029.m2ts", "segment_map": "29", "duration_str": "0:07:20", "duration_sec": 440, "size_str": "1.6 GB", "size_mb": 1638.4, "out_name": "t01.mkv", "audio_langs": ["eng"]},
                {"tid": 2, "source_file": "00034.m2ts", "segment_map": "34", "duration_str": "0:07:11", "duration_sec": 431, "size_str": "1.5 GB", "size_mb": 1536.0, "out_name": "t02.mkv", "audio_langs": ["fra"]},
                {"tid": 3, "source_file": "00038.m2ts", "segment_map": "38", "duration_str": "0:01:19", "duration_sec": 79, "size_str": "61 MB", "size_mb": 61.0, "out_name": "t03.mkv", "audio_langs": ["eng"]},
                {"tid": 4, "source_file": "00000.mpls", "segment_map": "2,3,4", "duration_str": "1:29:14", "duration_sec": 5354, "size_str": "18.0 GB", "size_mb": 18432.0, "out_name": "t04.mkv", "audio_langs": ["eng"]},
            ]
            db_disc = {
                "titles": [
                    {"sourceFile": "00001.mpls", "segmentMap": "1", "item": None},
                    {"sourceFile": "00029.m2ts", "segmentMap": "29", "item": {"type": "Episode", "season": "2", "episode": "27", "title": "Grandad"}},
                    {"sourceFile": "00034.m2ts", "segmentMap": "34", "item": {"type": "Episode", "season": "2", "episode": "28", "title": "Grandad - French"}},
                    {"sourceFile": "00038.m2ts", "segmentMap": "38", "item": {"type": "Extra", "season": "0", "episode": "13", "title": "Mower"}},
                    {"sourceFile": "00000.mpls", "segmentMap": "2,3,4", "item": {"type": "Episode", "season": "3", "episode": "27-38", "title": "Play All - Part 1"}},
                ]
            }
            plan = match_tracks(mak_titles, db_disc, target_dir, base_name, is_series)
            self.assertEqual(plan[0]["action"], "SKIP")
            self.assertEqual(plan[1]["action"], "RIP")
            self.assertEqual(plan[1]["dest"], existing / "Season 02" / "Bluey (2018) - s02e27 - Grandad.mkv")
            self.assertEqual(plan[2]["action"], "ALT_AUDIO")
            self.assertEqual(plan[3]["dest"], existing / "Shorts" / "Mower.mkv")
            self.assertEqual(plan[4]["action"], "SKIP")
            self.assertIn("range skipped", plan[4]["reason"].lower())

    def test_config_precedence_and_sanitize(self):
        self.assertEqual(sanitize_filename('Foo: Bar / Baz?'), "Foo - Bar - Baz")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / "config.toml"
            cfg_file.write_text('[paths]\ntv_root = "/from/toml/tv"\n', encoding="utf-8")
            cfg = load_config(root, config_path=cfg_file, overrides={"tv_root": "/from/cli/tv"})
            self.assertEqual(cfg.tv_root, Path("/from/cli/tv"))


if __name__ == "__main__":
    unittest.main()
