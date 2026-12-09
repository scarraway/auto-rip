"""MusicBrainz DiscID identifier adapter using Windows IOCTL_CDROM_READ_TOC."""
from __future__ import annotations

import ctypes
import os
from collections.abc import Callable
from pathlib import Path
from typing import Final

from riputils.domain.source import DiscFingerprint, DiscMediaKind, OpticalDrive
from riputils.parsers.cd_toc import CdToc, compute_musicbrainz_discid, parse_windows_cdrom_toc
from riputils.ports.protocols import DiscIdentifierPort

MUSICBRAINZ_DISCID_SCHEME: Final[str] = "musicbrainz-discid"

_GENERIC_READ: Final[int] = 0x80000000
_FILE_SHARE_READ: Final[int] = 0x00000001
_FILE_SHARE_WRITE: Final[int] = 0x00000002
_OPEN_EXISTING: Final[int] = 3
_IOCTL_CDROM_READ_TOC: Final[int] = 0x00024000
_CDROM_TOC_SIZE: Final[int] = 804  # 4-byte header + 100 * 8-byte TRACK_DATA
_INVALID_HANDLE_VALUE: Final[int] = ctypes.c_void_p(-1).value or -1


def _has_cda_files(mount_path: Path) -> bool:
    try:
        return any(p.suffix.lower() == ".cda" for p in mount_path.iterdir())
    except OSError:
        return False


def read_windows_cd_toc(drive: OpticalDrive) -> CdToc:
    """Read the physical Red Book CD TOC via Windows `DeviceIoControl(IOCTL_CDROM_READ_TOC)`."""
    if os.name != "nt":
        raise RuntimeError("Windows CD TOC reading is only supported on Windows.")

    windll = getattr(ctypes, "windll", None)
    if windll is None:
        raise RuntimeError("ctypes.windll is unavailable for CD TOC reading.")

    code = drive.drive_code.rstrip("\\/").upper()
    if len(code) != 2 or not code.endswith(":"):
        raise ValueError(f"Cannot read CD TOC from non-drive path '{drive.drive_code}'.")

    device_path = f"\\\\.\\{code}"
    kernel32 = windll.kernel32
    handle = kernel32.CreateFileW(
        device_path,
        _GENERIC_READ,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE,
        None,
        _OPEN_EXISTING,
        0,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE or handle == -1:
        err = ctypes.get_last_error()
        raise OSError(f"Failed to open CD-ROM device {device_path} (Win32 error {err}).")

    try:
        out_buf = ctypes.create_string_buffer(_CDROM_TOC_SIZE)
        bytes_returned = ctypes.c_ulong(0)
        ok = kernel32.DeviceIoControl(
            handle,
            _IOCTL_CDROM_READ_TOC,
            None,
            0,
            out_buf,
            _CDROM_TOC_SIZE,
            ctypes.byref(bytes_returned),
            None,
        )
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(f"IOCTL_CDROM_READ_TOC failed on {device_path} (Win32 error {err}).")
        raw = out_buf.raw[: bytes_returned.value or _CDROM_TOC_SIZE]
        return parse_windows_cdrom_toc(raw)
    finally:
        kernel32.CloseHandle(handle)


class MusicBrainzDiscIdIdentifier(DiscIdentifierPort):
    """Computes a MusicBrainz DiscID fingerprint from an Audio CD's physical TOC."""

    def __init__(
        self,
        *,
        toc_reader: Callable[[OpticalDrive], CdToc] | None = None,
    ) -> None:
        self._toc_reader = toc_reader or read_windows_cd_toc

    @property
    def name(self) -> str:
        return "musicbrainz_discid"

    def can_identify(self, drive: OpticalDrive) -> bool:
        if drive.media_kind == DiscMediaKind.AUDIO_CD:
            return True
        return _has_cda_files(drive.mount_path)

    def read_toc(self, drive: OpticalDrive) -> CdToc:
        """Read and return the parsed CdToc for `drive`."""
        return self._toc_reader(drive)

    def identify(self, drive: OpticalDrive) -> DiscFingerprint:
        toc = self.read_toc(drive)
        discid = compute_musicbrainz_discid(toc)
        return DiscFingerprint(
            scheme=MUSICBRAINZ_DISCID_SCHEME,
            value=discid,
            media_kind=DiscMediaKind.AUDIO_CD,
        )
