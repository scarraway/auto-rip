"""Typed runtime configuration, executable discovery, and default AdapterRegistry wiring."""
from __future__ import annotations

import os
import shutil
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from riputils.adapters.drives import (
    CompositeDriveDetector,
    MakeMkvDriveDetector,
    WindowsCdromDriveDetector,
)
from riputils.adapters.identifiers.discdb_hash import TheDiscDbHashIdentifier
from riputils.adapters.identifiers.musicbrainz_discid import MusicBrainzDiscIdIdentifier
from riputils.adapters.libraries.plex import PlexLibraryAdapter
from riputils.adapters.matchers.pgs_winrt_ocr import PgsWinRtOcrMatcher
from riputils.adapters.metadata.cinemeta import CinemetaMetadataProvider
from riputils.adapters.metadata.musicbrainz import MusicBrainzMetadataProvider
from riputils.adapters.metadata.thediscdb import TheDiscDbMetadataProvider
from riputils.adapters.registry import AdapterRegistry
from riputils.adapters.rippers.eac import EacRipperAdapter
from riputils.adapters.rippers.makemkv import MakeMkvRipperAdapter
from riputils.domain.plan import SelectionPolicy
from riputils.parsers.eac import normalize_audio_format
from riputils.ports.protocols import DriveDetectorPort

MAKEMKV_NAMES: Final[tuple[str, ...]] = ("makemkvcon64", "makemkvcon")
MAKEMKV_FALLBACKS: Final[tuple[str, ...]] = (
    r"C:\Program Files (x86)\MakeMKV\makemkvcon64.exe",
    r"C:\Program Files\MakeMKV\makemkvcon64.exe",
    r"C:\Program Files (x86)\MakeMKV\makemkvcon.exe",
    "/Applications/MakeMKV.app/Contents/MacOS/makemkvcon",
    "/usr/bin/makemkvcon",
)
EAC_FALLBACKS: Final[tuple[str, ...]] = (
    r"C:\Program Files (x86)\Exact Audio Copy\EAC.exe",
    r"C:\Program Files\Exact Audio Copy\EAC.exe",
)
METAFLAC_FALLBACKS: Final[tuple[str, ...]] = (
    r"C:\Program Files (x86)\Exact Audio Copy\Flac\metaflac.exe",
    r"C:\Program Files\Exact Audio Copy\Flac\metaflac.exe",
)
PLEX_SCANNER_FALLBACKS: Final[tuple[str, ...]] = (
    r"C:\Program Files\Plex\Plex Media Server\Plex Media Scanner.exe",
    r"C:\Program Files (x86)\Plex\Plex Media Server\Plex Media Scanner.exe",
    "/Applications/Plex Media Server.app/Contents/MacOS/Plex Media Scanner",
    "/usr/lib/plexmediaserver/Plex Media Scanner",
)
PLEX_TRANSCODER_FALLBACKS: Final[tuple[str, ...]] = (
    r"C:\Program Files\Plex\Plex Media Server\Plex Transcoder.exe",
    r"C:\Program Files (x86)\Plex\Plex Media Server\Plex Transcoder.exe",
    "/Applications/Plex Media Server.app/Contents/MacOS/Plex Transcoder",
    "/usr/lib/plexmediaserver/Plex Transcoder",
)


def find_executable(
    configured: str | Path | None,
    env_var: str,
    names: tuple[str, ...],
    fallbacks: tuple[str, ...],
) -> str | None:
    """Resolve an external tool path via explicit config, env var, PATH, or OS fallbacks."""
    for candidate in (str(configured) if configured else None, os.environ.get(env_var)):
        if candidate and Path(candidate).exists():
            return candidate
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for fallback in fallbacks:
        if Path(fallback).exists():
            return fallback
    return None


@dataclass(frozen=True, slots=True)
class AdapterNamesConfig:
    """Configured adapter keys from `[adapters]` in `config.toml` (supports `'auto'`)."""

    identifier: str = "auto"
    metadata: str | tuple[str, ...] = "auto"
    ripper: str = "auto"
    library: str = "plex"
    matcher: str = "pgs_winrt_ocr"


