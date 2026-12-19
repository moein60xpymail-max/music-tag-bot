# Music Tag Bot v10.4.0

- Added owner-only registration of the Playnist Import channel by forwarding any channel post to the bot in private chat.
- Stores channel metadata locally in `data/playnist_import_channel.json`.
- Publishes the registration to `POST /internal/v1/import-channel` using the existing `PLAYNIST_API_URL` and `PLAYNIST_SYNC_SECRET` settings.
- Does not download or import songs yet; this release only registers the Import channel.
- Existing bot workflows and archive snapshot sync remain unchanged.
