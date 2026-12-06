# Music Tag Bot v9.1.3

## Summary

Artist Mapping display and multi-artist separator fixes.

## Changes

### Artist Mapping UI
- Each rule uses **one compact keyboard row** (label + edit + delete) so many rules stay visible.
- Menu text lists **all** rules and shows total count.
- Display ceiling raised from 30 to 80 rows; overflow is indicated.
- After save, screen message id is refreshed if Telegram had to send a new message.

### Multi-artist separator after Mapping
- Mapped Artist **tag** joins names with ` & ` (e.g. `A & B & C`).
- **Filename** still joins with comma via existing `generate_filename` / `split_artists` (e.g. `A , B , C - Title`).

### Version
- Metadata set to **9.1.3**.

### Preserved
- Poster caption behavior from 9.1.2, Auto Archive, Default Tags, Album Mode Convert Artist independence.
