# Test report — Music Tag Bot v8.2.1

Date: 2026-11-28

## Syntax
- `python3 -m py_compile internet_lookup.py` → OK
- `python3 -m py_compile config.py` → OK
- `python3 -m py_compile bot.py` → OK

## Unit tests (v8.2.1)
- `python3 -m unittest tests_v821.py -v` → 10 tests, all OK
  - Empty lyrics query
  - Format result includes Lyrics section when found
  - Format “Lyrics Not Found”
  - Format link-only disables Paste hint
  - Remix down-ranking for lyrics score
  - API error → status=error, empty lyrics
  - Empty search results → not_found
  - High-confidence mock hit → status=found with plain text
  - Ambiguous close matches → found_link_only
  - research_music still returns [] for empty query

## Regression
- `python3 -m unittest tests_v820.py tests_smoke.py tests_v812.py` → 11 tests, all OK
  - Previous multi-source research, cover allow-list, AI-off, remix ranking still pass

## Live network checks performed
- LRCLIB search for “Imagine” / “John Lennon” → status=found, High confidence, lyrics length 639
- `research_music("Imagine", "John Lennon")` → 6 candidates, top match High confidence
- Lyrics service failure path exercised via mock (non-blocking)

## Handler / integration checks (code review + static)
1. Paste Lyrics writes only via `set_tag(path, "lyrics", …)` and restores APIC from backup → implemented
2. Other tags are not in the paste path → confirmed
3. Lyrics Not Found / error does not abort metadata → independent try/except around `fetch_lyrics`
4. Cancel still clears `internet_pending` / candidates / msg ids → unchanged
5. Keyboard shows Paste Lyrics only when `lyrics_info.status == "found"` and text present
6. Single / Album / Archive: path comes from `context.user_data["path"]` (same as apply) so paste targets the active track
7. No new main-menu Lyrics button; Connect to Internet remains the entry point
8. VERSION is `8.2.1` / `v8.2.1` in config.py and bot.py

## Tests that require full Telegram runtime / real MP3 (not executed as success here)
- End-to-end Telegram callback with a real uploaded MP3 and APIC round-trip
- Album Mode multi-track path isolation under live bot process
These need a running bot process and real media; logic is covered by the unit tests and the shared `path` / `set_tag` / `restore_cover_from_backup` code paths.

## Remaining limitations
See CHANGELOG_v8.2.1.md.
