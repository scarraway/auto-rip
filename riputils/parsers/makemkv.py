"""Pure parsers for MakeMKV robot-mode (`-r`) CLI output."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Final

from riputils.domain.source import DiscMediaKind, OpticalDrive, SourceDisc, SourceTrack
from riputils.parsers.common import (
    build_stream_match_keys,
    normalize_drive_spec,
    parse_duration_seconds,
    parse_size_bytes,
)


class CInfoAttr(IntEnum):
    """MakeMKV disc-level attribute IDs (`CINFO:<attr>,<code_id>,"<val>"`)."""

    TYPE_NAME = 1
    NAME = 2
    VOLUME_NAME = 30
    META_NAME = 32


class TInfoAttr(IntEnum):
    """MakeMKV title-level attribute IDs (`TINFO:<tid>,<attr>,<code_id>,"<val>"`)."""

    DURATION = 9
    DISK_SIZE_HUMAN = 10
    DISK_SIZE_BYTES = 11
    SOURCE_FILE = 16
    SEGMENT_MAP = 26
    OUTPUT_FILENAME = 27


class SInfoAttr(IntEnum):
    """MakeMKV stream-level attribute IDs (`SINFO:<tid>,<sid>,<attr>,<code_id>,"<val>"`)."""

    STREAM_TYPE = 1
    LANG_CODE = 3


class MakeMkvCode(IntEnum):
    """MakeMKV message/enum codes used in robot output."""

    DRIVE_LOADED = 2
    STREAM_TYPE_AUDIO = 6202


@dataclass(frozen=True, slots=True)
class MakeMkvTrackHandle:
    """Adapter-private native handle stored on SourceTrack.native_handle."""

    tid: int
    output_filename: str


@dataclass(slots=True)
class _StreamState:
    is_audio: bool = False
    lang_code: str | None = None


_DRV_RE: Final[re.Pattern[str]] = re.compile(
    r'^DRV:(\d+),(\d+),(\d+),(\d+),"(.*?)","(.*?)","(.*?)"$'
)
_MSG_RE: Final[re.Pattern[str]] = re.compile(r'^MSG:(\d+),(\d+),\d+,"(.*?)"')
_CINFO_RE: Final[re.Pattern[str]] = re.compile(r'^CINFO:(\d+),(\d+),"(.*)"$')
_TINFO_RE: Final[re.Pattern[str]] = re.compile(r'^TINFO:(\d+),(\d+),(\d+),"(.*)"$')
_SINFO_RE: Final[re.Pattern[str]] = re.compile(r'^SINFO:(\d+),(\d+),(\d+),(\d+),"(.*)"$')
_PRGC_RE: Final[re.Pattern[str]] = re.compile(r'^PRGC:(\d+),(\d+),"(.*)"$')
_PRGT_RE: Final[re.Pattern[str]] = re.compile(r'^PRGT:(\d+),(\d+),"(.*)"$')
_PRGV_RE: Final[re.Pattern[str]] = re.compile(r'^PRGV:(\d+),(\d+),(\d+)$')

_DEVICE_ERROR_MARKERS: Final[tuple[str, ...]] = (
    "STATUS_DEVICE_DATA_ERROR",
    "MEDIUM ERROR",
    "L-EC UNCORRECTABLE ERROR",
    "HARDWARE ERROR",
    "SCSI ERROR",
    "UNRECOVERED READ ERROR",
)
_WHILE_READING_RE: Final[re.Pattern[str]] = re.compile(r"while reading '([^']+)'", re.IGNORECASE)

_DISC_TITLE_ATTRS: Final[frozenset[int]] = frozenset(
    {CInfoAttr.NAME, CInfoAttr.VOLUME_NAME, CInfoAttr.META_NAME}
)


def _infer_media_kind(device_name: str) -> DiscMediaKind:
    upper = device_name.upper()
    if "BD" in upper:
        return DiscMediaKind.BLURAY
    if "DVD" in upper:
        return DiscMediaKind.DVD
    if "CD" in upper:
        return DiscMediaKind.AUDIO_CD
    return DiscMediaKind.UNKNOWN


def parse_makemkv_messages(stdout: str) -> list[str]:
    """Extract human-readable diagnostic messages (`MSG:...`) excluding the startup banner (1005)."""
    messages: list[str] = []
    for raw_line in stdout.splitlines():
        m = _MSG_RE.match(raw_line.strip())
        if not m:
            continue
        code = int(m.group(1))
        if code == 1005:
            continue
        text = m.group(3).strip()
        if text:
            messages.append(text)
    return messages


def parse_drive_list(stdout: str) -> list[OpticalDrive]:
    """Parse `makemkvcon -r info list` output into loaded OpticalDrive records."""
    drives: list[OpticalDrive] = []
    for raw_line in stdout.splitlines():
        m = _DRV_RE.match(raw_line.strip())
        if not m:
            continue
        disc_id_s, visible_s, _, _, device_name, disc_label, mount_raw = m.groups()
        if int(visible_s) != MakeMkvCode.DRIVE_LOADED or not mount_raw:
            continue
        drive_code, mount_path = normalize_drive_spec(mount_raw)
        drives.append(
            OpticalDrive(
                drive_code=drive_code,
                mount_path=mount_path,
                device_name=device_name,
                disc_label=disc_label,
                media_kind=_infer_media_kind(device_name),
                native_ref=int(disc_id_s),
            )
        )
    return drives


def parse_disc_info(stdout: str, drive: OpticalDrive | None = None) -> SourceDisc:
    """Parse `makemkvcon -r info disc:<id>` output into a canonical SourceDisc."""
    disc_title = ""
    titles_raw: dict[int, dict[int, str]] = defaultdict(dict)
    streams_raw: dict[tuple[int, int], _StreamState] = defaultdict(_StreamState)

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("CINFO:"):
            mc = _CINFO_RE.match(line)
            if mc and int(mc.group(1)) in _DISC_TITLE_ATTRS and not disc_title:
                disc_title = mc.group(3)
            continue

        if line.startswith("TINFO:"):
            mt = _TINFO_RE.match(line)
            if mt:
                titles_raw[int(mt.group(1))][int(mt.group(2))] = mt.group(4)
            continue

        if line.startswith("SINFO:"):
            ms = _SINFO_RE.match(line)
            if not ms:
                continue
            tid = int(ms.group(1))
            sid = int(ms.group(2))
            attr_id = int(ms.group(3))
            code_id = int(ms.group(4))
            val = ms.group(5)
            state = streams_raw[(tid, sid)]
            if attr_id == SInfoAttr.STREAM_TYPE and (
                code_id == MakeMkvCode.STREAM_TYPE_AUDIO or val.lower() == "audio"
            ):
                state.is_audio = True
            elif attr_id == SInfoAttr.LANG_CODE and val:
                state.lang_code = val.lower()

    tracks: list[SourceTrack] = []
    for tid in sorted(titles_raw):
        info = titles_raw[tid]
        duration_sec = parse_duration_seconds(info.get(TInfoAttr.DURATION, "0:00:00"))

        raw_exact_bytes = info.get(TInfoAttr.DISK_SIZE_BYTES, "")
        size_bytes = (
            int(raw_exact_bytes)
            if raw_exact_bytes.isdigit()
            else parse_size_bytes(info.get(TInfoAttr.DISK_SIZE_HUMAN, ""))
        )

        source_file = info.get(TInfoAttr.SOURCE_FILE, "")
        segment_map_raw = info.get(TInfoAttr.SEGMENT_MAP, "")
        out_name = info.get(TInfoAttr.OUTPUT_FILENAME, f"title_t{tid:02d}.mkv")

        audio_langs = tuple(
            st.lang_code
            for (s_tid, _), st in sorted(streams_raw.items())
            if s_tid == tid and st.is_audio and st.lang_code
        )

        ext = Path(out_name).suffix or ".mkv"
        tracks.append(
            SourceTrack(
                track_id=f"{tid:02d}",
                index=tid,
                source_name=source_file or out_name,
                duration_sec=duration_sec,
                size_bytes=size_bytes,
                audio_languages=audio_langs,
                container_ext=ext,
                match_keys=build_stream_match_keys(source_file, segment_map_raw),
                native_handle=MakeMkvTrackHandle(tid=tid, output_filename=out_name),
            )
        )

    effective_drive = drive or OpticalDrive(
        drive_code="",
        mount_path=Path("."),
        device_name="",
        disc_label=disc_title,
    )
    return SourceDisc(
        label=disc_title or effective_drive.disc_label,
        drive=effective_drive,
        tracks=tuple(tracks),
    )


@dataclass(frozen=True, slots=True)
class MakeMkvProgressLine:
    """Parsed robot-mode progress or message line from `makemkvcon -r --progress=-stdout`."""

    kind: str  # "prgc" | "prgt" | "prgv" | "msg"
    text: str = ""
    current_pct: float = 0.0
    total_pct: float = 0.0


def parse_makemkv_progress_line(raw_line: str) -> MakeMkvProgressLine | None:
    """Parse a single line of MakeMKV `-r --progress=-stdout` output, if recognized."""
    line = raw_line.strip()
    if not line:
        return None

    if m := _PRGV_RE.match(line):
        cur, total, max_val = int(m.group(1)), int(m.group(2)), int(m.group(3))
        denom = max_val if max_val > 0 else 65536
        cur_pct = min(100.0, max(0.0, (cur / denom) * 100.0))
        tot_pct = min(100.0, max(0.0, (total / denom) * 100.0))
        return MakeMkvProgressLine(kind="prgv", current_pct=cur_pct, total_pct=tot_pct)

    if m := _PRGC_RE.match(line):
        return MakeMkvProgressLine(kind="prgc", text=m.group(3).strip())

    if m := _PRGT_RE.match(line):
        return MakeMkvProgressLine(kind="prgt", text=m.group(3).strip())

    if m := _MSG_RE.match(line):
        code = int(m.group(1))
        if code == 1005:
            return None
        text = m.group(3).strip()
        if text:
            return MakeMkvProgressLine(kind="msg", text=text)

    return None


def is_device_read_error_message(text: str) -> bool:
    """Return True when a MakeMKV message reports an optical drive / disc-surface read error."""
    upper = text.upper()
    return any(marker in upper for marker in _DEVICE_ERROR_MARKERS)


def extract_failing_stream(text: str) -> str | None:
    """Extract the disc stream filename (e.g. `00153.m2ts`) from a MakeMKV read-error message."""
    m = _WHILE_READING_RE.search(text)
    if not m:
        return None
    target = m.group(1).strip()
    if not target or target.startswith("\\") or target.lower().startswith("/device/"):
        return None
    return target.rsplit("/", 1)[-1] or target
