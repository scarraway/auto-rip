"""Unit and integration tests for Audio CD ripping with MusicBrainz and EAC."""
from __future__ import annotations

import base64
import hashlib
import struct
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from riputils.adapters.drives import CompositeDriveDetector
from riputils.adapters.identifiers.musicbrainz_discid import (
    MUSICBRAINZ_DISCID_SCHEME,
    MusicBrainzDiscIdIdentifier,
)
from riputils.adapters.libraries.plex import PlexLibraryAdapter
from riputils.adapters.metadata.musicbrainz import MusicBrainzMetadataProvider
from riputils.adapters.registry import AdapterRegistry
from riputils.adapters.rippers.eac import EacRipperAdapter, EacRunContext
from riputils.adapters.rippers.makemkv import MakeMkvRipperAdapter
from riputils.config import ConfigOverrides, build_default_registry, load_config
from riputils.domain.catalog import AlbumWork, MusicTrackItem
from riputils.domain.plan import SelectionPolicy
from riputils.domain.source import (
    DiscFingerprint,
    DiscMediaKind,
    OpticalDrive,
    SourceDisc,
    SourceTrack,
    TrackNumberKey,
)
from riputils.parsers.cd_toc import (
    CdToc,
    CdTrackToc,
    compute_musicbrainz_discid,
    msf_to_frames,
    parse_windows_cdrom_toc,
)
from riputils.parsers.eac import parse_eac_log
from riputils.pipeline.events import (
    DiscReadError,
    LogMessageEvent,
    NullProgressObserver,
    PipelineEvent,
    RipProgressEvent,
    TrackStatusEvent,
)
from riputils.pipeline.formatter import format_rip_plan_table
from riputils.pipeline.runner import RipPipeline
from riputils.tui.app import AutoRipApp, TuiRunOptions


def _build_cdrom_toc_bytes(
    track_msfs: list[tuple[int, int, int, int, int]],
    leadout_msf: tuple[int, int, int],
) -> bytes:
    """Build a synthetic Windows CDROM_TOC buffer.

    Each entry in `track_msfs` is `(track_num, adr_control, m, s, f)`.
    """
    entries: list[bytes] = []
    for track_num, adr_ctrl, m, s, f in track_msfs:
        entries.append(struct.pack("BBBBBBBB", 0, adr_ctrl, track_num, 0, 0, m, s, f))
    lm, ls, lf = leadout_msf
    entries.append(struct.pack("BBBBBBBB", 0, 0x10, 0xAA, 0, 0, lm, ls, lf))

    first_track = track_msfs[0][0]
    last_track = track_msfs[-1][0]
    body = b"".join(entries)
    toc_len = 2 + len(body)
    return struct.pack(">HBB", toc_len, first_track, last_track) + body


class _ListObserver:
    def __init__(self) -> None:
        self.events: list[PipelineEvent] = []

    def on_event(self, event: PipelineEvent) -> None:
        self.events.append(event)