@dataclass(frozen=True, slots=True)
class ConfigOverrides:
    """Strongly-typed CLI / programmatic configuration overrides."""

    tv_root: Path | None = None
    movie_root: Path | None = None
    music_root: Path | None = None
    staging_dir: Path | None = None
    cache_dir: Path | None = None
    makemkv: str | None = None
    eac: str | None = None
    plex_scanner: str | None = None
    plex_transcoder: str | None = None
    tv_section_id: int | None = None
    movie_section_id: int | None = None
    preferred_language: str | None = None
    include_extras: bool | None = None
    skip_alt_audio_dupes: bool | None = None
    audio_format: str | None = None
    eac_profile: str | None = None
    keep_eac_log: bool | None = None
    ripper_adapter: str | None = None
    library_adapter: str | None = None


@dataclass(frozen=True, slots=True)
class RipConfig:
    """Resolved immutable runtime configuration."""

    tv_root: Path
    movie_root: Path
    staging_dir: Path
    cache_dir: Path
    makemkv_exe: str | None
    plex_scanner_exe: str | None
    plex_transcoder_exe: str | None
    eac_exe: str | None = None
    metaflac_exe: str | None = None
    music_root: Path | None = None
    tv_library_name: str = "TV Shows"
    movie_library_name: str = "Movies"
    music_library_name: str = "Music"
    tv_section_id: int | None = None
    movie_section_id: int | None = None
    music_section_id: int | None = None
    preferred_language: str = "eng"
    include_extras: bool = True
    skip_alt_audio_dupes: bool = True
    per_title_skip_threshold_mb: float = 1500.0
    device_error_threshold: int = 10
    audio_format: str = "flac"
    eac_profile: str | None = None
    keep_eac_log: bool = True
    adapters: AdapterNamesConfig = field(default_factory=AdapterNamesConfig)

    @property
    def selection_policy(self) -> SelectionPolicy:
        return SelectionPolicy(
            preferred_language=self.preferred_language,
            include_extras=self.include_extras,
            skip_alt_audio_dupes=self.skip_alt_audio_dupes,
            skip_existing=True,
        )


