"""TheDiscDB ContentHash identifier adapter for Blu-ray (BDMV) and DVD (VIDEO_TS) discs."""
from __future__ import annotations

import hashlib
import os
import struct
from pathlib import Path
from typing import Final

from riputils.domain.source import DiscFingerprint, DiscMediaKind, OpticalDrive
from riputils.parsers.common import normalize_drive_spec
from riputils.ports.protocols import DiscIdentifierPort

THEDISCDB_HASH_SCHEME: Final[str] = "thediscdb-content-hash"
_DVD_EXTENSIONS: Final[frozenset[str]] = frozenset({".VOB", ".IFO", ".BUP"})


def compute_thediscdb_content_hash(drive_root: str | Path) -> DiscFingerprint:
    """Compute the MD5 little-endian file-size hash defined by TheDiscDB."""
    _, root = normalize_drive_spec(drive_root)
    bdmv_stream = root / "BDMV" / "STREAM"
    video_ts = root / "VIDEO_TS"

    if bdmv_stream.is_dir():
        entries = [
            (fname, os.path.getsize(bdmv_stream / fname))
            for fname in os.listdir(bdmv_stream)
            if fname.lower().endswith(".m2ts")
        ]
        kind = DiscMediaKind.BLURAY
    elif video_ts.is_dir():
        entries = [
            (fname, os.path.getsize(video_ts / fname))
            for fname in os.listdir(video_ts)
            if os.path.splitext(fname)[1].upper() in _DVD_EXTENSIONS
        ]
        kind = DiscMediaKind.DVD
    else:
        raise FileNotFoundError(f"Neither BDMV\\STREAM nor VIDEO_TS found under {root}")

    if not entries:
        raise RuntimeError(f"No hashable media files found in {root}.")

    entries.sort(key=lambda item: item[0])  # Ordinal ascending by bare filename
    payload = b"".join(struct.pack("<q", size) for _, size in entries)
    digest = hashlib.md5(payload).hexdigest().upper()
    return DiscFingerprint(scheme=THEDISCDB_HASH_SCHEME, value=digest, media_kind=kind)


class TheDiscDbHashIdentifier(DiscIdentifierPort):
    """DiscIdentifierPort implementation for Blu-ray and DVD file-size hashes."""

    @property
    def name(self) -> str:
        return "thediscdb_hash"

    def can_identify(self, drive: OpticalDrive) -> bool:
        root = drive.mount_path
        return (root / "BDMV" / "STREAM").is_dir() or (root / "VIDEO_TS").is_dir()

    def identify(self, drive: OpticalDrive) -> DiscFingerprint:
        return compute_thediscdb_content_hash(drive.mount_path)
