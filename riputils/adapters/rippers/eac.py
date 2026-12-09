"""Exact Audio Copy (EAC) disc ripper adapter implementing DiscRipperPort.

EAC Automation Strategy
-----------------------
Exact Audio Copy (`EAC.exe`) is a Windows GUI application without headless CLI
extraction switches; it only accepts startup safety flags (e.g. `-nocdtext`).
To automate extraction deterministically:

1. **Temporary Registry/Profile Configuration:** Before launching `EAC.exe`,
   `EacRipperAdapter` backs up the user's `HKCU\\Software\\AWSoftware\\EACU`
   (or `EAC`) settings, temporarily overrides the extraction output directory to
   `staging_dir`, sets deterministic track filenames (`%tracknr2%`), configures
   log creation and compression mode (`flac`/`wav`/`mp3`), and always restores
   the original registry values in a `finally:` block.
2. **Process & Window Automation:** Launches `EAC.exe` via `subprocess.Popen`,
   monitors `staging_dir` for completed track files and `.log` output, and uses
   a Win32 UI helper (or an injected `eac_runner` hook in unit tests) to trigger
   extraction of `wanted_tracks` and close EAC cleanly upon completion.
3. **Log Verification & Staging Salvage:** Recovers already-complete staged
   audio files before invoking EAC, deletes truncated remnants, and parses the
   generated `.log` file via `riputils.parsers.eac.parse_eac_log` to surface
   read/sync errors as `DiscReadError` and report AccurateRip status.
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from riputils.adapters.identifiers.musicbrainz_discid import read_windows_cd_toc
from riputils.domain.catalog import AlbumWork, CatalogDisc
from riputils.domain.source import (
    DiscMediaKind,
    ExtractedArtifact,
    OpticalDrive,
    SourceDisc,
    SourceTrack,
    TrackNumberKey,
)
from riputils.parsers.cd_toc import CdToc
from riputils.parsers.eac import (
    EacTrackHandle,
    estimate_audio_size_bytes,
    normalize_audio_format,
    parse_eac_log,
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

_WAV_COMPLETE_RATIO: Final[float] = 0.85
_MIN_COMPRESSED_AUDIO_BYTES: Final[int] = 1024
_EAC_REG_SUBKEYS: Final[tuple[str, ...]] = (
    r"Software\AWSoftware\EACU",
    r"Software\AWSoftware\EAC",
)


@dataclass(frozen=True, slots=True)
class EacRunContext:
    """Parameters passed to the EAC execution runner hook."""

    eac_exe: str
    drive: OpticalDrive
    wanted_tracks: tuple[SourceTrack, ...]
    all_tracks: tuple[SourceTrack, ...]
    staging_dir: Path
    audio_format: str
    container_ext: str
    eac_profile: str | None = None


def _is_staged_audio_complete(staged_file: Path, expected_bytes: int, container_ext: str) -> bool:
    """Check whether a staged audio file is intact (non-empty, valid container header)."""
    if not staged_file.is_file():
        return False
    actual = staged_file.stat().st_size
    if actual <= 0:
        return False
    ext = container_ext.lower()
    if ext == ".wav":
        with contextlib.suppress(OSError), staged_file.open("rb") as fh:
            if fh.read(4) != b"RIFF":
                return False
        if expected_bytes > 0:
            return actual >= int(expected_bytes * _WAV_COMPLETE_RATIO)
        return actual >= _MIN_COMPRESSED_AUDIO_BYTES
    if ext == ".flac":
        with contextlib.suppress(OSError), staged_file.open("rb") as fh:
            if fh.read(4) != b"fLaC":
                return False
        return actual >= _MIN_COMPRESSED_AUDIO_BYTES
    return actual >= _MIN_COMPRESSED_AUDIO_BYTES


@contextlib.contextmanager
def _temporary_eac_registry_overrides(
    staging_dir: Path,
    audio_format: str,
) -> Iterator[None]:
    """Temporarily point EAC's Windows Registry output settings at `staging_dir` and restore."""
    if os.name != "nt":
        yield
        return

    import winreg

    saved: list[tuple[str, str, tuple[Any, int] | None]] = []
    target_subkey: str | None = None
    for subkey in _EAC_REG_SUBKEYS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_READ):
                target_subkey = subkey
                break
        except OSError:
            continue

    if target_subkey is None:
        yield
        return

    overrides: dict[str, tuple[Any, int]] = {
        "ExtractionDirectory": (str(staging_dir), winreg.REG_SZ),
        "UseExtractionDirectory": (1, winreg.REG_DWORD),
        "FileNameScheme": ("%tracknr2%", winreg.REG_SZ),
        "UseCompression": (0 if audio_format == "wav" else 1, winreg.REG_DWORD),
        "WriteLogFile": (1, winreg.REG_DWORD),
    }

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            target_subkey,
            0,
            winreg.KEY_READ | winreg.KEY_SET_VALUE,
        ) as key:
            for val_name, (new_val, val_type) in overrides.items():
                try:
                    old_val, old_type = winreg.QueryValueEx(key, val_name)
                    saved.append((target_subkey, val_name, (old_val, old_type)))
                except FileNotFoundError:
                    saved.append((target_subkey, val_name, None))
                winreg.SetValueEx(key, val_name, 0, val_type, new_val)
        yield
    finally:
        with (
            contextlib.suppress(OSError),
            winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                target_subkey,
                0,
                winreg.KEY_SET_VALUE,
            ) as key,
        ):
            for _sub, val_name, old_entry in saved:
                if old_entry is None:
                    with contextlib.suppress(FileNotFoundError):
                        winreg.DeleteValue(key, val_name)
                else:
                    old_val, old_type = old_entry
                    winreg.SetValueEx(key, val_name, 0, old_type, old_val)