def _as_section(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    sec = raw.get(key)
    return sec if isinstance(sec, Mapping) else {}


def _as_optional_int(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, int):
        return val
    s = str(val).strip()
    return int(s) if s.isdigit() else None


def _parse_metadata_adapters(raw: Any, env_val: str | None) -> str | tuple[str, ...]:
    source: Any = env_val if env_val is not None and env_val.strip() else raw
    if isinstance(source, (list, tuple)):
        items = tuple(str(item).strip() for item in source if str(item).strip())
        return items or "auto"
    if isinstance(source, str):
        parts = tuple(part.strip() for part in source.split(",") if part.strip())
        if not parts:
            return "auto"
        return parts[0] if len(parts) == 1 else parts
    return "auto"


def load_config(
    repo_root: Path,
    config_path: Path | None = None,
    overrides: ConfigOverrides | None = None,
) -> RipConfig:
    """Load config with precedence: ConfigOverrides > RIPUTILS_* env vars > config.toml > defaults."""
    ovr = overrides or ConfigOverrides()
    env_cfg = os.environ.get("RIPUTILS_CONFIG")
    cfg_file = config_path or (Path(env_cfg) if env_cfg else repo_root / "config.toml")

    raw: dict[str, Any] = {}
    if cfg_file.is_file():
        with cfg_file.open("rb") as fh:
            raw = tomllib.load(fh)

    paths_sec = _as_section(raw, "paths")
    tools_sec = _as_section(raw, "tools")
    plex_sec = _as_section(raw, "plex")
    rip_sec = _as_section(raw, "ripping")
    audio_sec = _as_section(raw, "audio")
    adapters_sec = _as_section(raw, "adapters")

    def resolve_path(override_val: Path | None, toml_key: str, env_key: str, default: Path) -> Path:
        if override_val is not None:
            return override_val.expanduser()
        env_val = os.environ.get(env_key)
        if env_val:
            return Path(env_val).expanduser()
        toml_val = paths_sec.get(toml_key)
        if isinstance(toml_val, str) and toml_val.strip():
            return Path(toml_val).expanduser()
        return default

    def resolve_optional_path(
        override_val: Path | None,
        toml_key: str,
        env_key: str,
    ) -> Path | None:
        if override_val is not None:
            return override_val.expanduser()
        env_val = os.environ.get(env_key)
        if env_val:
            return Path(env_val).expanduser()
        toml_val = paths_sec.get(toml_key)
        if isinstance(toml_val, str) and toml_val.strip():
            return Path(toml_val).expanduser()
        return None

    parent_tv = repo_root.parent / "TV Shows"
    parent_movies = repo_root.parent / "Movies"
    default_tv = parent_tv if parent_tv.is_dir() else (Path.cwd() / "TV Shows")
    default_movies = parent_movies if parent_movies.is_dir() else (Path.cwd() / "Movies")

    tv_root = resolve_path(ovr.tv_root, "tv_root", "RIPUTILS_TV_ROOT", default_tv)
    movie_root = resolve_path(ovr.movie_root, "movie_root", "RIPUTILS_MOVIE_ROOT", default_movies)
    music_root = resolve_optional_path(ovr.music_root, "music_root", "RIPUTILS_MUSIC_ROOT")
    staging_dir = resolve_path(ovr.staging_dir, "staging_dir", "RIPUTILS_STAGING_DIR", repo_root / "_staging")
    cache_dir = resolve_path(ovr.cache_dir, "cache_dir", "RIPUTILS_CACHE_DIR", repo_root / "_cache")

    makemkv_exe = find_executable(
        ovr.makemkv or (str(tools_sec["makemkv"]) if tools_sec.get("makemkv") else None),
        "RIPUTILS_MAKEMKV",
        MAKEMKV_NAMES,
        MAKEMKV_FALLBACKS,
    )
    eac_exe = find_executable(
        ovr.eac or (str(tools_sec["eac"]) if tools_sec.get("eac") else None),
        "RIPUTILS_EAC",
        ("EAC", "eac"),
        EAC_FALLBACKS,
    )
    metaflac_exe = find_executable(
        str(tools_sec["metaflac"]) if tools_sec.get("metaflac") else None,
        "RIPUTILS_METAFLAC",
        ("metaflac",),
        METAFLAC_FALLBACKS,
    )
    plex_scanner_exe = find_executable(
        ovr.plex_scanner or (str(tools_sec["plex_scanner"]) if tools_sec.get("plex_scanner") else None),
        "RIPUTILS_PLEX_SCANNER",
        ("Plex Media Scanner",),
        PLEX_SCANNER_FALLBACKS,
    )
    plex_transcoder_exe = find_executable(
        ovr.plex_transcoder
        or (str(tools_sec["plex_transcoder"]) if tools_sec.get("plex_transcoder") else None),
        "RIPUTILS_PLEX_TRANSCODER",
        ("Plex Transcoder", "ffmpeg"),
        PLEX_TRANSCODER_FALLBACKS,
    )

    adapters_cfg = AdapterNamesConfig(
        identifier=str(adapters_sec.get("identifier", "auto")),
        metadata=_parse_metadata_adapters(
            adapters_sec.get("metadata", "auto"),
            os.environ.get("RIPUTILS_METADATA_PROVIDERS"),
        ),
        ripper=ovr.ripper_adapter or str(adapters_sec.get("ripper", "auto")),
        library=ovr.library_adapter or str(adapters_sec.get("library", "plex")),
        matcher=str(adapters_sec.get("matcher", "pgs_winrt_ocr")),
    )

    pref_lang = ovr.preferred_language or str(rip_sec.get("preferred_language", "eng"))
    inc_extras = (
        ovr.include_extras
        if ovr.include_extras is not None
        else bool(rip_sec.get("include_extras", True))
    )
    skip_alt = (
        ovr.skip_alt_audio_dupes
        if ovr.skip_alt_audio_dupes is not None
        else bool(rip_sec.get("skip_alt_audio_dupes", True))
    )
    raw_threshold = rip_sec.get("per_title_skip_threshold_mb", 1500.0)
    threshold_mb = float(raw_threshold) if isinstance(raw_threshold, int | float | str) else 1500.0

    env_err_thresh = os.environ.get("RIPUTILS_DEVICE_ERROR_THRESHOLD")
    raw_err_thresh = env_err_thresh if env_err_thresh is not None else rip_sec.get("device_error_threshold", 10)
    try:
        device_error_threshold = max(0, int(raw_err_thresh))
    except (TypeError, ValueError):
        device_error_threshold = 10

    raw_audio_fmt = ovr.audio_format or audio_sec.get("audio_format") or rip_sec.get("audio_format") or "flac"
    audio_format, _ = normalize_audio_format(str(raw_audio_fmt))
    raw_eac_profile = ovr.eac_profile or audio_sec.get("eac_profile") or rip_sec.get("eac_profile")
    eac_profile = str(raw_eac_profile).strip() if raw_eac_profile and str(raw_eac_profile).strip() else None
    keep_eac_log = (
        ovr.keep_eac_log
        if ovr.keep_eac_log is not None
        else bool(audio_sec.get("keep_eac_log", rip_sec.get("keep_eac_log", True)))
    )

    return RipConfig(
        tv_root=tv_root,
        movie_root=movie_root,
        music_root=music_root,
        staging_dir=staging_dir,
        cache_dir=cache_dir,
        makemkv_exe=makemkv_exe,
        eac_exe=eac_exe,
        metaflac_exe=metaflac_exe,
        plex_scanner_exe=plex_scanner_exe,
        plex_transcoder_exe=plex_transcoder_exe,
        tv_library_name=str(plex_sec.get("tv_library_name", "TV Shows")),
        movie_library_name=str(plex_sec.get("movie_library_name", "Movies")),
        music_library_name=str(plex_sec.get("music_library_name", "Music")),
        tv_section_id=ovr.tv_section_id or _as_optional_int(plex_sec.get("tv_section_id")),
        movie_section_id=ovr.movie_section_id or _as_optional_int(plex_sec.get("movie_section_id")),
        music_section_id=_as_optional_int(plex_sec.get("music_section_id")),
        preferred_language=pref_lang,
        include_extras=inc_extras,
        skip_alt_audio_dupes=skip_alt,
        per_title_skip_threshold_mb=threshold_mb,
        device_error_threshold=device_error_threshold,
        audio_format=audio_format,
        eac_profile=eac_profile,
        keep_eac_log=keep_eac_log,
        adapters=adapters_cfg,
    )


def build_default_registry(cfg: RipConfig) -> AdapterRegistry:
    """Construct an AdapterRegistry populated with built-in adapters configured from `cfg`."""
    detectors: list[DriveDetectorPort] = []
    if cfg.makemkv_exe:
        detectors.append(MakeMkvDriveDetector(cfg.makemkv_exe))
    detectors.append(WindowsCdromDriveDetector())

    def make_makemkv_ripper() -> MakeMkvRipperAdapter:
        if not cfg.makemkv_exe:
            raise RuntimeError(
                "MakeMKV CLI (makemkvcon64 / makemkvcon) not found. "
                "Configure it in config.toml [tools] or pass --makemkv."
            )
        return MakeMkvRipperAdapter(
            cfg.makemkv_exe,
            per_title_skip_threshold_mb=cfg.per_title_skip_threshold_mb,
            device_error_threshold=cfg.device_error_threshold,
        )

    def make_eac_ripper() -> EacRipperAdapter:
        if not cfg.eac_exe:
            raise RuntimeError(
                "Exact Audio Copy (EAC.exe) not found. "
                "Configure it in config.toml [tools] eac or pass --eac."
            )
        return EacRipperAdapter(
            cfg.eac_exe,
            audio_format=cfg.audio_format,
            eac_profile=cfg.eac_profile,
        )

    return AdapterRegistry(
        drive_detector=CompositeDriveDetector(detectors),
        identifiers={
            "thediscdb_hash": TheDiscDbHashIdentifier,
            "musicbrainz_discid": MusicBrainzDiscIdIdentifier,
        },
        metadata_providers={
            "thediscdb": lambda: TheDiscDbMetadataProvider(cache_dir=cfg.cache_dir),
            "cinemeta": CinemetaMetadataProvider,
            "musicbrainz": lambda: MusicBrainzMetadataProvider(cache_dir=cfg.cache_dir),
        },
        rippers={
            "makemkv": make_makemkv_ripper,
            "eac": make_eac_ripper,
        },
        libraries={
            "plex": lambda: PlexLibraryAdapter(
                tv_root=cfg.tv_root,
                movie_root=cfg.movie_root,
                music_root=cfg.music_root,
                plex_scanner_exe=cfg.plex_scanner_exe,
                metaflac_exe=cfg.metaflac_exe,
                tv_library_name=cfg.tv_library_name,
                movie_library_name=cfg.movie_library_name,
                music_library_name=cfg.music_library_name,
                tv_section_id=cfg.tv_section_id,
                movie_section_id=cfg.movie_section_id,
                music_section_id=cfg.music_section_id,
            ),
        },
        matchers={
            "pgs_winrt_ocr": lambda: PgsWinRtOcrMatcher(transcoder_exe=cfg.plex_transcoder_exe),
        },
        default_identifier=cfg.adapters.identifier,
        default_metadata=cfg.adapters.metadata,
        default_ripper=cfg.adapters.ripper,
        default_library=cfg.adapters.library,
        default_matcher=cfg.adapters.matcher,
    )
