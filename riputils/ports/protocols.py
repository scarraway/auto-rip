"""Pluggable adapter interfaces (Ports) decoupling input tools, metadata, and output libraries."""
from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from riputils.domain.catalog import CatalogDisc, CatalogItem, MediaWork
from riputils.domain.plan import LibraryPlacement, RenameProposal
from riputils.domain.source import (
    DiscFingerprint,
    ExtractedArtifact,
    OpticalDrive,
    SourceDisc,
    SourceTrack,
)


@runtime_checkable
class DriveDetectorPort(Protocol):
    """Discovers optical drives currently holding readable media."""

    def detect_loaded_drives(self) -> Sequence[OpticalDrive]: ...


@runtime_checkable
class DiscIdentifierPort(Protocol):
    """Computes a lookup fingerprint (e.g. BDMV/DVD hash or CD TOC DiscID) from a mounted disc."""

    @property
    def name(self) -> str: ...

    def can_identify(self, drive: OpticalDrive) -> bool: ...

    def identify(self, drive: OpticalDrive) -> DiscFingerprint: ...


@runtime_checkable
class MetadataProviderPort(Protocol):
    """Resolves canonical CatalogDisc metadata from a disc fingerprint or search query."""

    @property
    def name(self) -> str: ...

    def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool: ...

    def lookup_by_fingerprint(
        self,
        fingerprint: DiscFingerprint,
        *,
        use_cache: bool = True,
    ) -> CatalogDisc | None: ...

    def lookup_by_query(
        self,
        query: str,
        source_disc: SourceDisc,
    ) -> CatalogDisc | None: ...


@runtime_checkable
class DiscRipperPort(Protocol):
    """Inspects and extracts tracks from a physical disc (e.g. MakeMKV, Exact Audio Copy)."""

    @property
    def name(self) -> str: ...

    def supports_disc(
        self,
        drive: OpticalDrive,
        catalog: CatalogDisc | None = None,
    ) -> bool: ...

    def inspect_disc(
        self,
        drive: OpticalDrive,
        *,
        min_duration_sec: int = 60,
    ) -> SourceDisc: ...

    def extract_tracks(
        self,
        drive: OpticalDrive,
        wanted_tracks: Sequence[SourceTrack],
        all_tracks: Sequence[SourceTrack],
        staging_dir: Path,
        *,
        min_duration_sec: int,
        force_per_track: bool = False,
    ) -> Iterator[ExtractedArtifact]: ...


@runtime_checkable
class MediaLibraryPort(Protocol):
    """Maps canonical media items to a target library layout and triggers post-ingest indexing."""

    @property
    def name(self) -> str: ...

    def supports_work(self, work: MediaWork) -> bool: ...

    def resolve_work_directory(self, work: MediaWork) -> Path: ...

    def plan_placement(
        self,
        work: MediaWork,
        work_directory: Path,
        item: CatalogItem,
        source: SourceTrack,
    ) -> LibraryPlacement: ...

    def plan_alt_audio_placement(
        self,
        work_directory: Path,
        item_title: str,
        languages: Sequence[str],
        container_ext: str,
    ) -> LibraryPlacement: ...

    def ingest(
        self,
        artifact: ExtractedArtifact,
        placement: LibraryPlacement,
    ) -> Path: ...

    def refresh(
        self,
        work: MediaWork,
        work_directory: Path,
    ) -> None: ...


@runtime_checkable
class ContentMatcherPort(Protocol):
    """Identifies already-ripped media files via content analysis (e.g. PGS OCR, AcoustID)."""

    @property
    def name(self) -> str: ...

    def propose_renames(
        self,
        folder: Path,
        work_query: str,
        *,
        season: int = 1,
    ) -> Sequence[RenameProposal]: ...
