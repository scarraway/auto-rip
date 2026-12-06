"""Pure Plex naming rules, folder tag matching, and Plex Media Scanner output parsers."""
from __future__ import annotations

import re
from typing import Final

from riputils.domain.catalog import ExternalIds, ExtraCategory

_ILLEGAL_CHARS_RE: Final[re.Pattern[str]] = re.compile(r'[*?"<>|]')
_WHITESPACE_RE: Final[re.Pattern[str]] = re.compile(r"\s+")
_SECTION_LINE_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(\d+)\s*:\s*(.+?)\s*$")
_VIDEO_EXTENSIONS: Final[frozenset[str]] = frozenset({".mkv", ".mp4", ".m4v", ".avi", ".ts"})

_EXTRA_SUBFOLDER_BY_CATEGORY: Final[dict[ExtraCategory, str]] = {
    ExtraCategory.DELETED_SCENES: "Deleted Scenes",
    ExtraCategory.BEHIND_THE_SCENES: "Behind The Scenes",
    ExtraCategory.TRAILERS: "Trailers",
    ExtraCategory.INTERVIEWS: "Interviews",
    ExtraCategory.SHORTS: "Shorts",
    ExtraCategory.FEATURETTES: "Featurettes",
}


def sanitize_filename(name: str) -> str:
    """Sanitize a media or episode title into a cross-platform filesystem-safe name."""
    cleaned = name.replace(":", " -").replace("/", "-").replace("\\", "-")
    cleaned = _ILLEGAL_CHARS_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned.rstrip(". ")


def format_work_base_name(title: str, year: int | None) -> str:
    """Format 'Title (Year)' or 'Title' with Plex-safe sanitization."""
    safe_title = sanitize_filename(title)
    return f"{safe_title} ({year})" if year else safe_title


def matches_existing_work_folder(entry_name: str, base_name: str) -> bool:
    """Return True if a library directory matches 'Title (Year)' or 'Title (Year) {provider-id}'."""
    low_entry = entry_name.lower()
    low_base = base_name.lower()
    return low_entry == low_base or low_entry.startswith(low_base + " {")


def format_new_work_folder_name(
    base_name: str,
    external_ids: ExternalIds,
    *,
    is_series: bool,
) -> str:
    """Format a new Plex folder name including `{tvdb-...}` or `{tmdb-...}` edition tags when available."""
    tvdb = external_ids.get("tvdb")
    tmdb = external_ids.get("tmdb")
    if is_series and tvdb:
        return f"{base_name} {{tvdb-{tvdb}}}"
    if tmdb:
        return f"{base_name} {{tmdb-{tmdb}}}"
    return base_name


def plex_extra_subfolder(
    extra_title: str,
    duration_sec: int,
    *,
    is_series: bool,
    category_hint: ExtraCategory | None = None,
) -> str:
    """Map an extra feature to Plex's local media asset subfolder names."""
    low = extra_title.lower()
    if "deleted" in low:
        return "Deleted Scenes"
    if "behind the scenes" in low or "making of" in low:
        return "Behind The Scenes"
    if "trailer" in low:
        return "Trailers"
    if "interview" in low:
        return "Interviews"
    if is_series and duration_sec < 300:
        return "Shorts"
    if category_hint is not None and category_hint != ExtraCategory.SHORTS:
        return _EXTRA_SUBFOLDER_BY_CATEGORY[category_hint]
    return "Featurettes"


def format_episode_filename(
    base_name: str | None,
    season: int,
    episode: int,
    episode_title: str | None = None,
    ext: str = ".mkv",
) -> str:
    """Format a Plex-compliant episode filename (`Show (Year) - sXXeYY - Title.ext`)."""
    suffix = ext if ext.startswith(".") else f".{ext}"
    ep_code = f"s{season:02d}e{episode:02d}"
    parts: list[str] = []
    if base_name:
        parts.append(base_name)
    parts.append(ep_code)
    if episode_title:
        parts.append(sanitize_filename(episode_title))
    return " - ".join(parts) + suffix


def find_matching_episode_filename(
    existing_filenames: list[str] | tuple[str, ...],
    season: int,
    episode: int,
) -> str | None:
    """Find an existing video filename in a season folder matching `sXXeYY` regardless of title spelling."""
    ep_pattern = re.compile(rf"(?<![a-z0-9])s0*{season}e0*{episode}(?![0-9])", re.IGNORECASE)
    for fname in sorted(existing_filenames):
        dot_idx = fname.rfind(".")
        ext = fname[dot_idx:].lower() if dot_idx != -1 else ""
        if ext not in _VIDEO_EXTENSIONS:
            continue
        if ep_pattern.search(fname):
            return fname
    return None


def parse_plex_sections(stdout: str) -> dict[str, int]:
    """Parse `Plex Media Scanner --list` output into `{section_name: section_id}`."""
    sections: dict[str, int] = {}
    for line in stdout.splitlines():
        m = _SECTION_LINE_RE.match(line)
        if m:
            sections[m.group(2).strip()] = int(m.group(1))
    return sections
