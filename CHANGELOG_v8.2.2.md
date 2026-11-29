# CHANGELOG — Music Tag Bot v8.2.2

## Summary
Unified status-message handling for **Album Mode** and **Archive Self-Scan** so both match the correct single-message progress behaviour of ordinary **Archive Mode** (Source A/B intake).

## Root cause
- **Album Mode**: After each accepted track the code both updated the shared progress dashboard *and* sent a separate `reply_text` confirmation. Users saw one fixed status message plus a flood of per-track messages.
- **Archive Self-Scan intake**: Every added track sent a new `reply_text` with count; no progress dashboard was used.

## Changes
1. **Shared progress dashboard**
   - Extended `update_progress_dashboard` with operation `"self_scan"`.
   - Title: «📥 دریافت آهنگ‌های آرشیو (Self-Scan)».
   - Buttons on the status message: «شروع اسکن آرشیو» (`sscan:run`) and «پایان دریافت» (`sscan:intake_done`).

2. **Album Mode intake**
   - Removed per-file success / skipped / failed `reply_text` notifications.
   - Only the single progress dashboard is created and edited (same pattern as Archive Source A/B).
   - `album:finish` still calls `finish_progress_dashboard(..., keep=False)` and opens the album overview.
   - `album:exit` now also closes and deletes the progress dashboard.

3. **Archive Self-Scan intake**
   - Replaced per-file `reply_text` with `update_progress_dashboard(..., operation="self_scan")`.
   - Duplicate files no longer spam a new message; the dashboard is refreshed instead.
   - New callback `sscan:intake_done`: deletes the status message and returns the user to the Self-Scan menu (Check behaviour).
   - `sscan:run` closes the intake dashboard before starting the scan worker.
   - `sscan:clear` also removes any active intake dashboard.

4. **Preserved behaviour**
   - Ordinary Archive Mode (Source A/B) is unchanged.
   - Single Mode, Audio Scanner, Auto Forward, admin panel, channel settings, queue, database/archive repo, tag editing and cover preservation are untouched.
   - Idle finalisation (`عملیات پایان یافت`) and rate-limited edits still apply to all three paths.

## Files touched
- `bot.py` only (progress dashboard + album/self-scan intake + callback handlers).

## Version
8.2.2
