"""Plex naming conventions, library folder resolution, and Plex Media Scanner integration."""
from __future__ import annotations

import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path

from .config import RipConfig


def sanitize_filename(name: str) -> str:
    name = name.replace(":", " -").replace("/", "-").replace("\\", "-")
    name = re.sub(r'[*?"<>|]', "", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name.rstrip(". ")


def resolve_library_target(media: dict, cfg: RipConfig) -> tuple[Path, str, bool]:
    """Find an existing matching folder in TV/Movie root or build a Plex-standard one."""
    title = sanitize_filename(media["title"])
    year = media.get("year")
    mtype = (media.get("type") or "").lower()
    ext = media.get("externalids") or {}

    is_series = mtype == "series"
    lib_root = cfg.tv_root if is_series else cfg.movie_root

    base_name = f"{title} ({year})" if year else title
    if lib_root.is_dir():
        for entry in lib_root.iterdir():
            if not entry.is_dir():
                continue
            ename = entry.name.lower()
            if ename == base_name.lower() or ename.startswith(base_name.lower() + " {"):
                return entry, base_name, is_series

    if ext.get("tvdb") and is_series:
        folder_name = f"{base_name} {{tvdb-{ext['tvdb']}}}"
    elif ext.get("tmdb"):
        folder_name = f"{base_name} {{tmdb-{ext['tmdb']}}}"
    else:
        folder_name = base_name
    return lib_root / folder_name, base_name, is_series


def extra_subfolder(extra_title: str, duration_sec: int, is_series: bool) -> str:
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
    return "Featurettes"


def _parse_single_int(val: object) -> int | None:
    if val is None or val == "":
        return 0
    s = str(val).strip()
    return int(s) if s.isdigit() else None


def match_tracks(
    mak_titles: list[dict],
    db_disc: dict,
    target_dir: Path,
    base_name: str,
    is_series: bool,
    preferred_lang: str = "eng",
    include_extras: bool = True,
) -> list[dict]:
    db_titles = db_disc.get("titles", [])
    by_exact = {}
    by_source = defaultdict(list)
    for dt in db_titles:
        sf = (dt.get("sourceFile") or "").lower()
        seg = (dt.get("segmentMap") or "").strip()
        by_exact[(sf, seg)] = dt
        if sf:
            by_source[sf].append(dt)

    paired = []
    for mt in mak_titles:
        sf = mt["source_file"].lower()
        seg = mt["segment_map"].strip()
        dt = by_exact.get((sf, seg))
        if not dt and sf in by_source and len(by_source[sf]) == 1:
            dt = by_source[sf][0]
        paired.append((mt, dt))

    has_any_preferred = any(
        preferred_lang in (
            mt["audio_langs"]
            or [tr["languageCode"] for tr in (dt.get("tracks") or []) if tr.get("type") == "Audio"]
        )
        for mt, dt in paired
        if dt and dt.get("item")
    )

    plan = []
    for mt, dt in paired:
        if not dt or not dt.get("item"):
            plan.append({**mt, "action": "SKIP", "reason": "No matched item (menu/bumper)", "dest": None})
            continue

        item = dt["item"]
        itype = item.get("type") or ""
        ititle = sanitize_filename(item.get("title") or "Untitled")
        langs = mt["audio_langs"] or [tr["languageCode"] for tr in (dt.get("tracks") or []) if tr.get("type") == "Audio"]

        if itype == "Episode":
            season = _parse_single_int(item.get("season"))
            ep = _parse_single_int(item.get("episode"))
            if season is None or ep is None:
                raw_ep = item.get("episode") or item.get("season")
                plan.append({**mt, "action": "SKIP", "reason": f"Episode range skipped ({raw_ep}): {ititle}", "dest": None})
                continue

        if preferred_lang not in langs and langs and has_any_preferred:
            dest = target_dir / "Other" / f"{ititle} ({','.join(sorted(set(langs)))} Audio).mkv"
            plan.append({**mt, "action": "ALT_AUDIO", "reason": f"Non-{preferred_lang} track", "dest": dest})
            continue

        if itype == "Episode":
            dest = target_dir / f"Season {season:02d}" / f"{base_name} - s{season:02d}e{ep:02d} - {ititle}.mkv"
            plan.append({**mt, "action": "RIP", "reason": f"s{season:02d}e{ep:02d} - {ititle}", "dest": dest})
        elif itype == "MainMovie":
            dest = target_dir / f"{target_dir.name}.mkv"
            plan.append({**mt, "action": "RIP", "reason": f"Main Movie: {ititle}", "dest": dest})
        elif itype == "Extra":
            if not include_extras:
                plan.append({**mt, "action": "SKIP", "reason": f"Extra skipped (--no-extras): {ititle}", "dest": None})
            else:
                sub = extra_subfolder(ititle, mt["duration_sec"], is_series)
                dest = target_dir / sub / f"{ititle}.mkv"
                plan.append({**mt, "action": "RIP", "reason": f"Extra ({sub}): {ititle}", "dest": dest})
        else:
            dest = target_dir / "Other" / f"{ititle}.mkv"
            plan.append({**mt, "action": "RIP", "reason": f"{itype}: {ititle}", "dest": dest})

    return plan


def list_plex_sections(scanner_exe: str) -> dict[str, int]:
    res = subprocess.run([scanner_exe, "--list"], capture_output=True, text=True, errors="ignore")
    sections: dict[str, int] = {}
    for line in res.stdout.splitlines():
        m = re.match(r"^\s*(\d+)\s*:\s*(.+?)\s*$", line)
        if m:
            sections[m.group(2).strip()] = int(m.group(1))
    return sections


def resolve_plex_section_id(cfg: RipConfig, is_series: bool) -> int | None:
    if is_series and cfg.tv_section_id is not None:
        return cfg.tv_section_id
    if not is_series and cfg.movie_section_id is not None:
        return cfg.movie_section_id
    if not cfg.plex_scanner_exe or not os.path.exists(cfg.plex_scanner_exe):
        return None
    sections = list_plex_sections(cfg.plex_scanner_exe)
    target_name = (cfg.tv_library_name if is_series else cfg.movie_library_name).lower()
    for name, sid in sections.items():
        if name.lower() == target_name:
            return sid
    return None


def scan_plex(cfg: RipConfig, target_dir: Path, is_series: bool) -> None:
    if not cfg.plex_scanner_exe or not os.path.exists(cfg.plex_scanner_exe):
        print("Plex Media Scanner not found; skipping library scan.")
        return
    section_id = resolve_plex_section_id(cfg, is_series)
    if section_id is None:
        print("Could not determine Plex library section ID; skipping library scan.")
        return
    cmd = [cfg.plex_scanner_exe, "--scan", "--section", str(section_id), "--directory", str(target_dir)]
    print(f"Triggering Plex scan: {' '.join(cmd)}")
    subprocess.run(cmd)
