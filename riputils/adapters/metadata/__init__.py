"""Metadata provider adapters."""
from .thediscdb import THEDISCDB_GQL_ENDPOINT, TheDiscDbMetadataProvider
from .tvmaze import TvMazeClient

__all__ = ["THEDISCDB_GQL_ENDPOINT", "TheDiscDbMetadataProvider", "TvMazeClient"]
