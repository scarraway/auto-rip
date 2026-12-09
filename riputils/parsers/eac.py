"""Pure Exact Audio Copy (EAC) log parser, track handles, and audio format helpers."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

_AUDIO_FORMAT_EXT: Final[dict[str, str]] = {
    "flac": ".flac",
    "wav": ".wav",
    "mp3": ".mp3",
}

_AUDIO_BYTES_PER_SEC: Final[dict[str, int]] = {
    "wav": 176_400,   # 44.1 kHz * 16-bit * 2 ch
    "flac": 105_840,  # ~60% of Red Book PCM
    "mp3": 40_000,    # ~320 kbps
}

_TRACK_HEADER_RE: Final[re.Pattern[str]] = re.compile(r"^\s*Track\s+(\d+)\s*$", re.IGNORECASE)
_FILENAME_RE: Final[re.Pattern[str]] = re.compile(r"^\s*Filename\s+(.+?)\s*$", re.IGNORECASE)
_ERROR_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"(read error|sync error|suspicious position|timing problem|there were errors|missing samples)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class EacTrackHandle:
    """Ripper-specific handle attached to `SourceTrack.native_handle` for EAC."""

    track_number: int
    output_filename: str


@dataclass(frozen=True, slots=True)
class EacTrackLogResult:
    """Parsed extraction status for a single track from an EAC `.log` file."""

    track_number: int
    filename: str | None
    copy_ok: bool
    has_errors: bool
    accuraterip_status: str
    error_lines: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EacLogSummary:
    """Aggregate summary parsed from an EAC extraction `.log` file."""

    tracks: tuple[EacTrackLogResult, ...]
    has_errors: bool
    no_errors_occurred: bool
    error_messages: tuple[str, ...] = ()


def normalize_audio_format(raw: str | None) -> tuple[str, str]:
    """Normalize an audio format name ('flac', 'wav', 'mp3') into `(format, dot_ext)`."""
    fmt = (raw or "flac").strip().lower().lstrip(".")
    if fmt not in _AUDIO_FORMAT_EXT:
        supported = ", ".join(sorted(_AUDIO_FORMAT_EXT))
        raise ValueError(f"Unsupported audio format '{raw}'. Supported: {supported}.")
    return fmt, _AUDIO_FORMAT_EXT[fmt]


def estimate_audio_size_bytes(duration_sec: int, audio_format: str) -> int:
    """Estimate output file size in bytes for a Red Book audio track."""
    fmt, _ = normalize_audio_format(audio_format)
    rate = _AUDIO_BYTES_PER_SEC[fmt]
    return max(1, duration_sec) * rate


def parse_eac_log(text: str) -> EacLogSummary:
    """Parse an Exact Audio Copy extraction log into structured per-track results."""
    tracks: list[EacTrackLogResult] = []
    global_errors: list[str] = []
    no_errors_occurred = False
    saw_there_were_errors = False

    cur_num: int | None = None
    cur_filename: str | None = None
    cur_copy_ok = False
    cur_has_errors = False
    cur_ar = "unknown"
    cur_errors: list[str] = []

    def _flush() -> None:
        nonlocal cur_num, cur_filename, cur_copy_ok, cur_has_errors, cur_ar, cur_errors
        if cur_num is not None:
            tracks.append(
                EacTrackLogResult(
                    track_number=cur_num,
                    filename=cur_filename,
                    copy_ok=cur_copy_ok,
                    has_errors=cur_has_errors,
                    accuraterip_status=cur_ar,
                    error_lines=tuple(cur_errors),
                )
            )
        cur_num = None
        cur_filename = None
        cur_copy_ok = False
        cur_has_errors = False
        cur_ar = "unknown"
        cur_errors = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()

        m_tr = _TRACK_HEADER_RE.match(line)
        if m_tr:
            _flush()
            cur_num = int(m_tr.group(1))
            continue

        if "no errors occurred" in low:
            no_errors_occurred = True
            continue
        if "there were errors" in low:
            saw_there_were_errors = True
            if cur_num is not None:
                cur_has_errors = True
                cur_errors.append(line)
            else:
                global_errors.append(line)
            continue

        if cur_num is None:
            if _ERROR_LINE_RE.search(line):
                global_errors.append(line)
            continue

        m_fn = _FILENAME_RE.match(line)
        if m_fn:
            cur_filename = m_fn.group(1)
            continue
        if low == "copy ok":
            cur_copy_ok = True
            continue
        if "accurately ripped" in low:
            cur_ar = "accurate"
            continue
        if "cannot be verified as accurate" in low:
            cur_ar = "mismatch"
            continue
        if "track not present in accuraterip" in low:
            cur_ar = "not_in_db"
            continue
        if _ERROR_LINE_RE.search(line):
            cur_has_errors = True
            cur_errors.append(line)
            global_errors.append(f"Track {cur_num:02d}: {line}")

    _flush()

    has_errors = saw_there_were_errors or bool(global_errors) or any(t.has_errors for t in tracks)
    return EacLogSummary(
        tracks=tuple(tracks),
        has_errors=has_errors,
        no_errors_occurred=no_errors_occurred and not has_errors,
        error_messages=tuple(dict.fromkeys(global_errors)),
    )
