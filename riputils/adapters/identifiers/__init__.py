"""Disc identifier adapters."""
from .discdb_hash import THEDISCDB_HASH_SCHEME, TheDiscDbHashIdentifier, compute_thediscdb_content_hash

__all__ = ["THEDISCDB_HASH_SCHEME", "TheDiscDbHashIdentifier", "compute_thediscdb_content_hash"]
