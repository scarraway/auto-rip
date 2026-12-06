"""Selection policies, library output placements, and execution plan models."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .catalog import CatalogDisc, CatalogTrack
from .source import SourceTrack


@dataclass(frozen=True, slots=True)
class SelectionPolicy:
    """User preferences governing which matched tracks should be extracted."""

    preferred_language: str = "eng"
    include_extras: bool = True
    skip_alt_audio_dupes: bool = True
    skip_existing: bool = True


class TrackDisposition(StrEnum):
    """High-level planning classification for a source track."""

    RIP = "RIP"
    ALT_AUDIO = "ALT_AUDIO"
    SKIP = "SKIP"


@dataclass(frozen=True, slots=True)
class LibraryPlacement:
    """Target library destination and optional metadata tags produced by a MediaLibraryPort."""

    work_directory: Path
    destination_path: Path
    metadata_tags: tuple[tuple[str, str], ...] = ()

    @property
    def exists(self) -> bool:
        return self.destination_path.exists()

    @property
    def relative_path(self) -> Path:
        try:
            return self.destination_path.relative_to(self.work_directory)
        except ValueError:
            return Path(self.destination_path.name)


@dataclass(frozen=True, slots=True)
class PlannedTrack:
    """Pairing of an input SourceTrack, matched CatalogTrack, and output LibraryPlacement."""

    source: SourceTrack
    catalog_track: CatalogTrack | None
    disposition: TrackDisposition
    reason: str
    placement: LibraryPlacement | None

    def is_skipped_by_policy(self, policy: SelectionPolicy) -> bool:
        if self.disposition == TrackDisposition.SKIP:
            return True
        return self.disposition == TrackDisposition.ALT_AUDIO and policy.skip_alt_audio_dupes

    def should_extract(self, policy: SelectionPolicy) -> bool:
        if self.is_skipped_by_policy(policy):
            return False
        if self.placement is None:
            return False
        return not (policy.skip_existing and self.placement.exists)


@dataclass(frozen=True, slots=True)
class RipPlan:
    """Immutable end-to-end execution plan from physical source tracks to library destinations."""

    disc_label: str
    catalog: CatalogDisc
    work_directory: Path
    tracks: tuple[PlannedTrack, ...]

    def tracks_to_extract(self, policy: SelectionPolicy) -> tuple[PlannedTrack, ...]:
        return tuple(t for t in self.tracks if t.should_extract(policy))

    def skipped_bytes(self, policy: SelectionPolicy) -> int:
        wanted = set(self.tracks_to_extract(policy))
        return sum(t.source.size_bytes for t in self.tracks if t not in wanted)

    def skipped_mb(self, policy: SelectionPolicy) -> float:
        return self.skipped_bytes(policy) / (1024.0 * 1024.0)


@dataclass(frozen=True, slots=True)
class RenameProposal:
    """Proposed file rename from a post-rip content matcher or sequential renamer."""

    source_path: Path
    destination_path: Path | None
    confidence: float = 1.0
    evidence_snippet: str = ""

    @property
    def is_matched(self) -> bool:
        return self.destination_path is not None
