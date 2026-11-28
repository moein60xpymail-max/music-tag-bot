# Music Tag Bot v8.1.2

## v8.1.2 — Free Multi-Source Music Research
- Removes the mandatory Genius integration and `GENIUS_ACCESS_TOKEN` requirement.
- `Connect to Internet` now searches free public sources: Apple/iTunes Search and MusicBrainz.
- Performs up to three distinct iTunes search passes plus one MusicBrainz recording search, then ranks and merges candidate results.
- Shows source provenance and a heuristic match-confidence label; this is a similarity score, not a guarantee.
- On candidate selection, MusicBrainz can enrich genre, album artist, track position and Cover Art Archive artwork when available.
- No paid AI API key is required. This version uses deterministic matching and source aggregation, not an LLM.
- Full copyrighted lyrics are not fetched or written; existing Lyrics tags remain untouched.
- Missing values never overwrite existing tags.

### Environment
Required existing variables remain unchanged:
- `BOT_TOKEN`
- `OWNER_ID` (as used by the existing deployment)

No `GENIUS_ACCESS_TOKEN` or OpenAI API key is required.

### Free-source limitations
- Free catalog coverage varies, especially for regional and independent releases.
- MusicBrainz asks clients to keep requests near one request per second.
- Apple/iTunes Search results are not guaranteed to include every track or metadata field.
- Match confidence is a heuristic ranking aid; verify the chosen release before applying tags.



# v8.1.1

- اصلاح Other Album: مقدار Year فعلی بدون تغییر می‌ماند و مقدار پیش‌فرض سال (از جمله 2026) اعمال نمی‌شود.
- تغییر نام دکمه به Connect to Internet.
- گسترش جست‌وجو با MusicBrainz برای Album، Album Artist، Genre و Track Number.
- دریافت کاور از Cover Art Archive یا تصویر Genius در صورت دسترس بودن و امکان انتخاب مستقل آن.
- امکان انتخاب مستقل Title، Artist، Album، Album Artist، Year، Genre، Track Number و Cover Art یا Apply All.
- فیلدهای پیدا نشده اعمال نمی‌شوند و مقدار قبلی آن‌ها حفظ می‌شود.
- Lyrics همچنان به‌صورت خودکار دریافت نمی‌شود.
