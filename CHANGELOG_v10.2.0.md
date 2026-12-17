# Changelog — v10.2.0

- `/facounts` now creates a fresh screen on every command invocation instead of editing a stale screen from an earlier session. The previous screen is deleted only as optional UI cleanup.
- Album Mode now requests the album cover image before asking for the main album artists.
- The cover file ID is retained during the album workflow and sent to each selected Auto Forward destination before that destination receives album tracks.
- The cover post uses the exact existing Album Summary builder, including confirmed summary edits (track titles, artists, durations, totals, and track list).
- If the summary exceeds Telegram's 1024-character photo-caption limit, the cover is sent first and the full summary is sent as the immediately following text message; it is not truncated.
- After every track in the album has been successfully delivered to a destination, the cover message is pinned when the bot has permission. Pin failure does not invalidate track delivery or counter updates.
- Full Archive track counters now update for every destination whose chat ID is registered in Dynamic AF, including when that destination was selected through a legacy fixed slot (1 or 2), not only `dyn_` slots.
- Album counters increase only when every original album track is available for forwarding and all album tracks have reached the `sent` state for that destination. The cover and Album Summary are never counted as tracks.
- Single-track Auto Forward counter updates also use destination registration rather than relying only on the `dyn_` slot prefix.
- `/version` displays only the v10.2.0 change list.

## Operational notes

- The bot needs `can_post_messages` to publish the cover and tracks.
- Pinning requires the bot to have the channel permission to pin messages (`can_pin_messages`).
- If pinning is denied, the cover and summary remain published but are not pinned.
- The counter only increments for successful audio sends to channels already registered in Dynamic AF and having a saved counter record.
- For summaries longer than Telegram's photo-caption limit, the full summary is sent as a separate text message immediately after the cover; Telegram does not support longer photo captions.
- Live Telegram delivery, permissions, and behavior after deployment must be verified with the actual bot token.
