# Music Tag Bot v9.1.0

## New features

### Artist Mapping (Archive Mode → Artist Mapping)
- Persistent rules are isolated per Telegram user.
- Supports multiple aliases pointing to one canonical artist name.
- English aliases match case-insensitively; canonical output preserves the exact spelling and casing entered by the user.
- Maps complete artist components only; unmatched collaborators remain unchanged.
- Mapping runs in Auto Archive after retrieving the source track and before applying Default Tags.
- Filename generation runs afterward using the final Artist tag.
- Add, view, edit, and delete rules are available. Conflicts are reported and do not silently overwrite an existing rule.
- Album Mode Convert Artist and ordinary incoming-track workflows are unchanged.

### Poster Generator (`/poster`)
- One command starts the workflow: send one photo, then the artist name.
- Produces two 4:5 JPEG images from the same photo:
  1. Full Archive: artist hashtag, not bold or underlined.
  2. Playnist: artist name in bold and underlined styling.
- Both images display Full Archive, Click to Join, and Playnist labels.
- Telegram captions contain clickable Click to Join and Playnist links.
- Playnist URL is fixed to `https://t.me/Nistplay`.
- Click to Join uses the current user's active Destination. Public channel usernames are linked directly; private channels use a cached invite link. If Telegram cannot provide an invite, the bot asks for a manual link.
- No separate destination list per artist is introduced.

### Navigation and version metadata
- Artist Mapping and Poster use a single replaceable screen with Back / Close controls; prompts do not accumulate.
- Runtime `VERSION`, `config.py`, `/version`, Telegram command menu, README, changelog, and test report identify v9.1.0.
- Existing v9.0.2 behavior is retained.

## Notes
- The bot must be an administrator of a private Destination channel with permission to create invite links for automatic invite-link generation.
- The poster images themselves are static; the two links are clickable in each Telegram photo caption.
