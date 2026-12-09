"""Textual TUI application for interactive disc track review and ripping progress."""
from __future__ import annotations

import contextlib
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import ClassVar

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.widgets import (
    Button,
    ContentSwitcher,
    DataTable,
    Footer,
    Header,
    Input,
    LoadingIndicator,
    ProgressBar,
    RichLog,
    Static,
)

from riputils.domain.catalog import ExtraItem
from riputils.domain.plan import (
    LibraryPlacement,
    PlannedTrack,
    SelectionPolicy,
    TrackDisposition,
)
from riputils.domain.source import OpticalDrive
from riputils.parsers.common import format_duration, format_size_human
from riputils.pipeline.events import (
    DiscReadError,
    LogMessageEvent,
    PipelineEvent,
    RipProgressEvent,
    StageChangedEvent,
    TrackStatusEvent,
)
from riputils.pipeline.formatter import _describe_work
from riputils.pipeline.runner import PreparedSession, RipPipeline, UnmatchedDiscError


@dataclass(frozen=True, slots=True)
class TuiRunOptions:
    """Configuration options passed from CLI/config into the Textual TUI."""

    policy: SelectionPolicy
    staging_dir: Path
    requested_drive: str | None = None
    fallback_query: str | None = None
    min_duration_override: int | None = None
    use_cache: bool = True
    force_per_track: bool = False
    trigger_library_scan: bool = True
    keep_eac_log: bool = True
    per_title_skip_threshold_mb: float = 1500.0
    disc_poll_interval_sec: float = 1.5


class _TuiObserver:
    """Forwards pipeline events from a worker thread onto the Textual event loop."""

    def __init__(self, app: AutoRipApp) -> None:
        self._app = app

    def on_event(self, event: PipelineEvent) -> None:
        self._app.call_from_thread(self._app.handle_pipeline_event, event)


