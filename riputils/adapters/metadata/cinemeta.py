"""Cinemeta zero-auth movie metadata provider adapter."""
from __future__ import annotations

import re
from typing import Any, Final
from urllib.parse import quote

import requests

from riputils.domain.catalog import (
    CatalogDisc,
    CatalogTrack,
    ExternalIds,
    MovieItem,
    MovieWork,
)
from riputils.domain.source import DiscFingerprint, SourceDisc, SourceTrack
from riputils.ports.protocols import MetadataProviderPort

CINEMETA_BASE_URL: Final[str] = "https://v3-cinemeta.strem.io"
_YEAR_RE: Final[re.Pattern[str]] = re.compile(r"\b(19\d{2}|20\d{2})\b")
_RUNTIME_MIN_RE: Final[re.Pattern[str]] = re.compile(r"(\d+)\s*min", re.IGNORECASE)
_NON_ALNUM_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")


def _normalize_title(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", text.lower()).strip()


def _parse_year(meta: dict[str, Any]) -> int | None:
    for field_name in ("year", "releaseInfo"):
        raw = meta.get(field_name)
        if raw is None:
            continue
        match = _YEAR_RE.search(str(raw))
        if match:
            return int(match.group(1))
    return None


def _parse_runtime_sec(raw_runtime: Any) -> int | None:
    if raw_runtime is None:
        return None
    if isinstance(raw_runtime, int | float) and raw_runtime > 0:
        return int(raw_runtime) * 60
    match = _RUNTIME_MIN_RE.search(str(raw_runtime))
    if match:
        minutes = int(match.group(1))
        return minutes * 60 if minutes > 0 else None
    return None


def _select_main_feature_track(
    tracks: tuple[SourceTrack, ...],
    runtime_sec: int | None,
) -> SourceTrack | None:
    if not tracks:
        return None
    if runtime_sec is not None:
        best = min(tracks, key=lambda tr: (abs(tr.duration_sec - runtime_sec), -tr.size_bytes))
        tolerance = max(900, int(runtime_sec * 0.35))
        if abs(best.duration_sec - runtime_sec) <= tolerance:
            return best
    return max(tracks, key=lambda tr: (tr.duration_sec, tr.size_bytes))


class CinemetaMetadataProvider(MetadataProviderPort):
    """Zero-auth title search provider backed by Stremio's Cinemeta movie catalog."""

    def __init__(
        self,
        base_url: str = CINEMETA_BASE_URL,
        timeout_sec: float = 15.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_sec = timeout_sec

    @property
    def name(self) -> str:
        return "cinemeta"

    def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool:
        return False

    def lookup_by_fingerprint(
        self,
        fingerprint: DiscFingerprint,
        *,
        use_cache: bool = True,
    ) -> CatalogDisc | None:
        return None

    def _get_json(self, path: str) -> dict[str, Any]:
        resp = requests.get(f"{self._base_url}{path}", timeout=self._timeout_sec)
        resp.raise_for_status()
        body = resp.json()
        return body if isinstance(body, dict) else {}

    def lookup_by_query(
        self,
        query: str,
        source_disc: SourceDisc,
    ) -> CatalogDisc | None:
        cleaned = query.strip()
        if not cleaned:
            return None

        search_payload = self._get_json(f"/catalog/movie/top/search={quote(cleaned)}.json")
        raw_metas = search_payload.get("metas")
        if not isinstance(raw_metas, list) or not raw_metas:
            return None

        norm_query = _normalize_title(cleaned)
        candidates = [m for m in raw_metas if isinstance(m, dict) and m.get("id")]
        if not candidates:
            return None

        chosen = next(
            (m for m in candidates if _normalize_title(str(m.get("name") or "")) == norm_query),
            candidates[0],
        )
        imdb_id = str(chosen["id"])

        detail_payload = self._get_json(f"/meta/movie/{quote(imdb_id)}.json")
        meta = detail_payload.get("meta")
        if not isinstance(meta, dict):
            meta = chosen

        title = str(meta.get("name") or chosen.get("name") or cleaned).strip()
        year = _parse_year(meta) or _parse_year(chosen)
        runtime_sec = _parse_runtime_sec(meta.get("runtime"))

        best_track = _select_main_feature_track(source_disc.tracks, runtime_sec)
        if best_track is None:
            return None

        catalog_track = CatalogTrack(
            index=best_track.index,
            source_name=best_track.source_name,
            duration_sec=best_track.duration_sec,
            match_keys=best_track.match_keys,
            audio_languages=best_track.audio_languages,
            item=MovieItem(title=title),
        )
        return CatalogDisc(
            disc_name=source_disc.label or "Main Feature",
            release_title="Cinemeta Lookup",
            disc_format=str(source_disc.drive.media_kind),
            content_hash=None,
            work=MovieWork(
                title=title,
                year=year,
                external_ids=ExternalIds.from_mapping({"imdb": imdb_id}),
            ),
            tracks=(catalog_track,),
        )
