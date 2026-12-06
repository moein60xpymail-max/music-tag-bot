# Music Tag Bot v9.1.1

## Summary

Critical fix for the `/poster` workflow. The original artist photo is no longer edited, cropped, filtered, resized, or overlaid with text. The bot sends the exact same photo twice with two different Telegram captions.

## Changes

### Poster (`/poster`)

- Removed image composition that drew text, gradients, and graphics onto the photo (Pillow drawing / fonts).
- The user-supplied photo is sent unchanged twice (preferring Telegram `file_id` when available).
- **Full Archive caption** (exact structure):
  - `💯 Full Archive`
  - Artist as hashtag (`#Name_With_Underscores`); not bold/underline
  - Linked `🖇️ Click to Join` → active Destination invite for that user
  - Linked `🎵 Playnist` → fixed `https://t.me/Nistplay`
- **Playnist caption** (exact structure):
  - `💯 Full Archive`
  - Artist name as HTML `<b><u>…</u></b>`
  - Same linked Click to Join and Playnist
- Destination is still the user's currently active channel-repo destination; invite links are cached per user when possible; manual invite entry remains if the bot cannot create a link.
- Close button still cancels the flow and shows «فرایند پوستر بسته شد».

### Cleanup

- Font files (`FreeSans.ttf`, `FreeSansBold.ttf`) are no longer required for poster and were removed from the release package.
- Pillow remains in dependencies for MP3 cover normalization and Telegram thumbnails only.

### Preserved

- Artist Mapping (add / view / edit / delete, case-insensitive English match, applied before default tags and filename generation; no effect on Album Mode Convert Artist).
- Auto Archive, Default Tags, Archive Mode, Album Mode, cover preservation, Telegram Audio output, flood control, user settings and `DATA_DIR` layout.
- Flat package layout for direct GitHub root upload.

### Version metadata

- `bot.py` `VERSION` / `VERSION_CHANGES`, `config.py`, `/version`, README, this changelog, and the test report all identify **9.1.1**.
