# Changelog — v10.1.1

- Changes Full Archive counter publishing from in-place message editing to publishing a fresh message after successful forwarding.
- The replacement counter is sent as a new channel post, so it appears below the newly forwarded track or album and becomes the newest channel message.
- The previous managed counter message is deleted only after Telegram confirms that the replacement message was sent.
- If sending the replacement counter fails, the previous counter is left intact.
- If deleting the previous counter fails, the new counter is still the newest message; the old post may remain above it and should be removed manually if necessary.
- Applies to the existing successful Dynamic AF single-track, album-track, album-completion, and completed Media Group counter update paths.
- `/version` lists only the changes for v10.1.1.

## Notes

- The bot needs permission to post messages in the Full Archive channel.
- Deleting the previous managed counter requires permission to delete channel messages.
- This update does not change counter arithmetic, album grouping, operation-idempotency, backup format, or initial counter registration.
- Live Telegram delivery and channel permission behavior must be verified after deployment with the actual bot token.
