# Test Report — v10.1.0

## Completed local checks

- Python compilation: all project Python modules compiled successfully.
- Counter parser: tested the plural album format (`3 تا آلبوم`), zero-album format (`بدون آلبوم`), and one-album format (`فقط 1 آلبوم`).
- Persian and Arabic-Indic digit normalization: verified.
- Counter rendering: verified transitions from 0 to 1 album, 1 to 2 albums, and preservation of the non-counter message body.
- Idempotency: applying the same operation ID twice increments the counter only once.
- Backup/Restore: verified that `full_archive_counts.json` is included in a generated full backup, passes manifest validation, and is restored with its stored counts.
- ZIP integrity: verified after final packaging.

## Not verified locally

- Real Telegram channel permissions and the ability to delete a forwarded original info post.
- Live channel posting/editing after deployment.
- End-to-end Auto Forward delivery to the user's registered channels.
- Real-world caption rendering in Telegram clients.

These require deployment with the actual bot token and channel permissions.
