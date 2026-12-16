# Changelog — v10.1.0

- Adds `/facounts` to the Telegram command menu (hamburger menu) for managing Full Archive information-message counters.
- Provides an inline channel picker for registered Dynamic AF archives, a message-template intake flow, and Back navigation that edits the current screen rather than stacking old menus.
- Parses the existing album/music count lines, creates a bot-managed copy in the selected channel, and replaces the old forwarded post when Telegram permissions allow it.
- Automatically increments track counts after successful Dynamic AF single-track and album-track forwarding; when every track of an album has reached the same archive, the album count increases once.
- A completed Media Group increments one album and the number of tracks in that operation.
- Keeps Media Group album counting at one per completed operation even when Telegram splits the album into multiple media groups.
- Stores operation IDs to prevent duplicate counter increments on repeated callbacks.
- Adds `full_archive_counts.json` to full Backup & Restore, including counters, message IDs, templates, and idempotency records.
- Main-channel auto captions now include every registered Full Archive link matching the Artist tag, in Artist-tag order, without duplicates.
- `/version` now lists only the changes belonging to v10.1.0.

## Notes

- Initial registration is performed once per channel from `/facounts`: select the archive and forward its existing info post (preferred) or paste its text.
- The bot must be an administrator with permission to post messages. Deleting the old forwarded post additionally requires delete-message permission.
- If the info text is pasted rather than forwarded, the bot cannot identify the original channel message ID; the old post must be deleted manually.
- Full backups preserve the new counter data. If a hosting deployment wipes its persistent data directory, restore the latest full backup to recover it.
- Live Telegram delivery and permission behavior require deployment testing with the real bot token.
