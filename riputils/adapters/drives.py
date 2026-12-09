"""Optical drive discovery adapters (MakeMKV robot list + OS filesystem fallback)."""
from __future__ import annotations

import ctypes
import os
import string
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from riputils.domain.source import DiscMediaKind, OpticalDrive
from riputils.parsers.common import normalize_drive_spec
from riputils.parsers.makemkv import parse_drive_list
from riputils.ports.protocols import DriveDetectorPort

_DRIVE_CDROM = 5


def _probe_mount_media_kind(mount_path: Path) -> DiscMediaKind:
    if (mount_path / "BDMV" / "STREAM").is_dir():
        return DiscMediaKind.BLURAY
    if (mount_path / "VIDEO_TS").is_dir():
        return DiscMediaKind.DVD
    try:
        if any(p.suffix.lower() == ".cda" for p in mount_path.iterdir()):
            return DiscMediaKind.AUDIO_CD
    except OSError:
        pass
    return DiscMediaKind.UNKNOWN


class MakeMkvDriveDetector(DriveDetectorPort):
    """Enumerates loaded optical drives via `makemkvcon -r --cache=1 info disc:9999`."""

    def __init__(self, makemkv_exe: str) -> None:
        self._makemkv_exe = makemkv_exe

    def detect_loaded_drives(self) -> Sequence[OpticalDrive]:
        res = subprocess.run(
            [self._makemkv_exe, "-r", "--cache=1", "info", "disc:9999"],
            capture_output=True,
            text=True,
            errors="ignore",
            check=False,
        )
        return parse_drive_list(res.stdout)


class WindowsCdromDriveDetector(DriveDetectorPort):
    """Pure-stdlib Windows optical drive detector (ripper-independent)."""

    def detect_loaded_drives(self) -> Sequence[OpticalDrive]:
        if os.name != "nt":
            return ()
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return ()

        drives: list[OpticalDrive] = []
        kernel32 = windll.kernel32
        for letter in string.ascii_uppercase:
            root_str = f"{letter}:\\"
            if kernel32.GetDriveTypeW(root_str) != _DRIVE_CDROM:
                continue
            mount_path = Path(root_str)
            if not mount_path.exists():
                continue
            vol_buf = ctypes.create_unicode_buffer(261)
            ok = kernel32.GetVolumeInformationW(
                root_str, vol_buf, len(vol_buf), None, None, None, None, 0
            )
            label = vol_buf.value if ok else ""
            drives.append(
                OpticalDrive(
                    drive_code=f"{letter}:",
                    mount_path=mount_path,
                    device_name="CD/DVD/BD-ROM",
                    disc_label=label,
                    media_kind=_probe_mount_media_kind(mount_path),
                    native_ref=None,
                )
            )
        return drives


class CompositeDriveDetector(DriveDetectorPort):
    """Merges drive discoveries across detectors so Audio CDs surface even if MakeMKV omits or marks them UNKNOWN."""

    def __init__(self, detectors: Sequence[DriveDetectorPort]) -> None:
        self._detectors = tuple(detectors)

    def detect_loaded_drives(self) -> Sequence[OpticalDrive]:
        by_code: dict[str, OpticalDrive] = {}
        for detector in self._detectors:
            for drv in detector.detect_loaded_drives():
                key = drv.drive_code.upper()
                existing = by_code.get(key)
                if existing is None:
                    by_code[key] = drv
                elif (
                    existing.media_kind == DiscMediaKind.UNKNOWN
                    and drv.media_kind != DiscMediaKind.UNKNOWN
                ):
                    by_code[key] = replace(
                        existing,
                        media_kind=drv.media_kind,
                        disc_label=existing.disc_label or drv.disc_label,
                    )
        return list(by_code.values()) if by_code else ()


def select_optical_drive(
    drives: Sequence[OpticalDrive],
    requested_drive: str | None = None,
) -> OpticalDrive:
    """Pick the requested drive code/path from detected drives, or construct a direct mount fallback."""
    if not requested_drive:
        if not drives:
            raise RuntimeError("No optical drive with loaded media detected.")
        return drives[0]

    want_code, want_path = normalize_drive_spec(requested_drive)
    for drv in drives:
        if drv.drive_code.upper() == want_code.upper() or drv.mount_path == want_path:
            return drv

    if want_path.is_dir():
        return OpticalDrive(
            drive_code=want_code,
            mount_path=want_path,
            device_name="Directory/Mount",
            disc_label=want_path.name or want_code,
            media_kind=_probe_mount_media_kind(want_path),
            native_ref=None,
        )

    available = ", ".join(d.drive_code for d in drives) or "none"
    raise ValueError(f"Drive '{requested_drive}' not found among loaded drives ({available}).")


def eject_optical_drive(drive: OpticalDrive) -> bool:
    """Attempt to eject the given optical drive tray across Windows, macOS, and Linux."""
    if os.name == "nt":
        if len(drive.drive_code) == 2 and drive.drive_code.endswith(":"):
            letter = drive.drive_code[0].upper()
            windll = getattr(ctypes, "windll", None)
            winmm = getattr(windll, "winmm", None) if windll is not None else None
            if winmm is not None:
                alias = f"rip_eject_{letter}"
                open_rc = winmm.mciSendStringW(
                    f"open {letter}: type cdaudio alias {alias}", None, 0, None
                )
                if open_rc == 0:
                    try:
                        eject_rc = winmm.mciSendStringW(
                            f"set {alias} door open", None, 0, None
                        )
                        if eject_rc == 0:
                            return True
                    finally:
                        winmm.mciSendStringW(f"close {alias}", None, 0, None)

            ps_cmd = (
                f'(New-Object -ComObject Shell.Application).Namespace(17)'
                f'.ParseName("{letter}:").InvokeVerb("Eject")'
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                check=False,
            )
            return res.returncode == 0
        return False

    if sys.platform == "darwin":
        res = subprocess.run(["drutil", "eject"], capture_output=True, check=False)
        return res.returncode == 0

    res = subprocess.run(["eject", str(drive.mount_path)], capture_output=True, check=False)
    return res.returncode == 0
