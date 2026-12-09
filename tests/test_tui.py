"""Tests for track deselection, CLI parity flags, and the Textual TUI."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import auto_rip
from riputils.domain.catalog import (
    CatalogDisc,
    CatalogTrack,
    EpisodeItem,
    ExtraItem,
    SeriesWork,
)
from riputils.domain.plan import (
    LibraryPlacement,
    PlannedTrack,
    RipPlan,
    SelectionPolicy,
    TrackDisposition,
)
from riputils.domain.source import DiscFingerprint, DiscMediaKind, OpticalDrive, SourceTrack
from riputils.pipeline.events import DiscReadError, LogMessageEvent
from riputils.pipeline.formatter import format_rip_plan_table
from riputils.pipeline.runner import PreparedSession, RipPipeline
from riputils.tui import AutoRipApp, TuiRunOptions


def _build_sample_session(work_dir: Path, disc_label: str = "SAMPLE_S1_D1") -> PreparedSession:
    src0 = SourceTrack("00", 0, "00001.mpls", 1320, 4 * 1024**3, ("eng",), ".mkv", ())
    src1 = SourceTrack("01", 1, "00002.mpls", 1320, 4 * 1024**3, ("eng",), ".mkv", ())
    src2 = SourceTrack("02", 2, "00003.mpls", 180, 300 * 1024**2, ("eng",), ".mkv", ())

    cat_ep1 = CatalogTrack(0, "00001.mpls", 1320, (), ("eng",), EpisodeItem(1, 1, "Pilot"))
    cat_ep2 = CatalogTrack(1, "00002.mpls", 1320, (), ("eng",), EpisodeItem(1, 2, "Second"))
    cat_extra = CatalogTrack(2, "00003.mpls", 180, (), ("eng",), ExtraItem("Deleted Scenes"))

    catalog = CatalogDisc(
        "Disc 1",
        "Series S1",
        "Blu-ray",
        "HASH1",
        SeriesWork("Sample Show", 2024),
        (cat_ep1, cat_ep2, cat_extra),
    )

    plan = RipPlan(
        disc_label=disc_label,
        catalog=catalog,
        work_directory=work_dir,
        tracks=(
            PlannedTrack(
                src0,
                cat_ep1,
                TrackDisposition.RIP,
                "S01E01",
                LibraryPlacement(work_dir, work_dir / "Season 01" / "S01E01.mkv"),
            ),
            PlannedTrack(
                src1,
                cat_ep2,
                TrackDisposition.RIP,
                "S01E02",
                LibraryPlacement(work_dir, work_dir / "Season 01" / "S01E02.mkv"),
            ),
            PlannedTrack(
                src2,
                cat_extra,
                TrackDisposition.RIP,
                "Extra",
                LibraryPlacement(work_dir, work_dir / "Extras" / "Deleted Scenes.mkv"),
            ),
        ),
    )

    return PreparedSession(
        drive=OpticalDrive("D:", Path("D:/"), "BD-RE", disc_label, DiscMediaKind.BLURAY, 0),
        fingerprint=DiscFingerprint("thediscdb", "HASH1", DiscMediaKind.BLURAY),
        min_duration_sec=60,
        ripper=MagicMock(),
        library=MagicMock(),
        plan=plan,
    )


class TestTrackDeselectionAndCli(unittest.TestCase):
    def test_selection_policy_excludes_tracks_and_formats_user_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session = _build_sample_session(Path(tmp))
            policy = SelectionPolicy().with_excluded_tracks(["01"])
            wanted = session.plan.tracks_to_extract(policy)
            self.assertEqual([t.source.track_id for t in wanted], ["00", "02"])
            table = format_rip_plan_table(session.plan, policy)
            self.assertIn("USER_SKIP", table)

    def test_cli_parses_no_tui_and_exclude_tracks(self) -> None:
        _, cli = auto_rip.parse_cli_args(
            ["--no-tui", "--exclude-track", "1", "--exclude-track", "02,3"]
        )
        self.assertTrue(cli.no_tui)
        self.assertEqual(cli.exclude_tracks, ("01", "02", "03"))


class TestAutoRipTui(unittest.IsolatedAsyncioTestCase):
    async def test_tui_track_toggling_and_quit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            session = _build_sample_session(tmp_path / "lib")
            pipeline = RipPipeline(MagicMock())
            options = TuiRunOptions(
                policy=SelectionPolicy(),
                staging_dir=tmp_path / "staging",
            )
            app = AutoRipApp(pipeline, options, prepared_session=session)

            async def _run() -> None:
                async with app.run_test() as pilot:
                    await pilot.pause()
                    self.assertEqual(app.excluded_track_ids, frozenset())

                    # Toggle first track off with Space
                    await pilot.press("space")
                    self.assertEqual(app.excluded_track_ids, frozenset({"00"}))

                    # Toggle extras off with 'e'
                    await pilot.press("e")
                    self.assertEqual(app.excluded_track_ids, frozenset({"00", "02"}))

                    # Select all with 'a'
                    await pilot.press("a")
                    self.assertEqual(app.excluded_track_ids, frozenset())

                    # Deselect all with 'n'
                    await pilot.press("n")
                    self.assertEqual(app.excluded_track_ids, frozenset({"00", "01", "02"}))

                    # Toggle per-track mode with 'p'
                    self.assertFalse(app.force_per_track)
                    await pilot.press("p")
                    self.assertTrue(app.force_per_track)

                    # Quit cleanly with 'q'
                    await pilot.press("q")
                    self.assertEqual(app.return_code, 0)

            await asyncio.wait_for(_run(), timeout=8.0)

    async def test_tui_eject_and_reset_on_new_disc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            session1 = _build_sample_session(tmp_path / "lib1", disc_label="DISC_ONE")
            session2 = _build_sample_session(tmp_path / "lib2", disc_label="DISC_TWO")
            new_drive = OpticalDrive("D:", Path("D:/"), "BD-RE", "DISC_TWO", DiscMediaKind.BLURAY, 0)

            pipeline = MagicMock(spec=RipPipeline)
            pipeline.execute.return_value = [tmp_path / "lib1" / "Season 01" / "S01E01.mkv"]
            pipeline.eject_drive.return_value = True
            pipeline.detect_loaded_drives.side_effect = [(), (new_drive,)]
            pipeline.prepare.return_value = session2

            options = TuiRunOptions(
                policy=SelectionPolicy(),
                staging_dir=tmp_path / "staging",
                disc_poll_interval_sec=0.05,
            )
            app = AutoRipApp(pipeline, options, prepared_session=session1)

            async def _run() -> None:
                async with app.run_test() as pilot:
                    await pilot.pause()
                    # Exclude one track on disc 1, then start rip
                    await pilot.press("space")
                    self.assertEqual(app.excluded_track_ids, frozenset({"00"}))
                    await pilot.press("r")
                    await pilot.pause(0.1)

                    # Rip finished: eject & wait for new disc via 'e'
                    await pilot.press("e")
                    await pilot.pause(0.25)

                    pipeline.eject_drive.assert_called_once_with(session1.drive)
                    pipeline.prepare.assert_called_once()
                    # Reset should clear previous exclusions for the new disc
                    self.assertEqual(app.excluded_track_ids, frozenset())

                    await pilot.press("q")
                    self.assertEqual(app.return_code, 0)

            await asyncio.wait_for(_run(), timeout=8.0)

    async def test_tui_copy_log_and_disc_read_error_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            session = _build_sample_session(tmp_path / "lib")
            pipeline = MagicMock(spec=RipPipeline)
            pipeline.execute.side_effect = [
                DiscReadError(
                    "Disc read error on 1 track(s) (00153.m2ts); 1 track(s) succeeded.",
                    failed_track_ids=("00",),
                    failing_streams=("00153.m2ts",),
                    error_count=10,
                    completed_count=1,
                ),
                [tmp_path / "lib" / "Season 01" / "S01E02.mkv"],
            ]
            options = TuiRunOptions(
                policy=SelectionPolicy(),
                staging_dir=tmp_path / "staging",
            )
            app = AutoRipApp(pipeline, options, prepared_session=session)
            copied: list[str] = []

            async def _run() -> None:
                with patch.object(app, "copy_to_clipboard", side_effect=copied.append):
                    async with app.run_test() as pilot:
                        await pilot.pause()
                        await pilot.press("r")
                        await pilot.pause(0.1)

                        # Copy log with 'c'
                        app.handle_pipeline_event(LogMessageEvent("Test log line", level="error"))
                        await pilot.press("c")
                        self.assertTrue(copied)
                        self.assertIn("Test log line", copied[-1])

                        # Skip failed track '00' with 's' and finish remaining tracks
                        await pilot.press("s")
                        await pilot.pause(0.1)
                        self.assertIn("00", app.excluded_track_ids)
                        self.assertEqual(pipeline.execute.call_count, 2)

                        await pilot.press("q")
                        self.assertEqual(app.return_code, 0)

            await asyncio.wait_for(_run(), timeout=8.0)

    async def test_tui_allows_opting_into_skipped_track(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            work_dir = tmp_path / "lib"
            src0 = SourceTrack("00", 0, "00001.mpls", 5400, 4 * 1024**3, ("eng",), "mkv", ())
            catalog = CatalogDisc(
                "Disc 1",
                "Movie",
                "Blu-ray",
                "HASH1",
                SeriesWork("Sample", 2024),
                (),
            )
            plan = RipPlan(
                disc_label="SAMPLE_DISC",
                catalog=catalog,
                work_directory=work_dir,
                tracks=(
                    PlannedTrack(
                        src0,
                        None,
                        TrackDisposition.SKIP,
                        "No matched item (menu/bumper)",
                        None,
                    ),
                ),
            )
            session = PreparedSession(
                drive=OpticalDrive("D:", Path("D:/"), "BD-RE", "SAMPLE_DISC", DiscMediaKind.BLURAY, 0),
                fingerprint=DiscFingerprint("thediscdb", "HASH1", DiscMediaKind.BLURAY),
                min_duration_sec=60,
                ripper=MagicMock(),
                library=MagicMock(),
                plan=plan,
            )
            pipeline = MagicMock(spec=RipPipeline)
            pipeline.execute.return_value = [work_dir / "Other" / "00001.mkv"]
            options = TuiRunOptions(
                policy=SelectionPolicy(),
                staging_dir=tmp_path / "staging",
            )
            app = AutoRipApp(pipeline, options, prepared_session=session)

            async def _run() -> None:
                async with app.run_test() as pilot:
                    await pilot.pause()
                    self.assertEqual(app.included_track_ids, frozenset())

                    # Opt in to the SKIP track with Space and start rip with 'r'
                    await pilot.press("space")
                    self.assertEqual(app.included_track_ids, frozenset({"00"}))
                    await pilot.press("r")
                    await pilot.pause(0.1)

                    self.assertEqual(pipeline.execute.call_count, 1)
                    exec_session = pipeline.execute.call_args.args[0]
                    exec_policy = pipeline.execute.call_args.kwargs["policy"]
                    wanted = exec_session.plan.tracks_to_extract(exec_policy)
                    self.assertEqual(len(wanted), 1)
                    self.assertIsNotNone(wanted[0].placement)
                    await pilot.press("q")

            await asyncio.wait_for(_run(), timeout=8.0)
