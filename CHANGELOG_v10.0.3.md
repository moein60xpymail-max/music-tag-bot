# Changelog — v10.0.3

## Auto Caption button reliability

- Strengthened `is_auto_caption_menu_text` to reliably detect the main-menu button under all observed Telegram client variations:
  - exact string fast-path for the most common button texts
  - extraction of Persian letter sequences (ignores emoji, bidi controls, zero-width chars, spacing)
  - fallback that only requires the two Persian keywords «کپشن» and «خودکار» to be present (order-independent)
- Hardened the menu-open path:
  - clears any pending `waiting` / `auto_caption_channel_id` state
  - uses a zero-width space message for ReplyKeyboardRemove
  - wraps both replies in try/except so a transient TelegramError cannot silently swallow the menu
- No changes to caption storage, Dynamic AF synchronization, or the path that applies captions when forwarding tracks.

## Notes

- The full Auto Caption flow (main channel HTML template, shared FA template, per-archive overrides, Unreleased Track blockquote, linked Full Archive line on main) was already present and wired into `send_processed_to_channel` / `build_auto_caption`. This release only makes the entry-point button dependable.
