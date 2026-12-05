# CHANGELOG — Music Tag Bot v9.0.1

## Auto Archive cover delivery
- Fixed automatic archive delivery: the worker now creates a Telegram-compatible JPEG thumbnail from the original embedded MP3 APIC cover and passes it to `send_audio`.
- The original embedded cover is still restored to the processed MP3 before sending.
- Thumbnail preparation failures are logged per track without interrupting the archive queue.

