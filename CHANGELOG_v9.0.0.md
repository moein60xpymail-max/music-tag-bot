# CHANGELOG — Music Tag Bot v9.0.0

## Audio Scanner A/B
- Added persistent per-user duplicate threshold settings (50–100%, quick choices 90/95/97/99 plus custom value).
- The configured threshold is now used by the active Source A/B fingerprint comparison instead of the hardcoded 99% threshold.
- Definite duplicates are excluded from the generated archive manifest; original Telegram source posts and media are untouched.

## Archive intake
- Added Manual / Automatic mode selection after an archive manifest is received.
- Manual mode retains the existing track-by-track workflow.
- Automatic mode retrieves source tracks from the connected channel repository, applies the user's saved Default Tags, and sends processed tracks to the configured destination one at a time.
- Added pause/resume, skip, cancel, destination duplicate check, queue-state journaling, and per-track outcome reporting.
- Individual track failures no longer stop the remaining queue.

## Other Album rules
- Only Album, Track Number, and Album Artist are protected.
- Year and Disc Number now follow the current Album Default Tags.
- Promotional `@` suffixes are removed from the three protected fields while preserving the text before `@`.
- Auto processing classifies Other Album using Album != Title, Track Number 2–30, and an exact split-artist match against the target artist.

## Navigation and release
- New scanner and archive-intake screens reuse/edit the active menu message where possible.
- Version metadata updated to 9.0.0.
- Existing v8.3.9 workflows and features retained.
