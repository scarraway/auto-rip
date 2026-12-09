"""Comprehensive unit tests for I/O adapters, drive detection, and AdapterRegistry."""
from __future__ import annotations

import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from PIL import Image

from riputils.adapters.drives import (
    CompositeDriveDetector,
    MakeMkvDriveDetector,
    WindowsCdromDriveDetector,
    select_optical_drive,
)
from riputils.adapters.identifiers.discdb_hash import TheDiscDbHashIdentifier
from riputils.adapters.libraries.plex import PlexLibraryAdapter
from riputils.adapters.matchers.pgs_winrt_ocr import (
    PgsWinRtOcrMatcher,
    extract_intro_pgs_frames,
    run_winrt_ocr,
    stitch_pgs_frames_to_image,
)
from riputils.adapters.metadata.thediscdb import TheDiscDbMetadataProvider
from riputils.adapters.metadata.tvmaze import TvMazeClient
from riputils.adapters.registry import AdapterRegistry
from riputils.adapters.rippers.makemkv import MakeMkvRipperAdapter
from riputils.domain.catalog import (
    AlbumWork,
    CatalogDisc,
    EpisodeItem,
    ExternalIds,
    ExtraCategory,
    ExtraItem,
    MovieItem,
    MovieWork,
    SeriesWork,
    UnclassifiedItem,
)
from riputils.domain.source import (
    DiscFingerprint,
    DiscMediaKind,
    OpticalDrive,
    SourceDisc,
    SourceTrack,
)
from riputils.parsers.common import build_stream_match_keys
from riputils.parsers.makemkv import MakeMkvTrackHandle
from riputils.parsers.pgs import PGS_CLOCK_HZ, SEG_OBJECT_DEF, SEG_PALETTE_DEF, PgsFrame
from riputils.parsers.tvmaze import TvMazeEpisodeInfo, TvMazeShowSeason


def _build_synthetic_sup() -> bytes:
    pds = bytes([0, 0, 1, 235, 128, 128, 255])
    rle = bytes([0x00, 0x84, 0x01])  # 4 pixels of color 1
    ods = bytes([0, 0, 0, 0xC0, 0, 0, 8]) + struct.pack(">HH", 2, 2) + rle

    def seg(seg_type: int, payload: bytes) -> bytes:
        return (
            b"PG"
            + struct.pack(">II", 5 * PGS_CLOCK_HZ, 0)
            + bytes([seg_type])
            + struct.pack(">H", len(payload))
            + payload
        )

    return seg(SEG_PALETTE_DEF, pds) + seg(SEG_OBJECT_DEF, ods)


