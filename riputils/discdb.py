"""TheDiscDB content hashing, GraphQL API queries, and local response caching."""
from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path

import requests

THEDISCDB_GQL = "https://thediscdb.com/graphql"

GQL_DISC_FIELDS = """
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
      item {
        title
        type
        season
        episode
      }
    }
"""


def compute_thediscdb_hash(drive_root: str | Path) -> tuple[str, str]:
    """Compute thediscdb-content-hash for a Blu-ray (BDMV) or DVD (VIDEO_TS) root."""
    s = str(drive_root)
    root = Path(s + "\\") if len(s) == 2 and s.endswith(":") else Path(s)
    bdmv_stream = root / "BDMV" / "STREAM"
    video_ts = root / "VIDEO_TS"

    if bdmv_stream.is_dir():
        entries = [
            (f, os.path.getsize(bdmv_stream / f))
            for f in os.listdir(bdmv_stream)
            if f.lower().endswith(".m2ts")
        ]
        fmt = "blu-ray"
    elif video_ts.is_dir():
        entries = [
            (f, os.path.getsize(video_ts / f))
            for f in os.listdir(video_ts)
            if os.path.splitext(f)[1].upper() in {".VOB", ".IFO", ".BUP"}
        ]
        fmt = "dvd"
    else:
        raise FileNotFoundError(f"Neither BDMV\\STREAM nor VIDEO_TS found under {root}")

    if not entries:
        raise RuntimeError(f"No hashable media files found in {root}.")

    entries.sort(key=lambda x: x[0])  # Ordinal ascending by bare filename
    buf = b"".join(struct.pack("<q", size) for _, size in entries)
    return hashlib.md5(buf).hexdigest().upper(), fmt


def query_discdb_by_hash(
    content_hash: str,
    cache_dir: Path | None = None,
    use_cache: bool = True,
    endpoint: str = THEDISCDB_GQL,
) -> tuple[dict, dict, dict] | None:
    """Look up a disc on TheDiscDB by contentHash, optionally using a local JSON cache."""
    norm_hash = content_hash.upper()
    cache_file = (cache_dir / f"{norm_hash}.json") if cache_dir else None
    if use_cache and cache_file and cache_file.is_file():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        return cached["media"], cached["release"], cached["disc"]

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
              {GQL_DISC_FIELDS}
            }}
          }}
        }}
      }}
    }}
    """
    resp = requests.post(endpoint, json={"query": query, "variables": {"hash": norm_hash}}, timeout=45)
    resp.raise_for_status()
    nodes = resp.json().get("data", {}).get("mediaItems", {}).get("nodes", [])
    for media in nodes:
        for rel in media.get("releases", []):
            for disc in rel.get("discs", []):
                if (disc.get("contentHash") or "").upper() == norm_hash:
                    if use_cache and cache_file:
                        cache_file.parent.mkdir(parents=True, exist_ok=True)
                        cache_file.write_text(
                            json.dumps({"media": media, "release": rel, "disc": disc}, indent=2),
                            encoding="utf-8",
                        )
                    return media, rel, disc
    return None


def query_discdb_by_title(
    title_query: str,
    mak_titles: list[dict],
    endpoint: str = THEDISCDB_GQL,
) -> tuple[dict, dict, dict] | None:
    """Fallback lookup by title, scoring discs against MakeMKV sourceFile/segmentMap pairs."""
    query = f"""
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
              {GQL_DISC_FIELDS}
            }}
          }}
        }}
      }}
    }}
    """
    resp = requests.post(endpoint, json={"query": query, "variables": {"q": title_query}}, timeout=45)
    resp.raise_for_status()
    nodes = resp.json().get("data", {}).get("mediaItems", {}).get("nodes", [])
    if not nodes:
        return None

    mak_sigs = {(t["source_file"], t["segment_map"]) for t in mak_titles if t["source_file"]}
    best = None
    best_score = 0
    for media in nodes:
        for rel in media.get("releases", []):
            for disc in rel.get("discs", []):
                db_sigs = {(d.get("sourceFile"), d.get("segmentMap")) for d in disc.get("titles", [])}
                score = len(mak_sigs & db_sigs)
                if score > best_score:
                    best_score = score
                    best = (media, rel, disc)
    return best if (best and best_score >= 1) else None
