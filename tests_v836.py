"""Static checks for Music Tag Bot v8.3.6 Media Group path."""
import ast
import json
import tempfile
import unittest
from pathlib import Path

import album_media_group as amg

ROOT = Path(__file__).resolve().parent
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")
CONFIG = (ROOT / "config.py").read_text(encoding="utf-8")


class Version836Tests(unittest.TestCase):
    def test_version(self):
        self.assertIn('VERSION = "8.3.6"', CONFIG)
        self.assertIn('VERSION = "v8.3.6"', BOT)

    def test_partition_required_examples(self):
        self.assertEqual(amg.verify_partition_examples(), [])

    def test_partition_bounds(self):
        for n in range(0, 4):
            self.assertEqual(amg.partition_album_sizes(n), [])
        for n in range(4, 100):
            sizes = amg.partition_album_sizes(n)
            self.assertEqual(sum(sizes), n)
            self.assertTrue(all(4 <= s <= 10 for s in sizes))

    def test_store_roundtrip(self):
        s = amg.AlbumMediaGroupStore(tempfile.mkdtemp())
        tracks = [{"index": i, "filename": f"{i}.mp3"} for i in range(12)]
        op = s.create_operation(42, 100, 200, tracks)
        for i in range(12):
            s.mark_track_staged(op, i, 5000 + i, f"file{i}")
        self.assertTrue(s.all_tracks_staged(op))
        groups = s.ensure_groups(op)
        sizes = [len(json.loads(g["track_indexes_json"])) for g in groups]
        self.assertEqual(sizes, [8, 4])

    def test_mg_path_present_single_intact(self):
        self.assertIn("autofw:album_mg_send:", BOT)
        self.assertIn("run_album_media_group_pipeline", BOT)
        self.assertIn("autofw:album_send:", BOT)
        self.assertIn("send_processed_to_channel", BOT)
        self.assertIn('data.startswith("autofw:single")', BOT)
        self.assertIn("album_media_group", BOT)

    def test_ast(self):
        ast.parse(BOT)


if __name__ == "__main__":
    unittest.main()
