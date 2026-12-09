from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from riputils.adapters.libraries.plex import PlexLibraryAdapter
from riputils.adapters.metadata.cinemeta import CinemetaMetadataProvider
from riputils.adapters.registry import AdapterRegistry
from riputils.config import load_config
from riputils.domain.catalog import CatalogDisc, CatalogTrack, MovieItem, MovieWork
from riputils.domain.plan import SelectionPolicy
from riputils.domain.source import (
    DiscFingerprint,
    DiscMediaKind,
    OpticalDrive,
    SegmentMapKey,
    SourceDisc,
    SourceTrack,
)
from riputils.pipeline.events import NullProgressObserver
from riputils.pipeline.runner import RipPipeline
from riputils.ports.protocols import MetadataProviderPort


def _make_movie_source_disc() -> SourceDisc:
    drive = OpticalDrive("D:", Path("D:\\"), "BD", "300_RISE_OF_AN_EMPIRE", DiscMediaKind.BLURAY)
    extra_track = SourceTrack(
        track_id="00",
        index=0,
        source_name="00010.mpls",
        duration_sec=900,
        size_bytes=500_000_000,
        audio_languages=("eng",),
        container_ext="mkv",
        match_keys=(SegmentMapKey("00010.mpls", ("00010",)),),
    )
    main_track = SourceTrack(
        track_id="01",
        index=1,
        source_name="00100.mpls",
        duration_sec=6140,
        size_bytes=25_000_000_000,
        audio_languages=("eng", "spa"),
        container_ext="mkv",
        match_keys=(SegmentMapKey("00100.mpls", ("00100",)),),
    )
    return SourceDisc(label="300_RISE_OF_AN_EMPIRE", drive=drive, tracks=(extra_track, main_track))


