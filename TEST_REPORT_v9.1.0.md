# Test Report — Music Tag Bot v9.1.0

## Automated checks

Command:
`python -m pytest -q tests_v900.py tests_v902.py tests_v910.py`

Result: **16 passed**

Coverage added for v9.1.0:
- Runtime/config version synchronization and `/poster` command registration.
- Artist Mapping placement in Auto Archive and processing order before Default Tags and filename generation.
- Case-insensitive English alias matching, exact canonical spelling, and preserving unmatched collaborators.
- Per-user mapping storage and conflict handling.
- Separation from Album Mode's existing Convert Artist flow.
- Two distinct 1080×1350 poster renders from the same source photo.
- Current user's active Destination lookup, private invite-link caching, fixed Playnist URL, and Close navigation.
- Artist Mapping button in Archive Mode and slash-only Poster entry.

Existing regression checks from v9.0.0 and v9.0.2 were also run in the same test command.

## Syntax check

Command:
`python -m compileall -q .`

Result: **Passed** — all Python files compiled successfully.

## Manual / live checks not performed

- The bot was not connected to Telegram from this build environment.
- No live private-channel invite creation or deployed Worker test was performed.
- The build environment does not have `python-telegram-bot` installed, so a full runtime import was not available. Automated tests use source-level checks and isolated Pillow/mapping function tests.
- Private Destination invite generation still needs confirmation on the deployed bot. If Telegram denies invite-link permission, `/poster` asks for the invite URL manually.

## Important behavior

The poster images are static. The Click to Join and Playnist labels are printed on each image, while their actual clickable URLs are included in each Telegram photo caption.
