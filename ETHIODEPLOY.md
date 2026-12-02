# EthioDeploy

1. Builder = Dockerfile
2. Start = `python bot.py`
3. Service = Background Worker (polling bot)
4. Deploy

## Persistent data
The bot stores admin registry, logs, and per-user Auto Forward destinations (`auto_forward_channels.json`) under `DATA_DIR` (default: `data/`). If the service filesystem is ephemeral, attach/configure a persistent volume in EthioDeploy and set `DATA_DIR` to its mounted directory. Otherwise managed admins and logs may be lost after a redeploy/restart.


## v9 data files under DATA_DIR
- `bot_statistics.json` — usage statistics (atomic writes)
- `archive_roulette/*.json` — per-user roulette state
- `admin_registry.json`, `auto_forward_channels.json`, `user_defaults.json`, `repo_channels.json`
- SQLite files for channel_repo / audio_scanner when used

Always mount a persistent volume and set `DATA_DIR` to that path on EthioDeploy.
