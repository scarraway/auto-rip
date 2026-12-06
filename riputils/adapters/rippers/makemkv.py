"""MakeMKV disc ripper adapter implementing DiscRipperPort."""
from __future__ import annotations

import contextlib
import os
import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path

from riputils.domain.catalog import AlbumWork, CatalogDisc
from riputils.domain.source import (
    DiscMediaKind,
    ExtractedArtifact,
    OpticalDrive,
    SourceDisc,
    SourceTrack,
)
from riputils.parsers.makemkv import MakeMkvTrackHandle, parse_disc_info, parse_drive_list
from riputils.ports.protocols import DiscRipperPort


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
        res = subprocess.run(
            [self._makemkv_exe, "-r", "info", "list"],
            capture_output=True,
            text=True,
            errors="ignore",
            check=False,
        )
        for detected in parse_drive_list(res.stdout):
            if detected.drive_code.upper() == drive.drive_code.upper() and isinstance(
                detected.native_ref, int
            ):
                return f"disc:{detected.native_ref}"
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
        return parse_disc_info(res.stdout, drive=drive)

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
        disc_spec = self._resolve_disc_specifier(drive)

        wanted_ids = {t.track_id for t in wanted_tracks}
        skipped_mb = sum(t.size_mb for t in all_tracks if t.track_id not in wanted_ids)
        use_per_title = force_per_track or (
            skipped_mb > self._per_title_skip_threshold_mb and len(wanted_tracks) < len(all_tracks)
        )

        if use_per_title:
            print(
                f"Ripping {len(wanted_tracks)} selected track(s) individually "
                f"(skipping {skipped_mb:.0f} MB of unwanted tracks)..."
            )
            for idx, track in enumerate(wanted_tracks, 1):
                handle = self._require_handle(track)
                print(f"\n[{idx}/{len(wanted_tracks)}] Ripping T{handle.tid:02d} ({track.source_name}) ...")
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
            subprocess.run(cmd, check=True)

            wanted_by_filename = {
                self._require_handle(track).output_filename: track for track in wanted_tracks
            }
            for fname in sorted(os.listdir(staging_dir)):
                fpath = staging_dir / fname
                if not fpath.is_file():
                    continue
                matched_track = wanted_by_filename.get(fname)
                if matched_track is not None:
                    yield ExtractedArtifact(source_track=matched_track, staged_path=fpath)
                else:
                    fpath.unlink()
                    print(f"[CLEANED UNWANTED] {fname}")

        with contextlib.suppress(OSError):
            staging_dir.rmdir()