class TestDriveAdapters(unittest.TestCase):
    def test_makemkv_and_composite_drive_detectors(self) -> None:
        fake_proc = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='DRV:0,2,999,12,"BD-ROM","DISC_ONE","D:\\"\n',
            stderr="",
        )
        with patch("subprocess.run", return_value=fake_proc):
            det = MakeMkvDriveDetector("makemkvcon64")
            drives = det.detect_loaded_drives()
            self.assertEqual(len(drives), 1)
            self.assertEqual(drives[0].drive_code, "D:")

        empty_det = MagicMock()
        empty_det.detect_loaded_drives.return_value = ()
        non_empty_det = MagicMock()
        non_empty_det.detect_loaded_drives.return_value = drives

        comp = CompositeDriveDetector([empty_det, non_empty_det])
        self.assertEqual(comp.detect_loaded_drives(), drives)
        self.assertEqual(CompositeDriveDetector([empty_det]).detect_loaded_drives(), ())

    def test_windows_cdrom_detector_and_media_probes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            bd_dir = base / "bd"
            (bd_dir / "BDMV" / "STREAM").mkdir(parents=True)
            dvd_dir = base / "dvd"
            (dvd_dir / "VIDEO_TS").mkdir(parents=True)
            cd_dir = base / "cd"
            cd_dir.mkdir()
            (cd_dir / "Track01.cda").write_bytes(b"cda")

            # Verify directory mount fallback probes all media kinds
            self.assertEqual(select_optical_drive((), str(bd_dir)).media_kind, DiscMediaKind.BLURAY)
            self.assertEqual(select_optical_drive((), str(dvd_dir)).media_kind, DiscMediaKind.DVD)
            self.assertEqual(select_optical_drive((), str(cd_dir)).media_kind, DiscMediaKind.AUDIO_CD)

            # Test select_optical_drive errors and matching
            with self.assertRaises(RuntimeError):
                select_optical_drive(())
            drv = OpticalDrive("E:", cd_dir, "CD", "MY_CD", DiscMediaKind.AUDIO_CD)
            self.assertEqual(select_optical_drive((drv,), None), drv)
            self.assertEqual(select_optical_drive((drv,), "e:"), drv)
            with self.assertRaises(ValueError):
                select_optical_drive((drv,), "Z:")

            # Mock kernel32 for WindowsCdromDriveDetector
            fake_kernel32 = MagicMock()
            fake_kernel32.GetDriveTypeW.side_effect = lambda r: 5 if r == "D:\\" else 3
            fake_kernel32.GetVolumeInformationW.return_value = 1

            with (
                patch("riputils.adapters.drives.os.name", "nt"),
                patch("riputils.adapters.drives.ctypes.windll", SimpleNamespace(kernel32=fake_kernel32)),
                patch.object(Path, "exists", return_value=True),
                patch(
                    "riputils.adapters.drives._probe_mount_media_kind",
                    return_value=DiscMediaKind.BLURAY,
                ),
            ):
                found = WindowsCdromDriveDetector().detect_loaded_drives()
                self.assertEqual(len(found), 1)
                self.assertEqual(found[0].drive_code, "D:")

            with patch("riputils.adapters.drives.os.name", "posix"):
                self.assertEqual(WindowsCdromDriveDetector().detect_loaded_drives(), ())


