"""Pure parsers translating TheDiscDB GraphQL / cache JSON payloads into canonical CatalogDisc models."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from riputils.domain.catalog import (
    CatalogDisc,
    CatalogItem,
    CatalogTrack,
    EpisodeItem,
    ExternalIds,
    ExtraCategory,
    ExtraItem,
    MediaWork,
    MovieItem,
    MovieWork,
    SeriesWork,
    UnclassifiedItem,
)
from riputils.parsers.common import (
    build_stream_match_keys,
    parse_duration_seconds,
    parse_episode_spec,
)


def classify_extra_category(
    title: str,
    *,
    is_series: bool,
    duration_sec: int | None,
) -> ExtraCategory:
    """Classify a bonus feature title into a canonical ExtraCategory."""
    low = title.lower()
    if "deleted" in low:
        return ExtraCategory.DELETED_SCENES
    if "behind the scenes" in low or "making of" in low:
        return ExtraCategory.BEHIND_THE_SCENES
    if "trailer" in low:
        return ExtraCategory.TRAILERS
    if "interview" in low:
        return ExtraCategory.INTERVIEWS
    if is_series and duration_sec is not None and duration_sec < 300:
        return ExtraCategory.SHORTS
    return ExtraCategory.FEATURETTES


def _parse_work(media: Mapping[str, Any]) -> MediaWork:
    title = str(media.get("title") or "Unknown Title").strip()
    raw_year = media.get("year")
    year = int(raw_year) if isinstance(raw_year, int | str) and str(raw_year).isdigit() else None
    raw_ext = media.get("externalids")
    ext = (
        ExternalIds.from_mapping({str(k): (str(v) if v is not None else None) for k, v in raw_ext.items()})
        if isinstance(raw_ext, Mapping)
        else ExternalIds()
    )
    media_type = str(media.get("type") or "").strip().lower()
    if media_type == "series":
        return SeriesWork(title=title, year=year, external_ids=ext)
    return MovieWork(title=title, year=year, external_ids=ext)


def _parse_catalog_track(raw_title: Mapping[str, Any], *, is_series: bool) -> CatalogTrack:
    raw_idx = raw_title.get("index")
    index = int(raw_idx) if isinstance(raw_idx, int | str) and str(raw_idx).isdigit() else 0
    source_file = str(raw_title.get("sourceFile") or "").strip()
    segment_map = str(raw_title.get("segmentMap") or "").strip()
    dur_raw = raw_title.get("duration")
    duration_sec = parse_duration_seconds(str(dur_raw)) if dur_raw else None

    raw_tracks = raw_title.get("tracks")
    audio_langs: list[str] = []
    if isinstance(raw_tracks, list):
        for tr in raw_tracks:
            if isinstance(tr, Mapping) and str(tr.get("type") or "").lower() == "audio":
                lang = str(tr.get("languageCode") or "").strip().lower()
                if lang:
                    audio_langs.append(lang)

    raw_item = raw_title.get("item")
    if not isinstance(raw_item, Mapping):
        return CatalogTrack(
            index=index,
            source_name=source_file,
            duration_sec=duration_sec,
            match_keys=build_stream_match_keys(source_file, segment_map),
            audio_languages=tuple(audio_langs),
            item=None,
        )

    item_title = str(raw_item.get("title") or "Untitled").strip()
    item_type = str(raw_item.get("type") or "").strip()

    if item_type == "Episode":
        spec = parse_episode_spec(raw_item.get("season"), raw_item.get("episode"))
        if not spec.is_single_episode or spec.episode is None:
            return CatalogTrack(
                index=index,
                source_name=source_file,
                duration_sec=duration_sec,
                match_keys=build_stream_match_keys(source_file, segment_map),
                audio_languages=tuple(audio_langs),
                item=None,
                unrippable_reason=f"Episode range skipped ({spec.raw_text}): {item_title}",
            )
        item: CatalogItem = EpisodeItem(
            season=spec.season,
            episode=spec.episode,
            title=item_title,
        )
    elif item_type == "MainMovie":
        item = MovieItem(title=item_title)
    elif item_type == "Extra":
        spec = parse_episode_spec(raw_item.get("season"), raw_item.get("episode"))
        item = ExtraItem(
            title=item_title,
            season=spec.season,
            episode=spec.episode,
            category_hint=classify_extra_category(
                item_title,
                is_series=is_series,
                duration_sec=duration_sec,
            ),
        )
    else:
        item = UnclassifiedItem(title=item_title, raw_type=item_type or "Other")

    return CatalogTrack(
        index=index,
        source_name=source_file,
        duration_sec=duration_sec,
        match_keys=build_stream_match_keys(source_file, segment_map),
        audio_languages=tuple(audio_langs),
        item=item,
    )


def parse_discdb_triple(
    media: Mapping[str, Any],
    release: Mapping[str, Any],
    disc: Mapping[str, Any],
) -> CatalogDisc:
    """Convert a (media, release, disc) dictionary triple into a canonical CatalogDisc."""
    work = _parse_work(media)
    is_series = isinstance(work, SeriesWork)
    raw_titles = disc.get("titles")
    tracks = (
        tuple(
            _parse_catalog_track(t, is_series=is_series)
            for t in raw_titles
            if isinstance(t, Mapping)
        )
        if isinstance(raw_titles, list)
        else ()
    )
    raw_hash = disc.get("contentHash")
    return CatalogDisc(
        disc_name=str(disc.get("name") or "").strip(),
        release_title=str(release.get("title") or "").strip(),
        disc_format=str(disc.get("format") or "").strip(),
        content_hash=str(raw_hash).upper() if raw_hash else None,
        work=work,
        tracks=tracks,
    )


def iter_discdb_graphql_triples(
    payload: Mapping[str, Any],
) -> list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Extract all (media, release, disc) raw dicts from a TheDiscDB GraphQL response."""
    data = payload.get("data")
    if not isinstance(data, Mapping):
        return []
    media_items = data.get("mediaItems")
    if not isinstance(media_items, Mapping):
        return []
    nodes = media_items.get("nodes")
    if not isinstance(nodes, list):
        return []

    triples: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for media in nodes:
        if not isinstance(media, dict):
            continue
        releases = media.get("releases")
        if not isinstance(releases, list):
            continue
        for rel in releases:
            if not isinstance(rel, dict):
                continue
            discs = rel.get("discs")
            if not isinstance(discs, list):
                continue
            for disc in discs:
                if isinstance(disc, dict):
                    triples.append((media, rel, disc))
    return triples


def parse_cached_discdb_json(raw_json: str) -> CatalogDisc:
    """Deserialize a cached `{"media": ..., "release": ..., "disc": ...}` JSON file."""
    loaded = json.loads(raw_json)
    if not isinstance(loaded, Mapping):
        raise ValueError("Invalid cached TheDiscDB payload: expected JSON object.")
    media = loaded.get("media")
    release = loaded.get("release")
    disc = loaded.get("disc")
    if not (isinstance(media, Mapping) and isinstance(release, Mapping) and isinstance(disc, Mapping)):
        raise ValueError("Invalid cached TheDiscDB payload: missing media/release/disc keys.")
    return parse_discdb_triple(media, release, disc)
