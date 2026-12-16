## v10.1.0 — Full Archive counters + multi-artist links

- `/facounts` registers each Full Archive info post once and maintains album/music counts after successful Dynamic AF delivery.
- Counter records and managed message IDs are included in full Backup & Restore.
- Main-channel captions can display all matching Full Archive links in Artist-tag order.
- `/version` shows only the current release changes.

See `CHANGELOG_v10.1.0.md` and `TEST_REPORT_v10.1.0.md`.

---

# Music Tag Bot v10.1.0

## v10.0.0 — Auto Caption + Dynamic Archive Linking

- Adds configurable HTML captions for the main Playnist channel and Dynamic AF archives.
- Supports one shared FA caption plus per-archive overrides, automatically using the live Dynamic AF archive list.
- Adds Unreleased Track quote rendering based on the MP3 Album tag.
- Adds artist archive links to the main-channel caption when the artist matches a registered Dynamic AF archive.
- Reorganizes the main reply keyboard and fixes literal `\\\
` output in Dynamic AF registration confirmation.
- Includes auto-caption settings in full backups.

See `CHANGELOG_v10.0.0.md` and `TEST_REPORT_v10.0.0.md`.

---

# Music Tag Bot v9.2.0

## v9.2.0 — Artist Mapping display + separators

- Mapping list shows all rules (compact one-row keyboard, total count).
- After mapping, multi-artist **tag** uses ` & `; **filename** keeps comma separation.
- Poster caption behavior from 9.1.2 unchanged.

See `CHANGELOG_v9.2.0.md` and `TEST_REPORT_v9.2.0.md`.

## v9.0.0 — Configurable Audio Scanner + Auto Archive Processor
- Configurable, persistent A/B duplicate threshold.
- Manual / Automatic archive intake selection.
- Sequential automatic source retrieval, Default Tags application, destination delivery, and per-track reporting.
- Corrected Other Album protected fields: Album, Track Number, Album Artist only; Year and Disc Number follow Album Default Tags.
- Promotional `@` suffix cleanup in protected Other Album fields.

See `CHANGELOG_v9.0.0.md` and `TEST_REPORT_v9.0.0.md`.

---

# Music Tag Bot v8.3.3

## v8.3.3 — Album Mode navigation and editing fixes

- Album artist and album name setup now uses a staged confirmation flow; multiple artists can be entered one per line, and the user can go back to revise them.
- Editor fields now open an Add / Cancel / Delete action menu. Adding a value removes the temporary prompt before reopening the editor.
- Album track selection opens the selected track editor without leaving the previous picker menu behind.
- Saved album-track output includes **Back to Album** while preserving the sent audio/document message.
- **Save** is the final editor-menu button, with **Unreleased Track** immediately above it.
- Apply to All and Group Edit now use the field selected from the inline keyboard directly; the user is not asked to type the field name a second time.
- Group Edit includes Select All and Deselect All.
- Album Tools and Remove Artist flows use cleaner message transitions and provide return paths.
- Copy Tags uses an inline field picker instead of requiring comma-separated field names.
- Cancelling Album Summary editing returns to the still-visible original summary.

## v8.3.2 — Persian Roulette UI and cleaner navigation

- Renames the main-menu entry to **🎡 گردونه آرتیست‌ها** and localizes the Roulette screens.
- Roulette navigation now edits the current screen instead of stacking a new menu message for each submenu.
- Add Artist follows the same bottom Telegram keyboard pattern as channel selection: send one or multiple names, then confirm with **➕ افزودن آرتیست‌ها** or cancel with **❌ لغو** before saving.
- The add result updates the same screen; duplicate or invalid names are reported.
- History has its own screen, a Back button, and a two-step Clear History confirmation. Clearing history does not remove artists or change their statuses.
- Spin animation is longer, shows artist names with an ease-out rhythm, and ends on the exact artist already committed to the spin result.
- Existing JSON automatic/manual backup and restore behavior is preserved.

See `CHANGELOG_v8.3.3.md` and `TEST_REPORT_v8.3.3.md`.


## v8.3.0 — Archive Roulette + JSON Backup/Restore