class TestDriveAndTocDiscId(unittest.TestCase):
    def test_composite_drive_detector_upgrades_unknown_to_audio_cd(self) -> None:
        makemkv_det = MagicMock()
        makemkv_det.detect_loaded_drives.return_value = [
            OpticalDrive("D:", Path("D:\\"), "BD-ROM", "", DiscMediaKind.UNKNOWN, native_ref=0)
        ]
        win_det = MagicMock()
        win_det.detect_loaded_drives.return_value = [
            OpticalDrive("D:", Path("D:\\"), "CD/DVD/BD-ROM", "Audio CD", DiscMediaKind.AUDIO_CD)
        ]

        comp = CompositeDriveDetector([makemkv_det, win_det])
        drives = comp.detect_loaded_drives()
        self.assertEqual(len(drives), 1)
        self.assertEqual(drives[0].media_kind, DiscMediaKind.AUDIO_CD)
        self.assertEqual(drives[0].disc_label, "Audio CD")
        self.assertEqual(drives[0].native_ref, 0)

    def test_parse_windows_cdrom_toc_and_compute_discid(self) -> None:
        # 2 audio tracks: Track 1 at 00:02:00 (150), Track 2 at 00:32:00 (2400), leadout at 01:02:00 (4650)
        raw = _build_cdrom_toc_bytes(
            [(1, 0x10, 0, 2, 0), (2, 0x10, 0, 32, 0)],
            (1, 2, 0),
        )
        toc = parse_windows_cdrom_toc(raw)
        self.assertEqual(toc.first_track, 1)
        self.assertEqual(toc.last_track, 2)
        self.assertEqual(toc.leadout_offset, 4650)
        self.assertEqual(len(toc.tracks), 2)
        self.assertEqual(toc.tracks[0].offset_frames, 150)
        self.assertEqual(toc.tracks[0].duration_sec, 30)
        self.assertEqual(toc.tracks[1].duration_sec, 30)

        # Independently verify against MusicBrainz DiscID spec
        expected_str = (
            "0102"
            + f"{4650:08X}"
            + f"{150:08X}"
            + f"{2400:08X}"
            + ("00000000" * 97)
        )
        expected_b64 = (
            base64.b64encode(hashlib.sha1(expected_str.encode("ascii")).digest())
            .decode("ascii")
            .replace("+", ".")
            .replace("/", "_")
            .replace("=", "-")
        )
        self.assertEqual(compute_musicbrainz_discid(toc), expected_b64)

    def test_parse_cd_extra_excludes_trailing_data_track(self) -> None:
        # Track 1 audio (00:02:00 = 150), Track 2 data (adr_ctrl=0x14, 04:00:00 = 18000)
        raw = _build_cdrom_toc_bytes(
            [(1, 0x10, 0, 2, 0), (2, 0x14, 4, 0, 0)],
            (5, 0, 0),
        )
        toc = parse_windows_cdrom_toc(raw)
        self.assertEqual(toc.last_track, 1)
        self.assertEqual(toc.leadout_offset, msf_to_frames(4, 0, 0) - 11400)
        self.assertEqual(len(toc.tracks), 1)

    def test_musicbrainz_discid_identifier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cd_dir = Path(tmp)
            (cd_dir / "Track01.cda").write_bytes(b"cda")
            drive = OpticalDrive("E:", cd_dir, "CD", "Audio CD", DiscMediaKind.UNKNOWN)
            toc = CdToc(
                first_track=1,
                last_track=1,
                leadout_offset=7650,
                tracks=(CdTrackToc(1, 150, 100),),
            )
            ident = MusicBrainzDiscIdIdentifier(toc_reader=lambda _d: toc)
            self.assertTrue(ident.can_identify(drive))
            fp = ident.identify(drive)
            self.assertEqual(fp.scheme, MUSICBRAINZ_DISCID_SCHEME)
            self.assertEqual(fp.media_kind, DiscMediaKind.AUDIO_CD)
            self.assertEqual(fp.value, compute_musicbrainz_discid(toc))


