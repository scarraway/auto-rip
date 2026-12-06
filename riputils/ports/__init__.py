"""Adapter protocol interfaces."""
from .protocols import (
    ContentMatcherPort,
    DiscIdentifierPort,
    DiscRipperPort,
    DriveDetectorPort,
    MediaLibraryPort,
    MetadataProviderPort,
)

__all__ = [
    "ContentMatcherPort",
    "DiscIdentifierPort",
    "DiscRipperPort",
    "DriveDetectorPort",
    "MediaLibraryPort",
    "MetadataProviderPort",
]
