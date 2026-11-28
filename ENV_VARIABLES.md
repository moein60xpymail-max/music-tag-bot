# Environment variables — Music Tag Bot v8.2.0

## Required
BOT_TOKEN=          # Telegram bot token from @BotFather
OWNER_ID=           # Your numeric Telegram user id

## Optional (data)
DATA_DIR=data       # Directory for sessions, archives, covers (default: data)

## Optional (music sources — never required)
DISCOGS_TOKEN=              # Discogs personal access token
DISCOGS_KEY=                # Discogs application key
DISCOGS_SECRET=             # Discogs application secret
SPOTIFY_CLIENT_ID=          # Spotify app client id
SPOTIFY_CLIENT_SECRET=      # Spotify app client secret

## Optional (AI ranking — never required)
AI_API_KEY=                 # OpenAI-compatible API key
AI_BASE_URL=https://api.openai.com/v1
AI_MODEL=gpt-4o-mini

Notes:
- Without any of the optional keys the bot still performs full free multi-source research (Deezer + MusicBrainz + Cover Art Archive + Apple Search fallback).
- AI is used only for candidate re-ranking; it never invents metadata and never blocks the research flow when unavailable.