class TestMusicBrainzMetadataProvider(unittest.TestCase):
    def _sample_discid_payload(self, discid: str) -> dict[str, Any]:
        return {
            "id": discid,
            "releases": [
                {
                    "id": "rel-mbid-123",
                    "title": "Discovery",
                    "status": "Official",
                    "date": "2001-03-12",
                    "artist-credit": [{"name": "Daft Punk", "joinphrase": ""}],
                    "release-group": {"id": "rg-1", "first-release-date": "2001-03-12"},
                    "media": [
                        {
                            "position": 1,
                            "format": "CD",
                            "discs": [{"id": "other-disc"}],
                            "tracks": [
                                {
                                    "position": 1,
                                    "title": "Wrong Disc Track",
                                    "length": 180000,
                                    "recording": {"id": "rec-0", "title": "Wrong Disc Track"},
                                }
                            ],
                        },
                        {
                            "position": 2,
                            "format": "CD",
                            "discs": [{"id": discid}],
                            "tracks": [
                                {
                                    "position": 1,
                                    "title": "One More Time",
                                    "length": 320000,
                                    "recording": {
                                        "id": "rec-1",
                                        "title": "One More Time",
                                        "isrcs": ["GBDUW0000053"],
                                    },
                                },
                                {
                                    "position": 2,
                                    "title": "Aerodynamic",
                                    "length": 207000,
                                    "recording": {"id": "rec-2", "title": "Aerodynamic"},
                                },
                            ],
                        },
                    ],
                }
            ],
        }

    def test_lookup_by_fingerprint_cache_and_multidisc(self) -> None:
        discid = "testDiscId123._-"
        fp = DiscFingerprint(MUSICBRAINZ_DISCID_SCHEME, discid, DiscMediaKind.AUDIO_CD)
        payload = self._sample_discid_payload(discid)

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "cache"
            provider = MusicBrainzMetadataProvider(cache_dir=cache_dir)
            self.assertTrue(provider.supports_fingerprint(fp))

            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = payload

            with patch("requests.get", return_value=resp) as mock_get:
                cat = provider.lookup_by_fingerprint(fp, use_cache=True)
                mock_get.assert_called_once()
                headers = mock_get.call_args.kwargs["headers"]
                self.assertIn("User-Agent", headers)

            assert cat is not None
            self.assertIsInstance(cat.work, AlbumWork)
            assert isinstance(cat.work, AlbumWork)
            self.assertEqual(cat.work.title, "Discovery")
            self.assertEqual(cat.work.artist, "Daft Punk")
            self.assertEqual(cat.work.year, 2001)
            self.assertEqual(cat.work.external_ids.get("musicbrainz"), "rel-mbid-123")
            self.assertEqual(cat.disc_name, "Disc 2")
            self.assertEqual(len(cat.tracks), 2)
            item0 = cat.tracks[0].item
            assert isinstance(item0, MusicTrackItem)
            self.assertEqual(item0.disc_number, 2)
            self.assertEqual(item0.track_number, 1)
            self.assertEqual(item0.title, "One More Time")
            self.assertEqual(item0.isrc, "GBDUW0000053")

            # Cache hit should not perform HTTP GET
            with patch("requests.get") as mock_get2:
                cached = provider.lookup_by_fingerprint(fp, use_cache=True)
                mock_get2.assert_not_called()
            assert cached is not None
            self.assertEqual(cached.work.title, "Discovery")

    def test_lookup_by_query_matches_track_count_and_durations(self) -> None:
        drive = OpticalDrive("E:", Path("E:\\"), "CD", "Audio CD", DiscMediaKind.AUDIO_CD)
        src_disc = SourceDisc(
            label="Audio CD",
            drive=drive,
            tracks=(
                SourceTrack("01", 1, "Track 01", 320, 1000, (), ".flac", (TrackNumberKey(1),)),
                SourceTrack("02", 2, "Track 02", 207, 1000, (), ".flac", (TrackNumberKey(2),)),
            ),
        )
        search_resp = MagicMock(status_code=200)
        search_resp.json.return_value = {
            "releases": [
                {"id": "rel-wrong", "title": "Wrong", "media": [{"track-count": 10}]},
                {"id": "rel-right", "title": "Discovery", "media": [{"track-count": 2}]},
            ]
        }
        wrong_detail = MagicMock(status_code=200)
        wrong_detail.json.return_value = {
            "id": "rel-wrong",
            "title": "Wrong",
            "artist-credit": [{"name": "Other"}],
            "media": [{"position": 1, "tracks": [{"position": 1, "title": "A", "length": 10000}]}],
        }
        right_detail = MagicMock(status_code=200)
        right_detail.json.return_value = self._sample_discid_payload("x")["releases"][0]

        def _fake_get(url: str, **_kwargs: Any) -> MagicMock:
            if url.endswith("/release"):
                return search_resp
            if url.endswith("/rel-right"):
                return right_detail
            return wrong_detail

        provider = MusicBrainzMetadataProvider()
        with patch("requests.get", side_effect=_fake_get):
            matched = provider.lookup_by_query("Daft Punk Discovery", src_disc)

        assert matched is not None
        self.assertEqual(matched.work.title, "Discovery")
        self.assertEqual(len(matched.tracks), 2)


