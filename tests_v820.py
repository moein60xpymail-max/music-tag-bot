"""Tests for Music Tag Bot v8.2.0 multi-source research engine."""
import unittest
from unittest.mock import patch, MagicMock
import internet_lookup


class MultiSourceResearchTests(unittest.TestCase):

    @patch("internet_lookup._get_json")
    def test_deezer_maps_metadata(self, get_json):
        get_json.return_value = {
            "data": [{
                "id": 99,
                "title": "Song",
                "title_short": "Song",
                "type": "track",
                "track_position": 3,
                "artist": {"name": "Artist"},
                "album": {
                    "title": "Album",
                    "cover_xl": "https://cdn-images.dzcdn.net/cover.jpg",
                },
                "link": "https://www.deezer.com/track/99",
            }]
        }
        result = internet_lookup._deezer_search("Song", "Artist")
        self.assertTrue(result)
        self.assertEqual(result[0]["title"], "Song")
        self.assertEqual(result[0]["artist"], "Artist")
        self.assertEqual(result[0]["album"], "Album")
        self.assertEqual(result[0]["track"], "3")
        self.assertIn("Deezer", result[0]["sources"])
        self.assertTrue(result[0]["cover_url"].startswith("https://cdn-images.dzcdn.net/"))

    @patch("internet_lookup._spotify_search", return_value=[])
    @patch("internet_lookup._discogs_search", return_value=[])
    @patch("internet_lookup._musicbrainz_search")
    @patch("internet_lookup._itunes_search", return_value=[])
    @patch("internet_lookup._deezer_search")
    def test_research_merges_deezer_and_mb(self, deezer, itunes, mb, discogs, spotify):
        deezer.side_effect = [
            [{"title": "Song", "artist": "Artist", "album": "Album", "year": "",
              "genre": "", "track": "1", "cover_url": "https://cdn-images.dzcdn.net/x.jpg",
              "sources": ["Deezer"]}],
            [],
        ]
        mb.return_value = [{
            "title": "Song", "artist": "Artist", "album": "Album",
            "albumartist": "Main Artist", "year": "2022", "genre": "",
            "track": "", "cover_url": "", "sources": ["MusicBrainz"],
            "mbid": "mbid-1", "release_id": "rel-1",
        }]
        results = internet_lookup.research_music("Song", "Artist", "Album")
        self.assertTrue(results)
        top = results[0]
        self.assertEqual(top["title"], "Song")
        self.assertIn("Deezer", top["sources"])
        self.assertIn("MusicBrainz", top["sources"])
        self.assertIn(top["confidence"], ("High", "Medium", "Low"))
        self.assertIn("source_text", top)

    def test_empty_query(self):
        self.assertEqual(internet_lookup.research_music("", "", ""), [])

    def test_score_prefers_clean_over_remix(self):
        clean = {"title": "Song", "artist": "Artist", "album": "Album"}
        remix = {"title": "Song (Remix)", "artist": "Artist", "album": "Album"}
        s_clean = internet_lookup._score("Song", "Artist", "Album", clean)
        s_remix = internet_lookup._score("Song", "Artist", "Album", remix)
        self.assertGreater(s_clean, s_remix)

    def test_format_research_result_has_real_newlines(self):
        song = {
            "title": "T", "artist": "A", "album": "Al",
            "albumartist": "AA", "year": "2020", "genre": "Rock",
            "track": "1", "cover_url": "http://x", "source_text": "Deezer",
            "confidence": "High", "ai_analysis": "Not configured",
        }
        text = internet_lookup.format_research_result(song)
        self.assertIn("\n", text)
        self.assertNotIn("\\n", text)
        self.assertIn("MUSIC RESEARCH RESULTS", text)
        self.assertIn("Title: T", text)

    def test_download_cover_rejects_unknown_host(self):
        with self.assertRaises(ValueError):
            internet_lookup.download_cover("https://evil.example.com/cover.jpg")

    def test_ai_available_false_without_key(self):
        # Ensure no accidental requirement
        import os
        old = os.environ.pop("AI_API_KEY", None)
        try:
            self.assertFalse(internet_lookup._ai_available())
        finally:
            if old is not None:
                os.environ["AI_API_KEY"] = old

    @patch("internet_lookup._get_json")
    def test_one_source_failure_does_not_stop(self, get_json):
        # First call (Deezer) fails, second (MusicBrainz) succeeds via side_effect on research internals
        def side_effect(url, *a, **kw):
            if "deezer" in url:
                raise ConnectionError("down")
            if "musicbrainz" in url:
                return {"recordings": [{
                    "id": "mb1",
                    "title": "Song",
                    "artist-credit": [{"name": "Artist", "artist": {"name": "Artist"}}],
                    "releases": [{"id": "r1", "title": "Album", "date": "2020"}],
                }]}
            return {}
        get_json.side_effect = side_effect
        # Also patch itunes / optional to avoid extra noise
        with patch("internet_lookup._itunes_search", return_value=[]), \
             patch("internet_lookup._discogs_search", return_value=[]), \
             patch("internet_lookup._spotify_search", return_value=[]):
            results = internet_lookup.research_music("Song", "Artist")
        self.assertTrue(results)
        self.assertEqual(results[0]["title"], "Song")


if __name__ == "__main__":
    unittest.main()
