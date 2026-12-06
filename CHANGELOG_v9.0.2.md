# Music Tag Bot v9.0.2

## Fixes
- Auto Archive output filenames now use the same naming rules as interactive Apply Default Tags.
- Other Album tracks use `Album Artist Ft. Guest Artist - Title`.
- Thumbnail bytes are retained and a fresh upload stream is created for each send attempt, including after Telegram RetryAfter/Flood Control pauses.
- Explicit "Start from beginning" resets queue statuses and per-run outcomes, and bypasses stale destination-index duplicate matches for that fresh run. Resume remains separate.

## Notes
- Existing interactive/manual archive behavior is unchanged.
- Telegram live delivery and Flood Control behavior require verification on the deployed bot.
