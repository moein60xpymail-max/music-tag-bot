# Music Tag Bot v8.2.0

Telegram bot for editing MP3 tags, researching music metadata from multiple free sources, album/archive workflows, audio fingerprinting and more.

## v8.2.0 — Multi-Source Music Research

### What changed
- **iTunes is no longer a primary source.** Research now starts with **Deezer** and **MusicBrainz** (+ Cover Art Archive). Apple Search remains only as a non-blocking fallback.
- Optional **Discogs** and **Spotify** when the corresponding environment keys are set.
- Optional **AI ranking** (OpenAI-compatible) — fully modular; the bot works without any AI key.
- Clean result messages with real line breaks and a standard layout.
- **Cancel** properly clears research messages and returns to the main editor without changing any tags.
- All previous features (Single / Album / Archive modes, Other Album rules, Lyrics field, scanners, admin panel, …) are preserved.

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
1. Obtain an API key from any provider that implements the OpenAI Chat Completions API.
2. Set:
   ```bash
   export AI_API_KEY=sk-...
   # optional:
   export AI_BASE_URL=https://api.openai.com/v1
   export AI_MODEL=gpt-4o-mini
   ```
3. Restart the bot. The research results will show `🧠 AI Analysis: Completed` when the call succeeds.
4. If the key is missing or the call fails, deterministic ranking continues normally — no paid request is forced.

### Free-source limitations
- Catalog coverage varies, especially for regional and independent releases.
- MusicBrainz rate-limit ≈ 1 request per second is respected.
- Match confidence is a heuristic; always verify before applying tags.
- Full copyrighted lyrics are **never** downloaded or written. Existing Lyrics tags stay unchanged.

### Quick start
```bash
pip install -r requirements.txt
export BOT_TOKEN=...
export OWNER_ID=...
python bot.py
```

See `CHANGELOG_v8.2.0.md` for the full list of changes and remaining limitations.