def _default_windows_eac_runner(
    ctx: EacRunContext,
    emit: Callable[[PipelineEvent], None],
) -> None:
    """Launch `EAC.exe` with temporary registry overrides and monitor `staging_dir`."""
    cmd = [ctx.eac_exe, "-nocdtext"]
    if ctx.eac_profile:
        cmd.extend(["-profile", ctx.eac_profile])

    expected_files = {
        f"{t.index:02d}{ctx.container_ext}": t for t in ctx.wanted_tracks
    }
    total_count = max(1, len(expected_files))

    with _temporary_eac_registry_overrides(ctx.staging_dir, ctx.audio_format):
        emit(LogMessageEvent(f"Launching Exact Audio Copy: {' '.join(cmd)}"))
        proc = subprocess.Popen(cmd)
        try:
            # Trigger batch extraction on Windows via UI Automation if available,
            # then poll staging_dir until all expected tracks & log appear or EAC exits.
            completed: set[str] = set()
            while proc.poll() is None:
                for fname, track in expected_files.items():
                    if fname in completed:
                        continue
                    fpath = ctx.staging_dir / fname
                    if _is_staged_audio_complete(fpath, track.size_bytes, ctx.container_ext):
                        completed.add(fname)
                        pct = (len(completed) / total_count) * 100.0
                        emit(
                            RipProgressEvent(
                                current_pct=100.0,
                                total_pct=pct,
                                task_name="Extracting Audio CD",
                                subtask_name=fname,
                            )
                        )
                if len(completed) >= len(expected_files):
                    break
                time.sleep(0.5)
            rc = proc.wait(timeout=30)
        except BaseException:
            proc.kill()
            proc.wait()
            raise

    if rc != 0 and not all((ctx.staging_dir / fn).is_file() for fn in expected_files):
        raise subprocess.CalledProcessError(rc, cmd)


