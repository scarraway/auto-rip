"""End-to-end pipeline coordinator wiring pluggable adapters around the core planner."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from riputils.adapters.drives import eject_optical_drive, select_optical_drive
from riputils.adapters.registry import AdapterRegistry
from riputils.domain.catalog import CatalogDisc
from riputils.domain.plan import RenameProposal, RipPlan, SelectionPolicy
from riputils.domain.source import DiscFingerprint, OpticalDrive
from riputils.pipeline.events import (
    ConsoleProgressObserver,
    LogMessageEvent,
    PipelineStage,
    ProgressObserver,
    StageChangedEvent,
    TrackStatusEvent,
)
from riputils.pipeline.formatter import format_rename_proposals
from riputils.pipeline.planner import build_rip_plan, compute_min_duration_sec
from riputils.ports.protocols import DiscRipperPort, MediaLibraryPort


@runtime_checkable
class _SupportsProgressObserver(Protocol):
    def set_observer(self, observer: ProgressObserver | None) -> None: ...


class UnmatchedDiscError(LookupError):
    """Raised when no catalog entry matches the physical disc fingerprint or query."""

    def __init__(self, fingerprint: DiscFingerprint) -> None:
        self.fingerprint = fingerprint
        super().__init__(
            f"No exact match found for {fingerprint.scheme}={fingerprint.value}."
        )


@dataclass(frozen=True, slots=True)
class PreparedSession:
    """Resolved adapters, physical drive, scan duration, and RipPlan ready for execution."""

    drive: OpticalDrive
    fingerprint: DiscFingerprint
    min_duration_sec: int
    ripper: DiscRipperPort
    library: MediaLibraryPort
    plan: RipPlan


class RipPipeline:
    """Orchestrates drive discovery -> metadata lookup -> post-metadata adapter resolution -> rip."""

    def __init__(self, registry: AdapterRegistry) -> None:
        self._registry = registry

    def detect_loaded_drives(self) -> Sequence[OpticalDrive]:
        """Discover optical drives currently holding readable media."""
        return self._registry.drive_detector.detect_loaded_drives()

    def eject_drive(self, drive: OpticalDrive) -> bool:
        """Eject the optical drive tray for the given drive."""
        return eject_optical_drive(drive)

    def prepare(
        self,
        *,
        policy: SelectionPolicy,
        requested_drive: str | None = None,
        fallback_query: str | None = None,
        min_duration_override: int | None = None,
        use_cache: bool = True,
        observer: ProgressObserver | None = None,
    ) -> PreparedSession:
        obs = observer or ConsoleProgressObserver()
        obs.on_event(StageChangedEvent(PipelineStage.DETECTING_DRIVE, "Detecting optical drives..."))
        drives = self._registry.drive_detector.detect_loaded_drives()
        drive = select_optical_drive(drives, requested_drive=requested_drive)
        obs.on_event(
            LogMessageEvent(f"Detected disc in {drive.drive_code}: '{drive.disc_label}'")
        )

        obs.on_event(
            StageChangedEvent(PipelineStage.IDENTIFYING_DISC, "Computing disc fingerprint...")
        )
        identifier = self._registry.resolve_identifier(drive)
        fingerprint = identifier.identify(drive)
        obs.on_event(
            LogMessageEvent(
                f"Disc format: {fingerprint.media_kind} | {fingerprint.scheme}: {fingerprint.value}"
            )
        )

        obs.on_event(
            StageChangedEvent(PipelineStage.FETCHING_METADATA, "Querying disc metadata...")
        )
        providers = self._registry.resolve_metadata_providers()
        if not providers:
            raise LookupError("No registered metadata provider matched the disc fingerprint.")

        catalog: CatalogDisc | None = None
        effective_query = fallback_query
        incomplete_providers: set[str] = set()
        for provider in providers:
            if not provider.supports_fingerprint(fingerprint):
                continue
            obs.on_event(
                LogMessageEvent(f"Checking metadata provider '{provider.name}' by fingerprint...")
            )
            candidate = provider.lookup_by_fingerprint(fingerprint, use_cache=use_cache)
            if candidate is None:
                continue
            if any(tr.item is not None for tr in candidate.tracks):
                catalog = candidate
                obs.on_event(
                    LogMessageEvent(f"Matched disc metadata via '{provider.name}'.")
                )
                break
            incomplete_providers.add(provider.name)
            if not effective_query and candidate.work.title.strip():
                effective_query = candidate.work.title.strip()
            obs.on_event(
                LogMessageEvent(
                    f"Metadata from '{provider.name}' for '{candidate.work.title}' "
                    "has no tagged items; checking remaining providers..."
                )
            )

        if catalog is None and effective_query:
            prelim_ripper = self._registry.resolve_ripper(drive, catalog=None)
            prelim_source = prelim_ripper.inspect_disc(
                drive,
                min_duration_sec=min_duration_override or 60,
            )
            for provider in providers:
                if provider.name in incomplete_providers:
                    continue
                obs.on_event(
                    LogMessageEvent(
                        f"Searching metadata provider '{provider.name}' for '{effective_query}'..."
                    )
                )
                candidate = provider.lookup_by_query(effective_query, prelim_source)
                if candidate is not None and any(tr.item is not None for tr in candidate.tracks):
                    catalog = candidate
                    obs.on_event(
                        LogMessageEvent(f"Matched disc metadata via '{provider.name}'.")
                    )
                    break

        if catalog is None:
            raise UnmatchedDiscError(fingerprint)

        # Resolve the concrete ripper and target library AFTER disc metadata is loaded.
        ripper = self._registry.resolve_ripper(drive, catalog=catalog)
        library = self._registry.resolve_library(catalog.work)

        min_duration = compute_min_duration_sec(
            catalog,
            include_extras=policy.include_extras,
            explicit_override=min_duration_override,
        )
        obs.on_event(
            StageChangedEvent(
                PipelineStage.SCANNING_TRACKS,
                f"Scanning disc tracks with '{ripper.name}' (--minlength={min_duration}s)...",
            )
        )
        source_disc = ripper.inspect_disc(drive, min_duration_sec=min_duration)

        obs.on_event(StageChangedEvent(PipelineStage.PLANNING, "Building rip plan..."))
        plan = build_rip_plan(source_disc, catalog, library, policy)
        return PreparedSession(
            drive=drive,
            fingerprint=fingerprint,
            min_duration_sec=min_duration,
            ripper=ripper,
            library=library,
            plan=plan,
        )

    def execute(
        self,
        session: PreparedSession,
        *,
        policy: SelectionPolicy,
        staging_root: Path,
        force_per_track: bool = False,
        trigger_library_scan: bool = True,
        observer: ProgressObserver | None = None,
    ) -> list[Path]:
        obs = observer or ConsoleProgressObserver()
        plan = session.plan
        already_present = plan.tracks_already_present(policy)
        wanted_planned = plan.tracks_to_extract(policy)

        if already_present:
            obs.on_event(
                LogMessageEvent(
                    f"Resume status: {len(already_present)} track(s) already in library; "
                    f"{len(wanted_planned)} missing track(s) remaining."
                )
            )

        if not wanted_planned:
            obs.on_event(LogMessageEvent("Nothing new to rip."))
            obs.on_event(StageChangedEvent(PipelineStage.COMPLETE, "Nothing new to rip."))
            return []

        wanted_sources = [pt.source for pt in wanted_planned]
        all_sources = [pt.source for pt in plan.tracks]
        placement_by_id = {
            pt.source.track_id: pt.placement
            for pt in wanted_planned
            if pt.placement is not None
        }

        # Automatically switch to per-track extraction when resuming a partially-ripped disc.
        effective_per_track = force_per_track or len(already_present) > 0

        staging_dir = staging_root / session.fingerprint.value
        ingested_paths: list[Path] = []
        obs.on_event(
            StageChangedEvent(
                PipelineStage.RIPPING,
                f"Extracting {len(wanted_planned)} track(s)...",
            )
        )
        obs_ripper: _SupportsProgressObserver | None = (
            session.ripper
            if isinstance(session.ripper, _SupportsProgressObserver) and observer is not None
            else None
        )
        if obs_ripper is not None:
            obs_ripper.set_observer(observer)
        try:
            for artifact in session.ripper.extract_tracks(
                session.drive,
                wanted_sources,
                all_sources,
                staging_dir,
                min_duration_sec=session.min_duration_sec,
                force_per_track=effective_per_track,
            ):
                placement = placement_by_id.get(artifact.source_track.track_id)
                if placement is not None:
                    obs.on_event(
                        StageChangedEvent(
                            PipelineStage.INGESTING,
                            f"Ingesting {artifact.staged_path.name}...",
                        )
                    )
                    obs.on_event(
                        TrackStatusEvent(
                            artifact.source_track.track_id,
                            "ingesting",
                            str(placement.relative_path),
                        )
                    )
                    final_path = session.library.ingest(artifact, placement)
                    ingested_paths.append(final_path)
                    obs.on_event(
                        TrackStatusEvent(
                            artifact.source_track.track_id,
                            "done",
                            str(placement.relative_path),
                        )
                    )
        finally:
            if obs_ripper is not None:
                obs_ripper.set_observer(None)
            if trigger_library_scan and ingested_paths:
                obs.on_event(
                    StageChangedEvent(PipelineStage.SCANNING_LIBRARY, "Triggering library scan...")
                )
                session.library.refresh(plan.catalog.work, plan.work_directory)

        obs.on_event(
            StageChangedEvent(
                PipelineStage.COMPLETE,
                f"Completed: {len(ingested_paths)} track(s) ingested.",
            )
        )
        return ingested_paths

    def run_content_matcher(
        self,
        folder: Path,
        work_query: str,
        *,
        season: int = 1,
        apply: bool = False,
        matcher_name: str | None = None,
    ) -> tuple[RenameProposal, ...]:
        matcher = self._registry.resolve_matcher(preferred=matcher_name)
        proposals = tuple(matcher.propose_renames(folder, work_query, season=season))
        if not proposals:
            print(f"No matching media files found in {folder}")
            return ()

        print(format_rename_proposals(proposals, apply=apply))
        if apply:
            for prop in proposals:
                if prop.destination_path is not None:
                    prop.source_path.rename(prop.destination_path)
        return proposals
