# Music Tag Bot v9.2.0

## Changes

### Dynamic Auto Forward
- Added `/dynamicaf` to register up to 8 artist archive channels per Telegram user.
- Reuses Telegram's native channel picker and verifies the bot has channel posting permissions.
- Derives the artist name from the channel title by removing a trailing `Full Archive`.
- Matches the final Artist tag by exact normalized name only; no Artist Mapping aliases or fuzzy matching.
- Adds matching dynamic destinations to single-track Auto Forward.
- In Album Mode, Album Artist is used first for main album destinations; Artist is the fallback only when Album Artist is empty.
- Main album artist archives can receive Media Group; guest artist archives are shown per track and receive individual tracks only.

### Album Auto Forward menu
- Reordered the main menu: Playlist, Current Artist, registered main-artist destinations, Media Group, Source Channel cleanup, Selected Tracks, Skip.
- Converted the destination selectors into destination-selection buttons; Media Group remains the actual group-send action.
- Moved track selection, select all, clear all, send selected, and retry failed into the Selected Tracks submenu.
- Added a Back button that returns to the main menu without clearing selections.
- Added a direct Playlist action for selected tracks.
- Guest archive actions appear under their corresponding tracks.

### Media Group
- Fixed the 11-track split from `4 + 7` to `7 + 4`.
- Other partition rules and the existing staging/send/cleanup pipeline are preserved.

### Backup / Restore
- Added `dynamic_af_channels.json` to backup/restore.
- Corrected the channel database filename to `channel_repo.sqlite3`.
- Added missing persistent data files and directories: `repo_channels.json`, `artist_mappings.json`, `poster_settings.json`, `audio_scanner_settings.json`, `album_media_group.sqlite3`, and `self_scan/`.
\n\n## v9.2.1\n- Added `/dynamicaf` to Telegram's command menu.\n- Removed the fixed 8-channel limit for Dynamic AF.\n- Added per-archive deletion with confirmation and refreshed management view.\n