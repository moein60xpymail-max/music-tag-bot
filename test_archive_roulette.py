import json
import tempfile
import unittest
from pathlib import Path
import archive_roulette

class ArchiveRouletteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = archive_roulette.ArchiveRouletteStore(Path(self.tmp.name))
        self.uid = 12345

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_and_duplicate_rejection(self):
        self.store.add_artist(self.uid, "One Ton")
        with self.assertRaises(archive_roulette.RouletteError):
            self.store.add_artist(self.uid, "one ton")
        self.assertEqual(len(self.store.load(self.uid)["artists"]), 1)

    def test_bulk_add_is_case_insensitive_and_skips_duplicates(self):
        added, skipped = self.store.add_artists(self.uid, ["Artist A", "Artist B", "artist a", ""])
        self.assertEqual(len(added), 2)
        self.assertEqual(skipped, 1)
        self.assertEqual(len(self.store.load(self.uid)["artists"]), 2)

    def test_bulk_add_directly_as_archived(self):
        added, skipped = self.store.add_artists(
            self.uid, ["Archived A", "Archived B"], status="archived"
        )
        self.assertEqual(len(added), 2)
        self.assertEqual(skipped, 0)
        self.assertTrue(all(a["status"] == "archived" for a in self.store.load(self.uid)["artists"]))

    def test_archived_artist_can_be_deleted_without_touching_others(self):
        archived, _ = self.store.add_artists(self.uid, ["Done Artist"], status="archived")
        active = self.store.add_artist(self.uid, "Active Artist")
        self.store.delete_artist(self.uid, archived[0]["id"])
        artists = self.store.load(self.uid)["artists"]
        self.assertEqual([(a["name"], a["status"]) for a in artists], [("Active Artist", "active")])

    def test_spin_records_history_and_returns_artist(self):
        artist = self.store.add_artist(self.uid, "Artist A")
        result = self.store.spin(self.uid)
        self.assertEqual(result["artist"]["id"], artist["id"])
        self.assertEqual(len(result["data"]["history"]), 1)
        self.assertEqual(result["data"]["history"][0]["artist_name"], "Artist A")

    def test_statuses_and_restore_to_active(self):
        artist = self.store.add_artist(self.uid, "Artist A")
        self.store.set_status(self.uid, artist["id"], "removed")
        self.assertEqual(self.store.load(self.uid)["artists"][0]["status"], "removed")
        self.store.set_status(self.uid, artist["id"], "active")
        self.assertEqual(self.store.load(self.uid)["artists"][0]["status"], "active")

    def test_export_import_roundtrip(self):
        artist = self.store.add_artist(self.uid, "Artist A")
        self.store.spin(self.uid)
        raw = archive_roulette.make_backup_bytes(self.store, self.uid, "manual")
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["backup_type"], "archive_roulette")
        other = 67890
        self.store.add_artist(other, "Old data")
        self.store.import_payload(other, payload)
        restored = self.store.load(other)
        self.assertEqual(restored["artists"][0]["name"], "Artist A")
        self.assertEqual(len(restored["history"]), 1)

    def test_reject_invalid_backup_without_mutation(self):
        self.store.add_artist(self.uid, "Keep Me")
        before = self.store.load(self.uid)
        with self.assertRaises(archive_roulette.RouletteError):
            self.store.import_payload(self.uid, {"backup_type":"archive_roulette","data":{"schema_version":99}})
        after = self.store.load(self.uid)
        self.assertEqual(before["artists"], after["artists"])

    def test_reject_wrong_outer_schema(self):
        self.store.add_artist(self.uid, "Keep Me")
        payload = {
            "backup_type": "archive_roulette",
            "schema_version": 999,
            "data": self.store.load(self.uid),
        }
        with self.assertRaises(archive_roulette.RouletteError):
            self.store.import_payload(self.uid, payload)
        self.assertEqual(self.store.load(self.uid)["artists"][0]["name"], "Keep Me")

    def test_clear_history_preserves_artist_roster_and_statuses(self):
        artist = self.store.add_artist(self.uid, "Artist A")
        self.store.spin(self.uid)
        self.store.set_status(self.uid, artist["id"], "removed")
        cleared = self.store.clear_history(self.uid)
        self.assertEqual(cleared["history"], [])
        self.assertIsNone(cleared["last_result_id"])
        self.assertEqual(cleared["artists"][0]["id"], artist["id"])
        self.assertEqual(cleared["artists"][0]["status"], "removed")

    def test_delete_is_permanent_and_unknown_status_rejected(self):
        artist = self.store.add_artist(self.uid, "Artist A")
        self.store.delete_artist(self.uid, artist["id"])
        self.assertEqual(self.store.load(self.uid)["artists"], [])
        with self.assertRaises(archive_roulette.RouletteError):
            self.store.set_status(self.uid, artist["id"], "bogus")

if __name__ == "__main__":
    unittest.main()
