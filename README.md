# Music Tag Bot v8.2.2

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
