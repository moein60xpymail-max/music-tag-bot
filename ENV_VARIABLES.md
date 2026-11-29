# Environment variables — Music Tag Bot v8.2.2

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

## Lyrics (v8.2.2)
No environment variable is required for lyrics.
Lyrics are fetched from the public LRCLIB API (https://lrclib.net).
- Free, no API key
- Automatic when using Connect to Internet
- Rate limits may apply; failures do not block metadata research
- Paste Lyrics is only offered for high/medium-confidence plain-text matches

Notes:
- Without any of the optional keys the bot still performs full free multi-source research (Deezer + MusicBrainz + Cover Art Archive + Apple Search fallback) and independent LRCLIB lyrics lookup.
- AI is used only for candidate re-ranking; it never invents metadata and never blocks the research flow when unavailable.
