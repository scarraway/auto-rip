"""Source / physical disc input domain models."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class DiscMediaKind(StrEnum):
    """Physical optical disc media format."""

    BLURAY = "blu-ray"
    DVD = "dvd"
    AUDIO_CD = "audio-cd"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class OpticalDrive:
    """A detected optical drive containing loaded media."""

    drive_code: str
    mount_path: Path
    device_name: str
    disc_label: str
    media_kind: DiscMediaKind = DiscMediaKind.UNKNOWN
    native_ref: object = None


@dataclass(frozen=True, slots=True)
class DiscFingerprint:
    """Content or TOC fingerprint used to look up a physical disc in a metadata provider."""

    scheme: str
    value: str
    media_kind: DiscMediaKind


@dataclass(frozen=True, slots=True)
class SegmentMapKey:
    """Playlist/stream + ordered segment map match key (Blu-ray / DVD)."""

    source_file: str
    segments: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SourceFileKey:
    """Stream filename match key when segment map is absent or ambiguous."""

    source_file: str


@dataclass(frozen=True, slots=True)
class TrackNumberKey:
    """1-based physical track index match key (e.g. Red Book Audio CDs)."""

    track_number: int


type MatchKey = SegmentMapKey | SourceFileKey | TrackNumberKey


@dataclass(frozen=True, slots=True)
class SourceTrack:
    """A ripper-inspected physical track on a source disc."""

    track_id: str
    index: int
    source_name: str
    duration_sec: int
    size_bytes: int
    audio_languages: tuple[str, ...]
    container_ext: str
    match_keys: tuple[MatchKey, ...]
    native_handle: object = None

    @property
    def size_mb(self) -> float:
        return self.size_bytes / (1024.0 * 1024.0)


@dataclass(frozen=True, slots=True)
class SourceDisc:
    """All inspected tracks on a physical optical disc."""

    label: str
    drive: OpticalDrive
    tracks: tuple[SourceTrack, ...]


@dataclass(frozen=True, slots=True)
class ExtractedArtifact:
    """A staged media file produced by a ripper adapter before library ingestion."""

    source_track: SourceTrack
    staged_path: Path
