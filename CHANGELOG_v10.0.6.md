# Changelog — v10.0.6

- Fixes the TXT-file manifest intake path: after a valid `archive-v1` manifest is received, the bot now asks for the archive's main artist before showing Manual/Automatic mode choices.
- Keeps the same target-artist confirmation, edit, and back flow for both pasted-text and uploaded-TXT manifest paths.
- Stores the artist prompt message ID so the confirmation replaces the prompt instead of leaving stale prompt messages behind.
- Corrects whitespace normalization and newline rendering in the artist prompt/confirmation flow.
- Preserves the v10.0.5 Other Album rules and all unrelated features.
