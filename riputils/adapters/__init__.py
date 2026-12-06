"""Subpackage initializers for pluggable adapters."""
from .drives import (
    CompositeDriveDetector,
    MakeMkvDriveDetector,
    WindowsCdromDriveDetector,
    select_optical_drive,
)
from .registry import AdapterRegistry

__all__ = [
    "AdapterRegistry",
    "CompositeDriveDetector",
    "MakeMkvDriveDetector",
    "WindowsCdromDriveDetector",
    "select_optical_drive",
]
