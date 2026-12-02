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

class Version833StaticChecks(unittest.TestCase):
    def test_version(self):
        self.assertIn('VERSION = "8.3.3"', CONFIG)

    def test_editor_button_order(self):
        body = section("def main_editor_keyboard", "def field_action_keyboard")
        self.assertLess(body.index('Unreleased Track'), body.index('callback_data="action:save"'))
        self.assertLess(body.index('callback_data="action:save"'), body.index('callback_data="album:back"'))

    def test_field_action_menu(self):
        body = section("def field_action_keyboard", "def confirm_remove_keyboard")
        self.assertNotIn('✏️ Edit', body)
        self.assertIn('copy_text=CopyTextButton', body)
        self.assertIn('callback_data="action:cancel_field"', body)
        self.assertIn('callback_data=f"delete:{field}"', body)
        self.assertIn('callback_data=f"add:{field}"', body)
        self.assertIn('callback_data=f"replace:{field}"', body)

    def test_direct_field_edit_and_five_actions(self):
        keyboard = section("def field_action_keyboard", "def confirm_remove_keyboard")
        self.assertNotIn("✏️ Edit", keyboard)
        self.assertIn('callback_data=f"add:{field}"', keyboard)
        self.assertIn('callback_data=f"replace:{field}"', keyboard)
        self.assertIn('copy_text=CopyTextButton', keyboard)
        handler = section('if data.startswith("field:"):', 'if data.startswith(("add:", "replace:"))') 
        self.assertIn('context.user_data["waiting"] = field', handler)
        self.assertIn('مقدار جدید را بفرست', handler)

    def test_add_replace_use_saved_defaults_without_mutating_config(self):
        handler = section('if data.startswith(("add:", "replace:")):', 'if data.startswith("delete:")')
        self.assertIn('get_user_defaults(query.from_user.id)', handler)
        self.assertIn('_default_mode(defaults, field)', handler)
        self.assertIn('new_value = default_value', handler)
        self.assertIn(r'f"{current_value}\n\n{default_value}"', handler)
        self.assertIn('set_tag(path, field, new_value)', handler)

    def test_album_group_field_callbacks_use_selected_key(self):
        body = section('if data.startswith("afield:")', 'if data == "album:exit"')
        self.assertIn('context.user_data["album_all_key"] = key', body)
        self.assertIn('context.user_data["album_selected_key"] = key', body)
        self.assertIn('waiting"] = "album_selected_value"', body)

    def test_group_select_all_buttons(self):
        body = section("def album_select_keyboard", "def album_tools_keyboard")
        self.assertIn('callback_data="album:select_all"', body)
        self.assertIn('callback_data="album:select_none"', body)

    def test_album_wizard_confirmation_and_back(self):
        for callback in ("albumwizard:artists_ok", "albumwizard:artists_back",
                         "albumwizard:name_ok", "albumwizard:name_back"):
            self.assertIn(callback, BOT)
        self.assertIn('r"\\s*(?:,|\\n)\\s*"', BOT)

    def test_saved_album_output_back_button(self):
        body = section('if data == "action:save":', "def _parse_track_disc")
        self.assertIn('callback_data="album:back"', body)

    def test_album_summary_cancel_keeps_original_summary(self):
        body = section('if data.startswith("albumsummary:"):', 'if data == "album:save_all":')
        self.assertIn("original Album Summary message is intentionally kept visible", body)

if __name__ == "__main__":
    unittest.main()
