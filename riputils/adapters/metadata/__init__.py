"""Metadata provider adapters."""
from .cinemeta import CINEMETA_BASE_URL, CinemetaMetadataProvider
from .thediscdb import THEDISCDB_GQL_ENDPOINT, TheDiscDbMetadataProvider
from .tvmaze import TvMazeClient

__all__ = [
    "CINEMETA_BASE_URL",
    "THEDISCDB_GQL_ENDPOINT",
    "CinemetaMetadataProvider",
    "TheDiscDbMetadataProvider",
    "TvMazeClient",
]
