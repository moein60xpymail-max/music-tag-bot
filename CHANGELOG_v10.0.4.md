# Changelog — v10.0.4

## Archive Mode Auto Caption

- Connected the existing Auto Caption pipeline to Archive Mode’s automatic send path (`auto_archive_worker`).
- Before each `send_audio` to the repository destination channel, the bot now calls `build_auto_caption` with the correct mode:
  - `fa` by default (Full Archive / repository dest)
  - `main` only when the destination chat_id matches the user’s AF slot-1 (Playnist) channel
- Per-track behavior:
  - Shared FA template or per-archive override (from Dynamic AF registry + `auto_captions.json`)
  - Unreleased Track detection → Telegram HTML blockquote
  - Linked Full Archive line only when mode is `main`
- Caption is computed once per track (outside the RetryAfter retry loop) and applied to every successful send.
- No changes to menus, storage, Dynamic AF, media-group AF, or single-track AF paths.

## Notes

- Empty / unset captions still produce `caption=None` (no fabricated text, no parse_mode).
- Order of the archive queue and file handling are unchanged.
