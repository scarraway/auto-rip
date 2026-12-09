"""Tests for console formatters, planner/runner edge cases, config helpers, and CLI entrypoints."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import auto_rip
import rename_sequential
from riputils.adapters.libraries.plex import PlexLibraryAdapter
from riputils.adapters.registry import AdapterRegistry
from riputils.config import build_default_registry, find_executable, load_config
from riputils.domain.catalog import (
    AlbumWork,
    CatalogDisc,
    CatalogTrack,
    EpisodeItem,
    ExtraCategory,
    ExtraItem,
    MovieItem,
    MovieWork,
    SeriesWork,
    UnclassifiedItem,
)
from riputils.domain.plan import (
    LibraryPlacement,
    PlannedTrack,
    RenameProposal,
    RipPlan,
    SelectionPolicy,
    TrackDisposition,
)
from riputils.domain.source import (
    DiscFingerprint,
    DiscMediaKind,
    OpticalDrive,
    SourceDisc,
    SourceFileKey,
    SourceTrack,
)
from riputils.parsers.discdb import (
    classify_extra_category,
    iter_discdb_graphql_triples,
    parse_cached_discdb_json,
    parse_discdb_triple,
)
from riputils.pipeline.formatter import format_rename_proposals, format_rip_plan_table
from riputils.pipeline.planner import build_rip_plan, compute_min_duration_sec
from riputils.pipeline.runner import PreparedSession, RipPipeline, UnmatchedDiscError


class TestFormattersAndEdgeCases(unittest.TestCase):
    def test_format_rip_plan_table_and_rename_proposals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "Inception (2010)"
            work_dir.mkdir()
            existing_mkv = work_dir / "Inception (2010).mkv"
            existing_mkv.write_bytes(b"already_ripped")

            src0 = SourceTrack("00", 0, "00800.mpls", 8880, 20 * 1024**3, ("eng",), ".mkv", ())
            src1 = SourceTrack("01", 1, "00801.mpls", 8880, 18 * 1024**3, ("fra",), ".mkv", ())
            src2 = SourceTrack("02", 2, "00001.m2ts", 15, 5 * 1024**2, (), ".mkv", ())

            cat_movie = CatalogDisc("Disc 1", "UHD", "UHD", "H1", MovieWork("Inception", 2010), ())
            plan = RipPlan(
                disc_label="INCEPTION",
                catalog=cat_movie,
                work_directory=work_dir,
                tracks=(
                    PlannedTrack(
                        src0,
                        None,
                        TrackDisposition.RIP,
                        "Main Movie",
                        LibraryPlacement(work_dir, existing_mkv),
                    ),
                    PlannedTrack(
                        src1,
                        None,
                        TrackDisposition.ALT_AUDIO,
                        "Non-eng",
                        LibraryPlacement(work_dir, work_dir / "Other" / "Alt.mkv"),
                    ),
                    PlannedTrack(src2, None, TrackDisposition.SKIP, "Menu bumper", None),
                ),
            )

            table_skip_alt = format_rip_plan_table(plan, SelectionPolicy(skip_alt_audio_dupes=True))
            self.assertIn("[Movie]", table_skip_alt)
            self.assertIn("EXISTS", table_skip_alt)
            self.assertIn("[EXISTS]", table_skip_alt)
            self.assertIn("SKIP(LANG)", table_skip_alt)
            self.assertIn("0 track(s) to rip, 1 already in library, 2 skipped.", table_skip_alt)
            self.assertGreater(plan.skipped_mb(SelectionPolicy()), 0.0)

            table_keep_alt = format_rip_plan_table(plan, SelectionPolicy(skip_alt_audio_dupes=False))
            self.assertIn("ALT_AUDIO", table_keep_alt)
            self.assertIn("1 track(s) to rip, 1 already in library, 1 skipped.", table_keep_alt)
            self.assertIn("Missing tracks left to rip:", table_keep_alt)

            # Verify SeriesWork and AlbumWork header formatting
            series_plan = RipPlan("S", CatalogDisc("D", "R", "BD", None, SeriesWork("Bluey", 2018), ()), work_dir, ())
            album_plan = RipPlan("A", CatalogDisc("D", "R", "CD", None, AlbumWork("Discovery", "Daft Punk", 2001), ()), work_dir, ())
            self.assertIn("[Series]", format_rip_plan_table(series_plan, SelectionPolicy()))
            self.assertIn("[Album]", format_rip_plan_table(album_plan, SelectionPolicy()))

            # Rename proposals formatting
            props = (
                RenameProposal(work_dir / "t00.mkv", work_dir / "s01e01.mkv", 0.95, "PILOT"),
                RenameProposal(work_dir / "t01.mkv", None, 0.0, "???"),
            )
            rendered = format_rename_proposals(props, apply=False)
            self.assertIn("[DRY RUN]", rendered)
            self.assertIn("[MATCH 0.95]", rendered)
            self.assertIn("[UNMATCHED]", rendered)

    def test_planner_and_discdb_parser_edge_cases(self) -> None:
        self.assertEqual(
            classify_extra_category("Deleted Scenes Reel", is_series=False, duration_sec=600),
            ExtraCategory.DELETED_SCENES,
        )
        self.assertEqual(
            classify_extra_category("Behind the Scenes", is_series=False, duration_sec=600),
            ExtraCategory.BEHIND_THE_SCENES,
        )
        self.assertEqual(
            classify_extra_category("Official Trailer", is_series=False, duration_sec=120),
            ExtraCategory.TRAILERS,
        )
        self.assertEqual(
            classify_extra_category("Cast Interview", is_series=False, duration_sec=300),
            ExtraCategory.INTERVIEWS,
        )
        self.assertEqual(
            classify_extra_category("Featurette", is_series=False, duration_sec=900),
            ExtraCategory.FEATURETTES,
        )

        self.assertEqual(iter_discdb_graphql_triples({}), [])
        with self.assertRaises(ValueError):
            parse_cached_discdb_json("[]")
        with self.assertRaises(ValueError):
            parse_cached_discdb_json('{"media": {}}')

        cat_misc = parse_discdb_triple(
            {"title": "Film", "year": 2022, "type": "Movie"},
            {"title": "BD"},
            {
                "name": "D1",
                "titles": [
                    {
                        "index": 0,
                        "sourceFile": "00001.m2ts",
                        "duration": "1:40:00",
                        "item": {"title": "Film", "type": "MainMovie"},
                    },
                    {
                        "index": 1,
                        "sourceFile": "00002.m2ts",
                        "duration": "0:03:00",
                        "item": {"title": "Gallery", "type": "CustomType"},
                    },
                ],
            },
        )
        self.assertIsInstance(cat_misc.tracks[0].item, MovieItem)
        self.assertIsInstance(cat_misc.tracks[1].item, UnclassifiedItem)

        # Test compute_min_duration_sec override and empty fallback
        empty_cat = CatalogDisc("D", "R", "BD", None, MovieWork("M", 2020), ())
        self.assertEqual(compute_min_duration_sec(empty_cat, include_extras=True), 120)
        self.assertEqual(
            compute_min_duration_sec(empty_cat, include_extras=True, explicit_override=30),
            30,
        )

        # Test unambiguous SourceFileKey fallback pairing and --no-extras skipping
        with tempfile.TemporaryDirectory() as tmp:
            lib = PlexLibraryAdapter(Path(tmp) / "TV", Path(tmp) / "Movies")
            cat = CatalogDisc(
                "D",
                "R",
                "BD",
                None,
                SeriesWork("Show", 2020),
                (
                    CatalogTrack(0, "00010.m2ts", 1200, (SourceFileKey("00010.m2ts"),), ("eng",), EpisodeItem(1, 1, "Ep1")),
                    CatalogTrack(1, "00011.m2ts", 100, (SourceFileKey("00011.m2ts"),), ("eng",), ExtraItem("Bonus")),
                ),
            )
            drv = OpticalDrive("D:", Path("D:\\"), "BD", "SHOW")
            src = SourceDisc(
                "SHOW",
                drv,
                (
                    SourceTrack("00", 0, "00010.m2ts", 1200, 1000, ("eng",), ".mkv", (SourceFileKey("00010.m2ts"),)),
                    SourceTrack("01", 1, "00011.m2ts", 100, 500, ("eng",), ".mkv", (SourceFileKey("00011.m2ts"),)),
                ),
            )
            plan = build_rip_plan(src, cat, lib, SelectionPolicy(include_extras=False))
            self.assertEqual(plan.tracks[0].disposition, TrackDisposition.RIP)
            self.assertEqual(plan.tracks[1].disposition, TrackDisposition.SKIP)
            self.assertIn("--no-extras", plan.tracks[1].reason)

    def test_runner_query_fallback_skip_existing_and_matcher_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drv = OpticalDrive("D:", root, "BD", "DISC")
            fp = DiscFingerprint("thediscdb-content-hash", "HASH1", DiscMediaKind.BLURAY)

            det = MagicMock()
            det.detect_loaded_drives.return_value = (drv,)
            ident = MagicMock()
            ident.identify.return_value = fp
            meta = MagicMock()
            meta.lookup_by_fingerprint.return_value = None  # Force fallback query!

            work_dir = root / "Movies" / "Film (2020)"
            work_dir.mkdir(parents=True)
            existing_dest = work_dir / "Film (2020).mkv"
            existing_dest.write_bytes(b"existing")

            cat = CatalogDisc("D", "R", "BD", "HASH1", MovieWork("Film", 2020), (
                CatalogTrack(0, "00001.m2ts", 5000, (SourceFileKey("00001.m2ts"),), ("eng",), MovieItem("Film")),
            ))
            meta.lookup_by_query.return_value = cat

            ripper = MagicMock()
            ripper.name = "makemkv"
            ripper.supports_disc.return_value = True
            ripper.inspect_disc.return_value = SourceDisc(
                "DISC",
                drv,
                (SourceTrack("00", 0, "00001.m2ts", 5000, 1000, ("eng",), ".mkv", (SourceFileKey("00001.m2ts"),)),),
            )

            matcher = MagicMock()
            src_mkv = root / "raw.mkv"
            src_mkv.write_bytes(b"mkv")
            dst_mkv = root / "renamed.mkv"
            matcher.propose_renames.return_value = (RenameProposal(src_mkv, dst_mkv, 1.0, "EP"),)

            reg = AdapterRegistry(
                drive_detector=det,
                identifiers={"id": lambda: ident},
                metadata_providers={"meta": lambda: meta},
                rippers={"makemkv": lambda: ripper},
                libraries={"plex": lambda: PlexLibraryAdapter(root / "TV", root / "Movies")},
                matchers={"pgs_winrt_ocr": lambda: matcher},
                default_identifier="id",
                default_metadata="meta",
                default_ripper="makemkv",
                default_library="plex",
                default_matcher="pgs_winrt_ocr",
            )
            pipeline = RipPipeline(reg)

            # Without query -> UnmatchedDiscError
            with self.assertRaises(UnmatchedDiscError):
                pipeline.prepare(policy=SelectionPolicy())

            # With query -> succeeds via lookup_by_query!
            session = pipeline.prepare(policy=SelectionPolicy(), fallback_query="Film")
            # Execute sees existing_dest -> skips existing and returns []
            ingested = pipeline.execute(
                session,
                policy=SelectionPolicy(),
                staging_root=root / "_stage",
            )
            self.assertEqual(ingested, [])

            # Content matcher with apply=True renames file on disk
            proposals = pipeline.run_content_matcher(root, "Show", season=1, apply=True)
            self.assertEqual(len(proposals), 1)
            self.assertTrue(dst_mkv.is_file())

    def test_config_executable_discovery_and_default_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_bin = root / "makemkvcon64.exe"
            fake_bin.write_bytes(b"exe")
            self.assertEqual(
                find_executable(fake_bin, "UNUSED_ENV", (), ()),
                str(fake_bin),
            )
            with patch.dict(os.environ, {"RIPUTILS_TV_ROOT": str(root / "EnvTV")}, clear=False):
                cfg = load_config(root)
                self.assertEqual(cfg.tv_root, root / "EnvTV")
                reg = build_default_registry(cfg)
                self.assertIn("makemkv", reg.rippers)
                self.assertIn("plex", reg.libraries)


class TestCliEntrypoints(unittest.TestCase):
    def test_auto_rip_cli_modes_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            cfg_path.write_text(
                f'[paths]\ntv_root = "{root.as_posix()}/TV"\nmovie_root = "{root.as_posix()}/Movies"\n',
                encoding="utf-8",
            )

            # 1. --ocr-rename missing --show exits with argparse error (code 2)
            with self.assertRaises(SystemExit) as cm:
                auto_rip.main(["--config", str(cfg_path), "--ocr-rename", str(root)])
            self.assertEqual(cm.exception.code, 2)

            # 2. --ocr-rename with --show delegates to run_content_matcher
            with patch.object(RipPipeline, "run_content_matcher", return_value=()) as ocr_mock:
                rc = auto_rip.main(
                    ["--config", str(cfg_path), "--ocr-rename", str(root), "--show", "Bluey", "--yes"]
                )
                self.assertEqual(rc, 0)
                ocr_mock.assert_called_once()

            # Build fake PreparedSession for rip modes
            drv = OpticalDrive("D:", root, "BD", "DISC")
            fp = DiscFingerprint("thediscdb-content-hash", "H", DiscMediaKind.BLURAY)
            cat = CatalogDisc("D", "R", "BD", "H", MovieWork("Film", 2020), ())
            plan = RipPlan("DISC", cat, root / "Movies" / "Film (2020)", ())
            fake_session = PreparedSession(drv, fp, 60, MagicMock(), MagicMock(), plan)

            # 3. --plan prints table and returns 0 without executing
            with (
                patch.object(RipPipeline, "prepare", return_value=fake_session),
                patch.object(RipPipeline, "execute") as exec_mock,
            ):
                rc = auto_rip.main(["--config", str(cfg_path), "--plan", "--no-extras"])
                self.assertEqual(rc, 0)
                exec_mock.assert_not_called()

            # 4. Interactive prompt 'n' aborts cleanly
            with (
                patch.object(RipPipeline, "prepare", return_value=fake_session),
                patch("builtins.input", return_value="n"),
                patch.object(RipPipeline, "execute") as exec_mock,
            ):
                rc = auto_rip.main(["--config", str(cfg_path), "--no-tui"])
                self.assertEqual(rc, 0)
                exec_mock.assert_not_called()

            # 5. --yes executes immediately
            with (
                patch.object(RipPipeline, "prepare", return_value=fake_session),
                patch.object(RipPipeline, "execute", return_value=[]) as exec_mock,
            ):
                rc = auto_rip.main(["--config", str(cfg_path), "--yes", "--no-scan"])
                self.assertEqual(rc, 0)
                exec_mock.assert_called_once()

            # 6. UnmatchedDiscError returns exit code 2; RuntimeError returns exit code 1
            with patch.object(RipPipeline, "prepare", side_effect=UnmatchedDiscError(fp)):
                self.assertEqual(auto_rip.main(["--config", str(cfg_path), "--plan"]), 2)
            with patch.object(RipPipeline, "prepare", side_effect=RuntimeError("No drive")):
                self.assertEqual(auto_rip.main(["--config", str(cfg_path), "--plan"]), 1)

    def test_rename_sequential_cli_dry_run_and_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            # Empty folder
            self.assertEqual(rename_sequential.main([str(folder), "--season", "1"]), 0)

            f1 = folder / "title_t00.mkv"
            f1.write_bytes(b"1")
            # Dry run keeps original file
            self.assertEqual(rename_sequential.main([str(folder), "--season", "1"]), 0)
            self.assertTrue(f1.is_file())

            # --apply renames file
            self.assertEqual(
                rename_sequential.main(
                    [str(folder), "--season", "1", "--show", "Test (2020)", "--apply"]
                ),
                0,
            )
            self.assertFalse(f1.is_file())
            self.assertTrue((folder / "Test (2020) - s01e01.mkv").is_file())


if __name__ == "__main__":
    unittest.main()
