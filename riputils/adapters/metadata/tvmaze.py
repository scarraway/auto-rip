"""TVMaze REST client for episode title/summary lookups."""
from __future__ import annotations

from typing import Final

import requests

from riputils.parsers.tvmaze import TvMazeShowSeason, parse_tvmaze_show_payload

TVMAZE_SINGLE_SEARCH_URL: Final[str] = "https://api.tvmaze.com/singlesearch/shows"


class TvMazeClient:
    """Thin HTTP client around TVMaze's zero-auth show/episode search endpoint."""

    def __init__(self, endpoint: str = TVMAZE_SINGLE_SEARCH_URL, timeout_sec: float = 15.0) -> None:
        self._endpoint = endpoint
        self._timeout_sec = timeout_sec

    def fetch_season(self, show_query: str, season: int) -> TvMazeShowSeason:
        resp = requests.get(
            self._endpoint,
            params={"q": show_query, "embed": "episodes"},
            timeout=self._timeout_sec,
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("Unexpected non-object JSON payload from TVMaze.")
        return parse_tvmaze_show_payload(payload, season)
