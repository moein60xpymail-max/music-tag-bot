"""Static checks for Music Tag Bot v8.3.7 Source Channel and navigation fixes."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")
CONFIG = (ROOT / "config.py").read_text(encoding="utf-8")


class Version837Tests(unittest.TestCase):
    def test_version(self):
        self.assertIn('VERSION = "8.3.7"', CONFIG)
        self.assertIn('VERSION = "v8.3.7"', BOT)

    def test_addsource_and_sources_commands(self):
        self.assertIn('BotCommand("addsource"', BOT)
        self.assertIn('BotCommand("sources"', BOT)
        self.assertIn("async def addsource_command", BOT)
        self.assertIn("async def sources_command", BOT)
        self.assertIn('CommandHandler("addsource"', BOT)
        self.assertIn('CommandHandler("sources"', BOT)

    def test_source_slot_in_picker_and_setup(self):
        self.assertIn('slot == "source"', BOT)
        self.assertIn("req_id = 3", BOT)
        self.assertIn('get_af_channel(context, "source"', BOT)
        self.assertIn('await _start_channel_setup(update, context, "source")', BOT)

    def test_channelstatus_includes_source(self):
        self.assertIn("وضعیت کانال‌ها", BOT)
        self.assertIn("۳) Source:", BOT)
        self.assertIn("/addsource", BOT)

    def test_media_group_uses_source_not_slot1(self):
        # MG path must request source slot
        self.assertIn('get_af_channel(context, "source", uid)', BOT)
        # Must not still require setchannel1 as the only staging channel for MG
        self.assertIn("/addsource", BOT)
        # Single-track AF path remains
        self.assertIn('data.startswith("autofw:album_send:")', BOT)
        self.assertIn("send_processed_to_channel", BOT)

    def test_unreleased_deletes_menu(self):
        # All three options should delete the unreleased menu
        idx = BOT.find('if data == "unrel:replace":')
        self.assertGreater(idx, 0)
        block = BOT[idx:idx + 2500]
        self.assertIn("safe_delete_message(query.message)", block)
        self.assertIn('if data == "unrel:keep":', block)
        self.assertIn('if data == "unrel:cancel":', block)
        # cancel returns to editor
        cancel_idx = block.find('if data == "unrel:cancel":')
        self.assertGreater(cancel_idx, 0)
        self.assertIn("show_editor", block[cancel_idx:])

    def test_setdefault_returns_to_menu(self):
        idx = BOT.find('if waiting.startswith("setdefault:")')
        self.assertGreater(idx, 0)
        block = BOT[idx:idx + 2000]
        self.assertIn("defaults_fields_keyboard(mode, current)", block)

    def test_ast(self):
        ast.parse(BOT)


if __name__ == "__main__":
    unittest.main()
