"""Plex Media Server library layout and scanner adapter implementing MediaLibraryPort."""
from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import assert_never

from riputils.domain.catalog import (
    AlbumWork,
    CatalogItem,
    EpisodeItem,
    ExtraItem,
    MediaWork,
    MovieItem,
    MovieWork,
    MusicTrackItem,
    SeriesWork,
    UnclassifiedItem,
)
from riputils.domain.plan import LibraryPlacement
from riputils.domain.source import ExtractedArtifact, SourceTrack
from riputils.parsers.plex import (
    find_matching_episode_filename,
    format_episode_filename,
    format_new_work_folder_name,
    format_work_base_name,
    matches_existing_work_folder,
    parse_plex_sections,
    plex_extra_subfolder,
    sanitize_filename,
)
from riputils.ports.protocols import MediaLibraryPort


class PlexLibraryAdapter(MediaLibraryPort):
    """Organizes TV, Movie, Extra, and Music items according to Plex naming conventions."""

    def __init__(
        self,
        tv_root: Path,
        movie_root: Path,
        *,
        music_root: Path | None = None,
        plex_scanner_exe: str | None = None,
        metaflac_exe: str | None = None,
        tv_library_name: str = "TV Shows",
        movie_library_name: str = "Movies",
        music_library_name: str = "Music",
        tv_section_id: int | None = None,
        movie_section_id: int | None = None,
        music_section_id: int | None = None,
    ) -> None:
        self._tv_root = tv_root
        self._movie_root = movie_root
        self._music_root = music_root
        self._plex_scanner_exe = plex_scanner_exe
        self._metaflac_exe = metaflac_exe
        self._tv_library_name = tv_library_name
        self._movie_library_name = movie_library_name
        self._music_library_name = music_library_name
        self._tv_section_id = tv_section_id
        self._movie_section_id = movie_section_id
        self._music_section_id = music_section_id

    @property
    def name(self) -> str:
        return "plex"

    def supports_work(self, work: MediaWork) -> bool:
        if isinstance(work, AlbumWork):
            return self._music_root is not None
        return isinstance(work, SeriesWork | MovieWork)

    def _library_root_for(self, work: MediaWork) -> Path:
        if isinstance(work, SeriesWork):
            return self._tv_root
        if isinstance(work, MovieWork):
            return self._movie_root
        if isinstance(work, AlbumWork):
            if self._music_root is None:
                raise ValueError("Music library root is not configured on PlexLibraryAdapter.")
            return self._music_root
        assert_never(work)

    def resolve_work_directory(self, work: MediaWork) -> Path:
        lib_root = self._library_root_for(work)
        if isinstance(work, AlbumWork):
            artist_dir = lib_root / sanitize_filename(work.artist)
            album_base = format_work_base_name(work.title, work.year)
            return artist_dir / album_base

        base_name = format_work_base_name(work.title, work.year)
        if lib_root.is_dir():
            for entry in lib_root.iterdir():
                if entry.is_dir() and matches_existing_work_folder(entry.name, base_name):
                    return entry

        folder_name = format_new_work_folder_name(
            base_name,
            work.external_ids,
            is_series=isinstance(work, SeriesWork),
        )
        return lib_root / folder_name

    def plan_placement(
        self,
        work: MediaWork,
        work_directory: Path,
        item: CatalogItem,
        source: SourceTrack,
    ) -> LibraryPlacement:
        ext = source.container_ext or ".mkv"
        base_name = format_work_base_name(work.title, work.year)
        is_series = isinstance(work, SeriesWork)

        existing_match: Path | None = None
        tags: list[tuple[str, str]] = []
        if isinstance(item, EpisodeItem):
            season_dir = work_directory / f"Season {item.season:02d}"
            fname = format_episode_filename(
                base_name=base_name,
                season=item.season,
                episode=item.episode,
                episode_title=item.title,
                ext=ext,
            )
            dest = season_dir / fname
            if dest.is_file() and dest.stat().st_size > 0:
                existing_match = dest
            elif season_dir.is_dir():
                non_empty_names = [
                    p.name
                    for p in season_dir.iterdir()
                    if p.is_file() and p.stat().st_size > 0
                ]
                matched_name = find_matching_episode_filename(
                    non_empty_names, item.season, item.episode
                )
                if matched_name is not None:
                    existing_match = season_dir / matched_name
        elif isinstance(item, MovieItem):
            dest = work_directory / f"{work_directory.name}{ext}"
        elif isinstance(item, ExtraItem):
            sub = plex_extra_subfolder(
                item.title,
                source.duration_sec,
                is_series=is_series,
                category_hint=item.category_hint,
            )
            dest = work_directory / sub / f"{sanitize_filename(item.title)}{ext}"
        elif isinstance(item, MusicTrackItem):
            disc_prefix = f"{item.disc_number}-" if item.disc_number > 1 else ""
            safe_title = sanitize_filename(item.title)
            dest = work_directory / f"{disc_prefix}{item.track_number:02d} - {safe_title}{ext}"
            if isinstance(work, AlbumWork):
                tags.extend(
                    [
                        ("TITLE", item.title),
                        ("ARTIST", item.artist or work.artist),
                        ("ALBUM", work.title),
                        ("ALBUMARTIST", work.artist),
                        ("TRACKNUMBER", str(item.track_number)),
                        ("DISCNUMBER", str(item.disc_number)),
                    ]
                )
                if work.year is not None:
                    tags.append(("DATE", str(work.year)))
                if item.isrc:
                    tags.append(("ISRC", item.isrc))
                mb_album_id = work.external_ids.get("musicbrainz")
                if mb_album_id:
                    tags.append(("MUSICBRAINZ_ALBUMID", mb_album_id))
        elif isinstance(item, UnclassifiedItem):
            dest = work_directory / "Other" / f"{sanitize_filename(item.title)}{ext}"
        else:
            assert_never(item)

        return LibraryPlacement(
            work_directory=work_directory,
            destination_path=dest,
            existing_path=existing_match,
            metadata_tags=tuple(tags),
        )

    def plan_alt_audio_placement(
        self,
        work_directory: Path,
        item_title: str,
        languages: Sequence[str],
        container_ext: str,
    ) -> LibraryPlacement:
        ext = container_ext if container_ext.startswith(".") else f".{container_ext}"
        lang_tag = ",".join(sorted(set(languages))) or "alt"
        safe_title = sanitize_filename(item_title)
        dest = work_directory / "Other" / f"{safe_title} ({lang_tag} Audio){ext}"
        return LibraryPlacement(work_directory=work_directory, destination_path=dest)

    def _apply_audio_tags(
        self,
        dest: Path,
        metadata_tags: tuple[tuple[str, str], ...],
    ) -> None:
        if not metadata_tags:
            return
        if dest.suffix.lower() == ".flac":
            metaflac = self._metaflac_exe or shutil.which("metaflac")
            if metaflac and os.path.exists(metaflac):
                tag_lines = "\n".join(f"{k}={v}" for k, v in metadata_tags) + "\n"
                subprocess.run(
                    [metaflac, "--remove-all-tags", "--import-tags-from=-", str(dest)],
                    input=tag_lines,
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                    check=False,
                )

    def ingest(
        self,
        artifact: ExtractedArtifact,
        placement: LibraryPlacement,
    ) -> Path:
        dest = placement.destination_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(artifact.staged_path), str(dest))
        self._apply_audio_tags(dest, placement.metadata_tags)
        print(f"[MOVED] {artifact.staged_path.name} -> {dest}")
        return dest

    def _resolve_section_id(self, work: MediaWork) -> int | None:
        if isinstance(work, SeriesWork) and self._tv_section_id is not None:
            return self._tv_section_id
        if isinstance(work, MovieWork) and self._movie_section_id is not None:
            return self._movie_section_id
        if isinstance(work, AlbumWork) and self._music_section_id is not None:
            return self._music_section_id

        if not self._plex_scanner_exe or not os.path.exists(self._plex_scanner_exe):
            return None

        res = subprocess.run(
            [self._plex_scanner_exe, "--list"],
            capture_output=True,
            text=True,
            errors="ignore",
            check=False,
        )
        sections = parse_plex_sections(res.stdout)
        if isinstance(work, SeriesWork):
            target_name = self._tv_library_name.lower()
        elif isinstance(work, MovieWork):
            target_name = self._movie_library_name.lower()
        else:
            target_name = self._music_library_name.lower()

        for sec_name, sec_id in sections.items():
            if sec_name.lower() == target_name:
                return sec_id
        return None

    def refresh(
        self,
        work: MediaWork,
        work_directory: Path,
    ) -> None:
        if not self._plex_scanner_exe or not os.path.exists(self._plex_scanner_exe):
            print("Plex Media Scanner not found; skipping library scan.")
            return
        section_id = self._resolve_section_id(work)
        if section_id is None:
            print("Could not determine Plex library section ID; skipping library scan.")
            return
        cmd = [
            self._plex_scanner_exe,
            "--scan",
            "--section",
            str(section_id),
            "--directory",
            str(work_directory),
        ]
        print(f"Triggering Plex scan: {' '.join(cmd)}")
        subprocess.run(cmd, check=False)
