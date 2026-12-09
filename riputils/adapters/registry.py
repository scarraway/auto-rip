"""Extensible AdapterRegistry supporting config defaults and post-metadata ripper/library selection."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from riputils.domain.catalog import CatalogDisc, MediaWork
from riputils.domain.source import DiscFingerprint, OpticalDrive
from riputils.ports.protocols import (
    ContentMatcherPort,
    DiscIdentifierPort,
    DiscRipperPort,
    DriveDetectorPort,
    MediaLibraryPort,
    MetadataProviderPort,
)


@dataclass(slots=True)
class AdapterRegistry:
    """Holds registered adapter implementations and resolves them statically or dynamically."""

    drive_detector: DriveDetectorPort
    identifiers: dict[str, Callable[[], DiscIdentifierPort]] = field(default_factory=dict)
    metadata_providers: dict[str, Callable[[], MetadataProviderPort]] = field(default_factory=dict)
    rippers: dict[str, Callable[[], DiscRipperPort]] = field(default_factory=dict)
    libraries: dict[str, Callable[[], MediaLibraryPort]] = field(default_factory=dict)
    matchers: dict[str, Callable[[], ContentMatcherPort]] = field(default_factory=dict)

    default_identifier: str = "auto"
    default_metadata: str | tuple[str, ...] = "auto"
    default_ripper: str = "auto"
    default_library: str = "plex"
    default_matcher: str = "pgs_winrt_ocr"

    def resolve_identifier(
        self,
        drive: OpticalDrive,
        preferred: str | None = None,
    ) -> DiscIdentifierPort:
        choice = preferred or self.default_identifier
        if choice != "auto":
            if choice not in self.identifiers:
                raise KeyError(f"Unknown disc identifier adapter '{choice}'.")
            return self.identifiers[choice]()

        for factory in self.identifiers.values():
            adapter = factory()
            if adapter.can_identify(drive):
                return adapter
        raise LookupError(f"No registered disc identifier supports drive {drive.drive_code}.")

    @staticmethod
    def _normalize_provider_choices(choice: str | Sequence[str]) -> list[str]:
        if isinstance(choice, str):
            parts = [part.strip() for part in choice.split(",") if part.strip()]
            return parts or ["auto"]
        parts = [str(part).strip() for part in choice if str(part).strip()]
        return parts or ["auto"]

    def resolve_metadata_providers(
        self,
        fingerprint: DiscFingerprint | None = None,
        preferred: str | Sequence[str] | None = None,
        *,
        require_fingerprint_support: bool = False,
    ) -> list[MetadataProviderPort]:
        """Resolve configured metadata providers in priority order."""
        choice = preferred if preferred is not None else self.default_metadata
        names = self._normalize_provider_choices(choice)

        providers: list[MetadataProviderPort] = []
        seen: set[str] = set()
        for name in names:
            if name == "auto":
                for key, factory in self.metadata_providers.items():
                    if key not in seen:
                        seen.add(key)
                        providers.append(factory())
                continue
            if name not in self.metadata_providers:
                raise KeyError(f"Unknown metadata provider adapter '{name}'.")
            if name not in seen:
                seen.add(name)
                providers.append(self.metadata_providers[name]())

        if require_fingerprint_support and fingerprint is not None:
            providers = [p for p in providers if p.supports_fingerprint(fingerprint)]

        return providers

    def resolve_metadata_provider(
        self,
        fingerprint: DiscFingerprint | None = None,
        preferred: str | Sequence[str] | None = None,
    ) -> MetadataProviderPort:
        providers = self.resolve_metadata_providers(
            fingerprint=fingerprint,
            preferred=preferred,
            require_fingerprint_support=fingerprint is not None,
        )
        if not providers:
            raise LookupError("No registered metadata provider matched the disc fingerprint.")
        return providers[0]

    def resolve_ripper(
        self,
        drive: OpticalDrive,
        catalog: CatalogDisc | None = None,
        preferred: str | None = None,
    ) -> DiscRipperPort:
        """Resolve a DiscRipperPort—optionally AFTER `catalog` metadata has been loaded."""
        choice = preferred or self.default_ripper
        if choice != "auto":
            if choice not in self.rippers:
                raise KeyError(f"Unknown disc ripper adapter '{choice}'.")
            ripper = self.rippers[choice]()
            if not ripper.supports_disc(drive, catalog):
                raise RuntimeError(
                    f"Configured ripper '{choice}' does not support disc '{drive.disc_label}'."
                )
            return ripper

        for factory in self.rippers.values():
            ripper = factory()
            if ripper.supports_disc(drive, catalog):
                return ripper
        raise LookupError(f"No registered ripper adapter supports disc '{drive.disc_label}'.")

    def resolve_library(
        self,
        work: MediaWork,
        preferred: str | None = None,
    ) -> MediaLibraryPort:
        choice = preferred or self.default_library
        if choice != "auto":
            if choice not in self.libraries:
                raise KeyError(f"Unknown media library adapter '{choice}'.")
            library = self.libraries[choice]()
            if not library.supports_work(work):
                raise RuntimeError(
                    f"Configured library adapter '{choice}' does not support work {type(work).__name__}."
                )
            return library

        for factory in self.libraries.values():
            library = factory()
            if library.supports_work(work):
                return library
        raise LookupError(f"No registered media library adapter supports {type(work).__name__}.")

    def resolve_matcher(self, preferred: str | None = None) -> ContentMatcherPort:
        choice = preferred or self.default_matcher
        if choice not in self.matchers:
            raise KeyError(f"Unknown content matcher adapter '{choice}'.")
        return self.matchers[choice]()
