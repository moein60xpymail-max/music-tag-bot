import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")
CONFIG = (ROOT / "config.py").read_text(encoding="utf-8")


def section(start, end):
    a = BOT.index(start)
    b = BOT.index(end, a)
    return BOT[a:b]


class Version834StaticChecks(unittest.TestCase):
    def test_version(self):
        self.assertIn('VERSION = "8.3.4"', CONFIG)
        self.assertIn('VERSION = "v8.3.4"', BOT)

    def test_field_action_keyboard_layouts(self):
        body = section("def field_action_keyboard", "def confirm_remove_keyboard")
        # Copy button text is plain "Copy" (with emoji ok)
        self.assertIn('📋 Copy', body)
        self.assertNotIn("Copy (max 256", body)
        self.assertNotIn("Copy to Clipboard", body)
        # Layout uses copy_text native
        self.assertIn("copy_text=CopyTextButton", body)
        # Delete / Add / Replace / Cancel present
        self.assertIn('callback_data=f"delete:{field}"', body)
        self.assertIn('callback_data=f"add:{field}"', body)
        self.assertIn('callback_data=f"replace:{field}"', body)
        self.assertIn('callback_data="action:cancel_field"', body)
        # Filename special path
        self.assertIn('if field == "filename":', body)
        # Empty vs non-empty branches
        self.assertIn("has_value", body)
        self.assertIn("_field_is_empty", body)

    def test_simplified_field_prompt(self):
        handler = section('if data.startswith("field:"):', 'if data.startswith(("add:", "replace:"))')
        self.assertIn("FIELD_EMOJI", handler)
        self.assertIn("FIELD_DISPLAY_NAME", handler)
        self.assertIn('display_value = "❌" if is_empty else str(current)', handler)
        self.assertIn('prompt = f"{emoji} {name}: {display_value}"', handler)
        # Old verbose prompt must be gone
        self.assertNotIn("مقدار فعلی", handler)
        self.assertNotIn("مقدار جدید را بفرست", handler)

    def test_add_replace_alert_on_missing_default(self):
        handler = section('if data.startswith(("add:", "replace:")):', 'if data.startswith("delete:")')
        self.assertIn("show_alert=True", handler)
        self.assertIn("Default Tag", handler)
        self.assertIn("set_tag(path, field, new_value)", handler)
        self.assertIn(r'f"{current_value}\n\n{default_value}"', handler)

    def test_deferred_callback_answer_for_alerts(self):
        # Early answer is skipped for add/replace/delete so show_alert works
        head = section("async def button_handler", "# ---------- Archive Roulette")
        self.assertIn("needs_deferred_answer", head)
        self.assertIn('data.startswith(("add:", "replace:", "delete:"))', head)

    def test_filename_no_add_replace_in_keyboard_logic(self):
        body = section("def field_action_keyboard", "def confirm_remove_keyboard")
        # Filename branch returns before Add/Replace rows for empty/non-empty tags
        fn_idx = body.index('if field == "filename":')
        add_idx = body.index('callback_data=f"add:{field}"')
        self.assertLess(fn_idx, add_idx)

    def test_editor_and_defaults_untouched(self):
        # Picture / Show Lyrics / Remove All / Other Album / Connect to Internet still present
        body = section("def main_editor_keyboard", "def field_action_keyboard")
        self.assertIn('callback_data="action:picture"', body)
        self.assertIn('callback_data="action:showlyrics"', body)
        self.assertIn('callback_data="action:remove"', body)
        self.assertIn('callback_data="action:other_album"', body)
        self.assertIn('callback_data="internet:start"', body)
        self.assertIn('callback_data="action:defaults"', body)

    def test_message_cleanup_helpers_present(self):
        self.assertIn("async def send_temporary_chat_prompt", BOT)
        self.assertIn("async def clear_active_prompt", BOT)
        self.assertIn("async def safe_delete_message", BOT)


if __name__ == "__main__":
    unittest.main()