class AutoRipApp(App[int]):
    """Interactive Textual application for reviewing tracks and monitoring disc rips."""

    TITLE = "AutoRip TUI"
    SUB_TITLE = "Disc Ripper & Media Library Organizer"

    CSS = """
    Screen {
        layout: vertical;
    }

    #main-switcher {
        height: 1fr;
        padding: 1 2;
    }

    .view-box {
        height: 1fr;
    }

    #loading-header {
        height: auto;
        margin-bottom: 1;
    }

    #loading-indicator {
        height: 3;
        width: 12;
    }

    #loading-stage {
        padding: 1 1;
        text-style: bold;
    }

    #loading-log, #progress-log {
        height: 1fr;
        border: round $surface-lighten-2;
        padding: 0 1;
    }

    #unmatched-box {
        align: center middle;
        height: 1fr;
    }

    #unmatched-card {
        width: 72;
        height: auto;
        border: round $warning;
        padding: 1 2;
    }

    #unmatched-title {
        text-style: bold;
        color: $warning;
        margin-bottom: 1;
    }

    #query-input {
        margin: 1 0;
    }

    .button-row {
        height: auto;
        margin-top: 1;
    }

    .button-row Button {
        margin-right: 1;
    }

    #disc-summary {
        height: auto;
        border: round $primary;
        padding: 0 1;
        margin-bottom: 1;
    }

    #track-table {
        height: 1fr;
        border: round $surface-lighten-2;
    }

    #selection-summary {
        height: auto;
        padding: 1 1 0 1;
        text-style: bold;
    }

    #review-actions {
        height: auto;
        padding-top: 1;
    }

    #progress-stage {
        text-style: bold;
        margin-bottom: 1;
    }

    .progress-row {
        height: auto;
        margin-bottom: 1;
    }

    .progress-label {
        width: 18;
    }

    #progress-tracks {
        height: 1fr;
        max-height: 14;
        border: round $surface-lighten-2;
        margin-bottom: 1;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "toggle_track", "Toggle Track", show=True),
        Binding("e", "toggle_extras", "Toggle Extras", show=True),
        Binding("a", "select_all", "Select All", show=True),
        Binding("n", "deselect_all", "Deselect All", show=True),
        Binding("p", "toggle_per_track", "Per-Track Mode", show=True),
        Binding("r", "start_rip", "Start Rip", show=True),
        Binding("c", "copy_log", "Copy Log", show=True),
        Binding("y", "retry_clean", "Clean & Retry", show=False),
        Binding("s", "skip_failed", "Skip Failed", show=False),
        Binding("q", "quit_app", "Quit", show=True),
    ]

    def __init__(
        self,
        pipeline: RipPipeline,
        options: TuiRunOptions,
        *,
        prepared_session: PreparedSession | None = None,
    ) -> None:
        super().__init__()
        self._pipeline = pipeline
        self._options = options
        self._session: PreparedSession | None = prepared_session
        self._policy = options.policy
        self._force_per_track = options.force_per_track
        self._excluded_ids: set[str] = set(options.policy.excluded_track_ids)
        self._included_ids: set[str] = set(options.policy.included_track_ids)
        self._opt_in_placements: dict[str, LibraryPlacement] = {}
        self._eligible_ids: list[str] = []
        self._track_order: list[str] = []
        self._ripping_active = False
        self._rip_finished = False
        self._waiting_for_new_disc = False
        self._last_unmatched: UnmatchedDiscError | None = None
        self._last_failed_track_ids: tuple[str, ...] = ()
        self._loading_log_lines: list[str] = []
        self._progress_log_lines: list[str] = []

    def compose(self) -> ComposeResult:
        yield Header()
        with ContentSwitcher(initial="view-loading", id="main-switcher"):
            with Vertical(id="view-loading", classes="view-box"):
                with Horizontal(id="loading-header"):
                    yield LoadingIndicator(id="loading-indicator")
                    yield Static("Initializing...", id="loading-stage")
                yield RichLog(id="loading-log", highlight=True, markup=False, wrap=True)
                with Horizontal(classes="button-row"):
                    yield Button("Copy Log (c)", variant="default", id="btn-copy-loading-log")

            with (
                Vertical(id="view-unmatched", classes="view-box"),
                Vertical(id="unmatched-box"),
                Vertical(id="unmatched-card"),
            ):
                yield Static("Disc Fingerprint Unmatched", id="unmatched-title")
                yield Static("", id="unmatched-detail")
                yield Input(
                    placeholder="Enter fallback title (show, movie, or artist/album)...",
                    id="query-input",
                )
                with Horizontal(classes="button-row"):
                    yield Button("Search", variant="primary", id="btn-query-search")
                    yield Button("Quit", variant="default", id="btn-query-quit")

            with Vertical(id="view-review", classes="view-box"):
                yield Static("", id="disc-summary")
                yield DataTable(id="track-table", cursor_type="row")
                yield Static("", id="selection-summary")
                with Horizontal(id="review-actions", classes="button-row"):
                    yield Button("Start Rip (r)", variant="success", id="btn-start-rip")
                    yield Button("Toggle Extras (e)", variant="default", id="btn-toggle-extras")
                    yield Button("Quit (q)", variant="error", id="btn-review-quit")

            with Vertical(id="view-progress", classes="view-box"):
                yield Static("Preparing extraction...", id="progress-stage")
                with Horizontal(classes="progress-row"):
                    yield Static("Current Task:", classes="progress-label")
                    yield ProgressBar(total=100, show_eta=False, id="bar-current")
                with Horizontal(classes="progress-row"):
                    yield Static("Overall Progress:", classes="progress-label")
                    yield ProgressBar(total=100, show_eta=True, id="bar-total")
                yield DataTable(id="progress-tracks", cursor_type="none")
                yield RichLog(id="progress-log", highlight=True, markup=False, wrap=True)
                yield Static("", id="post-rip-prompt")
                with Horizontal(id="progress-actions", classes="button-row"):
                    yield Button(
                        "Clean & Retry (y)",
                        variant="warning",
                        id="btn-retry-clean",
                        disabled=True,
                    )
                    yield Button(
                        "Skip Failed (s)",
                        variant="default",
                        id="btn-skip-failed",
                        disabled=True,
                    )
                    yield Button(
                        "Eject & Wait for Next Disc (e)",
                        variant="success",
                        id="btn-eject-wait",
                        disabled=True,
                    )
                    yield Button("Copy Log (c)", variant="default", id="btn-copy-progress-log")
                    yield Button("Exit (q)", variant="primary", id="btn-done", disabled=True)
        yield Footer()

    def on_mount(self) -> None:
        if self._session is not None:
            self._populate_review(self._session)
            self._switch_view("view-review")
            return
        self._run_prepare_worker(self._options.fallback_query)

    def _switch_view(self, view_id: str) -> None:
        self.query_one("#main-switcher", ContentSwitcher).current = view_id

    def _active_view(self) -> str:
        return self.query_one("#main-switcher", ContentSwitcher).current or "view-loading"

    @work(thread=True, exclusive=True)
    def _run_prepare_worker(self, fallback_query: str | None) -> None:
        observer = _TuiObserver(self)
        try:
            session = self._pipeline.prepare(
                policy=self._options.policy,
                requested_drive=self._options.requested_drive,
                fallback_query=fallback_query,
                min_duration_override=self._options.min_duration_override,
                use_cache=self._options.use_cache,
                observer=observer,
            )
        except UnmatchedDiscError as exc:
            self.call_from_thread(self._on_unmatched_disc, exc)
            return
        except (RuntimeError, LookupError, ValueError, FileNotFoundError) as exc:
            self.call_from_thread(self._on_prepare_error, str(exc))
            return

        self.call_from_thread(self._on_prepare_success, session)

    def _on_prepare_success(self, session: PreparedSession) -> None:
        self._session = session
        self._populate_review(session)
        self._switch_view("view-review")
        self.query_one("#track-table", DataTable).focus()

    def _on_unmatched_disc(self, exc: UnmatchedDiscError) -> None:
        self._last_unmatched = exc
        detail = self.query_one("#unmatched-detail", Static)
        detail.update(
            f"No exact match found for {exc.fingerprint.scheme}={exc.fingerprint.value}.\n"
            "Enter a title query below to search metadata, or quit."
        )
        self._switch_view("view-unmatched")
        self.query_one("#query-input", Input).focus()

    def copy_to_clipboard(self, text: str) -> None:
        """Copy text via OSC 52 and, on Windows, pipe to `clip.exe` for reliable host clipboard."""
        super().copy_to_clipboard(text)
        if sys.platform == "win32" and text:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(["clip.exe"], input=text, text=True, check=False)

    def _append_log(self, log_id: str, message: str) -> None:
        if log_id == "#loading-log":
            self._loading_log_lines.append(message)
        else:
            self._progress_log_lines.append(message)
        self.query_one(log_id, RichLog).write(message)

    def _clear_log(self, log_id: str) -> None:
        if log_id == "#loading-log":
            self._loading_log_lines.clear()
        else:
            self._progress_log_lines.clear()
        self.query_one(log_id, RichLog).clear()

    def _on_prepare_error(self, message: str) -> None:
        self.query_one("#loading-stage", Static).update(f"Error: {message}")
        self._append_log("#loading-log", f"[ERROR] {message}")
        self.notify(message, severity="error", timeout=8)

    def _effective_policy(self) -> SelectionPolicy:
        return self._policy.with_excluded_tracks(self._excluded_ids).with_included_tracks(
            self._included_ids
        )

    def _resolve_opt_in_placement(self, pt: PlannedTrack) -> LibraryPlacement:
        assert self._session is not None
        if pt.placement is not None:
            return pt.placement
        cached = self._opt_in_placements.get(pt.source.track_id)
        if cached is not None:
            return cached
        plan = self._session.plan
        if pt.catalog_track is not None and pt.catalog_track.item is not None:
            placement = self._session.library.plan_placement(
                plan.catalog.work,
                plan.work_directory,
                pt.catalog_track.item,
                pt.source,
            )
        else:
            stem = Path(pt.source.source_name).stem or f"track_{pt.source.index:02d}"
            ext = pt.source.container_ext.lstrip(".") or "mkv"
            dest = plan.work_directory / "Other" / f"{stem}.{ext}"
            placement = LibraryPlacement(work_directory=plan.work_directory, destination_path=dest)
        self._opt_in_placements[pt.source.track_id] = placement
        return placement

    def _effective_session(self) -> PreparedSession:
        assert self._session is not None
        if not self._opt_in_placements:
            return self._session
        updated_tracks = tuple(
            replace(pt, placement=self._opt_in_placements[pt.source.track_id])
            if pt.placement is None and pt.source.track_id in self._opt_in_placements
            else pt
            for pt in self._session.plan.tracks
        )
        return replace(
            self._session,
            plan=replace(self._session.plan, tracks=updated_tracks),
        )

    def _is_track_eligible(self, pt: PlannedTrack) -> bool:
        if pt.disposition == TrackDisposition.SKIP:
            return False
        if pt.disposition == TrackDisposition.ALT_AUDIO and self._policy.skip_alt_audio_dupes:
            return False
        if pt.placement is None:
            return False
        return not (self._policy.skip_existing and pt.placement.exists)

    def _populate_review(self, session: PreparedSession) -> None:
        plan = session.plan
        cat = plan.catalog
        self.query_one("#disc-summary", Static).update(
            f"Disc: {plan.disc_label}  |  Catalog: {cat.disc_name} ({cat.release_title})\n"
            f"Work: {_describe_work(cat.work)}  |  Dest: {plan.work_directory}"
        )

        table = self.query_one("#track-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Rip", "TID", "Source", "Dur", "Size", "Langs", "Status", "Target / Reason")

        self._eligible_ids = []
        self._track_order = []

        for pt in plan.tracks:
            src = pt.source
            self._track_order.append(src.track_id)
            eligible = self._is_track_eligible(pt)
            if eligible:
                self._eligible_ids.append(src.track_id)

            rip_cell, status_cell = self._track_cells(pt, eligible)
            langs = ",".join(dict.fromkeys(src.audio_languages)) or "?"
            target = str(pt.placement.relative_path) if pt.placement is not None else pt.reason
            if pt.placement is not None and pt.placement.exists:
                target = f"{target} [EXISTS]"

            table.add_row(
                rip_cell,
                f"{src.index:>2}",
                src.source_name,
                format_duration(src.duration_sec),
                format_size_human(src.size_bytes),
                langs,
                status_cell,
                target,
                key=src.track_id,
            )

        self._update_selection_summary()

    def _track_cells(self, pt: PlannedTrack, eligible: bool) -> tuple[str, str]:
        if not eligible:
            if pt.source.track_id in self._included_ids:
                return ("[x]", "USER_INCLUDE")
            if pt.disposition == TrackDisposition.ALT_AUDIO and self._policy.skip_alt_audio_dupes:
                return ("-", "SKIP(LANG)")
            if pt.disposition == TrackDisposition.SKIP:
                return ("-", "SKIP")
            if self._policy.skip_existing and pt.placement is not None and pt.placement.exists:
                return ("-", "EXISTS")
            return ("-", pt.disposition.value)

        if pt.source.track_id in self._excluded_ids:
            return ("[ ]", "USER_SKIP")
        return ("[x]", pt.disposition.value)

    def _refresh_review_rows(self) -> None:
        if self._session is None:
            return
        table = self.query_one("#track-table", DataTable)
        col_keys = list(table.columns.keys())
        rip_col = col_keys[0]
        status_col = col_keys[6]
        target_col = col_keys[7]

        for pt in self._session.plan.tracks:
            tid = pt.source.track_id
            eligible = self._is_track_eligible(pt)
            rip_cell, status_cell = self._track_cells(pt, eligible)
            effective_placement = pt.placement or (
                self._opt_in_placements.get(tid) if tid in self._included_ids else None
            )
            target_cell = (
                str(effective_placement.relative_path)
                if effective_placement is not None
                else pt.reason
            )
            if effective_placement is not None and effective_placement.exists:
                target_cell = f"{target_cell} [EXISTS]"
            table.update_cell(tid, rip_col, rip_cell)
            table.update_cell(tid, status_col, status_cell)
            table.update_cell(tid, target_col, target_cell)

        self._update_selection_summary()

    def _update_selection_summary(self) -> None:
        if self._session is None:
            return
        policy = self._effective_policy()
        plan = self._effective_session().plan
        wanted = plan.tracks_to_extract(policy)
        already_present = plan.tracks_already_present(policy)
        total_bytes = sum(pt.source.size_bytes for pt in wanted)
        skipped_mb = plan.skipped_mb(policy)
        per_track = self._force_per_track or len(already_present) > 0 or (
            skipped_mb > self._options.per_title_skip_threshold_mb and len(wanted) < len(plan.tracks)
        )
        mode_str = "Per-track" if per_track else "Single-pass"
        skipped_count = len(plan.tracks) - len(wanted) - len(already_present)

        self.query_one("#selection-summary", Static).update(
            f"Selected: {len(wanted)} track(s) ({format_size_human(total_bytes)})  |  "
            f"Existing: {len(already_present)}  |  Skipped: {skipped_count}  |  Mode: {mode_str}"
        )

    def action_toggle_track(self) -> None:
        if self._active_view() != "view-review" or self._session is None:
            return
        table = self.query_one("#track-table", DataTable)
        if not self._track_order or table.cursor_row < 0 or table.cursor_row >= len(self._track_order):
            return
        track_id = self._track_order[table.cursor_row]
        if track_id in self._eligible_ids:
            if track_id in self._excluded_ids:
                self._excluded_ids.remove(track_id)
            else:
                self._excluded_ids.add(track_id)
        else:
            if track_id in self._included_ids:
                self._included_ids.remove(track_id)
            else:
                pt = next(
                    (item for item in self._session.plan.tracks if item.source.track_id == track_id),
                    None,
                )
                if pt is not None and pt.placement is None:
                    self._resolve_opt_in_placement(pt)
                self._included_ids.add(track_id)
        self._refresh_review_rows()

    def action_select_all(self) -> None:
        if self._active_view() != "view-review":
            return
        self._excluded_ids.difference_update(self._eligible_ids)
        self._refresh_review_rows()

    def action_deselect_all(self) -> None:
        if self._active_view() != "view-review":
            return
        self._excluded_ids.update(self._eligible_ids)
        self._refresh_review_rows()

    def action_toggle_extras(self) -> None:
        if self._active_view() == "view-progress" and self._rip_finished:
            self.action_eject_and_wait()
            return
        if self._active_view() != "view-review" or self._session is None:
            return
        extra_ids = [
            pt.source.track_id
            for pt in self._session.plan.tracks
            if pt.source.track_id in self._eligible_ids
            and pt.catalog_track is not None
            and isinstance(pt.catalog_track.item, ExtraItem)
        ]
        if not extra_ids:
            self.notify("No rip-eligible extras on this disc.", severity="information")
            return
        all_excluded = all(tid in self._excluded_ids for tid in extra_ids)
        if all_excluded:
            self._excluded_ids.difference_update(extra_ids)
        else:
            self._excluded_ids.update(extra_ids)
        self._refresh_review_rows()

    def action_toggle_per_track(self) -> None:
        if self._active_view() != "view-review":
            return
        self._force_per_track = not self._force_per_track
        self._update_selection_summary()

    def action_start_rip(self) -> None:
        if self._active_view() != "view-review" or self._session is None or self._ripping_active:
            return
        policy = self._effective_policy()
        session = self._effective_session()
        wanted = session.plan.tracks_to_extract(policy)
        if not wanted:
            self.notify("No tracks selected to rip.", severity="warning")
            return
        self._start_rip_execution(session, policy)

    def _start_rip_execution(self, session: PreparedSession, policy: SelectionPolicy) -> None:
        self._ripping_active = True
        self._rip_finished = False
        self._last_failed_track_ids = ()
        wanted = session.plan.tracks_to_extract(policy)

        track_table = self.query_one("#progress-tracks", DataTable)
        track_table.clear(columns=True)
        track_table.add_columns("TID", "Target", "Status")
        for pt in wanted:
            target = str(pt.placement.relative_path) if pt.placement is not None else pt.reason
            track_table.add_row(f"{pt.source.index:>2}", target, "Queued", key=pt.source.track_id)

        self.query_one("#bar-current", ProgressBar).update(progress=0)
        self.query_one("#bar-total", ProgressBar).update(progress=0)
        self.query_one("#post-rip-prompt", Static).update("")
        self.query_one("#btn-retry-clean", Button).disabled = True
        self.query_one("#btn-skip-failed", Button).disabled = True
        self.query_one("#btn-eject-wait", Button).disabled = True
        self.query_one("#btn-done", Button).disabled = True
        self._switch_view("view-progress")
        self._run_execute_worker(session, policy)

    @work(thread=True, exclusive=True)
    def _run_execute_worker(self, session: PreparedSession, policy: SelectionPolicy) -> None:
        observer = _TuiObserver(self)
        try:
            ingested = self._pipeline.execute(
                session,
                policy=policy,
                staging_root=self._options.staging_dir,
                force_per_track=self._force_per_track,
                trigger_library_scan=self._options.trigger_library_scan,
                keep_eac_log=self._options.keep_eac_log,
                observer=observer,
            )
        except DiscReadError as exc:
            self.call_from_thread(self._on_disc_read_error, exc)
            return
        except BaseException as exc:
            self.call_from_thread(self._on_execute_error, str(exc))
            return

        self.call_from_thread(self._on_execute_complete, len(ingested))

    def _on_disc_read_error(self, exc: DiscReadError) -> None:
        self._ripping_active = False
        self._rip_finished = True
        self._last_failed_track_ids = exc.failed_track_ids
        message = str(exc)
        self.query_one("#progress-stage", Static).update(f"Read Error: {message}")
        self._append_log("#progress-log", f"[ERROR] {message}")
        self.query_one("#post-rip-prompt", Static).update(
            "Disc read error. Clean disc & retry [y], skip failed tracks [s], "
            "eject for next disc [e], or exit [q]."
        )
        self.query_one("#btn-retry-clean", Button).disabled = False
        can_skip = False
        if self._session is not None and self._last_failed_track_ids:
            next_policy = self._policy.with_excluded_tracks(
                self._excluded_ids | set(self._last_failed_track_ids)
            )
            can_skip = len(self._session.plan.tracks_to_extract(next_policy)) > 0
        self.query_one("#btn-skip-failed", Button).disabled = not can_skip
        self.query_one("#btn-eject-wait", Button).disabled = False
        self.query_one("#btn-done", Button).disabled = False
        self.notify(message, severity="error", timeout=10)

    def _on_execute_error(self, message: str) -> None:
        self._ripping_active = False
        self._rip_finished = True
        self._last_failed_track_ids = ()
        self.query_one("#progress-stage", Static).update(f"Failed: {message}")
        self._append_log("#progress-log", f"[ERROR] {message}")
        self.query_one("#post-rip-prompt", Static).update(
            "Rip failed. Clean disc & retry [y], eject for another disc [e], or exit [q]?"
        )
        self.query_one("#btn-retry-clean", Button).disabled = False
        self.query_one("#btn-skip-failed", Button).disabled = True
        self.query_one("#btn-eject-wait", Button).disabled = False
        self.query_one("#btn-done", Button).disabled = False
        self.notify(message, severity="error", timeout=10)

    def _on_execute_complete(self, ingested_count: int) -> None:
        self._ripping_active = False
        self._rip_finished = True
        self._last_failed_track_ids = ()
        self.query_one("#bar-current", ProgressBar).update(progress=100)
        self.query_one("#bar-total", ProgressBar).update(progress=100)
        self.query_one("#progress-stage", Static).update(
            f"All done! {ingested_count} track(s) ingested."
        )
        self.query_one("#post-rip-prompt", Static).update(
            "Eject disc and wait for a new disc? Press [e] to eject & wait, or [q] to exit."
        )
        self.query_one("#btn-retry-clean", Button).disabled = True
        self.query_one("#btn-skip-failed", Button).disabled = True
        self.query_one("#btn-eject-wait", Button).disabled = False
        self.query_one("#btn-done", Button).disabled = False
        self.query_one("#btn-eject-wait", Button).focus()

    def handle_pipeline_event(self, event: PipelineEvent) -> None:
        """Update the active view from a structured PipelineEvent."""
        view = self._active_view()
        if isinstance(event, StageChangedEvent):
            if view == "view-loading":
                self.query_one("#loading-stage", Static).update(event.message)
                self._append_log("#loading-log", event.message)
            elif view == "view-progress":
                self.query_one("#progress-stage", Static).update(event.message)
                self._append_log("#progress-log", event.message)
        elif isinstance(event, LogMessageEvent):
            log_id = "#loading-log" if view == "view-loading" else "#progress-log"
            prefix = f"[{event.level.upper()}] " if event.level in ("warning", "error") else ""
            self._append_log(log_id, f"{prefix}{event.message}")
        elif isinstance(event, RipProgressEvent):
            self.query_one("#bar-current", ProgressBar).update(progress=event.current_pct)
            self.query_one("#bar-total", ProgressBar).update(progress=event.total_pct)
            if event.subtask_name or event.task_name:
                label = event.subtask_name or event.task_name
                self.query_one("#progress-stage", Static).update(label)
        elif isinstance(event, TrackStatusEvent) and view == "view-progress":
            track_table = self.query_one("#progress-tracks", DataTable)
            col_keys = list(track_table.columns.keys())
            if len(col_keys) >= 3:
                with contextlib.suppress(Exception):
                    track_table.update_cell(event.track_id, col_keys[2], event.status.capitalize())

    def action_copy_log(self) -> None:
        selected = self.screen.get_selected_text()
        if selected:
            self.copy_to_clipboard(selected)
            self.notify("Copied selection to clipboard.", severity="information")
            return
        lines = (
            self._loading_log_lines
            if self._active_view() == "view-loading"
            else self._progress_log_lines
        )
        if not lines:
            self.notify("No log output to copy.", severity="warning")
            return
        self.copy_to_clipboard("\n".join(lines))
        self.notify("Copied log to clipboard.", severity="information")

    def action_retry_clean(self) -> None:
        if self._ripping_active or not self._rip_finished or self._session is None:
            return
        self._last_failed_track_ids = ()
        self.action_eject_and_wait()

    def action_skip_failed(self) -> None:
        if (
            self._ripping_active
            or not self._rip_finished
            or self._session is None
            or not self._last_failed_track_ids
        ):
            return
        self._excluded_ids.update(self._last_failed_track_ids)
        self._force_per_track = True
        policy = self._effective_policy()
        wanted = self._session.plan.tracks_to_extract(policy)
        if not wanted:
            self.notify("No remaining tracks to rip.", severity="warning")
            return
        self._start_rip_execution(self._session, policy)

    def action_eject_and_wait(self) -> None:
        if self._ripping_active or not self._rip_finished or self._session is None:
            return
        drive = self._session.drive
        self._waiting_for_new_disc = True
        self._rip_finished = False
        self._clear_log("#loading-log")
        self.query_one("#loading-stage", Static).update(f"Ejecting {drive.drive_code}...")
        self._switch_view("view-loading")
        self._eject_and_wait_worker(drive)

    @work(thread=True, exclusive=True)
    def _eject_and_wait_worker(self, previous_drive: OpticalDrive) -> None:
        ejected = self._pipeline.eject_drive(previous_drive)
        status_msg = (
            f"Ejected {previous_drive.drive_code}. Insert a new disc (or press q to quit)..."
            if ejected
            else f"Please remove disc from {previous_drive.drive_code} and insert a new disc..."
        )
        self.call_from_thread(self._update_waiting_status, status_msg)

        saw_empty = False
        prev_code = previous_drive.drive_code.upper()
        prev_label = previous_drive.disc_label
        poll_interval = max(0.05, self._options.disc_poll_interval_sec)

        while self._waiting_for_new_disc:
            drives = self._pipeline.detect_loaded_drives()
            matching_prev = [d for d in drives if d.drive_code.upper() == prev_code]
            if not drives or not matching_prev:
                saw_empty = True
            else:
                current = matching_prev[0]
                if saw_empty or current.disc_label != prev_label:
                    self.call_from_thread(self._on_new_disc_detected, current)
                    return
            if saw_empty and drives:
                self.call_from_thread(self._on_new_disc_detected, drives[0])
                return
            time.sleep(poll_interval)

    def _update_waiting_status(self, message: str) -> None:
        self.query_one("#loading-stage", Static).update(message)
        self._append_log("#loading-log", message)

    def _on_new_disc_detected(self, new_drive: OpticalDrive) -> None:
        self._waiting_for_new_disc = False
        self._session = None
        self._rip_finished = False
        self._last_failed_track_ids = ()
        self._excluded_ids = set(self._options.policy.excluded_track_ids)
        self._included_ids = set(self._options.policy.included_track_ids)
        self._opt_in_placements.clear()
        self._force_per_track = self._options.force_per_track
        self._clear_log("#progress-log")
        self.query_one("#loading-stage", Static).update(
            f"New disc detected in {new_drive.drive_code}: '{new_drive.disc_label}'. Scanning..."
        )
        self._run_prepare_worker(None)

    def action_quit_app(self) -> None:
        if self._ripping_active:
            self.notify("Rip is currently in progress.", severity="warning")
            return
        self._waiting_for_new_disc = False
        self.exit(0)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        btn_id = event.button.id
        if btn_id == "btn-start-rip":
            self.action_start_rip()
        elif btn_id == "btn-toggle-extras":
            self.action_toggle_extras()
        elif btn_id == "btn-retry-clean":
            self.action_retry_clean()
        elif btn_id == "btn-skip-failed":
            self.action_skip_failed()
        elif btn_id in ("btn-copy-loading-log", "btn-copy-progress-log"):
            self.action_copy_log()
        elif btn_id == "btn-eject-wait":
            self.action_eject_and_wait()
        elif btn_id in ("btn-review-quit", "btn-query-quit", "btn-done"):
            self.action_quit_app()
        elif btn_id == "btn-query-search":
            self._submit_fallback_query()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "query-input":
            self._submit_fallback_query()

    def _submit_fallback_query(self) -> None:
        query = self.query_one("#query-input", Input).value.strip()
        if not query:
            self.notify("Please enter a title to search.", severity="warning")
            return
        self._switch_view("view-loading")
        self.query_one("#loading-stage", Static).update(f"Searching metadata for '{query}'...")
        self._run_prepare_worker(query)

    @property
    def excluded_track_ids(self) -> frozenset[str]:
        """Expose currently excluded track IDs (useful for diagnostics & tests)."""
        return frozenset(self._excluded_ids)

    @property
    def included_track_ids(self) -> frozenset[str]:
        """Expose currently opted-in track IDs (useful for diagnostics & tests)."""
        return frozenset(self._included_ids)

    @property
    def force_per_track(self) -> bool:
        """Expose current per-track extraction flag."""
        return self._force_per_track