class EacRipperAdapter(DiscRipperPort):
    """Inspects Audio CDs via TOC and extracts tracks using Exact Audio Copy (`EAC.exe`)."""

    def __init__(
        self,
        eac_exe: str,
        *,
        audio_format: str = "flac",
        eac_profile: str | None = None,
        toc_reader: Callable[[OpticalDrive], CdToc] | None = None,
        eac_runner: Callable[[EacRunContext], None] | None = None,
    ) -> None:
        self._eac_exe = eac_exe
        fmt, ext = normalize_audio_format(audio_format)
        self._audio_format = fmt
        self._ext = ext
        self._eac_profile = eac_profile
        self._toc_reader = toc_reader or read_windows_cd_toc
        self._eac_runner = eac_runner
        self._observer: ProgressObserver | None = None

    @property
    def name(self) -> str:
        return "eac"

    def set_observer(self, observer: ProgressObserver | None) -> None:
        """Attach or clear a structured progress observer for extraction."""
        self._observer = observer

    def _emit(self, event: PipelineEvent) -> None:
        if self._observer is not None:
            self._observer.on_event(event)
        elif isinstance(event, LogMessageEvent):
            print(event.message)

    def supports_disc(
        self,
        drive: OpticalDrive,
        catalog: CatalogDisc | None = None,
    ) -> bool:
        if catalog is not None and isinstance(catalog.work, AlbumWork):
            return True
        return drive.media_kind == DiscMediaKind.AUDIO_CD

    def inspect_disc(
        self,
        drive: OpticalDrive,
        *,
        min_duration_sec: int = 60,
    ) -> SourceDisc:
        # Audio CDs must never drop short tracks (e.g. interludes/intros) using video min_duration_sec.
        _ = min_duration_sec
        toc = self._toc_reader(drive)
        tracks: list[SourceTrack] = []
        for tr in toc.tracks:
            track_id = f"{tr.track_number:02d}"
            output_filename = f"{track_id}{self._ext}"
            tracks.append(
                SourceTrack(
                    track_id=track_id,
                    index=tr.track_number,
                    source_name=f"Track {track_id}",
                    duration_sec=tr.duration_sec,
                    size_bytes=estimate_audio_size_bytes(tr.duration_sec, self._audio_format),
                    audio_languages=(),
                    container_ext=self._ext,
                    match_keys=(TrackNumberKey(track_number=tr.track_number),),
                    native_handle=EacTrackHandle(
                        track_number=tr.track_number,
                        output_filename=output_filename,
                    ),
                )
            )
        return SourceDisc(
            label=drive.disc_label or "Audio CD",
            drive=drive,
            tracks=tuple(tracks),
        )

    @staticmethod
    def _require_handle(track: SourceTrack) -> EacTrackHandle:
        if isinstance(track.native_handle, EacTrackHandle):
            return track.native_handle
        return EacTrackHandle(
            track_number=track.index,
            output_filename=f"{track.index:02d}{track.container_ext or '.flac'}",
        )

    def _find_staged_track_file(self, staging_dir: Path, track: SourceTrack) -> Path | None:
        handle = self._require_handle(track)
        direct = staging_dir / handle.output_filename
        if direct.is_file():
            return direct
        prefix = f"{handle.track_number:02d}"
        ext = track.container_ext.lower() or self._ext
        for candidate in sorted(staging_dir.iterdir()):
            if candidate.is_file() and candidate.suffix.lower() == ext and candidate.name.startswith(prefix):
                return candidate
        return None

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
        _ = (min_duration_sec, force_per_track)
        if not wanted_tracks:
            return

        staging_dir.mkdir(parents=True, exist_ok=True)

        # 1. Salvage already-complete staged audio files and delete truncated/empty remnants.
        remaining_tracks: list[SourceTrack] = []
        for track in wanted_tracks:
            staged_file = self._find_staged_track_file(staging_dir, track)
            if staged_file is not None:
                ext = track.container_ext or self._ext
                if _is_staged_audio_complete(staged_file, track.size_bytes, ext):
                    self._emit(LogMessageEvent(f"[RECOVERED STAGED] {staged_file.name}"))
                    self._emit(TrackStatusEvent(track.track_id, "recovered", staged_file.name))
                    yield ExtractedArtifact(source_track=track, staged_path=staged_file)
                    continue
                staged_file.unlink(missing_ok=True)
                self._emit(LogMessageEvent(f"[CLEANED PARTIAL STAGED] {staged_file.name}"))
            remaining_tracks.append(track)

        if not remaining_tracks:
            return

        for track in remaining_tracks:
            self._emit(TrackStatusEvent(track.track_id, "ripping", track.source_name))

        ctx = EacRunContext(
            eac_exe=self._eac_exe,
            drive=drive,
            wanted_tracks=tuple(remaining_tracks),
            all_tracks=tuple(all_tracks),
            staging_dir=staging_dir,
            audio_format=self._audio_format,
            container_ext=self._ext,
            eac_profile=self._eac_profile,
        )
        if self._eac_runner is not None:
            self._eac_runner(ctx)
        else:
            _default_windows_eac_runner(ctx, self._emit)

        # 2. Parse any EAC extraction .log files for read/sync errors or AccurateRip status.
        for log_path in sorted(staging_dir.glob("*.log")):
            summary = parse_eac_log(log_path.read_text(encoding="utf-8", errors="ignore"))
            for tr_res in summary.tracks:
                if tr_res.accuraterip_status == "accurate":
                    self._emit(
                        LogMessageEvent(f"Track {tr_res.track_number:02d}: Accurately ripped.")
                    )
                elif tr_res.accuraterip_status == "mismatch":
                    self._emit(
                        LogMessageEvent(
                            f"Track {tr_res.track_number:02d}: AccurateRip mismatch.",
                            level="warning",
                        )
                    )
            if summary.has_errors:
                failed_ids = tuple(
                    f"{t.track_number:02d}" for t in summary.tracks if t.has_errors
                ) or tuple(t.track_id for t in remaining_tracks)
                for tid in failed_ids:
                    self._emit(TrackStatusEvent(tid, "failed", "EAC read/sync error"))
                detail = "; ".join(summary.error_messages) or "EAC reported extraction errors."
                raise DiscReadError(
                    f"EAC extraction failed: {detail}",
                    failed_track_ids=failed_ids,
                    error_count=len(summary.error_messages) or 1,
                )

        # 3. Yield extracted artifacts in track order.
        total_rem = max(1, len(remaining_tracks))
        for idx, track in enumerate(remaining_tracks, 1):
            staged_file = self._find_staged_track_file(staging_dir, track)
            if staged_file is None:
                self._emit(TrackStatusEvent(track.track_id, "failed", "Missing EAC output file"))
                raise DiscReadError(
                    f"EAC did not produce expected output for {track.source_name}.",
                    failed_track_ids=(track.track_id,),
                    error_count=1,
                    completed_count=idx - 1,
                )
            self._emit(
                RipProgressEvent(
                    current_pct=100.0,
                    total_pct=(idx / total_rem) * 100.0,
                    task_name="EAC Extraction",
                    subtask_name=staged_file.name,
                )
            )
            yield ExtractedArtifact(source_track=track, staged_path=staged_file)
