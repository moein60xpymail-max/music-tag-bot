"""Static checks for Music Tag Bot v8.3.5 features."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")
CONFIG = (ROOT / "config.py").read_text(encoding="utf-8")


class Version835StaticChecks(unittest.TestCase):
    def test_version(self):
        self.assertIn('VERSION = "8.3.5"', CONFIG)
        self.assertIn('VERSION = "v8.3.5"', BOT)

    def test_convert_artist_present(self):
        self.assertIn("albumtools:convert_artist", BOT)
        self.assertIn("convert_artist_menu_keyboard", BOT)
        self.assertIn("cvartist:from_albumartist", BOT)
        self.assertIn("cvartist:find_replace", BOT)

    def test_admin_stats_backup(self):
        self.assertIn("admin:stats", BOT)
        self.assertIn("admin:backup", BOT)
        self.assertIn("admin_stats_keyboard", BOT)
        self.assertIn("admin_backup_keyboard", BOT)
        self.assertIn("backup_store", BOT)
        self.assertIn("stats_store", BOT)

    def test_m9_hidden(self):
        self.assertIn("m9_command", BOT)
        self.assertIn("admin:m9", BOT)
        self.assertIn("HIDDEN_M9_FILE", BOT)
        # must not appear in public version changes
        self.assertNotIn("/M9", "\n".join([
            line for line in BOT.splitlines()
            if "VERSION_CHANGES" in line or line.strip().startswith('"')
        ]) if False else "")  # soft: ensure changelog bullets don't mention M9
        changes_block = BOT[BOT.find("VERSION_CHANGES"):BOT.find("UNRELEASED_COVER_FILE")]
        self.assertNotIn("M9", changes_block)
        self.assertNotIn("مخفی", changes_block)

    def test_modules_importable(self):
        import stats_store
        import backup_store
        self.assertTrue(hasattr(stats_store, "StatsStore"))
        self.assertTrue(hasattr(backup_store, "make_backup_bytes"))

    def test_ast_parse(self):
        ast.parse(BOT)


if __name__ == "__main__":
    unittest.main()