class CinemetaAndPriorityTests(unittest.TestCase):
    def test_cinemeta_lookup_by_query_matches_runtime_track(self) -> None:
        provider = CinemetaMetadataProvider()
        fp = DiscFingerprint("thediscdb-content-hash", "DEAD", DiscMediaKind.BLURAY)
        self.assertFalse(provider.supports_fingerprint(fp))
        self.assertIsNone(provider.lookup_by_fingerprint(fp))

        search_resp = MagicMock()
        search_resp.json.return_value = {
            "metas": [
                {"id": "tt1253863", "name": "300: Rise of an Empire", "releaseInfo": "2014"},
            ]
        }
        detail_resp = MagicMock()
        detail_resp.json.return_value = {
            "meta": {
                "id": "tt1253863",
                "imdb_id": "tt1253863",
                "name": "300: Rise of an Empire",
                "year": "2014",
                "runtime": "102 min",
            }
        }

        source_disc = _make_movie_source_disc()
        with patch("requests.get", side_effect=[search_resp, detail_resp]) as mock_get:
            catalog = provider.lookup_by_query("300: Rise of an Empire", source_disc)

        self.assertIsNotNone(catalog)
        assert catalog is not None
        self.assertIsInstance(catalog.work, MovieWork)
        self.assertEqual(catalog.work.title, "300: Rise of an Empire")
        self.assertEqual(catalog.work.year, 2014)
        self.assertEqual(catalog.work.external_ids.get("imdb"), "tt1253863")
        self.assertEqual(len(catalog.tracks), 1)
        self.assertEqual(catalog.tracks[0].source_name, "00100.mpls")
        self.assertEqual(catalog.tracks[0].item, MovieItem(title="300: Rise of an Empire"))
        self.assertEqual(mock_get.call_count, 2)

    def test_config_loads_ordered_metadata_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_file = root / "config.toml"
            cfg_file.write_text(
                '[adapters]\nmetadata = ["cinemeta", "thediscdb"]\n',
                encoding="utf-8",
            )
            cfg = load_config(root, config_path=cfg_file)
            self.assertEqual(cfg.adapters.metadata, ("cinemeta", "thediscdb"))

            with patch.dict(os.environ, {"RIPUTILS_METADATA_PROVIDERS": "thediscdb, cinemeta"}):
                cfg_env = load_config(root, config_path=cfg_file)
            self.assertEqual(cfg_env.adapters.metadata, ("thediscdb", "cinemeta"))

    def test_pipeline_checks_metadata_providers_in_priority_order(self) -> None:
        calls: list[str] = []
        source_disc = _make_movie_source_disc()
        drive = source_disc.drive
        fp = DiscFingerprint("thediscdb-content-hash", "29093EBB", DiscMediaKind.BLURAY)

        class FirstMissProvider(MetadataProviderPort):
            @property
            def name(self) -> str:
                return "first"

            def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool:
                return True

            def lookup_by_fingerprint(
                self, fingerprint: DiscFingerprint, *, use_cache: bool = True
            ) -> CatalogDisc | None:
                calls.append("first:fp")
                return None

            def lookup_by_query(self, query: str, source: SourceDisc) -> CatalogDisc | None:
                calls.append("first:query")
                return None

        class SecondHitProvider(MetadataProviderPort):
            @property
            def name(self) -> str:
                return "second"

            def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool:
                return False

            def lookup_by_fingerprint(
                self, fingerprint: DiscFingerprint, *, use_cache: bool = True
            ) -> CatalogDisc | None:
                calls.append("second:fp")
                return None

            def lookup_by_query(self, query: str, source: SourceDisc) -> CatalogDisc | None:
                calls.append("second:query")
                tr = source.tracks[1]
                return CatalogDisc(
                    disc_name="Main",
                    release_title="Second",
                    disc_format="blu-ray",
                    content_hash=None,
                    work=MovieWork(title="300: Rise of an Empire", year=2014),
                    tracks=(
                        CatalogTrack(
                            index=tr.index,
                            source_name=tr.source_name,
                            duration_sec=tr.duration_sec,
                            match_keys=tr.match_keys,
                            audio_languages=tr.audio_languages,
                            item=MovieItem(title="300: Rise of an Empire"),
                        ),
                    ),
                )

        det = MagicMock()
        det.detect_loaded_drives.return_value = [drive]
        ident = MagicMock()
        ident.can_identify.return_value = True
        ident.identify.return_value = fp
        ripper = MagicMock()
        ripper.name = "makemkv"
        ripper.supports_disc.return_value = True
        ripper.inspect_disc.return_value = source_disc

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = AdapterRegistry(
                drive_detector=det,
                identifiers={"id": lambda: ident},
                metadata_providers={
                    "second": SecondHitProvider,
                    "first": FirstMissProvider,
                },
                rippers={"makemkv": lambda: ripper},
                libraries={"plex": lambda: PlexLibraryAdapter(root / "TV", root / "Movies")},
                default_identifier="id",
                default_metadata=("first", "second"),
                default_ripper="makemkv",
                default_library="plex",
            )
            pipeline = RipPipeline(reg)
            session = pipeline.prepare(
                policy=SelectionPolicy(),
                fallback_query="300: Rise of an Empire",
                observer=NullProgressObserver(),
            )

        self.assertEqual(calls, ["first:fp", "first:query", "second:query"])
        self.assertEqual(session.plan.catalog.work.title, "300: Rise of an Empire")
        self.assertEqual(len(session.plan.tracks_to_extract(SelectionPolicy())), 1)

    def test_pipeline_falls_back_when_fingerprint_catalog_has_no_tagged_items(self) -> None:
        calls: list[str] = []
        source_disc = _make_movie_source_disc()
        drive = source_disc.drive
        fp = DiscFingerprint("thediscdb-content-hash", "DAC36E3D", DiscMediaKind.DVD)

        class UntaggedFingerprintProvider(MetadataProviderPort):
            @property
            def name(self) -> str:
                return "thediscdb"

            def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool:
                return True

            def lookup_by_fingerprint(
                self, fingerprint: DiscFingerprint, *, use_cache: bool = True
            ) -> CatalogDisc | None:
                calls.append("thediscdb:fp")
                tr = source_disc.tracks[1]
                return CatalogDisc(
                    disc_name="DVD",
                    release_title="2013 Blu-ray + DVD",
                    disc_format="dvd",
                    content_hash=fp.value,
                    work=MovieWork(title="Iron Man 3", year=2013),
                    tracks=(
                        CatalogTrack(
                            index=tr.index,
                            source_name=tr.source_name,
                            duration_sec=tr.duration_sec,
                            match_keys=tr.match_keys,
                            audio_languages=tr.audio_languages,
                            item=None,
                        ),
                    ),
                )

            def lookup_by_query(self, query: str, source: SourceDisc) -> CatalogDisc | None:
                calls.append("thediscdb:query")
                return None

        class FallbackProvider(MetadataProviderPort):
            @property
            def name(self) -> str:
                return "cinemeta"

            def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool:
                return False

            def lookup_by_fingerprint(
                self, fingerprint: DiscFingerprint, *, use_cache: bool = True
            ) -> CatalogDisc | None:
                return None

            def lookup_by_query(self, query: str, source: SourceDisc) -> CatalogDisc | None:
                calls.append(f"cinemeta:query:{query}")
                tr = source.tracks[1]
                return CatalogDisc(
                    disc_name="Main",
                    release_title="Cinemeta Lookup",
                    disc_format="dvd",
                    content_hash=None,
                    work=MovieWork(title=query, year=2013),
                    tracks=(
                        CatalogTrack(
                            index=tr.index,
                            source_name=tr.source_name,
                            duration_sec=tr.duration_sec,
                            match_keys=tr.match_keys,
                            audio_languages=tr.audio_languages,
                            item=MovieItem(title=query),
                        ),
                    ),
                )

        det = MagicMock()
        det.detect_loaded_drives.return_value = [drive]
        ident = MagicMock()
        ident.can_identify.return_value = True
        ident.identify.return_value = fp
        ripper = MagicMock()
        ripper.name = "makemkv"
        ripper.supports_disc.return_value = True
        ripper.inspect_disc.return_value = source_disc

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = AdapterRegistry(
                drive_detector=det,
                identifiers={"id": lambda: ident},
                metadata_providers={
                    "thediscdb": UntaggedFingerprintProvider,
                    "cinemeta": FallbackProvider,
                },
                rippers={"makemkv": lambda: ripper},
                libraries={"plex": lambda: PlexLibraryAdapter(root / "TV", root / "Movies")},
                default_identifier="id",
                default_metadata=("thediscdb", "cinemeta"),
                default_ripper="makemkv",
                default_library="plex",
            )
            pipeline = RipPipeline(reg)
            session = pipeline.prepare(
                policy=SelectionPolicy(),
                observer=NullProgressObserver(),
            )

        self.assertEqual(calls, ["thediscdb:fp", "cinemeta:query:Iron Man 3"])
        self.assertEqual(session.plan.catalog.work.title, "Iron Man 3")
        self.assertEqual(len(session.plan.tracks_to_extract(SelectionPolicy())), 1)


if __name__ == "__main__":
    unittest.main()
