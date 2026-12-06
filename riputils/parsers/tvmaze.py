"""Pure parsers and fuzzy text matchers for TVMaze episode metadata."""
from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from riputils.parsers.common import strip_html_tags


@dataclass(frozen=True, slots=True)
class TvMazeEpisodeInfo:
    """Normalized episode entry from TVMaze."""

    season: int
    number: int
    title: str
    plain_summary: str


@dataclass(frozen=True, slots=True)
class TvMazeShowSeason:
    """Normalized show + single-season episode list from TVMaze."""

    show_name: str
    year: int | None
    season: int
    episodes: tuple[TvMazeEpisodeInfo, ...]


def parse_tvmaze_show_payload(payload: Mapping[str, Any], season: int) -> TvMazeShowSeason:
    """Parse TVMaze `/singlesearch/shows?embed=episodes` JSON into TvMazeShowSeason."""
    show_name = str(payload.get("name") or "").strip()
    if not show_name:
        raise ValueError("TVMaze response missing show 'name'.")

    premiered = str(payload.get("premiered") or "")[:4]
    year = int(premiered) if premiered.isdigit() else None

    embedded = payload.get("_embedded")
    raw_eps = embedded.get("episodes") if isinstance(embedded, Mapping) else None
    episodes: list[TvMazeEpisodeInfo] = []
    if isinstance(raw_eps, list):
        for ep in raw_eps:
            if not isinstance(ep, Mapping) or ep.get("season") != season:
                continue
            raw_num = ep.get("number")
            if not isinstance(raw_num, int):
                continue
            episodes.append(
                TvMazeEpisodeInfo(
                    season=season,
                    number=raw_num,
                    title=str(ep.get("name") or f"Episode {raw_num}").strip(),
                    plain_summary=strip_html_tags(
                        str(ep.get("summary")) if ep.get("summary") is not None else None
                    ),
                )
            )

    return TvMazeShowSeason(
        show_name=show_name,
        year=year,
        season=season,
        episodes=tuple(episodes),
    )


def match_text_to_episode(
    ocr_text: str,
    episodes: Sequence[TvMazeEpisodeInfo],
) -> tuple[TvMazeEpisodeInfo, float] | None:
    """Score extracted subtitle text against candidate episodes, returning `(best_episode, score)`."""
    cleaned_ocr = ocr_text.strip().lower()
    if not cleaned_ocr or not episodes:
        return None

    best_ep: TvMazeEpisodeInfo | None = None
    best_score = 0.0

    for ep in episodes:
        title_low = ep.title.lower()
        if title_low and title_low in cleaned_ocr:
            return ep, 1.0
        corpus = f"{ep.title} {ep.plain_summary}".strip().lower()
        ratio = difflib.SequenceMatcher(None, cleaned_ocr, corpus).quick_ratio()
        if ratio > best_score:
            best_score = ratio
            best_ep = ep

    if best_ep is None:
        return None
    return best_ep, best_score
