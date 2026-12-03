"""Focused tests for v8.3.8 source counter reset isolation."""
import tempfile
import unittest
from pathlib import Path
import channel_repo


class SourceCounterResetTests(unittest.TestCase):
    def test_reset_only_selected_owner_and_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            channel_repo.init_db(data_dir)
            channel_repo.upsert_track(data_dir, 11, "source_a", -1001, 1, title="A1")
            channel_repo.upsert_track(data_dir, 11, "source_a", -1001, 2, title="A2")
            channel_repo.upsert_track(data_dir, 11, "source_b", -1002, 1, title="B1")
            channel_repo.upsert_track(data_dir, 22, "source_a", -2001, 1, title="Other owner")

            deleted = channel_repo.clear_source_tracks(data_dir, 11, "source_a")

            self.assertEqual(deleted, 2)
            self.assertEqual(channel_repo.count_tracks(data_dir, 11, "source_a"), 0)
            self.assertEqual(channel_repo.count_tracks(data_dir, 11, "source_b"), 1)
            self.assertEqual(channel_repo.count_tracks(data_dir, 22, "source_a"), 1)

    def test_invalid_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                channel_repo.clear_source_tracks(Path(tmp), 11, "dest")


if __name__ == "__main__":
    unittest.main()
