# Music Tag Bot v8.2.1

## v8.2.1 — Lyrics inside Connect to Internet

### Goal
Integrate **Lyrics search** into the existing **Connect to Internet** flow. No separate Lyrics button in the main menu. When the user picks a research match, the bot also looks up lyrics independently and, when permitted, offers **Paste Lyrics** to write them into the MP3 `Lyrics` tag only.

### Lyrics source
- **LRCLIB** (`https://lrclib.net`) — public HTTP API, no API key required.
- Crowdsourced plain (and synced) lyrics.
- Client identifies itself with `User-Agent` / `Lrclib-Client`.
- Rate limits apply; the bot treats failures as non-fatal.

### Behaviour
1. User taps **Connect to Internet** → multi-source metadata research (unchanged).
2. User selects a candidate → enrichment (MusicBrainz details, cover) **and** independent lyrics lookup.
3. Result message shows metadata + a **Lyrics** section.
4. Three states:
   - **found** (High/Medium confidence, plain text available): lyrics preview + **Paste Lyrics** button.
   - **found_link_only** (ambiguous match, low confidence, or uncertain licence for auto-paste): link only, no Paste button.
   - **not_found** / **error**: “Lyrics Not Found” or service-unavailable note; metadata flow continues.
5. **Paste Lyrics**:
   - Writes the displayed lyrics into the MP3 Lyrics tag via the existing `set_tag` path.
   - Does **not** change Artist, Title, Album, other tags.
   - Restores / preserves APIC cover from backup after the write.
   - Confirmation message is sent.

### Matching safeguards
- Artist + title similarity scoring (same normalisation as metadata).
- Remix / live / instrumental down-ranking when the query is a clean original.
- Ambiguous close matches → link only, no auto-paste.
- Lyrics search never raises into the metadata path.

### Modes
Works in **Single**, **Album**, and **Archive** modes: Paste Lyrics always targets the currently selected file path (`context.user_data["path"]`).

### Preserved from v8.2.0
- Deezer + MusicBrainz + Cover Art Archive (+ optional Discogs / Spotify / AI).
- Cancel cleanup, field toggle/apply, scanners, admin, queues, Other Album, Unreleased Track, Default Tags, Show Lyrics, etc.

### Limitations
- LRCLIB coverage is incomplete for rare / regional tracks.
- Full commercial licensing of lyrics is complex; Paste is intended for personal local tagging of the user’s own file. When confidence is low or matches are ambiguous, only a source link is shown.
- No paid lyrics API (Genius / Musixmatch keys) is required or shipped.
