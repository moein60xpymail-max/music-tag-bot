# TEST REPORT — Music Tag Bot v9.1.1

Date: 2026-12-06

## Scope

Static verification of the v9.1.1 release package after fixing `/poster` and cleaning obsolete files. Live Telegram / Worker runs were not available in this environment.

## Checks performed

| # | Check | Result |
|---|--------|--------|
| 1 | Python syntax of all `.py` files (`ast.parse`) | PASS |
| 2 | ZIP integrity (`zip -T`) | PASS |
| 3 | File count in ZIP | 20 files |
| 4 | No directories inside ZIP (flat root only) | PASS |
| 5 | Only `CHANGELOG_v9.1.1.md` and `TEST_REPORT_v9.1.1.md` (no older CHANGELOG/TEST_REPORT) | PASS |
| 6 | Poster no longer calls image composition / draw / font APIs | PASS (code review) |
| 7 | `finish_poster_generation` sends original photo twice via `file_id` or raw bytes | PASS (code review) |
| 8 | Full Archive caption uses hashtag form; Playnist uses `<b><u>` | PASS (code review) |
| 9 | Click to Join uses destination URL; Playnist uses `https://t.me/Nistplay` | PASS |
| 10 | Artist Mapping helpers and handlers still present | PASS (code review) |
| 11 | Version strings are `9.1.1` / `v9.1.1` in `bot.py`, `config.py`, `/version` text | PASS |
| 12 | Font files removed; Pillow kept for cover helpers | PASS |

## Not run (environment limits)

- End-to-end Telegram message exchange for `/poster`
- Live Destination invite-link creation against a private channel
- Runtime Auto Archive + Artist Mapping on real MP3 files
- Worker / deploy smoke test

These require a bot token, Telegram network, and a configured Destination channel. Logic was reviewed against the v9.1.0 handlers; only the image-generation path was replaced.

## Conclusion

Package is ready for GitHub root upload and deployment. Primary regression risk is limited to caption HTML and Destination resolution, both of which reuse the previous invite-cache path.
