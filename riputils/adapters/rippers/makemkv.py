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
    extract_failing_stream,
    is_device_read_error_message,
    parse_disc_info,
    parse_drive_list,
    parse_makemkv_messages,
    parse_makemkv_progress_line,
)
from riputils.pipeline.events import (
    DiscReadError,
    LogMessageEvent,
    PipelineEvent,
    ProgressObserver,
    RipProgressEvent,
    TrackStatusEvent,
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
        device_error_threshold: int = 10,
    ) -> None:
        self._makemkv_exe = makemkv_exe
        self._per_title_skip_threshold_mb = per_title_skip_threshold_mb
        self._device_error_threshold = max(0, device_error_threshold)
        self._disc_spec_cache: dict[str, str] = {}
        self._observer: ProgressObserver | None = None

    def set_observer(self, observer: ProgressObserver | None) -> None:
        """Attach or clear a structured progress observer for extraction."""
        self._observer = observer

    def _emit(self, event: PipelineEvent) -> None:
        if self._observer is not None:
            self._observer.on_event(event)
        elif isinstance(event, LogMessageEvent):
            print(event.message)

    def _run_makemkv_rip(self, cmd_args: list[str]) -> None:
        if self._observer is None:
            subprocess.run([self._makemkv_exe, "--progress=-same", *cmd_args], check=True)
            return

        cmd = [self._makemkv_exe, "-r", "--progress=-stdout", *cmd_args]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="ignore",
            bufsize=1,
        )
        task_name = ""
        subtask_name = ""
        device_error_count = 0
        failing_streams: list[str] = []
        aborted_early = False
        try:
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    parsed = parse_makemkv_progress_line(raw_line)
                    if parsed is None:
                        continue
                    if parsed.kind == "prgt":
                        task_name = parsed.text
                    elif parsed.kind == "prgc":
                        subtask_name = parsed.text
                    elif parsed.kind == "prgv":
                        self._emit(
                            RipProgressEvent(
                                current_pct=parsed.current_pct,
                                total_pct=parsed.total_pct,
                                task_name=task_name,
                                subtask_name=subtask_name,
                            )
                        )
                    elif parsed.kind == "msg":
                        if is_device_read_error_message(parsed.text):
                            device_error_count += 1
                            stream = extract_failing_stream(parsed.text)
                            if stream and stream not in failing_streams:
                                failing_streams.append(stream)
                            self._emit(LogMessageEvent(parsed.text, level="error"))
                            if (
                                self._device_error_threshold > 0
                                and device_error_count >= self._device_error_threshold
                            ):
                                aborted_early = True
                                self._emit(
                                    LogMessageEvent(
                                        f"Aborting MakeMKV early after {device_error_count} "
                                        "device/medium read error(s).",
                                        level="error",
                                    )
                                )
                                proc.kill()
                                break
                        else:
                            self._emit(LogMessageEvent(parsed.text))
            rc = proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        if aborted_early or (rc != 0 and device_error_count > 0):
            stream_note = (
                f" while reading {', '.join(failing_streams)}" if failing_streams else ""
            )
            raise DiscReadError(
                f"Disc read failed{stream_note} ({device_error_count} device/medium error(s)).",
                failing_streams=tuple(failing_streams),
                error_count=device_error_count,
            )
        if rc != 0:
            raise subprocess.CalledProcessError(rc, cmd)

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
        for msg in parse_makemkv_messages(res.stdout):
            if is_device_read_error_message(msg):
                self._emit(LogMessageEvent(msg, level="error"))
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
                    self._emit(LogMessageEvent(f"[RECOVERED STAGED] {staged_file.name}"))
                    self._emit(TrackStatusEvent(track.track_id, "recovered", staged_file.name))
                    yield ExtractedArtifact(source_track=track, staged_path=staged_file)
                    continue
                staged_file.unlink(missing_ok=True)
                self._emit(LogMessageEvent(f"[CLEANED PARTIAL STAGED] {staged_file.name}"))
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
            self._emit(
                LogMessageEvent(
                    f"Ripping {len(remaining_tracks)} track(s) individually "
                    f"(skipping {skipped_mb:.0f} MB of already-present/unwanted tracks)..."
                )
            )
            completed_count = 0
            failed_track_ids: list[str] = []
            failing_streams: list[str] = []
            total_error_count = 0
            for idx, track in enumerate(remaining_tracks, 1):
                handle = self._require_handle(track)
                staged_file = staging_dir / handle.output_filename
                self._emit(
                    LogMessageEvent(
                        f"[{idx}/{len(remaining_tracks)}] Ripping T{handle.tid:02d} ({track.source_name}) ..."
                    )
                )
                self._emit(TrackStatusEvent(track.track_id, "ripping", track.source_name))
                try:
                    self._run_makemkv_rip(
                        [
                            f"--minlength={min_duration_sec}",
                            "mkv",
                            disc_spec,
                            str(handle.tid),
                            str(staging_dir),
                        ]
                    )
                except (DiscReadError, subprocess.CalledProcessError) as exc:
                    if staged_file.is_file() and not _is_staged_file_complete(
                        staged_file, track.size_bytes
                    ):
                        staged_file.unlink(missing_ok=True)
                    failed_track_ids.append(track.track_id)
                    if isinstance(exc, DiscReadError):
                        total_error_count += exc.error_count
                        for stream in exc.failing_streams:
                            if stream not in failing_streams:
                                failing_streams.append(stream)
                    self._emit(TrackStatusEvent(track.track_id, "failed", str(exc)))
                    self._emit(
                        LogMessageEvent(
                            f"[FAILED] T{handle.tid:02d} ({track.source_name}): {exc}",
                            level="error",
                        )
                    )
                    continue

                if staged_file.is_file():
                    completed_count += 1
                    yield ExtractedArtifact(source_track=track, staged_path=staged_file)

            if failed_track_ids:
                stream_note = (
                    f" ({', '.join(failing_streams)})" if failing_streams else ""
                )
                raise DiscReadError(
                    f"Disc read error on {len(failed_track_ids)} track(s){stream_note}; "
                    f"{completed_count} track(s) succeeded.",
                    failed_track_ids=tuple(failed_track_ids),
                    failing_streams=tuple(failing_streams),
                    error_count=total_error_count,
                    completed_count=completed_count,
                )
        else:
            self._emit(
                LogMessageEvent(
                    f"Ripping disc in single pass (all tracks >= {min_duration_sec}s) into {staging_dir} ..."
                )
            )
            for track in remaining_tracks:
                self._emit(TrackStatusEvent(track.track_id, "ripping", track.source_name))
            wanted_by_filename = {
                self._require_handle(track).output_filename: track for track in remaining_tracks
            }
            rip_error: BaseException | None = None
            try:
                self._run_makemkv_rip(
                    [
                        f"--minlength={min_duration_sec}",
                        "mkv",
                        disc_spec,
                        "all",
                        str(staging_dir),
                    ]
                )
            except (DiscReadError, subprocess.CalledProcessError, KeyboardInterrupt) as exc:
                rip_error = exc
                self._emit(
                    LogMessageEvent(
                        "Single-pass rip interrupted; salvaging completed tracks from staging...",
                        level="warning",
                    )
                )

            yielded_ids: set[str] = set()
            for fname in sorted(os.listdir(staging_dir)):
                fpath = staging_dir / fname
                if not fpath.is_file():
                    continue
                matched_track = wanted_by_filename.get(fname)
                if matched_track is not None:
                    if rip_error is None or _is_staged_file_complete(
                        fpath, matched_track.size_bytes
                    ):
                        yielded_ids.add(matched_track.track_id)
                        yield ExtractedArtifact(source_track=matched_track, staged_path=fpath)
                    else:
                        fpath.unlink(missing_ok=True)
                        self._emit(LogMessageEvent(f"[DISCARDED INCOMPLETE] {fname}", level="warning"))
                else:
                    fpath.unlink(missing_ok=True)
                    self._emit(LogMessageEvent(f"[CLEANED UNWANTED] {fname}"))

            if rip_error is not None:
                if isinstance(rip_error, DiscReadError):
                    failed_ids = tuple(
                        t.track_id for t in remaining_tracks if t.track_id not in yielded_ids
                    )
                    for tid in failed_ids:
                        self._emit(TrackStatusEvent(tid, "failed", str(rip_error)))
                    raise DiscReadError(
                        f"{rip_error} ({len(yielded_ids)} track(s) salvaged, "
                        f"{len(failed_ids)} failed).",
                        failed_track_ids=failed_ids,
                        failing_streams=rip_error.failing_streams,
                        error_count=rip_error.error_count,
                        completed_count=len(yielded_ids),
                    ) from rip_error
                raise rip_error

        with contextlib.suppress(OSError):
            staging_dir.rmdir()
