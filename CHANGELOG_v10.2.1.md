# Changelog — v10.2.1

- Fixed the Album Mode cover prompt lifecycle: remove the previous prompt and uploaded cover message, then track the next prompt as the active tab.
- Connected album cover + the existing Album Summary to the Media Group destination before audio groups are sent.
- Pin the cover (and a separately sent full summary when Telegram's caption limit requires it) only after every original album track is confirmed sent.
- Media Group track counts now use stable per-track operation IDs shared with the single-track AF route; cover and summary messages are never counted as tracks.
- Album count is added only after the complete original album is confirmed sent, using the same stable album operation ID as the regular AF route.
