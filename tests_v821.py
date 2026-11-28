"""Unit tests for Music Tag Bot v8.2.1 — independent Lyrics via LRCLIB."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import internet_lookup


class LyricsFetchTests(unittest.TestCase):
    def test_empty_query(self):
        result = internet_lookup.fetch_lyrics("", "")
        self.assertEqual(result["status"], "not_found")
        self.assertEqual(result["lyrics"], "")

    def test_format_includes_lyrics_section(self):
        song = {
            "title": "Test",
            "artist": "Artist",
            "album": "Album",
            "albumartist": "",
            "year": "2020",
            "genre": "Rock",
            "track": "1",
            "cover_url": "",
            "source_text": "Deezer",
            "confidence": "High",
            "ai_analysis": "Not configured",
            "lyrics_info": {
                "status": "found",
                "lyrics": "Line one\nLine two",
                "source": "LRCLIB",
                "confidence": "High",
                "match_title": "Test",
                "match_artist": "Artist",
                "link": "https://lrclib.net/1",
                "message": "ok",
            },
        }
        text = internet_lookup.format_research_result(song, song)
        self.assertIn("📝 Lyrics:", text)
        self.assertIn("Line one", text)
        self.assertIn("Paste Lyrics", text)
        self.assertNotIn("Lyrics are never auto-downloaded", text)

    def test_format_not_found(self):
        song = {
            "title": "X",
            "artist": "Y",
            "lyrics_info": {
                "status": "not_found",
                "lyrics": "",
                "message": "Lyrics Not Found",
            },
        }
        text = internet_lookup.format_research_result(song, song)
        self.assertIn("Lyrics Not Found", text)

    def test_format_link_only_disables_paste_hint(self):
        song = {
            "title": "X",
            "artist": "Y",
            "lyrics_info": {
                "status": "found_link_only",
                "lyrics": "",
                "message": "Multiple close matches",
                "link": "https://lrclib.net/search?q=x",
            },
        }
        text = internet_lookup.format_research_result(song, song)
        self.assertIn("Paste Lyrics is disabled", text)
        self.assertIn("https://lrclib.net", text)

    def test_lyrics_score_prefers_clean_over_remix(self):
        clean = {"trackName": "Song", "artistName": "Band", "instrumental": False}
        remix = {"trackName": "Song (Remix)", "artistName": "Band", "instrumental": False}
        s_clean = internet_lookup._lyrics_score("Song", "Band", clean)
        s_remix = internet_lookup._lyrics_score("Song", "Band", remix)
        self.assertGreater(s_clean, s_remix)

    def test_fetch_lyrics_handles_api_error(self):
        with patch.object(internet_lookup, "_lrclib_get_json", side_effect=RuntimeError("down")):
            result = internet_lookup.fetch_lyrics("Imagine", "John Lennon")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["lyrics"], "")
        self.assertIn("unavailable", result["message"].lower())

    def test_fetch_lyrics_not_found_when_no_matches(self):
        with patch.object(internet_lookup, "_lrclib_get_json", return_value=[]):
            result = internet_lookup.fetch_lyrics("ZzzUnknownTrack999", "Nobody")
        self.assertEqual(result["status"], "not_found")
        self.assertEqual(result["lyrics"], "")

    def test_fetch_lyrics_found_high_confidence(self):
        sample = [
            {
                "id": 1,
                "trackName": "Imagine",
                "artistName": "John Lennon",
                "albumName": "Imagine",
                "duration": 183,
                "instrumental": False,
                "plainLyrics": "Imagine there's no heaven\nIt's easy if you try",
            }
        ]
        with patch.object(internet_lookup, "_lrclib_get_json", return_value=sample):
            result = internet_lookup.fetch_lyrics("Imagine", "John Lennon")
        self.assertEqual(result["status"], "found")
        self.assertIn("Imagine there's no heaven", result["lyrics"])
        self.assertEqual(result["confidence"], "High")
        self.assertEqual(result["source"], "LRCLIB")

    def test_ambiguous_matches_become_link_only(self):
        sample = [
            {
                "id": 1,
                "trackName": "Song A",
                "artistName": "Band",
                "instrumental": False,
                "plainLyrics": "aaa",
            },
            {
                "id": 2,
                "trackName": "Song B",
                "artistName": "Band",
                "instrumental": False,
                "plainLyrics": "bbb",
            },
        ]
        # Force similar scores by using a vague query that matches both poorly but above threshold
        with patch.object(internet_lookup, "_lyrics_score", side_effect=[0.80, 0.79]):
            with patch.object(internet_lookup, "_lrclib_get_json", return_value=sample):
                result = internet_lookup.fetch_lyrics("Song", "Band")
        self.assertEqual(result["status"], "found_link_only")
        self.assertEqual(result["lyrics"], "")

    def test_research_music_still_works_without_lyrics(self):
        # Smoke: empty title+artist still returns []
        self.assertEqual(internet_lookup.research_music("", ""), [])


if __name__ == "__main__":
    unittest.main()