- Adds a dedicated **Archive Roulette** entry to the main menu.
- Stores artists per Telegram user with stable IDs and three states: active, removed, archived.
- Supports spin, single or newline-separated bulk artist entry, paginated lists, restore an artist to the active pool, mark completed, delete from the master list, and view recent spin history.
- Sends one JSON backup to the user's private bot chat after each successful spin.
- Provides manual JSON backup at any time; adding/removing artists or changing status does not trigger an automatic backup.
- Restores only validated Archive Roulette JSON files. The user must confirm before replacement, and the bot sends a rollback backup first.
- Roulette data is stored under `DATA_DIR/archive_roulette/`; Telegram chat backups are the portable off-host copies.

**Important:** live Telegram delivery and end-to-end flows require deployment with a real bot token. Static and local unit tests do not prove Telegram network delivery.

See `CHANGELOG_v8.3.0.md` and `TEST_REPORT_v8.3.0.md`.


Telegram bot for editing MP3 tags, researching music metadata from multiple free sources, album/archive workflows, audio fingerprinting and more.

## v8.2.2 — Unified status messages (Album + Self-Scan)

Album Mode and Archive Self-Scan now use the **same single progress dashboard** as ordinary Archive Mode (Source A/B):

- One status message is sent at the start of intake.
- Each received file only **edits** that message (counts + last file name).
- No per-track notification messages.
- Final state shows «عملیات پایان یافت»; Check / Finish removes the status message and continues to the correct next step.

See `CHANGELOG_v8.2.2.md` and `TEST_REPORT_v8.2.2.md`.

## v8.2.1 — Lyrics inside Connect to Internet

### What changed
- **Lyrics search** is integrated into **Connect to Internet** (no separate main-menu button).
- After you select a research match, the bot looks up lyrics independently via **LRCLIB**.
- When a high/medium-confidence plain-text match is available, a **Paste Lyrics** button writes that text into the MP3 Lyrics tag only.
- Lyrics failures never stop metadata research; cover APIC and other tags stay untouched on paste.
- All previous features (Single / Album / Archive modes, Other Album rules, scanners, admin panel, multi-source research, optional AI) are preserved.

### Lyrics source (LRCLIB)
| Item | Detail |
|------|--------|
| Service | [LRCLIB](https://lrclib.net) public API |
| API key | **Not required** |
| Cost | Free (rate limits apply) |
| Activation | Automatic — no configuration |
| When Paste is disabled | No match, instrumental, low confidence, or ambiguous close matches → link only |

### Required environment variables
| Variable   | Description          |
|------------|----------------------|
| `BOT_TOKEN`| Telegram bot token   |
| `OWNER_ID` | Numeric owner user id|

### Optional environment variables
| Variable | Description |
|----------|-------------|
| `DATA_DIR` | Data directory (default `data`) |
| `DISCOGS_TOKEN` | Discogs personal access token |
| `DISCOGS_KEY` + `DISCOGS_SECRET` | Discogs application credentials |
| `SPOTIFY_CLIENT_ID` + `SPOTIFY_CLIENT_SECRET` | Spotify client-credentials |
| `AI_API_KEY` | OpenAI-compatible API key for candidate ranking |
| `AI_BASE_URL` | Base URL (default `https://api.openai.com/v1`) |
| `AI_MODEL` | Model name (default `gpt-4o-mini`) |

### Enabling AI (optional)
Same as v8.2.0 — set `AI_API_KEY` (and optional base/model) and restart. AI is ranking-only and never required.

### Free-source limitations
- Catalog coverage varies, especially for regional and independent releases.
- MusicBrainz rate-limit ≈ 1 request per second is respected.
- LRCLIB rate limits apply; failures are non-fatal.
- Match confidence is a heuristic; always verify before applying tags or pasting lyrics.

### Quick start
```bash
pip install -r requirements.txt
export BOT_TOKEN=...
export OWNER_ID=...
python bot.py
```

See `CHANGELOG_v8.2.1.md` for the full list of changes and remaining limitations.


## v8.3.2 — Archive Roulette archived-list management
- Fixed visible literal `\
` sequences in artist-add messages.
- Added direct bulk insertion into the archived list.
- Added paginated archived-artist deletion by inline buttons, with confirmation.
- Added exact-name typed deletion as an alternative, also requiring confirmation.
- Existing backup/restore and roulette behavior remain unchanged.


## v9.2.0 — Dynamic Auto Forward

Use `/dynamicaf` to register up to eight artist archive channels. The bot derives the artist name from a channel title ending in `Full Archive`. In Album Mode, registered main album artists are available as Media Group destinations, while registered guest artists are offered per track for individual forwarding.
