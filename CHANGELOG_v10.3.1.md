# Changelog v10.3.1 — Playnist Mini App bridge

- Preserves the existing bot and its DATA_DIR storage model.
- Adds an outbound authenticated snapshot bridge for Dynamic Auto Forward archives, Full Archive counters, and aggregate statistics.
- Adds owner-only `/appcode` command that publishes a one-time five-minute login code to the companion API.
- Snapshot sync runs every 60 seconds when `PLAYNIST_API_URL` and `PLAYNIST_SYNC_SECRET` are configured.
- The bot does not accept inbound API traffic and does not expose its Telegram token.
- No existing JSON or SQLite data is migrated or modified by the sync bridge.

This release does not yet expose track playback, editing, or restore features in the Mini App.
