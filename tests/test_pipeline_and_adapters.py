"""Integration tests for config precedence, planner, Plex library adapter, and pluggable EAC/audio pipeline."""
from __future__ import annotations

import hashlib
import struct
import tempfile
import unittest
from collections.abc import Iterator, Sequence
from pathlib import Path

from rename_sequential import build_sequential_renames
from riputils.adapters.identifiers.discdb_hash import compute_thediscdb_content_hash
from riputils.adapters.libraries.plex import PlexLibraryAdapter
from riputils.adapters.registry import AdapterRegistry
from riputils.config import ConfigOverrides, load_config
from riputils.domain.catalog import (
    AlbumWork,
    CatalogDisc,
    CatalogTrack,
    EpisodeItem,
    ExternalIds,
    ExtraCategory,
    ExtraItem,
    MusicTrackItem,
    SeriesWork,
)
from riputils.domain.plan import SelectionPolicy, TrackDisposition
from riputils.domain.source import (
    DiscFingerprint,
    DiscMediaKind,
    ExtractedArtifact,
    OpticalDrive,
    SourceDisc,
    SourceTrack,
    TrackNumberKey,
)
from riputils.parsers.common import build_stream_match_keys
from riputils.pipeline.planner import build_rip_plan
from riputils.pipeline.runner import RipPipeline


class _FakeDriveDetector:
    def __init__(self, drive: OpticalDrive) -> None:
        self._drive = drive

    def detect_loaded_drives(self) -> Sequence[OpticalDrive]:
        return (self._drive,)


class _FakeCdIdentifier:
    @property
    def name(self) -> str:
        return "fake_cd_toc"

    def can_identify(self, drive: OpticalDrive) -> bool:
        return drive.media_kind == DiscMediaKind.AUDIO_CD

    def identify(self, drive: OpticalDrive) -> DiscFingerprint:
        return DiscFingerprint(
            scheme="musicbrainz-discid",
            value="MB_DISCID_001",
            media_kind=DiscMediaKind.AUDIO_CD,
        )


class _FakeMusicBrainzProvider:
    def __init__(self, catalog: CatalogDisc) -> None:
        self._catalog = catalog

    @property
    def name(self) -> str:
        return "fake_musicbrainz"

    def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool:
        return fingerprint.scheme == "musicbrainz-discid"

    def lookup_by_fingerprint(
        self,
        fingerprint: DiscFingerprint,
        *,
        use_cache: bool = True,
    ) -> CatalogDisc | None:
        return self._catalog

    def lookup_by_query(self, query: str, source_disc: SourceDisc) -> CatalogDisc | None:
        return None


class _FakeVideoOnlyRipper:
    @property
    def name(self) -> str:
        return "makemkv"

    def supports_disc(self, drive: OpticalDrive, catalog: CatalogDisc | None = None) -> bool:
        return not (catalog is not None and isinstance(catalog.work, AlbumWork))

    def inspect_disc(self, drive: OpticalDrive, *, min_duration_sec: int = 60) -> SourceDisc:
        raise AssertionError("Video ripper should not be chosen for AlbumWork!")

    def extract_tracks(
        self,
        drive: OpticalDrive,
        wanted_tracks: Sequence[SourceTrack],
        all_tracks: Sequence[SourceTrack],
        staging_dir: Path,
        *,
        min_duration_sec: int,
        force_per_track: bool = False,
    ) -> Iterator[ExtractedArtifact]:
        yield from ()


class _FakeEacAudioRipper:
    """Simulated Exact Audio Copy adapter selected dynamically AFTER AlbumWork metadata loads."""

    @property
    def name(self) -> str:
        return "eac"

    def supports_disc(self, drive: OpticalDrive, catalog: CatalogDisc | None = None) -> bool:
        return catalog is not None and isinstance(catalog.work, AlbumWork)

    def inspect_disc(self, drive: OpticalDrive, *, min_duration_sec: int = 60) -> SourceDisc:
        tracks = (
            SourceTrack(
                track_id="01",
                index=1,
                source_name="Track01.cda",
                duration_sec=215,
                size_bytes=25_000_000,
                audio_languages=("eng",),
                container_ext=".flac",
                match_keys=(TrackNumberKey(1),),
            ),
            SourceTrack(
                track_id="02",
                index=2,
                source_name="Track02.cda",
                duration_sec=198,
                size_bytes=22_000_000,
                audio_languages=("eng",),
                container_ext=".flac",
                match_keys=(TrackNumberKey(2),),
            ),
        )
        return SourceDisc(label="Audio CD", drive=drive, tracks=tracks)

    def extract_tracks(
        self,
        drive: OpticalDrive,
        wanted_tracks: Sequence[SourceTrack],
        all_tracks: Sequence[SourceTrack],
        staging_dir: Path,
        *,
        min_duration_sec: int,
        force_per_track: bool = False,
    ) -> Iterator[ExtractedArtifact]:
        staging_dir.mkdir(parents=True, exist_ok=True)
        for tr in wanted_tracks:
            out = staging_dir / f"track_{tr.track_id}.flac"
            out.write_bytes(b"FLAC_DATA")
            yield ExtractedArtifact(source_track=tr, staged_path=out)