class TestEacRipperAndLogParser(unittest.TestCase):
    def test_parse_eac_log_success_and_errors(self) -> None:
        ok_log = """
Exact Audio Copy V1.6 from 23. October 2020
Track  1
     Filename C:\\staging\\01.flac
     Peak level 98.5 %
     Accurately ripped (confidence 12)  [12345678]  (AR v2)
     Copy OK

No errors occurred
"""
        parsed_ok = parse_eac_log(ok_log)
        self.assertFalse(parsed_ok.has_errors)
        self.assertTrue(parsed_ok.no_errors_occurred)
        self.assertEqual(len(parsed_ok.tracks), 1)
        self.assertEqual(parsed_ok.tracks[0].accuraterip_status, "accurate")

        err_log = """
Track  1
     Filename C:\\staging\\01.flac
     Suspicious position 0:01:23
     There were errors
"""
        parsed_err = parse_eac_log(err_log)
        self.assertTrue(parsed_err.has_errors)
        self.assertFalse(parsed_err.no_errors_occurred)
        self.assertTrue(parsed_err.tracks[0].has_errors)

    def test_eac_ripper_inspect_salvage_and_error_reporting(self) -> None:
        drive = OpticalDrive("E:", Path("E:\\"), "CD", "Audio CD", DiscMediaKind.AUDIO_CD)
        toc = CdToc(
            first_track=1,
            last_track=2,
            leadout_offset=4650,
            tracks=(
                CdTrackToc(1, 150, 12),   # Short 12s interlude: must NOT be dropped!
                CdTrackToc(2, 1050, 48),
            ),
        )

        def _fake_runner(ctx: EacRunContext) -> None:
            for tr in ctx.wanted_tracks:
                (ctx.staging_dir / f"{tr.index:02d}.flac").write_bytes(b"fLaC" + b"\x00" * 2048)
            (ctx.staging_dir / "Album.log").write_text(
                "Track  2\n     Accurately ripped (confidence 5)\n     Copy OK\nNo errors occurred\n",
                encoding="utf-8",
            )

        ripper = EacRipperAdapter(
            "EAC.exe",
            toc_reader=lambda _d: toc,
            eac_runner=_fake_runner,
        )
        obs = _ListObserver()
        ripper.set_observer(obs)

        self.assertTrue(ripper.supports_disc(drive))
        src_disc = ripper.inspect_disc(drive, min_duration_sec=120)
        self.assertEqual(len(src_disc.tracks), 2)
        self.assertEqual(src_disc.tracks[0].track_id, "01")
        self.assertEqual(src_disc.tracks[0].duration_sec, 12)
        self.assertEqual(src_disc.tracks[0].container_ext, ".flac")

        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp)
            # Pre-stage track 01 as complete FLAC and track 02 as empty/truncated remnant
            (staging / "01.flac").write_bytes(b"fLaC" + b"\x00" * 2048)
            (staging / "02.flac").write_bytes(b"")

            artifacts = list(
                ripper.extract_tracks(
                    drive,
                    src_disc.tracks,
                    src_disc.tracks,
                    staging,
                    min_duration_sec=0,
                )
            )
            self.assertEqual([a.source_track.track_id for a in artifacts], ["01", "02"])
            self.assertTrue(any(isinstance(e, TrackStatusEvent) and e.status == "recovered" for e in obs.events))
            self.assertTrue(any(isinstance(e, RipProgressEvent) for e in obs.events))
            self.assertTrue(
                any(isinstance(e, LogMessageEvent) and "Accurately ripped" in e.message for e in obs.events)
            )

    def test_eac_ripper_raises_disc_read_error_on_log_error(self) -> None:
        drive = OpticalDrive("E:", Path("E:\\"), "CD", "Audio CD", DiscMediaKind.AUDIO_CD)
        toc = CdToc(1, 1, 3000, (CdTrackToc(1, 150, 38),))

        def _err_runner(ctx: EacRunContext) -> None:
            (ctx.staging_dir / "01.flac").write_bytes(b"fLaC" + b"\x00" * 2048)
            (ctx.staging_dir / "Err.log").write_text(
                "Track  1\n     Read error at 0:00:10\nThere were errors\n",
                encoding="utf-8",
            )

        ripper = EacRipperAdapter("EAC.exe", toc_reader=lambda _d: toc, eac_runner=_err_runner)
        src_disc = ripper.inspect_disc(drive)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(DiscReadError) as ctx:
                list(
                    ripper.extract_tracks(
                        drive,
                        src_disc.tracks,
                        src_disc.tracks,
                        Path(tmp),
                        min_duration_sec=0,
                    )
                )
            self.assertEqual(ctx.exception.failed_track_ids, ("01",))


