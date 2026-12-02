# CHANGELOG — Music Tag Bot v8.3.5

## مبنای نسخه
- این بسته بر پایه نسخه 8.3.4 ساخته شده است.
- تمام فایل‌ها، منوها، تنظیمات Default Tags و رفتارهای نسخه 8.3.4 حفظ شده‌اند مگر جایی که این نسخه صراحتاً تغییر می‌دهد.

## Convert Artist (Album Tools)
- دکمه **🔄 Convert Artist** به منوی Album Tools اضافه شد.
- ورود به تب، پیام و کیبورد قبلی را حذف می‌کند؛ Back به ابزارهای آلبوم بازمی‌گردد.
- عملیات‌ها:
  - Artist ← Album Artist
  - Album Artist ← Artist
  - Reformat with Main Artists
  - Find & Replace در فیلد Artist
  - Set Artist برای همه ترک‌های آلبوم
- سایر تگ‌ها و کاور حفظ می‌شوند؛ در خطا از بکاپ موقت rollback می‌شود.

## Statistics (Admin)
- گزینه **📊 Statistics** در پنل `/admin`.
- نمایش آمار امروز، این هفته، این ماه و مجموع کل.
- شمارنده‌ها: آهنگ‌های پردازش‌شده، عملیات ویرایش، فایل‌های ارسال‌شده، موفق و ناموفق.
- ذخیره‌سازی پایدار در `data/statistics.json` (باقی‌ماندن پس از Restart).

## Backup & Restore (Admin)
- گزینه **📦 Backup & Restore** در پنل `/admin`.
- Backup کامل ZIP با `manifest.json` و اعتبارسنجی hash/size.
- Restore کامل با تأیید کاربر و ارسال بکاپ rollback قبل از جایگزینی.
- Export / Import جداگانه برای Statistics.
- پوشش تنظیمات، Default Tags، admin registry، auto forward، آمار، آرشیو roulette، sessions و دیتابیس‌های مرتبط در صورت وجود.

## مدیریت پیام
- قابلیت‌های جدید از الگوی حذف پیام قبلی / بازسازی منوی والد پیروی می‌کنند.
- وضعیت waiting برای هر کاربر مستقل است.

## خارج از محدوده عمومی
- جزئیات داخلی دستورهای مخفی در changelog عمومی ذکر نمی‌شوند.
