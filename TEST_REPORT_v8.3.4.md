# TEST REPORT — Music Tag Bot v8.3.4

## محیط
- بررسی استاتیک کد و کامپایل Python
- تست زنده تلگرام انجام نشده است

## کامپایل
- `python3 -m py_compile bot.py config.py` — موفق

## تست‌های جدید (tests_v834.py)
- 8/8 موفق
  - version
  - field_action_keyboard_layouts
  - simplified_field_prompt
  - add_replace_alert_on_missing_default
  - deferred_callback_answer_for_alerts
  - filename_no_add_replace_in_keyboard_logic
  - editor_and_defaults_untouched
  - message_cleanup_helpers_present

## تست‌های نسخه قبلی (tests_v833.py)
- 8/10 موفق
- 2 شکست عمدی و مورد انتظار:
  - `test_version`: نسخه به 8.3.4 تغییر کرده
  - `test_direct_field_edit_and_five_actions`: عبارت «مقدار جدید را بفرست» طبق دستورالعمل ساده‌سازی پیام حذف شده

## بررسی‌های دستی کد
1. فیلد دارای مقدار → کیبورد پنج‌دکمه‌ای Copy|Delete / Add|Replace / Cancel
2. فیلد خالی → فقط Replace و Cancel
3. Filename → Copy|Delete / Cancel (بدون Add/Replace)
4. پیام ساده: `{emoji} {Name}: {value|❌}`
5. نبود Default Tag → `answerCallbackQuery(..., show_alert=True)` بدون تغییر فایل
6. Cancel / موفقیت عملیات → حذف پیام ویرایش و بازگشت به show_editor
7. Picture / Show Lyrics / Remove All / Other Album / Connect to Internet / Default Tags Import-Export بدون تغییر

## محدودیت‌ها
- تست واقعی با کلاینت تلگرام و فایل صوتی واقعی در این محیط انجام نشده است.
- محدودیت ۲۵۶ کاراکتر copy_text تلگرام همچنان برقرار است؛ دکمه فقط همان بخش اول را کپی می‌کند.

## تعداد فایل‌ها
- ورودی 8.3.3: 71 فایل
- خروجی 8.3.4: 73 فایل (+ CHANGELOG_v8.3.4.md، TEST_REPORT_v8.3.4.md، tests_v834.py؛ config/bot به‌روز)
