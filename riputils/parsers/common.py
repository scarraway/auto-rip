"""Shared pure parsing helpers for durations, byte sizes, episode ranges, paths, and text."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Final

from riputils.domain.catalog import EpisodeSpec
from riputils.domain.source import MatchKey, SegmentMapKey, SourceFileKey

_SIZE_RE: Final[re.Pattern[str]] = re.compile(r"^\s*([\d.]+)\s*(TB|GB|MB|KB|B)\s*$", re.IGNORECASE)
_RANGE_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*(\d+)\s*[-\u2013\u2014,]\s*(\d+)(?:\s*[-\u2013\u2014,]\s*\d+)*\s*$"
)
_HTML_TAG_RE: Final[re.Pattern[str]] = re.compile(r"<[^>]+>")
_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")

_UNIT_MULTIPLIERS: Final[dict[str, int]] = {
    "B": 1,
    "KB": 1024,
    "MB": 1024**2,
    "GB": 1024**3,
    "TB": 1024**4,
}


def parse_duration_seconds(raw: str | None) -> int:
    """Parse 'H:MM:SS', 'M:SS', or 'SS' strings into integer seconds."""
    if not raw or not raw.strip():
        return 0
    cleaned = raw.strip().split(".")[0]
    parts = cleaned.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 1:
        return nums[0]
    return 0


def format_duration(seconds: int) -> str:
    """Format integer seconds into 'H:MM:SS'."""
    sec = max(0, seconds)
    hours, rem = divmod(sec, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"


def parse_size_bytes(raw: str | None) -> int:
    """Parse human-readable size strings (e.g. '1.6 GB', '61 MB') into integer bytes."""
    if not raw:
        return 0
    m = _SIZE_RE.match(raw)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    return int(val * _UNIT_MULTIPLIERS[unit])


def parse_size_mb(raw: str | None) -> float:
    """Parse human-readable size strings into floating-point megabytes (MiB)."""
    return parse_size_bytes(raw) / (1024.0 * 1024.0)


def format_size_human(size_bytes: int) -> str:
    """Format byte counts into compact human-readable strings (e.g. '1.6 GB', '61.0 MB')."""
    if size_bytes <= 0:
        return "0 MB"
    gb = size_bytes / (1024.0**3)
    if gb >= 1.0:
        return f"{gb:.1f} GB"
    mb = size_bytes / (1024.0**2)
    if mb >= 1.0:
        return f"{mb:.1f} MB"
    kb = size_bytes / 1024.0
    return f"{kb:.0f} KB"


def _parse_int_or_range(val: object) -> tuple[int | None, int | None]:
    """Return (start, end) where end is set when val represents a multi-item range."""
    if val is None:
        return 0, None
    s = str(val).strip()
    if not s:
        return 0, None
    if s.isdigit():
        return int(s), None
    m = _RANGE_RE.match(s)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None, None


def parse_episode_spec(season_raw: object, episode_raw: object) -> EpisodeSpec:
    """Parse raw season and episode tokens into a structured EpisodeSpec."""
    season_start, season_end = _parse_int_or_range(season_raw)
    ep_start, ep_end = _parse_int_or_range(episode_raw)

    raw_label = str(episode_raw or season_raw or "").strip()
    if season_start is None or season_end is not None:
        return EpisodeSpec(season=0, episode=None, end_episode=None, raw_text=raw_label)

    return EpisodeSpec(
        season=season_start,
        episode=ep_start,
        end_episode=ep_end,
        raw_text=raw_label,
    )


def normalize_segment_map(raw: str | None) -> tuple[str, ...]:
    """Normalize comma-separated segment maps ('29' or '2, 3, 4') into clean tuples."""
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def build_stream_match_keys(source_file: str | None, segment_map_raw: str | None) -> tuple[MatchKey, ...]:
    """Build ordered MatchKeys from a playlist/stream filename and segment map."""
    sf = (source_file or "").strip().lower()
    if not sf:
        return ()
    segs = normalize_segment_map(segment_map_raw)
    keys: list[MatchKey] = [SegmentMapKey(source_file=sf, segments=segs)]
    keys.append(SourceFileKey(source_file=sf))
    return tuple(keys)


def normalize_drive_spec(raw: str | Path) -> tuple[str, Path]:
    """Normalize a Windows drive letter ('d:' / 'D:\\') or POSIX mount path into (code, Path)."""
    s = str(raw).strip()
    stripped = s.rstrip("\\/")
    if len(stripped) == 2 and stripped[1] == ":" and stripped[0].isalpha():
        code = stripped.upper()
        return code, Path(code + "\\")
    path = Path(s)
    return stripped or s, path


def strip_html_tags(raw: str | None) -> str:
    """Remove HTML markup tags and collapse runs of whitespace."""
    if not raw:
        return ""
    without_tags = _HTML_TAG_RE.sub(" ", raw)
    return _WHITESPACE_RE.sub(" ", without_tags).strip()
