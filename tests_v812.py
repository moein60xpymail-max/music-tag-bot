import unittest
from unittest.mock import patch
import internet_lookup


class FreeResearchTests(unittest.TestCase):
    @patch("internet_lookup._get_json")
    def test_itunes_maps_metadata(self, get_json):
        get_json.return_value = {"results": [{
            "trackName": "Song", "artistName": "Artist",
            "collectionName": "Album", "collectionArtistName": "Main Artist",
            "releaseDate": "2021-04-01T00:00:00Z",
            "primaryGenreName": "Hip-Hop/Rap", "trackNumber": 4,
            "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/a/100x100bb.jpg",
            "trackId": 123, "trackViewUrl": "https://music.apple.com/track/123"
        }]}
        result = internet_lookup._itunes_search("Song Artist")
        self.assertEqual(result[0]["title"], "Song")
        self.assertEqual(result[0]["year"], "2021")
        self.assertEqual(result[0]["track"], "4")
        self.assertEqual(result[0]["albumartist"], "Main Artist")
        self.assertIn("600x600bb", result[0]["cover_url"])

    @patch("internet_lookup._musicbrainz_search")
    @patch("internet_lookup._itunes_search")
    def test_research_merges_sources_and_ranks(self, itunes, mb):
        itunes.side_effect = [
            [{"title":"Song","artist":"Artist","album":"Album","year":"2021",
              "genre":"Rap","track":"4","cover_url":"","sources":["Apple/iTunes Search"]}],
            [],
        ]
        mb.return_value = [{
            "title":"Song","artist":"Artist","album":"Album","albumartist":"Main Artist",
            "year":"2021","genre":"","track":"","cover_url":"","sources":["MusicBrainz"],
            "mbid":"mbid","release_id":"rel"
        }]
        results = internet_lookup.research_music("Song", "Artist", "Album")
        self.assertTrue(results)
        self.assertEqual(results[0]["title"], "Song")
        self.assertIn("Apple/iTunes Search", results[0]["sources"])
        self.assertIn("MusicBrainz", results[0]["sources"])

    def test_no_empty_query(self):
        self.assertEqual(internet_lookup.research_music("", "", ""), [])


if __name__ == "__main__":
    unittest.main()
