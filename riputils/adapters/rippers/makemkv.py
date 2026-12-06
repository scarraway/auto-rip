"""MakeMKV disc ripper adapter implementing DiscRipperPort with partial-run staging salvage."""
from __future__ import annotations

import contextlib
import os
import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Final

from riputils.domain.catalog import AlbumWork, CatalogDisc
from riputils.domain.source import (
    DiscMediaKind,
    ExtractedArtifact,
    OpticalDrive,
    SourceDisc,
    SourceTrack,
)
from riputils.parsers.makemkv import (
    MakeMkvTrackHandle,
    parse_disc_info,
    parse_drive_list,
    parse_makemkv_messages,
)
from riputils.ports.protocols import DiscRipperPort

_COMPLETE_SIZE_RATIO: Final[float] = 0.85


def _is_staged_file_complete(staged_file: Path, expected_bytes: int) -> bool:
    """Verify whether a pre-existing or post-crash staged `.mkv` file is intact vs. truncated."""
    if not staged_file.is_file():
        return False
    actual = staged_file.stat().st_size
    if actual <= 0:
        return False
    if expected_bytes > 0:
        return actual >= int(expected_bytes * _COMPLETE_SIZE_RATIO)
    return True


class MakeMkvRipperAdapter(DiscRipperPort):
    """Inspects and rips Blu-ray / DVD video discs via `makemkvcon`."""

    def __init__(
        self,
        makemkv_exe: str,
        *,
        per_title_skip_threshold_mb: float = 1500.0,
    ) -> None:
        self._makemkv_exe = makemkv_exe
        self._per_title_skip_threshold_mb = per_title_skip_threshold_mb
        self._disc_spec_cache: dict[str, str] = {}

    @property
    def name(self) -> str:
        return "makemkv"

    def supports_disc(
        self,
        drive: OpticalDrive,
        catalog: CatalogDisc | None = None,
    ) -> bool:
        if catalog is not None and isinstance(catalog.work, AlbumWork):
            return False
        return drive.media_kind != DiscMediaKind.AUDIO_CD

    def _resolve_disc_specifier(self, drive: OpticalDrive) -> str:
        if isinstance(drive.native_ref, int):
            return f"disc:{drive.native_ref}"
        cache_key = drive.drive_code.upper()
        if cache_key in self._disc_spec_cache:
            return self._disc_spec_cache[cache_key]
        res = subprocess.run(
            [self._makemkv_exe, "-r", "--cache=1", "info", "disc:9999"],
            capture_output=True,
            text=True,
            errors="ignore",
            check=False,
        )
        for detected in parse_drive_list(res.stdout):
            if detected.drive_code.upper() == cache_key and isinstance(
                detected.native_ref, int
            ):
                spec = f"disc:{detected.native_ref}"
                self._disc_spec_cache[cache_key] = spec
                return spec
        if len(drive.drive_code) == 2 and drive.drive_code.endswith(":"):
            details = "; ".join(parse_makemkv_messages(res.stdout)[-2:])
            extra = f" ({details})" if details else ""
            raise RuntimeError(
                f"MakeMKV could not access optical drive {drive.drive_code}{extra}. "
                "If the MakeMKV GUI (`makemkv.exe`) is open, close it so it releases the drive lock."
            )
        return f"file:{drive.mount_path}"

    @staticmethod
    def _require_handle(track: SourceTrack) -> MakeMkvTrackHandle:
        if isinstance(track.native_handle, MakeMkvTrackHandle):
            return track.native_handle
        return MakeMkvTrackHandle(
            tid=track.index,
            output_filename=f"title_t{track.index:02d}{track.container_ext}",
        )

    def inspect_disc(
        self,
        drive: OpticalDrive,
        *,
        min_duration_sec: int = 60,
    ) -> SourceDisc:
        disc_spec = self._resolve_disc_specifier(drive)
        cmd = [self._makemkv_exe, "-r", f"--minlength={min_duration_sec}", "info", disc_spec]
        res = subprocess.run(cmd, capture_output=True, text=True, errors="ignore", check=False)
        disc = parse_disc_info(res.stdout, drive=drive)
        if not disc.tracks:
            details = "; ".join(parse_makemkv_messages(res.stdout)[-3:])
            extra = f" MakeMKV reported: {details}." if details else ""
            raise RuntimeError(
                f"MakeMKV returned 0 tracks for {disc_spec} (--minlength={min_duration_sec}s, "
                f"exit={res.returncode}).{extra} Ensure the MakeMKV GUI (`makemkv.exe`) is closed "
                "and the disc is readable."
            )
        return disc

    def extract_tracks(
        self,
        drive: OpticalDrive,
        wanted_tracks: Sequence[SourceTrack],
        all_tracks: Sequence[SourceTrack],
        staging_dir: Path,
        *,
        min_duration_sec: int,
        force_per_track: bool = False,
    ) -> Iterator[ExtractedArtifact]:
        if not wanted_tracks:
            return

        staging_dir.mkdir(parents=True, exist_ok=True)

        # 1. Salvage any already-completed tracks left in staging_dir from an interrupted run,
        #    and remove truncated remnants before invoking MakeMKV.
        remaining_tracks: list[SourceTrack] = []
        for track in wanted_tracks:
            handle = self._require_handle(track)
            staged_file = staging_dir / handle.output_filename
            if staged_file.is_file():
                if _is_staged_file_complete(staged_file, track.size_bytes):
                    print(f"[RECOVERED STAGED] {staged_file.name}")
                    yield ExtractedArtifact(source_track=track, staged_path=staged_file)
                    continue
                staged_file.unlink(missing_ok=True)
                print(f"[CLEANED PARTIAL STAGED] {staged_file.name}")
            remaining_tracks.append(track)

        if not remaining_tracks:
            with contextlib.suppress(OSError):
                staging_dir.rmdir()
            return

        disc_spec = self._resolve_disc_specifier(drive)
        remaining_ids = {t.track_id for t in remaining_tracks}
        skipped_mb = sum(t.size_mb for t in all_tracks if t.track_id not in remaining_ids)
        use_per_title = force_per_track or (
            skipped_mb > self._per_title_skip_threshold_mb and len(remaining_tracks) < len(all_tracks)
        )

        if use_per_title:
            print(
                f"Ripping {len(remaining_tracks)} track(s) individually "
                f"(skipping {skipped_mb:.0f} MB of already-present/unwanted tracks)..."
            )
            for idx, track in enumerate(remaining_tracks, 1):
                handle = self._require_handle(track)
                print(
                    f"\n[{idx}/{len(remaining_tracks)}] Ripping T{handle.tid:02d} ({track.source_name}) ..."
                )
                cmd = [
                    self._makemkv_exe,
                    "--progress=-same",
                    f"--minlength={min_duration_sec}",
                    "mkv",
                    disc_spec,
                    str(handle.tid),
                    str(staging_dir),
                ]
                subprocess.run(cmd, check=True)
                staged_file = staging_dir / handle.output_filename
                if staged_file.is_file():
                    yield ExtractedArtifact(source_track=track, staged_path=staged_file)
        else:
            print(
                f"Ripping disc in single pass (all tracks >= {min_duration_sec}s) into {staging_dir} ..."
            )
            cmd = [
                self._makemkv_exe,
                "--progress=-same",
                f"--minlength={min_duration_sec}",
                "mkv",
                disc_spec,
                "all",
                str(staging_dir),
            ]
            wanted_by_filename = {
                self._require_handle(track).output_filename: track for track in remaining_tracks
            }
            rip_error: BaseException | None = None
            try:
                subprocess.run(cmd, check=True)
            except (subprocess.CalledProcessError, KeyboardInterrupt) as exc:
                rip_error = exc
                print("\nSingle-pass rip interrupted; salvaging completed tracks from staging...")

            for fname in sorted(os.listdir(staging_dir)):
                fpath = staging_dir / fname
                if not fpath.is_file():
                    continue
                matched_track = wanted_by_filename.get(fname)
                if matched_track is not None:
                    if rip_error is None or _is_staged_file_complete(
                        fpath, matched_track.size_bytes
                    ):
                        yield ExtractedArtifact(source_track=matched_track, staged_path=fpath)
                    else:
                        fpath.unlink(missing_ok=True)
                        print(f"[DISCARDED INCOMPLETE] {fname}")
                else:
                    fpath.unlink(missing_ok=True)
                    print(f"[CLEANED UNWANTED] {fname}")

            if rip_error is not None:
                raise rip_error

        with contextlib.suppress(OSError):
            staging_dir.rmdir()
