# Test Report — Music Tag Bot v10.0.0

## Completed checks

- Python syntax compilation passed for all Python modules in the release.
- Static checks confirmed:
  - version is `v10.0.0`;
  - main menu contains the requested paired layout;
  - auto-caption menu and all caption callback routes exist;
  - caption settings are stored per user;
  - shared and per-channel FA templates are supported;
  - FA archive choices are sourced from Dynamic AF;
  - Unreleased Track is read from the Album tag and rendered with HTML blockquote;
  - artist archive links are appended only in main caption mode;
  - auto-caption settings are included in full backups;
  - the Dynamic AF registration confirmation uses actual newline escapes.
- ZIP integrity check passed.

## Not tested live

- Telegram delivery and HTML rendering in real channels.
- Whether the bot has permission to create invite links for private archive channels.
- Exact matching behavior against the user's real artist tags and all Dynamic AF channel titles.
- Actual deployment environment and persistent `DATA_DIR` behavior.

## Important configuration assumption

The main Playnist channel is treated as Auto Forward slot `1`. Slot `2` and Dynamic AF destinations use FA captions. Verify that slot `1` is configured to the Playnist main channel before deployment.