class TestPipelineAndAdapters(unittest.TestCase):
    def test_bluray_and_dvd_content_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stream = root / "BDMV" / "STREAM"
            stream.mkdir(parents=True)
            (stream / "00002.m2ts").write_bytes(b"a" * 10)
            (stream / "00001.m2ts").write_bytes(b"b" * 20)
            (stream / "ignore.txt").write_bytes(b"c" * 99)

            fp = compute_thediscdb_content_hash(root)
            expected = hashlib.md5(struct.pack("<qq", 20, 10)).hexdigest().upper()
            self.assertEqual(fp.media_kind, DiscMediaKind.BLURAY)
            self.assertEqual(fp.value, expected)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vts = root / "VIDEO_TS"
            vts.mkdir()
            (vts / "VTS_01_1.VOB").write_bytes(b"x" * 100)
            (vts / "VIDEO_TS.IFO").write_bytes(b"y" * 50)
            fp = compute_thediscdb_content_hash(root)
            expected = hashlib.md5(struct.pack("<qq", 50, 100)).hexdigest().upper()
            self.assertEqual(fp.media_kind, DiscMediaKind.DVD)
            self.assertEqual(fp.value, expected)

    def test_config_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / "config.toml"
            cfg_file.write_text(
                '[paths]\ntv_root = "/from/toml/tv"\n[adapters]\nripper = "auto"\n',
                encoding="utf-8",
            )
            cfg = load_config(
                root,
                config_path=cfg_file,
                overrides=ConfigOverrides(tv_root=Path("/from/cli/tv")),
            )
            self.assertEqual(cfg.tv_root, Path("/from/cli/tv"))
            self.assertEqual(cfg.adapters.ripper, "auto")

    def test_build_rip_plan_with_plex_library(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tv_root = Path(tmp) / "TV Shows"
            existing_show = tv_root / "Bluey (2018) {tvdb-353546}"
            existing_show.mkdir(parents=True)

            library = PlexLibraryAdapter(
                tv_root=tv_root,
                movie_root=Path(tmp) / "Movies",
            )
            work = SeriesWork("Bluey", 2018, ExternalIds.from_mapping({"tmdb": "82728"}))
            catalog = CatalogDisc(
                disc_name="Season 2",
                release_title="Blu-ray",
                disc_format="Blu-Ray",
                content_hash="HASH",
                work=work,
                tracks=(
                    CatalogTrack(0, "00001.mpls", 30, build_stream_match_keys("00001.mpls", "1"), (), None),
                    CatalogTrack(
                        1,
                        "00029.m2ts",
                        440,
                        build_stream_match_keys("00029.m2ts", "29"),
                        ("eng",),
                        EpisodeItem(2, 27, "Grandad"),
                    ),
                    CatalogTrack(
                        2,
                        "00034.m2ts",
                        431,
                        build_stream_match_keys("00034.m2ts", "34"),
                        ("fra",),
                        EpisodeItem(2, 28, "Grandad - French"),
                    ),
                    CatalogTrack(
                        3,
                        "00038.m2ts",
                        79,
                        build_stream_match_keys("00038.m2ts", "38"),
                        ("eng",),
                        ExtraItem("Mower", 0, 13, ExtraCategory.SHORTS),
                    ),
                    CatalogTrack(
                        4,
                        "00000.mpls",
                        5354,
                        build_stream_match_keys("00000.mpls", "2,3,4"),
                        ("eng",),
                        None,
                        unrippable_reason="Episode range skipped (27-38): Play All",
                    ),
                ),
            )
            drive = OpticalDrive("D:", Path("D:\\"), "BD-ROM", "BLUEY_S2")
            source = SourceDisc(
                label="BLUEY_S2",
                drive=drive,
                tracks=(
                    SourceTrack("00", 0, "00001.mpls", 30, 10_000_000, ("eng",), ".mkv", build_stream_match_keys("00001.mpls", "1")),
                    SourceTrack("01", 1, "00029.m2ts", 440, 1_600_000_000, ("eng",), ".mkv", build_stream_match_keys("00029.m2ts", "29")),
                    SourceTrack("02", 2, "00034.m2ts", 431, 1_500_000_000, ("fra",), ".mkv", build_stream_match_keys("00034.m2ts", "34")),
                    SourceTrack("03", 3, "00038.m2ts", 79, 61_000_000, ("eng",), ".mkv", build_stream_match_keys("00038.m2ts", "38")),
                    SourceTrack("04", 4, "00000.mpls", 5354, 18_000_000_000, ("eng",), ".mkv", build_stream_match_keys("00000.mpls", "2,3,4")),
                ),
            )

            policy = SelectionPolicy()
            plan = build_rip_plan(source, catalog, library, policy)
            self.assertEqual(plan.work_directory, existing_show)
            self.assertEqual(plan.tracks[0].disposition, TrackDisposition.SKIP)
            self.assertEqual(plan.tracks[1].disposition, TrackDisposition.RIP)
            assert plan.tracks[1].placement is not None
            self.assertEqual(
                plan.tracks[1].placement.destination_path,
                existing_show / "Season 02" / "Bluey (2018) - s02e27 - Grandad.mkv",
            )
            self.assertEqual(plan.tracks[2].disposition, TrackDisposition.ALT_AUDIO)
            self.assertFalse(plan.tracks[2].should_extract(policy))
            assert plan.tracks[3].placement is not None
            self.assertEqual(plan.tracks[3].placement.destination_path, existing_show / "Shorts" / "Mower.mkv")
            self.assertEqual(plan.tracks[4].disposition, TrackDisposition.SKIP)
            self.assertIn("range skipped", plan.tracks[4].reason.lower())

    def test_post_metadata_dynamic_ripper_selection_for_music_cd(self) -> None:
        """Verify RipPipeline resolves Exact Audio Copy AFTER MusicBrainz returns an AlbumWork."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            music_root = root / "Music"
            drive = OpticalDrive("E:", root, "CD-ROM", "AUDIO_CD", DiscMediaKind.AUDIO_CD)
            album_catalog = CatalogDisc(
                disc_name="Disc 1",
                release_title="Original Release",
                disc_format="CD",
                content_hash=None,
                work=AlbumWork("Discovery", "Daft Punk", 2001),
                tracks=(
                    CatalogTrack(1, "Track 1", 320, (TrackNumberKey(1),), ("eng",), MusicTrackItem(1, 1, "One More Time")),
                    CatalogTrack(2, "Track 2", 212, (TrackNumberKey(2),), ("eng",), MusicTrackItem(1, 2, "Aerodynamic")),
                ),
            )
            registry = AdapterRegistry(
                drive_detector=_FakeDriveDetector(drive),
                identifiers={"cd_toc": _FakeCdIdentifier},
                metadata_providers={"musicbrainz": lambda: _FakeMusicBrainzProvider(album_catalog)},
                rippers={
                    "makemkv": _FakeVideoOnlyRipper,
                    "eac": _FakeEacAudioRipper,
                },
                libraries={
                    "plex": lambda: PlexLibraryAdapter(
                        tv_root=root / "TV",
                        movie_root=root / "Movies",
                        music_root=music_root,
                    ),
                },
                default_identifier="auto",
                default_metadata="auto",
                default_ripper="auto",
                default_library="plex",
            )

            pipeline = RipPipeline(registry)
            policy = SelectionPolicy()
            session = pipeline.prepare(policy=policy)
            self.assertEqual(session.ripper.name, "eac")

            ingested = pipeline.execute(
                session,
                policy=policy,
                staging_root=root / "_staging",
                trigger_library_scan=False,
            )
            self.assertEqual(
                ingested,
                [
                    music_root / "Daft Punk" / "Discovery (2001)" / "01 - One More Time.flac",
                    music_root / "Daft Punk" / "Discovery (2001)" / "02 - Aerodynamic.flac",
                ],
            )
            self.assertTrue(ingested[0].is_file())

    def test_sequential_renamer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "title_t00.mkv").write_bytes(b"1")
            (folder / "title_t01.mkv").write_bytes(b"2")
            proposals = build_sequential_renames(
                folder,
                pattern=r".+\.mkv$",
                season=3,
                start_episode=5,
                show_prefix="Sample (2020)",
            )
            self.assertEqual(len(proposals), 2)
            self.assertEqual(
                proposals[0].destination_path,
                folder / "Sample (2020) - s03e05.mkv",
            )
            self.assertEqual(
                proposals[1].destination_path,
                folder / "Sample (2020) - s03e06.mkv",
            )


if __name__ == "__main__":
    unittest.main()
