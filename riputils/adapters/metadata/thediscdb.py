"""TheDiscDB GraphQL metadata provider adapter with local JSON response caching."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

import requests

from riputils.adapters.identifiers.discdb_hash import THEDISCDB_HASH_SCHEME
from riputils.domain.catalog import CatalogDisc
from riputils.domain.source import DiscFingerprint, SegmentMapKey, SourceDisc
from riputils.parsers.discdb import (
    iter_discdb_graphql_triples,
    parse_cached_discdb_json,
    parse_discdb_triple,
)
from riputils.ports.protocols import MetadataProviderPort

THEDISCDB_GQL_ENDPOINT: Final[str] = "https://thediscdb.com/graphql"

_GQL_DISC_FIELDS: Final[str] = """
    index
    name
    slug
    format
    contentHash
    titles {
      index
      sourceFile
      duration
      segmentMap
      tracks {
        type
        languageCode
      }
      item {
        title
        type
        season
        episode
      }
    }
"""


class TheDiscDbMetadataProvider(MetadataProviderPort):
    """Queries TheDiscDB's GraphQL API and translates responses into canonical CatalogDisc objects."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        endpoint: str = THEDISCDB_GQL_ENDPOINT,
        timeout_sec: float = 45.0,
    ) -> None:
        self._cache_dir = cache_dir
        self._endpoint = endpoint
        self._timeout_sec = timeout_sec

    @property
    def name(self) -> str:
        return "thediscdb"

    def supports_fingerprint(self, fingerprint: DiscFingerprint) -> bool:
        return fingerprint.scheme == THEDISCDB_HASH_SCHEME

    def _post_graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        resp = requests.post(
            self._endpoint,
            json={"query": query, "variables": variables},
            timeout=self._timeout_sec,
        )
        resp.raise_for_status()
        body = resp.json()
        return body if isinstance(body, dict) else {}

    def lookup_by_fingerprint(
        self,
        fingerprint: DiscFingerprint,
        *,
        use_cache: bool = True,
    ) -> CatalogDisc | None:
        if not self.supports_fingerprint(fingerprint):
            return None

        norm_hash = fingerprint.value.upper()
        cache_file = (self._cache_dir / f"{norm_hash}.json") if self._cache_dir else None
        if use_cache and cache_file and cache_file.is_file():
            return parse_cached_discdb_json(cache_file.read_text(encoding="utf-8"))

        query = f"""
        query ($hash: String!) {{
          mediaItems(where: {{ releases: {{ some: {{ discs: {{ some: {{ contentHash: {{ eq: $hash }} }} }} }} }} }}) {{
            nodes {{
              title
              year
              type
              slug
              externalids {{ tmdb imdb tvdb }}
              releases(where: {{ discs: {{ some: {{ contentHash: {{ eq: $hash }} }} }} }}) {{
                title
                slug
                discs(where: {{ contentHash: {{ eq: $hash }} }}) {{
                  {_GQL_DISC_FIELDS}
                }}
              }}
            }}
          }}
        }}
        """
        payload = self._post_graphql(query, {"hash": norm_hash})
        for media, rel, disc in iter_discdb_graphql_triples(payload):
            if str(disc.get("contentHash") or "").upper() == norm_hash:
                if use_cache and cache_file:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file.write_text(
                        json.dumps({"media": media, "release": rel, "disc": disc}, indent=2),
                        encoding="utf-8",
                    )
                return parse_discdb_triple(media, rel, disc)
        return None

    def lookup_by_query(
        self,
        query: str,
        source_disc: SourceDisc,
    ) -> CatalogDisc | None:
        gql = f"""
        query ($q: String!) {{
          mediaItems(where: {{ title: {{ contains: $q }} }}) {{
            nodes {{
              title
              year
              type
              slug
              externalids {{ tmdb imdb tvdb }}
              releases {{
                title
                slug
                discs {{
                  {_GQL_DISC_FIELDS}
                }}
              }}
            }}
          }}
        }}
        """
        payload = self._post_graphql(gql, {"q": query})
        source_seg_keys = {
            key
            for tr in source_disc.tracks
            for key in tr.match_keys
            if isinstance(key, SegmentMapKey)
        }

        best_disc: CatalogDisc | None = None
        best_score = 0
        for media, rel, disc in iter_discdb_graphql_triples(payload):
            candidate = parse_discdb_triple(media, rel, disc)
            cand_seg_keys = {
                key
                for tr in candidate.tracks
                for key in tr.match_keys
                if isinstance(key, SegmentMapKey)
            }
            score = len(source_seg_keys & cand_seg_keys)
            if score > best_score:
                best_score = score
                best_disc = candidate

        return best_disc if (best_disc is not None and best_score >= 1) else None
