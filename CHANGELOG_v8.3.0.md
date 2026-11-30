# CHANGELOG — Music Tag Bot v8.3.0

## Summary
Adds an independent Archive Roulette module with persistent per-user artist data and JSON backup/restore. Also aligns the runtime version identifiers to `v8.3.0` / `8.3.0`.

## Archive Roulette
- Adds `🎯 Archive Roulette` to the main reply keyboard.
- Adds an animated spin flow and records each successful selection in history.
- Supports adding one artist or bulk-adding a newline-separated artist list, with case-insensitive duplicate detection; paginated browsing/management of active/removed/archived lists, changing artist state, restoring an artist to the active pool, and permanently deleting an artist from the master list after confirmation.
- Uses stable UUID-based artist IDs; list order changes do not change identity.
- Stores data per Telegram user in `DATA_DIR/archive_roulette/<user_id>.json`.
- Preserves up to 5,000 most recent spin-history entries.

## JSON backup
- After every successful spin, generates a complete JSON snapshot and sends it to the user's private chat with the bot.
- Manual Backup creates and sends a fresh complete JSON snapshot on demand.
- Ordinary artist-list and status changes do not send automatic backups.
- Restore accepts only `.json` Telegram Documents for Archive Roulette.
- Validates backup type, schema version, artist records, unique IDs/names, statuses, and history structure before showing a confirmation.
- Current data is not changed before confirmation.
- Before replacement, the bot sends a rollback backup; if that delivery fails, restore is cancelled.
- Invalid or unsupported files leave current data unchanged.
- Backup files contain no bot token or API credentials.

## Version alignment
- `bot.py`: `VERSION = "v8.3.0"`.
- `config.py`: `VERSION = "8.3.0"`.
- `/version` displays the 8.3.0 feature list.

## Scope protection
- Existing Single, Album, Archive, Self-Scan, Audio Scanner, tag editing, lyrics lookup, and channel repository code paths were not intentionally redesigned.
- No changes were made to the separate tag-defaults JSON export/import workflow.

## Operational notes
- Local roulette state is persisted in `DATA_DIR`; if the host uses ephemeral storage, restore from the JSON file sent in Telegram after redeploy.
- Automatic backup is triggered by successful spins only. Manual backup is available for other changes.
- Telegram delivery requires the bot to be online and able to message the user privately. Delivery failure is logged and surfaced; it is not reported as successful.
