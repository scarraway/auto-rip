"""Unit tests for riputils.parsers.discdb and riputils.parsers.plex."""
from __future__ import annotations

import unittest
from pathlib import Path

from riputils.domain.catalog import EpisodeItem, ExternalIds, ExtraItem, SeriesWork
from riputils.parsers.discdb import parse_cached_discdb_json, parse_discdb_triple
from riputils.parsers.plex import (
    find_matching_episode_filename,
    format_episode_filename,
    format_new_work_folder_name,
    matches_existing_work_folder,
    parse_plex_sections,
    plex_extra_subfolder,
    sanitize_filename,
)


class TestParsersDiscDbAndPlex(unittest.TestCase):
    def test_parse_real_cached_discdb_files(self) -> None:
        cache_dir = Path(__file__).resolve().parent.parent / "_cache"
        cache_files = sorted(cache_dir.glob("*.json"))
        if not cache_files:
            self.skipTest("No cached JSON fixtures present.")
        for cfile in cache_files:
            catalog = parse_cached_discdb_json(cfile.read_text(encoding="utf-8"))
            self.assertEqual(catalog.content_hash, cfile.stem.upper())
            self.assertGreater(len(catalog.tracks), 0)

    def test_parse_discdb_audio_tracks_and_episode_range(self) -> None:
        media = {"title": "Bluey", "year": 2018, "type": "Series", "externalids": {"tvdb": "353546"}}
        release = {"title": "Seasons 1-3"}
        disc = {
            "name": "Disc 1",
            "format": "Blu-Ray",
            "contentHash": "ABC123",
            "titles": [
                {
                    "index": 0,
                    "sourceFile": "00029.m2ts",
                    "duration": "0:07:20",
                    "segmentMap": "29",
                    "tracks": [{"type": "Audio", "languageCode": "fra"}, {"type": "Video"}],
                    "item": {"title": "Grandad", "type": "Episode", "season": "2", "episode": "27"},
                },
                {
                    "index": 1,
                    "sourceFile": "00000.mpls",
                    "duration": "1:29:14",
                    "segmentMap": "2,3,4",
                    "item": {"title": "Play All", "type": "Episode", "season": "2", "episode": "27-38"},
                },
                {
                    "index": 2,
                    "sourceFile": "00038.m2ts",
                    "duration": "0:01:19",
                    "segmentMap": "38",
                    "item": {"title": "Mower", "type": "Extra", "season": "0", "episode": "13"},
                },
            ],
        }
        cat = parse_discdb_triple(media, release, disc)
        self.assertIsInstance(cat.work, SeriesWork)
        self.assertEqual(cat.tracks[0].audio_languages, ("fra",))
        self.assertIsInstance(cat.tracks[0].item, EpisodeItem)
        self.assertIsNone(cat.tracks[1].item)
        self.assertIn("range skipped", (cat.tracks[1].unrippable_reason or "").lower())
        self.assertIsInstance(cat.tracks[2].item, ExtraItem)

    def test_plex_naming_and_section_parsing(self) -> None:
        self.assertEqual(sanitize_filename('Foo: Bar / Baz?'), "Foo - Bar - Baz")
        self.assertTrue(matches_existing_work_folder("Bluey (2018) {tvdb-353546}", "Bluey (2018)"))
        self.assertFalse(matches_existing_work_folder("Bluey (2020)", "Bluey (2018)"))

        ext = ExternalIds.from_mapping({"tvdb": "353546", "tmdb": "82728"})
        self.assertEqual(
            format_new_work_folder_name("Bluey (2018)", ext, is_series=True),
            "Bluey (2018) {tvdb-353546}",
        )
        self.assertEqual(
            format_episode_filename("Bluey (2018)", 2, 27, "Grandad: Visit?"),
            "Bluey (2018) - s02e27 - Grandad - Visit.mkv",
        )
        self.assertEqual(plex_extra_subfolder("Deleted Scene 1", 400, is_series=False), "Deleted Scenes")
        self.assertEqual(plex_extra_subfolder("Mower", 79, is_series=True), "Shorts")
        self.assertEqual(
            parse_plex_sections("  1: Movies\n  4: TV Shows \n"),
            {"Movies": 1, "TV Shows": 4},
        )
        self.assertEqual(
            find_matching_episode_filename(
                ["Show - s03e270.mkv", "Show - S03E27 - Custom Title.mp4"],
                season=3,
                episode=27,
            ),
            "Show - S03E27 - Custom Title.mp4",
        )
        self.assertIsNone(
            find_matching_episode_filename(["Show - s03e27.nfo"], season=3, episode=27)
        )


if __name__ == "__main__":
    unittest.main()
