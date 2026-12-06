"""End-to-end pipeline coordinator wiring pluggable adapters around the core planner."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from riputils.adapters.drives import select_optical_drive
from riputils.adapters.registry import AdapterRegistry
from riputils.domain.plan import RenameProposal, RipPlan, SelectionPolicy
from riputils.domain.source import DiscFingerprint, OpticalDrive
from riputils.pipeline.formatter import format_rename_proposals
from riputils.pipeline.planner import build_rip_plan, compute_min_duration_sec
from riputils.ports.protocols import DiscRipperPort, MediaLibraryPort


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

    def prepare(
        self,
        *,
        policy: SelectionPolicy,
        requested_drive: str | None = None,
        fallback_query: str | None = None,
        min_duration_override: int | None = None,
        use_cache: bool = True,
    ) -> PreparedSession:
        drives = self._registry.drive_detector.detect_loaded_drives()
        drive = select_optical_drive(drives, requested_drive=requested_drive)
        print(f"Detected disc in {drive.drive_code}: '{drive.disc_label}'")

        identifier = self._registry.resolve_identifier(drive)
        fingerprint = identifier.identify(drive)
        print(f"Disc format: {fingerprint.media_kind} | {fingerprint.scheme}: {fingerprint.value}")

        metadata_provider = self._registry.resolve_metadata_provider(fingerprint)
        catalog = metadata_provider.lookup_by_fingerprint(fingerprint, use_cache=use_cache)

        if catalog is None and fallback_query:
            prelim_ripper = self._registry.resolve_ripper(drive, catalog=None)
            prelim_source = prelim_ripper.inspect_disc(
                drive,
                min_duration_sec=min_duration_override or 60,
            )
            catalog = metadata_provider.lookup_by_query(fallback_query, prelim_source)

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
        print(f"Scanning disc tracks with '{ripper.name}' (--minlength={min_duration}s)...")
        source_disc = ripper.inspect_disc(drive, min_duration_sec=min_duration)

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
    ) -> list[Path]:
        plan = session.plan
        already_present = plan.tracks_already_present(policy)
        wanted_planned = plan.tracks_to_extract(policy)

        if already_present:
            print(
                f"Resume status: {len(already_present)} track(s) already in library; "
                f"{len(wanted_planned)} missing track(s) remaining."
            )

        if not wanted_planned:
            print("Nothing new to rip.")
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
                final_path = session.library.ingest(artifact, placement)
                ingested_paths.append(final_path)

        if trigger_library_scan and ingested_paths:
            session.library.refresh(plan.catalog.work, plan.work_directory)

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