class TestIdentifierAndMetadataAdapters(unittest.TestCase):
    def test_discdb_hash_identifier_errors_and_methods(self) -> None:
        ident = TheDiscDbHashIdentifier()
        self.assertEqual(ident.name, "thediscdb_hash")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drv = OpticalDrive("D:", root, "BD", "EMPTY")
            self.assertFalse(ident.can_identify(drv))
            with self.assertRaises(FileNotFoundError):
                ident.identify(drv)

            stream = root / "BDMV" / "STREAM"
            stream.mkdir(parents=True)
            self.assertTrue(ident.can_identify(drv))
            with self.assertRaises(RuntimeError):
                ident.identify(drv)  # Empty BDMV/STREAM

            (stream / "00001.m2ts").write_bytes(b"1234")
            fp = ident.identify(drv)
            self.assertEqual(fp.media_kind, DiscMediaKind.BLURAY)

    def test_thediscdb_provider_cache_write_hit_and_query(self) -> None:
        gql_response = {
            "data": {
                "mediaItems": {
                    "nodes": [
                        {
                            "title": "The Matrix",
                            "year": 1999,
                            "type": "Movie",
                            "externalids": {"tmdb": "603"},
                            "releases": [
                                {
                                    "title": "4K UHD",
                                    "discs": [
                                        {
                                            "name": "Feature",
                                            "format": "UHD",
                                            "contentHash": "DEADBEEF",
                                            "titles": [
                                                {
                                                    "index": 0,
                                                    "sourceFile": "00800.mpls",
                                                    "duration": "2:16:19",
                                                    "segmentMap": "10,20",
                                                    "tracks": [{"type": "Audio", "languageCode": "eng"}],
                                                    "item": {"title": "The Matrix", "type": "MainMovie"},
                                                }
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    ]
                }
            }
        }

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "_cache"
            provider = TheDiscDbMetadataProvider(cache_dir=cache_dir)
            self.assertEqual(provider.name, "thediscdb")

            bad_fp = DiscFingerprint("other-scheme", "123", DiscMediaKind.AUDIO_CD)
            self.assertIsNone(provider.lookup_by_fingerprint(bad_fp))

            good_fp = DiscFingerprint("thediscdb-content-hash", "deadbeef", DiscMediaKind.BLURAY)
            mock_resp = MagicMock()
            mock_resp.json.return_value = gql_response

            with patch("requests.post", return_value=mock_resp) as post_mock:
                cat1 = provider.lookup_by_fingerprint(good_fp, use_cache=True)
                self.assertIsNotNone(cat1)
                self.assertEqual(post_mock.call_count, 1)
                self.assertTrue((cache_dir / "DEADBEEF.json").is_file())

                # Second lookup hits local cache without HTTP call
                cat2 = provider.lookup_by_fingerprint(good_fp, use_cache=True)
                self.assertIsNotNone(cat2)
                self.assertEqual(post_mock.call_count, 1)

                # Query lookup scoring by SegmentMapKey
                src_disc = SourceDisc(
                    label="MATRIX",
                    drive=OpticalDrive("D:", Path("D:\\"), "BD", "MATRIX"),
                    tracks=(
                        SourceTrack(
                            "00",
                            0,
                            "00800.mpls",
                            8179,
                            30_000_000_000,
                            ("eng",),
                            ".mkv",
                            build_stream_match_keys("00800.mpls", "10,20"),
                        ),
                    ),
                )
                queried = provider.lookup_by_query("Matrix", src_disc)
                self.assertIsNotNone(queried)
                assert queried is not None
                self.assertEqual(queried.work.title, "The Matrix")

    def test_tvmaze_client(self) -> None:
        client = TvMazeClient()
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "name": "Bluey",
            "premiered": "2018-10-01",
            "_embedded": {"episodes": [{"season": 1, "number": 1, "name": "Magic Xylophone"}]},
        }
        with patch("requests.get", return_value=mock_resp):
            season = client.fetch_season("Bluey", 1)
            self.assertEqual(season.show_name, "Bluey")
            self.assertEqual(len(season.episodes), 1)

        mock_resp.json.return_value = ["not", "a", "dict"]
        with patch("requests.get", return_value=mock_resp), self.assertRaises(ValueError):
            client.fetch_season("Bluey", 1)


class TestMakeMkvPlexOcrAndRegistry(unittest.TestCase):
    def test_makemkv_ripper_inspect_single_pass_and_per_title(self) -> None:
        ripper = MakeMkvRipperAdapter("makemkvcon64", per_title_skip_threshold_mb=100.0)
        self.assertEqual(ripper.name, "makemkv")

        drive_with_ref = OpticalDrive("D:", Path("D:\\"), "BD", "DISC", DiscMediaKind.BLURAY, native_ref=0)
        drive_no_ref = OpticalDrive("D:", Path("D:\\"), "BD", "DISC", DiscMediaKind.BLURAY, native_ref=None)
        audio_drive = OpticalDrive("E:", Path("E:\\"), "CD", "AUDIO", DiscMediaKind.AUDIO_CD)
        album_cat = CatalogDisc("CD", "Rel", "CD", None, AlbumWork("Alb", "Art", 2020), ())

        self.assertTrue(ripper.supports_disc(drive_with_ref))
        self.assertFalse(ripper.supports_disc(audio_drive))
        self.assertFalse(ripper.supports_disc(drive_with_ref, album_cat))

        info_proc = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='CINFO:2,0,"DiscLabel"\nTINFO:0,9,0,"0:05:00"\nTINFO:0,27,0,"t00.mkv"\n',
            stderr="",
        )
        list_proc = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='DRV:2,2,999,12,"BD","DISC","D:\\"\n',
            stderr="",
        )
        with patch("subprocess.run", side_effect=[list_proc, info_proc]):
            inspected = ripper.inspect_disc(drive_no_ref, min_duration_sec=45)
            self.assertEqual(inspected.label, "DiscLabel")
            self.assertEqual(len(inspected.tracks), 1)

        # Test empty wanted_tracks
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                list(ripper.extract_tracks(drive_with_ref, (), (), Path(tmp), min_duration_sec=60)),
                [],
            )

        # Test single-pass extraction (cleans unwanted files, yields wanted)
        t0 = SourceTrack(
            "00",
            0,
            "00001.m2ts",
            300,
            50 * 1024**2,
            ("eng",),
            ".mkv",
            (),
            native_handle=MakeMkvTrackHandle(0, "t00.mkv"),
        )
        t1_unwanted = SourceTrack(
            "01",
            1,
            "00002.m2ts",
            300,
            20 * 1024**2,  # 20 MB < 100 MB threshold -> single pass!
            ("eng",),
            ".mkv",
            (),
            native_handle=None,  # Exercises fallback handle creation too
        )

        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp) / "stage_single"

            def fake_single_pass(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                self.assertIn("all", cmd)
                (staging / "t00.mkv").write_bytes(b"wanted")
                (staging / "extra_junk.mkv").write_bytes(b"unwanted")
                return subprocess.CompletedProcess(cmd, 0)

            with patch("subprocess.run", side_effect=fake_single_pass):
                artifacts = list(
                    ripper.extract_tracks(
                        drive_with_ref, [t0], [t0, t1_unwanted], staging, min_duration_sec=60
                    )
                )
                self.assertEqual(len(artifacts), 1)
                self.assertEqual(artifacts[0].staged_path.name, "t00.mkv")
                self.assertFalse((staging / "extra_junk.mkv").exists())

        # Test per-title extraction (when skipped_mb > threshold)
        t2_huge_unwanted = SourceTrack(
            "02", 2, "play_all.mpls", 5000, 500 * 1024**2, ("eng",), ".mkv", ()
        )
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp) / "stage_per_title"

            def fake_per_title(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                self.assertIn("0", cmd)
                (staging / "title_t00.mkv").write_bytes(b"wanted_per_title")
                return subprocess.CompletedProcess(cmd, 0)

            t0_no_handle = SourceTrack("00", 0, "00001.m2ts", 300, 50 * 1024**2, ("eng",), ".mkv", ())
            with patch("subprocess.run", side_effect=fake_per_title):
                artifacts = list(
                    ripper.extract_tracks(
                        drive_with_ref,
                        [t0_no_handle],
                        [t0_no_handle, t2_huge_unwanted],
                        staging,
                        min_duration_sec=60,
                    )
                )
                self.assertEqual(len(artifacts), 1)
                self.assertEqual(artifacts[0].staged_path.name, "title_t00.mkv")

        # Test pre-existing staging recovery + partial truncation cleanup + crash salvage
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp) / "stage_crash_recovery"
            staging.mkdir()
            # Pre-existing intact file for t0 (50 MB) + truncated file for t1 (10 bytes < 85% of 20 MB)
            (staging / "t00.mkv").write_bytes(b"x" * (48 * 1024**2))
            t1_wanted = SourceTrack(
                "01",
                1,
                "00002.m2ts",
                300,
                1000,
                ("eng",),
                ".mkv",
                (),
                native_handle=MakeMkvTrackHandle(1, "t01.mkv"),
            )
            t2_fails = SourceTrack(
                "02",
                2,
                "00003.m2ts",
                300,
                1000,
                ("eng",),
                ".mkv",
                (),
                native_handle=MakeMkvTrackHandle(2, "t02.mkv"),
            )
            (staging / "t01.mkv").write_bytes(b"tiny")  # Truncated remnant -> should be cleaned

            def fake_crashing_single_pass(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                # t01 finishes cleanly (950 bytes >= 85% of 1000), t02 truncates at 50 bytes then crashes
                (staging / "t01.mkv").write_bytes(b"y" * 950)
                (staging / "t02.mkv").write_bytes(b"z" * 50)
                raise subprocess.CalledProcessError(1, cmd)

            salvaged: list[str] = []
            with (
                patch("subprocess.run", side_effect=fake_crashing_single_pass),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                for art in ripper.extract_tracks(
                    drive_with_ref,
                    [t0, t1_wanted, t2_fails],
                    [t0, t1_wanted, t2_fails],
                    staging,
                    min_duration_sec=60,
                ):
                    salvaged.append(art.staged_path.name)

            # Both pre-staged t00.mkv and completed-before-crash t01.mkv were yielded, while truncated t02.mkv was discarded!
            self.assertEqual(salvaged, ["t00.mkv", "t01.mkv"])
            self.assertFalse((staging / "t02.mkv").exists())

    def test_plex_library_movie_extras_and_scanner_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scanner_exe = root / "Plex Media Scanner.exe"
            scanner_exe.write_bytes(b"exe")

            plex = PlexLibraryAdapter(
                tv_root=root / "TV",
                movie_root=root / "Movies",
                music_root=None,
                plex_scanner_exe=str(scanner_exe),
                movie_library_name="Films",
            )
            self.assertEqual(plex.name, "plex")
            self.assertFalse(plex.supports_work(AlbumWork("Alb", "Art", 2020)))
            with self.assertRaises(ValueError):
                plex.resolve_work_directory(AlbumWork("Alb", "Art", 2020))

            movie = MovieWork("Inception", 2010, ExternalIds.from_mapping({"tmdb": "27205"}))
            work_dir = plex.resolve_work_directory(movie)
            self.assertEqual(work_dir, root / "Movies" / "Inception (2010) {tmdb-27205}")

            src = SourceTrack("00", 0, "00800.mpls", 8880, 20_000_000_000, ("eng",), ".mkv", ())
            main_pl = plex.plan_placement(movie, work_dir, MovieItem("Inception"), src)
            self.assertEqual(
                main_pl.destination_path,
                work_dir / "Inception (2010) {tmdb-27205}.mkv",
            )

            extra_pl = plex.plan_placement(
                movie,
                work_dir,
                ExtraItem("Theatrical Trailer", category_hint=ExtraCategory.TRAILERS),
                src,
            )
            self.assertEqual(extra_pl.destination_path, work_dir / "Trailers" / "Theatrical Trailer.mkv")

            other_pl = plex.plan_placement(movie, work_dir, UnclassifiedItem("Promo", "Clip"), src)
            self.assertEqual(other_pl.destination_path, work_dir / "Other" / "Promo.mkv")

            alt_pl = plex.plan_alt_audio_placement(work_dir, "Inception", ("fra", "deu"), "mkv")
            self.assertEqual(alt_pl.destination_path, work_dir / "Other" / "Inception (deu,fra Audio).mkv")

            # Verify semantic sXXeYY detection and 0-byte corrupt file rejection
            show = SeriesWork("Bluey", 2018)
            show_dir = plex.resolve_work_directory(show)
            s03 = show_dir / "Season 03"
            s03.mkdir(parents=True)
            # 0-byte corrupt file is ignored
            (s03 / "Bluey (2018) - s03e27 - Musical Statues.mkv").write_bytes(b"")
            self.assertFalse(
                plex.plan_placement(show, show_dir, EpisodeItem(3, 27, "Musical Statues"), src).exists
            )
            # Alternate non-empty s03e28 filename is detected semantically!
            alt_ep28 = s03 / "Bluey - S03E28.mkv"
            alt_ep28.write_bytes(b"valid_video_bytes")
            ep28_pl = plex.plan_placement(show, show_dir, EpisodeItem(3, 28, "Stories"), src)
            self.assertTrue(ep28_pl.exists)
            self.assertEqual(ep28_pl.resolved_existing_path, alt_ep28)

            # Test dynamic section resolution + --scan invocation
            list_out = subprocess.CompletedProcess([], 0, stdout="  1: TV Shows\n  7: Films\n", stderr="")
            scan_out = subprocess.CompletedProcess([], 0, stdout="", stderr="")
            with patch("subprocess.run", side_effect=[list_out, scan_out]) as run_mock:
                plex.refresh(movie, work_dir)
                self.assertEqual(run_mock.call_count, 2)
                scan_cmd = run_mock.call_args_list[1][0][0]
                self.assertIn("7", scan_cmd)

            # Test explicit section ID (skips --list)
            plex_explicit = PlexLibraryAdapter(
                tv_root=root / "TV",
                movie_root=root / "Movies",
                plex_scanner_exe=str(scanner_exe),
                tv_section_id=4,
            )
            with patch("subprocess.run", return_value=scan_out) as run_mock2:
                plex_explicit.refresh(SeriesWork("Bluey", 2018), root / "TV" / "Bluey")
                self.assertEqual(run_mock2.call_count, 1)

    def test_pgs_winrt_ocr_matcher_and_image_stitching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frame1 = PgsFrame(0, 5, 4, 2, [(255, 255, 255, 255)] * 8)
            frame2 = PgsFrame(1, 8, 6, 3, [(200, 200, 200, 255)] * 18)
            comp_path = stitch_pgs_frames_to_image([frame1, frame2], root / "comp.png")
            self.assertTrue(comp_path.is_file())
            with Image.open(comp_path) as im:
                self.assertEqual(im.mode, "RGB")
                self.assertEqual(im.width, 26)

            # Test extract_intro_pgs_frames writing synthetic .sup
            mkv_file = root / "title_t00.mkv"
            mkv_file.write_bytes(b"fake_mkv")
            sup_bytes = _build_synthetic_sup()

            def fake_ffmpeg(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                sup_out = Path(cmd[-2])
                sup_out.write_bytes(sup_bytes)
                return subprocess.CompletedProcess(cmd, 0)

            with patch("subprocess.run", side_effect=fake_ffmpeg):
                frames = extract_intro_pgs_frames("ffmpeg", mkv_file, root)
                self.assertEqual(len(frames), 1)
                self.assertFalse((root / "title_t00.sup").exists())

            # Test run_winrt_ocr temp script execution & cleanup
            ocr_proc = subprocess.CompletedProcess([], 0, stdout="EPISODE: GRANDAD\n", stderr="")
            with patch("subprocess.run", return_value=ocr_proc):
                self.assertEqual(run_winrt_ocr(comp_path), "EPISODE: GRANDAD")

            # Test PgsWinRtOcrMatcher end-to-end
            fake_transcoder = root / "ffmpeg.exe"
            fake_transcoder.write_bytes(b"exe")
            fake_tvmaze = MagicMock()
            fake_tvmaze.fetch_season.return_value = TvMazeShowSeason(
                show_name="Bluey",
                year=2018,
                season=2,
                episodes=(TvMazeEpisodeInfo(2, 27, "Grandad", "Chilli visits Grandad."),),
            )

            matcher_missing = PgsWinRtOcrMatcher(transcoder_exe=None, tvmaze_client=fake_tvmaze)
            self.assertEqual(matcher_missing.name, "pgs_winrt_ocr")
            with self.assertRaises(FileNotFoundError):
                matcher_missing.propose_renames(root, "Bluey", season=2)

            matcher = PgsWinRtOcrMatcher(transcoder_exe=str(fake_transcoder), tvmaze_client=fake_tvmaze)
            with (
                patch(
                    "riputils.adapters.matchers.pgs_winrt_ocr.extract_intro_pgs_frames",
                    return_value=[frame1],
                ),
                patch(
                    "riputils.adapters.matchers.pgs_winrt_ocr.run_winrt_ocr",
                    return_value="GRANDAD",
                ),
            ):
                proposals = matcher.propose_renames(root, "Bluey", season=2)
                self.assertEqual(len(proposals), 1)
                self.assertEqual(
                    proposals[0].destination_path,
                    root / "Bluey (2018) - s02e27 - Grandad.mkv",
                )

    def test_adapter_registry_error_branches(self) -> None:
        empty_det = MagicMock()
        reg = AdapterRegistry(drive_detector=empty_det)
        drv = OpticalDrive("D:", Path("D:\\"), "BD", "DISC")

        with self.assertRaises(LookupError):
            reg.resolve_identifier(drv, preferred="auto")
        with self.assertRaises(KeyError):
            reg.resolve_identifier(drv, preferred="missing")

        with self.assertRaises(LookupError):
            reg.resolve_metadata_provider(preferred="auto")
        with self.assertRaises(KeyError):
            reg.resolve_metadata_provider(preferred="missing")

        with self.assertRaises(LookupError):
            reg.resolve_ripper(drv, preferred="auto")
        with self.assertRaises(KeyError):
            reg.resolve_ripper(drv, preferred="missing")

        with self.assertRaises(LookupError):
            reg.resolve_library(MovieWork("M", 2020), preferred="auto")
        with self.assertRaises(KeyError):
            reg.resolve_library(MovieWork("M", 2020), preferred="missing")

        with self.assertRaises(KeyError):
            reg.resolve_matcher(preferred="missing")

    def test_makemkv_early_abort_and_per_track_continuation(self) -> None:
        from riputils.adapters.rippers.makemkv import MakeMkvRipperAdapter
        from riputils.parsers.makemkv import MakeMkvTrackHandle
        from riputils.pipeline.events import DiscReadError, NullProgressObserver

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            staging = tmp_path / "staging"
            drv = OpticalDrive("D:", Path("D:\\"), "BD", "DISC", DiscMediaKind.BLURAY, 0)
            t0 = SourceTrack(
                "00", 0, "00001.mpls", 1200, 100, ("eng",), ".mkv", (),
                native_handle=MakeMkvTrackHandle(0, "t00.mkv"),
            )
            t1 = SourceTrack(
                "01", 1, "00002.mpls", 1200, 100, ("eng",), ".mkv", (),
                native_handle=MakeMkvTrackHandle(1, "t01.mkv"),
            )

            adapter = MakeMkvRipperAdapter("makemkvcon64", device_error_threshold=2)
            adapter.set_observer(NullProgressObserver())

            bad_lines = [
                'MSG:2003,0,1,"Error \'Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR\' occurred while reading \'/BDMV/STREAM/00153.m2ts\' at offset \'10\'"\n',
                'MSG:2003,0,1,"Error \'Scsi error - MEDIUM ERROR:L-EC UNCORRECTABLE ERROR\' occurred while reading \'/BDMV/STREAM/00153.m2ts\' at offset \'20\'"\n',
                'MSG:2003,0,1,"Should not reach third line"\n',
            ]
            bad_proc = MagicMock()
            bad_proc.stdout = iter(bad_lines)
            bad_proc.wait.return_value = 0

            good_proc = MagicMock()
            good_proc.stdout = iter(['MSG:5011,0,0,"Operation successfully completed"\n'])
            good_proc.wait.return_value = 0

            def popen_side_effect(cmd: list[str], **_kwargs: object) -> MagicMock:
                # Track 0 fails early; Track 1 succeeds and writes staged file
                if cmd[-2] == "0":
                    return bad_proc
                (staging / "t01.mkv").write_bytes(b"x" * 100)
                return good_proc

            with patch("subprocess.Popen", side_effect=popen_side_effect):
                artifacts: list[object] = []
                with self.assertRaises(DiscReadError) as ctx:
                    for art in adapter.extract_tracks(
                        drv, [t0, t1], [t0, t1], staging, min_duration_sec=60, force_per_track=True
                    ):
                        artifacts.append(art)

                self.assertEqual(len(artifacts), 1)
                bad_proc.kill.assert_called_once()
                self.assertEqual(ctx.exception.failed_track_ids, ("00",))
                self.assertEqual(ctx.exception.failing_streams, ("00153.m2ts",))
                self.assertEqual(ctx.exception.error_count, 2)
                self.assertEqual(ctx.exception.completed_count, 1)


if __name__ == "__main__":
    unittest.main()
