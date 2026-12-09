"""MusicBrainz WS/2 metadata provider adapter with local JSON caching."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import requests

from riputils.adapters.identifiers.musicbrainz_discid import MUSICBRAINZ_DISCID_SCHEME
from riputils.domain.catalog import CatalogDisc
from riputils.domain.source import DiscFingerprint, SourceDisc
from riputils.parsers.musicbrainz import (
    parse_musicbrainz_discid_payload,
    parse_musicbrainz_release,
    score_musicbrainz_release_match,
)
from riputils.ports.protocols import MetadataProviderPort

MUSICBRAINZ_WS2_BASE: Final[str] = "https://musicbrainz.org/ws/2"
DEFAULT_USER_AGENT: Final[str] = "riputils/0.2.0 ( https://github.com/local/riputils )"


class MusicBrainzMetadataProvider(MetadataProviderPort):
    """Queries MusicBrainz WS/2 API for Audio CD release and track metadata."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        base_url: str = MUSICBRAINZ_WS2_BASE,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout_sec: float = 30.0,
    ) -> None:
        self._cache_dir = cache_dir
        self._base_url = base_url.rstrip("/")
        self._user_agent = user_agent
        self._timeout_sec = timeout_sec

    @property
    def name(self) -> str:
        return "musicbrainz"

    def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool:
        return fingerprint.scheme == MUSICBRAINZ_DISCID_SCHEME

    def _get_json(self, path: str, params: dict[str, str]) -> dict[str, Any] | None:
        resp = requests.get(
            f"{self._base_url}{path}",
            params=params,
            headers={
                "User-Agent": self._user_agent,
                "Accept": "application/json",
            },
            timeout=self._timeout_sec,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        body = resp.json()
        return body if isinstance(body, dict) else None

    def lookup_by_fingerprint(
        self,
        fingerprint: DiscFingerprint,
        *,
        use_cache: bool = True,
    ) -> CatalogDisc | None:
        if not self.supports_fingerprint(fingerprint):
            return None

        discid = fingerprint.value.strip()
        cache_file = (self._cache_dir / f"{discid}.json") if self._cache_dir else None
        if use_cache and cache_file and cache_file.is_file():
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return parse_musicbrainz_discid_payload(raw, discid=discid)

        payload = self._get_json(
            f"/discid/{discid}",
            {"inc": "recordings+artists+release-groups", "fmt": "json"},
        )
        if payload is None:
            return None

        parsed = parse_musicbrainz_discid_payload(payload, discid=discid)
        if parsed is not None and use_cache and cache_file is not None:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return parsed

    def lookup_by_query(
        self,
        query: str,
        source_disc: SourceDisc,
    ) -> CatalogDisc | None:
        search_payload = self._get_json(
            "/release",
            {"query": query, "limit": "10", "fmt": "json"},
        )
        if search_payload is None:
            return None

        releases = search_payload.get("releases")
        if not isinstance(releases, list) or not releases:
            return None

        target_count = len(source_disc.tracks)

        def _count_rank(rel: dict[str, Any]) -> int:
            media = rel.get("media")
            if isinstance(media, list):
                for med in media:
                    if isinstance(med, dict) and med.get("track-count") == target_count:
                        return 0
            return 1

        ranked = sorted((r for r in releases if isinstance(r, dict)), key=_count_rank)

        best_catalog: CatalogDisc | None = None
        best_score: float | None = None
        for rel in ranked[:5]:
            detailed: dict[str, Any] = rel
            has_tracks = isinstance(rel.get("media"), list) and any(
                isinstance(m, dict) and isinstance(m.get("tracks"), list) and m["tracks"]
                for m in rel.get("media", [])
            )
            if not has_tracks:
                mbid = str(rel.get("id") or "").strip()
                if not mbid:
                    continue
                fetched = self._get_json(
                    f"/release/{mbid}",
                    {"inc": "recordings+artists+release-groups+isrcs", "fmt": "json"},
                )
                if fetched is None:
                    continue
                detailed = fetched

            scored = score_musicbrainz_release_match(detailed, source_disc.tracks)
            if scored is None:
                continue
            med_idx, penalty = scored
            if best_score is None or penalty < best_score:
                candidate = parse_musicbrainz_release(detailed, medium_index=med_idx)
                if candidate is not None:
                    best_score = penalty
                    best_catalog = candidate

        return best_catalog
