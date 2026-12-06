"""Canonical media catalog domain models (decoupled from rippers and target libraries)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from .source import MatchKey


class ExtraCategory(StrEnum):
    """Canonical bonus/extra feature classification."""

    DELETED_SCENES = "deleted_scenes"
    BEHIND_THE_SCENES = "behind_the_scenes"
    TRAILERS = "trailers"
    INTERVIEWS = "interviews"
    SHORTS = "shorts"
    FEATURETTES = "featurettes"


@dataclass(frozen=True, slots=True)
class ExternalIds:
    """Immutable external catalog identifiers (e.g. tvdb, tmdb, imdb, musicbrainz)."""

    entries: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_mapping(cls, raw: Mapping[str, str | None] | None) -> ExternalIds:
        if not raw:
            return cls()
        cleaned = tuple(
            sorted((k.lower(), str(v).strip()) for k, v in raw.items() if v is not None and str(v).strip())
        )
        return cls(entries=cleaned)

    def get(self, provider: str) -> str | None:
        key = provider.lower()
        for k, v in self.entries:
            if k == key:
                return v
        return None

    def to_dict(self) -> dict[str, str]:
        return dict(self.entries)


@dataclass(frozen=True, slots=True)
class SeriesWork:
    """Television / episodic series identity."""

    title: str
    year: int | None
    external_ids: ExternalIds = ExternalIds()


@dataclass(frozen=True, slots=True)
class MovieWork:
    """Feature film identity."""

    title: str
    year: int | None
    external_ids: ExternalIds = ExternalIds()


@dataclass(frozen=True, slots=True)
class AlbumWork:
    """Music album / audio release identity."""

    title: str
    artist: str
    year: int | None
    external_ids: ExternalIds = ExternalIds()


type MediaWork = SeriesWork | MovieWork | AlbumWork


@dataclass(frozen=True, slots=True)
class EpisodeSpec:
    """Parsed season/episode numbers, distinguishing single episodes from multi-episode ranges."""

    season: int
    episode: int | None
    end_episode: int | None = None
    raw_text: str = ""

    @property
    def is_single_episode(self) -> bool:
        return self.episode is not None and self.end_episode is None


@dataclass(frozen=True, slots=True)
class EpisodeItem:
    """A single television episode."""

    season: int
    episode: int
    title: str


@dataclass(frozen=True, slots=True)
class MovieItem:
    """A main feature movie presentation."""

    title: str
    edition: str | None = None


@dataclass(frozen=True, slots=True)
class ExtraItem:
    """A bonus feature, trailer, deleted scene, or short."""

    title: str
    season: int | None = None
    episode: int | None = None
    category_hint: ExtraCategory | None = None


@dataclass(frozen=True, slots=True)
class MusicTrackItem:
    """An individual music / audio CD track."""

    disc_number: int
    track_number: int
    title: str
    artist: str | None = None
    isrc: str | None = None


@dataclass(frozen=True, slots=True)
class UnclassifiedItem:
    """Fallback catalog item when a provider defines a custom/other item type."""

    title: str
    raw_type: str


type CatalogItem = EpisodeItem | MovieItem | ExtraItem | MusicTrackItem | UnclassifiedItem


@dataclass(frozen=True, slots=True)
class CatalogTrack:
    """Metadata description of a single track/playlist on a cataloged disc."""

    index: int
    source_name: str
    duration_sec: int | None
    match_keys: tuple[MatchKey, ...]
    audio_languages: tuple[str, ...] = ()
    item: CatalogItem | None = None
    unrippable_reason: str | None = None


@dataclass(frozen=True, slots=True)
class CatalogDisc:
    """Complete catalog metadata for a matched physical disc."""

    disc_name: str
    release_title: str
    disc_format: str
    content_hash: str | None
    work: MediaWork
    tracks: tuple[CatalogTrack, ...]
