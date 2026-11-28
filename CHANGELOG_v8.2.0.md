# Music Tag Bot v8.2.0

## v8.2.0 — Multi-Source Music Research Engine

### Music research engine
- **iTunes is no longer a primary/exclusive source.** It remains only as a non-blocking fallback.
- Free primary sources (no API key required):
  - **Deezer** public search API
  - **MusicBrainz** recording + release lookup
  - **Cover Art Archive** (via MusicBrainz release IDs)
- Optional sources (activated only when the corresponding environment variables are set):
  - **Discogs** (`DISCOGS_TOKEN` or `DISCOGS_KEY` + `DISCOGS_SECRET`)
  - **Spotify** client-credentials (`SPOTIFY_CLIENT_ID` + `SPOTIFY_CLIENT_SECRET`)
- If any single source fails, the engine continues with the remaining sources.
- Results are merged by normalised (title, artist, album), ranked by similarity, and labelled High / Medium / Low confidence.
- Remix / live / edit variants are down-ranked when the query itself does not indicate them.
- Per-field source provenance is retained (`field_sources`).
- Missing fields never overwrite existing tags; empty values are never applied.

### Optional AI analyser
- Fully modular. Enabled only when `AI_API_KEY` is present.
- Compatible with any OpenAI-style `/chat/completions` endpoint.
- Configurable via `AI_BASE_URL` (default `https://api.openai.com/v1`) and `AI_MODEL` (default `gpt-4o-mini`).
- Role: re-rank candidates and flag inconsistencies — never invents metadata.
- If the AI call fails or is absent, the deterministic multi-source ranking still works.

### Cancel button
- Cancelling research or field selection now:
  1. Clears temporary selection state
  2. Deletes research / selection messages
  3. Does **not** modify any tags
  4. Restores the main editor menu for the same file
  5. Preserves path, original cover, and edit mode (Single / Album / Archive)

### Result display
- Real newlines (no raw `\n` strings).
- Standard layout with Title / Artist / Album / Album Artist / Year / Genre / Track / Cover.
- Sources, confidence and AI status shown clearly.
- Telegram caption / message length limits respected.

### Preserved features
- Single Mode, Album Mode, Archive Mode
- Audio Scanner, Archive Self-Scan, Auto Forward
- Channel settings, admin panel, queue system
- MP3 tag editing, APIC cover handling
- Default tags, Other Album rules, Unreleased Track
- Lyrics field is never altered by music research
- Other Album rules unchanged (Year, Album, Track Number, Disc Number, Album Artist, Ft. filename, cover)

### Environment variables
| Variable | Required | Purpose |
|----------|----------|---------|
| `BOT_TOKEN` | Yes | Telegram bot token |
| `OWNER_ID` | Yes | Owner user id |
| `DATA_DIR` | No | Data directory (default `data`) |
| `DISCOGS_TOKEN` | No | Discogs personal token |
| `DISCOGS_KEY` / `DISCOGS_SECRET` | No | Discogs application credentials |
| `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` | No | Spotify client credentials |
| `AI_API_KEY` | No | OpenAI-compatible API key for ranking |
| `AI_BASE_URL` | No | Base URL (default OpenAI) |
| `AI_MODEL` | No | Model name (default `gpt-4o-mini`) |

### Known limitations
- Free catalog coverage varies for regional / independent releases.
- MusicBrainz rate-limit ≈ 1 request/second is respected.
- Discogs / Spotify / AI features stay disabled until their keys are supplied.
- Match confidence is a heuristic; always verify before applying tags.
- Full copyrighted lyrics are never fetched or written.
