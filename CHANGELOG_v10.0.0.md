# Music Tag Bot v10.0.0

## Auto Caption and Dynamic Archive Integration

- Reorganized the main reply keyboard:
  - `📊 خلاصه آهنگ‌ها` beside `⚙️ تگ‌های پیش‌فرض`
  - `🎡 گردونه آرتیست‌ها` beside `📝 کپشن خودکار`
- Added the `📝 کپشن خودکار` management flow.
- Added editable HTML caption for the main Playnist channel.
- Added shared HTML caption for all Dynamic AF / FA archives.
- Added per-archive FA caption overrides. The archive picker reads the current Dynamic AF registry; new archives inherit the shared FA template unless overridden.
- Removing an archive from Dynamic AF also removes its per-archive caption override.
- Added `Unreleased Track` detection using the processed audio file's Album tag and renders it as Telegram HTML blockquote for both main and FA destinations.
- On the main-channel caption only, adds a linked `<Artist> Full Archive` line when the artist matches a registered Dynamic AF archive.
- Stores caption settings per Telegram user in `data/auto_captions.json` and includes that file in full backups.
- Corrected the Dynamic AF registration confirmation so newline characters render as actual line breaks rather than literal `\n`.

## Notes

- The main caption is applied to AF slot `1`; AF slot `2` uses the shared/per-archive FA caption. Dynamic AF destinations always use FA captions.
- Public archive links use the channel username. Private archive links use a saved invite link when Telegram allows the bot to create one.
- No live Telegram API or channel-permission test was performed in this build environment.