class TestAudioCdEndToEndPipelineAndTui(unittest.TestCase):
    def test_end_to_end_pipeline_prepare_and_execute_audio_cd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            music_root = root / "Music"
            staging_root = root / "staging"
            cache_dir = root / "cache"
            metaflac_exe = root / "metaflac.exe"
            metaflac_exe.write_bytes(b"")

            drive = OpticalDrive("E:", root / "cd_mount", "CD", "Audio CD", DiscMediaKind.AUDIO_CD)
            toc = CdToc(
                first_track=1,
                last_track=2,
                leadout_offset=4650,
                tracks=(CdTrackToc(1, 150, 30), CdTrackToc(2, 2400, 30)),
            )
            ident = MusicBrainzDiscIdIdentifier(toc_reader=lambda _d: toc)
            discid = compute_musicbrainz_discid(toc)

            mb_payload = {
                "id": discid,
                "releases": [
                    {
                        "id": "mb-rel-1",
                        "title": "Random Access Memories",
                        "status": "Official",
                        "date": "2013-05-17",
                        "artist-credit": [{"name": "Daft Punk", "joinphrase": ""}],
                        "media": [
                            {
                                "position": 1,
                                "format": "CD",
                                "discs": [{"id": discid}],
                                "tracks": [
                                    {
                                        "position": 1,
                                        "title": "Give Life Back to Music",
                                        "length": 30000,
                                        "recording": {"id": "r1", "isrcs": ["USQX91300100"]},
                                    },
                                    {
                                        "position": 2,
                                        "title": "The Game of Love",
                                        "length": 30000,
                                        "recording": {"id": "r2"},
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }

            def _eac_runner(ctx: EacRunContext) -> None:
                for tr in ctx.wanted_tracks:
                    (ctx.staging_dir / f"{tr.index:02d}.flac").write_bytes(b"fLaC" + b"\x00" * 2048)
                (ctx.staging_dir / "RAM.log").write_text("No errors occurred\n", encoding="utf-8")

            eac = EacRipperAdapter("EAC.exe", toc_reader=lambda _d: toc, eac_runner=_eac_runner)
            makemkv = MakeMkvRipperAdapter("makemkvcon64")
            plex = PlexLibraryAdapter(
                tv_root=root / "TV",
                movie_root=root / "Movies",
                music_root=music_root,
                metaflac_exe=str(metaflac_exe),
                plex_scanner_exe=None,
            )

            det = MagicMock()
            det.detect_loaded_drives.return_value = [drive]

            registry = AdapterRegistry(
                drive_detector=det,
                identifiers={"musicbrainz_discid": lambda: ident},
                metadata_providers={"musicbrainz": lambda: MusicBrainzMetadataProvider(cache_dir=cache_dir)},
                rippers={"makemkv": lambda: makemkv, "eac": lambda: eac},
                libraries={"plex": lambda: plex},
                default_identifier="auto",
                default_metadata="auto",
                default_ripper="auto",
                default_library="plex",
            )
            pipeline = RipPipeline(registry)
            policy = SelectionPolicy()

            mb_resp = MagicMock(status_code=200)
            mb_resp.json.return_value = mb_payload
            with patch("requests.get", return_value=mb_resp):
                session = pipeline.prepare(policy=policy, observer=NullProgressObserver())

            self.assertEqual(session.ripper.name, "eac")
            self.assertEqual(session.min_duration_sec, 0)
            plan_text = format_rip_plan_table(session.plan, policy)
            self.assertIn("01 - Give Life Back to Music.flac", plan_text)
            self.assertIn("02 - The Game of Love.flac", plan_text)

            with patch("subprocess.run") as mock_sub_run:
                ingested = pipeline.execute(
                    session,
                    policy=policy,
                    staging_root=staging_root,
                    trigger_library_scan=False,
                    keep_eac_log=True,
                    observer=NullProgressObserver(),
                )

            expected_dir = music_root / "Daft Punk" / "Random Access Memories (2013)"
            self.assertEqual(
                ingested,
                [
                    expected_dir / "01 - Give Life Back to Music.flac",
                    expected_dir / "02 - The Game of Love.flac",
                ],
            )
            self.assertTrue((expected_dir / "01 - Give Life Back to Music.flac").is_file())
            self.assertTrue((expected_dir / "02 - The Game of Love.flac").is_file())
            self.assertTrue((expected_dir / "RAM.log").is_file())
            # Verify metaflac was invoked with Vorbis comment tags
            self.assertEqual(mock_sub_run.call_count, 2)
            first_call_cmd = mock_sub_run.call_args_list[0].args[0]
            first_call_input = mock_sub_run.call_args_list[0].kwargs["input"]
            self.assertEqual(first_call_cmd[0], str(metaflac_exe))
            self.assertIn("TITLE=Give Life Back to Music", first_call_input)
            self.assertIn("ALBUMARTIST=Daft Punk", first_call_input)
            self.assertIn("MUSICBRAINZ_ALBUMID=mb-rel-1", first_call_input)

    def test_config_loads_audio_and_eac_options(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            cfg_file = repo / "config.toml"
            eac_exe = repo / "EAC.exe"
            eac_exe.write_bytes(b"")
            cfg_file.write_text(
                f'[tools]\neac = "{eac_exe.as_posix()}"\n'
                '[audio]\naudio_format = "wav"\neac_profile = "Accurate"\nkeep_eac_log = false\n',
                encoding="utf-8",
            )
            cfg = load_config(repo, config_path=cfg_file, overrides=ConfigOverrides())
            self.assertEqual(Path(cfg.eac_exe or ""), eac_exe)
            self.assertEqual(cfg.audio_format, "wav")
            self.assertEqual(cfg.eac_profile, "Accurate")
            self.assertFalse(cfg.keep_eac_log)
            self.assertEqual(cfg.adapters.ripper, "auto")

            reg = build_default_registry(cfg)
            self.assertIn("musicbrainz_discid", reg.identifiers)
            self.assertIn("musicbrainz", reg.metadata_providers)
            self.assertIn("eac", reg.rippers)

    def test_tui_renders_audio_cd_session(self) -> None:
        import asyncio

        from riputils.adapters.libraries.plex import PlexLibraryAdapter as _Plex

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drive = OpticalDrive("E:", root, "CD", "Audio CD", DiscMediaKind.AUDIO_CD)
            toc = CdToc(1, 1, 3000, (CdTrackToc(1, 150, 38),))
            eac = EacRipperAdapter("EAC.exe", toc_reader=lambda _d: toc)
            src = eac.inspect_disc(drive)
            from riputils.domain.catalog import CatalogDisc, CatalogTrack, ExternalIds
            from riputils.pipeline.planner import build_rip_plan
            from riputils.pipeline.runner import PreparedSession

            cat = CatalogDisc(
                disc_name="Disc 1",
                release_title="Test Album",
                disc_format="CD",
                content_hash="abc",
                work=AlbumWork("Test Album", "Test Artist", 2020, ExternalIds()),
                tracks=(
                    CatalogTrack(
                        index=1,
                        source_name="Track 01",
                        duration_sec=38,
                        match_keys=(TrackNumberKey(1),),
                        item=MusicTrackItem(1, 1, "Intro"),
                    ),
                ),
            )
            lib = _Plex(root / "TV", root / "Movies", music_root=root / "Music")
            policy = SelectionPolicy()
            plan = build_rip_plan(src, cat, lib, policy)
            session = PreparedSession(
                drive=drive,
                fingerprint=DiscFingerprint(MUSICBRAINZ_DISCID_SCHEME, "abc", DiscMediaKind.AUDIO_CD),
                min_duration_sec=0,
                ripper=eac,
                library=lib,
                plan=plan,
            )
            reg = AdapterRegistry(drive_detector=MagicMock())
            app = AutoRipApp(
                RipPipeline(reg),
                TuiRunOptions(policy=policy, staging_dir=root / "staging"),
                prepared_session=session,
            )

            async def _check() -> None:
                async with app.run_test() as pilot:
                    await pilot.pause()
                    from textual.widgets import DataTable
                    table = app.query_one("#track-table", DataTable)
                    self.assertEqual(table.row_count, 1)

            asyncio.run(_check())
