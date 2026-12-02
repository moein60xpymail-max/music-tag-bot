# CHANGELOG — Music Tag Bot v9.0.0

## Highlights
- Global temporary menu/message cleanup on priority paths
- Archive Roulette: 3-option post-spin menu; backup only on real status changes; direct transfer to archived with status_history
- Archive Album Mode: persistent multi-album collect → match → edit pipeline integrated with Album Mode tooling
- Auto Forward: real media groups with 4–10 grouping algorithm
- Convert Artist (album-level exact token replace)
- Statistics panel + Export/Import + full data backup
- /M9 secret command
- Select All / Deselect All; Apply-to-All field buttons (Year fixed)
- Editor button order: Apply Default Tags → Unreleased Track → Save

## Modules
- `archive_album.py` — new persistent Archive Album session store
- `statistics.py` — unique active users and operation counters
- `archive_roulette.py` — APP_VERSION 9.0.0, status_history on set_status

## Compatibility
- Roulette schema_version 1 remains readable
- Statistics start empty at v9 deploy (no invented history)
