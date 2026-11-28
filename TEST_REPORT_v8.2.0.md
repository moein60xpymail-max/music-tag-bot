# Test report — Music Tag Bot v8.2.0

Date: 2026-11-28

## Syntax
- `python3 -m py_compile internet_lookup.py` → OK
- `python3 -m py_compile config.py` → OK
- `python3 -m py_compile bot.py` → OK

## Unit tests
- `python3 -m unittest tests_v820.py -v` → 8 tests, all OK
  - Deezer mapping
  - Merge Deezer + MusicBrainz
  - Empty query
  - Remix down-ranking
  - Real newlines in formatted result
  - Cover host allow-list
  - AI disabled without key
  - One source failure does not stop research
- `python3 -m unittest tests_smoke.py tests_v812.py` → OK (previous research tests still pass because `_itunes_search` is retained as fallback)

## Manual / offline checks performed
- `internet_lookup.format_research_result` produces real newlines (no literal `\n`).
- `VERSION` is `8.2.0` in both `config.py` and `bot.py`.
- Cancel handler clears `internet_pending`, `internet_candidates`, `internet_msg_ids`, deletes research messages and calls `show_editor`.
- Apply path still never writes empty values and never touches Lyrics.
- No mandatory paid API or Genius token remains.

## Tests that require live network / keys (not executed as success)
- Live Deezer / MusicBrainz / Cover Art Archive round-trips (need outbound HTTPS).
- Discogs / Spotify / AI ranking (need valid keys).
These are intentionally optional; the engine degrades gracefully when they are absent.

## Remaining limitations
See CHANGELOG_v8.2.0.md.
