"""Configuration and executable discovery for riputils."""
from __future__ import annotations

import os
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

MAKEMKV_NAMES = ("makemkvcon64", "makemkvcon")
MAKEMKV_FALLBACKS = (
    r"C:\Program Files (x86)\MakeMKV\makemkvcon64.exe",
    r"C:\Program Files\MakeMKV\makemkvcon64.exe",
    r"C:\Program Files (x86)\MakeMKV\makemkvcon.exe",
    "/Applications/MakeMKV.app/Contents/MacOS/makemkvcon",
    "/usr/bin/makemkvcon",
)
PLEX_SCANNER_FALLBACKS = (
    r"C:\Program Files\Plex\Plex Media Server\Plex Media Scanner.exe",
    r"C:\Program Files (x86)\Plex\Plex Media Server\Plex Media Scanner.exe",
    "/Applications/Plex Media Server.app/Contents/MacOS/Plex Media Scanner",
    "/usr/lib/plexmediaserver/Plex Media Scanner",
)
PLEX_TRANSCODER_FALLBACKS = (
    r"C:\Program Files\Plex\Plex Media Server\Plex Transcoder.exe",
    r"C:\Program Files (x86)\Plex\Plex Media Server\Plex Transcoder.exe",
    "/Applications/Plex Media Server.app/Contents/MacOS/Plex Transcoder",
    "/usr/lib/plexmediaserver/Plex Transcoder",
)


def find_executable(
    configured: str | None,
    env_var: str,
    names: tuple[str, ...],
    fallbacks: tuple[str, ...],
) -> str | None:
    """Resolve an external tool path via config, env var, PATH, or OS install locations."""
    for candidate in (configured, os.environ.get(env_var)):
        if candidate and Path(candidate).exists():
            return str(candidate)
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for candidate in fallbacks:
        if Path(candidate).exists():
            return candidate
    return None


@dataclass
class RipConfig:
    """Resolved runtime configuration for ripping and Plex organization."""

    tv_root: Path
    movie_root: Path
    staging_dir: Path
    cache_dir: Path
    makemkv_exe: str | None
    plex_scanner_exe: str | None
    plex_transcoder_exe: str | None
    tv_library_name: str = "TV Shows"
    movie_library_name: str = "Movies"
    tv_section_id: int | None = None
    movie_section_id: int | None = None
    preferred_language: str = "eng"
    include_extras: bool = True
    skip_alt_audio_dupes: bool = True
    per_title_skip_threshold_mb: float = 1500.0


def load_config(
    repo_root: Path,
    config_path: Path | None = None,
    overrides: dict | None = None,
) -> RipConfig:
    """Load config with precedence: CLI overrides > env vars > config.toml > defaults."""
    overrides = overrides or {}
    cfg_file = config_path or (
        Path(os.environ["RIPUTILS_CONFIG"])
        if os.environ.get("RIPUTILS_CONFIG")
        else repo_root / "config.toml"
    )

    raw: dict = {}
    if cfg_file.is_file():
        with cfg_file.open("rb") as f:
            raw = tomllib.load(f)

    paths_sec = raw.get("paths", {})
    tools_sec = raw.get("tools", {})
    plex_sec = raw.get("plex", {})
    rip_sec = raw.get("ripping", {})

    def pick_path(key: str, env_key: str, default_rel: Path) -> Path:
        val = overrides.get(key) or os.environ.get(env_key) or paths_sec.get(key)
        return Path(val).expanduser() if val else default_rel

    # Default media roots look at parent directory (e.g. <MediaRoot>/TV Shows) or cwd
    parent_tv = repo_root.parent / "TV Shows"
    parent_movies = repo_root.parent / "Movies"
    default_tv = parent_tv if parent_tv.is_dir() else (Path.cwd() / "TV Shows")
    default_movies = parent_movies if parent_movies.is_dir() else (Path.cwd() / "Movies")

    tv_root = pick_path("tv_root", "RIPUTILS_TV_ROOT", default_tv)
    movie_root = pick_path("movie_root", "RIPUTILS_MOVIE_ROOT", default_movies)
    staging_dir = pick_path("staging_dir", "RIPUTILS_STAGING_DIR", repo_root / "_staging")
    cache_dir = pick_path("cache_dir", "RIPUTILS_CACHE_DIR", repo_root / "_cache")

    makemkv_exe = find_executable(
        overrides.get("makemkv") or tools_sec.get("makemkv"),
        "RIPUTILS_MAKEMKV",
        MAKEMKV_NAMES,
        MAKEMKV_FALLBACKS,
    )
    plex_scanner_exe = find_executable(
        overrides.get("plex_scanner") or tools_sec.get("plex_scanner"),
        "RIPUTILS_PLEX_SCANNER",
        ("Plex Media Scanner",),
        PLEX_SCANNER_FALLBACKS,
    )
    plex_transcoder_exe = find_executable(
        overrides.get("plex_transcoder") or tools_sec.get("plex_transcoder"),
        "RIPUTILS_PLEX_TRANSCODER",
        ("Plex Transcoder", "ffmpeg"),
        PLEX_TRANSCODER_FALLBACKS,
    )

    tv_sec_id = overrides.get("tv_section_id") or plex_sec.get("tv_section_id")
    movie_sec_id = overrides.get("movie_section_id") or plex_sec.get("movie_section_id")

    return RipConfig(
        tv_root=tv_root,
        movie_root=movie_root,
        staging_dir=staging_dir,
        cache_dir=cache_dir,
        makemkv_exe=makemkv_exe,
        plex_scanner_exe=plex_scanner_exe,
        plex_transcoder_exe=plex_transcoder_exe,
        tv_library_name=plex_sec.get("tv_library_name", "TV Shows"),
        movie_library_name=plex_sec.get("movie_library_name", "Movies"),
        tv_section_id=int(tv_sec_id) if tv_sec_id is not None else None,
        movie_section_id=int(movie_sec_id) if movie_sec_id is not None else None,
        preferred_language=overrides.get("preferred_language") or rip_sec.get("preferred_language", "eng"),
        include_extras=bool(
            overrides["include_extras"]
            if overrides.get("include_extras") is not None
            else rip_sec.get("include_extras", True)
        ),
        skip_alt_audio_dupes=bool(
            overrides["skip_alt_audio_dupes"]
            if overrides.get("skip_alt_audio_dupes") is not None
            else rip_sec.get("skip_alt_audio_dupes", True)
        ),
        per_title_skip_threshold_mb=float(rip_sec.get("per_title_skip_threshold_mb", 1500.0)),
    )
