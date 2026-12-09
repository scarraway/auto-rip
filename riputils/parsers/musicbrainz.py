"""Pure MusicBrainz WS/2 JSON parsers and release/medium matching helpers."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from riputils.domain.catalog import (
    AlbumWork,
    CatalogDisc,
    CatalogTrack,
    ExternalIds,
    MusicTrackItem,
)
from riputils.domain.source import SourceTrack, TrackNumberKey

_YEAR_RE: Final[re.Pattern[str]] = re.compile(r"\b(\d{4})\b")


def _format_artist_credit(credits: Any) -> str:
    """Join MusicBrainz `artist-credit` entries into a single display string."""
    if not isinstance(credits, list):
        return ""
    parts: list[str] = []
    for entry in credits:
        if not isinstance(entry, Mapping):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            artist_obj = entry.get("artist")
            if isinstance(artist_obj, Mapping):
                name = artist_obj.get("name")
        if isinstance(name, str) and name:
            parts.append(name)
            join = entry.get("joinphrase")
            if isinstance(join, str):
                parts.append(join)
    return "".join(parts).strip()


def _extract_year(release: Mapping[str, Any]) -> int | None:
    for candidate in (
        release.get("date"),
        (release.get("release-group") or {}).get("first-release-date")
        if isinstance(release.get("release-group"), Mapping)
        else None,
    ):
        if isinstance(candidate, str):
            m = _YEAR_RE.search(candidate)
            if m:
                return int(m.group(1))
    return None


def _medium_matches_discid(medium: Mapping[str, Any], discid: str) -> bool:
    discs = medium.get("discs")
    if not isinstance(discs, list):
        return False
    return any(isinstance(d, Mapping) and str(d.get("id") or "") == discid for d in discs)


def _select_medium(
    release: Mapping[str, Any],
    *,
    discid: str | None = None,
    medium_index: int | None = None,
) -> Mapping[str, Any] | None:
    media = release.get("media")
    if not isinstance(media, list) or not media:
        return None
    if discid:
        for med in media:
            if isinstance(med, Mapping) and _medium_matches_discid(med, discid):
                return med
    if medium_index is not None and 0 <= medium_index < len(media):
        med = media[medium_index]
        if isinstance(med, Mapping):
            return med
    for med in media:
        if isinstance(med, Mapping) and isinstance(med.get("tracks"), list) and med["tracks"]:
            return med
    first = media[0]
    return first if isinstance(first, Mapping) else None


def parse_musicbrainz_release(
    release: Mapping[str, Any],
    *,
    discid: str | None = None,
    medium_index: int | None = None,
) -> CatalogDisc | None:
    """Parse a single MusicBrainz WS/2 release JSON object into a `CatalogDisc`."""
    medium = _select_medium(release, discid=discid, medium_index=medium_index)
    if medium is None:
        return None
    raw_tracks = medium.get("tracks")
    if not isinstance(raw_tracks, list) or not raw_tracks:
        return None

    release_id = str(release.get("id") or "").strip() or None
    rg = release.get("release-group")
    rg_id = str(rg.get("id") or "").strip() if isinstance(rg, Mapping) else None
    album_title = str(release.get("title") or "Unknown Album").strip() or "Unknown Album"
    album_artist = _format_artist_credit(release.get("artist-credit")) or "Unknown Artist"
    year = _extract_year(release)

    work = AlbumWork(
        title=album_title,
        artist=album_artist,
        year=year,
        external_ids=ExternalIds.from_mapping(
            {
                "musicbrainz": release_id,
                "musicbrainz_release_group": rg_id or None,
            }
        ),
    )

    disc_number = int(medium.get("position") or 1)
    disc_format = str(medium.get("format") or "CD")
    disc_count = len(release.get("media") or [])
    disc_name = f"Disc {disc_number}" if disc_count > 1 else "Disc 1"

    catalog_tracks: list[CatalogTrack] = []
    for idx, tr in enumerate(raw_tracks, start=1):
        if not isinstance(tr, Mapping):
            continue
        pos = int(tr.get("position") or idx)
        raw_rec = tr.get("recording")
        rec: Mapping[str, Any] = raw_rec if isinstance(raw_rec, Mapping) else {}
        title = str(tr.get("title") or rec.get("title") or f"Track {pos:02d}").strip()
        dur_ms = tr.get("length")
        if not isinstance(dur_ms, int | float):
            dur_ms = rec.get("length")
        duration_sec = max(1, round(float(dur_ms) / 1000.0)) if isinstance(dur_ms, int | float) and dur_ms > 0 else None

        track_artist = (
            _format_artist_credit(tr.get("artist-credit"))
            or _format_artist_credit(rec.get("artist-credit"))
            or None
        )
        isrcs = rec.get("isrcs")
        isrc = str(isrcs[0]).strip() if isinstance(isrcs, list) and isrcs and str(isrcs[0]).strip() else None

        catalog_tracks.append(
            CatalogTrack(
                index=pos,
                source_name=f"Track {pos:02d}",
                duration_sec=duration_sec,
                match_keys=(TrackNumberKey(track_number=pos),),
                item=MusicTrackItem(
                    disc_number=disc_number,
                    track_number=pos,
                    title=title,
                    artist=track_artist,
                    isrc=isrc,
                ),
            )
        )

    if not catalog_tracks:
        return None

    return CatalogDisc(
        disc_name=disc_name,
        release_title=album_title,
        disc_format=disc_format,
        content_hash=discid,
        work=work,
        tracks=tuple(catalog_tracks),
    )


def parse_musicbrainz_discid_payload(
    payload: Mapping[str, Any],
    *,
    discid: str | None = None,
) -> CatalogDisc | None:
    """Parse a MusicBrainz `/ws/2/discid/{discid}` JSON payload into a `CatalogDisc`."""
    releases = payload.get("releases")
    if isinstance(releases, list) and releases:
        # Prefer Official releases first, then any release that parses cleanly.
        ordered = sorted(
            (r for r in releases if isinstance(r, Mapping)),
            key=lambda r: 0 if str(r.get("status") or "").lower() == "official" else 1,
        )
        for rel in ordered:
            parsed = parse_musicbrainz_release(rel, discid=discid)
            if parsed is not None:
                return parsed
        return None
    if "media" in payload:
        return parse_musicbrainz_release(payload, discid=discid)
    return None


def score_musicbrainz_release_match(
    release: Mapping[str, Any],
    source_tracks: Sequence[SourceTrack],
) -> tuple[int, float] | None:
    """Score how well a MusicBrainz release's media match physical `source_tracks`.

    Returns `(medium_index, penalty_score)` where lower penalty is better, or `None`
    if no medium has tracks.
    """
    media = release.get("media")
    if not isinstance(media, list) or not media:
        return None

    src_count = len(source_tracks)
    best: tuple[int, float] | None = None
    for med_idx, med in enumerate(media):
        if not isinstance(med, Mapping):
            continue
        raw_tracks = med.get("tracks")
        if not isinstance(raw_tracks, list) or not raw_tracks:
            continue
        track_count = len(raw_tracks)
        count_penalty = abs(track_count - src_count) * 1000.0
        dur_penalty = 0.0
        for src, tr in zip(source_tracks, raw_tracks, strict=False):
            if not isinstance(tr, Mapping):
                continue
            raw_rec = tr.get("recording")
            rec: Mapping[str, Any] = raw_rec if isinstance(raw_rec, Mapping) else {}
            dur_ms = tr.get("length")
            if not isinstance(dur_ms, int | float):
                dur_ms = rec.get("length")
            if isinstance(dur_ms, int | float) and dur_ms > 0:
                dur_sec = round(float(dur_ms) / 1000.0)
                dur_penalty += abs(dur_sec - src.duration_sec)
            else:
                dur_penalty += 5.0
        total_penalty = count_penalty + dur_penalty
        if best is None or total_penalty < best[1]:
            best = (med_idx, total_penalty)
    return best
