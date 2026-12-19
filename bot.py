import os
import asyncio
import time
import re
import json
import uuid
import shutil
import tempfile
import threading
import secrets
from types import SimpleNamespace
import html as html_module
from pathlib import Path
from collections import Counter
from dupes import classify as classify_duplicate, classify_detail
from audio_scanner import (
    AudioScannerStore, fpcalc_available, fingerprint_file, build_similarity_groups,
    DEFAULT_THRESHOLD, EXACT_THRESHOLD, REVIEW_THRESHOLD,
    analyze_local_file, similarity_between_analyses, content_hash_file,
)
from typing import Dict, List, Optional, Any
import self_scan
import channel_repo
import internet_lookup
import archive_roulette
import stats_store
import backup_store
import full_archive_counts
import album_media_group
import playnist_sync
from io import BytesIO

from PIL import Image

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    KeyboardButtonRequestChat,
    ReplyKeyboardRemove,
    BotCommand,
    CopyTextButton,
    InputMediaAudio,
    WebAppInfo,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
    TypeHandler,
    ApplicationHandlerStop,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, TimedOut, NetworkError, TelegramError, RetryAfter
from telegram.request import HTTPXRequest

from mutagen.mp3 import MP3
from mutagen.id3 import ID3, ID3NoHeaderError, TPUB, APIC
from music_tag import load_file as mt_load

# ==================== Escape helpers for Telegram parse modes ====================
def escape_md(text: Any) -> str:
    """Escape dynamic text for Telegram legacy Markdown (ParseMode.MARKDOWN)."""
    if text is None:
        return ""
    s = str(text)
    for ch in ("\\", "_", "*", "`", "["):
        s = s.replace(ch, "\\" + ch)
    return s


def escape_html(text: Any) -> str:
    """Escape dynamic text for Telegram HTML parse mode."""
    if text is None:
        return ""
    return html_module.escape(str(text), quote=False)



def ensure_mp3_filename(raw_name, title=None) -> str:
    """Build a usable .mp3 filename from Telegram Audio/Document metadata."""
    raw = (raw_name or "").strip()
    if raw.lower().endswith(".mp3"):
        return raw
    if raw:
        lower = raw.lower()
        for ext in (".m4a", ".aac", ".wav", ".ogg", ".flac", ".wma", ".mp4", ".mpeg", ".mpga"):
            if lower.endswith(ext):
                return raw[: -len(ext)] + ".mp3"
        # Titles like "01. Intro" must not be stripped by Path.stem
        return raw + ".mp3"
    if title and str(title).strip():
        return str(title).strip() + ".mp3"
    return "music.mp3"


def is_audio_mime(mime: str) -> bool:
    m = (mime or "").lower().strip()
    if not m:
        return True  # Telegram often omits mime for valid MP3
    if m.startswith("audio/"):
        return True
    if m in (
        "application/octet-stream",
        "application/mp3",
        "application/x-mp3",
        "binary/octet-stream",
    ):
        return True
    return False


def has_non_audio_extension(name: str) -> bool:
    lower = (name or "").lower()
    return any(
        lower.endswith(ext)
        for ext in (
            ".txt", ".json", ".jpg", ".jpeg", ".png", ".webp", ".gif",
            ".pdf", ".zip", ".rar", ".7z", ".doc", ".docx", ".csv",
        )
    )


def resolve_incoming_audio(message):
    """Resolve Telegram Audio or Document into processable MP3 media.

    Returns (media, source, name):
      media  – Audio or Document (or None)
      source – "audio" | "document" | None
      name   – filename ending with .mp3 when accepted as track
    """
    audio = getattr(message, "audio", None)
    document = getattr(message, "document", None)

    # 1) Native Telegram Music / Audio — always treat as valid track.
    #    file_name often lacks ".mp3"; mime may be missing. Trust the type.
    if audio is not None:
        name = ensure_mp3_filename(
            getattr(audio, "file_name", None),
            getattr(audio, "title", None),
        )
        return audio, "audio", name

    # 2) Document attachment
    if document is not None:
        mime = getattr(document, "mime_type", None) or ""
        fname = getattr(document, "file_name", None) or ""
        if mime.lower().startswith("image/"):
            return document, "document", fname or "file"
        if fname.lower().endswith(".mp3") or (
            is_audio_mime(mime) and not has_non_audio_extension(fname)
        ):
            return document, "document", ensure_mp3_filename(fname)
        # Not accepted as MP3 (e.g. manifest .txt) — caller decides
        return document, "document", fname or "file"

    return None, None, ""



# ==================== پایداری ارتباط و ارسال پیام ====================
def install_telegram_resilience():
    """Retry malformed-entity messages as plain text instead of losing them."""
    from telegram import Bot
    for method_name in (
        "send_message", "send_photo", "send_audio", "send_document",
        "edit_message_text", "edit_message_caption", "send_media_group",
    ):
        original = getattr(Bot, method_name)
        async def resilient(self, *args, __original=original, __name=method_name, **kwargs):
            try:
                return await __original(self, *args, **kwargs)
            except BadRequest as exc:
                msg = str(exc).lower()
                if (
                    "parse entities" not in msg
                    and "can't find end of the entity" not in msg
                    and "can't parse entities" not in msg
                ):
                    raise
                retry_kwargs = dict(kwargs)
                retry_kwargs["parse_mode"] = None
                retry_kwargs.pop("entities", None)
                # Captions on media group items may also need clearing
                media = retry_kwargs.get("media")
                if media:
                    cleaned = []
                    for item in media:
                        try:
                            if getattr(item, "parse_mode", None) or getattr(item, "caption", None):
                                item.parse_mode = None
                        except Exception:
                            pass
                        cleaned.append(item)
                    retry_kwargs["media"] = cleaned
                print(f"Telegram formatting fallback: {__name}: {exc}")
                return await __original(self, *args, **retry_kwargs)
        setattr(Bot, method_name, resilient)


async def download_to_drive_retry(tg_file, custom_path, attempts=3):
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            return await tg_file.download_to_drive(custom_path)
        except (TimedOut, NetworkError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == attempts:
                raise
            print(f"Telegram download retry {attempt}/{attempts-1}: {exc!r}")
            await asyncio.sleep(attempt * 1.5)
    raise last_error


async def download_as_bytearray_retry(tg_file, attempts=3):
    last_error = None
    for attempt in range(1, attempts + 1):
        try:
            return await tg_file.download_as_bytearray()
        except (TimedOut, NetworkError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt == attempts:
                raise
            print(f"Telegram byte download retry {attempt}/{attempts-1}: {exc!r}")
            await asyncio.sleep(attempt * 1.5)
    raise last_error


# ==================== تنظیمات ====================
TOKEN = os.getenv("BOT_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID", "0") or 0)
def _parse_admin_ids(raw: str):
    ids = set()
    for part in (raw or "").replace(" ", "").split(","):
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError:
            pass
    return ids
ADMIN_IDS = _parse_admin_ids(os.getenv("ADMIN_IDS", ""))
MAX_SIZE = 20 * 1024 * 1024
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
DEFAULTS_FILE = DATA_DIR / "user_defaults.json"
VERSION = "v10.7.0"
VERSION_CHANGES = [
    "ارسال مدت‌زمان ترک‌های صوتی (duration) به Playnist API هنگام ورود از کانال Import برای پشتیبانی پلیر",
    "افزودن ثبت امن کانال خصوصی Playnist Import از طریق فوروارد پیام کانال برای مالک ربات؛ ذخیره محلی و همگام‌سازی با Playnist API",
    "افزودن همگام‌سازی امن آمار و آرشیوها با Playnist API؛ بدون انتقال دیتای اصلی بات",
    "افزودن ورود یک‌بارمصرف و پنج‌دقیقه‌ای مینی‌اپ از طریق /appcode",
    "رفع مشکل اجرای مجدد /facounts؛ هر بار یک صفحه جدید و مستقل باز می‌شود",
    "اصلاح شمارنده Full Archive برای تمام مقصدهای ثبت‌شده در Dynamic AF، حتی وقتی از مسیر کانال‌های ثابت انتخاب شده باشند",
    "افزودن دریافت کاور آلبوم در ابتدای Album Mode و انتشار کاور همراه Album Summary پیش از آهنگ‌ها",
    "پین‌کردن پیام کاور پس از تکمیل موفق ارسال تمام ترک‌های آلبوم، در صورت داشتن مجوز",
    "کاور و متن Album Summary در شمارنده به‌عنوان آهنگ محاسبه نمی‌شوند",
]
UNRELEASED_COVER_FILE = DATA_DIR / "unreleased_track_cover.jpg"
ADMIN_REGISTRY_FILE = DATA_DIR / "admin_registry.json"
ADMIN_ACTIVITY_FILE = DATA_DIR / "admin_activity.log"
ADMIN_ERROR_FILE = DATA_DIR / "recent_errors.log"
AF_CHANNELS_FILE = DATA_DIR / "auto_forward_channels.json"
DYNAMIC_AF_FILE = DATA_DIR / "dynamic_af_channels.json"
AUTO_CAPTIONS_FILE = DATA_DIR / "auto_captions.json"
HIDDEN_M9_FILE = DATA_DIR / "hidden_m9.json"
STATS_FILE_HINT = DATA_DIR / "statistics.json"
BOT_STARTED_AT = time.time()

ARTIST_MAPPING_FILE = DATA_DIR / "artist_mappings.json"
POSTER_SETTINGS_FILE = DATA_DIR / "poster_settings.json"
PLAYNIST_URL = "https://t.me/Nistplay"


def _load_json_store(path: Path) -> dict:
    try:
        if path.exists():
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
    except Exception as exc:
        print(f"JSON store read error ({path.name}):", repr(exc))
    return {}


def _save_json_store(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_artist_mappings(user_id: int) -> list:
    rows = _load_json_store(ARTIST_MAPPING_FILE).get(str(user_id), [])
    return rows if isinstance(rows, list) else []


def save_artist_mappings(user_id: int, rows: list) -> None:
    store = _load_json_store(ARTIST_MAPPING_FILE)
    store[str(user_id)] = rows
    _save_json_store(ARTIST_MAPPING_FILE, store)


def _mapping_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def parse_artist_aliases(value: str) -> list:
    raw = re.split(r"[\n,;|]+", str(value or ""))
    result, seen = [], set()
    for part in raw:
        name = re.sub(r"\s+", " ", part).strip()
        key = _mapping_key(name)
        if name and key and key not in seen:
            seen.add(key)
            result.append(name)
    return result


def map_artist_value(artist_value: str, rules: list) -> tuple:
    """Map complete artist components only; unmatched names remain unchanged."""
    if not artist_value or artist_value == "—":
        return artist_value, 0
    lookup = {}
    for rule in rules or []:
        alias = str(rule.get("alias") or "").strip()
        canonical = str(rule.get("canonical") or "").strip()
        if alias and canonical:
            lookup[_mapping_key(alias)] = canonical
    parts = split_artists(str(artist_value))
    if not parts:
        parts = [str(artist_value).strip()]
    changed = 0
    output = []
    for part in parts:
        replacement = lookup.get(_mapping_key(part))
        if replacement is not None:
            output.append(replacement)
            if part != replacement:
                changed += 1
        else:
            output.append(part)
    return " & ".join(output), changed


def _poster_settings(user_id: int) -> dict:
    return _load_json_store(POSTER_SETTINGS_FILE).get(str(user_id), {}) or {}


def _save_poster_settings(user_id: int, settings: dict) -> None:
    store = _load_json_store(POSTER_SETTINGS_FILE)
    store[str(user_id)] = settings
    _save_json_store(POSTER_SETTINGS_FILE, store)


async def get_destination_join_url(bot, user_id: int, destination: dict) -> str:
    """Use public channel URL or a cached private invite for this user's active destination."""
    chat_id = int(destination["chat_id"])
    username = str(destination.get("username") or "").lstrip("@").strip()
    if username:
        return f"https://t.me/{username}"
    settings = _poster_settings(user_id)
    cache = settings.get("invite_cache") or {}
    cached = cache.get(str(chat_id))
    if cached and str(cached).startswith("https://t.me/"):
        return cached
    invite = await bot.create_chat_invite_link(chat_id=chat_id, name="Music Tag Bot Poster")
    url = invite.invite_link
    cache[str(chat_id)] = url
    settings["invite_cache"] = cache
    _save_poster_settings(user_id, settings)
    return url


def _artist_hashtag(artist: str) -> str:
    """Build a Telegram hashtag from artist name: spaces/non-word -> underscore."""
    tag = re.sub(r"[^\w]+", "_", str(artist or "").strip(), flags=re.UNICODE)
    tag = re.sub(r"_+", "_", tag).strip("_")
    return f"#{tag}" if tag else "#"


def _poster_full_archive_caption(artist: str, destination_url: str) -> str:
    """Caption for Full Archive: hashtag artist; emoji outside links; blank line between links."""
    hashtag = html_module.escape(_artist_hashtag(artist))
    dest = html_module.escape(destination_url, quote=True)
    play = html_module.escape(PLAYNIST_URL, quote=True)
    return (
        "💯 Full Archive\n\n"
        f"{hashtag}\n\n"
        f'🖇️ <a href="{dest}">Click to Join</a>\n\n'
        f'🎵 <a href="{play}">Playnist</a>'
    )


def _poster_playnist_caption(artist: str, destination_url: str) -> str:
    """Caption for Playnist: bold+underline artist; emoji outside links; blank line between links."""
    name = html_module.escape(str(artist or "").strip())
    dest = html_module.escape(destination_url, quote=True)
    play = html_module.escape(PLAYNIST_URL, quote=True)
    return (
        "💯 Full Archive\n\n"
        f"<b><u>{name}</u></b>\n\n"
        f'🖇️ <a href="{dest}">Click to Join</a>\n\n'
        f'🎵 <a href="{play}">Playnist</a>'
    )


def artist_mapping_keyboard(rows: list) -> InlineKeyboardMarkup:
    """One compact row per rule so many mappings stay visible in Telegram."""
    keys = [[InlineKeyboardButton("➕ افزودن قانون", callback_data="artistmap:add")]]
    for i, rule in enumerate(rows[:80]):
        alias = str(rule.get("alias") or "")[:16]
        canonical = str(rule.get("canonical") or "")[:16]
        label = f"{i+1}. {alias}←{canonical}"
        keys.append([
            InlineKeyboardButton(label, callback_data=f"artistmap:noop:{i}"),
            InlineKeyboardButton("✏️", callback_data=f"artistmap:edit:{i}"),
            InlineKeyboardButton("🗑", callback_data=f"artistmap:delete:{i}"),
        ])
    if len(rows) > 80:
        keys.append([InlineKeyboardButton(f"… و {len(rows) - 80} قانون دیگر", callback_data="artistmap:noop:0")])
    keys.append([InlineKeyboardButton("🔙 بازگشت به منوی آرشیو", callback_data="arch:menu")])
    return InlineKeyboardMarkup(keys)


def artist_mapping_menu_text(rows: list) -> str:
    if not rows:
        body = "هنوز قانونی ثبت نشده است."
    else:
        body = "\n".join(
            f"{i+1}. «{r.get('alias')}»  ←  «{r.get('canonical')}»"
            for i, r in enumerate(rows)
        )
        body = f"مجموع قوانین: {len(rows)}\n\n" + body
    return "🎭 مدیریت نام‌های جایگزین آرتیست‌ها\n\n" + body


def poster_close_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("✖️ بستن تنظیمات پوستر", callback_data="poster:close")]])


async def edit_user_screen(context, chat_id: int, message_id: int, text: str, reply_markup=None):
    try:
        await context.bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=text, reply_markup=reply_markup)
    except TelegramError:
        try:
            sent = await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)
            return sent.message_id
        except TelegramError:
            return message_id
    return message_id



async def finish_poster_generation(context, chat_id: int, user_id: int, artist: str, destination_url: str):
    """Send the original photo twice with two different captions. No image editing."""
    session = context.user_data.get("poster_session") or {}
    photo_file_id = session.get("photo_file_id")
    photo_bytes = session.get("photo")
    if not photo_file_id and not photo_bytes:
        raise RuntimeError("عکس پوستر در نشست فعلی پیدا نشد.")

    full_caption = _poster_full_archive_caption(artist, destination_url)
    playnist_caption = _poster_playnist_caption(artist, destination_url)

    # Prefer original Telegram file_id so the photo is bit-identical to what the user sent.
    if photo_file_id:
        photo_payload = photo_file_id
    else:
        buf = BytesIO(photo_bytes)
        buf.name = "artist_photo.jpg"
        photo_payload = buf

    await context.bot.send_photo(
        chat_id=chat_id,
        photo=photo_payload,
        caption=full_caption,
        parse_mode=ParseMode.HTML,
    )
    # Second send: if we used BytesIO, recreate buffer (first send may have consumed it)
    if photo_file_id:
        photo_payload2 = photo_file_id
    else:
        buf2 = BytesIO(photo_bytes)
        buf2.name = "artist_photo.jpg"
        photo_payload2 = buf2
    await context.bot.send_photo(
        chat_id=chat_id,
        photo=photo_payload2,
        caption=playnist_caption,
        parse_mode=ParseMode.HTML,
    )

    screen = context.user_data.get("poster_screen")
    if screen:
        await edit_user_screen(
            context, screen[0], screen[1],
            f"✅ دو پیام تصویری برای «{artist}» با همان عکس اصلی ارسال شد.\n\n"
            "تمام نوشته‌ها و لینک‌ها فقط در Caption هستند؛ عکس دست‌کاری نشده است.",
            None,
        )
    context.user_data["waiting"] = None
    context.user_data.pop("poster_session", None)


_mg_store = None

def get_mg_store() -> album_media_group.AlbumMediaGroupStore:
    global _mg_store
    if _mg_store is None:
        _mg_store = album_media_group.AlbumMediaGroupStore(DATA_DIR)
    return _mg_store
DEFAULT_M9_TEXT = "—"

_stats_store = None

def get_stats_store() -> stats_store.StatsStore:
    global _stats_store
    if _stats_store is None:
        _stats_store = stats_store.StatsStore(DATA_DIR)
    return _stats_store

def record_stat(**kwargs):
    try:
        get_stats_store().record(**kwargs)
    except Exception as exc:
        print("stats record error:", repr(exc))

def load_hidden_m9() -> str:
    try:
        data = json.loads(HIDDEN_M9_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            text = data.get("text")
            if isinstance(text, str) and text.strip():
                return text
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return DEFAULT_M9_TEXT

def save_hidden_m9(text: str) -> None:
    ensure_data_dir()
    payload = {"text": str(text or ""), "updated": time.time()}
    tmp = HIDDEN_M9_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, HIDDEN_M9_FILE)

FIELDS = {
    "filename": "File Name",
    "title": "Title",
    "artist": "Artists",
    "album": "Album",
    "year": "Year",
    "track": "Track Number",
    "genre": "Genre",
    "lyrics": "Lyrics",
    "comment": "Comment",
    "albumartist": "Album Artist",
    "composer": "Composer",
    "disc": "Disc Number",
    "publisher": "Publisher",
}

# کلیدهای music_tag
MT_KEYS = {
    "title": "title",
    "artist": "artist",
    "album": "album",
    "year": "year",
    "track": "tracknumber",
    "genre": "genre",
    "albumartist": "albumartist",
    "composer": "composer",
    "disc": "discnumber",
    "publisher": "publisher",
    "lyrics": "lyrics",
    "comment": "comment",
}

# Values used when mode is "apply". Modes stored in defaults["_modes"][field] = apply|keep|remove
DEFAULT_SINGLE = {
    "title": "",
    "artist": "",
    "albumartist": "",
    "album": "Single Track",
    "genre": "",
    "year": "2026",
    "composer": "@nistplay",
    "publisher": "eM Nine Collection",
    "comment": "",
    "lyrics": "",
    "disc": "1",
    "track": "0",
}

DEFAULT_ALBUM = {
    "title": "",
    "artist": "",
    "albumartist": "",
    "album": "",
    "genre": "",
    "year": "2026",
    "composer": "@nistplay",
    "publisher": "eM Nine Collection",
    "comment": "",
    "lyrics": "",
    "disc": "1",
    "track": "",
}

DEFAULT_FIELD_ORDER = [
    "title", "artist", "albumartist", "album", "genre", "year",
    "composer", "publisher", "comment", "lyrics", "disc", "track",
]


# ==================== ذخیره پیش‌فرض‌ها ====================
def ensure_data_dir():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        channel_repo.init_db(DATA_DIR)
    except Exception as exc:
        print(f"channel_repo init error: {exc!r}")


_AUDIO_SCANNER_STORE = None

def get_audio_scanner_store():
    global _AUDIO_SCANNER_STORE
    if _AUDIO_SCANNER_STORE is None:
        ensure_data_dir()
        _AUDIO_SCANNER_STORE = AudioScannerStore(DATA_DIR / "audio_scanner.sqlite3")
    return _AUDIO_SCANNER_STORE


def load_all_defaults() -> Dict[str, Any]:
    ensure_data_dir()
    if not DEFAULTS_FILE.exists():
        return {}
    try:
        with open(DEFAULTS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_all_defaults(data: Dict[str, Any]):
    ensure_data_dir()
    tmp = DEFAULTS_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    if DEFAULTS_FILE.exists():
        backup = DEFAULTS_FILE.with_suffix(".json.bak")
        shutil.copy2(DEFAULTS_FILE, backup)
    os.replace(tmp, DEFAULTS_FILE)


def get_user_defaults(user_id: int) -> Dict[str, Any]:
    all_data = load_all_defaults()
    uid = str(user_id)
    if uid not in all_data:
        all_data[uid] = {
            "single": DEFAULT_SINGLE.copy(),
            "album": DEFAULT_ALBUM.copy(),
        }
        save_all_defaults(all_data)
    else:
        changed = False
        for mode, template in (("single", DEFAULT_SINGLE), ("album", DEFAULT_ALBUM)):
            if mode not in all_data[uid]:
                all_data[uid][mode] = template.copy()
                changed = True
            current = all_data[uid][mode]
            for key, default_value in template.items():
                if key not in current:
                    current[key] = default_value
                    changed = True
        if changed:
            save_all_defaults(all_data)
    return all_data[uid]


def set_user_defaults(user_id: int, mode: str, key: str, value: str):
    all_data = load_all_defaults()
    uid = str(user_id)
    if uid not in all_data:
        all_data[uid] = {
            "single": DEFAULT_SINGLE.copy(),
            "album": DEFAULT_ALBUM.copy(),
        }
    template = DEFAULT_SINGLE if mode == "single" else DEFAULT_ALBUM
    current = all_data[uid].setdefault(mode, template.copy())
    for default_key, default_value in template.items():
        current.setdefault(default_key, default_value)
    current[key] = value
    save_all_defaults(all_data)


# ==================== کار با تگ‌ها (با music_tag) ====================
def _read_id3(path: str) -> ID3:
    """Load ID3 tags, including files that do not have an ID3 header yet."""
    try:
        return ID3(path)
    except ID3NoHeaderError:
        return ID3()


def get_publisher(path: str) -> str:
    try:
        tags = _read_id3(path)
        values = tags.getall("TPUB")
        if values:
            value = "; ".join(str(x) for frame in values for x in frame.text).strip()
            return value or "—"
    except Exception as e:
        print("get publisher error:", e)
    return "—"


def set_publisher(path: str, value: Optional[str]):
    tags = _read_id3(path)
    tags.delall("TPUB")
    if value and value != "—":
        tags.add(TPUB(encoding=3, text=[value]))
    tags.save(path, v2_version=3)


def get_tags(path: str) -> Dict[str, str]:
    result = {k: "—" for k in MT_KEYS}
    try:
        f = mt_load(path)
        for our_key, mt_key in MT_KEYS.items():
            if our_key == "publisher":
                continue  # Publisher is handled through the standard ID3 TPUB frame.
            try:
                val = f[mt_key]
                text_value = str(val.value) if val.value is not None else "—"
                result[our_key] = text_value if text_value.strip() else "—"
            except Exception:
                pass
    except Exception as e:
        print("get_tags error:", e)
    result["publisher"] = get_publisher(path)
    return result


def get_cover(path: str) -> Optional[bytes]:
    """Read the first embedded ID3 APIC image without rewriting the MP3."""
    try:
        tags = _read_id3(path)
        pictures = tags.getall("APIC")
        if pictures:
            # Prefer front cover (picture type 3), otherwise use the first image.
            picture = next((x for x in pictures if x.type == 3), pictures[0])
            return bytes(picture.data)
    except Exception as e:
        print("get cover error:", e)
    # Fallback for unusual files supported by music_tag.
    try:
        f = mt_load(path)
        art = f["artwork"]
        if art.value is not None:
            return bytes(art.value.data)
    except Exception:
        pass
    return None


def normalize_cover(image_data: bytes) -> bytes:
    """Convert user-supplied artwork to a broadly compatible JPEG."""
    with Image.open(BytesIO(image_data)) as image:
        image.load()
        if image.mode not in ("RGB", "L"):
            if "A" in image.getbands():
                background = Image.new("RGB", image.size, "white")
                rgba = image.convert("RGBA")
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
        elif image.mode == "L":
            image = image.convert("RGB")
        output = BytesIO()
        image.save(output, format="JPEG", quality=92, optimize=True)
        return output.getvalue()


def set_cover(path: str, image_data: Optional[bytes]):
    """Replace/remove the MP3 front-cover APIC frame using Mutagen directly."""
    tags = _read_id3(path)
    tags.delall("APIC")
    if image_data:
        jpeg_data = normalize_cover(image_data)
        tags.add(APIC(
            encoding=3,
            mime="image/jpeg",
            type=3,
            desc="Cover",
            data=jpeg_data,
        ))
    tags.save(path, v2_version=3)


def make_telegram_thumbnail(image_data: bytes) -> BytesIO:
    """Create Telegram-compatible JPEG thumbnail (small dimensions and size)."""
    with Image.open(BytesIO(image_data)) as source:
        image = source.convert("RGB")
        image.thumbnail((320, 320))
        quality = 82
        while True:
            output = BytesIO()
            image.save(output, format="JPEG", quality=quality, optimize=True)
            if output.tell() <= 190 * 1024:
                break
            if quality > 50:
                quality -= 10
            else:
                image.thumbnail((240, 240))
                quality = 55
                # A 240px JPEG should comfortably fit Telegram's thumbnail limit.
                output = BytesIO()
                image.save(output, format="JPEG", quality=quality, optimize=True)
                break
        output.seek(0)
        output.name = "cover.jpg"
        return output


def update_album_track_cover(context: ContextTypes.DEFAULT_TYPE, path: str, cover: Optional[bytes]):
    """Keep the album backup in sync when the currently edited track's cover changes."""
    if not context.user_data.get("editing_album_track"):
        return
    for track in context.user_data.get("album_tracks", []):
        if os.path.abspath(track.get("path", "")) == os.path.abspath(path):
            track["original_cover"] = cover
            break


def set_tag(path: str, key: str, value: str):
    try:
        if key == "publisher":
            set_publisher(path, value)
            return
        f = mt_load(path)
        mt_key = MT_KEYS.get(key, key)
        if value and value != "—":
            f[mt_key] = value
        else:
            try:
                f.remove_tag(mt_key)
            except Exception:
                pass
        f.save()
    except Exception as e:
        print("set_tag error:", e)


def delete_tag(path: str, key: str):
    try:
        if key == "publisher":
            set_publisher(path, None)
            return
        f = mt_load(path)
        mt_key = MT_KEYS.get(key, key)
        try:
            f.remove_tag(mt_key)
        except Exception:
            pass
        f.save()
    except Exception as e:
        print("delete_tag error:", e)


def preserve_and_save(path: str):
    # Tag writes are committed by set_tag/set_cover. Avoid an unnecessary
    # whole-file music_tag rewrite at export time, which can alter artwork.
    if not os.path.isfile(path):
        raise FileNotFoundError(path)


def restore_cover_from_backup(path: str, cover_data: bytes, mime: str = "image/jpeg"):
    if not cover_data:
        return
    try:
        set_cover(path, cover_data)
    except Exception as e:
        print("restore cover error:", e)


def attach_cover_with_ffmpeg(input_path: str, cover_data: bytes, output_path: str) -> bool:
    """Copy the MP3 unchanged, then write its embedded ID3 APIC cover."""
    try:
        shutil.copy2(input_path, output_path)
        if cover_data:
            set_cover(output_path, cover_data)
            return True
        # No cover requested: ensure no stale APIC image remains.
        set_cover(output_path, None)
        return False
    except Exception as e:
        print("cover export error:", e)
        try:
            if not os.path.exists(output_path):
                shutil.copy2(input_path, output_path)
        except Exception:
            pass
        return False


def remove_all_tags(path: str):
    """Remove standard text tags, Publisher and embedded artwork."""
    f = mt_load(path)
    for key, mt_key in MT_KEYS.items():
        if key == "publisher":
            continue
        try:
            f.remove_tag(mt_key)
        except Exception:
            pass
    try:
        f.save()
    except Exception as e:
        print("remove text tags error:", e)
    tags = _read_id3(path)
    tags.delall("TPUB")
    tags.delall("APIC")
    tags.save(path, v2_version=3)

def sanitize_filename(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name or "music"


def split_artists(artist_str: str) -> List[str]:
    if not artist_str or artist_str == "—":
        return []
    # & و , و + و / و feat و ft را جدا می‌کند
    parts = re.split(
        r"\s*[&,+/]\s*|\s+feat\.?\s+|\s+ft\.?\s+|\s+x\s+",
        artist_str,
        flags=re.IGNORECASE,
    )
    return [p.strip() for p in parts if p.strip()]


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def generate_filename(
    artist: str, title: str, main_artists: Optional[List[str]] = None
) -> str:
    title = title if title and title != "—" else "Unknown Title"
    artists = (
        split_artists(artist) if artist and artist != "—" else ["Unknown Artist"]
    )

    if main_artists:
        main_norm = {normalize_name(a) for a in main_artists}
        mains = []
        guests = []
        for a in artists:
            if normalize_name(a) in main_norm:
                mains.append(a)
            else:
                guests.append(a)

        ordered_mains = []
        for m in main_artists:
            for a in mains:
                if normalize_name(a) == normalize_name(m) and a not in ordered_mains:
                    ordered_mains.append(a)
        for a in mains:
            if a not in ordered_mains:
                ordered_mains.append(a)

        if ordered_mains and guests:
            artist_part = " , ".join(ordered_mains) + " Ft. " + " , ".join(guests)
        elif ordered_mains:
            artist_part = " , ".join(ordered_mains)
        else:
            artist_part = " , ".join(artists)
    else:
        artist_part = " , ".join(artists)

    return sanitize_filename(f"{artist_part} - {title}")


def _default_mode(defaults: Dict[str, Any], key: str) -> str:
    """Return apply|keep|remove for a field. Legacy _disabled maps to keep."""
    if not isinstance(defaults, dict):
        return "apply"
    modes = defaults.get("_modes") or {}
    if key in modes:
        mode = str(modes[key]).lower()
        if mode in ("apply", "keep", "remove"):
            return mode
    disabled = set(defaults.get("_disabled", []))
    if key in disabled:
        return "keep"
    return "apply"


def apply_defaults_to_file(
    path: str, defaults: Dict[str, Any], is_single: bool = True
):
    if not isinstance(defaults, dict):
        return
    for key in DEFAULT_FIELD_ORDER:
        if key not in defaults and key not in (defaults.get("_modes") or {}):
            # still honor remove/keep if only mode is set
            modes = defaults.get("_modes") or {}
            if key not in modes:
                continue
        mode = _default_mode(defaults, key)
        if mode == "keep":
            continue
        if mode == "remove":
            try:
                delete_tag(path, key)
            except Exception as exc:
                print("apply_defaults remove error", key, exc)
            continue
        # apply
        value = defaults.get(key, "")
        if value in (None, ""):
            continue
        if key == "albumartist" and is_single:
            continue
        set_tag(path, key, value)
    if is_single:
        # legacy behavior: single-track clears albumartist unless explicitly applied
        if _default_mode(defaults, "albumartist") == "apply" and defaults.get("albumartist") not in (None, ""):
            set_tag(path, "albumartist", defaults.get("albumartist"))
        elif _default_mode(defaults, "albumartist") != "keep":
            try:
                delete_tag(path, "albumartist")
            except Exception:
                pass


# ==================== دکمه‌ها ====================

# ==================== Navigation / Tab lifecycle ====================
async def safe_delete_message(message) -> None:
    if not message:
        return
    try:
        await message.delete()
    except Exception:
        pass


async def safe_delete_chat_message(bot, chat_id, message_id) -> None:
    if not chat_id or not message_id:
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


def _is_message_not_modified(exc: BaseException) -> bool:
    return "message is not modified" in str(exc).lower()


async def safe_edit_message_text(message, text, **kwargs):
    """Edit message text; ignore only Telegram 'Message is not modified'."""
    if not message:
        return None
    try:
        current = (getattr(message, "text", None) or getattr(message, "caption", None) or "")
        # Skip when plain text identical and no explicit markup change forces update
        if current == text and "reply_markup" not in kwargs and "parse_mode" not in kwargs:
            return message
        return await message.edit_text(text, **kwargs)
    except BadRequest as exc:
        if _is_message_not_modified(exc):
            return message
        raise


async def safe_edit_reply_markup(message, reply_markup=None):
    """Edit reply markup; ignore only Telegram 'Message is not modified'."""
    if not message:
        return None
    try:
        return await message.edit_reply_markup(reply_markup=reply_markup)
    except BadRequest as exc:
        if _is_message_not_modified(exc):
            return message
        raise



def nav_push(context, tab: str, message_id=None, parent: str = None):
    """Track active UI tab per user for cleanup/return."""
    stack = context.user_data.setdefault("nav_stack", [])
    if parent is None and stack:
        parent = stack[-1].get("tab")
    entry = {"tab": tab, "message_id": message_id, "parent": parent}
    stack.append(entry)
    context.user_data["nav_active"] = entry
    return entry


def nav_set_message(context, message_id):
    active = context.user_data.get("nav_active")
    if active is not None:
        active["message_id"] = message_id


def nav_pop(context):
    stack = context.user_data.get("nav_stack") or []
    if not stack:
        context.user_data.pop("nav_active", None)
        return None
    stack.pop()
    context.user_data["nav_active"] = stack[-1] if stack else None
    return context.user_data.get("nav_active")


async def nav_close_active(context, bot, chat_id):
    active = context.user_data.get("nav_active")
    if active and active.get("message_id"):
        await safe_delete_chat_message(bot, chat_id, active["message_id"])


def direct_field_keyboard(field: str) -> InlineKeyboardMarkup:
    """Copy / Remove / Cancel under direct field edit prompt."""
    rows = [
        [
            InlineKeyboardButton("📋 Copy", callback_data=f"copy:{field}"),
            InlineKeyboardButton("🗑 Remove", callback_data=f"delete:{field}"),
        ],
        [InlineKeyboardButton("❌ Cancel", callback_data="action:cancel_field")],
    ]
    return InlineKeyboardMarkup(rows)


def picture_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="action:cancel_field")]])


def lyrics_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="action:cancel_field")]])


def field_pick_keyboard(prefix: str) -> InlineKeyboardMarkup:
    """Inline field picker for Apply-to-All / Group Edit style flows."""
    mapping = [
        ("🎵 Title", "title"),
        ("👤 Artist", "artist"),
        ("💿 Album", "album"),
        ("📅 Year", "year"),
        ("🔢 Track", "track"),
        ("🎼 Genre", "genre"),
        ("👥 Album Artist", "albumartist"),
        ("✍️ Composer", "composer"),
        ("💿 Disc", "disc"),
        ("🏢 Publisher", "publisher"),
        ("💬 Comment", "comment"),
    ]
    rows = []
    row = []
    for label, key in mapping:
        row.append(InlineKeyboardButton(label, callback_data=f"{prefix}:{key}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("❌ Cancel", callback_data=f"{prefix}:cancel")])
    return InlineKeyboardMarkup(rows)


def copy_field_keyboard() -> InlineKeyboardMarkup:
    fields = [
        ("🎵 Title", "title"), ("👤 Artist", "artist"),
        ("💿 Album", "album"), ("📅 Year", "year"),
        ("🎼 Genre", "genre"), ("👥 Album Artist", "albumartist"),
        ("✍️ Composer", "composer"), ("🏢 Publisher", "publisher"),
        ("💬 Comment", "comment"), ("📝 Lyrics", "lyrics"),
    ]
    rows = []
    for i in range(0, len(fields), 2):
        rows.append([InlineKeyboardButton(label, callback_data=f"copyfield:{key}") for label, key in fields[i:i+2]])
    rows.append([InlineKeyboardButton("❌ لغو", callback_data="copyfield:cancel")])
    return InlineKeyboardMarkup(rows)


def album_exit_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ لغو / خروج از آلبوم", callback_data="album:exit")]])


def album_uploading_keyboard() -> InlineKeyboardMarkup:
    """Shown while collecting album tracks — Finish is always available."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Finish Uploading", callback_data="album:finish")],
        [InlineKeyboardButton("❌ لغو / خروج از آلبوم", callback_data="album:exit")],
    ])


def album_track_pick_keyboard(tracks, page: int = 0, per_page: int = 8) -> InlineKeyboardMarkup:
    total = len(tracks)
    start = page * per_page
    end = min(start + per_page, total)
    rows = []
    for i in range(start, end):
        t = tracks[i]
        idx = t.get("index", i)
        title = "—"
        p = t.get("path")
        if p and os.path.isfile(p):
            try:
                title = get_tags(p).get("title") or Path(t.get("original_name", "track")).stem
            except Exception:
                title = Path(t.get("original_name", "track")).stem
        else:
            title = Path(t.get("original_name", f"track{i+1}")).stem
        label = f"Track {i+1}: {str(title)[:28]}"
        rows.append([InlineKeyboardButton(label, callback_data=f"album:edit:{idx}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"album:pickpage:{page-1}"))
    if end < total:
        nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"album:pickpage:{page+1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("⬅️ Back to Album Menu", callback_data="album:pick_back")])
    return InlineKeyboardMarkup(rows)


def get_roulette_store():
    return archive_roulette.ArchiveRouletteStore(DATA_DIR)


def archive_roulette_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎡 چرخاندن گردونه", callback_data="arou:spin")],
        [InlineKeyboardButton("➕ افزودن آرتیست", callback_data="arou:add"),
         InlineKeyboardButton("🧰 مدیریت آرتیست‌ها", callback_data="arou:manage")],
        [InlineKeyboardButton("🟢 آرتیست‌های فعال", callback_data="arou:list:active"),
         InlineKeyboardButton("🚫 خارج‌شده‌ها", callback_data="arou:list:removed")],
        [InlineKeyboardButton("🏁 آرشیوشده‌ها", callback_data="arou:list:archived"),
         InlineKeyboardButton("📜 تاریخچه", callback_data="arou:history")],
        [InlineKeyboardButton("📤 بکاپ دستی", callback_data="arou:backup"),
         InlineKeyboardButton("📥 بازیابی بکاپ", callback_data="arou:restore")],
    ])


def roulette_result_keyboard(artist_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚫 خارج کردن از گردونه", callback_data=f"arou:status:removed:{artist_id}")],
        [InlineKeyboardButton("🏁 علامت‌گذاری به‌عنوان تکمیل‌شده", callback_data=f"arou:status:archived:{artist_id}")],
        [InlineKeyboardButton("✅ نگه‌داشتن در گردونه", callback_data=f"arou:status:active:{artist_id}")],
        [InlineKeyboardButton("🎡 چرخش مجدد", callback_data="arou:spin")],
        [InlineKeyboardButton("🔙 بازگشت به گردونه", callback_data="arou:menu")],
    ])


def roulette_list_keyboard(items, status: str, page: int = 0) -> InlineKeyboardMarkup:
    rows = []
    start = page * 20
    visible = items[start:start + 20]
    for item in visible:
        if status == "active":
            rows.append([InlineKeyboardButton(f"🚫 {item['name']}"[:60], callback_data=f"arou:status:removed:{item['id']}")])
        elif status == "archived":
            rows.append([InlineKeyboardButton(f"🗑 حذف {item['name']}"[:60], callback_data=f"arou:archived_delete:{item['id']}")])
        else:
            rows.append([InlineKeyboardButton(f"♻️ {item['name']}"[:60], callback_data=f"arou:status:active:{item['id']}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"arou:listpage:{status}:{page-1}"))
    if start + 20 < len(items):
        nav.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"arou:listpage:{status}:{page+1}"))
    if nav:
        rows.append(nav)
    if status == "archived":
        rows.append([InlineKeyboardButton("➕ افزودن به آرشیوشده‌ها", callback_data="arou:archived_add")])
        rows.append([InlineKeyboardButton("⌨️ حذف با نوشتن نام", callback_data="arou:archived_delete_type")])
    rows.append([InlineKeyboardButton("🔙 بازگشت به گردونه", callback_data="arou:menu")])
    return InlineKeyboardMarkup(rows)


def roulette_archived_confirm_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🗑 بله، حذف کن", callback_data="arou:archived_delete_confirm")],
        [InlineKeyboardButton("❌ لغو", callback_data="arou:archived_delete_cancel")],
    ])


def roulette_manage_keyboard(items, page: int = 0) -> InlineKeyboardMarkup:
    rows = []
    start = page * 15
    for item in items[start:start + 15]:
        rows.append([
            InlineKeyboardButton(f"🗑 {item['name']}"[:42], callback_data=f"arou:delete:{item['id']}"),
            InlineKeyboardButton({"active":"🟢","removed":"🚫","archived":"🏁"}.get(item["status"],"•"), callback_data="arou:noop"),
        ])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ قبلی", callback_data=f"arou:managepage:{page-1}"))
    if start + 15 < len(items):
        nav.append(InlineKeyboardButton("بعدی ➡️", callback_data=f"arou:managepage:{page+1}"))
    if nav:
        rows.append(nav)
    rows.extend([
        [InlineKeyboardButton("➕ افزودن آرتیست", callback_data="arou:add")],
        [InlineKeyboardButton("🔙 بازگشت به گردونه", callback_data="arou:menu")],
    ])
    return InlineKeyboardMarkup(rows)


async def roulette_edit(query, text, reply_markup=None, parse_mode=None):
    """Keep Archive Roulette navigation inside one editable Telegram message."""
    try:
        await query.message.edit_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
    except BadRequest as exc:
        if "Message is not modified" not in str(exc):
            raise


def roulette_add_action_keyboard(include_add: bool = False, archived: bool = False) -> ReplyKeyboardMarkup:
    rows = []
    if include_add:
        rows.append([KeyboardButton("➕ افزودن به آرشیوشده‌ها" if archived else "➕ افزودن آرتیست‌ها")])
    rows.append([KeyboardButton("❌ لغو")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, one_time_keyboard=False, is_persistent=True)


async def roulette_delete_saved_screen(context, user_data):
    chat_id = user_data.get("arou_screen_chat_id")
    message_id = user_data.get("arou_screen_message_id")
    if chat_id and message_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramError:
            pass


async def roulette_hide_add_keyboard(context, chat_id):
    try:
        temporary = await context.bot.send_message(chat_id, "⌨️", reply_markup=ReplyKeyboardRemove())
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=temporary.message_id)
        except TelegramError:
            pass
    except TelegramError:
        pass


async def roulette_edit_saved_prompt(context, user_data, text, reply_markup=None):
    chat_id = user_data.get("arou_screen_chat_id")
    message_id = user_data.get("arou_screen_message_id")
    if chat_id and message_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id, message_id=message_id, text=text,
                reply_markup=reply_markup
            )
            return True
        except TelegramError:
            pass
    return False


async def send_roulette_backup(chat_id, context, kind="auto"):
    store = get_roulette_store()
    raw = archive_roulette.make_backup_bytes(store, chat_id, kind)
    bio = BytesIO(raw)
    bio.name = archive_roulette.backup_filename(kind)
    await context.bot.send_document(
        chat_id=chat_id, document=bio, filename=bio.name,
        caption=("🤖 بکاپ خودکار گردونه پس از تعیین وضعیت آرتیست." if kind == "auto"
                 else "📦 بکاپ دستی گردونهٔ آرتیست‌ها"),
    )


def main_reply_keyboard() -> ReplyKeyboardMarkup:
    """دکمه‌های پایین صفحه که همیشه دیده می‌شوند"""
    keyboard = [
        [KeyboardButton("🏠 شروع")],
        [KeyboardButton("💿 حالت آلبوم"), KeyboardButton("🎵 حالت تکی آهنگ")],
        [KeyboardButton("📚 حالت آرشیو")],
        [KeyboardButton("📊 خلاصه آهنگ‌ها"), KeyboardButton("⚙️ تگ‌های پیش‌فرض")],
        [KeyboardButton("🎡 گردونه آرتیست‌ها"), KeyboardButton("📝 کپشن خودکار")],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def generate_other_album_filename(artist: str, title: str, album_artist: str) -> str:
    """Name a guest track as Album Artist Ft. guest artist - title."""
    title = title if title and title != "—" else "Unknown Title"
    owner_names = split_artists(album_artist)
    track_artists = split_artists(artist)
    if not owner_names:
        return generate_filename(artist, title)
    owner_norm = {normalize_name(x) for x in owner_names}
    guests = [x for x in track_artists if normalize_name(x) not in owner_norm]
    owner_part = " , ".join(owner_names)
    if guests:
        artist_part = owner_part + " Ft. " + " , ".join(guests)
    else:
        artist_part = owner_part
    return sanitize_filename(f"{artist_part} - {title}")


def apply_other_album_defaults(path: str, defaults: Dict[str, Any]) -> None:
    """Apply defaults while preserving only Album, Track Number and Album Artist."""
    protected = {"album", "track", "albumartist"}
    for key in DEFAULT_FIELD_ORDER:
        if key in protected:
            continue
        modes = defaults.get("_modes") or {}
        if key not in defaults and key not in modes:
            continue
        mode = _default_mode(defaults, key)
        if mode == "keep":
            continue
        if mode == "remove":
            delete_tag(path, key)
            continue
        value = defaults.get(key, "")
        if value not in (None, ""):
            set_tag(path, key, value)
    # The three preserved fields may only lose promotional @suffixes.
    try:
        protected_values = get_tags(path)
        for key in ("album", "track", "albumartist"):
            raw = str(protected_values.get(key) or "").strip()
            cleaned = re.sub(r"@.*$", "", raw).strip()
            if cleaned and cleaned != "—":
                set_tag(path, key, cleaned)
            else:
                delete_tag(path, key)
    except Exception as exc:
        print("Other Album protected-tag cleanup warning:", repr(exc))


def internet_review_keyboard(pending: Dict[str, Any]) -> InlineKeyboardMarkup:
    selected = set(pending.get("selected") or [])
    labels = (
        ("cover", "🖼️ Cover Art"), ("title", "🎵 Title"),
        ("artist", "👤 Artist"), ("album", "💿 Album"),
        ("albumartist", "🎙️ Album Artist"), ("year", "📅 Year"),
        ("genre", "🎼 Genre"), ("track", "🔢 Track Number"),
    )
    buttons = []
    for key, label in labels:
        value = pending.get(key)
        if value:
            mark = "☑️" if key in selected else "⬜"
            shown = "Available" if key == "cover" else str(value)
            buttons.append([InlineKeyboardButton(f"{mark} {label}: {shown}"[:60], callback_data=f"internet:toggle:{key}")])
    lyrics_info = pending.get("lyrics_info") or {}
    if lyrics_info.get("status") == "found" and lyrics_info.get("lyrics"):
        buttons.append([InlineKeyboardButton("📝 Paste Lyrics", callback_data="internet:paste_lyrics")])
    buttons.append([InlineKeyboardButton("✅ Apply Selected", callback_data="internet:apply")])
    buttons.append([InlineKeyboardButton("📥 Apply All Available", callback_data="internet:all")])
    buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="internet:cancel")])
    return InlineKeyboardMarkup(buttons)


def main_editor_keyboard(is_album: bool = False) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton("📁 File Name", callback_data="field:filename"),
            InlineKeyboardButton("🎼 Title", callback_data="field:title"),
        ],
        [
            InlineKeyboardButton("👤 Artists", callback_data="field:artist"),
            InlineKeyboardButton("🖼️ Picture", callback_data="action:picture"),
        ],
        [
            InlineKeyboardButton("📂 Album", callback_data="field:album"),
            InlineKeyboardButton("📅 Year", callback_data="field:year"),
        ],
        [
            InlineKeyboardButton("💿 Track N", callback_data="field:track"),
            InlineKeyboardButton("🎙️ Genre", callback_data="field:genre"),
        ],
        [
            InlineKeyboardButton("✍️ Lyrics", callback_data="field:lyrics"),
            InlineKeyboardButton("📝 Comment", callback_data="field:comment"),
        ],
        [
            InlineKeyboardButton("👥 Album Artist", callback_data="field:albumartist"),
            InlineKeyboardButton("👨‍🎤 Composer", callback_data="field:composer"),
        ],
        [
            InlineKeyboardButton("💿 Disc N", callback_data="field:disc"),
            InlineKeyboardButton("👤 Publisher", callback_data="field:publisher"),
        ],
        [
            InlineKeyboardButton("🎤 Show Lyrics", callback_data="action:showlyrics"),
            InlineKeyboardButton("❌ Remove All", callback_data="action:remove"),
        ],
        [
            InlineKeyboardButton("🌐 Connect to Internet", callback_data="internet:start"),
            InlineKeyboardButton("💿 Other Album", callback_data="action:other_album"),
        ],
        [
            InlineKeyboardButton(
                "📌 Apply Default Tags", callback_data="action:defaults"
            ),
        ],
        [InlineKeyboardButton("🏷️ Unreleased Track", callback_data="action:unreleased")],
        [InlineKeyboardButton("📩 Save", callback_data="action:save")],
    ]
    if is_album:
        buttons.append([InlineKeyboardButton("🔙 Back to Album", callback_data="album:back")])
    return InlineKeyboardMarkup(buttons)


# Emoji used in the simplified per-field edit prompt
FIELD_EMOJI = {
    "filename": "📁",
    "title": "🎼",
    "artist": "🎤",
    "album": "💿",
    "year": "📅",
    "track": "🔢",
    "genre": "🎵",
    "lyrics": "✍️",
    "comment": "📝",
    "albumartist": "👥",
    "composer": "👨‍🎤",
    "disc": "💿",
    "publisher": "🏢",
}

FIELD_DISPLAY_NAME = {
    "filename": "File Name",
    "title": "Title",
    "artist": "Artist",
    "album": "Album",
    "year": "Year",
    "track": "Track Number",
    "genre": "Genre",
    "lyrics": "Lyrics",
    "comment": "Comment",
    "albumartist": "Album Artist",
    "composer": "Composer",
    "disc": "Disc Number",
    "publisher": "Publisher",
}


def _field_is_empty(value) -> bool:
    """True when the tag/filename has no meaningful content."""
    if value is None:
        return True
    text = str(value).strip()
    return text in ("", "—", "ندارد")


def field_action_keyboard(field: str, current_value: str = "") -> InlineKeyboardMarkup:
    """
    Field action keyboard:
    - Filename: Copy | Delete  /  Cancel
    - Non-empty tag: Copy | Delete  /  Add | Replace  /  Cancel
    - Empty tag: Replace  /  Cancel
    Copy uses native Telegram copy_text (max 256 chars).
    """
    if field == "filename":
        copy_payload = str(current_value or "")[:256]
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📋 Copy", copy_text=CopyTextButton(text=copy_payload or "—")),
                InlineKeyboardButton("🗑️ Delete", callback_data=f"delete:{field}"),
            ],
            [InlineKeyboardButton("❌ Cancel", callback_data="action:cancel_field")],
        ])

    has_value = not _field_is_empty(current_value)
    if has_value:
        copy_payload = str(current_value)[:256]
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📋 Copy", copy_text=CopyTextButton(text=copy_payload)),
                InlineKeyboardButton("🗑️ Delete", callback_data=f"delete:{field}"),
            ],
            [
                InlineKeyboardButton("➕ Add", callback_data=f"add:{field}"),
                InlineKeyboardButton("♻️ Replace", callback_data=f"replace:{field}"),
            ],
            [InlineKeyboardButton("❌ Cancel", callback_data="action:cancel_field")],
        ])

    # Empty field: only Replace + Cancel
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("♻️ Replace", callback_data=f"replace:{field}")],
        [InlineKeyboardButton("❌ Cancel", callback_data="action:cancel_field")],
    ])


def confirm_remove_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Yes", callback_data="confirm:remove_yes"),
                InlineKeyboardButton("❌ No", callback_data="confirm:remove_no"),
            ]
        ]
    )


def tag_config_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🎵 Configure Single Track", callback_data="tag:single"
                )
            ],
            [InlineKeyboardButton("💿 Configure Album", callback_data="tag:album")],
            [InlineKeyboardButton("📤 Export Default Tags", callback_data="tag:export")],
            [InlineKeyboardButton("📥 Import Default Tags", callback_data="tag:import")],
            [InlineKeyboardButton("❌ Close", callback_data="tag:close")],
        ]
    )


DEFAULTS_EXPORT_FORMAT = "music-tag-bot-defaults-v1"


def _sanitize_defaults_mode_block(block: dict) -> dict:
    """Keep only supported field keys + _modes/_disabled metadata."""
    if not isinstance(block, dict):
        return {}
    out = {}
    for k in DEFAULT_FIELD_ORDER:
        if k in block:
            out[k] = block[k]
    if isinstance(block.get("_modes"), dict):
        modes = {}
        for k, v in block["_modes"].items():
            if k in DEFAULT_FIELD_ORDER and str(v).lower() in ("apply", "keep", "remove"):
                modes[k] = str(v).lower()
        if modes:
            out["_modes"] = modes
    if isinstance(block.get("_disabled"), list):
        out["_disabled"] = [k for k in block["_disabled"] if k in DEFAULT_FIELD_ORDER]
    return out


def build_defaults_export_payload(user_id: int) -> dict:
    ud = get_user_defaults(user_id)
    return {
        "format": DEFAULTS_EXPORT_FORMAT,
        "version": VERSION,
        "single": _sanitize_defaults_mode_block(ud.get("single") or {}),
        "album": _sanitize_defaults_mode_block(ud.get("album") or {}),
    }


def parse_defaults_import_payload(data) -> tuple:
    """Return (single_block, album_block) or raise ValueError."""
    if not isinstance(data, dict):
        raise ValueError("ساختار فایل معتبر نیست (object نیست).")
    fmt = data.get("format")
    if fmt not in (None, DEFAULTS_EXPORT_FORMAT, "music-tag-bot-defaults-v1"):
        if not (isinstance(data.get("single"), dict) or isinstance(data.get("album"), dict)):
            raise ValueError("فرمت فایل Default Tags شناخته نشد.")
    if fmt is None and not (isinstance(data.get("single"), dict) or isinstance(data.get("album"), dict)):
        raise ValueError("فرمت فایل Default Tags شناخته نشد.")
    single = _sanitize_defaults_mode_block(data.get("single") or {})
    album = _sanitize_defaults_mode_block(data.get("album") or {})
    if not single and not album:
        raise ValueError("هیچ تنظیم Default Tags معتبری در فایل نیست.")
    return single, album


def apply_defaults_import(user_id: int, single: dict, album: dict) -> None:
    """Atomically replace owner's single+album defaults."""
    all_data = load_all_defaults()
    uid = str(user_id)
    new_single = DEFAULT_SINGLE.copy()
    new_single.update({k: v for k, v in single.items() if not str(k).startswith("_")})
    if "_modes" in single:
        new_single["_modes"] = single["_modes"]
    if "_disabled" in single:
        new_single["_disabled"] = single["_disabled"]
    new_album = DEFAULT_ALBUM.copy()
    new_album.update({k: v for k, v in album.items() if not str(k).startswith("_")})
    if "_modes" in album:
        new_album["_modes"] = album["_modes"]
    if "_disabled" in album:
        new_album["_disabled"] = album["_disabled"]
    all_data[uid] = {"single": new_single, "album": new_album}
    save_all_defaults(all_data)


def defaults_import_summary(single: dict, album: dict) -> str:
    def lines(label, block):
        modes = block.get("_modes") or {}
        disabled = set(block.get("_disabled") or [])
        parts = [f"**{label}**"]
        for k in DEFAULT_FIELD_ORDER:
            if k not in block and k not in modes and k not in disabled:
                continue
            m = modes.get(k) or ("keep" if k in disabled else "apply")
            if m == "remove":
                parts.append(f"• {FIELDS.get(k, k)}: Remove")
            elif m == "keep":
                parts.append(f"• {FIELDS.get(k, k)}: Keep")
            else:
                parts.append(f"• {FIELDS.get(k, k)}: Apply `{escape_md(block.get(k, ''))}`")
        return chr(10).join(parts) if len(parts) > 1 else f"**{label}**: (خالی)"
    return lines("Single", single) + chr(10) + chr(10) + lines("Album", album)


def defaults_fields_keyboard(mode: str, current: Optional[Dict[str, Any]] = None) -> InlineKeyboardMarkup:
    current = current or {}
    buttons = []
    for k in DEFAULT_FIELD_ORDER:
        mode_state = _default_mode(current, k)
        if mode_state == "remove":
            state = "🗑 Remove"
        elif mode_state == "keep":
            state = "⏸ Keep"
        else:
            val = current.get(k, "")
            state = f"✅ Apply: {val}" if val not in (None, "") else "✅ Apply"
            if len(state) > 28:
                state = state[:25] + "…"
        label = FIELDS.get(k, k.title())
        buttons.append([
            InlineKeyboardButton(f"{label} · {state}", callback_data=f"defaulttoggle:{mode}:{k}"),
            InlineKeyboardButton("✏️", callback_data=f"setdefault:{mode}:{k}"),
        ])
    buttons.append([InlineKeyboardButton("🔙 Back", callback_data="tag:menu")])
    return InlineKeyboardMarkup(buttons)


# ==================== نمایش ویرایشگر ====================
def editor_text(path: str, filename: str = "—") -> str:
    tags = get_tags(path)
    try:
        audio = MP3(path)
        bitrate = audio.info.bitrate // 1000 if audio.info.bitrate else "?"
        sample = audio.info.sample_rate if audio.info.sample_rate else "?"
        duration = int(audio.info.length)
        size = os.path.getsize(path) / 1024
    except Exception:
        bitrate = sample = duration = size = "?"
    return (
        "🎵 **Music Tag Editor**\n\n"
        f"📁 File Name: {escape_md(filename)}\n"
        f"Title: {escape_md(tags['title'])}\n"
        f"Artist: {escape_md(tags['artist'])}\n"
        f"Album: {escape_md(tags['album'])}\n"
        f"Year: {escape_md(tags['year'])}\n"
        f"Genre: {escape_md(tags['genre'])}\n"
        f"Composer: {escape_md(tags['composer'])}\n"
        f"Publisher: {escape_md(tags['publisher'])}\n"
        f"Disc N: {escape_md(tags['disc'])}\n"
        f"Track N: {escape_md(tags['track'])}\n"
        f"Album Artist: {escape_md(tags['albumartist'])}\n"
        "----------------------\n"
        f"Bitrate: {bitrate} kbps\n"
        f"Sample Rate: {sample} Hz\n"
        f"Duration: {duration} seconds\n"
        f"Size: {size:.1f} KiB"
    )


async def show_editor(
    update: Update, context: ContextTypes.DEFAULT_TYPE, is_album: bool = False
):
    path = context.user_data.get("path")
    if not path or not os.path.exists(path):
        return

    filename = context.user_data.get("filename", "—")
    info = editor_text(path, filename)
    message = (
        update.callback_query.message if update.callback_query else update.message
    )

    # همیشه از کاور ذخیره‌شده در حافظه استفاده کن (نه از فایل)
    cover_data = context.user_data.get("original_cover")
    if not cover_data:
        # فقط اگر حافظه خالی بود از فایل بخون
        cover_data = get_cover(path)
        if cover_data:
            context.user_data["original_cover"] = cover_data

    if cover_data:
        try:
            await message.chat.send_photo(
                photo=cover_data,
                caption=info,
                reply_markup=main_editor_keyboard(is_album),
                parse_mode=ParseMode.MARKDOWN,
            )
            return
        except Exception as e:
            print("Cover display error:", e)

    await message.reply_text(
        info
        + "\n\n"
        + (
            "🖼️ کاور داخلی وجود دارد، اما تلگرام نتوانست آن را نمایش دهد."
            if cover_data
            else "🖼️ این فایل کاور داخلی ندارد."
        ),
        reply_markup=main_editor_keyboard(is_album),
        parse_mode=ParseMode.MARKDOWN,
    )


# ==================== مالک و مدیریت ادمین‌ها ====================
def load_admin_registry() -> dict:
    ensure_data_dir()
    try:
        data = json.loads(ADMIN_REGISTRY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"admins": {}, "seen_users": {}}
    except Exception:
        return {"admins": {}, "seen_users": {}}


def save_admin_registry(data: dict) -> None:
    ensure_data_dir()
    tmp = ADMIN_REGISTRY_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, ADMIN_REGISTRY_FILE)


def remember_seen_user(user) -> None:
    if not user:
        return
    registry = load_admin_registry()
    record = {
        "username": (user.username or "").lower(),
        "first_name": user.first_name or "",
        "last_name": user.last_name or "",
    }
    seen = registry.setdefault("seen_users", {})
    previous = seen.get(str(user.id), {})
    now = int(time.time())
    changed = any(previous.get(key) != value for key, value in record.items())
    refresh_due = now - int(previous.get("seen_at", 0) or 0) > 6 * 60 * 60
    if changed or refresh_due:
        record["seen_at"] = now
        seen[str(user.id)] = record
        save_admin_registry(registry)


def managed_admin_ids() -> set:
    registry = load_admin_registry()
    result = set()
    for raw in registry.get("admins", {}):
        try:
            result.add(int(raw))
        except (TypeError, ValueError):
            continue
    return result


def add_admin_by_username(username: str):
    clean = username.strip().lstrip("@").lower()
    if not clean or not re.fullmatch(r"[a-zA-Z0-9_]{5,32}", clean):
        return None, "نام کاربری معتبر نیست. آن را با @ یا بدون @ بفرست."
    registry = load_admin_registry()
    matches = [(uid, info) for uid, info in registry.get("seen_users", {}).items()
               if (info.get("username") or "").lower() == clean]
    if not matches:
        return None, "این کاربر هنوز توسط ربات شناسایی نشده است. ابتدا باید کاربر یک‌بار ربات را باز کند و /start بزند؛ سپس دوباره تلاش کن."
    uid, info = matches[-1]
    if int(time.time()) - int(info.get("seen_at", 0) or 0) > 7 * 24 * 60 * 60:
        return None, "اطلاعات این یوزرنیم قدیمی است. از کاربر بخواه دوباره /start بزند و سپس مجدداً اضافه‌اش کن."
    if OWNER_ID and int(uid) == int(OWNER_ID):
        return None, "مالک اصلی از قبل بالاترین دسترسی را دارد."
    registry.setdefault("admins", {})[str(uid)] = {
        "username": clean, "first_name": info.get("first_name", ""),
        "added_at": int(time.time()), "added_by": int(OWNER_ID),
    }
    save_admin_registry(registry)
    log_admin_activity(f"ADD_ADMIN id={uid} username=@{clean}")
    return int(uid), None


def remove_managed_admin(user_id: int):
    registry = load_admin_registry()
    entry = registry.setdefault("admins", {}).pop(str(int(user_id)), None)
    if entry is None:
        return False
    save_admin_registry(registry)
    log_admin_activity(f"REMOVE_ADMIN id={user_id} username=@{entry.get('username','')}")
    return True


def log_admin_activity(message: str) -> None:
    ensure_data_dir()
    with ADMIN_ACTIVITY_FILE.open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {message}\n")


def log_admin_error(message: str) -> None:
    ensure_data_dir()
    with ADMIN_ERROR_FILE.open("a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {message}\n")
    # Keep the file bounded.
    try:
        lines = ADMIN_ERROR_FILE.read_text(encoding="utf-8").splitlines()[-100:]
        ADMIN_ERROR_FILE.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    except OSError:
        pass


def admin_panel_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ تعیین ادمین با یوزرنیم", callback_data="admin:add")],
        [InlineKeyboardButton("➖ حذف ادمین", callback_data="admin:remove_list"),
         InlineKeyboardButton("👥 فهرست ادمین‌ها", callback_data="admin:list")],
        [InlineKeyboardButton("🤖 وضعیت ربات", callback_data="admin:bot"),
         InlineKeyboardButton("📢 کانال‌ها", callback_data="admin:channels")],
        [InlineKeyboardButton("💾 فضای ذخیره‌سازی", callback_data="admin:storage"),
         InlineKeyboardButton("⚠️ خطاهای اخیر", callback_data="admin:errors")],
        [InlineKeyboardButton("🧾 فعالیت‌های مدیریتی", callback_data="admin:activity")],
        [InlineKeyboardButton("📊 Statistics", callback_data="admin:stats")],
        [InlineKeyboardButton("📦 Backup & Restore", callback_data="admin:backup")],
        [InlineKeyboardButton("🔒 تغییر متن مخفی", callback_data="admin:m9")],
    ])


async def m9_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Hidden shared text for all users. Content is managed only via /admin."""
    text_val = load_hidden_m9()
    await update.effective_message.reply_text(text_val)


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_owner(user.id if user else None):
        await update.effective_message.reply_text("🔒 این بخش فقط برای مالک اصلی ربات فعال است.")
        return
    log_admin_activity("OPEN_PANEL")
    await update.effective_message.reply_text(
        "🛡 پنل مدیریت مالک\n\nاز این بخش می‌توانی ادمین‌های Auto Forward را مدیریت کنی و وضعیت ربات را ببینی.",
        reply_markup=admin_panel_keyboard(),
    )


async def admin_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_owner(query.from_user.id if query.from_user else None):
        await query.answer("فقط مالک اصلی اجازه استفاده از این پنل را دارد.", show_alert=True)
        return
    await query.answer()
    data = query.data or ""
    if data == "admin:add":
        context.user_data["waiting"] = "admin_add_username"
        await query.message.reply_text("نام کاربری تلگرام کاربر را بفرست (مثلاً @username).\n\nکاربر باید قبلاً حداقل یک‌بار /start را در ربات زده باشد.")
    elif data == "admin:remove_list":
        registry = load_admin_registry().get("admins", {})
        rows = [[InlineKeyboardButton(f"@{v.get('username') or 'بدون‌نام'} · {uid}", callback_data=f"admin:remove:{uid}")] for uid, v in registry.items()]
        if not rows:
            await query.message.reply_text("ادمین مدیریتی ثبت‌شده‌ای وجود ندارد.")
        else:
            rows.append([InlineKeyboardButton("بازگشت", callback_data="admin:back")])
            await query.message.reply_text("برای لغو دسترسی، ادمین موردنظر را انتخاب کن:", reply_markup=InlineKeyboardMarkup(rows))
    elif data.startswith("admin:remove:"):
        uid = int(data.rsplit(":", 1)[1])
        if remove_managed_admin(uid):
            await query.message.reply_text(f"✅ دسترسی ادمین {uid} لغو شد.")
        else:
            await query.message.reply_text("این ادمین در فهرست قابل مدیریت پیدا نشد. ادمین‌هایی که فقط در ADMIN_IDS محیط هاست هستند باید از همان متغیر حذف شوند.")
    elif data == "admin:list":
        registry = load_admin_registry().get("admins", {})
        lines = ["👥 ادمین‌های ثبت‌شده از طریق پنل:"]
        lines += [f"• @{v.get('username') or 'بدون‌نام'} — {uid}" for uid, v in registry.items()]
        lines.append(f"\nادمین‌های قدیمی ADMIN_IDS: {len(ADMIN_IDS)}")
        await query.message.reply_text("\n".join(lines))
    elif data == "admin:bot":
        uptime = max(0, int(time.time() - BOT_STARTED_AT))
        await query.message.reply_text(f"🤖 وضعیت اجرا: فعال\n📦 نسخه: {VERSION}\n⏱ زمان فعالیت این اجرا: {uptime // 3600} ساعت و {(uptime % 3600) // 60} دقیقه\n👥 ادمین‌های پنل: {len(managed_admin_ids())}")
    elif data == "admin:channels":
        uid = query.from_user.id if query.from_user else None
        ch1 = get_af_channel(context, "1", uid)
        ch2 = get_af_channel(context, "2", uid)
        chs = get_af_channel(context, "source", uid)
        def fmt(ch):
            return f"تنظیم‌شده: {ch.get('title') or ch.get('chat_id')} ({ch.get('chat_id')})" if ch else "تنظیم نشده"
        await query.message.reply_text(
            "📢 وضعیت کانال‌ها\n\nMain: " + fmt(ch1)
            + "\nFull Archive: " + fmt(ch2)
            + "\nSource: " + fmt(chs)
            + "\n\nبرای تغییر: /setchannel1 ، /setchannel2 و /addsource"
        )
    elif data == "admin:storage":
        ensure_data_dir()
        usage = shutil.disk_usage(str(DATA_DIR))
        used = (usage.total - usage.free) / (1024 ** 3)
        await query.message.reply_text(f"💾 فضای فایل‌سیستم\nکل: {usage.total / (1024**3):.2f} GB\nاستفاده‌شده: {used:.2f} GB\nآزاد: {usage.free / (1024**3):.2f} GB\n\nاین آمار مربوط به فایل‌سیستم قابل مشاهده برای ربات است و ممکن است با سهمیه اختصاصی هاست متفاوت باشد.")
    elif data == "admin:errors":
        recent = ADMIN_ERROR_FILE.read_text(encoding="utf-8").splitlines()[-10:] if ADMIN_ERROR_FILE.exists() else []
        await query.message.reply_text("⚠️ خطاهای ثبت‌شده اخیر:\n\n" + ("\n".join(recent) if recent else "خطایی در فایل گزارش ثبت نشده است."))
    elif data == "admin:activity":
        recent = ADMIN_ACTIVITY_FILE.read_text(encoding="utf-8").splitlines()[-15:] if ADMIN_ACTIVITY_FILE.exists() else []
        await query.message.reply_text("🧾 آخرین فعالیت‌های مدیریتی:\n\n" + ("\n".join(recent) if recent else "هنوز فعالیتی ثبت نشده است."))
    elif data == "admin:back":
        await safe_delete_message(query.message)
        await query.message.chat.send_message("🛡 پنل مدیریت مالک", reply_markup=admin_panel_keyboard())
    elif data == "admin:stats" or data.startswith("admin:stats:"):
        await safe_delete_message(query.message)
        snap = get_stats_store().snapshot()
        if data == "admin:stats":
            text_msg = "📊 **Statistics**\n\nبازه موردنظر را انتخاب کن:"
            await query.message.chat.send_message(text_msg, reply_markup=admin_stats_keyboard(), parse_mode=ParseMode.MARKDOWN)
            return
        key = data.rsplit(":", 1)[-1]
        mapping = {
            "today": ("امروز", snap["today"]),
            "week": ("این هفته", snap["week"]),
            "month": ("این ماه", snap["month"]),
            "totals": ("مجموع کل", snap["totals"]),
        }
        title, counters = mapping.get(key, ("آمار", snap["totals"]))
        body = stats_store.format_stats_block(title, counters)
        body += f"\n\nتعداد روزهای ثبت‌شده: {snap.get('days_count', 0)}"
        await query.message.chat.send_message(body, reply_markup=admin_stats_keyboard(), parse_mode=ParseMode.MARKDOWN)
    elif data == "admin:backup":
        await safe_delete_message(query.message)
        await query.message.chat.send_message(
            "📦 **Backup & Restore**\n\nاز این بخش می‌توانی پشتیبان کامل بگیری یا بازیابی کنی.",
            reply_markup=admin_backup_keyboard(),
            parse_mode=ParseMode.MARKDOWN,
        )
    elif data == "admin:backup:full":
        await safe_delete_message(query.message)
        ensure_data_dir()
        try:
            raw = backup_store.make_backup_bytes(DATA_DIR, extra_meta={"version": VERSION, "kind": "manual"})
            bio = BytesIO(raw)
            bio.name = backup_store.backup_filename("manual")
            await query.message.chat.send_document(
                document=bio,
                filename=bio.name,
                caption=f"📦 بکاپ کامل Music Tag Bot {VERSION}\nفایل‌ها: مطابق manifest داخل ZIP",
            )
            record_stat(ops_success=1, files_sent=1)
            log_admin_activity("BACKUP_FULL")
        except Exception as exc:
            record_stat(ops_failed=1)
            await query.message.chat.send_message(f"❌ ساخت بکاپ ناموفق بود: {exc}")
        await query.message.chat.send_message("📦 Backup & Restore", reply_markup=admin_backup_keyboard())
    elif data == "admin:backup:restore":
        await safe_delete_message(query.message)
        context.user_data["waiting"] = "admin_full_restore_file"
        await query.message.chat.send_message(
            "📥 فایل ZIP بکاپ کامل را بفرست.\nپس از اعتبارسنجی، تأیید جداگانه گرفته می‌شود.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin:backup")]]),
        )
    elif data == "admin:backup:restore_confirm":
        await safe_delete_message(query.message)
        pending = context.user_data.pop("admin_restore_pending", None)
        context.user_data.pop("waiting", None)
        if not pending or not pending.get("raw"):
            await query.message.chat.send_message("درخواست بازیابی منقضی شده است.", reply_markup=admin_backup_keyboard())
            return
        try:
            try:
                rb = backup_store.make_backup_bytes(DATA_DIR, extra_meta={"version": VERSION, "kind": "pre_restore"})
                rbio = BytesIO(rb)
                rbio.name = backup_store.backup_filename("pre_restore")
                await query.message.chat.send_document(document=rbio, filename=rbio.name, caption="🛟 بکاپ rollback قبل از Restore")
            except Exception as rb_exc:
                print("pre-restore backup failed:", repr(rb_exc))
            result = backup_store.restore_backup_bytes(pending["raw"], DATA_DIR)
            record_stat(ops_success=1)
            log_admin_activity(f"RESTORE_FULL files={result.get('count')}")
            await query.message.chat.send_message(
                f"✅ بازیابی کامل انجام شد.\nتعداد فایل‌ها: {result.get('count')}",
                reply_markup=admin_backup_keyboard(),
            )
        except Exception as exc:
            record_stat(ops_failed=1)
            await query.message.chat.send_message(f"❌ بازیابی ناموفق: {exc}", reply_markup=admin_backup_keyboard())
    elif data == "admin:backup:restore_cancel":
        await safe_delete_message(query.message)
        context.user_data.pop("admin_restore_pending", None)
        context.user_data.pop("waiting", None)
        await query.message.chat.send_message("بازیابی لغو شد.", reply_markup=admin_backup_keyboard())
    elif data == "admin:backup:export_stats":
        await safe_delete_message(query.message)
        try:
            payload = get_stats_store().export_dict()
            raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            bio = BytesIO(raw)
            bio.name = f"statistics_export_{int(time.time())}.json"
            await query.message.chat.send_document(document=bio, filename=bio.name, caption="📊 Export Statistics")
            record_stat(ops_success=1, files_sent=1)
        except Exception as exc:
            record_stat(ops_failed=1)
            await query.message.chat.send_message(f"❌ Export آمار ناموفق: {exc}")
        await query.message.chat.send_message("📦 Backup & Restore", reply_markup=admin_backup_keyboard())
    elif data == "admin:backup:import_stats":
        await safe_delete_message(query.message)
        context.user_data["waiting"] = "admin_stats_import_file"
        await query.message.chat.send_message(
            "📥 فایل JSON آمار را بفرست (خروجی Export Statistics).",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin:backup")]]),
        )
    elif data == "admin:m9":
        await safe_delete_message(query.message)
        current = load_hidden_m9()
        context.user_data["waiting"] = "admin_m9_text"
        await query.message.chat.send_message(
            f"🔒 متن مخفی فعلی:\n\n{current}\n\nمتن جدید را بفرست یا لغو کن.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin:back")]]),
        )


# ==================== دستورات ====================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # مطمئن شو که از حالت آلبوم خارج شده
    context.user_data["album_mode"] = False
    context.user_data["editing_album_track"] = False
    context.user_data["single_mode"] = False

    await update.message.reply_text(
        "سلام! 🎵\n\n"
        "به **Music Tag Editor** خوش اومدی.\n\n"
        "• یک فایل MP3 بفرست تا ویرایش تگ‌ها شروع بشه.\n"
        "• از دکمه‌های پایین صفحه هم می‌تونی استفاده کنی.",
        reply_markup=main_reply_keyboard(),
        parse_mode=ParseMode.MARKDOWN,
    )


async def single_mode_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Switch explicitly to single-track editing mode."""
    context.user_data["album_mode"] = False
    context.user_data["editing_album_track"] = False
    context.user_data["single_mode"] = True
    context.user_data["waiting"] = None
    context.user_data["waiting_mode"] = None
    await update.message.reply_text(
        "🎧 حالت آهنگ تکی فعال شد.\n\nحالا یک فایل MP3 بفرست تا تگ‌های همان آهنگ را ویرایش کنی.",
        reply_markup=main_reply_keyboard(),
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # کامل از حالت آلبوم خارج شو
    context.user_data["waiting"] = None
    context.user_data["waiting_mode"] = None
    context.user_data["album_mode"] = False
    context.user_data["editing_album_track"] = False
    context.user_data["album_tracks"] = []
    context.user_data["main_artists"] = []
    context.user_data.pop("album_cover_file_id", None)
    context.user_data.pop("af_album_summary_text", None)
    context.user_data.pop("af_album_cover_posts", None)
    context.user_data.pop("af_album_cover_message_ids", None)
    context.user_data.pop("af_album_cover_pinned", None)

    # پوشه موقت آلبوم را پاک کن
    album_folder = context.user_data.get("album_folder")
    if album_folder and os.path.isdir(album_folder):
        shutil.rmtree(album_folder, ignore_errors=True)
    context.user_data["album_folder"] = None

    path = context.user_data.get("path")
    if path and os.path.exists(path):
        await update.message.reply_text(
            "✅ عملیات لغو شد.\nبرگشتی به منوی ویرایش.",
            reply_markup=main_reply_keyboard(),
        )
        # یک آپدیت ساختگی برای show_editor
        class FakeUpdate:
            def __init__(self, message):
                self.message = message
                self.callback_query = None
        await show_editor(FakeUpdate(update.message), context)
    else:
        await update.message.reply_text(
            "✅ عملیات لغو شد.\n"
            "از حالت آلبوم هم خارج شدی.\n"
            "حالا می‌تونی آهنگ تکی بفرستی یا از دکمه‌های پایین استفاده کنی.",
            reply_markup=main_reply_keyboard(),
        )




async def poster_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Start the one-command poster workflow."""
    context.user_data["waiting"] = "poster_photo"
    context.user_data["poster_session"] = {}
    sent = await update.effective_message.reply_text(
        "🖼 ساخت پوستر آرتیست\n\nعکس آرتیست را برایم بفرست.",
        reply_markup=poster_close_keyboard(),
    )
    context.user_data["poster_screen"] = (sent.chat_id, sent.message_id)
    try:
        await update.effective_message.delete()
    except TelegramError:
        pass

async def version_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    changes = "\n".join(f"• {item}" for item in VERSION_CHANGES)
    await update.message.reply_text(
        f"📦 **نسخه فعلی ربات شما: {VERSION}**\n\n"
        f"🆕 **تغییرات این نسخه:**\n{changes}",
        parse_mode=ParseMode.MARKDOWN,
    )


async def setchannel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Legacy alias → channel 1."""
    await setchannel1_command(update, context)


async def _start_channel_setup(update: Update, context: ContextTypes.DEFAULT_TYPE, slot: str):
    """Start channel setup and always give the user a visible response."""
    message = update.effective_message
    user = update.effective_user
    if message is None:
        return
    if not can_auto_forward(user.id if user else None):
        await message.reply_text("🔒 فقط مالک یا ادمین Auto Forward می‌تواند کانال مقصد را تنظیم کند.")
        return
    context.user_data["waiting"] = f"set_auto_forward_channel:{slot}"
    if slot == "1":
        slot_name = "کانال اصلی (Main Channel)"
    elif slot == "2":
        slot_name = "کانال Full Archive"
    elif slot == "source":
        slot_name = "کانال Source (Media Group staging)"
    else:
        slot_name = f"کانال {slot}"
    try:
        markup = channel_picker_keyboard(slot)
        await message.reply_text(
            f"📢 تنظیم {slot_name}\n\n"
            "برای باز کردن فهرست کانال‌ها، دکمه «➕ افزودن کانال» را که پایین صفحه ظاهر می‌شود لمس کن.\n"
            "اگر دکمه انتخاب کانال در نسخه تلگرام تو پشتیبانی نشد، می‌توانی آیدی عددی یا یوزرنیم را همین‌جا بفرستی.\n"
            "ربات باید در کانال ادمین و دارای مجوز ارسال پیام باشد.",
            reply_markup=markup,
        )
    except Exception as exc:
        # Do not silently fail: leave manual setup available and record the cause.
        print(f"CHANNEL_PICKER_SETUP_ERROR slot={slot}: {exc!r}")
        log_admin_error(f"CHANNEL_PICKER_SETUP_ERROR slot={slot}: {exc!r}")
        await message.reply_text(
            f"📢 تنظیم {slot_name}\n\n"
            "دکمه انتخاب کانال در این لحظه قابل نمایش نیست. آیدی عددی یا یوزرنیم کانال را همین‌جا بفرست.\n"
            "برای لغو /cancel را بزن.",
            reply_markup=ReplyKeyboardRemove(),
        )


async def setchannel1_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _start_channel_setup(update, context, "1")


async def setchannel2_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _start_channel_setup(update, context, "2")


async def channelstatus_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id if update.effective_user else None
    ch1 = get_af_channel(context, "1", uid)
    ch2 = get_af_channel(context, "2", uid)
    chs = get_af_channel(context, "source", uid)
    lines = ["📢 وضعیت کانال‌ها\n"]
    if ch1:
        lines.append(f"۱) Main: `{ch1['chat_id']}` — {escape_md(ch1.get('title') or '—')}")
    else:
        lines.append("۱) Main: تنظیم نشده (/setchannel1)")
    if ch2:
        lines.append(f"۲) Full Archive: `{ch2['chat_id']}` — {escape_md(ch2.get('title') or '—')}")
    else:
        lines.append("۲) Full Archive: تنظیم نشده (/setchannel2)")
    if chs:
        lines.append(f"۳) Source: `{chs['chat_id']}` — {escape_md(chs.get('title') or '—')}")
    else:
        lines.append("۳) Source: تنظیم نشده (/addsource)")
    lines.append("\nتنظیمات هر کاربر جداگانه و در فایل پایدار ذخیره می‌شوند.")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)


async def addsource_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _start_channel_setup(update, context, "source")


async def sources_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id if update.effective_user else None
    chs = get_af_channel(context, "source", uid)
    if chs:
        text = (
            "📋 وضعیت کانال Source\n\n"
            f"• عنوان: {chs.get('title') or '—'}\n"
            f"• شناسه: `{chs['chat_id']}`\n\n"
            "این کانال فقط برای Media Group آلبوم (staging موقت) استفاده می‌شود.\n"
            "برای تغییر: /addsource"
        )
    else:
        text = (
            "📋 وضعیت کانال Source\n\n"
            "❌ هنوز کانال Source تنظیم نشده است.\n"
            "برای تنظیم، دستور /addsource را اجرا کن.\n\n"
            "کانال Source فقط برای مسیر Media Group آلبوم استفاده می‌شود و از Channel 1/2 جدا است."
        )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)


async def tag_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "⚙️ **Tag Defaults Configuration**\n\n"
        "Choose what you want to configure.\n"
        "Defaults are saved permanently and only applied when you click **Apply Default Tags**.",
        reply_markup=tag_config_keyboard(),
        parse_mode=ParseMode.MARKDOWN,
    )


async def unreleased_cover_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    exists = UNRELEASED_COVER_FILE.exists()
    status = "✅ کاور پیش‌فرض ثبت شده است." if exists else "❌ هنوز کاوری ثبت نشده است."
    await update.message.reply_text(
        f"🖼️ مدیریت کاور Unreleased Track\n\n{status}\n"
        "برای ثبت یا جایگزینی کاور، دکمه زیر را بزن و تصویر را ارسال کن.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📤 ارسال / تغییر کاور پیش‌فرض", callback_data="unrel:upload")],
            [InlineKeyboardButton("🗑 حذف کاور پیش‌فرض", callback_data="unrel:delete")],
        ]),
    )


async def album_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    old = context.user_data.get("album_folder")
    if old and os.path.isdir(old):
        shutil.rmtree(old, ignore_errors=True)

    folder = tempfile.mkdtemp(prefix="album_")
    context.user_data["album_mode"] = True
    context.user_data["album_folder"] = folder
    context.user_data["album_tracks"] = []
    context.user_data["album_seen_message_ids"] = set()
    context.user_data["album_receive_attempt"] = 0
    context.user_data["main_artists"] = []
    context.user_data.pop("album_summary_draft", None)
    context.user_data.pop("album_summary_confirmed", None)
    context.user_data.pop("af_album_cover_posts", None)
    context.user_data.pop("af_album_cover_message_ids", None)
    context.user_data.pop("af_album_summary_message_ids", None)
    context.user_data.pop("af_album_cover_pinned", None)
    context.user_data["album_cover_file_id"] = None
    context.user_data["waiting"] = "album_cover"

    sent = await send_temporary_prompt(
        update.message, context,
        "💿 **Album Mode**\n\n"
        "اول عکس کاور آلبوم را به‌صورت Photo یا فایل تصویر بفرست.\n"
        "بعد از دریافت کاور، نام هنرمند(های) اصلی آلبوم را می‌پرسم.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=album_exit_keyboard(),
    )
    nav_push(context, "album_setup", sent.message_id, parent="main")


# ==================== آرشیو موسیقی (نسخه پایه قابل استفاده) ====================

def source_intake_stats(archive: dict, source_key: str) -> dict:
    bucket = (archive.get("sources") or {}).get(source_key) or []
    received = len(bucket)
    too_large = sum(1 for x in bucket if int(x.get("size") or 0) > MAX_SIZE)
    invalid = sum(1 for x in bucket if not x.get("file_id"))
    processable = sum(1 for x in bucket if x.get("file_id") and int(x.get("size") or 0) <= MAX_SIZE)
    failed = sum(1 for x in bucket if x.get("error") or x.get("status") == "failed")
    return {
        "received": received, "too_large": too_large, "invalid": invalid,
        "failed": failed, "processable": processable,
        "label": "A" if source_key == "source_a" else "B", "key": source_key,
    }


def format_source_intake_report(stats: dict) -> str:
    label = stats["label"]
    return (
        f"📋 گزارش دریافت Source {label}\n\n"
        f"• تعداد آهنگ‌های دریافت‌شده: {stats['received']}\n"
        f"• تعداد فایل‌های بزرگ‌تر از حد مجاز: {stats['too_large']}\n"
        f"• تعداد فایل‌های نامعتبر (بدون file_id): {stats['invalid']}\n"
        f"• تعداد خطاهای ثبت‌شده: {stats['failed']}\n"
        f"• تعداد آهنگ‌های قابل پردازش: {stats['processable']}"
    )


def source_finish_keyboard(source_key: str) -> InlineKeyboardMarkup:
    label = "A" if source_key == "source_a" else "B"
    cont = "arch:continue_a" if source_key == "source_a" else "arch:continue_b"
    conf = "arch:confirm_a" if source_key == "source_a" else "arch:confirm_b"
    export = "arch:export_a" if source_key == "source_a" else "arch:export_b"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"➕ ادامه دریافت Source {label}", callback_data=cont)],
        [InlineKeyboardButton(f"✅ اتمام Source {label} و مرحله بعد", callback_data=conf)],
        [InlineKeyboardButton(f"📄 خروجی TXT فهرست Source {label}", callback_data=export)],
        [InlineKeyboardButton("🔙 منوی آرشیو", callback_data="arch:menu")],
    ])


def export_source_txt(archive: dict, source_key: str) -> bytes:
    bucket = (archive.get("sources") or {}).get(source_key) or []
    lines = [
        f"# Music Tag Bot — Source {'A' if source_key=='source_a' else 'B'} track list",
        f"# count={len(bucket)}",
        "# Edit display names if needed. Keep the ---DATA--- section intact.",
        "",
    ]
    tracks = []
    for i, x in enumerate(bucket, 1):
        title = (x.get("title") or Path(str(x.get("name") or f"track_{i}")).stem).strip()
        artist = (x.get("artist") or "").strip()
        display = f"{title} - {artist}" if artist else title
        lines.append(display)
        tracks.append({
            "number": i, "name": x.get("name"), "title": x.get("title"),
            "artist": x.get("artist"), "duration": x.get("duration"), "size": x.get("size"),
            "file_id": x.get("file_id"), "file_unique_id": x.get("file_unique_id"),
            "message_id": x.get("message_id"),
            "source": "A" if source_key == "source_a" else "B", "display": display,
        })
    payload = {"format": "source-list-v1", "source": source_key, "tracks": tracks}
    lines += ["", "---DATA---", json.dumps(payload, ensure_ascii=False, separators=(",", ":"))]
    return ("\n".join(lines) + "\n").encode("utf-8")


def archive_keyboard(include_auto_resume=False):
    rows = [
        [InlineKeyboardButton("📥 دریافت Source A / B", callback_data="arch:review_menu")],
        [InlineKeyboardButton("🗂 مخزن کانال‌ها", callback_data="repo:menu")],
        [InlineKeyboardButton("🎭 مدیریت نام‌های جایگزین آرتیست‌ها", callback_data="artistmap:menu")],
        [InlineKeyboardButton("🎧 Audio Scanner (A/B)", callback_data="ascan:menu")],
        [InlineKeyboardButton("🔍 Archive Self-Scan", callback_data="sscan:menu")],
        [InlineKeyboardButton("🩺 سلامت منابع A/B", callback_data="arch:health")],
        [InlineKeyboardButton("📥 ورودی بررسی منابع", callback_data="arch:input_menu")],
        [InlineKeyboardButton("❌ بستن آرشیو", callback_data="arch:close")],
    ]
    if include_auto_resume:
        rows.insert(-1, [InlineKeyboardButton("▶️ ادامه آرشیو خودکار قبلی", callback_data="arch:auto_resume")])
    return InlineKeyboardMarkup(rows)

def audio_scanner_keyboard():
    """Minimal scanner UI — definite dups are auto-resolved; only review needs attention."""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 شروع / ادامه اسکن", callback_data="ascan:scan")],
        [InlineKeyboardButton("📊 گزارش آخرین اسکن", callback_data="ascan:results")],
        [InlineKeyboardButton("🔎 نیازمند بررسی", callback_data="ascan:review_list")],
        [InlineKeyboardButton("📄 دریافت خروجی فهرست", callback_data="ascan:export")],
        [InlineKeyboardButton("⚙️ تنظیم آستانه تشخیص تکراری", callback_data="ascan:settings")],
        [InlineKeyboardButton("🔙 منوی آرشیو", callback_data="arch:menu")],
    ])


def self_scan_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📥 دریافت / ادامه آهنگ‌های آرشیو", callback_data="sscan:intake")],
        [InlineKeyboardButton("🔍 شروع اسکن آرشیو", callback_data="sscan:run")],
        [InlineKeyboardButton("📊 مشاهده نتایج آخرین اسکن", callback_data="sscan:results")],
        [InlineKeyboardButton("🛠 مدیریت تکراری‌ها (Keep/Drop)", callback_data="sscan:manage")],
        [InlineKeyboardButton("🔎 موارد نیازمند بررسی", callback_data="sscan:review")],
        [InlineKeyboardButton("📄 گزارش کامل", callback_data="sscan:export")],
        [InlineKeyboardButton("📁 فهرست تمیز (بدون Drop)", callback_data="sscan:export_clean")],
        [InlineKeyboardButton("🩺 سلامت این آرشیو", callback_data="sscan:health")],
        [InlineKeyboardButton("🗑 پاک کردن نشست Self-Scan", callback_data="sscan:clear")],
        [InlineKeyboardButton("🔙 منوی آرشیو", callback_data="arch:menu")],
    ])


def get_self_scan(context, user_id=None):
    st = context.user_data.get("self_scan")
    if not isinstance(st, dict):
        if user_id is not None:
            st = self_scan.load_state(DATA_DIR, int(user_id))
        else:
            st = self_scan.empty_state()
        context.user_data["self_scan"] = st
    return st


async def self_scan_run_worker(context, user_id, chat_id, progress_message_id):
    bot = context.application.bot
    st = self_scan.load_state(DATA_DIR, user_id)
    context.user_data["self_scan"] = st
    tracks = st.get("tracks") or []
    if not tracks:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=progress_message_id,
            text="آهنگی در Self-Scan نیست. اول آهنگ‌ها را بفرست.",
            reply_markup=self_scan_keyboard(),
        )
        return
    temp_root = Path(tempfile.mkdtemp(prefix="self_scan_", dir=str(DATA_DIR)))
    try:
        analyses = dict(st.get("analyses") or {})
        total = len(tracks)
        errors = 0
        for i, tr in enumerate(tracks):
            if context.user_data.get("self_scan_cancel"):
                await bot.edit_message_text(
                    chat_id=chat_id, message_id=progress_message_id,
                    text=f"⏹ اسکن متوقف شد. پیشرفت تحلیل: {i}/{total}",
                    reply_markup=self_scan_keyboard(),
                )
                st["analyses"] = analyses
                self_scan.save_state(DATA_DIR, user_id, st)
                return
            key = tr.get("cache_key") or ""
            if key and analyses.get(key) and analyses[key].get("content_hash"):
                continue
            fid = tr.get("file_id")
            if not fid or int(tr.get("size") or 0) > MAX_SIZE:
                errors += 1
                continue
            tmp = temp_root / f"{i}.mp3"
            try:
                tg = await bot.get_file(fid)
                await download_to_drive_retry(tg, str(tmp))
                an = await asyncio.to_thread(analyze_local_file, tmp)
                if key:
                    analyses[key] = an
                if an.get("error") and not an.get("content_hash"):
                    errors += 1
            except Exception as exc:
                errors += 1
                print("self_scan analyze error:", repr(exc))
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
            if i % 3 == 0 or i + 1 == total:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id, message_id=progress_message_id,
                        text=f"🔍 Self-Scan — تحلیل: {i+1}/{total} | خطا: {errors}",
                        reply_markup=InlineKeyboardMarkup(
                            [[InlineKeyboardButton("⏹ لغو", callback_data="sscan:cancel")]]
                        ),
                    )
                except Exception:
                    pass
        st["analyses"] = analyses
        try:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=progress_message_id,
                text=f"🔍 مقایسه جفت‌ها روی {total} آهنگ…",
            )
        except Exception:
            pass
        results = await asyncio.to_thread(self_scan.build_groups, tracks, analyses)
        results["stats"]["errors"] = errors
        st["results"] = results
        st["phase"] = "done"
        self_scan.save_state(DATA_DIR, user_id, st)
        context.user_data["self_scan"] = st
        text = (
            self_scan.format_report(st)
            + "\n\n"
            + self_scan.format_groups(st, limit=8)
        )
        await bot.edit_message_text(
            chat_id=chat_id, message_id=progress_message_id,
            text=text[:4000],
            reply_markup=self_scan_keyboard(),
        )
    except Exception as exc:
        print("self_scan_run_worker error:", repr(exc))
        try:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=progress_message_id,
                text=f"❌ Self-Scan خطا: {type(exc).__name__}: {str(exc)[:250]}",
                reply_markup=self_scan_keyboard(),
            )
        except Exception:
            pass
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
        context.user_data.pop("self_scan_task", None)
        context.user_data.pop("self_scan_cancel", None)


def scanner_user_allowed(user_id):
    # If OWNER_ID is configured, keep archive analysis owner-only.
    return (not OWNER_ID) or is_owner(user_id)


def scanner_sync_current_archive(context, user_id, chat_id):
    archive = context.user_data.get("archive") or {}
    sources = archive.get("sources") or {}
    store = get_audio_scanner_store()
    count = 0
    for source_key, label in (("source_a", "A"), ("source_b", "B")):
        for item in sources.get(source_key, []) or []:
            if not item.get("file_id") or not item.get("message_id"):
                continue
            store.register_track(
                user_id=user_id, source=label, chat_id=int(chat_id),
                message_id=int(item["message_id"]), file_id=item["file_id"],
                file_unique_id=item.get("file_unique_id"),
                name=item.get("name") or "بدون نام.mp3",
                size=int(item.get("size") or 0), duration=item.get("duration"),
            )
            count += 1
    return count



async def _fingerprint_source_item(context, entry, source_label, temp_root: Path):
    """Download one archive source item and return (item_dict, analysis_or_none)."""
    item = dict(
        entry,
        source=source_label,
        duplicate_level="independent",
        review=False,
        status="pending",
        fingerprint_score=None,
        removed=False,
        removed_reason=None,
    )
    fid = entry.get("file_id")
    if not fid:
        item["review"] = True
        item["duplicate_level"] = "unanalyzed"
        item["review_note"] = "بدون file_id"
        return item, None
    if int(entry.get("size") or 0) > MAX_SIZE:
        item["review"] = True
        item["duplicate_level"] = "unanalyzed"
        item["review_note"] = "حجم بیش از حد مجاز"
        return item, None
    tmp = temp_root / f"{source_label}_{entry.get('message_id') or id(entry)}.mp3"
    try:
        tg_file = await context.bot.get_file(fid)
        await download_to_drive_retry(tg_file, str(tmp))
        analysis = await asyncio.to_thread(analyze_local_file, tmp)
        return item, analysis
    except Exception as exc:
        item["review"] = True
        item["duplicate_level"] = "unanalyzed"
        item["review_note"] = f"خطا: {exc!r}"
        return item, None
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def load_scanner_threshold(user_id: int) -> float:
    ensure_data_dir()
    path = DATA_DIR / "audio_scanner_settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        value = float((data.get(str(user_id)) or {}).get("threshold", DEFAULT_THRESHOLD))
        return max(50.0, min(100.0, value))
    except Exception:
        return DEFAULT_THRESHOLD


def save_scanner_threshold(user_id: int, value: float) -> None:
    ensure_data_dir()
    path = DATA_DIR / "audio_scanner_settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict): data = {}
    except Exception:
        data = {}
    data.setdefault(str(user_id), {})["threshold"] = float(max(50.0, min(100.0, value)))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _is_exact_match(analysis_a, analysis_b, threshold=EXACT_THRESHOLD) -> tuple[bool, float]:
    if not analysis_a or not analysis_b:
        return False, 0.0
    score = similarity_between_analyses(analysis_a, analysis_b)
    return score >= float(threshold), score


def _is_review_match(analysis_a, analysis_b, threshold=EXACT_THRESHOLD) -> tuple[bool, float]:
    if not analysis_a or not analysis_b:
        return False, 0.0
    review_floor = min(REVIEW_THRESHOLD, max(0.0, float(threshold) - 0.01))
    score = similarity_between_analyses(analysis_a, analysis_b)
    return review_floor <= score < float(threshold), score


async def resolve_archive_with_priority(context, progress_cb=None, threshold=EXACT_THRESHOLD) -> dict:
    """Fingerprint Source A/B, auto-drop definite duplicates with A priority.

    Returns stats + final queue written into context.user_data['archive']['queue'].
    """
    archive = context.user_data.setdefault("archive", {"sources": {"source_a": [], "source_b": []}, "queue": []})
    sources = archive.setdefault("sources", {"source_a": [], "source_b": []})
    temp_root = Path(tempfile.mkdtemp(prefix="arch_resolve_", dir=str(DATA_DIR)))
    stats = {
        "total_received": 0,
        "from_a": 0,
        "from_b": 0,
        "kept_a": 0,
        "kept_b": 0,
        "removed_definite": 0,
        "removed_within_a": 0,
        "removed_within_b": 0,
        "removed_b_vs_a": 0,
        "review_count": 0,
        "errors": 0,
        "final_count": 0,
    }
    try:
        a_raw = list(sources.get("source_a") or [])
        b_raw = list(sources.get("source_b") or [])
        stats["from_a"] = len(a_raw)
        stats["from_b"] = len(b_raw)
        stats["total_received"] = len(a_raw) + len(b_raw)

        # --- analyze A ---
        a_items = []  # list of (item, analysis)
        for i, entry in enumerate(sorted(a_raw, key=lambda x: x.get("message_id") or 0)):
            if progress_cb:
                await progress_cb(f"تحلیل Source A: {i+1}/{len(a_raw)}")
            item, analysis = await _fingerprint_source_item(context, entry, "A", temp_root)
            if item.get("duplicate_level") == "unanalyzed":
                stats["errors"] += 1
            a_items.append((item, analysis))

        # Dedup within A (keep first occurrence of each exact cluster)
        kept_a = []  # list of (item, analysis)
        for item, analysis in a_items:
            if item.get("duplicate_level") == "unanalyzed":
                item["review"] = True
                kept_a.append((item, analysis))
                stats["review_count"] += 1
                continue
            drop = False
            for kept_item, kept_an in kept_a:
                if kept_item.get("removed"):
                    continue
                exact, score = _is_exact_match(analysis, kept_an, threshold)
                if exact:
                    item["removed"] = True
                    item["removed_reason"] = f"duplicate_within_A score={score}"
                    item["fingerprint_score"] = score
                    stats["removed_within_a"] += 1
                    stats["removed_definite"] += 1
                    drop = True
                    break
                rev, score = _is_review_match(analysis, kept_an, threshold)
                if rev:
                    item["review"] = True
                    item["duplicate_level"] = "review"
                    item["fingerprint_score"] = score
                    item["review_matches"] = [{
                        "title": track_display_name(kept_item),
                        "criteria": [f"Audio Fingerprint {score}%"],
                    }]
                    item["review_note"] = "مشابه داخل Source A — نیاز به بررسی"
                    stats["review_count"] += 1
            if not drop:
                kept_a.append((item, analysis))

        # --- analyze B ---
        b_items = []
        for i, entry in enumerate(sorted(b_raw, key=lambda x: x.get("message_id") or 0)):
            if progress_cb:
                await progress_cb(f"تحلیل Source B: {i+1}/{len(b_raw)}")
            item, analysis = await _fingerprint_source_item(context, entry, "B", temp_root)
            if item.get("duplicate_level") == "unanalyzed":
                stats["errors"] += 1
            b_items.append((item, analysis))

        kept_b = []
        for item, analysis in b_items:
            if item.get("duplicate_level") == "unanalyzed":
                item["review"] = True
                kept_b.append((item, analysis))
                stats["review_count"] += 1
                continue
            # Compare against kept A — A always wins
            drop = False
            for kept_item, kept_an in kept_a:
                exact, score = _is_exact_match(analysis, kept_an, threshold)
                if exact:
                    item["removed"] = True
                    item["removed_reason"] = f"duplicate_of_A score={score}"
                    item["fingerprint_score"] = score
                    kept_item["also_in_source_b"] = True
                    kept_item["fingerprint_score"] = score
                    stats["removed_b_vs_a"] += 1
                    stats["removed_definite"] += 1
                    drop = True
                    break
                rev, score = _is_review_match(analysis, kept_an, threshold)
                if rev:
                    item["review"] = True
                    item["duplicate_level"] = "review"
                    item["fingerprint_score"] = score
                    item["review_matches"] = [{
                        "title": track_display_name(kept_item),
                        "criteria": [f"Audio Fingerprint {score}%"],
                    }]
                    item["review_note"] = "مشابه با Source A — نیاز به بررسی (حذف خودکار نشد)"
                    stats["review_count"] += 1
            if drop:
                continue
            # Dedup within kept B
            for kb_item, kb_an in kept_b:
                exact, score = _is_exact_match(analysis, kb_an, threshold)
                if exact:
                    item["removed"] = True
                    item["removed_reason"] = f"duplicate_within_B score={score}"
                    item["fingerprint_score"] = score
                    stats["removed_within_b"] += 1
                    stats["removed_definite"] += 1
                    drop = True
                    break
            if not drop:
                kept_b.append((item, analysis))

        # Build final queue: only non-removed
        final = []
        for item, _an in kept_a:
            if item.get("removed"):
                continue
            item.pop("_analysis", None)
            final.append(item)
            stats["kept_a"] += 1
        for item, _an in kept_b:
            if item.get("removed"):
                continue
            item.pop("_analysis", None)
            final.append(item)
            stats["kept_b"] += 1

        for i, x in enumerate(final, 1):
            x["number"] = i
            x["status"] = x.get("status") or "pending"

        archive["queue"] = final
        archive["phase"] = "queue"
        archive["scan_stats"] = stats
        # Keep a side log of removed items for report (not in queue)
        archive["removed_log"] = [
            {
                "name": (it.get("name") or it.get("title")),
                "source": it.get("source"),
                "reason": it.get("removed_reason"),
                "score": it.get("fingerprint_score"),
            }
            for it, _ in (a_items + b_items)
            if it.get("removed")
        ]
        stats["final_count"] = len(final)
        return stats
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)



def archive_intake_mode_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⚡ شروع آرشیو خودکار", callback_data="arch:mode:auto")],
        [InlineKeyboardButton("🖐 شروع آرشیو دستی", callback_data="arch:mode:manual")],
        [InlineKeyboardButton("❌ لغو", callback_data="arch:start_cancel")],
    ])


def archive_start_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("▶️ شروع از ابتدا", callback_data="arch:start_begin")],
        [InlineKeyboardButton("⏩ شروع از آهنگ انتخابی", callback_data="arch:start_pick")],
        [InlineKeyboardButton("❌ لغو", callback_data="arch:start_cancel")],
    ])


def _archive_other_album(tags: dict, defaults: dict, target_artist: str = '') -> bool:
    title = str(tags.get("title") or "").strip()
    album = str(tags.get("album") or "").strip()
    album_artist = str(tags.get("albumartist") or "").strip()
    track_raw = str(tags.get("track") or "").strip()
    try:
        track_no = int(re.match(r"\s*(\d+)", track_raw).group(1))
    except Exception:
        return False
    target = str(target_artist or "").strip()
    if not (album and title and normalize_name(album) != normalize_name(title)):
        return False
    if not (2 <= track_no <= 30):
        return False
    if not target:
        return False
    target_names = {normalize_name(x) for x in split_artists(target) if normalize_name(x)}
    album_names = {normalize_name(x) for x in split_artists(album_artist) if normalize_name(x)}
    return not bool(target_names & album_names)


def _clean_protected_promo(value):
    return re.sub(r"@.*$", "", str(value or "")).strip()


async def auto_archive_worker(context, user_id: int, chat_id: int, status_message_id: int):
    """Process archive queue sequentially; journal each outcome to persistent repository state."""
    archive = context.user_data.get("archive") or {}
    queue = archive.get("queue") or []
    dest = channel_repo.get_repo_channel(DATA_DIR, user_id, "dest")
    saved_state = channel_repo.load_queue_state(DATA_DIR, user_id) or {}
    force_rearchive = bool(archive.pop("force_rearchive", False) or saved_state.get("force_rearchive"))
    saved_outcomes = saved_state.get("outcomes") if saved_state.get("mode") == "auto" else None
    outcomes = {"success": list((saved_outcomes or {}).get("success") or []),
                "duplicate": [tuple(x) for x in ((saved_outcomes or {}).get("duplicate") or [])],
                "failed": [tuple(x) for x in ((saved_outcomes or {}).get("failed") or [])]}
    bot = context.application.bot
    if not dest:
        await bot.edit_message_text(chat_id=chat_id, message_id=status_message_id,
            text="❌ کانال مقصد در «مخزن کانال‌ها» تنظیم نشده است. ابتدا مقصد را تنظیم کن.",
            reply_markup=archive_keyboard())
        return
    archive["auto_running"] = True
    archive["auto_cancel"] = False
    archive["auto_pause"] = False
    archive["auto_skip"] = False
    temp_root = Path(tempfile.mkdtemp(prefix="auto_archive_", dir=str(DATA_DIR)))
    try:
        for index, item in enumerate(queue):
            if item.get("status") in ("confirmed", "delivered", "duplicate", "failed", "skipped", "too_large"):
                continue
            if archive.get("auto_cancel"):
                break
            while archive.get("auto_pause") and not archive.get("auto_cancel"):
                await asyncio.sleep(1)
            if archive.get("auto_cancel"):
                break
            if archive.get("auto_skip"):
                archive["auto_skip"] = False
                item["status"] = "skipped"
                outcomes["failed"].append((item.get("title") or item.get("name") or f"Track {index+1}", "با درخواست کاربر رد شد"))
                try:
                    channel_repo.save_queue_state(DATA_DIR, user_id, {"queue": queue, "cursor": index,
                        "mode": "auto", "outcomes": outcomes, "force_rearchive": force_rearchive, "updated_at": time.time()})
                except Exception:
                    pass
                continue

            label = item.get("title") or Path(str(item.get("name") or "بدون نام")).stem
            item["status"] = "in_progress"
            try:
                # A track already present in the destination is skipped, never re-sent.
                dest_match, dest_conf = (None, "none")
                if not force_rearchive:
                    dest_match, dest_conf = channel_repo.match_track(DATA_DIR, user_id,
                        title=item.get("title") or "", artist=item.get("artist") or "",
                        file_name=item.get("name") or "", duration=int(item.get("duration") or 0),
                        preferred_source="dest")
                if dest_match and dest_conf in ("exact", "high"):
                    item["status"] = "duplicate"
                    outcomes["duplicate"].append((label, "از قبل در آرشیو مقصد وجود دارد"))
                    try:
                        channel_repo.save_queue_state(DATA_DIR, user_id, {"queue": queue, "cursor": index,
                            "mode": "auto", "outcomes": outcomes, "force_rearchive": force_rearchive, "updated_at": time.time()})
                    except Exception:
                        pass
                    try:
                        await bot.edit_message_text(chat_id=chat_id, message_id=status_message_id,
                            text=f"⚡ آرشیو خودکار\nپیشرفت: {index+1}/{len(queue)}\nموفق: {len(outcomes['success'])} | تکراری: {len(outcomes['duplicate'])} | ناموفق: {len(outcomes['failed'])}\n\nتکراری: {label}",
                            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏸ توقف", callback_data="arch:auto_pause"),
                                                                InlineKeyboardButton("⏭ رد آهنگ", callback_data="arch:auto_skip")],
                                                               [InlineKeyboardButton("❌ لغو عملیات", callback_data="arch:auto_cancel")]]))
                    except Exception:
                        pass
                    continue
                # Locate original in the declared source first; fall back to either source.
                src_key = str(item.get("source") or "").lower()
                preferred = "source_a" if src_key in ("a", "source_a") else ("source_b" if src_key in ("b", "source_b") else None)
                match = None
                confidence = "none"
                if preferred:
                    match, confidence = channel_repo.match_track(DATA_DIR, user_id,
                        title=item.get("title") or "", artist=item.get("artist") or "",
                        file_name=item.get("name") or "", duration=int(item.get("duration") or 0),
                        preferred_source=preferred)
                if not match or confidence not in ("exact", "high"):
                    match, confidence = channel_repo.match_track(DATA_DIR, user_id,
                        title=item.get("title") or "", artist=item.get("artist") or "",
                        file_name=item.get("name") or "", duration=int(item.get("duration") or 0))
                file_id = (match or {}).get("file_id") or item.get("file_id")
                if not file_id:
                    raise RuntimeError("فایل در Source A/B پیدا نشد")
                if match and match.get("file_size") and int(match["file_size"]) > MAX_SIZE:
                    item["status"] = "too_large"
                    outcomes["failed"].append((label, "حجم بیشتر از محدودیت ۲۰ مگابایت"))
                    channel_repo.save_queue_state(DATA_DIR, user_id, {"queue": queue, "cursor": index,
                        "mode": "auto", "outcomes": outcomes, "force_rearchive": force_rearchive, "updated_at": time.time()})
                    continue
                tg_file = await bot.get_file(file_id)
                tmp_path = temp_root / f"track_{index+1}.mp3"
                await download_to_drive_retry(tg_file, str(tmp_path))
                if tmp_path.stat().st_size > MAX_SIZE:
                    item["status"] = "too_large"
                    outcomes["failed"].append((label, "حجم بیشتر از محدودیت ۲۰ مگابایت"))
                    tmp_path.unlink(missing_ok=True)
                    channel_repo.save_queue_state(DATA_DIR, user_id, {"queue": queue, "cursor": index,
                        "mode": "auto", "outcomes": outcomes, "force_rearchive": force_rearchive, "updated_at": time.time()})
                    continue
                mt_load(str(tmp_path))
                MP3(str(tmp_path))

                # Normalize complete Artist tag components before applying Default Tags.
                mapping_rules = load_artist_mappings(user_id)
                if mapping_rules:
                    mapped_artist, mapping_count = map_artist_value(
                        get_tags(str(tmp_path)).get("artist", ""), mapping_rules
                    )
                    if mapping_count:
                        set_tag(str(tmp_path), "artist", mapped_artist)
                        verified_artist = get_tags(str(tmp_path)).get("artist", "")
                        if str(verified_artist or "").strip() != str(mapped_artist).strip():
                            raise RuntimeError("ذخیره Artist Mapping در تگ Artist تأیید نشد؛ برای جلوگیری از ارسال با نام اشتباه، این آهنگ متوقف شد.")

                defaults_bundle = get_user_defaults(user_id)
                single_defaults = defaults_bundle.get("single") or {}
                album_defaults = defaults_bundle.get("album") or {}
                original_tags = get_tags(str(tmp_path))
                cover_backup = get_cover(str(tmp_path))
                target_defaults = dict(album_defaults)
                target_defaults.update({k: v for k, v in single_defaults.items() if v not in (None, "")})
                archive_target_artist = str(archive.get("target_artist") or "").strip()
                is_other = _archive_other_album(original_tags, target_defaults, archive_target_artist)
                if is_other:
                    # Preserve exactly Album, Track Number, Album Artist; defaults control Year and Disc.
                    protected = {k: original_tags.get(k) for k in ("album", "track", "albumartist")}
                    apply_defaults_to_file(str(tmp_path), album_defaults, is_single=False)
                    for key, value in protected.items():
                        clean = _clean_protected_promo(value)
                        if clean and clean != "—":
                            set_tag(str(tmp_path), key, clean)
                        else:
                            delete_tag(str(tmp_path), key)
                else:
                    apply_defaults_to_file(str(tmp_path), single_defaults, is_single=True)
                if cover_backup:
                    restore_cover_from_backup(str(tmp_path), cover_backup)

                final_tags = get_tags(str(tmp_path))
                # Reuse the same filename rules as the interactive Apply Default Tags flow.
                if is_other:
                    output_name = generate_other_album_filename(
                        final_tags.get("artist", ""),
                        final_tags.get("title", ""),
                        final_tags.get("albumartist", ""),
                    )
                else:
                    output_name = generate_filename(
                        final_tags.get("artist", ""), final_tags.get("title", "")
                    )
                if not output_name.lower().endswith(".mp3"):
                    output_name += ".mp3"

                # Telegram consumes upload streams. Keep JPEG bytes and create a fresh
                # BytesIO for every send attempt, including attempts after RetryAfter.
                telegram_thumb_bytes = None
                if cover_backup:
                    try:
                        prepared_thumb = make_telegram_thumbnail(cover_backup)
                        telegram_thumb_bytes = prepared_thumb.getvalue()
                        prepared_thumb.close()
                    except Exception as cover_exc:
                        print("auto archive thumbnail preparation error:", repr(cover_exc))
                # Apply Auto Caption (same logic as AF / media-group paths).
                # Archive Mode dest is normally FA; use main only when dest matches AF slot 1.
                caption_mode = "fa"
                try:
                    main_ch = get_af_channel(context, "1", user_id)
                    if main_ch and int(main_ch.get("chat_id", 0)) == int(dest["chat_id"]):
                        caption_mode = "main"
                except Exception:
                    caption_mode = "fa"
                artist_for_caption = (
                    final_tags.get("artist")
                    or final_tags.get("albumartist")
                    or item.get("performer")
                    or ""
                )
                if caption_mode == "main":
                    try:
                        await ensure_dynamic_archive_link(bot, user_id, artist_for_caption)
                    except Exception as link_exc:
                        print("auto archive ensure_dynamic_archive_link error:", repr(link_exc))
                caption = build_auto_caption(
                    user_id,
                    int(dest["chat_id"]),
                    str(tmp_path),
                    artist_for_caption,
                    caption_mode,
                )
                while True:
                    try:
                        thumb_upload = None
                        if telegram_thumb_bytes:
                            thumb_upload = BytesIO(telegram_thumb_bytes)
                            thumb_upload.name = "cover.jpg"
                        with open(tmp_path, "rb") as audio_file:
                            sent = await bot.send_audio(
                                chat_id=int(dest["chat_id"]), audio=audio_file,
                                filename=output_name,
                                title=None if final_tags.get("title") in (None, "", "—") else final_tags.get("title"),
                                performer=None if final_tags.get("artist") in (None, "", "—") else final_tags.get("artist"),
                                duration=int(item.get("duration") or 0) or None,
                                thumbnail=thumb_upload,
                                caption=caption,
                                parse_mode=ParseMode.HTML if caption else None,
                            )
                        break
                    except RetryAfter as flood:
                        await asyncio.sleep(max(1, int(getattr(flood, "retry_after", 1))) + 1)
                sent_audio = getattr(sent, "audio", None) or getattr(sent, "document", None)
                if sent_audio:
                    channel_repo.upsert_track(DATA_DIR, user_id, "dest", sent.chat_id, sent.message_id,
                        file_id=sent_audio.file_id, file_unique_id=getattr(sent_audio, "file_unique_id", ""),
                        file_name=output_name,
                        title=final_tags.get("title") or label, performer=final_tags.get("artist") or "",
                        duration=int(item.get("duration") or 0), file_size=getattr(sent_audio, "file_size", 0) or 0,
                        mime_type="audio/mpeg", status="sent")
                item["status"] = "confirmed"
                item["processed_at"] = time.time()
                outcomes["success"].append(label)
                tmp_path.unlink(missing_ok=True)
            except RetryAfter as exc:
                wait = max(1, int(getattr(exc, "retry_after", 1))) + 1
                await asyncio.sleep(wait)
                # Retry once through the same item on next run, do not mark as successful.
                item["status"] = "pending"
                outcomes["failed"].append((label, f"محدودیت ارسال تلگرام؛ {wait} ثانیه انتظار"))
            except Exception as exc:
                item["status"] = "failed"
                outcomes["failed"].append((label, str(exc)[:220] or type(exc).__name__)
                )
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
            try:
                channel_repo.save_queue_state(DATA_DIR, user_id, {"queue": queue, "cursor": index,
                    "mode": "auto", "outcomes": outcomes, "force_rearchive": force_rearchive, "updated_at": time.time()})
            except Exception as persist_exc:
                print("auto archive state persistence error:", repr(persist_exc))
            done = len(outcomes["success"]) + len(outcomes["duplicate"]) + len(outcomes["failed"])
            try:
                await bot.edit_message_text(chat_id=chat_id, message_id=status_message_id,
                    text=f"⚡ آرشیو خودکار در حال اجراست\nپیشرفت: {index+1}/{len(queue)}\nموفق: {len(outcomes['success'])} | تکراری: {len(outcomes['duplicate'])} | ناموفق: {len(outcomes['failed'])}\n\nآخرین آهنگ: {label}",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("⏸ توقف", callback_data="arch:auto_pause"),
                         InlineKeyboardButton("⏭ رد آهنگ", callback_data="arch:auto_skip")],
                        [InlineKeyboardButton("❌ لغو عملیات", callback_data="arch:auto_cancel")],
                    ]))
            except Exception:
                pass
        remaining_count = sum(1 for x in queue if x.get("status") in ("pending", "in_progress"))
        summary = [f"⚡ گزارش آرشیو خودکار",
            f"وضعیت: {'لغوشده' if archive.get('auto_cancel') else 'پایان‌یافته'}",
            f"کل فهرست: {len(queue)}",
            f"باقی‌مانده: {remaining_count}",
            f"موفق: {len(outcomes['success'])}",
            f"تکراری: {len(outcomes['duplicate'])}",
            f"ناموفق/ردشده: {len(outcomes['failed'])}"]
        if outcomes["duplicate"]:
            summary += ["", "موارد تکراری:"]
            summary += [f"• {name} — {reason}" for name, reason in outcomes["duplicate"]]
        if outcomes["failed"]:
            summary += ["", "موارد ناموفق:"]
            summary += [f"• {name} — {reason}" for name, reason in outcomes["failed"]]
        summary += ["", "آهنگ‌های موفق:"]
        summary += [f"• {name}" for name in outcomes["success"][:80]]
        final_text = "\n".join(summary)
        archive["auto_running"] = False
        archive["auto_report"] = final_text
        dashboard_text = final_text
        if len(final_text) > 3500:
            report_buf = BytesIO(final_text.encode("utf-8"))
            report_buf.name = "auto_archive_report.txt"
            await bot.send_document(chat_id=chat_id, document=report_buf,
                filename="auto_archive_report.txt", caption="📄 گزارش کامل آرشیو خودکار؛ شامل نام همه آهنگ‌ها و دلیل خطاها.")
            dashboard_text = (
                f"⚡ آرشیو خودکار {'لغو شد' if archive.get('auto_cancel') else 'پایان یافت'}\n"
                f"کل: {len(queue)} | باقی‌مانده: {remaining_count}\n"
                f"موفق: {len(outcomes['success'])} | تکراری: {len(outcomes['duplicate'])} | ناموفق: {len(outcomes['failed'])}\n\n"
                "گزارش کامل به‌صورت فایل متنی ارسال شد."
            )
        await bot.edit_message_text(chat_id=chat_id, message_id=status_message_id,
            text=dashboard_text, reply_markup=archive_keyboard())
    finally:
        archive["auto_running"] = False
        shutil.rmtree(temp_root, ignore_errors=True)


async def launch_auto_archive(context, user_id, chat_id, source_message):
    archive = context.user_data.get("archive") or {}
    queue = archive.get("queue") or []
    pending = [x for x in queue if x.get("status") == "pending"]
    if not pending:
        await source_message.reply_text("در این بازه آهنگ در انتظاری برای پردازش وجود ندارد.")
        return
    if not archive.pop("auto_resuming", False):
        force_rearchive = bool(archive.get("force_rearchive"))
        channel_repo.save_queue_state(DATA_DIR, user_id, {
            "queue": queue, "cursor": 0, "mode": "auto",
            "outcomes": {"success": [], "duplicate": [], "failed": []},
            "force_rearchive": force_rearchive,
            "updated_at": time.time(),
        })
    status_text = f"⚡ پردازش خودکار شروع شد.\nتعداد آهنگ‌های باقی‌مانده: {len(pending)}"
    status_kb = InlineKeyboardMarkup([[InlineKeyboardButton("⏸ توقف", callback_data="arch:auto_pause"),
                                       InlineKeyboardButton("⏭ رد آهنگ", callback_data="arch:auto_skip")],
                                      [InlineKeyboardButton("❌ لغو عملیات", callback_data="arch:auto_cancel")]])
    prompt_id = context.user_data.pop("archive_start_prompt_id", None)
    if prompt_id:
        await context.bot.edit_message_text(chat_id=chat_id, message_id=prompt_id,
            text=status_text, reply_markup=status_kb)
        status_message_id = prompt_id
    elif getattr(getattr(source_message, "from_user", None), "is_bot", False):
        await source_message.edit_text(status_text, reply_markup=status_kb)
        status_message_id = source_message.message_id
    else:
        sent = await source_message.reply_text(status_text, reply_markup=status_kb)
        status_message_id = sent.message_id
    task = asyncio.create_task(auto_archive_worker(context, user_id, chat_id, status_message_id))
    context.user_data["auto_archive_task"] = task


def build_archive_manifest_bytes(archive: dict) -> bytes:
    """Produce archive-v1 text+JSON payload compatible with ورودی بررسی منابع."""
    queue = archive.get("queue") or []
    stats = archive.get("scan_stats") or {}
    lines = [
        "ARCHIVE-MANIFEST v1",
        f"تعداد آهنگ‌های نهایی: {len(queue)}",
        f"حذف‌شده قطعی: {stats.get('removed_definite', 0)}",
        f"نیازمند بررسی: {sum(1 for x in queue if x.get('review'))}",
        f"از Source A: {stats.get('kept_a', 0)}",
        f"جدید از Source B: {stats.get('kept_b', 0)}",
        "",
        "فهرست آهنگ‌ها:",
    ]
    for x in queue:
        mark = "❗ " if x.get("review") else ""
        artist = x.get("artist") or "هنرمند نامشخص"
        name = x.get("title") or Path(str(x.get("name") or "بدون نام")).stem
        score = x.get("fingerprint_score")
        score_s = f" [{score}%]" if score else ""
        lines.append(f"{int(x.get('number') or 0):03d}. {mark}{name} - {artist}{score_s}")
        if x.get("review") and x.get("review_matches"):
            for h in x["review_matches"]:
                crit = ", ".join(h.get("criteria") or []) or "—"
                lines.append(f"    ↳ مشابه: {h.get('title') or '—'} | {crit}")
        if x.get("review_note"):
            lines.append(f"    ↳ {x['review_note']}")
    manifest = {
        "format": "archive-v1",
        "tracks": [{
            k: x.get(k) for k in (
                "number", "name", "title", "artist", "duration", "size",
                "file_id", "file_unique_id", "review", "possible_match",
                "review_matches", "review_criteria", "source",
                "fingerprint_score", "duplicate_level", "review_note",
            )
        } for x in queue],
        "stats": stats,
    }
    lines += ["", "---DATA---", json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))]
    return ("\n".join(lines) + "\n").encode("utf-8")


async def audio_scanner_worker(context, user_id, chat_id, progress_message_id):
    """Scan Source A/B, auto-remove definite dups (A wins), build final archive queue + manifest."""
    bot = context.application.bot
    try:
        archive = context.user_data.get("archive") or {}
        sources = archive.get("sources") or {}
        n_a = len(sources.get("source_a") or [])
        n_b = len(sources.get("source_b") or [])
        if n_a + n_b == 0:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=progress_message_id,
                text="آرشیوی برای اسکن نیست. ابتدا Source A و B را از «دریافت Source A/B» وارد کن.",
                reply_markup=audio_scanner_keyboard(),
            )
            return

        # Register in store for cache continuity (best-effort)
        try:
            scanner_sync_current_archive(context, user_id, chat_id)
        except Exception as exc:
            print("scanner_sync warning:", repr(exc))

        method = "chromaprint" if fpcalc_available() else "content-hash/soft-fp"
        await bot.edit_message_text(
            chat_id=chat_id, message_id=progress_message_id,
            text=(
                f"🎧 Audio Scanner\n\n"
                f"Source A: {n_a} | Source B: {n_b}\n"
                f"روش: {method}\n"
                f"اولویت: Source A بر B\n\nشروع تحلیل…"
            ),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏹ لغو", callback_data="ascan:cancel")]]),
        )

        async def progress_cb(msg: str):
            if context.user_data.get("audio_scan_cancel"):
                raise asyncio.CancelledError()
            try:
                await bot.edit_message_text(
                    chat_id=chat_id, message_id=progress_message_id,
                    text=f"🎧 Audio Scanner\n\n{msg}",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏹ لغو", callback_data="ascan:cancel")]]),
                )
            except Exception:
                pass

        try:
            stats = await resolve_archive_with_priority(context, progress_cb=progress_cb, threshold=load_scanner_threshold(user_id))
        except asyncio.CancelledError:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=progress_message_id,
                text="⏹ اسکن لغو شد. می‌توانی دوباره شروع کنی.",
                reply_markup=audio_scanner_keyboard(),
            )
            return

        # Persist last report
        context.user_data["scanner_last_report"] = stats
        archive = context.user_data.get("archive") or {}
        archive["scan_stats"] = stats

        report = (
            "📊 گزارش Audio Scanner\n\n"
            f"• کل دریافتی: {stats['total_received']} (A={stats['from_a']} + B={stats['from_b']})\n"
            f"• Duplicate قطعی حذف‌شده: {stats['removed_definite']}\n"
            f"  ↳ داخل A: {stats['removed_within_a']} | B در برابر A: {stats['removed_b_vs_a']} | داخل B: {stats['removed_within_b']}\n"
            f"• باقی‌مانده از Source A: {stats['kept_a']}\n"
            f"• جدید از Source B: {stats['kept_b']}\n"
            f"• نهایی در آرشیو: {stats['final_count']}\n"
            f"• نیازمند بررسی: {stats['review_count']}\n"
            f"• خطا / غیرقابل تحلیل: {stats['errors']}\n\n"
            "Duplicateهای قطعی از صف نهایی حذف شدند (اولویت با Source A).\n"
            "فایل خروجی با «📄 دریافت خروجی فهرست» برای ورودی بررسی منابع آماده است."
        )
        await bot.edit_message_text(
            chat_id=chat_id, message_id=progress_message_id,
            text=report,
            reply_markup=audio_scanner_keyboard(),
        )
    except Exception as exc:
        print("Audio scanner worker error:", repr(exc))
        try:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=progress_message_id,
                text=f"❌ اسکن متوقف شد: {type(exc).__name__}: {str(exc)[:300]}",
                reply_markup=audio_scanner_keyboard(),
            )
        except Exception:
            pass
    finally:
        context.user_data.pop("audio_scan_task", None)
        context.user_data.pop("audio_scan_cancel", None)



async def audio_scanner_show_group(query, context, group_id):
    user_id = query.from_user.id
    store = get_audio_scanner_store()
    groups = store.groups(user_id)
    row = next((g for g in groups if int(g["id"]) == int(group_id)), None)
    if not row:
        await query.message.reply_text("این گروه پیدا نشد؛ احتمالاً نتیجه اسکن جدیدی ثبت شده است.")
        return
    data = row["data"]
    lines = [f"🎧 گروه مشابه شماره {row['group_no']}", f"کمترین شباهت ثبت‌شده در گروه: {row['score']:.2f}%", ""]
    buttons = []
    for track in data.get("tracks", []):
        tid = int(track["id"])
        lines.append(f"🎵 {track.get('name') or 'بدون نام'}")
        size_bytes = int(track.get("size") or 0)
        duration_seconds = float(track.get("duration") or 0)
        bitrate_kbps = round(size_bytes * 8 / duration_seconds / 1000) if duration_seconds > 0 and size_bytes > 0 else 0
        bitrate_text = f" | بیت‌ریت تقریبی: {bitrate_kbps} kbps" if bitrate_kbps else ""
        lines.append(f"منبع: {track.get('source') or '?'} | حجم: {size_bytes/1024/1024:.2f} MB{bitrate_text}")
        pair_scores = []
        for other in data.get("tracks", []):
            oid = int(other["id"])
            if oid == tid: continue
            key = f"{min(tid,oid)}-{max(tid,oid)}"
            if key in data.get("pair_scores", {}):
                pair_scores.append(f"با {other.get('name') or oid}: {data['pair_scores'][key]:.2f}%")
        if pair_scores:
            lines.extend("  ↳ " + x for x in pair_scores)
        buttons.append([InlineKeyboardButton(f"✅ نگه‌داشتن این نسخه", callback_data=f"ascan:keep:{row['id']}:{tid}")])
        lines.append("")
    if row["status"] == "pending":
        lines.append("یک نسخه را برای نگهداری انتخاب کن؛ بقیه فقط به قرنطینه منطقی Scanner منتقل می‌شوند.")
    else:
        lines.append("برای این گروه قبلاً انتخاب ثبت شده است.")
        buttons = []
    buttons.append([InlineKeyboardButton("🔙 گروه‌ها", callback_data="ascan:groups")])
    await query.message.reply_text("\n".join(lines)[:3900], reply_markup=InlineKeyboardMarkup(buttons))


def archive_source_keyboard(source):
    label = "A" if source == "source_a" else "B"
    return InlineKeyboardMarkup([[InlineKeyboardButton(f"پایان منبع {label}", callback_data=f"arch:finish_{label.lower()}")]])

def archive_track_keyboard(item: Optional[dict] = None):
    """Keyboard shown while a queue track is active.

    Includes repository fetch button when a repo match is available or possible.
    """
    rows = [
        [InlineKeyboardButton("🎧 دریافت آهنگ برای ادیت", callback_data="repo:fetch_current")],
    ]
    title = ""
    if item:
        title = (item.get("title") or Path(item.get("name") or "").stem or "")[:55]
    if title:
        rows.append([
            InlineKeyboardButton(
                text=f"📋 {title}" if title else "📋 کپی عنوان آهنگ",
                copy_text=CopyTextButton(text=title or ""),
            )
        ])
    rows.extend([
        [InlineKeyboardButton("✅ این آهنگ تموم شد", callback_data="arch:finish_current")],
        [InlineKeyboardButton("⏭ آهنگ بعدی", callback_data="arch:next")],
        [InlineKeyboardButton("⏮ آهنگ قبلی", callback_data="arch:previous")],
        [InlineKeyboardButton("⏩ رد کردن این آهنگ بدون ارسال فایل", callback_data="arch:skip_current")],
    ])
    return InlineKeyboardMarkup(rows)


def archive_track_prompt_text(idx: int, queue: list, item: dict) -> str:
    title = (item.get("title") or Path(item.get("name") or "بدون نام").stem).strip()
    artist = (item.get("artist") or "هنرمند نامشخص").strip()
    warning = format_review_warning(item, queue) if "format_review_warning" in globals() else ""
    progress = ((idx + 1) / len(queue) * 100) if queue else 0
    conf = (item.get("repo_ref") or {}).get("confidence") or item.get("match_confidence") or ""
    repo_line = ""
    if conf in ("exact", "high"):
        repo_line = "\n✅ تطبیق با مخزن کانال پیدا شد — از دکمه دریافت استفاده کن."
    elif conf == "ambiguous":
        repo_line = "\n⚠️ چند نتیجه مشابه در مخزن؛ انتخاب خودکار انجام نشد."
    elif conf == "none":
        repo_line = "\nℹ️ در مخزن پیدا نشد؛ در صورت نیاز فایل را دستی فوروارد کن."
    return (
        f"🎵 ترک {idx+1:03d} از {len(queue)}  |  پیشرفت: {progress:.1f}%\n"
        f"عنوان: {title}\nهنرمند: {artist}{warning}{repo_line}\n\n"
        "با دکمه «🎧 دریافت آهنگ برای ادیت» فایل را از مخزن بگیر، "
        "یا فایل را دستی فوروارد کن."
    )


def archive_report_text(queue):
    total = len(queue)
    confirmed = sum(1 for x in queue if x.get("status") == "confirmed")
    skipped = sum(1 for x in queue if x.get("status") == "skipped")
    failed = sum(1 for x in queue if x.get("status") == "failed")
    pending = sum(1 for x in queue if x.get("status") in (None, "pending", "in_progress"))
    review = sum(1 for x in queue if x.get("review"))
    percent = (confirmed / total * 100) if total else 0
    return (
        "📊 گزارش آرشیو\n\n"
        f"🎵 تعداد کل آهنگ‌ها: {total}\n"
        f"✅ ویرایش‌شده و تأییدشده: {confirmed}\n"
        f"⏭ ردشده: {skipped}\n"
        f"❌ ناموفق: {failed}\n"
        f"❗ نیازمند بررسی: {review}\n"
        f"▫️ باقی‌مانده: {pending}\n\n"
        f"📈 درصد تأیید نهایی: {percent:.1f}%"
    )


def track_display_name(item) -> str:
    """Human-readable track name for reports (title, else file stem)."""
    title = (item.get("title") or "").strip()
    if title and title != "—":
        return title
    name = item.get("name") or item.get("file_name") or item.get("original_name") or ""
    stem = Path(str(name)).stem if name else ""
    return stem or "بدون نام"


def format_review_warning(item, queue=None) -> str:
    """Detailed Needs Review warning with matched tracks and exact criteria."""
    if not item.get("review"):
        return ""
    matches = list(item.get("review_matches") or [])
    # Legacy / incomplete: only possible_match index
    if not matches and item.get("possible_match") and queue:
        try:
            pm = int(item["possible_match"]) - 1
            if 0 <= pm < len(queue):
                other = queue[pm]
                matches = [{
                    "number": other.get("number") or (pm + 1),
                    "title": track_display_name(other),
                    "criteria": list(item.get("review_criteria") or []),
                    "_queue_index": pm,
                }]
        except (TypeError, ValueError):
            pass
    # Enrich each match: recompute real criteria from queue pair when missing
    if queue:
        enriched = []
        for m in matches:
            crit = list(m.get("criteria") or [])
            other = None
            idx = m.get("_queue_index")
            if idx is None and m.get("number") is not None:
                try:
                    num = int(m["number"])
                    for i, q in enumerate(queue):
                        if int(q.get("number") or (i + 1)) == num:
                            idx = i
                            break
                except (TypeError, ValueError):
                    idx = None
            if idx is None and item.get("possible_match") and len(matches) == 1:
                try:
                    idx = int(item["possible_match"]) - 1
                except (TypeError, ValueError):
                    idx = None
            if isinstance(idx, int) and 0 <= idx < len(queue):
                other = queue[idx]
            if other is not None:
                # Always prefer live comparison result so criteria are never guessed
                _level, labels = classify_detail(other, item)
                if labels:
                    crit = list(labels)
                if not m.get("title"):
                    m = dict(m, title=track_display_name(other))
            enriched.append({
                "number": m.get("number"),
                "title": m.get("title") or (track_display_name(other) if other else "—"),
                "criteria": crit,
            })
        matches = enriched
    current = track_display_name(item)
    if not matches:
        return (
            "\n\n⚠️ این آهنگ نیازمند بررسی است.\n"
            f"🎵 آهنگ فعلی: {current}\n"
            "جزئیات تطبیق در دسترس نیست؛ شباهت را دستی بررسی کن."
        )
    parts = [
        "",
        "⚠️ این آهنگ نیازمند بررسی است.",
        f"🎵 آهنگ فعلی: {current}",
    ]
    for m in matches:
        parts.append("")
        title = m.get("title") or "—"
        if m.get("number"):
            parts.append(f"🔍 آهنگ مشابه: {title} (شماره {m['number']})")
        else:
            parts.append(f"🔍 آهنگ مشابه: {title}")
        crit = m.get("criteria") or []
        if crit:
            parts.append("📌 دلیل تشابه:")
            for c in crit:
                parts.append(f"• {c}")
        else:
            parts.append("📌 دلیل تشابه: جزئیات معیار در دسترس نیست.")
    return "\n" + "\n".join(parts)


async def archive_start(update, context):
    context.user_data["archive"] = {"phase": "menu", "sources": {"source_a": [], "source_b": []}, "queue": [], "cursor": 0}
    context.user_data["album_mode"] = False
    context.user_data["waiting"] = None
    await update.message.reply_text("📚 آرشیو موسیقی\n\nیکی از گزینه‌های زیر را انتخاب کن:\n• دریافت Source A/B\n• Audio Scanner\n• ورودی بررسی منابع", reply_markup=archive_keyboard())

def archive_norm(name):
    import unicodedata
    value = unicodedata.normalize("NFKC", Path(name).stem).casefold()
    value = value.replace("ي", "ی").replace("ك", "ک")
    value = re.sub(r"[^\w\s]", " ", value)
    return " ".join(value.split())

async def archive_show_list(query, context):
    a = context.user_data.get("archive") or {}
    queue = a.get("queue", [])
    confirmed = sum(1 for x in queue if x.get("status") == "confirmed")
    skipped = sum(1 for x in queue if x.get("status") == "skipped")
    pending = sum(1 for x in queue if x.get("status") in (None, "pending", "in_progress"))
    lines = [f"📚 صف آرشیو: {len(queue)} ترک", f"تأییدشده: {confirmed} | ردشده: {skipped} | باقی‌مانده: {pending}", ""]
    for i, item in enumerate(queue[:40], 1):
        mark = "✅" if item.get("status")=="confirmed" else ("⏭" if item.get("status")=="skipped" else "▫️")
        dup = " ⚠️ مشابه" if item.get("duplicate") else ""
        lines.append(f"{mark} {i:03d}. {item['name']}{dup}")
    if len(queue) > 40: lines.append(f"… و {len(queue)-40} ترک دیگر")
    rows = []
    if queue:
        rows.append([InlineKeyboardButton("✏️ باز کردن ترک بعدی", callback_data="arch:open_next")])
        rows.append([InlineKeyboardButton("📊 گزارش آرشیو", callback_data="arch:report")])
    rows.append([InlineKeyboardButton("🔙 منوی آرشیو", callback_data="arch:menu")])
    await safe_edit_message_text(query.message, "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))

# ==================== گزارش خطاهای دریافت فایل ====================
def explain_media_error(exc, stage):
    """Return a safe, user-friendly reason without exposing raw server details."""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if stage == "download":
        if any(x in name or x in msg for x in ("timedout", "network", "connection", "timeout", "temporarily", "server")):
            return "خطای ارتباط با تلگرام یا سرور هنگام دانلود؛ ممکن است اتصال قطع شده یا سرور موقتاً پاسخ نداده باشد."
        if any(x in name or x in msg for x in ("badrequest", "file_id", "file is too big", "not found")):
            return "تلگرام نتوانست فایل را با شناسه ارسالی تحویل دهد؛ ممکن است فایل در دسترس نباشد یا لینک دانلود معتبر نباشد."
        return "دانلود از تلگرام کامل نشد؛ احتمال خطای موقت شبکه یا سرور وجود دارد."
    if any(x in msg for x in ("not a mp3", "invalid frame", "header missing", "no mpeg", "file format", "unsupported")) or "mutagenerror" in name:
        return "فایل MP3 معتبر نیست، خراب است یا ساختار صوتی آن قابل‌خواندن نیست."
    if "permission" in name or "permission" in msg or "no space" in msg:
        return "خطای ذخیره‌سازی روی سرور ربات (مجوز دسترسی یا فضای ذخیره‌سازی)."
    return "فایل دانلود شد، اما هنگام بازکردن یا خواندن اطلاعات صوتی خطا رخ داد؛ ممکن است فایل خراب یا کدگذاری آن ناسازگار باشد."


def failed_media_message(label, exc, stage):
    return (f"❌ دریافت/خواندن فایل ناموفق بود.\n"
            f"🎵 فایل: {label}\n"
            f"🔎 علت احتمالی: {explain_media_error(exc, stage)}")

# ==================== داشبورد پیشرفت گروهی v4.6 ====================
PROGRESS_UPDATE_INTERVAL = 3.0
PROGRESS_IDLE_TIMEOUT = 6.0

async def _progress_idle_finish(context, operation, state):
    """Mark intake as quiet after six seconds without a newly received file."""
    try:
        await asyncio.sleep(PROGRESS_IDLE_TIMEOUT)
        current = context.user_data.get("progress_dashboard")
        if current is not state or current.get("operation") != operation:
            return
        current["idle_task"] = None
        class _MessageRef:
            chat_id = current["chat_id"]
        await update_progress_dashboard(_MessageRef(), context, operation, final=True)
    except asyncio.CancelledError:
        return
    except Exception as exc:
        print("Progress idle-finish error:", repr(exc))

async def update_progress_dashboard(message, context, operation, *, outcome=None, track_name=None, final=False, remove=False):
    """Maintain one progress message per intake session; never emit one message per file."""
    state = context.user_data.get("progress_dashboard")
    now = time.monotonic()
    if not state or state.get("operation") != operation:
        state = {"operation": operation, "message_id": None, "chat_id": message.chat_id,
                 "last_update": 0.0, "received": 0, "success": 0, "skipped": 0,
                 "failed": 0, "current": "—", "idle_task": None}
        context.user_data["progress_dashboard"] = state
    if outcome:
        state["received"] += 1
        if outcome == "success": state["success"] += 1
        elif outcome == "skipped": state["skipped"] += 1
        elif outcome == "failed": state["failed"] += 1
    if track_name:
        state["current"] = str(track_name)[:100]
    if remove:
        if state.get("message_id"):
            try:
                await context.bot.delete_message(chat_id=state["chat_id"], message_id=state["message_id"])
            except Exception:
                pass
        context.user_data.pop("progress_dashboard", None)
        return
    # Do not fabricate a percentage: during open-ended uploads Telegram gives no total count.
    title = {
        "album": "📥 دریافت آهنگ‌های آلبوم",
        "summary": "📊 دریافت آهنگ‌ها برای خلاصه",
        "archive_a": "📥 دریافت منبع A",
        "archive_b": "📥 دریافت منبع B",
        "self_scan": "📥 دریافت آهنگ‌های آرشیو (Self-Scan)",
    }.get(operation, "⚙️ پردازش فایل‌ها")
    lines = [title, "", f"📦 فایل‌های ثبت‌شده: {state['received']}",
             f"✅ موفق: {state['success']}   |   ⏭ دانلودنشده: {state['skipped']}   |   ❌ خطا: {state['failed']}",
             f"🎵 آخرین فایل: {escape_html(state['current'])}"]
    if final:
        lines.insert(1, "<b>عملیات پایان یافت</b>")
    text = "\n".join(lines)
    keyboard = None
    if operation == "album":
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Finish Uploading", callback_data="album:finish")]])
    elif operation == "summary":
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("✅ پایان و ساخت خلاصه", callback_data="summary:finish")]])
    elif operation in {"archive_a", "archive_b"}:
        is_a = operation == "archive_a"
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("پایان منبع A" if is_a else "پایان منبع B", callback_data="arch:finish_a" if is_a else "arch:finish_b")]])
    elif operation == "self_scan":
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔍 شروع اسکن آرشیو", callback_data="sscan:run")],
            [InlineKeyboardButton("✅ پایان دریافت", callback_data="sscan:intake_done")],
        ])
    if not state.get("message_id"):
        sent = await context.bot.send_message(chat_id=message.chat_id, text=text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        state["message_id"] = sent.message_id
        state["last_update"] = now
    elif final or now - state.get("last_update", 0) >= PROGRESS_UPDATE_INTERVAL:
        try:
            await context.bot.edit_message_text(chat_id=state["chat_id"], message_id=state["message_id"], text=text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except BadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
        state["last_update"] = now
    # Every newly processed file restarts the six-second quiet-period timer.
    # The timer only finalizes the dashboard display; it does not close the mode.
    if outcome and not final:
        old_task = state.get("idle_task")
        if old_task and not old_task.done():
            old_task.cancel()
        state["idle_task"] = asyncio.create_task(
            _progress_idle_finish(context, operation, state)
        )

async def finish_progress_dashboard(context, operation, *, keep=True):
    state = context.user_data.get("progress_dashboard")
    if not state or state.get("operation") != operation:
        return
    idle_task = state.get("idle_task")
    if idle_task and not idle_task.done():
        idle_task.cancel()
    if keep:
        class _MessageRef:
            chat_id = state["chat_id"]
        await update_progress_dashboard(_MessageRef(), context, operation, final=True)
    else:
        try:
            await context.bot.delete_message(chat_id=state["chat_id"], message_id=state["message_id"])
        except Exception:
            pass
    context.user_data.pop("progress_dashboard", None)

# ==================== دریافت فایل و متن ====================
async def receive_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if message is None:
        return
    if context.user_data.get("waiting") == "full_archive_counter_template":
        await message.reply_text("برای ثبت شمارنده، پیام متنی اطلاعات آرشیو را فوروارد یا کپی و ارسال کن.")
        return
    if context.user_data.get("waiting") == "album_cover":
        await message.reply_text("ابتدا عکس کاور آلبوم را بفرست؛ بعد می‌توانی آهنگ‌ها را ارسال کنی.")
        return
    if context.user_data.get("waiting") == "poster_photo":
        doc = getattr(message, "document", None)
        if doc and (getattr(doc, "mime_type", "") or "").startswith("image/"):
            await receive_picture(update, context)
            return
    # Prefer Telegram Audio (Music), then Document. Never crash on missing media.
    document, media_source, resolved_name = resolve_incoming_audio(message)

    # Full bot backup restore intake (owner only)
    if context.user_data.get("waiting") == "admin_full_restore_file":
        user = update.effective_user
        if not is_owner(user.id if user else None):
            context.user_data["waiting"] = None
            await message.reply_text("🔒 فقط مالک ربات.")
            return
        if not message.document or not (message.document.file_name or "").lower().endswith(".zip"):
            await message.reply_text("لطفاً فایل بکاپ را با پسوند .zip به‌صورت Document بفرست.")
            return
        if int(getattr(message.document, "file_size", 0) or 0) > 50 * 1024 * 1024:
            await message.reply_text("حجم فایل بکاپ بیش از حد مجاز است.")
            return
        try:
            tg_file = await context.bot.get_file(message.document.file_id)
            raw = bytes(await download_as_bytearray_retry(tg_file))
            ok, reason, manifest = backup_store.validate_backup_bytes(raw)
            if not ok:
                await message.reply_text(f"❌ بکاپ نامعتبر: {reason}\nاطلاعات فعلی تغییر نکرد.")
                return
            context.user_data["admin_restore_pending"] = {"raw": raw, "manifest": manifest}
            context.user_data["waiting"] = None
            await message.reply_text(
                f"📥 بکاپ معتبر است.\nفایل‌ها: {manifest.get('file_count')}\nتاریخ: {manifest.get('created_iso')}\n\n"
                "با تأیید، داده‌های فعلی با محتوای بکاپ جایگزین می‌شوند.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ تأیید و بازیابی", callback_data="admin:backup:restore_confirm")],
                    [InlineKeyboardButton("❌ لغو", callback_data="admin:backup:restore_cancel")],
                ]),
            )
            try:
                await message.delete()
            except TelegramError:
                pass
        except Exception as exc:
            print("full restore intake error:", repr(exc))
            await message.reply_text(f"❌ خواندن بکاپ ناموفق بود: {exc}")
        return

    if context.user_data.get("waiting") == "admin_stats_import_file":
        user = update.effective_user
        if not is_owner(user.id if user else None):
            context.user_data["waiting"] = None
            await message.reply_text("🔒 فقط مالک ربات.")
            return
        if not message.document or not (message.document.file_name or "").lower().endswith(".json"):
            await message.reply_text("لطفاً فایل JSON آمار را به‌صورت Document بفرست.")
            return
        try:
            tg_file = await context.bot.get_file(message.document.file_id)
            raw = bytes(await download_as_bytearray_retry(tg_file))
            payload = json.loads(raw.decode("utf-8-sig"))
            get_stats_store().import_dict(payload, merge=False)
            context.user_data["waiting"] = None
            record_stat(ops_success=1)
            log_admin_activity("STATS_IMPORT")
            await message.reply_text("✅ آمار با موفقیت جایگزین شد.", reply_markup=admin_backup_keyboard())
            try:
                await message.delete()
            except TelegramError:
                pass
        except Exception as exc:
            record_stat(ops_failed=1)
            await message.reply_text(f"❌ Import آمار ناموفق: {exc}")
        return

    # Archive Roulette JSON restore intake (independent from MP3 editing).
    if context.user_data.get("waiting") == "archive_roulette_restore_file":
        if not message.document or not (message.document.file_name or "").lower().endswith(".json"):
            await message.reply_text("لطفاً فایل بکاپ را با پسوند .json و به‌صورت Document بفرست.")
            return
        if int(getattr(message.document, "file_size", 0) or 0) > 1024 * 1024:
            await message.reply_text("حجم فایل بکاپ بیشتر از حد مجاز ۱ مگابایت است.")
            return
        try:
            tg_file = await context.bot.get_file(message.document.file_id)
            raw = await download_as_bytearray_retry(tg_file)
            payload = json.loads(bytes(raw).decode("utf-8-sig"))
            if not isinstance(payload, dict) or payload.get("backup_type") != "archive_roulette":
                raise archive_roulette.RouletteError("این فایل بکاپ گردونهٔ آرتیست‌ها نیست.")
            if payload.get("schema_version") != archive_roulette.SCHEMA_VERSION:
                raise archive_roulette.RouletteError("نسخهٔ ساختار فایل بکاپ پشتیبانی نمی‌شود.")
            pending = get_roulette_store().validate(payload.get("data"))
            context.user_data["archive_roulette_restore_pending"] = payload
            context.user_data["waiting"] = None
            count = len(pending["artists"])
            active = sum(a["status"] == "active" for a in pending["artists"])
            await roulette_edit_saved_prompt(
                context, context.user_data,
                f"📥 بکاپ معتبر است.\n\nآرتیست‌ها: {count}\nفعال: {active}\n"
                f"تاریخچهٔ انتخاب: {len(pending['history'])}\nنسخهٔ بکاپ: {payload.get('app_version','نامشخص')}\n\n"
                "با تأیید، اطلاعات فعلی گردونه جایگزین می‌شوند.",
                InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ تأیید و بازیابی", callback_data="arou:restore_confirm")],
                    [InlineKeyboardButton("❌ لغو", callback_data="arou:restore_cancel")],
                ])
            )
            try:
                await message.delete()
            except TelegramError:
                pass
        except (json.JSONDecodeError, UnicodeDecodeError):
            await message.reply_text("❌ فایل JSON خراب یا نامعتبر است؛ اطلاعات فعلی تغییر نکرد.")
        except archive_roulette.RouletteError as exc:
            await message.reply_text(f"❌ فایل رد شد: {exc}\nاطلاعات فعلی تغییر نکرد.")
        except Exception as exc:
            print("Archive Roulette restore file error:", repr(exc))
            await message.reply_text("❌ خواندن فایل ناموفق بود؛ اطلاعات فعلی تغییر نکرد.")
        return

    # Default Tags import (owner only)
    if context.user_data.get("waiting") == "defaults_import_file":
        user = update.effective_user
        if not is_owner(user.id if user else None):
            context.user_data["waiting"] = None
            await message.reply_text("🔒 فقط مالک ربات می‌تواند Import کند.")
            return
        if not message.document:
            await message.reply_text("لطفاً فایل JSON را به صورت Document بفرست (نه به‌صورت متن).")
            return
        fname = (message.document.file_name or "").lower()
        if not fname.endswith(".json"):
            await message.reply_text("فایل باید با پسوند .json باشد (مثلاً default_tags.json).")
            return
        try:
            tg_file = await context.bot.get_file(message.document.file_id)
            raw = await download_as_bytearray_retry(tg_file)
            text = bytes(raw).decode("utf-8-sig")
            data = json.loads(text)
            single, album = parse_defaults_import_payload(data)
        except json.JSONDecodeError:
            await message.reply_text("❌ فایل JSON معتبر نیست (خراب یا ناقص). تنظیمات فعلی تغییر نکرد.")
            return
        except ValueError as exc:
            await message.reply_text(f"❌ فایل رد شد:\n{exc}\n\nتنظیمات فعلی تغییر نکرد.")
            return
        except Exception as exc:
            await message.reply_text(f"❌ خواندن فایل ناموفق بود:\n{exc}")
            return
        context.user_data["defaults_import_pending"] = {"single": single, "album": album}
        context.user_data["waiting"] = None
        summary = defaults_import_summary(single, album)
        await message.reply_text(
            "📥 خلاصه تنظیمات برای Import:\n\n" + summary + "\n\nآیا اعمال شود؟",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ تأیید و اعمال", callback_data="tag:import_confirm")],
                [InlineKeyboardButton("❌ لغو", callback_data="tag:import_cancel")],
            ]),
        )
        return

    # Summary mode: inspect forwarded MP3 metadata without entering the editor.
    if context.user_data.get("waiting") == "summary_tracks":
        if not document:
            return
        file_name = resolved_name or getattr(document, "file_name", None) or "forwarded_track.mp3"
        if media_source == "audio":
            file_name = ensure_mp3_filename(file_name, getattr(document, "title", None))
        elif not (file_name or "").lower().endswith(".mp3"):
            await message.reply_text("برای خلاصه‌سازی، فایل MP3 بفرست.")
            return
        else:
            file_name = ensure_mp3_filename(file_name)
        context.user_data.setdefault("summary_session", {"tracks": []})
        if getattr(document, "file_size", 0) and document.file_size > MAX_SIZE:
            context.user_data["summary_session"]["tracks"].append({
                "title": getattr(document, "title", None) or Path(file_name).stem,
                "artist": getattr(document, "performer", None) or "—", "album": "—",
                "downloaded": False, "duration": getattr(document, "duration", None),
            })
            await update_progress_dashboard(message, context, "summary", outcome="skipped", track_name=file_name)
            return
        temp_dir = tempfile.mkdtemp(prefix="music_summary_")
        temp_path = os.path.join(temp_dir, "summary_track.mp3")
        stage = "download"
        try:
            tg_file = await context.bot.get_file(document.file_id)
            await download_to_drive_retry(tg_file, temp_path)
            stage = "read"
            tags = get_tags(temp_path)
            title = tags.get("title", "—")
            artist = tags.get("artist", "—")
            album = tags.get("album", "—")
            context.user_data["summary_session"].setdefault("tracks", []).append({
                "title": title if title != "—" else Path(file_name).stem,
                "artist": artist, "album": album, "downloaded": True,
            })
            await update_progress_dashboard(message, context, "summary", outcome="success", track_name=file_name)
        except Exception as exc:
            print("summary intake error:", repr(exc))
            label = file_name or f"آهنگ شماره {len((context.user_data.get('summary_session') or {}).get('tracks', [])) + 1}"
            await update_progress_dashboard(message, context, "summary", outcome="failed", track_name=label)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)
        return

    # ---------- Album Mode track intake (priority over archive/self-scan) ----------
    # Must run before self_scan intake / archive source buckets so album files are not stolen.
    if (
        context.user_data.get("album_mode")
        and context.user_data.get("album_name")
        and context.user_data.get("waiting") not in ("album_main_artists", "album_name")
    ):
        # Resolve media if missing (should already be resolved)
        if not document:
            await message.reply_text(
                "برای آلبوم باید فایل صوتی یا MP3 بفرستی.",
                reply_markup=album_uploading_keyboard(),
            )
            return
        mime_chk = (getattr(document, "mime_type", None) or "")
        if mime_chk.startswith("image/"):
            return
        name_al = resolved_name or getattr(document, "file_name", None) or "music.mp3"
        # Accept only audio-like payloads for album tracks
        is_audio_msg = message.audio is not None
        fname_l = (name_al or "").lower()
        if not is_audio_msg and not (
            fname_l.endswith(".mp3")
            or is_audio_mime(mime_chk)
        ):
            await message.reply_text(
                "فقط فایل صوتی / MP3 برای ترک‌های آلبوم پذیرفته می‌شود.",
                reply_markup=album_uploading_keyboard(),
            )
            return
        # Deduplicate same Telegram message
        seen = context.user_data.setdefault("album_seen_message_ids", set())
        mid = getattr(message, "message_id", None)
        if mid is not None and mid in seen:
            return
        if mid is not None:
            seen.add(mid)
            # keep set bounded
            if len(seen) > 2000:
                context.user_data["album_seen_message_ids"] = set(list(seen)[-1000:])

        folder = context.user_data.get("album_folder")
        if not folder or not os.path.isdir(folder):
            folder = tempfile.mkdtemp(prefix="album_")
            context.user_data["album_folder"] = folder

        attempt = context.user_data.get("album_receive_attempt", 0) + 1
        context.user_data["album_receive_attempt"] = attempt
        idx = len(context.user_data.get("album_tracks") or []) + 1
        audio_meta = message.audio
        file_size = int(getattr(document, "file_size", 0) or 0)

        if file_size and file_size > MAX_SIZE:
            title = (getattr(audio_meta, "title", None) or "").strip() or Path(name_al).stem
            artist = (getattr(audio_meta, "performer", None) or "").strip() or "—"
            duration = getattr(audio_meta, "duration", None)
            context.user_data.setdefault("album_tracks", []).append({
                "path": None, "original_name": name_al, "index": idx,
                "original_cover": None, "original_duration": duration,
                "summary_title": title, "summary_artist": artist,
                "summary_album": (getattr(audio_meta, "album", None) or "—").strip(),
                "summary_duration": duration, "downloaded": False,
                "file_size": file_size, "file_id": document.file_id,
            })
            # Unified status only — no per-file notification (matches Archive Mode).
            try:
                await update_progress_dashboard(message, context, "album", outcome="skipped", track_name=name_al)
            except Exception as dash_exc:
                print("album progress dashboard error:", repr(dash_exc))
            return

        path = os.path.join(folder, f"track_{attempt:02d}_{idx:03d}.mp3")
        stage = "download"
        try:
            tg_file = await context.bot.get_file(document.file_id)
            await download_to_drive_retry(tg_file, path)
            stage = "read"
            mt_load(path)
            MP3(path)
        except Exception as e:
            print("Album download/read error:", repr(e))
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
            label = name_al or f"فایل ارسالی شماره {attempt}"
            # Unified status only — no per-file error spam (matches Archive Mode).
            try:
                await update_progress_dashboard(message, context, "album", outcome="failed", track_name=label)
            except Exception as dash_exc:
                print("album progress dashboard error:", repr(dash_exc))
            return

        try:
            track_cover = get_cover(path)
        except Exception:
            track_cover = None
        try:
            track_duration = int(MP3(path).info.length)
        except Exception:
            track_duration = getattr(audio_meta, "duration", None)

        context.user_data.setdefault("album_tracks", []).append({
            "path": path,
            "original_name": name_al,
            "index": idx,
            "original_cover": track_cover,
            "original_duration": track_duration,
            "downloaded": True,
            "file_id": document.file_id,
            "media_group_id": getattr(message, "media_group_id", None),
        })
        # Unified status: only edit the single progress dashboard (no per-file messages).
        try:
            await update_progress_dashboard(message, context, "album", outcome="success", track_name=name_al)
        except Exception as dash_exc:
            print("album progress dashboard error:", repr(dash_exc))
        return

    # In archive track mode, also accept a text reply to a previously sent
    # audio/document message. The replied-to media is what gets edited.
    if not document and context.user_data.get("waiting") == "archive_track":
        replied = message.reply_to_message
        if replied:
            document, media_source, resolved_name = resolve_incoming_audio(replied)
            if document:
                media_message = replied
            else:
                media_message = message
        else:
            media_message = message
    else:
        media_message = message

    if not document:
        if context.user_data.get("waiting") == "archive_track" and message.reply_to_message:
            await message.reply_text("پیام ریپلای‌شده فایل صوتی یا MP3 ندارد. روی پیام حاوی فایل آهنگ Reply بزن.")
        return

    mime = (getattr(document, "mime_type", None) or "")
    if mime.startswith("image/"):
        return

    name = resolved_name or getattr(document, "file_name", None) or "music.mp3"
    if context.user_data.get("waiting") == "archive_manifest" and name.lower().endswith(".txt"):
        try:
            tg_file=await context.bot.get_file(document.file_id)
            raw=await download_as_bytearray_retry(tg_file)
            payload=bytes(raw).decode("utf-8-sig").split("---DATA---",1)[-1].strip()
            manifest=json.loads(payload)
            if manifest.get("format")!="archive-v1" or not isinstance(manifest.get("tracks"),list) or not manifest["tracks"]: raise ValueError()
            tracks = manifest["tracks"]
            if not tracks or len(tracks) > 1000:
                raise ValueError("تعداد آهنگ‌های فهرست معتبر نیست.")
            context.user_data["archive"]={"phase":"queue","sources":{"source_a":[],"source_b":[]},"queue":[dict(x,status="pending") for x in tracks],"cursor":0}
            context.user_data["waiting"]="archive_target_artist"
            prompt_id = context.user_data.pop("archive_input_prompt_id", None)
            prompt_text = (
                f"✅ فهرست آهنگ دریافت شد: {len(tracks)} آهنگ\\n\\n"
                "نام هنرمند اصلی این آرشیو را وارد کن: "
                "این نام برای تشخیص Other Album استفاده می‌شود."
            )
            prompt_kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به منوی آرشیو", callback_data="arch:artist_back")]])
            if prompt_id:
                try:
                    await context.bot.edit_message_text(chat_id=message.chat_id, message_id=prompt_id,
                        text=prompt_text, reply_markup=prompt_kb)
                    context.user_data["archive_artist_prompt_id"] = prompt_id
                except Exception:
                    sent = await message.reply_text(prompt_text, reply_markup=prompt_kb)
                    context.user_data["archive_artist_prompt_id"] = sent.message_id
            else:
                sent = await message.reply_text(prompt_text, reply_markup=prompt_kb)
                context.user_data["archive_artist_prompt_id"] = sent.message_id
        except Exception as exc:
            await message.reply_text(f"خواندن فایل فهرست ناموفق بود: {exc}")
        return
    # Accept:
    #   - any Telegram Audio/Music (media_source == "audio")
    #   - Document whose resolved name ends with .mp3
    # Reject only clearly non-MP3 documents.
    if media_source == "audio":
        name = ensure_mp3_filename(name, getattr(document, "title", None))
    elif not (name or "").lower().endswith(".mp3"):
        mime_dbg = getattr(document, "mime_type", None)
        fname_dbg = getattr(document, "file_name", None)
        print(
            f"reject non-mp3 media: source={media_source!r} "
            f"file_name={fname_dbg!r} mime={mime_dbg!r} resolved={name!r}"
        )
        await message.reply_text("فقط فایل MP3 یا فایل متنی فهرست آرشیو قبول می‌کنم.")
        return

    # In manifest-driven archive mode, the bot only names the requested track.
    # The user forwards that track; it then enters the normal single-track editor.
    if context.user_data.get("waiting") == "archive_track":
        archive = context.user_data.get("archive") or {}
        idx = context.user_data.get("archive_current")
        queue = archive.get("queue", [])
        if not isinstance(idx, int) or not (0 <= idx < len(queue)):
            await message.reply_text("ترک فعال آرشیو پیدا نشد. دوباره «آهنگ بعدی» را بزن.")
            return
        context.user_data["waiting"] = None

    # Archive intake: keep Telegram file references; download only when a track is opened.
    archive = context.user_data.get("archive")

    # Archive Self-Scan intake (independent of Source A/B)
    # Do not steal files while Album Mode is actively collecting tracks.
    st = context.user_data.get("self_scan")
    if (
        isinstance(st, dict)
        and st.get("phase") == "intake"
        and not (
            context.user_data.get("album_mode")
            and context.user_data.get("album_name")
            and context.user_data.get("waiting") not in ("album_main_artists", "album_name")
        )
    ):
        user = update.effective_user
        audio_meta = message.audio
        key = self_scan.track_cache_key(
            getattr(document, "file_unique_id", None),
            document.file_id,
            document.file_size or 0,
        )
        # skip exact re-register of same unique id
        existing_keys = {x.get("cache_key") for x in (st.get("tracks") or [])}
        if key not in existing_keys:
            item = {
                "file_id": document.file_id,
                "file_unique_id": getattr(document, "file_unique_id", None),
                "name": name,
                "title": (getattr(audio_meta, "title", None) or "").strip(),
                "artist": (getattr(audio_meta, "performer", None) or "").strip(),
                "duration": getattr(audio_meta, "duration", None),
                "size": document.file_size or 0,
                "message_id": message.message_id,
                "cache_key": key,
                "number": len(st.get("tracks") or []) + 1,
            }
            st.setdefault("tracks", []).append(item)
            # renumber
            for i, tr in enumerate(st["tracks"], 1):
                tr["number"] = i
            if user:
                self_scan.save_state(DATA_DIR, user.id, st)
            context.user_data["self_scan"] = st
            # Unified status: single editable progress message (same as Archive Mode).
            track_label = item.get("title") or Path(name).stem
            try:
                await update_progress_dashboard(
                    message, context, "self_scan",
                    outcome="success", track_name=track_label,
                )
            except Exception as dash_exc:
                print("self_scan progress dashboard error:", repr(dash_exc))
        else:
            # Duplicate: do not spam a new message; refresh dashboard if present.
            try:
                await update_progress_dashboard(
                    message, context, "self_scan",
                    track_name=f"(تکراری) {Path(name).stem}",
                )
            except Exception as dash_exc:
                print("self_scan progress dashboard error:", repr(dash_exc))
        return

    if (
        archive
        and archive.get("phase") in {"source_a", "source_b"}
        and not (
            context.user_data.get("album_mode")
            and context.user_data.get("album_name")
            and context.user_data.get("waiting") not in ("album_main_artists", "album_name")
        )
    ):
        source = archive["phase"]
        bucket = archive["sources"][source]
        audio_meta = message.audio
        archive_item = {
            "file_id": document.file_id,
            "file_unique_id": document.file_unique_id,
            "name": name,
            "title": (getattr(audio_meta, "title", None) or "").strip(),
            "artist": (getattr(audio_meta, "performer", None) or "").strip(),
            "duration": getattr(audio_meta, "duration", None),
            "size": document.file_size or 0,
            "message_id": message.message_id,
        }
        bucket.append(archive_item)
        try:
            user = update.effective_user
            chat = update.effective_chat
            if user and chat:
                get_audio_scanner_store().register_track(
                    user_id=user.id, source="A" if source == "source_a" else "B",
                    chat_id=chat.id, message_id=message.message_id,
                    file_id=document.file_id, file_unique_id=document.file_unique_id,
                    name=name, size=document.file_size or 0,
                    duration=getattr(audio_meta, "duration", None),
                )
        except Exception as scanner_store_error:
            print("Audio scanner catalog registration failed:", repr(scanner_store_error))
        op = "archive_a" if source == "source_a" else "archive_b"
        await update_progress_dashboard(message, context, op,
            outcome="skipped" if (document.file_size or 0) > MAX_SIZE else "success", track_name=name)
        return

    if document.file_size and document.file_size > MAX_SIZE and not context.user_data.get("album_mode"):
        await message.reply_text("حجم فایل نباید بیشتر از ۲۰ مگابایت باشه.")
        return

    # حالت آلبوم — فقط وقتی هنوز نام هنرمند/آلبوم کامل نشده
    if context.user_data.get("album_mode"):
        if context.user_data.get("waiting") in ("album_main_artists", "album_name") or not context.user_data.get("album_name"):
            await message.reply_text(
                "اول نام هنرمندان و نام آلبوم را کامل کن؛ سپس فایل بفرست.",
                reply_markup=album_exit_keyboard(),
            )
            return
        # Ready state should have been handled by the early album intake above.
        await message.reply_text(
            "در حالت آلبوم هستی. فایل را دوباره بفرست یا Finish Uploading را بزن.",
            reply_markup=album_uploading_keyboard(),
        )
        return

    # حالت تک آهنگ
    old_folder = context.user_data.get("folder")
    if old_folder and os.path.isdir(old_folder):
        shutil.rmtree(old_folder, ignore_errors=True)

    folder = tempfile.mkdtemp(prefix="musicbot_")
    path = os.path.join(folder, "original.mp3")

    stage = "download"
    try:
        tg_file = await context.bot.get_file(document.file_id)
        await download_to_drive_retry(tg_file, path)
        stage = "read"
        mt_load(path)
        MP3(path)
    except Exception as e:
        shutil.rmtree(folder, ignore_errors=True)
        print("Audio download/read error:", repr(e))
        label = name or "نام فایل مشخص نیست"
        await message.reply_text(failed_media_message(label, e, stage))
        return

    context.user_data["path"] = path
    context.user_data["filename"] = Path(name).stem
    context.user_data["folder"] = folder
    context.user_data["waiting"] = None
    context.user_data["album_mode"] = False
    context.user_data["editing_album_track"] = False

    # کاور و زمان اصلی فایل رو برای همیشه نگه می‌داریم
    try:
        cover_data = get_cover(path)
        context.user_data["original_cover"] = cover_data
    except Exception:
        context.user_data["original_cover"] = None

    try:
        audio_info = MP3(path)
        context.user_data["original_duration"] = int(audio_info.info.length)
    except Exception:
        context.user_data["original_duration"] = None

    await message.reply_text("فایل دریافت شد! 🎧")
    await show_editor(update, context)


async def receive_picture(update: Update, context: ContextTypes.DEFAULT_TYPE):
    waiting = context.user_data.get("waiting")
    if waiting == "album_cover":
        message = update.effective_message
        photo = message.photo[-1] if getattr(message, "photo", None) else None
        document = getattr(message, "document", None)
        if photo:
            file_id = photo.file_id
        elif document and (document.mime_type or "").startswith("image/"):
            file_id = document.file_id
        else:
            await message.reply_text("❌ تصویر معتبر نیست. کاور را به‌صورت Photo یا فایل تصویر بفرست.")
            return
        context.user_data["album_cover_file_id"] = file_id
        context.user_data["waiting"] = "album_main_artists"
        # Remove the cover-upload prompt so the previous Album Mode tab does not linger.
        old_prompt_id = context.user_data.pop("active_prompt_message_id", None)
        old_prompt_chat = context.user_data.pop("active_prompt_chat_id", None)
        try:
            await message.delete()
        except TelegramError:
            pass
        if old_prompt_id and old_prompt_chat:
            try:
                await context.bot.delete_message(chat_id=old_prompt_chat, message_id=int(old_prompt_id))
            except TelegramError:
                pass
        next_prompt = await send_temporary_chat_prompt(
            message.chat, context,
            "✅ کاور آلبوم دریافت شد.\n\n"
            "حالا نام هنرمند(های) اصلی آلبوم را بفرست. اگر چند نفر هستند، هر نام را در یک خط جداگانه بنویس."
        )
        nav_set_message(context, next_prompt.message_id)
        return
    if waiting == "full_archive_counter_template":
        await update.effective_message.reply_text("برای ثبت شمارنده، پیام متنی اطلاعات آرشیو را فوروارد یا کپی و ارسال کن.")
        return
    if waiting == "poster_photo":
        photo = update.effective_message.photo[-1] if update.effective_message.photo else None
        document = update.effective_message.document
        if photo:
            tg_file = await context.bot.get_file(photo.file_id)
        elif document and (document.mime_type or "").startswith("image/"):
            tg_file = await context.bot.get_file(document.file_id)
        else:
            screen = context.user_data.get("poster_screen")
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    "❌ فایل تصویری معتبر نیست. لطفاً عکس را به‌صورت Photo یا فایل تصویر بفرست.",
                    poster_close_keyboard())
            try:
                await update.effective_message.delete()
            except TelegramError:
                pass
            return
        try:
            raw = bytes(await download_as_bytearray_retry(tg_file))
            if len(raw) > 15 * 1024 * 1024:
                raise ValueError("حجم تصویر بیش از ۱۵ مگابایت است.")
            import io
            with Image.open(io.BytesIO(raw)) as im:
                im.verify()
            # Prefer Telegram file_id so the original photo is resent unchanged.
            file_id = photo.file_id if photo else (document.file_id if document else None)
            context.user_data["poster_session"] = {"photo": raw, "photo_file_id": file_id}
            context.user_data["waiting"] = "poster_artist"
            screen = context.user_data.get("poster_screen")
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    "✅ عکس دریافت شد.\n\nحالا نام آرتیست را بفرست.",
                    poster_close_keyboard())
            try:
                await update.effective_message.delete()
            except TelegramError:
                pass
        except Exception as exc:
            print("Poster image intake error:", repr(exc))
            screen = context.user_data.get("poster_screen")
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    f"❌ دریافت تصویر ناموفق بود: {str(exc)[:180]}\nعکس دیگری بفرست.",
                    poster_close_keyboard())
            try:
                await update.effective_message.delete()
            except TelegramError:
                pass
        return

    if waiting == "unreleased_default_cover":
        photo = update.message.photo[-1] if update.message.photo else None
        document = update.message.document
        if photo:
            tg_file = await context.bot.get_file(photo.file_id)
        elif document and document.mime_type and document.mime_type.startswith("image/"):
            tg_file = await context.bot.get_file(document.file_id)
        else:
            await update.message.reply_text("لطفاً یک تصویر معتبر بفرست.")
            return
        try:
            ensure_data_dir()
            temp_path = DATA_DIR / "unreleased_track_cover.upload"
            await download_to_drive_retry(tg_file, str(temp_path))
            image_data = normalize_cover(temp_path.read_bytes())
            UNRELEASED_COVER_FILE.write_bytes(image_data)
            temp_path.unlink(missing_ok=True)
            context.user_data["waiting"] = None
            await update.message.reply_text("✅ کاور پیش‌فرض Unreleased Track ذخیره شد.", reply_markup=main_reply_keyboard())
        except Exception as exc:
            print("Unreleased default cover error:", exc)
            await update.message.reply_text("ذخیره کاور ناموفق بود. تصویر دیگری امتحان کن.")
        return
    if waiting != "picture":
        return
    await clear_active_prompt(update, context)

    path = context.user_data.get("path")
    if not path or not os.path.exists(path):
        return

    photo = update.message.photo[-1] if update.message.photo else None
    document = update.message.document

    if photo:
        tg_file = await context.bot.get_file(photo.file_id)
        mime = "image/jpeg"
    elif document and document.mime_type and document.mime_type.startswith("image/"):
        tg_file = await context.bot.get_file(document.file_id)
        mime = document.mime_type
    else:
        await send_temporary_prompt(
            update.message, context, "لطفاً یک عکس معتبر بفرست.",
            reply_markup=picture_cancel_keyboard(),
        )
        return

    image_path = os.path.join(context.user_data["folder"], "new_cover")
    try:
        await download_to_drive_retry(tg_file, image_path)
        with open(image_path, "rb") as f:
            image_data = f.read()

        image_data = normalize_cover(image_data)
        set_cover(path, image_data)
        # کاور جدید رو هم به عنوان original ذخیره کن
        context.user_data["original_cover"] = image_data
        update_album_track_cover(context, path, image_data)
    except Exception as e:
        print("Picture error:", e)
        await send_temporary_prompt(
            update.message, context, "تعویض کاور ناموفق بود؛ تصویر دیگری بفرست.",
            reply_markup=picture_cancel_keyboard(),
        )
        return

    context.user_data["waiting"] = None
    await update.message.reply_text("کاور جدید جایگزین شد! 🖼️")
    await show_editor(
        update, context, is_album=context.user_data.get("editing_album_track", False)
    )


async def send_temporary_prompt(message, context, text, **kwargs):
    """Send an input prompt and remember it so it can be removed after the next reply."""
    old_id = context.user_data.get("active_prompt_message_id")
    old_chat = context.user_data.get("active_prompt_chat_id")
    if old_id and old_chat:
        try:
            await context.bot.delete_message(chat_id=old_chat, message_id=old_id)
        except TelegramError:
            pass
    sent = await message.reply_text(text, **kwargs)
    context.user_data["active_prompt_message_id"] = sent.message_id
    context.user_data["active_prompt_chat_id"] = sent.chat_id
    return sent


async def send_temporary_chat_prompt(chat, context, text, **kwargs):
    """Send a tracked temporary prompt directly to a chat (safe after deleting callback menus)."""
    old_id = context.user_data.get("active_prompt_message_id")
    old_chat = context.user_data.get("active_prompt_chat_id")
    if old_id and old_chat:
        try:
            await context.bot.delete_message(chat_id=old_chat, message_id=old_id)
        except TelegramError:
            pass
    sent = await chat.send_message(text, **kwargs)
    context.user_data["active_prompt_message_id"] = sent.message_id
    context.user_data["active_prompt_chat_id"] = sent.chat_id
    return sent


async def clear_active_prompt(update, context):
    """Delete the prompt answered by the user's latest text message."""
    message_id = context.user_data.pop("active_prompt_message_id", None)
    chat_id = context.user_data.pop("active_prompt_chat_id", None)
    if message_id and chat_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramError:
            pass


def is_auto_caption_menu_text(value: str) -> bool:
    """Match the Auto Caption reply-keyboard button despite RTL/emoji ordering,
    invisible characters, different spacing, or emoji placement."""
    raw = str(value or "").strip()
    if not raw:
        return False
    # Exact common forms first (fast path)
    if raw in {
        "📝 کپشن خودکار",
        "کپشن خودکار",
        "📝کپشن خودکار",
        "کپشن خودکار 📝",
        "کپشن خودکار📝",
    }:
        return True
    # Extract sequences of Persian/Arabic letters only and join them
    letters = "".join(re.findall(r"[\u0600-\u06FF]+", raw))
    if letters in {"کپشنخودکار", "خودکارکپشن"}:
        return True
    # Fallback: both key words present (order-independent)
    words = set(re.findall(r"[\u0600-\u06FF]+", raw))
    return "کپشن" in words and "خودکار" in words


async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip() if update.message.text else ""

    # دکمه‌های پایین صفحه
    if text in {"🏠 شروع", "🎵 شروع"}:
        await start(update, context)
        return
    if text in {"🎧 حالت آهنگ تکی", "🎵 حالت آهنگ تکی", "🎵 حالت تکی آهنگ"}:
        await single_mode_command(update, context)
        return
    if text in {"📚 حالت آرشیو", "📚 آرشیو موسیقی"}:
        await archive_start(update, context)
        return
    if text in {"⚙️ تگ‌های پیش‌فرض", "⚙️ تنظیم تگ‌ها"}:
        await tag_command(update, context)
        return
    if text == "💿 حالت آلبوم":
        await album_command(update, context)
        return
    if is_auto_caption_menu_text(text):
        context.user_data["waiting"] = None
        context.user_data.pop("auto_caption_channel_id", None)
        try:
            # Hide the reply keyboard (space + remove is the reliable pattern for mixed reply/inline)
            await update.message.reply_text("\u200b", reply_markup=ReplyKeyboardRemove())
        except TelegramError:
            pass
        try:
            await update.message.reply_text(
                "📝 مدیریت کپشن خودکار\n\nاز این بخش می‌تونی قالب کپشن کانال اصلی و آرشیوهای فول آرشیو رو تنظیم کنی.",
                reply_markup=auto_caption_menu_keyboard(),
            )
        except TelegramError as e:
            print("Auto Caption menu open error:", repr(e))
            await update.message.reply_text(
                "📝 مدیریت کپشن خودکار\n\nنوع کانال را انتخاب کن:",
                reply_markup=auto_caption_menu_keyboard(),
            )
        return
    if text in {"🎡 گردونه آرتیست‌ها", "گردونه آرتیست‌ها", "🎯 Archive Roulette", "Archive Roulette"}:
        context.user_data["waiting"] = None
        await update.message.reply_text("🎡 گردونه آرتیست‌ها", reply_markup=archive_roulette_keyboard())

        return
    if text == "📊 خلاصه آهنگ‌ها":
        context.user_data["summary_session"] = {"tracks": []}
        context.user_data["waiting"] = "summary_tracks"
        await update.message.reply_text(
            "📊 حالت خلاصه آهنگ‌ها فعال شد.\n\n"
            "حالا آهنگ‌ها را به صورت فایل صوتی یا MP3 برایم فوروارد کن. "
            "بعد از ارسال همه فایل‌ها، دکمه «پایان و ساخت خلاصه» را بزن.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ پایان و ساخت خلاصه", callback_data="summary:finish")]])
        )
        return
    if text == "❌ لغو" and isinstance(context.user_data.get("waiting"), str) and (
        context.user_data.get("waiting", "").startswith("set_auto_forward_channel")
        or context.user_data.get("waiting", "").startswith("set_repo_channel")
        or context.user_data.get("waiting") == "set_dynamic_af_channel"
    ):
        context.user_data["waiting"] = None
        await update.message.reply_text("عملیات انتخاب کانال لغو شد.", reply_markup=ReplyKeyboardRemove())
        return
    if text == "❌ لغو / خروج از آلبوم":
        await cancel(update, context)
        return

    waiting = context.user_data.get("waiting")

    # ---------- Full Archive counter template intake ----------
    if waiting == "full_archive_counter_template":
        if text in {"❌ لغو", "🔙 بازگشت"}:
            context.user_data["waiting"] = None
            context.user_data.pop("facounts_selected_chat_id", None)
            channels = dynamic_af_channels(update.effective_user.id if update.effective_user else 0)
            await _edit_facounts_screen(
                context,
                full_archive_counter_menu_text(channels, update.effective_user.id if update.effective_user else 0),
                reply_markup=full_archive_counter_menu_keyboard(channels, update.effective_user.id if update.effective_user else 0),
            )
            try:
                await update.message.delete()
            except TelegramError:
                pass
            return
        raw_template = update.message.text or ""
        await receive_full_archive_counter_template(update, context, raw_template)
        return

    # ---------- Auto Caption text input ----------
    if waiting in ("auto_caption_main", "auto_caption_fa_all", "auto_caption_fa_channel"):
        if text in {"❌ لغو", "🔙 بازگشت"}:
            context.user_data["waiting"] = None
            context.user_data.pop("auto_caption_channel_id", None)
            await update.message.reply_text("عملیات تنظیم کپشن لغو شد.", reply_markup=main_reply_keyboard())
            return
        if not text:
            await update.message.reply_text("متن کپشن خالی است؛ متن HTML را ارسال کن.")
            return
        uid = update.effective_user.id
        if waiting == "auto_caption_main":
            set_auto_caption_value(uid, "main", text)
            target = "کانال اصلی Playnist"
        elif waiting == "auto_caption_fa_all":
            set_auto_caption_value(uid, "fa_default", text)
            target = "تمام کانال‌های فول آرشیو"
        else:
            cid = context.user_data.get("auto_caption_channel_id")
            if not cid:
                context.user_data["waiting"] = None
                await update.message.reply_text("کانال انتخاب‌شده پیدا نشد؛ دوباره وارد کپشن خودکار شو.")
                return
            set_auto_caption_value(uid, "fa_channel", text, cid)
            target = next((x.get("artist") for x in dynamic_af_channels(uid) if int(x.get("chat_id", 0)) == int(cid)), "آرشیو انتخاب‌شده")
        context.user_data["waiting"] = None
        context.user_data.pop("auto_caption_channel_id", None)
        await update.message.reply_text(
            f"✅ کپشن «{target}» با موفقیت ذخیره شد.\nبرای بررسی، یک آهنگ آزمایشی ارسال کن.",
            reply_markup=main_reply_keyboard(),
        )
        return

    # ---------- Artist Mapping input flow ----------
    if waiting in ("artistmap_aliases", "artistmap_aliases_confirm"):
        aliases = parse_artist_aliases(text)
        if not aliases:
            screen = context.user_data.get("artistmap_screen")
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    "❌ نام معتبری دریافت نشد. نام‌ها را دوباره بفرست؛ هر نام در یک خط.",
                    InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="artistmap:menu")]]))
            try:
                await update.message.delete()
            except TelegramError:
                pass
            return
        pending = context.user_data.get("artistmap_pending") or {"mode": "add"}
        pending["aliases"] = aliases
        context.user_data["artistmap_pending"] = pending
        context.user_data["waiting"] = "artistmap_aliases_confirm"
        screen = context.user_data.get("artistmap_screen")
        if screen:
            await edit_user_screen(context, screen[0], screen[1],
                "نام‌های ورودی:\n" + "\n".join(f"• {x}" for x in aliases) +
                "\n\nاین فهرست را تأیید می‌کنی؟",
                InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ تأیید", callback_data="artistmap:aliases_ok")],
                    [InlineKeyboardButton("✏️ اصلاح فهرست", callback_data="artistmap:back_aliases")],
                    [InlineKeyboardButton("🔙 بازگشت به مدیریت", callback_data="artistmap:menu")],
                ]))
        try:
            await update.message.delete()
        except TelegramError:
            pass
        return

    if waiting == "artistmap_canonical":
        canonical = re.sub(r"\s+", " ", text).strip()
        pending = context.user_data.get("artistmap_pending") or {}
        aliases = pending.get("aliases") or []
        if not canonical or not aliases:
            return
        uid = update.effective_user.id if update.effective_user else 0
        rows = load_artist_mappings(uid)
        edit_index = pending.get("index") if pending.get("mode") == "edit" else None
        if edit_index is not None and 0 <= int(edit_index) < len(rows):
            rows.pop(int(edit_index))
        conflicts = []
        existing = {_mapping_key(r.get("alias")): str(r.get("canonical") or "") for r in rows}
        for alias in aliases:
            key = _mapping_key(alias)
            if key in existing and _mapping_key(existing[key]) != _mapping_key(canonical):
                conflicts.append(alias)
        if conflicts:
            screen = context.user_data.get("artistmap_screen")
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    "❌ تداخل در قوانین پیدا شد:\n" + "\n".join(f"• {x}" for x in conflicts) +
                    "\nاین نام قبلاً به مقصد دیگری وصل شده است. نام‌ها را اصلاح کن یا قانون قبلی را حذف کن.",
                    InlineKeyboardMarkup([[InlineKeyboardButton("🔙 اصلاح نام‌ها", callback_data="artistmap:back_aliases")],
                                          [InlineKeyboardButton("🔙 منوی مدیریت", callback_data="artistmap:menu")]]))
            context.user_data["waiting"] = "artistmap_aliases_confirm"
            try:
                await update.message.delete()
            except TelegramError:
                pass
            return
        for alias in aliases:
            key = _mapping_key(alias)
            # Same alias key and same canonical target is a duplicate; keep one rule.
            if key in existing:
                continue
            rows.append({"alias": alias, "canonical": canonical})
            existing[key] = canonical
        save_artist_mappings(uid, rows)
        context.user_data["waiting"] = None
        context.user_data.pop("artistmap_pending", None)
        screen = context.user_data.get("artistmap_screen")
        if screen:
            new_mid = await edit_user_screen(
                context, screen[0], screen[1],
                "✅ قانون‌های Artist Mapping ذخیره شدند.\n\n" + artist_mapping_menu_text(rows),
                artist_mapping_keyboard(rows),
            )
            if new_mid:
                context.user_data["artistmap_screen"] = (screen[0], new_mid)
        try:
            await update.message.delete()
        except TelegramError:
            pass
        return

    # ---------- Poster text flow ----------
    if waiting == "poster_artist":
        artist = re.sub(r"\s+", " ", text).strip()
        if not artist:
            return
        uid = update.effective_user.id if update.effective_user else 0
        destination = channel_repo.get_repo_channel(DATA_DIR, uid, "dest")
        screen = context.user_data.get("poster_screen")
        if not destination or not destination.get("chat_id"):
            context.user_data["waiting"] = None
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    "❌ Destination برای حساب تو تنظیم نشده است.\nابتدا در «مخزن کانال‌ها» مقصد را تنظیم کن و دوباره /poster را اجرا کن.",
                    None)
            context.user_data.pop("poster_session", None)
            try:
                await update.message.delete()
            except TelegramError:
                pass
            return
        context.user_data.setdefault("poster_session", {})["artist"] = artist
        try:
            destination_url = await get_destination_join_url(context.bot, uid, destination)
        except Exception as exc:
            print("Poster destination invite-link error:", repr(exc))
            context.user_data["waiting"] = "poster_manual_link"
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    "⚠️ بات نتوانست لینک دعوت Destination فعلی را دریافت کند.\n\n"
                    "لینک دعوت کانال مقصد را دستی بفرست تا روی هر دو پوستر قرار بدهم.",
                    poster_close_keyboard())
            try:
                await update.message.delete()
            except TelegramError:
                pass
            return
        try:
            await finish_poster_generation(context, update.effective_chat.id, uid, artist, destination_url)
        except Exception as exc:
            print("Poster generation error:", repr(exc))
            context.user_data["waiting"] = None
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    f"❌ ساخت پوستر ناموفق بود: {str(exc)[:220]}",
                    None)
        try:
            await update.message.delete()
        except TelegramError:
            pass
        return

    if waiting == "poster_manual_link":
        link = text.strip()
        if not re.match(r"^https://t\.me/(?:\+|joinchat/|[A-Za-z0-9_]{5,})", link):
            screen = context.user_data.get("poster_screen")
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    "❌ لینک معتبر تلگرام نیست. لینک دعوت یا لینک عمومی کانال را بفرست.",
                    poster_close_keyboard())
            try:
                await update.message.delete()
            except TelegramError:
                pass
            return
        session = context.user_data.get("poster_session") or {}
        artist = session.get("artist") or ""
        uid = update.effective_user.id if update.effective_user else 0
        try:
            await finish_poster_generation(context, update.effective_chat.id, uid, artist, link)
        except Exception as exc:
            print("Poster generation after manual URL error:", repr(exc))
            context.user_data["waiting"] = None
            screen = context.user_data.get("poster_screen")
            if screen:
                await edit_user_screen(context, screen[0], screen[1],
                    f"❌ ساخت پوستر ناموفق بود: {str(exc)[:220]}", None)
        try:
            await update.message.delete()
        except TelegramError:
            pass
        return

    if waiting == "admin_add_username":
        context.user_data["waiting"] = None
        if not is_owner(update.effective_user.id if update.effective_user else None):
            await update.message.reply_text("🔒 فقط مالک اصلی اجازه افزودن ادمین را دارد.")
            return

    if waiting == "admin_m9_text":
        context.user_data["waiting"] = None
        if not is_owner(update.effective_user.id if update.effective_user else None):
            await update.message.reply_text("🔒 فقط مالک اصلی.")
            return
        save_hidden_m9(text)
        log_admin_activity("M9_TEXT_UPDATED")
        await update.message.reply_text("✅ متن مخفی ذخیره شد.", reply_markup=admin_panel_keyboard())
        return

    if waiting == "cvartist_find":
        context.user_data["cvartist_pending"] = {"find": text}
        context.user_data["waiting"] = "cvartist_replace"
        await update.message.reply_text(
            f"متن جایگزین برای «{text}» را بفرست:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 تبدیل هنرمند", callback_data="albumtools:convert_artist")]]),
        )
        return

    if waiting == "cvartist_replace":
        pending = context.user_data.pop("cvartist_pending", None) or {}
        context.user_data["waiting"] = None
        find_text = pending.get("find") or ""
        replace_text = text
        tracks = context.user_data.get("album_tracks", [])
        changed = 0
        skipped = 0
        backups = []
        try:
            for t in tracks:
                path = t.get("path")
                if not path or not os.path.isfile(path):
                    skipped += 1
                    continue
                tags = get_tags(path)
                cover = get_cover(path)
                artist = str(tags.get("artist") or "")
                if find_text not in artist:
                    skipped += 1
                    continue
                new_artist = artist.replace(find_text, replace_text)
                backup_path = path + ".cvartist.bak"
                shutil.copy2(path, backup_path)
                backups.append((path, backup_path))
                set_tag(path, "artist", new_artist)
                if cover:
                    try:
                        set_cover(path, cover[0], cover[1] if len(cover) > 1 else "image/jpeg")
                    except Exception:
                        pass
                changed += 1
            for _, bp in backups:
                if os.path.exists(bp):
                    os.remove(bp)
            record_stat(edit_ops=changed, tracks_processed=changed, ops_success=1 if changed else 0)
            await update.message.reply_text(
                f"✅ Find & Replace انجام شد.\nتغییر: {changed} | رد شده: {skipped}",
                reply_markup=convert_artist_menu_keyboard(),
            )
        except Exception as exc:
            for path, bp in reversed(backups):
                if os.path.exists(bp):
                    shutil.copy2(bp, path)
                    os.remove(bp)
            record_stat(ops_failed=1)
            await update.message.reply_text(f"❌ خطا؛ برگشت داده شد.\n{exc}", reply_markup=convert_artist_menu_keyboard())
        return

    if waiting == "cvartist_set":
        context.user_data["waiting"] = None
        new_artist = text.strip()
        tracks = context.user_data.get("album_tracks", [])
        changed = 0
        skipped = 0
        backups = []
        try:
            for t in tracks:
                path = t.get("path")
                if not path or not os.path.isfile(path):
                    skipped += 1
                    continue
                cover = get_cover(path)
                backup_path = path + ".cvartist.bak"
                shutil.copy2(path, backup_path)
                backups.append((path, backup_path))
                set_tag(path, "artist", new_artist)
                if cover:
                    try:
                        set_cover(path, cover[0], cover[1] if len(cover) > 1 else "image/jpeg")
                    except Exception:
                        pass
                changed += 1
            for _, bp in backups:
                if os.path.exists(bp):
                    os.remove(bp)
            record_stat(edit_ops=changed, tracks_processed=changed, ops_success=1 if changed else 0)
            await update.message.reply_text(
                f"✅ Artist برای {changed} ترک تنظیم شد.\nرد شده: {skipped}",
                reply_markup=convert_artist_menu_keyboard(),
            )
        except Exception as exc:
            for path, bp in reversed(backups):
                if os.path.exists(bp):
                    shutil.copy2(bp, path)
                    os.remove(bp)
            record_stat(ops_failed=1)
            await update.message.reply_text(f"❌ خطا؛ برگشت داده شد.\n{exc}", reply_markup=convert_artist_menu_keyboard())
        return

        uid, error = add_admin_by_username(text)
        if error:
            await update.message.reply_text("❌ " + error)
        else:
            await update.message.reply_text(f"✅ @{text.strip().lstrip('@')} با شناسه {uid} به ادمین‌های Auto Forward اضافه شد.\nاکنون می‌تواند /setchannel1 و /setchannel2 را اجرا کند.")
        return

    waiting = context.user_data.get("waiting")
    if waiting in {"archive_roulette_add", "archive_roulette_add_confirm",
                   "archive_roulette_archived_add", "archive_roulette_archived_add_confirm"}:
        uid = update.effective_user.id
        is_cancel = text.strip() in {"❌ لغو", "لغو", "/cancel"}
        if is_cancel:
            context.user_data["waiting"] = None
            context.user_data.pop("archive_roulette_add_pending", None)
            context.user_data.pop("archive_roulette_move_pending", None)
            await roulette_delete_saved_screen(context, context.user_data)
            try: await update.message.delete()
            except TelegramError: pass
            await roulette_hide_add_keyboard(context, uid)
            if waiting.startswith("archive_roulette_archived"):
                current = get_roulette_store().load(uid)
                items = [a for a in current["artists"] if a["status"] == "archived"]
                menu = await context.bot.send_message(uid, f"🏁 آرشیوشده‌ها ({len(items)})", reply_markup=roulette_list_keyboard(items, "archived", 0))
            else:
                menu = await context.bot.send_message(uid, "🎡 گردونه آرتیست‌ها", reply_markup=archive_roulette_keyboard())
            context.user_data["arou_screen_chat_id"] = menu.chat_id
            context.user_data["arou_screen_message_id"] = menu.message_id
            return

        add_status = "archived" if waiting.startswith("archive_roulette_archived") else "active"
        confirm_label = "➕ افزودن به آرشیوشده‌ها" if add_status == "archived" else "➕ افزودن آرتیست‌ها"
        if waiting in {"archive_roulette_add_confirm", "archive_roulette_archived_add_confirm"}:
            if text.strip() != confirm_label:
                try: await update.message.delete()
                except TelegramError: pass
                return
            names = context.user_data.pop("archive_roulette_add_pending", [])
            skipped_before = int(context.user_data.pop("archive_roulette_add_skipped", 0) or 0)
            context.user_data["waiting"] = None
            try:
                roulette_store = get_roulette_store()
                moved_ids = context.user_data.pop("archive_roulette_move_pending", [])
                moved_items = []
                for artist_id in moved_ids:
                    try:
                        moved_items.append(roulette_store.set_status(uid, artist_id, "archived"))
                    except archive_roulette.RouletteError:
                        pass
                added, skipped = roulette_store.add_artists(uid, names, status=add_status) if names else ([], 0)
                skipped += skipped_before
                summary = f"✅ آرتیست‌های جدید اضافه‌شده: {len(added)}"
                if moved_items:
                    summary += f"\n📦 انتقال‌یافته به آرشیوشده‌ها: {len(moved_items)}"
                if skipped:
                    summary += f"\n⏭️ تکراری یا نامعتبر: {skipped}"
                changed_items = moved_items + added
                if changed_items:
                    summary += "\n\n" + "\n".join(f"• {item['name']}" for item in changed_items[:35])
                    if len(changed_items) > 35:
                        summary += f"\n• و {len(changed_items)-35} آرتیست دیگر"
                if moved_items or added:
                    try:
                        await send_roulette_backup(uid, context, "auto")
                    except Exception as backup_exc:
                        print("Archive Roulette auto-backup delivery failed:", repr(backup_exc))
                        summary += "\n⚠️ بکاپ خودکار ارسال نشد؛ از بکاپ دستی استفاده کن."
            except archive_roulette.RouletteError as exc:
                summary = f"❌ {exc}"
            await roulette_delete_saved_screen(context, context.user_data)
            try: await update.message.delete()
            except TelegramError: pass
            await roulette_hide_add_keyboard(context, uid)
            if add_status == "archived":
                current = get_roulette_store().load(uid)
                items = [a for a in current["artists"] if a["status"] == "archived"]
                menu = await context.bot.send_message(
                    uid, summary + f"\n\n🏁 آرشیوشده‌ها ({len(items)})",
                    reply_markup=roulette_list_keyboard(items, "archived", 0)
                )
            else:
                menu = await context.bot.send_message(uid, summary + "\n\n🎡 گردونه آرتیست‌ها", reply_markup=archive_roulette_keyboard())
            context.user_data["arou_screen_chat_id"] = menu.chat_id
            context.user_data["arou_screen_message_id"] = menu.message_id
            return

        # First input: validate and stage names without writing them yet.
        try:
            raw_names = [" ".join(line.strip().split()) for line in text.splitlines() if line.strip()]
            current = get_roulette_store().load(uid)
            existing = {a["name"].casefold(): a for a in current["artists"]}
            staged, seen, move_ids = [], set(), []
            skipped = 0
            for name in raw_names:
                key = name.casefold()
                if len(name) > 100 or key in seen:
                    skipped += 1
                    continue
                seen.add(key)
                found = existing.get(key)
                if found:
                    if add_status == "archived" and found["status"] in {"active", "removed"}:
                        move_ids.append(found["id"])
                    else:
                        skipped += 1
                    continue
                staged.append(name)
            if not staged and not move_ids:
                try: await update.message.delete()
                except TelegramError: pass
                await roulette_edit_saved_prompt(
                    context, context.user_data,
                    "❌ نام جدید و معتبری پیدا نشد. نام آرتیست را دوباره بفرست."
                )
                return
            context.user_data["archive_roulette_add_pending"] = staged
            context.user_data["archive_roulette_move_pending"] = move_ids
            context.user_data["archive_roulette_add_skipped"] = skipped
            context.user_data["waiting"] = (
                "archive_roulette_archived_add_confirm" if add_status == "archived"
                else "archive_roulette_add_confirm"
            )
            preview = "\n".join(f"• {name}" for name in staged[:35])
            if len(staged) > 35:
                preview += f"\n• و {len(staged)-35} آرتیست دیگر"
            body = f"🔎 آرتیست‌های جدید آمادهٔ افزودن: {len(staged)}"
            if move_ids:
                moved_names = [a["name"] for a in current["artists"] if a["id"] in set(move_ids)]
                body += f"\n📦 آرتیست‌های موجود برای انتقال به آرشیوشده‌ها: {len(move_ids)}"
                if moved_names:
                    body += "\n" + "\n".join(f"• {name}" for name in moved_names[:35])
            if skipped:
                body += f"\n⏭️ نام تکراری یا نامعتبر: {skipped}"
            action_name = "افزودن به آرشیوشده‌ها" if add_status == "archived" else "افزودن آرتیست‌ها"
            body += ("\n\n" + preview if preview else "") + f"\n\nبرای ثبت تغییرات، دکمهٔ «{action_name}» را بزن."
            await roulette_delete_saved_screen(context, context.user_data)
            try: await update.message.delete()
            except TelegramError: pass
            preview_msg = await context.bot.send_message(
                uid, body, reply_markup=roulette_add_action_keyboard(True, archived=(add_status == "archived"))
            )
            context.user_data["arou_screen_chat_id"] = preview_msg.chat_id
            context.user_data["arou_screen_message_id"] = preview_msg.message_id
        except archive_roulette.RouletteError as exc:
            await roulette_edit_saved_prompt(context, context.user_data, f"❌ {exc}\nنام آرتیست را دوباره بفرست.")
        return

    if waiting == "archive_roulette_archived_delete_name":
        uid = update.effective_user.id
        target_name = " ".join(text.strip().split()).casefold()
        data = get_roulette_store().load(uid)
        matches = [a for a in data["artists"] if a["status"] == "archived" and a["name"].casefold() == target_name]
        if len(matches) != 1:
            await roulette_edit_saved_prompt(
                context, context.user_data,
                "❌ نام دقیق آرتیست آرشیوشده پیدا نشد. نام را دوباره بفرست یا از دکمه‌های فهرست استفاده کن."
            )
            return
        context.user_data["archive_roulette_archived_delete_pending"] = matches[0]["id"]
        context.user_data["waiting"] = None
        await roulette_edit_saved_prompt(
            context, context.user_data,
            f"⚠️ آرتیست «{matches[0]['name']}» از فهرست آرشیوشده‌ها حذف شود؟",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🗑 بله، حذف کن", callback_data="arou:archived_delete_confirm")],
                [InlineKeyboardButton("❌ لغو", callback_data="arou:archived_delete_cancel")],
            ])
        )
        return

    await clear_active_prompt(update, context)
    value = text

    # ---------- Repo channel manual ID fallback ----------
    if isinstance(waiting, str) and waiting.startswith("set_repo_channel:"):
        user = update.effective_user
        slot = waiting.rsplit(":", 1)[1]
        raw = value.strip()
        if not raw:
            await send_temporary_prompt(update.message, context, "آیدی یا یوزرنیم کانال را بفرست.")
            return
        target = raw if raw.startswith("@") or raw.lstrip("-").isdigit() else f"@{raw}"
        try:
            chat = await context.bot.get_chat(target)
            me = await context.bot.get_me()
            member = await context.bot.get_chat_member(chat.id, me.id)
            status = getattr(member, "status", None)
            if status not in ("administrator", "creator"):
                await update.message.reply_text("❌ ربات در این کانال ادمین نیست.")
                return
            title = getattr(chat, "title", None) or str(chat.id)
            username = getattr(chat, "username", None) or ""
            channel_repo.set_repo_channel(DATA_DIR, user.id, slot, chat.id, title, username)
            context.user_data["waiting"] = None
            names = {"source_a": "Source A", "source_b": "Source B", "dest": "Destination"}
            await update.message.reply_text(
                f"✅ کانال {names.get(slot, slot)} تنظیم شد.\n• عنوان: {title}\n• شناسه: `{chat.id}`",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=ReplyKeyboardRemove(),
            )
            await update.message.reply_text("🗂 منوی مخزن کانال‌ها", reply_markup=repo_menu_keyboard(user.id))
        except TelegramError as e:
            await update.message.reply_text(
                f"❌ کانال پیدا نشد یا ربات به آن دسترسی ندارد.\n{e}\n\nدوباره بفرست یا /cancel بزن."
            )
        return

    # ---------- Auto Forward: set destination channel (owner or managed admin) ----------
    if isinstance(waiting, str) and waiting.startswith("set_auto_forward_channel"):
        user = update.effective_user
        if not can_auto_forward(user.id if user else None):
            context.user_data["waiting"] = None
            await update.message.reply_text("🔒 فقط مالک یا ادمین Auto Forward می‌تواند کانال مقصد را تنظیم کند.")
            return
        slot = "1"
        if ":" in waiting:
            slot = waiting.split(":")[-1] or "1"
        raw = value.strip()
        if not raw:
            await send_temporary_prompt(update.message, context, "آیدی یا یوزرنیم کانال را بفرست.")
            return
        target = raw if raw.startswith("@") or raw.lstrip("-").isdigit() else f"@{raw}"
        try:
            chat = await context.bot.get_chat(target)
        except TelegramError as e:
            await update.message.reply_text(
                f"❌ کانال پیدا نشد یا ربات به آن دسترسی ندارد.\n{e}\n\nدوباره آیدی/یوزرنیم را بفرست یا /cancel بزن."
            )
            return
        try:
            me = await context.bot.get_me()
            member = await context.bot.get_chat_member(chat.id, me.id)
            status = getattr(member, "status", None)
            if status not in ("administrator", "creator"):
                await update.message.reply_text(
                    "❌ ربات ادمین این کانال نیست. ابتدا ربات را ادمین کن و اجازه ارسال پیام بده، سپس دوباره تلاش کن."
                )
                return
            can_post = True
            if status == "administrator":
                can_post = bool(getattr(member, "can_post_messages", True))
            if not can_post:
                await update.message.reply_text(
                    "❌ ربات اجازه ارسال پیام در این کانال را ندارد. مجوز Post Messages را فعال کن."
                )
                return
        except TelegramError as e:
            await update.message.reply_text(
                f"❌ بررسی دسترسی ربات به کانال ناموفق بود.\n{e}"
            )
            return
        title = getattr(chat, "title", None) or getattr(chat, "username", "") or str(chat.id)
        uid = update.effective_user.id if update.effective_user else None
        set_af_channel(context, slot, chat.id, title, uid)
        actor = uid if uid is not None else "unknown"
        log_admin_activity(f"SET_CHANNEL slot={slot} chat_id={chat.id} actor={actor}")
        context.user_data["waiting"] = None
        if slot == "1":
            slot_name = "Main Channel"
        elif slot == "2":
            slot_name = "Full Archive"
        elif slot == "source":
            slot_name = "Source Channel"
        else:
            slot_name = f"Channel {slot}"
        await update.message.reply_text(
            f"✅ کانال {slot_name} تنظیم شد.\n"
            f"• عنوان: {title}\n"
            f"• شناسه: `{chat.id}`\n\n"
            "این تنظیم فقط برای حساب تلگرامی خودت ذخیره شد و پس از ری‌استارت هم باقی می‌ماند.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=ReplyKeyboardRemove(),
        )
        return

    # ---------- Archive start-from number ----------
    if waiting == "archive_start_number":
        queue = (context.user_data.get("archive") or {}).get("queue") or []
        if not queue:
            context.user_data["waiting"] = None
            await update.message.reply_text("صف آرشیو خالی است.")
            return
        raw = value.strip()
        if not raw.isdigit():
            await send_temporary_prompt(update.message, context, f"یک عدد بین ۱ تا {len(queue)} بفرست.")
            return
        num = int(raw)
        if num < 1 or num > len(queue):
            await send_temporary_prompt(update.message, context, f"شماره خارج از محدوده است. عدد بین ۱ تا {len(queue)} بفرست.")
            return
        # Skip tracks before selected (1-based → index num-1)
        for i, item in enumerate(queue):
            if i < num - 1 and item.get("status") in (None, "pending", "in_progress"):
                item["status"] = "skipped"
        context.user_data["waiting"] = None
        context.user_data["archive_start_from"] = num
        if context.user_data.get("archive_mode") == "auto":
            await launch_auto_archive(context, update.effective_user.id, update.effective_chat.id, update.message)
            return
        # Jump open_next logic: find first pending from selected index
        idx = next((i for i, x in enumerate(queue) if i >= num - 1 and x.get("status") == "pending"), None)
        if idx is None:
            await update.message.reply_text("از این شماره به بعد ترک در انتظاری نیست.")
            return
        item = queue[idx]
        item["status"] = "in_progress"
        # Try match against channel repository
        try:
            uid = update.effective_user.id if update.effective_user else 0
            match, conf = channel_repo.match_track(
                DATA_DIR, uid,
                title=item.get("title") or "",
                artist=item.get("artist") or "",
                file_name=item.get("name") or item.get("file_name") or "",
                duration=int(item.get("duration") or 0),
            )
            item["match_confidence"] = conf
            if match and conf in ("exact", "high"):
                item["repo_ref"] = {
                    "chat_id": match["chat_id"],
                    "message_id": match["message_id"],
                    "file_id": match.get("file_id"),
                    "repo_id": match.get("id"),
                    "confidence": conf,
                }
        except Exception as exc:
            print(f"repo match error: {exc!r}")
        context.user_data.update({"archive_current": idx, "waiting": "archive_track", "album_mode": False, "editing_album_track": False})
        try:
            channel_repo.save_queue_state(DATA_DIR, uid, {
                "queue": queue, "cursor": idx, "archive_current": idx,
            })
        except Exception:
            pass
        await update.message.reply_text(
            archive_track_prompt_text(idx, queue, item),
            reply_markup=archive_track_keyboard(item),
        )
        return

    summary_draft = context.user_data.get("album_summary_draft") or {}
    entries = summary_draft.get("entries", [])
    if waiting in {"albumsummary:add_position", "albumsummary:add_title", "albumsummary:add_duration", "albumsummary:add_artist", "albumsummary:edit_position", "albumsummary:edit_title", "albumsummary:edit_duration", "albumsummary:edit_artist", "albumsummary:delete_position"}:
        if not value:
            await send_temporary_prompt(update.message, context, "این مقدار نمی‌تواند خالی باشد. دوباره بفرست.")
            return
        if waiting.endswith("position"):
            if not value.isdigit() or int(value) < 1 or int(value) > (len(entries) + (1 if waiting == "albumsummary:add_position" else 0)):
                await send_temporary_prompt(update.message, context, "شماره معتبر نیست. دوباره شماره جایگاه را بفرست.")
                return
            pos = int(value)
            context.user_data["albumsummary_position"] = pos
            if waiting == "albumsummary:add_position":
                context.user_data["waiting"] = "albumsummary:add_title"
                await send_temporary_prompt(update.message, context, "نام آهنگ جدید را بفرست:")
            elif waiting == "albumsummary:delete_position":
                entries.pop(pos-1)
                context.user_data["waiting"] = None
                await show_album_summary_draft(update.message, context)
            else:
                context.user_data["waiting"] = "albumsummary:edit_title"
                await send_temporary_prompt(update.message, context, f"نام فعلی: {entries[pos-1]['title']}\nنام جدید را بفرست:")
            return
        if waiting == "albumsummary:add_title":
            context.user_data["albumsummary_new"] = {"title": value, "downloaded": False}
            context.user_data["waiting"] = "albumsummary:add_duration"
            await send_temporary_prompt(update.message, context, "مدت‌زمان آهنگ را به شکل دقیقه:ثانیه بفرست؛ مثال 3:21")
            return
        if waiting in {"albumsummary:add_duration", "albumsummary:edit_duration"}:
            m = re.fullmatch(r"(\d{1,3}):(\d{1,2})", value)
            if not m or int(m.group(2)) > 59:
                await send_temporary_prompt(update.message, context, "مدت‌زمان معتبر نیست. نمونه درست: 3:21")
                return
            seconds = int(m.group(1))*60 + int(m.group(2))
            if waiting == "albumsummary:add_duration":
                context.user_data["albumsummary_new"]["duration"] = seconds
                context.user_data["waiting"] = "albumsummary:add_artist"
                await send_temporary_prompt(update.message, context, "نام هنرمند یا هنرمندان را بفرست:")
            else:
                entries[context.user_data["albumsummary_position"]-1]["duration"] = seconds
                context.user_data["waiting"] = "albumsummary:edit_artist"
                await send_temporary_prompt(update.message, context, "نام هنرمندان را بفرست:")
            return
        if waiting == "albumsummary:add_artist":
            new = context.user_data.pop("albumsummary_new", {})
            new["artist"] = value
            new.setdefault("duration", 0)
            pos = context.user_data.pop("albumsummary_position")
            entries.insert(pos-1, new)
            context.user_data["waiting"] = None
            await show_album_summary_draft(update.message, context)
            return
        if waiting == "albumsummary:edit_title":
            entries[context.user_data["albumsummary_position"]-1]["title"] = value
            context.user_data["waiting"] = "albumsummary:edit_duration"
            await send_temporary_prompt(update.message, context, "مدت‌زمان جدید را به شکل دقیقه:ثانیه بفرست:")
            return
        if waiting == "albumsummary:edit_artist":
            entries[context.user_data["albumsummary_position"]-1]["artist"] = value
            context.user_data["waiting"] = None
            await show_album_summary_draft(update.message, context)
            return
    if waiting == "archive_manifest":
        import json
        try:
            payload = text.split("---DATA---", 1)[-1].strip()
            manifest = json.loads(payload)
            if manifest.get("format") != "archive-v1" or not isinstance(manifest.get("tracks"), list): raise ValueError()
            tracks = manifest["tracks"]
            if not tracks or len(tracks) > 1000: raise ValueError()
            context.user_data["archive"] = {"phase":"queue", "sources":{"source_a":[],"source_b":[]}, "queue":[dict(x, status="pending") for x in tracks], "cursor":0}
            context.user_data["waiting"] = "archive_target_artist"
            prompt_id = context.user_data.pop("archive_input_prompt_id", None)
            prompt_text = (
                f"✅ فهرست آهنگ دریافت شد: {len(tracks)} آهنگ\\n\\n"
                "نام هنرمند اصلی این آرشیو را وارد کن: "
                "این نام برای تشخیص Other Album استفاده می‌شود."
            )
            prompt_kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به منوی آرشیو", callback_data="arch:artist_back")]])
            if prompt_id:
                try:
                    await context.bot.edit_message_text(chat_id=update.effective_chat.id, message_id=prompt_id,
                        text=prompt_text, reply_markup=prompt_kb)
                except Exception:
                    await update.message.reply_text(prompt_text, reply_markup=prompt_kb)
            else:
                await update.message.reply_text(prompt_text, reply_markup=prompt_kb)
        except Exception:
            await update.message.reply_text("متن فهرست معتبر نیست. کل متن خروجی بررسی منابع را بدون تغییر ارسال کن.")
        return
    if waiting == "archive_target_artist":
        artist_name = re.sub(r"\s+", " ", text).strip()
        if not artist_name or len(artist_name) > 120:
            await update.message.reply_text("نام هنرمند معتبر نیست؛ دوباره وارد کن.")
            return
        context.user_data["archive_pending_target_artist"] = artist_name
        context.user_data["waiting"] = None
        prompt_id = context.user_data.pop("archive_artist_prompt_id", None)
        confirm_text = f"نام هنرمند انتخاب‌شده: «{artist_name}»\nآیا مطمئنی؟"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ مطمئنم", callback_data="arch:artist_confirm"),
             InlineKeyboardButton("✏️ اصلاح نام", callback_data="arch:artist_edit")],
            [InlineKeyboardButton("🔙 بازگشت", callback_data="arch:artist_back")],
        ])
        if prompt_id:
            try:
                await context.bot.edit_message_text(chat_id=update.effective_chat.id, message_id=prompt_id,
                    text=confirm_text, reply_markup=kb)
            except Exception:
                sent = await update.message.reply_text(confirm_text, reply_markup=kb)
                context.user_data["archive_artist_prompt_id"] = sent.message_id
        else:
            sent = await update.message.reply_text(confirm_text, reply_markup=kb)
            context.user_data["archive_artist_prompt_id"] = sent.message_id
        return
    if waiting == "scanner_threshold":
        try:
            value = float(text.strip().replace("٪", "").replace("%", "").replace(",", "."))
            if not 50 <= value <= 100:
                raise ValueError()
            save_scanner_threshold(update.effective_user.id, value)
            context.user_data["waiting"] = None
            await update.message.reply_text(
                f"✅ آستانه تشخیص تکراری روی {value:g}% ذخیره شد.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⚙️ تنظیمات اسکنر", callback_data="ascan:settings")],
                                                  [InlineKeyboardButton("🎧 منوی اسکنر", callback_data="ascan:menu")]])
            )
        except Exception:
            await update.message.reply_text("درصد معتبر نیست. عددی بین ۵۰ تا ۱۰۰ بفرست.")
        return

    if not waiting:
        return

    value = text
    if not value:
        await send_temporary_prompt(update.message, context, "مقدار خالی قابل ذخیره نیست.")
        return

    # Remove one exact artist name from the Artist tag across the active album.
    if waiting == "album_remove_artist_name":
        target = re.sub(r"\s+", " ", value).strip()
        if not target:
            await send_temporary_prompt(update.message, context, "نام آرتیست خالی است؛ دوباره بفرست.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")]]))
            return
        tracks = context.user_data.get("album_tracks", [])
        matches = []
        skipped = 0
        target_norm = normalize_name(target)
        for item in tracks:
            track_path = item.get("path")
            if not track_path or not os.path.isfile(track_path):
                skipped += 1
                continue
            artist_value = str(get_tags(track_path).get("artist", "") or "").strip()
            parts = split_artists(artist_value)
            if any(normalize_name(part) == target_norm for part in parts):
                matches.append({"index": item.get("index"), "path": track_path, "artist": artist_value})
        context.user_data["waiting"] = None
        if not matches:
            await update.message.reply_text(
                f"نام «{target}» در فیلد Artist هیچ‌کدام از ترک‌های قابل‌ویرایش پیدا نشد.\n"
                f"ترک‌های فاقد فایل دانلودشده: {skipped}"
            )
            return
        context.user_data["album_remove_artist_pending"] = {"name": target, "matches": matches, "skipped": skipped}
        await update.message.reply_text(
            f"🔎 نام «{target}» در {len(matches)} ترک از {len(tracks)} ترک پیدا شد.\n"
            f"در {skipped} ترک فایل قابل‌ویرایش در دسترس نیست.\n\n"
            "فقط همین نام از فیلد Artist حذف می‌شود و نام خواننده‌های دیگر باقی می‌ماند. تأیید می‌کنی؟",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ تأیید و حذف", callback_data="album:remove_artist_confirm")],
                [InlineKeyboardButton("❌ انصراف", callback_data="album:remove_artist_cancel")],
            ])
        )
        return

    if waiting == "album_selected_value":
        key = context.user_data.get("album_selected_key")
        selected = set(context.user_data.get("album_selected", []))
        tracks = [t for t in context.user_data.get("album_tracks", []) if t.get("index") in selected and t.get("path") and os.path.isfile(t["path"])]
        allowed = {"title", "artist", "albumartist", "album", "year", "track", "genre", "disc", "composer", "publisher", "comment", "lyrics"}
        if key not in allowed or not tracks:
            context.user_data["waiting"] = None
            await update.message.reply_text("انتخاب یا فیلد معتبر نیست.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")]]))
            return
        backups = []
        try:
            for item in tracks:
                track_path = item["path"]
                backup_path = track_path + ".v42bak"
                shutil.copy2(track_path, backup_path)
                backups.append((track_path, backup_path))
                set_tag(track_path, key, value)
            for _, backup_path in backups:
                if os.path.exists(backup_path): os.remove(backup_path)
        except Exception as exc:
            for track_path, backup_path in reversed(backups):
                if os.path.exists(backup_path):
                    shutil.copy2(backup_path, track_path)
                    os.remove(backup_path)
            context.user_data["waiting"] = None
            await update.message.reply_text(f"ویرایش گروهی انجام نشد و تغییرات برگشت داده شد: {exc}", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")]]))
            return
        context.user_data["waiting"] = None
        context.user_data.pop("album_selected_key", None)
        context.user_data["album_selected"] = []
        await update.message.reply_text(f"✅ فیلد {FIELDS.get(key, key)} روی {len(tracks)} ترک انتخاب‌شده اعمال شد.")
        await show_album_overview(update, context)
        return

    if waiting == "album_all_value":
        key = context.user_data.get("album_all_key")
        tracks = context.user_data.get("album_tracks", [])
        if key not in {"title", "artist", "albumartist", "album", "year", "track", "genre", "disc", "composer", "publisher", "comment", "lyrics"}:
            context.user_data["waiting"] = None
            await update.message.reply_text("فیلد انتخاب‌شده معتبر نیست.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")]]))
            return
        backups = []
        try:
            for item in tracks:
                track_path = item.get("path")
                if not track_path or not os.path.isfile(track_path):
                    raise RuntimeError("یکی از فایل‌های آلبوم پیدا نشد.")
                backup_path = track_path + ".v3bak"
                shutil.copy2(track_path, backup_path)
                backups.append((track_path, backup_path))
                set_tag(track_path, key, value)
            for _, backup_path in backups:
                if os.path.exists(backup_path): os.remove(backup_path)
        except Exception as exc:
            for track_path, backup_path in reversed(backups):
                if os.path.exists(backup_path):
                    shutil.copy2(backup_path, track_path)
                    os.remove(backup_path)
            context.user_data["waiting"] = None
            await update.message.reply_text(f"اعمال گروهی انجام نشد و تغییرات برگشت داده شد: {exc}", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")]]))
            return
        context.user_data["waiting"] = None
        context.user_data.pop("album_all_key", None)
        await update.message.reply_text(f"مقدار «{FIELDS.get(key, key)}» روی {len(tracks)} ترک اعمال شد. ✅")
        await show_album_overview(update, context)
        return

    if waiting == "albumtools_disc_value":
        if not value.isdigit() or not 1 <= int(value) <= 99:
            await send_temporary_prompt(update.message, context, "شماره دیسک باید عددی بین ۱ تا ۹۹ باشد.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ابزارهای آلبوم", callback_data="album:tools")]]))
            return
        tracks=context.user_data.get("album_tracks", [])
        backups=[]
        try:
            for item in tracks:
                path=item["path"]; backup=path+".v43bak"; shutil.copy2(path,backup); backups.append((path,backup)); set_tag(path,"disc",str(int(value)))
            for _,backup in backups:
                if os.path.exists(backup): os.remove(backup)
        except Exception as exc:
            for path,backup in reversed(backups):
                if os.path.exists(backup): shutil.copy2(backup,path); os.remove(backup)
            context.user_data["waiting"]=None
            await update.message.reply_text(f"تنظیم دیسک انجام نشد و تغییرات برگشت داده شد: {exc}")
            return
        context.user_data["waiting"]=None
        await update.message.reply_text(f"✅ شماره دیسک {len(tracks)} ترک روی {value} تنظیم شد.")
        await show_album_overview(update,context)
        return

    if waiting == "albumtools_renumber_start":
        if not value.isdigit() or not 1 <= int(value) <= 999:
            await send_temporary_prompt(update.message, context, "شماره شروع باید عددی بین ۱ تا ۹۹۹ باشد.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ابزارهای آلبوم", callback_data="album:tools")]]))
            return
        context.user_data["albumtools_renumber_start"] = int(value)
        context.user_data["waiting"] = None
        await update.message.reply_text(
            f"شماره‌گذاری از {int(value)} برای {len(context.user_data.get('album_tracks', []))} ترک انجام شود؟",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ تأیید شماره‌گذاری", callback_data="albumtools:renumber_confirm")], [InlineKeyboardButton("❌ لغو", callback_data="album:tools")]])
        )
        return

    if waiting == "albumtools_copy_fields":
        allowed = {"title", "artist", "album", "year", "genre", "albumartist", "composer", "publisher", "lyrics", "comment"}
        keys = [x.strip().casefold() for x in value.split(",") if x.strip()]
        aliases = {"album artist":"albumartist", "هنرمند":"artist", "ژانر":"genre", "آهنگساز":"composer", "ناشر":"publisher", "سال":"year", "عنوان":"title", "آلبوم":"album"}
        keys = [aliases.get(x, x) for x in keys]
        if not keys or any(k not in allowed for k in keys):
            await send_temporary_prompt(update.message, context, "فیلدهای مجاز: title, artist, album, year, genre, albumartist, composer, publisher, lyrics, comment")
            return
        context.user_data["albumtools_copy_keys"] = keys
        context.user_data["waiting"] = None
        await send_temporary_prompt(update.message, context, "شماره ترک مبدأ را بفرست (شماره‌ای که در فهرست آلبوم نمایش داده می‌شود):")
        context.user_data["waiting"] = "albumtools_copy_source"
        return

    if waiting == "albumtools_copy_source":
        if not value.isdigit() or not _album_track_by_index(context.user_data.get("album_tracks", []), int(value)):
            await send_temporary_prompt(update.message, context, "شماره ترک معتبر نیست. دوباره بفرست.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ابزارهای آلبوم", callback_data="album:tools")]]))
            return
        context.user_data["albumtools_copy_source"] = int(value)
        context.user_data["waiting"] = None
        context.user_data["album_selected"] = []
        await send_temporary_prompt(update.message, context, "حالا ترک‌های مقصد را انتخاب کن:", reply_markup=album_select_keyboard(context.user_data.get("album_tracks", []), set()))
        context.user_data["albumtools_copy_mode"] = True
        return

    if waiting == "album_cover":
        await send_temporary_prompt(
            update.message, context,
            "برای ادامه Album Mode ابتدا عکس کاور آلبوم را به‌صورت Photo یا فایل تصویر بفرست.",
            reply_markup=album_exit_keyboard(),
        )
        return

    # هنرمندان اصلی آلبوم
    if waiting == "album_main_artists":
        artists = [a.strip() for a in re.split(r"\s*(?:,|\n)\s*", value) if a.strip()]
        if not artists:
            await send_temporary_prompt(update.message, context, "حداقل یک نام هنرمند بفرست؛ هر آرتیست را در یک خط بنویس.")
            return
        context.user_data["album_main_artists_draft"] = artists
        context.user_data["waiting"] = None
        await send_temporary_prompt(
            update.message, context,
            "هنرمندان اصلی آلبوم:\n" + "\n".join(f"• {x}" for x in artists) + "\n\nتأیید کن یا اصلاحشان کن.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ تأیید آرتیست‌ها", callback_data="albumwizard:artists_ok")],
                [InlineKeyboardButton("✏️ اصلاح آرتیست‌ها", callback_data="albumwizard:artists_back")],
                [InlineKeyboardButton("❌ لغو", callback_data="albumwizard:cancel")],
            ])
        )
        return

    if waiting == "album_name":
        album_name = value.strip()
        if not album_name:
            await send_temporary_prompt(update.message, context, "نام آلبوم نمی‌تواند خالی باشد. دوباره بفرست.")
            return
        context.user_data["album_name_draft"] = album_name
        context.user_data["waiting"] = None
        await send_temporary_prompt(
            update.message, context,
            f"نام آلبوم: {album_name}\n\nتأیید کن یا برای اصلاح به مرحله آرتیست برگرد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ تأیید نام آلبوم", callback_data="albumwizard:name_ok")],
                [InlineKeyboardButton("🔙 بازگشت به آرتیست‌ها", callback_data="albumwizard:name_back")],
                [InlineKeyboardButton("❌ لغو", callback_data="albumwizard:cancel")],
            ])
        )
        return

    # تنظیم مقدار پیش‌فرض
    if waiting.startswith("setdefault:"):
        _, mode, key = waiting.split(":", 2)
        user_id = update.effective_user.id
        set_user_defaults(user_id, mode, key, value)
        context.user_data["waiting"] = None
        await update.message.reply_text(
            f"✅ پیش‌فرض `{escape_md(key)}` برای حالت `{escape_md(mode)}` ذخیره شد: `{escape_md(value)}`",
            parse_mode=ParseMode.MARKDOWN,
        )
        # Return to the defaults fields menu for this mode
        user_defaults = get_user_defaults(user_id)
        current = user_defaults[mode]
        text_lines = [f"⚙️ Current **{mode}** defaults:\n"]
        for k in DEFAULT_FIELD_ORDER:
            mstate = _default_mode(current, k)
            if mstate == "remove":
                state = "🗑 Remove"
            elif mstate == "keep":
                state = "⏸ Keep"
            else:
                state = f"✅ Apply `{escape_md(current.get(k, ''))}`"
            text_lines.append(f"• {FIELDS.get(k, k)}: {state}")
        text_lines.append("\nدکمه وضعیت را بزن تا بین Apply / Keep / Remove جابه‌جا شوی. دکمه ✏️ برای ویرایش مقدار Apply است.")
        await update.message.reply_text(
            "\n".join(text_lines),
            reply_markup=defaults_fields_keyboard(mode, current),
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    path = context.user_data.get("path")
    if not path or not os.path.exists(path):
        context.user_data["waiting"] = None
        return

    if waiting == "filename":
        context.user_data["filename"] = value
    elif waiting in MT_KEYS:
        set_tag(path, waiting, value)
    else:
        context.user_data["waiting"] = None
        return

    context.user_data["waiting"] = None
    await show_editor(
        update, context, is_album=context.user_data.get("editing_album_track", False)
    )


# ==================== دکمه‌های اینلاین ====================
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data or ""

    # ---------- Full Archive counter management ----------
    if isinstance(data, str) and data.startswith("facounts:"):
        uid = query.from_user.id if query.from_user else 0
        if not can_auto_forward(uid):
            await query.answer("اجازه مدیریت شمارنده‌ها را نداری.", show_alert=True)
            return
        await query.answer()
        channels = dynamic_af_channels(uid)
        if data == "facounts:close":
            context.user_data["waiting"] = None
            context.user_data.pop("facounts_selected_chat_id", None)
            context.user_data.pop("facounts_screen", None)
            await safe_delete_message(query.message)
            await query.message.chat.send_message("منوی اصلی", reply_markup=main_reply_keyboard())
            return
        if data == "facounts:menu":
            context.user_data["waiting"] = None
            context.user_data.pop("facounts_selected_chat_id", None)
            await safe_edit_message_text(
                query.message,
                full_archive_counter_menu_text(channels, uid),
                reply_markup=full_archive_counter_menu_keyboard(channels, uid),
            )
            context.user_data["facounts_screen"] = (query.message.chat_id, query.message.message_id)
            return
        if data.startswith("facounts:select:"):
            try:
                chat_id = int(data.rsplit(":", 1)[1])
            except (TypeError, ValueError):
                await query.answer("شناسه کانال نامعتبر است.", show_alert=True)
                return
            ch = next((x for x in channels if int(x.get("chat_id", 0)) == chat_id), None)
            if not ch:
                await safe_edit_message_text(
                    query.message, "این آرشیو دیگر در فهرست Dynamic AF وجود ندارد.",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="facounts:menu")]]),
                )
                return
            context.user_data["waiting"] = "full_archive_counter_template"
            context.user_data["facounts_selected_chat_id"] = chat_id
            context.user_data["facounts_screen"] = (query.message.chat_id, query.message.message_id)
            await safe_edit_message_text(
                query.message,
                f"📚 ثبت شمارنده آرشیو «{ch.get('artist')}»\n\n"
                "پیام اطلاعاتی فعلی همین کانال را فوروارد کن؛ اگر امکان فوروارد نداری، متن کاملش را کپی و ارسال کن.\n\n"
                "ربات تعداد آلبوم‌ها و موزیک‌ها را استخراج می‌کند و یک پیام مدیریتی در کانال می‌سازد.\n"
                "برای برگشت، دکمه زیر را بزن.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به فهرست", callback_data="facounts:menu")]]),
            )
            return
        return

    # ---------- Auto Caption management ----------
    if data.startswith("caption:"):
        uid = update.effective_user.id if update.effective_user else None
        if data == "caption:close":
            context.user_data["waiting"] = None
            await query.answer()
            await safe_edit_message_text(query.message, "منوی اصلی", reply_markup=None)
            await query.message.reply_text("منوی اصلی", reply_markup=main_reply_keyboard())
            return
        if data == "caption:menu":
            context.user_data["waiting"] = None
            context.user_data.pop("auto_caption_channel_id", None)
            await query.answer()
            await safe_edit_message_text(query.message, "📝 مدیریت کپشن خودکار\n\nنوع کانال را انتخاب کن:", reply_markup=auto_caption_menu_keyboard())
            return
        if data == "caption:main":
            context.user_data["waiting"] = "auto_caption_main"
            current = auto_caption_user(uid).get("main", DEFAULT_MAIN_CAPTION)
            await query.answer()
            await safe_edit_message_text(query.message, "🎵 کپشن کانال اصلی Playnist\n\nمتن HTML جدید را ارسال کن. برای لغو، «❌ لغو» را بزن.\n\nقالب فعلی:\n" + current, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="caption:menu")]]))
            return
        if data == "caption:fa":
            context.user_data["waiting"] = None
            context.user_data.pop("auto_caption_channel_id", None)
            await query.answer()
            await safe_edit_message_text(query.message, "📚 تنظیم کپشن کانال‌های فول آرشیو (FA)\n\nمی‌تونی یک قالب برای همه کانال‌ها تعیین کنی یا برای هر کانال قالب اختصاصی بسازی.", reply_markup=auto_caption_fa_keyboard(uid))
            return
        if data == "caption:fa_all":
            context.user_data["waiting"] = "auto_caption_fa_all"
            current = auto_caption_user(uid).get("fa_default", DEFAULT_FA_CAPTION)
            await query.answer()
            await safe_edit_message_text(query.message, "🌐 قالب عمومی تمام کانال‌های FA\n\nمتن HTML جدید را ارسال کن. برای لغو، «❌ لغو» را بزن.\n\nقالب فعلی:\n" + current, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="caption:fa")]]))
            return
        if data == "caption:fa_one":
            channels = dynamic_af_channels(uid)
            await query.answer()
            if not channels:
                await safe_edit_message_text(query.message, "هنوز آرشیوی در Dynamic AF ثبت نشده است.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="caption:fa")]]))
            else:
                await safe_edit_message_text(query.message, "🎯 کانال موردنظر را برای تنظیم کپشن اختصاصی انتخاب کن:", reply_markup=auto_caption_channel_keyboard(uid))
            return
        if data.startswith("caption:ch:"):
            try:
                cid = int(data.split(":")[-1])
            except ValueError:
                await query.answer("شناسه کانال نامعتبر است.", show_alert=True)
                return
            ch = next((x for x in dynamic_af_channels(uid) if int(x.get("chat_id", 0)) == cid), None)
            if not ch:
                await query.answer("این آرشیو دیگر در Dynamic AF ثبت نیست.", show_alert=True)
                return
            context.user_data["waiting"] = "auto_caption_fa_channel"
            context.user_data["auto_caption_channel_id"] = cid
            current = (auto_caption_user(uid).get("fa_channels") or {}).get(str(cid), auto_caption_user(uid).get("fa_default", DEFAULT_FA_CAPTION))
            await query.answer()
            await safe_edit_message_text(query.message, f"🎵 کپشن اختصاصی «{ch.get('artist')}»\n\nمتن HTML جدید را ارسال کن. برای لغو، «❌ لغو» را بزن.\n\nقالب فعلی:\n{current}", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="caption:fa")]]))
            return
        await query.answer()
        return

    # Defer answer for handlers that may need show_alert (add/replace/delete).
    # Telegram allows only one answerCallbackQuery per callback.
    needs_deferred_answer = isinstance(data, str) and data.startswith(("add:", "replace:", "delete:", "dynamicaf:"))
    if not needs_deferred_answer:
        try:
            await query.answer()
        except TelegramError as callback_error:
            print("Callback acknowledgement warning:", repr(callback_error))
    path = context.user_data.get("path")

    # ---------- Dynamic Auto Forward archive management ----------
    if isinstance(data, str) and data.startswith("dynamicaf:"):
        uid = update.effective_user.id if update.effective_user else 0
        if not can_auto_forward(uid):
            await query.answer("اجازه مدیریت Dynamic AF را نداری.", show_alert=True)
            return
        if data.startswith("dynamicaf:askdel:"):
            await query.answer()
            try:
                chat_id = int(data.rsplit(":", 1)[1])
            except ValueError:
                await query.answer("شناسه آرشیو نامعتبر است.", show_alert=True)
                return
            entry = next((x for x in dynamic_af_channels(uid) if int(x.get("chat_id", 0)) == chat_id), None)
            if not entry:
                await query.answer("این آرشیو قبلاً حذف شده است.", show_alert=True)
                return
            await safe_edit_message_text(
                query.message,
                f"⚠️ آرشیو «{entry.get('artist', 'نامشخص')}» از فهرست Dynamic AF حذف شود؟",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🗑 بله، حذف شود", callback_data=f"dynamicaf:delete:{chat_id}")],
                    [InlineKeyboardButton("↩️ انصراف", callback_data="dynamicaf:menu")],
                ]),
            )
            return
        if data.startswith("dynamicaf:delete:"):
            try:
                chat_id = int(data.rsplit(":", 1)[1])
            except ValueError:
                await query.answer("شناسه آرشیو نامعتبر است.", show_alert=True)
                return
            store = load_dynamic_af_data()
            entries = store.get(str(uid), [])
            kept = [x for x in entries if int(x.get("chat_id", 0)) != chat_id]
            if len(kept) == len(entries):
                await query.answer("این آرشیو دیگر در فهرست نیست.", show_alert=True)
            else:
                store[str(uid)] = kept
                save_dynamic_af_data(store)
                caption_store = load_auto_captions()
                user_caption = caption_store.get(str(uid), {})
                if isinstance(user_caption, dict):
                    (user_caption.get("fa_channels") or {}).pop(str(chat_id), None)
                    save_auto_captions(caption_store)
                await query.answer("آرشیو حذف شد.")
            channels = dynamic_af_channels(uid)
            await safe_edit_message_text(
                query.message,
                dynamic_af_management_text(channels),
                reply_markup=dynamic_af_management_keyboard(channels),
            )
            return
        if data == "dynamicaf:menu":
            await query.answer()
            channels = dynamic_af_channels(uid)
            await safe_edit_message_text(
                query.message,
                dynamic_af_management_text(channels),
                reply_markup=dynamic_af_management_keyboard(channels),
            )
            return

    # ---------- Artist Mapping + Poster UI ----------
    if isinstance(data, str) and data.startswith("artistmap:"):
        uid = update.effective_user.id if update.effective_user else 0
        rows = load_artist_mappings(uid)
        if data == "artistmap:menu":
            context.user_data["waiting"] = None
            context.user_data.pop("artistmap_pending", None)
            await safe_edit_message_text(
                query.message, artist_mapping_menu_text(rows),
                reply_markup=artist_mapping_keyboard(rows),
            )
            return
        if data.startswith("artistmap:noop:"):
            return
        if data == "artistmap:add":
            context.user_data["waiting"] = "artistmap_aliases"
            context.user_data["artistmap_pending"] = {"mode": "add"}
            context.user_data["artistmap_screen"] = (query.message.chat_id, query.message.message_id)
            await safe_edit_message_text(
                query.message,
                "➕ افزودن Artist Mapping\n\nنام‌های جایگزین را بفرست؛ هر نام را در یک خط جداگانه بنویس. می‌توانی نام‌ها را با کاما هم جدا کنی.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="artistmap:menu")]]),
            )
            return
        if data.startswith("artistmap:edit:"):
            try:
                idx = int(data.rsplit(":", 1)[1])
                old_rule = rows[idx]
            except Exception:
                await safe_edit_message_text(query.message, "این قانون دیگر وجود ندارد.",
                    reply_markup=artist_mapping_keyboard(rows))
                return
            context.user_data["waiting"] = "artistmap_aliases"
            context.user_data["artistmap_pending"] = {"mode": "edit", "index": idx}
            context.user_data["artistmap_screen"] = (query.message.chat_id, query.message.message_id)
            await safe_edit_message_text(
                query.message,
                f"✏️ ویرایش قانون\n\nنام جایگزین فعلی: {old_rule.get('alias')}\nنام اصلی فعلی: {old_rule.get('canonical')}\n\nنام جایگزین جدید را بفرست:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="artistmap:menu")]]),
            )
            return
        if data.startswith("artistmap:delete:"):
            try:
                idx = int(data.rsplit(":", 1)[1])
                removed = rows.pop(idx)
                save_artist_mappings(uid, rows)
                await safe_edit_message_text(
                    query.message,
                    f"🗑 قانون «{removed.get('alias')}» حذف شد.\n\n" + artist_mapping_menu_text(rows),
                    reply_markup=artist_mapping_keyboard(rows),
                )
            except Exception:
                await safe_edit_message_text(query.message, "حذف این قانون انجام نشد.",
                    reply_markup=artist_mapping_keyboard(rows))
            return
        if data == "artistmap:aliases_ok":
            pending = context.user_data.get("artistmap_pending") or {}
            aliases = pending.get("aliases") or []
            if not aliases:
                await safe_edit_message_text(query.message, "ابتدا نام جایگزین را وارد کن.",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="artistmap:menu")]]))
                return
            context.user_data["waiting"] = "artistmap_canonical"
            await safe_edit_message_text(
                query.message,
                "نام‌های ورودی:\n" + "\n".join(f"• {x}" for x in aliases) +
                "\n\nاین نام‌ها را به چه نام واحدی تبدیل کنم؟",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 اصلاح نام‌های ورودی", callback_data="artistmap:back_aliases")]]),
            )
            return
        if data == "artistmap:back_aliases":
            context.user_data["waiting"] = "artistmap_aliases"
            pending = context.user_data.get("artistmap_pending") or {}
            context.user_data["artistmap_pending"] = pending
            await safe_edit_message_text(
                query.message, "نام‌های جایگزین را دوباره بفرست؛ هر نام در یک خط.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به مدیریت", callback_data="artistmap:menu")]]),
            )
            return
        return

    if isinstance(data, str) and data.startswith("poster:"):
        if data == "poster:close":
            waiting_now = context.user_data.get("waiting")
            if isinstance(waiting_now, str) and waiting_now.startswith("poster_"):
                context.user_data["waiting"] = None
            context.user_data.pop("poster_session", None)
            context.user_data.pop("poster_screen", None)
            await safe_edit_message_text(query.message, "فرایند پوستر بسته شد.", reply_markup=None)
            return

    # ---------- Archive Roulette (v8.3.2) ----------
    if isinstance(data, str) and data.startswith("arou:"):
        uid = update.effective_user.id
        store = get_roulette_store()
        try:
            if data == "arou:noop":
                return
            if data == "arou:menu":
                context.user_data["waiting"] = None
                await roulette_edit(query, "🎡 گردونه آرتیست‌ها", archive_roulette_keyboard())
                return

            if data == "arou:add":
                context.user_data["waiting"] = "archive_roulette_add"
                context.user_data.pop("archive_roulette_add_pending", None)
                try:
                    await query.message.delete()
                except TelegramError:
                    pass
                prompt = await context.bot.send_message(
                    chat_id=uid,
                    text="➕ افزودن آرتیست\n\nنام یک یا چند آرتیست را بفرست. برای افزودن چند نفر، هر نام را در یک خط بنویس.\nپس از بررسی فهرست، دکمهٔ افزودن یا لغو را از پایین صفحه انتخاب کن.",
                    reply_markup=roulette_add_action_keyboard(False),
                )
                context.user_data["arou_screen_chat_id"] = prompt.chat_id
                context.user_data["arou_screen_message_id"] = prompt.message_id
                return

            if data == "arou:archived_add":
                await roulette_hide_add_keyboard(context, uid)
                context.user_data["waiting"] = "archive_roulette_archived_add"
                context.user_data.pop("archive_roulette_add_pending", None)
                await roulette_edit(
                    query,
                    "➕ افزودن آرتیست به آرشیوشده‌ها\n\nنام یک یا چند آرتیست را بفرست. هر نام را در یک خط بنویس.",
                    InlineKeyboardMarkup([[InlineKeyboardButton("❌ لغو", callback_data="arou:archived_add_cancel")]])
                )
                context.user_data["arou_screen_chat_id"] = query.message.chat_id
                context.user_data["arou_screen_message_id"] = query.message.message_id
                return

            if data == "arou:archived_add_cancel":
                context.user_data["waiting"] = None
                context.user_data.pop("archive_roulette_add_pending", None)
                context.user_data.pop("archive_roulette_move_pending", None)
                current = store.load(uid)
                items = [a for a in current["artists"] if a["status"] == "archived"]
                await roulette_edit(query, f"🏁 آرشیوشده‌ها ({len(items)})", roulette_list_keyboard(items, "archived", 0))
                return

            if data == "arou:archived_delete_type":
                await roulette_hide_add_keyboard(context, uid)
                context.user_data["waiting"] = "archive_roulette_archived_delete_name"
                await roulette_edit(
                    query,
                    "⌨️ نام دقیق آرتیستی را که می‌خواهی از آرشیوشده‌ها حذف کنی بفرست.",
                    InlineKeyboardMarkup([[InlineKeyboardButton("❌ لغو", callback_data="arou:archived_delete_cancel")]])
                )
                context.user_data["arou_screen_chat_id"] = query.message.chat_id
                context.user_data["arou_screen_message_id"] = query.message.message_id
                return

            if data.startswith("arou:archived_delete:"):
                artist_id = data.rsplit(":", 1)[1]
                current = store.load(uid)
                target = next((a for a in current["artists"] if a["id"] == artist_id and a["status"] == "archived"), None)
                if not target:
                    await query.answer("این آرتیست در آرشیوشده‌ها پیدا نشد.", show_alert=True)
                    return
                context.user_data["archive_roulette_archived_delete_pending"] = artist_id
                await roulette_edit(
                    query,
                    f"⚠️ آرتیست «{target['name']}» از آرشیوشده‌ها حذف شود؟",
                    roulette_archived_confirm_keyboard()
                )
                return

            if data == "arou:archived_delete_confirm":
                artist_id = context.user_data.pop("archive_roulette_archived_delete_pending", None)
                if not artist_id:
                    await roulette_edit(query, "درخواست حذف معتبر نیست.", archive_roulette_keyboard())
                    return
                current = store.load(uid)
                target = next((a for a in current["artists"] if a["id"] == artist_id and a["status"] == "archived"), None)
                if not target:
                    await roulette_edit(query, "این آرتیست دیگر در آرشیوشده‌ها نیست.", archive_roulette_keyboard())
                    return
                store.delete_artist(uid, artist_id)
                updated = store.load(uid)
                items = [a for a in updated["artists"] if a["status"] == "archived"]
                await roulette_edit(query, f"✅ «{target['name']}» حذف شد.\n\n🏁 آرشیوشده‌ها ({len(items)})", roulette_list_keyboard(items, "archived", 0))
                return

            if data == "arou:archived_delete_cancel":
                context.user_data.pop("archive_roulette_archived_delete_pending", None)
                context.user_data["waiting"] = None
                current = store.load(uid)
                items = [a for a in current["artists"] if a["status"] == "archived"]
                await roulette_edit(query, f"🏁 آرشیوشده‌ها ({len(items)})", roulette_list_keyboard(items, "archived", 0))
                return

            if data == "arou:add_cancel":
                context.user_data["waiting"] = None
                context.user_data.pop("archive_roulette_add_pending", None)
                context.user_data.pop("archive_roulette_move_pending", None)
                await roulette_delete_saved_screen(context, context.user_data)
                await roulette_hide_add_keyboard(context, uid)
                menu = await context.bot.send_message(uid, "🎡 گردونه آرتیست‌ها", reply_markup=archive_roulette_keyboard())
                context.user_data["arou_screen_chat_id"] = menu.chat_id
                context.user_data["arou_screen_message_id"] = menu.message_id
                return

            if data == "arou:manage" or data.startswith("arou:managepage:"):
                page = int(data.rsplit(":", 1)[1]) if data.startswith("arou:managepage:") else 0
                current = store.load(uid)
                body = (
                    f"🧰 مدیریت آرتیست‌ها\nتعداد کل: {len(current['artists'])}\n"
                    f"فعال: {sum(a['status']=='active' for a in current['artists'])}\n"
                    f"خارج‌شده: {sum(a['status']=='removed' for a in current['artists'])}\n"
                    f"آرشیوشده: {sum(a['status']=='archived' for a in current['artists'])}\n\n"
                    "برای حذف دائمی، روی نام آرتیست بزن."
                )
                await roulette_edit(query, body, roulette_manage_keyboard(current["artists"], page))
                return

            if data.startswith("arou:listpage:"):
                _, _, status, page_text = data.split(":", 3)
                page = int(page_text)
            elif data.startswith("arou:list:"):
                status = data.rsplit(":", 1)[1]
                page = 0
            else:
                status = None
                page = 0
            if status is not None:
                if status not in archive_roulette.STATUSES:
                    await query.answer("فهرست نامعتبر است.", show_alert=True)
                    return
                current = store.load(uid)
                items = [a for a in current["artists"] if a["status"] == status]
                title = {"active":"🟢 آرتیست‌های فعال","removed":"🚫 آرتیست‌های خارج‌شده","archived":"🏁 آرتیست‌های آرشیوشده"}[status]
                body = "\n".join(f"{i+1+page*20}. {a['name']}" for i,a in enumerate(items[page*20:(page+1)*20])) or "این فهرست خالی است."
                await roulette_edit(query, f"{title} ({len(items)})\nصفحه {page+1}\n\n{body}", roulette_list_keyboard(items, status, page))
                return

            if data == "arou:history":
                current = store.load(uid)
                rows = current["history"][-50:]
                body = "\n".join(
                    f"{len(current['history'])-len(rows)+i+1}. {r.get('artist_name','—')} — "
                    f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(int(r.get('selected_at',0))))}"
                    for i, r in enumerate(rows)
                )
                keyboard = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🗑 پاک کردن تاریخچه", callback_data="arou:history_clear")],
                    [InlineKeyboardButton("🔙 بازگشت به گردونه", callback_data="arou:menu")],
                ])
                await roulette_edit(query, "📜 تاریخچهٔ چرخش‌ها\n\n" + (body or "هنوز انتخابی ثبت نشده."), keyboard)
                return

            if data == "arou:history_clear":
                await roulette_edit(
                    query, "⚠️ آیا مطمئنی تمام تاریخچهٔ چرخش‌ها پاک شود؟\n\nاین کار فهرست آرتیست‌ها و وضعیت آن‌ها را تغییر نمی‌دهد.",
                    InlineKeyboardMarkup([
                        [InlineKeyboardButton("✅ بله، پاک کن", callback_data="arou:history_clear_confirm")],
                        [InlineKeyboardButton("❌ خیر، لغو", callback_data="arou:history_clear_cancel")],
                    ])
                )
                return

            if data == "arou:history_clear_cancel":
                current = store.load(uid)
                rows = current["history"][-50:]
                body = "\n".join(
                    f"{len(current['history'])-len(rows)+i+1}. {r.get('artist_name','—')} — "
                    f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(int(r.get('selected_at',0))))}"
                    for i, r in enumerate(rows)
                )
                await roulette_edit(query, "📜 تاریخچهٔ چرخش‌ها\n\n" + (body or "هنوز انتخابی ثبت نشده."),
                    InlineKeyboardMarkup([
                        [InlineKeyboardButton("🗑 پاک کردن تاریخچه", callback_data="arou:history_clear")],
                        [InlineKeyboardButton("🔙 بازگشت به گردونه", callback_data="arou:menu")],
                    ]))
                return

            if data == "arou:history_clear_confirm":
                store.clear_history(uid)
                await roulette_edit(query, "🗑 تاریخچه با موفقیت پاک شد.", archive_roulette_keyboard())
                return

            if data == "arou:spin":
                current = store.load(uid)
                if not any(a["status"] == "active" for a in current["artists"]):
                    await roulette_edit(query, "گردونه هنوز آرتیست فعالی ندارد. ابتدا آرتیست اضافه کن.", archive_roulette_keyboard())
                    return
                # Commit the real random result first; the animation must land on this exact artist.
                result = store.spin(uid)
                artist = result["artist"]
                active_names = [a["name"] for a in result["data"]["artists"] if a["status"] == "active"]
                frames = []
                for i in range(13):
                    if active_names:
                        frames.append(active_names[(i * 7 + i * i) % len(active_names)])
                if frames:
                    frames[-1] = artist["name"]
                await roulette_edit(query, "🎡 گردونه آرتیست‌ها\n\nآماده‌ای؟", None)
                total_steps = len(frames)
                for i, name in enumerate(frames):
                    # Ease-out timing: fast at first, gradually slower near the stop.
                    delay = 0.20 + (i / max(1, total_steps - 1)) ** 2 * 0.95
                    await asyncio.sleep(delay)
                    try:
                        await query.message.edit_text(
                            f"🎡 گردونه در حال چرخش است...\n\n"
                            f"✨ {escape_md(name)} ✨\n\n"
                            f"{'🔹' * (1 + (i % 4))}",
                            parse_mode=ParseMode.MARKDOWN
                        )
                    except TelegramError:
                        pass
                await query.message.edit_text(
                    f"🎉 نتیجهٔ گردونه\n\n🏆 **{escape_md(artist['name'])}**\n\n"
                    f"آرتیست‌های فعال: {sum(a['status']=='active' for a in result['data']['artists'])}",
                    parse_mode=ParseMode.MARKDOWN,
                    reply_markup=roulette_result_keyboard(artist["id"]),
                )
                # Auto-backup is intentionally deferred until the artist's status is decided.
                return

            if data.startswith("arou:status:"):
                _, _, status, artist_id = data.split(":", 3)
                item = store.set_status(uid, artist_id, status)
                label = {"active":"در گردونه باقی ماند","removed":"از گردونه خارج شد","archived":"به‌عنوان تکمیل‌شده ثبت شد"}[status]
                await roulette_edit(query, f"✅ {item['name']} {label}.", archive_roulette_keyboard())
                try:
                    await send_roulette_backup(uid, context, "auto")
                except Exception as backup_exc:
                    print("Archive Roulette auto-backup delivery failed:", repr(backup_exc))
                    await context.bot.send_message(chat_id=uid, text="⚠️ تغییر وضعیت ثبت شد، اما ارسال بکاپ خودکار ناموفق بود. از گزینهٔ بکاپ دستی استفاده کن.")
                return

            if data.startswith("arou:delete:"):
                artist_id = data.rsplit(":",1)[1]
                context.user_data["archive_roulette_delete_pending"] = artist_id
                current = store.load(uid)
                target = next((a for a in current["artists"] if a["id"] == artist_id), None)
                if not target:
                    await roulette_edit(query, "آرتیست پیدا نشد؛ فهرست را دوباره باز کن.", archive_roulette_keyboard())
                    return
                await roulette_edit(
                    query, f"⚠️ آیا مطمئنی «{target['name']}» به‌طور دائمی از فهرست اصلی حذف شود؟",
                    InlineKeyboardMarkup([
                        [InlineKeyboardButton("🗑 بله، حذف دائمی", callback_data="arou:delete_confirm")],
                        [InlineKeyboardButton("❌ لغو", callback_data="arou:delete_cancel")],
                    ])
                )
                return

            if data == "arou:delete_cancel":
                context.user_data.pop("archive_roulette_delete_pending", None)
                await roulette_edit(query, "حذف لغو شد.", archive_roulette_keyboard())
                return
            if data == "arou:delete_confirm":
                artist_id = context.user_data.pop("archive_roulette_delete_pending", None)
                if not artist_id:
                    await roulette_edit(query, "درخواست حذف معتبر نیست.", archive_roulette_keyboard())
                    return
                store.delete_artist(uid, artist_id)
                await roulette_edit(query, "🗑 آرتیست از فهرست اصلی حذف شد.", archive_roulette_keyboard())
                return

            if data == "arou:backup":
                try:
                    await send_roulette_backup(uid, context, "manual")
                    await roulette_edit(query, "✅ فایل بکاپ دستی ارسال شد.", archive_roulette_keyboard())
                except Exception as exc:
                    print("Archive Roulette manual backup failed:", repr(exc))
                    await roulette_edit(query, "❌ ساخت یا ارسال بکاپ ناموفق بود. دوباره تلاش کن.", archive_roulette_keyboard())
                return

            if data == "arou:restore":
                context.user_data["waiting"] = "archive_roulette_restore_file"
                context.user_data["arou_screen_chat_id"] = query.message.chat_id
                context.user_data["arou_screen_message_id"] = query.message.message_id
                await roulette_edit(query, "📥 فایل بکاپ JSON گردونه را به‌صورت Document بفرست. اطلاعات فعلی تا زمان تأیید تغییر نمی‌کند.",
                    InlineKeyboardMarkup([[InlineKeyboardButton("❌ لغو", callback_data="arou:restore_cancel")]]))
                return

            if data == "arou:restore_cancel":
                context.user_data["waiting"] = None
                context.user_data.pop("archive_roulette_restore_pending", None)
                await roulette_edit(query, "بازیابی لغو شد؛ اطلاعات فعلی بدون تغییر باقی ماند.", archive_roulette_keyboard())
                return

            if data == "arou:restore_confirm":
                payload = context.user_data.pop("archive_roulette_restore_pending", None)
                if not payload:
                    await roulette_edit(query, "فایل آمادهٔ بازیابی پیدا نشد. دوباره فایل را ارسال کن.", archive_roulette_keyboard())
                    return
                try:
                    await send_roulette_backup(uid, context, "before_restore")
                except Exception as exc:
                    print("Archive Roulette rollback backup delivery failed:", repr(exc))
                    await roulette_edit(query, "❌ نتوانستم بکاپ اضطراری از وضعیت فعلی بفرستم؛ بازیابی برای ایمنی انجام نشد.", archive_roulette_keyboard())
                    return
                store.import_payload(uid, payload)
                await roulette_edit(query, "✅ اطلاعات گردونه با موفقیت بازیابی شد.", archive_roulette_keyboard())
                return

        except archive_roulette.RouletteError as exc:
            await roulette_edit(query, f"❌ {exc}", archive_roulette_keyboard())
        except Exception as exc:
            print("Archive Roulette callback error:", repr(exc))
            await roulette_edit(query, "❌ عملیات گردونه ناموفق بود. اطلاعات ذخیره‌شده تغییر داده نشد.", archive_roulette_keyboard())
        return

    # ---------- Multi-source music research (v8.2.0) ----------
    if data == "internet:start":
        if not path or not os.path.isfile(path):
            await query.message.reply_text("Audio file is not available.")
            return
        tags = get_tags(path)
        title = tags.get("title", "")
        artist = tags.get("artist", "")
        album = tags.get("album", "")
        if title == "—" or not title:
            title = Path(context.user_data.get("filename", "")).stem
        if artist == "—":
            artist = ""
        if album == "—":
            album = ""
        if not (title or artist):
            await query.message.reply_text("Song title or artist is required for research.")
            return
        status = await query.message.reply_text(
            "🔎 Researching music databases…\n"
            "Checking free sources: Deezer, MusicBrainz, Cover Art Archive\n"
            "(optional: Discogs / Spotify / AI if configured).\n"
            "Lyrics will be looked up independently after you pick a match."
        )
        # Remember message ids so Cancel can clean them up
        context.user_data["internet_msg_ids"] = [status.message_id]
        try:
            results = await asyncio.to_thread(
                internet_lookup.research_music, title, artist, album
            )
        except Exception as exc:
            print("Free music research error:", repr(exc))
            try:
                await status.edit_text(
                    "Research services are temporarily unavailable. No tags were changed."
                )
            except Exception:
                pass
            return
        if not results:
            try:
                await status.edit_text(
                    "No reliable match was found in the available free sources. No tags were changed."
                )
            except Exception:
                pass
            return
        context.user_data["internet_candidates"] = results
        rows = []
        for index, item in enumerate(results):
            label = (
                f"{item.get('title') or 'Unknown'} — "
                f"{item.get('artist') or 'Unknown artist'} "
                f"({item.get('confidence', 'Unverified')})"
            )
            rows.append([InlineKeyboardButton(label[:60], callback_data=f"internet:select:{index}")])
        rows.append([InlineKeyboardButton("❌ Cancel", callback_data="internet:cancel")])
        first = results[0]
        lines = [
            "🔎 MUSIC RESEARCH RESULTS",
            "",
            "━━━━━━━━━━━━━━━━━━",
            "",
            f"🎵 Title: {first.get('title') or '—'}",
            f"👤 Artist: {first.get('artist') or '—'}",
            f"💿 Album: {first.get('album') or 'Not found'}",
            f"📚 Sources: {first.get('source_text') or '—'}",
            f"🎯 Match Confidence: {first.get('confidence') or 'Unverified'}",
            f"🧠 AI Analysis: {first.get('ai_analysis') or 'Not configured'}",
            "",
            "━━━━━━━━━━━━━━━━━━",
            "",
            "Choose the correct version:",
        ]
        caption = "\n".join(lines)
        keyboard = InlineKeyboardMarkup(rows)
        sent = None
        try:
            if first.get("cover_url"):
                sent = await query.message.reply_photo(
                    photo=first["cover_url"], caption=caption[:1024], reply_markup=keyboard
                )
                try:
                    await status.delete()
                except Exception:
                    pass
            else:
                await status.edit_text(caption, reply_markup=keyboard)
                sent = status
        except Exception:
            try:
                await status.edit_text(caption, reply_markup=keyboard)
                sent = status
            except Exception:
                sent = await query.message.reply_text(caption, reply_markup=keyboard)
        if sent is not None:
            ids = context.user_data.setdefault("internet_msg_ids", [])
            if sent.message_id not in ids:
                ids.append(sent.message_id)
        return

    if data.startswith("internet:select:"):
        try:
            candidate_index = int(data.rsplit(":", 1)[1])
            candidates = context.user_data.get("internet_candidates") or []
            if candidate_index < 0 or candidate_index >= len(candidates):
                raise ValueError("candidate index out of range")
            candidate = candidates[candidate_index]
        except (ValueError, TypeError, IndexError):
            await query.answer("Invalid result. Search again.", show_alert=True)
            return
        await query.answer("Checking selected result…")
        status = await query.message.reply_text(
            "⏳ Checking album details, genre, track number, artwork and lyrics…"
        )
        ids = context.user_data.setdefault("internet_msg_ids", [])
        ids.append(status.message_id)
        try:
            song = await asyncio.to_thread(internet_lookup.enrich_selected, candidate)
        except Exception as exc:
            print("Selected music result enrichment warning:", repr(exc))
            song = dict(candidate)
        # Independent lyrics lookup — never blocks metadata
        duration = None
        try:
            if path and os.path.isfile(path):
                duration = float(MP3(path).info.length)
        except Exception:
            duration = None
        try:
            lyrics_info = await asyncio.to_thread(
                internet_lookup.fetch_lyrics,
                song.get("title") or candidate.get("title") or "",
                song.get("artist") or candidate.get("artist") or "",
                song.get("album") or candidate.get("album") or "",
                duration,
            )
        except Exception as exc:
            print("Lyrics lookup warning:", repr(exc))
            lyrics_info = {
                "status": "error",
                "lyrics": "",
                "source": "LRCLIB",
                "confidence": "—",
                "match_title": "",
                "match_artist": "",
                "match_album": "",
                "link": "",
                "message": f"Lyrics service unavailable ({type(exc).__name__}).",
            }
        song["lyrics_info"] = lyrics_info
        pending = {
            "title": song.get("title", ""),
            "artist": song.get("artist", ""),
            "album": song.get("album", ""),
            "albumartist": song.get("albumartist", ""),
            "year": song.get("year", ""),
            "genre": song.get("genre", ""),
            "track": song.get("track", ""),
            "cover": song.get("cover_url", ""),
            "cover_url": song.get("cover_url", ""),
            "sources": song.get("sources", []),
            "source_text": song.get("source_text", ""),
            "confidence": song.get("confidence", ""),
            "ai_analysis": song.get("ai_analysis", "Not configured"),
            "field_sources": song.get("field_sources", {}),
            "lyrics_info": lyrics_info,
            "selected": [
                key for key in (
                    "cover", "title", "artist", "album", "albumartist",
                    "year", "genre", "track"
                ) if song.get("cover_url" if key == "cover" else key)
            ],
        }
        context.user_data["internet_pending"] = pending
        text = internet_lookup.format_research_result(song, pending)
        try:
            await status.delete()
            if status.message_id in ids:
                ids.remove(status.message_id)
        except Exception:
            pass
        sent = None
        try:
            if song.get("cover_url"):
                sent = await query.message.reply_photo(
                    photo=song["cover_url"], caption=text[:1024],
                    reply_markup=internet_review_keyboard(pending)
                )
            else:
                sent = await query.message.reply_text(
                    text, reply_markup=internet_review_keyboard(pending)
                )
        except Exception:
            sent = await query.message.reply_text(
                text, reply_markup=internet_review_keyboard(pending)
            )
        if sent is not None:
            ids.append(sent.message_id)
        return

    if data.startswith("internet:toggle:"):
        pending = context.user_data.get("internet_pending") or {}
        key = data.rsplit(":", 1)[1]
        if key not in ("cover", "title", "artist", "album", "albumartist", "year", "genre", "track") or not pending.get(key):
            await query.answer("این مقدار در نتیجه موجود نیست.", show_alert=True)
            return
        selected = set(pending.get("selected") or [])
        if key in selected:
            selected.remove(key)
        else:
            selected.add(key)
        pending["selected"] = list(selected)
        context.user_data["internet_pending"] = pending
        try:
            await query.message.edit_reply_markup(reply_markup=internet_review_keyboard(pending))
        except Exception:
            pass
        return

    if data == "internet:paste_lyrics":
        if not path or not os.path.isfile(path):
            await query.message.reply_text("فایل آهنگ در دسترس نیست.")
            return
        pending = context.user_data.get("internet_pending") or {}
        lyrics_info = pending.get("lyrics_info") or {}
        lyrics_text = (lyrics_info.get("lyrics") or "").strip()
        if lyrics_info.get("status") != "found" or not lyrics_text:
            await query.answer("No permitted lyrics available to paste.", show_alert=True)
            return
        # Backup cover so we can guarantee APIC is preserved after the lyrics write
        cover_backup = context.user_data.get("original_cover")
        if cover_backup is None:
            try:
                cover_backup = get_cover(path)
            except Exception:
                cover_backup = None
        try:
            set_tag(path, "lyrics", lyrics_text)
            # Ensure APIC was not disturbed by the music_tag rewrite
            if cover_backup:
                restore_cover_from_backup(path, cover_backup)
            await query.answer("Lyrics saved to MP3 tag.")
            await query.message.reply_text(
                "✅ Lyrics pasted into the MP3 Lyrics tag.\n"
                "Other tags and cover art were left unchanged."
            )
        except Exception as exc:
            print("Paste lyrics error:", repr(exc))
            await query.answer("Failed to write lyrics tag.", show_alert=True)
            await query.message.reply_text(f"❌ Could not write Lyrics tag: {type(exc).__name__}")
        return

    if data in ("internet:apply", "internet:all"):
        if not path or not os.path.isfile(path):
            await query.message.reply_text("فایل آهنگ در دسترس نیست.")
            return
        pending = context.user_data.get("internet_pending") or {}
        available = ("cover", "title", "artist", "album", "albumartist", "year", "genre", "track")
        selected = [key for key in available if pending.get(key)] if data == "internet:all" else (pending.get("selected") or [])
        if not selected:
            await query.answer("No available fields selected.", show_alert=True)
            return
        applied = []
        for key in selected:
            value = str(pending.get(key) or "").strip()
            if not value:
                continue
            if key == "cover":
                try:
                    image_data = await asyncio.to_thread(internet_lookup.download_cover, value)
                    set_cover(path, image_data)
                    context.user_data["original_cover"] = image_data
                    applied.append("Cover Art")
                except Exception as exc:
                    print("Cover download/apply warning:", repr(exc))
                continue
            set_tag(path, key, value)
            applied.append(f"{key}: {value}")
        if "cover" not in selected and context.user_data.get("original_cover"):
            restore_cover_from_backup(path, context.user_data["original_cover"])
        # Clean up research messages
        chat_id = query.message.chat_id
        for mid in list(context.user_data.get("internet_msg_ids") or []):
            try:
                await context.bot.delete_message(chat_id=chat_id, message_id=mid)
            except Exception:
                pass
        try:
            await query.message.delete()
        except Exception:
            pass
        context.user_data.pop("internet_pending", None)
        context.user_data.pop("internet_candidates", None)
        context.user_data.pop("internet_msg_ids", None)
        await query.message.reply_text("✅ اطلاعات انتخاب‌شده اعمال شد:\n" + "\n".join(applied))
        await show_editor(update, context, is_album=context.user_data.get("editing_album_track", False))
        return

    if data == "internet:cancel":
        # 1. Clear temporary selection state
        context.user_data.pop("internet_pending", None)
        context.user_data.pop("internet_candidates", None)
        # 2. Delete research / selection messages
        chat_id = query.message.chat_id
        for mid in list(context.user_data.get("internet_msg_ids") or []):
            try:
                await context.bot.delete_message(chat_id=chat_id, message_id=mid)
            except Exception:
                pass
        context.user_data.pop("internet_msg_ids", None)
        # 3. Try to delete the current message (results or review keyboard)
        try:
            await query.message.delete()
        except Exception:
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
        # 4. Confirm cancellation and restore main editor for the same file
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text="جست‌وجوی اینترنت لغو شد؛ هیچ تگی تغییر نکرد.",
            )
        except Exception:
            pass
        # 5. Re-show the main editor menu (path / edit state remain intact)
        if path and os.path.isfile(path):
            await show_editor(update, context, is_album=context.user_data.get("editing_album_track", False))
        return

    # ---------- Other Album ----------
    if data == "action:other_album":
        if not path or not os.path.isfile(path):
            await query.message.reply_text("فایل آهنگ در دسترس نیست.")
            return
        tags_before = get_tags(path)
        album_owner = tags_before.get("albumartist", "")
        if album_owner == "—":
            album_owner = ""
        user_id = query.from_user.id
        defaults = get_user_defaults(user_id).get("album", {})
        cover_backup = context.user_data.get("original_cover")
        apply_other_album_defaults(path, defaults)
        if cover_backup:
            restore_cover_from_backup(path, cover_backup)
        tags_after = get_tags(path)
        new_filename = generate_other_album_filename(
            tags_after.get("artist", ""), tags_after.get("title", ""), album_owner
        )
        context.user_data["filename"] = new_filename
        context.user_data["other_album_mode"] = True
        note = "Album Artist شناسایی شد؛ نام فایل با Ft. ساخته شد." if album_owner else "Album Artist خالی است؛ نام فایل بر اساس Artist ساخته شد."
        await query.message.reply_text(
            "✅ تگ‌های پیش‌فرض آلبوم اعمال شدند.\n"
            "Album، Track Number، Year و Album Artist بدون تغییر ماندند.\n"
            f"{note}\n\n📁 نام فایل: {new_filename}"
        )
        await show_editor(update, context, is_album=context.user_data.get("editing_album_track", False))
        return

    if data == "unrel:upload":
        context.user_data["waiting"] = "unreleased_default_cover"
        await query.message.reply_text("تصویر کاور پیش‌فرض را به صورت عکس یا فایل تصویری ارسال کن.")
        return
    if data == "unrel:delete":
        UNRELEASED_COVER_FILE.unlink(missing_ok=True)
        await query.message.reply_text("کاور پیش‌فرض حذف شد.")
        return
    if data == "unrel:replace":
        await safe_delete_message(query.message)
        if not path or not os.path.exists(path):
            await query.message.chat.send_message("فایل آهنگ در دسترس نیست.")
            return
        if not UNRELEASED_COVER_FILE.exists():
            await query.message.chat.send_message("هنوز کاور پیش‌فرضی ثبت نشده است.")
            return
        try:
            image_data = normalize_cover(UNRELEASED_COVER_FILE.read_bytes())
            set_cover(path, image_data)
            context.user_data["original_cover"] = image_data
            update_album_track_cover(context, path, image_data)
            set_tag(path, "album", "Unreleased Track")
        except Exception as exc:
            print("Unreleased cover apply error:", exc)
            await query.message.chat.send_message("اعمال کاور انجام نشد؛ فایل اصلی دست‌نخورده باقی نماند؟ لطفاً دوباره امتحان کن.")
            return
        await query.message.chat.send_message("✅ تگ Unreleased Track و کاور پیش‌فرض روی همین آهنگ اعمال شد.")
        await show_editor(update, context, is_album=context.user_data.get("editing_album_track", False))
        return
    if data == "unrel:keep":
        await safe_delete_message(query.message)
        if not path or not os.path.exists(path):
            await query.message.chat.send_message("فایل آهنگ در دسترس نیست.")
            return
        set_tag(path, "album", "Unreleased Track")
        await query.message.chat.send_message("✅ تگ Unreleased Track اعمال شد؛ کاور فعلی بدون تغییر ماند.")
        await show_editor(update, context, is_album=context.user_data.get("editing_album_track", False))
        return
    if data == "unrel:cancel":
        await safe_delete_message(query.message)
        await query.message.chat.send_message("عملیات Unreleased Track لغو شد؛ هیچ تغییری اعمال نشد.")
        await show_editor(update, context, is_album=context.user_data.get("editing_album_track", False))
        return

    if data == "summary:finish":
        session = context.user_data.get("summary_session") or {}
        tracks = session.get("tracks", [])
        if not tracks:
            await query.message.reply_text("هنوز هیچ آهنگی دریافت نشده است.")
            return
        artist_counts = Counter(
            artist.strip() for track in tracks
            for artist in split_artists(track.get("artist", ""))
            if artist.strip() and artist.strip() != "—"
        )
        album_counts = Counter(
            track.get("album", "").strip() for track in tracks
            if track.get("album", "").strip() and track.get("album", "").strip() != "—"
        )
        missing_artist_tracks = []
        missing_album_tracks = []
        for track in tracks:
            disp = track_display_name(track)
            if not split_artists(track.get("artist", "")):
                missing_artist_tracks.append(disp)
            if track.get("album", "—") in ("", "—"):
                missing_album_tracks.append(disp)
        no_artist = len(missing_artist_tracks)
        no_album = len(missing_album_tracks)
        lines = [
            "📊 خلاصه مجموعه آهنگ‌ها", "",
            f"🎵 تعداد کل آهنگ‌ها: {len(tracks)}", "",
            f"👤 هنرمندان یکتا: {len(artist_counts)}",
        ]
        if artist_counts:
            lines.extend(f"• {name} ({count} آهنگ)" for name, count in sorted(artist_counts.items(), key=lambda x: x[0].casefold()))
        else:
            lines.append("• تگ هنرمند ثبت نشده")
        lines.extend(["", f"💿 آلبوم‌های یکتا: {len(album_counts)}"])
        if album_counts:
            lines.extend(f"• {name} ({count} آهنگ)" for name, count in sorted(album_counts.items(), key=lambda x: x[0].casefold()))
        else:
            lines.append("• تگ آلبوم ثبت نشده")
        lines.append("")
        lines.append(f"▫️ بدون تگ هنرمند: {no_artist}")
        if no_artist:
            lines.extend(f"• {name}" for name in missing_artist_tracks)
        lines.append(f"▫️ بدون تگ آلبوم: {no_album}")
        if no_album:
            lines.extend(f"• {name}" for name in missing_album_tracks)
        context.user_data.pop("summary_session", None)
        context.user_data["waiting"] = None
        chunks = []
        buf = []
        size = 0
        for line in lines:
            add = len(line) + 1
            if buf and size + add > 3500:
                chunks.append(chr(10).join(buf))
                buf = [line]
                size = add
            else:
                buf.append(line)
                size += add
        if buf:
            chunks.append(chr(10).join(buf))
        dashboard = context.user_data.get("progress_dashboard")
        if dashboard and dashboard.get("operation") == "summary":
            try:
                await context.bot.edit_message_text(
                    chat_id=dashboard["chat_id"],
                    message_id=dashboard["message_id"],
                    text=chunks[0],
                )
            except Exception:
                await query.message.reply_text(chunks[0], reply_markup=main_reply_keyboard() if len(chunks) == 1 else None)
            for j, extra in enumerate(chunks[1:]):
                is_last = (j == len(chunks) - 2)
                await query.message.reply_text(extra, reply_markup=main_reply_keyboard() if is_last else None)
            context.user_data.pop("progress_dashboard", None)
        else:
            for i, chunk in enumerate(chunks):
                kb = main_reply_keyboard() if i == len(chunks) - 1 else None
                await query.message.reply_text(chunk, reply_markup=kb)
        return

    if isinstance(data, str) and data.startswith("sscan:"):
        user_id = query.from_user.id if query.from_user else None
        st = get_self_scan(context, user_id)
        if data == "sscan:menu":
            if user_id:
                st = self_scan.load_state(DATA_DIR, user_id)
                context.user_data["self_scan"] = st
            n = len(st.get("tracks") or [])
            has_res = bool(st.get("results"))
            text = (
                "🔍 Archive Self-Scan\n\n"
                "آهنگ‌های یک آرشیو را بفرست؛ ربات همه را با هم مقایسه می‌کند.\n"
                "حذف خودکار انجام نمی‌شود.\n\n"
                f"آهنگ‌های ثبت‌شده: {n}\n"
                f"نتیجه قبلی: {'بله' if has_res else 'خیر'}"
            )
            try:
                await safe_edit_message_text(query.message, text, reply_markup=self_scan_keyboard())
            except Exception:
                await query.message.reply_text(text, reply_markup=self_scan_keyboard())
            return
        if data == "sscan:intake":
            st["phase"] = "intake"
            context.user_data["self_scan"] = st
            if user_id:
                self_scan.save_state(DATA_DIR, user_id, st)
            await query.message.reply_text(
                "📥 آهنگ‌های آرشیو را یکی‌یکی یا پشت‌سرهم بفرست.\n"
                f"فعلی: {len(st.get('tracks') or [])} آهنگ.\n"
                "پس از اتمام، «شروع اسکن آرشیو» را بزن.",
                reply_markup=self_scan_keyboard(),
            )
            return
        if data == "sscan:intake_done":
            # Check / finish intake: remove status message and return to Self-Scan menu.
            chat_id = query.message.chat_id
            await finish_progress_dashboard(context, "self_scan", keep=False)
            try:
                await safe_delete_message(query.message)
            except Exception:
                pass
            st = get_self_scan(context, user_id)
            n = len((st or {}).get("tracks") or [])
            await context.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"✅ دریافت آهنگ‌های آرشیو پایان یافت.\nجمع ثبت‌شده: {n} آهنگ.\n"
                    "از منوی زیر «شروع اسکن آرشیو» را بزن یا ادامه بده."
                ),
                reply_markup=self_scan_keyboard(),
            )
            return
        if data == "sscan:run":
            if not user_id:
                return
            task = context.user_data.get("self_scan_task")
            if task and not task.done():
                await query.message.reply_text("یک Self-Scan در حال اجراست.")
                return
            st = self_scan.load_state(DATA_DIR, user_id)
            context.user_data["self_scan"] = st
            if not (st.get("tracks") or []):
                await query.message.reply_text(
                    "ابتدا آهنگ‌ها را بفرست (دریافت / ادامه آهنگ‌های آرشیو).",
                    reply_markup=self_scan_keyboard(),
                )
                return
            # Close the intake progress dashboard before starting the scan.
            chat_id = query.message.chat_id
            await finish_progress_dashboard(context, "self_scan", keep=False)
            sent = await context.bot.send_message(
                chat_id=chat_id,
                text=f"⏳ Self-Scan شروع شد برای {len(st['tracks'])} آهنگ…",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("⏹ لغو", callback_data="sscan:cancel")]]
                ),
            )
            context.user_data["self_scan_cancel"] = False
            task = asyncio.create_task(
                self_scan_run_worker(context, user_id, chat_id, sent.message_id)
            )
            context.user_data["self_scan_task"] = task
            return
        if data == "sscan:cancel":
            context.user_data["self_scan_cancel"] = True
            await query.message.reply_text("درخواست توقف Self-Scan ثبت شد.")
            return
        if data == "sscan:results":
            if user_id:
                st = self_scan.load_state(DATA_DIR, user_id)
                context.user_data["self_scan"] = st
            if not st.get("results"):
                await query.message.reply_text(
                    "هنوز نتیجه‌ای نیست. اسکن را اجرا کن.",
                    reply_markup=self_scan_keyboard(),
                )
                return
            await query.message.reply_text(
                self_scan.format_report(st),
                reply_markup=self_scan_keyboard(),
            )
            await query.message.reply_text(
                self_scan.format_groups(st, limit=12),
                reply_markup=self_scan_keyboard(),
            )
            return
        if data == "sscan:review":
            if user_id:
                st = self_scan.load_state(DATA_DIR, user_id)
                context.user_data["self_scan"] = st
            await query.message.reply_text(
                self_scan.format_review(st),
                reply_markup=self_scan_keyboard(),
            )
            return
        if data == "sscan:export":
            if user_id:
                st = self_scan.load_state(DATA_DIR, user_id)
                context.user_data["self_scan"] = st
            if not st.get("results"):
                await query.message.reply_text(
                    "نتیجه‌ای برای خروجی نیست.",
                    reply_markup=self_scan_keyboard(),
                )
                return
            payload = self_scan.export_report_bytes(st)
            buf = BytesIO(payload)
            buf.name = "self_scan_report.txt"
            await query.message.reply_document(
                document=buf,
                filename="self_scan_report.txt",
                caption="گزارش Archive Self-Scan (بدون حذف خودکار)",
            )
            return
        if data == "sscan:manage":
            if user_id:
                st = self_scan.load_state(DATA_DIR, user_id)
                context.user_data["self_scan"] = st
            groups = (st.get("results") or {}).get("groups") or []
            if not groups:
                await query.message.reply_text(
                    "گروه تکراری‌ای برای مدیریت نیست. اول اسکن را اجرا کن.",
                    reply_markup=self_scan_keyboard(),
                )
                return
            context.user_data["sscan_manage_gi"] = 0
            await query.message.reply_text(
                self_scan.format_management_summary(st),
                reply_markup=self_scan_keyboard(),
            )
            text = self_scan.format_group_manage(st, 0)
            members = groups[0].get("members") or []
            rows = []
            for mi in range(len(members)):
                rows.append([InlineKeyboardButton(
                    f" نگه داشتن نسخه {mi + 1}",
                    callback_data=f"sscan:keep:0:{mi}",
                )])
            rows.append([
                InlineKeyboardButton("⏭ گروه بعد", callback_data="sscan:mgr:next"),
                InlineKeyboardButton("🔙 منوی Self-Scan", callback_data="sscan:menu"),
            ])
            await query.message.reply_text(text, reply_markup=InlineKeyboardMarkup(rows))
            return
        if data.startswith("sscan:keep:"):
            if not user_id:
                return
            st = self_scan.load_state(DATA_DIR, user_id)
            context.user_data["self_scan"] = st
            parts = data.split(":")
            try:
                gi = int(parts[2])
                mi = int(parts[3])
            except (IndexError, ValueError):
                await query.message.reply_text("داده نامعتبر")
                return
            msg = self_scan.apply_keep_choice(st, gi, mi)
            self_scan.save_state(DATA_DIR, user_id, st)
            context.user_data["self_scan"] = st
            await query.message.reply_text(msg, reply_markup=self_scan_keyboard())
            groups = (st.get("results") or {}).get("groups") or []
            if gi < len(groups):
                text = self_scan.format_group_manage(st, gi)
                members = groups[gi].get("members") or []
                rows = []
                for mii in range(len(members)):
                    rows.append([InlineKeyboardButton(
                        f" نگه داشتن نسخه {mii + 1}",
                        callback_data=f"sscan:keep:{gi}:{mii}",
                    )])
                rows.append([
                    InlineKeyboardButton("⏭ گروه بعد", callback_data="sscan:mgr:next"),
                    InlineKeyboardButton("🔙 منوی Self-Scan", callback_data="sscan:menu"),
                ])
                await query.message.reply_text(text, reply_markup=InlineKeyboardMarkup(rows))
            return
        if data == "sscan:mgr:next":
            if user_id:
                st = self_scan.load_state(DATA_DIR, user_id)
                context.user_data["self_scan"] = st
            groups = (st.get("results") or {}).get("groups") or []
            if not groups:
                await query.message.reply_text("گروهی نیست.", reply_markup=self_scan_keyboard())
                return
            gi = int(context.user_data.get("sscan_manage_gi") or 0) + 1
            if gi >= len(groups):
                gi = 0
            context.user_data["sscan_manage_gi"] = gi
            text = self_scan.format_group_manage(st, gi)
            members = groups[gi].get("members") or []
            rows = []
            for mii in range(len(members)):
                rows.append([InlineKeyboardButton(
                    f" نگه داشتن نسخه {mii + 1}",
                    callback_data=f"sscan:keep:{gi}:{mii}",
                )])
            rows.append([
                InlineKeyboardButton("⏭ گروه بعد", callback_data="sscan:mgr:next"),
                InlineKeyboardButton("🔙 منوی Self-Scan", callback_data="sscan:menu"),
            ])
            await query.message.reply_text(text, reply_markup=InlineKeyboardMarkup(rows))
            return
        if data == "sscan:export_clean":
            if user_id:
                st = self_scan.load_state(DATA_DIR, user_id)
                context.user_data["self_scan"] = st
            payload = self_scan.export_clean_list_bytes(st)
            buf = BytesIO(payload)
            buf.name = "self_scan_clean.txt"
            await query.message.reply_document(
                document=buf,
                filename="self_scan_clean.txt",
                caption="فهرست تمیز (Drop فقط از فهرست؛ پیام تلگرام حذف نشده)",
            )
            return
        if data == "sscan:health":
            if user_id:
                st = self_scan.load_state(DATA_DIR, user_id)
                context.user_data["self_scan"] = st
            stats = self_scan.health_check_tracks(st.get("tracks") or [])
            await query.message.reply_text(
                self_scan.format_health_report(stats, "Self-Scan"),
                reply_markup=self_scan_keyboard(),
            )
            return
        if data == "sscan:clear":
            st = self_scan.empty_state()
            context.user_data["self_scan"] = st
            if user_id:
                self_scan.save_state(DATA_DIR, user_id, st)
            await finish_progress_dashboard(context, "self_scan", keep=False)
            await query.message.reply_text(
                "نشست Self-Scan پاک شد.",
                reply_markup=self_scan_keyboard(),
            )
            return
        return

    if data.startswith("ascan:"):
        user_id = query.from_user.id if query.from_user else None
        if not scanner_user_allowed(user_id):
            await query.message.reply_text("🔒 Audio Similarity Scanner فقط برای مالک ربات فعال است.")
            return
        store = get_audio_scanner_store()
        chat_id = query.message.chat_id
        if data == "ascan:menu":
            text = (
                "🎧 Audio Similarity Scanner\n\n"
                "این ابزار آهنگ‌های ثبت‌شده از منابع A و B را با اثر انگشت صوتی مقایسه می‌کند. "
                "فایل‌ها یکی‌یکی دانلود و پس از تحلیل فوراً پاک می‌شوند.\n"
                f"آستانه حذف از فهرست: {load_scanner_threshold(user_id):g}%"
            )
            try:
                await safe_edit_message_text(query.message, text, reply_markup=audio_scanner_keyboard())
            except Exception:
                await query.message.reply_text(text, reply_markup=audio_scanner_keyboard())
            return
        if data == "ascan:settings":
            if context.user_data.get("waiting") == "scanner_threshold":
                context.user_data["waiting"] = None
            current = load_scanner_threshold(user_id)
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(f"{'☑️ ' if current == 90 else ''}90%", callback_data="ascan:set:90"),
                 InlineKeyboardButton(f"{'☑️ ' if current == 95 else ''}95%", callback_data="ascan:set:95")],
                [InlineKeyboardButton(f"{'☑️ ' if current == 97 else ''}97%", callback_data="ascan:set:97"),
                 InlineKeyboardButton(f"{'☑️ ' if current == 99 else ''}99%", callback_data="ascan:set:99")],
                [InlineKeyboardButton("✏️ درصد دلخواه", callback_data="ascan:set_custom")],
                [InlineKeyboardButton("🔙 بازگشت", callback_data="ascan:menu")],
            ])
            await safe_edit_message_text(query.message,
                f"⚙️ تنظیم آستانه تشخیص تکراری\n\nمقدار فعلی: {current:g}%\n"
                "شباهت مساوی یا بیشتر از این مقدار، تکراری قطعی محسوب می‌شود و فقط از فهرست خروجی کنار گذاشته می‌شود.",
                reply_markup=kb)
            return
        if data.startswith("ascan:set:"):
            try:
                value = float(data.rsplit(":", 1)[1])
                save_scanner_threshold(user_id, value)
                await safe_edit_message_text(query.message, f"✅ آستانه تشخیص تکراری روی {value:g}% ذخیره شد.",
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 تنظیمات اسکنر", callback_data="ascan:settings")],
                                                       [InlineKeyboardButton("منوی اسکنر", callback_data="ascan:menu")]]))
            except Exception as exc:
                await query.answer(f"خطا در ذخیره تنظیم: {exc}", show_alert=True)
            return
        if data == "ascan:set_custom":
            context.user_data["waiting"] = "scanner_threshold"
            await safe_edit_message_text(query.message, "درصد موردنظر را بین ۵۰ تا ۱۰۰ بفرست؛ مثلاً ۹۵.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ لغو", callback_data="ascan:settings")]]))
            return
        if data == "ascan:scan":
            if context.user_data.get("audio_scan_task") and not context.user_data["audio_scan_task"].done():
                await query.message.reply_text("یک اسکن در حال اجراست.")
                return
            synced = scanner_sync_current_archive(context, user_id, chat_id)
            tracks = store.tracks(user_id)
            sources = (context.user_data.get("archive") or {}).get("sources") or {}
            n_src = len(sources.get("source_a") or []) + len(sources.get("source_b") or [])
            if not tracks and n_src == 0:
                await query.message.reply_text("هنوز آهنگی از منبع A یا B ثبت نشده. ابتدا منابع را وارد کن.")
                return
            sent = await query.message.reply_text(
                f"⏳ اسکن صوتی شروع شد.\nفایل‌های فعال: {len(tracks)}\nموارد همگام‌شده از نشست فعلی: {synced}\nپردازش کاملاً مرحله‌ای است.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⏹ لغو اسکن", callback_data="ascan:cancel")]])
            )
            context.user_data["audio_scan_cancel"] = False
            task = asyncio.create_task(audio_scanner_worker(context, user_id, chat_id, sent.message_id))
            context.user_data["audio_scan_task"] = task
            return
        if data == "ascan:cancel":
            context.user_data["audio_scan_cancel"] = True
            await query.message.reply_text("درخواست توقف ثبت شد؛ پس از پایان پردازش فایل جاری، اسکن متوقف می‌شود.")
            return
        if data == "ascan:results":
            stats = context.user_data.get("scanner_last_report") or (context.user_data.get("archive") or {}).get("scan_stats")
            if not stats:
                await query.message.reply_text(
                    "هنوز اسکن کاملی ثبت نشده. «شروع اسکن» را بزن.",
                    reply_markup=audio_scanner_keyboard(),
                )
                return
            await query.message.reply_text(
                "📊 گزارش آخرین اسکن\n\n"
                f"• کل دریافتی: {stats.get('total_received', 0)}\n"
                f"• Duplicate قطعی حذف‌شده: {stats.get('removed_definite', 0)}\n"
                f"• باقی‌مانده از A: {stats.get('kept_a', 0)}\n"
                f"• جدید از B: {stats.get('kept_b', 0)}\n"
                f"• نهایی: {stats.get('final_count', 0)}\n"
                f"• نیازمند بررسی: {stats.get('review_count', 0)}\n"
                f"• خطا: {stats.get('errors', 0)}",
                reply_markup=audio_scanner_keyboard(),
            )
            return
        if data == "ascan:review_list":
            queue = (context.user_data.get("archive") or {}).get("queue") or []
            reviews = [x for x in queue if x.get("review")]
            if not reviews:
                await query.message.reply_text(
                    "مورد نیازمند بررسی‌ای در فهرست نهایی نیست.",
                    reply_markup=audio_scanner_keyboard(),
                )
                return
            lines = [f"🔎 نیازمند بررسی ({len(reviews)} مورد):\n"]
            for x in reviews[:40]:
                name = x.get("title") or Path(str(x.get("name") or "?")).stem
                src = x.get("source") or "?"
                note = x.get("review_note") or ""
                score = x.get("fingerprint_score")
                sc = f" {score}%" if score else ""
                lines.append(f"• [{src}] {name}{sc}")
                if note:
                    lines.append(f"  {note}")
            if len(reviews) > 40:
                lines.append(f"… و {len(reviews)-40} مورد دیگر")
            await query.message.reply_text("\n".join(lines)[:3900], reply_markup=audio_scanner_keyboard())
            return
        if data == "ascan:export":
            archive = context.user_data.get("archive") or {}
            queue = archive.get("queue") or []
            if not queue:
                await query.message.reply_text(
                    "فهرست نهایی خالی است. ابتدا اسکن را اجرا کن.",
                    reply_markup=audio_scanner_keyboard(),
                )
                return
            payload = build_archive_manifest_bytes(archive)
            buf = BytesIO(payload)
            buf.name = "archive_manifest.txt"
            await query.message.reply_document(
                document=buf,
                filename="archive_manifest.txt",
                caption=(
                    f"فهرست نهایی آرشیو ({len(queue)} آهنگ).\n"
                    "این فایل را به «ورودی بررسی منابع» بده."
                ),
            )
            return
        # Legacy callbacks kept as soft redirects
        if data in ("ascan:groups", "ascan:quarantine", "ascan:settings") or data.startswith("ascan:group:") or data.startswith("ascan:keep:") or data.startswith("ascan:restore:") or data.startswith("ascan:forget") or data.startswith("ascan:threshold:"):
            await query.message.reply_text(
                "این بخش ساده‌سازی شده است.\nDuplicateهای قطعی خودکار حذف می‌شوند.\nاز منوی اصلی Scanner استفاده کن.",
                reply_markup=audio_scanner_keyboard(),
            )
            return
        return  # end ascan:* handlers

    # ---------- Channel Repository (repo:*) ----------
    if isinstance(data, str) and data.startswith("repo:"):
        user = query.from_user
        uid = user.id if user else 0
        if data == "repo:menu":
            text = (
                "🗂 مخزن کانال‌ها\n\n"
                "کانال‌های Source A و Source B نقش مخزن فایل صوتی را دارند.\n"
                "آهنگ‌ها را به آن کانال‌ها بفرست؛ ربات فقط متادیتا و شناسه پیام را ذخیره می‌کند.\n"
                "خروجی ادیت‌شده به کانال Destination ارسال می‌شود.\n"
                "این تنظیمات جدا از Auto Forward هستند."
            )
            try:
                await safe_edit_message_text(query.message, text, reply_markup=repo_menu_keyboard(uid))
            except Exception:
                await query.message.reply_text(text, reply_markup=repo_menu_keyboard(uid))
            return
        if data.startswith("repo:set:"):
            slot = data.split(":", 2)[2]
            if slot not in ("source_a", "source_b", "dest"):
                await query.answer("اسلات نامعتبر")
                return
            await query.answer()
            await _start_repo_channel_setup(update, context, slot)
            return
        if data == "repo:check_access":
            lines = ["🔍 بررسی دسترسی ربات به کانال‌های مخزن:\n"]
            for slot, name in (("source_a", "Source A"), ("source_b", "Source B"), ("dest", "Destination")):
                ch = channel_repo.get_repo_channel(DATA_DIR, uid, slot)
                if not ch:
                    lines.append(f"• {name}: تنظیم نشده")
                    continue
                try:
                    me = await context.bot.get_me()
                    member = await context.bot.get_chat_member(ch["chat_id"], me.id)
                    st = getattr(member, "status", "?")
                    can_post = bool(getattr(member, "can_post_messages", st == "creator"))
                    lines.append(f"• {name}: {ch.get('title') or ch['chat_id']} — وضعیت={st} post={can_post}")
                except Exception as exc:
                    lines.append(f"• {name}: خطا — {exc}")
            await query.message.reply_text("\n".join(lines), reply_markup=repo_menu_keyboard(uid))
            return
        if data in ("repo:reset:source_a", "repo:reset:source_b"):
            source = "source_a" if data.endswith("source_a") else "source_b"
            source_label = "Source 1" if source == "source_a" else "Source 2"
            await query.answer()
            try:
                await safe_delete_message(query.message)
            except Exception:
                pass

            progress = await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=f"🔄 Resetting {source_label} Counter."
            )
            started = asyncio.get_running_loop().time()
            try:
                channel_repo.clear_source_tracks(DATA_DIR, uid, source)

                frames = (".", "..", "...")
                frame_index = 0
                while asyncio.get_running_loop().time() - started < 2.4:
                    await asyncio.sleep(0.55)
                    frame_index = (frame_index + 1) % len(frames)
                    await progress.edit_text(
                        f"🔄 Resetting {source_label} Counter{frames[frame_index]}"
                    )

                await progress.edit_text(
                    f"✅ {source_label} Counter Reset Successfully!",
                    reply_markup=repo_menu_keyboard(uid),
                )
            except Exception as exc:
                print(f"Repository counter reset failed ({source}):", repr(exc))
                try:
                    await progress.edit_text(
                        f"❌ Failed to reset {source_label} Counter. Please try again.",
                        reply_markup=repo_menu_keyboard(uid),
                    )
                except Exception:
                    await context.bot.send_message(
                        chat_id=query.message.chat_id,
                        text=f"❌ Failed to reset {source_label} Counter. Please try again.",
                        reply_markup=repo_menu_keyboard(uid),
                    )
            return

        if data == "repo:stats":
            na = channel_repo.count_tracks(DATA_DIR, uid, "source_a")
            nb = channel_repo.count_tracks(DATA_DIR, uid, "source_b")
            await query.message.reply_text(
                f"📊 آمار مخزن\n• Source A: {na} آهنگ\n• Source B: {nb} آهنگ\n• مجموع: {na + nb}",
                reply_markup=repo_menu_keyboard(uid),
            )
            return
        if data.startswith("repo:edit_copy:"):
            # Only the active repository copy for this user's current archive may launch the editor.
            try:
                copied_message_id = int(data.rsplit(":", 1)[1])
            except (TypeError, ValueError):
                await query.answer("شناسه پیام نامعتبر است", show_alert=True)
                return
            if (
                not query.message
                or query.message.message_id != copied_message_id
                or context.user_data.get("repo_edit_message_id") != copied_message_id
            ):
                await query.answer("این دکمه به پیام فعال آهنگ مربوط نیست", show_alert=True)
                return
            if not query.message.audio and not query.message.document:
                await query.answer("پیام، فایل صوتی قابل ویرایش ندارد", show_alert=True)
                return
            a = context.user_data.get("archive") or {}
            queue = a.get("queue") or []
            idx = context.user_data.get("archive_current")
            if not isinstance(idx, int) or not (0 <= idx < len(queue)):
                await query.answer("ترک فعلی آرشیو مشخص نیست", show_alert=True)
                return
            await query.answer("در حال باز کردن ویرایشگر…")
            context.user_data["waiting"] = "archive_track"
            # Reuse the normal receive_audio pipeline with the already copied
            # Telegram message. This downloads the audio once for tag editing
            # and opens the existing editor UI without sending the audio again.
            synthetic_update = SimpleNamespace(
                effective_message=query.message,
                effective_user=query.from_user,
                effective_chat=query.message.chat,
                message=query.message,
                callback_query=None,  # show_editor expects this Update attribute
            )
            await receive_audio(synthetic_update, context)
            return
        if data == "repo:fetch_current":
            # Copy current queue track from repository channel to user for editing
            a = context.user_data.get("archive") or {}
            queue = a.get("queue") or []
            idx = context.user_data.get("archive_current")
            if not isinstance(idx, int) or not (0 <= idx < len(queue)):
                await query.answer("ترک فعلی مشخص نیست", show_alert=True)
                return
            item = queue[idx]
            repo_ref = item.get("repo_ref")
            if not repo_ref:
                # Try live match
                match, conf = channel_repo.match_track(
                    DATA_DIR, uid,
                    title=item.get("title") or "",
                    artist=item.get("artist") or "",
                    file_name=item.get("name") or item.get("file_name") or "",
                    duration=int(item.get("duration") or 0),
                )
                if match and conf in ("exact", "high"):
                    repo_ref = {
                        "chat_id": match["chat_id"],
                        "message_id": match["message_id"],
                        "file_id": match.get("file_id"),
                        "repo_id": match.get("id"),
                        "confidence": conf,
                    }
                    item["repo_ref"] = repo_ref
                else:
                    await query.answer(
                        "آهنگ در مخزن پیدا نشد یا چند نتیجه مشابه وجود دارد. فایل را دستی فوروارد کن.",
                        show_alert=True,
                    )
                    return
            try:
                copied = await context.bot.copy_message(
                    chat_id=query.message.chat_id,
                    from_chat_id=repo_ref["chat_id"],
                    message_id=repo_ref["message_id"],
                )
                item["status"] = "in_progress"
                context.user_data["waiting"] = "archive_track"
                context.user_data["repo_edit_message_id"] = copied.message_id
                # Put Edit directly under the single copied audio message. The
                # callback will pass this exact message into the existing editor
                # intake, avoiding a second copy/forward from the user.
                await context.bot.edit_message_reply_markup(
                    chat_id=query.message.chat_id,
                    message_id=copied.message_id,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "✏️ Edit",
                            callback_data=f"repo:edit_copy:{copied.message_id}",
                        )
                    ]]),
                )
                await query.answer("آهنگ ارسال شد؛ برای باز کردن ویرایشگر Edit را بزن")
            except TelegramError as exc:
                await query.answer(f"خطا در کپی: {exc}", show_alert=True)
            return
        return  # end repo:*

    # ---------- Archive Mode callbacks (only for arch:* data) ----------
    if isinstance(data, str) and data.startswith("arch:"):
        a = context.user_data.get("archive")
        if a is None and data != "arch:close":
            a = {"phase": "menu", "sources": {"source_a": [], "source_b": []}, "queue": [], "cursor": 0}
            context.user_data["archive"] = a
        if data == "arch:menu":
            if a:
                a["phase"] = "menu"
            uid_for_resume = query.from_user.id if query.from_user else 0
            saved_auto = channel_repo.load_queue_state(DATA_DIR, uid_for_resume) or {}
            has_auto_resume = saved_auto.get("mode") == "auto" and any(
                x.get("status") in ("pending", "in_progress") for x in (saved_auto.get("queue") or [])
            )
            try:
                await safe_edit_message_text(query.message, "📚 منوی آرشیو", reply_markup=archive_keyboard(has_auto_resume))
            except Exception:
                await query.message.reply_text("📚 منوی آرشیو", reply_markup=archive_keyboard(has_auto_resume))
            return
        if data == "arch:close":
            # Full archive session teardown + UI cleanup
            context.user_data.pop("archive", None)
            context.user_data.pop("archive_current", None)
            context.user_data.pop("archive_start_from", None)
            context.user_data.pop("sscan_manage_gi", None)
            w = context.user_data.get("waiting")
            if w is None or w in {"archive_track", "archive_start_number", "archive_manifest"} or str(w).startswith("archive"):
                context.user_data["waiting"] = None
            # Stop any running archive-related progress keys if present
            for k in list(context.user_data.keys()):
                if k in ("audio_scan_cancel", "self_scan_cancel"):
                    context.user_data[k] = True
            # Remove inline menu message (stale "tabs")
            try:
                await safe_delete_message(query.message)
            except Exception:
                try:
                    await safe_edit_message_text(query.message, "آرشیو بسته شد.", reply_markup=None)
                except Exception:
                    pass
            await query.message.chat.send_message(
                "✅ آرشیو بسته شد.\nنشست Source A/B و صف بررسی پاک شد.\n(Self-Scan جداست و پاک نشده)",
                reply_markup=main_reply_keyboard(),
            )
            return
        if not a:
            await query.message.reply_text("آرشیوی فعال نیست؛ از دکمه آرشیو موسیقی شروع کن.")
            return
        if data == "arch:review_menu":
            a["phase"] = "menu"
            text = (
                "دریافت منابع:\n"
                "۱) Source A را بفرست و پایان را تأیید کن\n"
                "۲) Source B را بفرست و پایان را تأیید کن\n"
                "۳) Audio Scanner را اجرا کن تا تکراری‌های قطعی حذف و فهرست نهایی ساخته شود"
            )
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("📥 افزودن منبع A", callback_data="arch:start_a")],
                [InlineKeyboardButton("📥 افزودن منبع B", callback_data="arch:start_b")],
                [InlineKeyboardButton("🎧 Audio Scanner", callback_data="ascan:menu")],
                [InlineKeyboardButton("🔙 منوی آرشیو", callback_data="arch:menu")],
            ])
            try:
                await safe_edit_message_text(query.message, text, reply_markup=kb)
            except Exception:
                await query.message.reply_text(text, reply_markup=kb)
            return
        if data == "arch:health":
            sources = (a or {}).get("sources") or {}
            sa = list(sources.get("source_a") or [])
            sb = list(sources.get("source_b") or [])
            # normalize shape: source items may use title/name/artist differently
            def _norm(items, prefix):
                out = []
                for i, it in enumerate(items):
                    if not isinstance(it, dict):
                        continue
                    out.append({
                        "title": it.get("title") or it.get("name") or "",
                        "name": it.get("name") or "",
                        "artist": it.get("artist") or "",
                        "duration": it.get("duration"),
                        "size": it.get("size") or 0,
                        "file_id": it.get("file_id"),
                        "number": i + 1,
                    })
                return out
            stats_a = self_scan.health_check_tracks(_norm(sa, "A"))
            stats_b = self_scan.health_check_tracks(_norm(sb, "B"))
            text = (
                self_scan.format_health_report(stats_a, "Source A")
                + "\n\n"
                + self_scan.format_health_report(stats_b, "Source B")
            )
            await query.message.reply_text(text[:4000], reply_markup=archive_keyboard())
            return
        if data == "arch:input_menu":
            context.user_data["waiting"] = "archive_manifest"
            context.user_data["archive_input_prompt_id"] = query.message.message_id
            await safe_edit_message_text(query.message, "متن کامل خروجی مرحله «بررسی آهنگ‌های منابع» را ارسال کن.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 منوی آرشیو", callback_data="arch:menu")]]))
            return
        if data == "arch:artist_edit":
            context.user_data["waiting"] = "archive_target_artist"
            await safe_edit_message_text(query.message, "نام هنرمند اصلی این آرشیو را دوباره وارد کن:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="arch:artist_back")]]))
            return
        if data == "arch:artist_back":
            context.user_data["waiting"] = None
            context.user_data.pop("archive_pending_target_artist", None)
            await safe_edit_message_text(query.message, "عملیات آرشیو لغو شد. از منوی آرشیو دوباره ورودی بررسی منابع را ارسال کن.",
                reply_markup=archive_keyboard())
            return
        if data == "arch:artist_confirm":
            chosen_artist = str(context.user_data.pop("archive_pending_target_artist", "")).strip()
            if not chosen_artist:
                await query.answer("نام هنرمند پیدا نشد؛ دوباره واردش کن.", show_alert=True)
                return
            archive_state = context.user_data.get("archive") or {}
            archive_state["target_artist"] = chosen_artist
            context.user_data["archive"] = archive_state
            await safe_edit_message_text(query.message,
                f"✅ هنرمند هدف ثبت شد: {chosen_artist}\n\nحالا روش آرشیو را انتخاب کن:",
                reply_markup=archive_intake_mode_keyboard())
            return
        if data in ("arch:mode:auto", "arch:mode:manual"):
            context.user_data["archive_mode"] = "auto" if data.endswith("auto") else "manual"
            await safe_edit_message_text(query.message,
                f"روش انتخاب‌شده: {'آرشیو خودکار' if data.endswith('auto') else 'آرشیو دستی'}\nنقطه شروع را انتخاب کن:",
                reply_markup=archive_start_keyboard())
            return
        if data == "arch:auto_resume":
            saved = channel_repo.load_queue_state(DATA_DIR, query.from_user.id if query.from_user else 0)
            if not saved or saved.get("mode") != "auto" or not saved.get("queue"):
                await query.answer("صف قابل ادامه‌ای پیدا نشد.", show_alert=True)
                return
            recovered_queue = saved.get("queue") or []
            for recovered_item in recovered_queue:
                if recovered_item.get("status") == "in_progress":
                    recovered_item["status"] = "pending"
            context.user_data["archive"] = {"phase": "queue", "queue": recovered_queue,
                                            "sources": {"source_a": [], "source_b": []},
                                            "auto_resuming": True}
            context.user_data["archive_mode"] = "auto"
            await launch_auto_archive(context, query.from_user.id, query.message.chat_id, query.message)
            return
        if data == "arch:auto_pause":
            a["auto_pause"] = not a.get("auto_pause", False)
            paused = a["auto_pause"]
            await query.answer("پردازش متوقف شد." if paused else "پردازش ادامه پیدا می‌کند.")
            try:
                await query.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("▶️ ادامه" if paused else "⏸ توقف", callback_data="arch:auto_pause"),
                     InlineKeyboardButton("⏭ رد آهنگ", callback_data="arch:auto_skip")],
                    [InlineKeyboardButton("❌ لغو عملیات", callback_data="arch:auto_cancel")],
                ]))
            except Exception:
                pass
            return
        if data == "arch:auto_skip":
            a["auto_skip"] = True
            await query.answer("این آهنگ رد می‌شود.")
            return
        if data == "arch:auto_cancel":
            a["auto_cancel"] = True
            a["auto_pause"] = False
            await query.answer("درخواست لغو ثبت شد.")
            return
        if data == "arch:start_a":
            a["phase"] = "source_a"
            await query.message.reply_text("📥 فایل‌های MP3 منبع A را بفرست. برای پایان، دکمه زیر را بزن.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("پایان منبع A", callback_data="arch:finish_a")]]))
            return
        if data == "arch:start_b":
            a["phase"] = "source_b"
            await query.message.reply_text("📥 فایل‌های MP3 منبع B را بفرست. برای پایان، دکمه زیر را بزن.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("پایان منبع B", callback_data="arch:finish_b")]]))
            return
        if data == "arch:finish_a":
            await finish_progress_dashboard(context, "archive_a", keep=True)
            a["phase"] = "source_a_review"
            stats = source_intake_stats(a, "source_a")
            await query.message.reply_text(
                format_source_intake_report(stats),
                reply_markup=source_finish_keyboard("source_a"),
            )
            return
        if data == "arch:finish_b":
            await finish_progress_dashboard(context, "archive_b", keep=True)
            a["phase"] = "source_b_review"
            stats = source_intake_stats(a, "source_b")
            await query.message.reply_text(
                format_source_intake_report(stats),
                reply_markup=source_finish_keyboard("source_b"),
            )
            return
        if data == "arch:continue_a":
            a["phase"] = "source_a"
            await query.message.reply_text(
                "📥 ادامه دریافت Source A — فایل‌های جدید را بفرست.\nاطلاعات قبلی حفظ شده‌اند.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("پایان منبع A", callback_data="arch:finish_a")]]),
            )
            return
        if data == "arch:continue_b":
            a["phase"] = "source_b"
            await query.message.reply_text(
                "📥 ادامه دریافت Source B — فایل‌های جدید را بفرست.\nاطلاعات قبلی حفظ شده‌اند.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("پایان منبع B", callback_data="arch:finish_b")]]),
            )
            return
        if data == "arch:confirm_a":
            stats = source_intake_stats(a, "source_a")
            await query.message.reply_text(
                f"در مجموع {stats['received']} آهنگ از Source A دریافت شده است.\nآیا دریافت این منبع را تأیید می‌کنی؟",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ تأیید و رفتن به Source B", callback_data="arch:confirm_a_yes")],
                    [InlineKeyboardButton("↩️ بازگشت به Source A", callback_data="arch:continue_a")],
                ]),
            )
            return
        if data == "arch:confirm_a_yes":
            a["phase"] = "menu"
            a["source_a_confirmed"] = True
            await query.message.reply_text(
                f"✅ Source A نهایی شد ({len((a.get('sources') or {}).get('source_a') or [])} آهنگ).\nحالا Source B را اضافه کن.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📥 افزودن منبع B", callback_data="arch:start_b")],
                    [InlineKeyboardButton("🔙 منوی آرشیو", callback_data="arch:menu")],
                ]),
            )
            return
        if data == "arch:confirm_b":
            stats = source_intake_stats(a, "source_b")
            await query.message.reply_text(
                f"در مجموع {stats['received']} آهنگ از Source B دریافت شده است.\nآیا دریافت این منبع را تأیید می‌کنی؟\n\nپس از تأیید، تحلیل Audio Fingerprint اجرا می‌شود.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ تأیید Source B", callback_data="arch:confirm_b_yes")],
                    [InlineKeyboardButton("↩️ بازگشت به Source B", callback_data="arch:continue_b")],
                ]),
            )
            return
        if data == "arch:confirm_b_yes":
            a["phase"] = "menu"
            a["source_b_confirmed"] = True
            n_a = len((a.get("sources") or {}).get("source_a") or [])
            n_b = len((a.get("sources") or {}).get("source_b") or [])
            await query.message.reply_text(
                f"✅ Source B نهایی شد.\nSource A: {n_a} | Source B: {n_b}\n\n"
                "حالا Audio Scanner را باز کن تا تکراری‌های قطعی حذف شوند و فهرست نهایی ساخته شود.",
                reply_markup=audio_scanner_keyboard(),
            )
            return
        if data in ("arch:export_a", "arch:export_b"):
            key = "source_a" if data.endswith("_a") else "source_b"
            label = "A" if key == "source_a" else "B"
            payload = export_source_txt(a, key)
            buf = BytesIO(payload)
            buf.name = f"source_{label}_list.txt"
            await query.message.reply_document(
                document=buf,
                filename=f"source_{label}_list.txt",
                caption=f"فهرست Source {label} — بخش ---DATA--- شناسه‌های تلگرام را حفظ می‌کند.",
            )
            return
        if data == "arch:analyze":
            # Removed independent analyze step — Audio Scanner is the only analysis path.
            await query.message.reply_text(
                "مرحله «تحلیل و ساخت فهرست» حذف شده است.\nاز Audio Scanner استفاده کن.",
                reply_markup=audio_scanner_keyboard(),
            )
            return
        if data == "arch:list":
            await archive_show_list(query, context)
            return
        if data == "arch:report":
            await query.message.reply_text(
                archive_report_text(a.get("queue", [])),
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📋 نمایش فهرست آرشیو", callback_data="arch:list")]])
            )
            return
        if data == "arch:finish_current":
            queue = a.get("queue", [])
            idx = context.user_data.get("archive_current")
            if not isinstance(idx, int) or not (0 <= idx < len(queue)):
                await query.message.reply_text("ترک فعال آرشیو پیدا نشد.")
                return
            queue[idx]["status"] = "confirmed"
            await query.message.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ این آهنگ تکمیل شد", callback_data="arch:already_done")],
                    [InlineKeyboardButton("⏭ آهنگ بعدی", callback_data="arch:next")],
                    [InlineKeyboardButton("⏮ آهنگ قبلی", callback_data="arch:previous")],
                ])
            )
            await query.message.reply_text("این آهنگ تکمیل شد.")
            return
        if data == "arch:already_done":
            await query.message.reply_text("این آهنگ قبلاً تأیید شده است.")
            return
        if data == "arch:previous":
            queue = a.get("queue", [])
            idx = context.user_data.get("archive_current")
            if not isinstance(idx, int) or idx <= 0 or idx >= len(queue):
                await query.message.reply_text("ترک قبلی وجود ندارد.")
                return
            prev_idx = idx - 1
            item = queue[prev_idx]
            # Re-open the previous item for review/editing, even if it was previously skipped or confirmed.
            if queue[idx].get("status") == "in_progress":
                queue[idx]["status"] = "pending"
            item["status"] = "in_progress"
            context.user_data.update({"archive_current": prev_idx, "waiting": "archive_track", "album_mode": False, "editing_album_track": False})
            await query.message.reply_text(
                archive_track_prompt_text(prev_idx, queue, item),
                reply_markup=archive_track_keyboard(item),
            )
            await query.message.reply_text("به آهنگ قبلی برگشتی.")
            return
        if data == "arch:skip_current":
            queue = a.get("queue", [])
            idx = context.user_data.get("archive_current")
            if not isinstance(idx, int) or not (0 <= idx < len(queue)):
                await query.message.reply_text("ترک فعال آرشیو پیدا نشد.")
                return
            queue[idx]["status"] = "skipped"
            await query.message.reply_text("این ترک رد شد.")
            data = "arch:open_next"
        if data == "arch:next":
            queue = a.get("queue", [])
            idx = context.user_data.get("archive_current")
            if isinstance(idx, int) and 0 <= idx < len(queue):
                if queue[idx].get("status") != "confirmed":
                    await query.message.reply_text("اول دکمهٔ «این آهنگ تموم شد» را بزن.")
                    return
            data = "arch:open_next"
        if data == "arch:start_begin":
            context.user_data.pop("archive_start_from", None)
            if context.user_data.get("archive_mode") == "auto":
                # Explicit "start from beginning" means a fresh run, not resume.
                # Clear queue statuses and old per-run outcomes, and ignore stale
                # destination-index entries left behind after the user deletes posts.
                archive_state = context.user_data.get("archive") or {}
                for queued_item in archive_state.get("queue") or []:
                    queued_item["status"] = "pending"
                    queued_item.pop("processed_at", None)
                archive_state["force_rearchive"] = True
                await launch_auto_archive(context, query.from_user.id, query.message.chat_id, query.message)
                return
            data = "arch:open_next"
        if data == "arch:start_pick":
            queue = a.get("queue", [])
            if not queue:
                await query.message.reply_text("صف آرشیو خالی است.")
                return
            context.user_data["waiting"] = "archive_start_number"
            context.user_data["archive_start_prompt_id"] = query.message.message_id
            await safe_edit_message_text(query.message,
                f"شماره آهنگ شروع را بفرست (۱ تا {len(queue)}).\n"
                "آهنگ‌های قبل از این شماره در این اجرا رد می‌شوند.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ لغو", callback_data="arch:start_cancel")]]))
            return
        if data == "arch:start_cancel":
            context.user_data["waiting"] = None
            context.user_data.pop("archive_start_prompt_id", None)
            await safe_edit_message_text(query.message, "انتخاب نقطه شروع لغو شد.", reply_markup=archive_keyboard())
            return
        if data == "arch:open_next":
            queue = a.get("queue", [])
            idx = next((i for i,x in enumerate(queue) if x.get("status")=="pending"), None)
            if idx is None:
                await query.message.reply_text(
                    "✅ همه ترک‌های در انتظار بررسی شدند.\n\n" + archive_report_text(queue),
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("📊 گزارش آرشیو", callback_data="arch:report")],
                        [InlineKeyboardButton("📋 فهرست آرشیو", callback_data="arch:list")],
                    ])
                )
                return
            item = queue[idx]
            item["status"] = "in_progress"
            # Match against repository
            try:
                uid = query.from_user.id if query.from_user else 0
                match, conf = channel_repo.match_track(
                    DATA_DIR, uid,
                    title=item.get("title") or "",
                    artist=item.get("artist") or "",
                    file_name=item.get("name") or item.get("file_name") or "",
                    duration=int(item.get("duration") or 0),
                )
                item["match_confidence"] = conf
                if match and conf in ("exact", "high"):
                    item["repo_ref"] = {
                        "chat_id": match["chat_id"],
                        "message_id": match["message_id"],
                        "file_id": match.get("file_id"),
                        "repo_id": match.get("id"),
                        "confidence": conf,
                    }
                channel_repo.save_queue_state(DATA_DIR, uid, {
                    "queue": queue, "cursor": idx, "archive_current": idx,
                })
            except Exception as exc:
                print(f"repo match/open_next: {exc!r}")
            context.user_data.update({"archive_current":idx,"waiting":"archive_track","album_mode":False,"editing_album_track":False})
            await query.message.reply_text(
                archive_track_prompt_text(idx, queue, item),
                reply_markup=archive_track_keyboard(item),
            )
            return
        return

    # ---------- تنظیمات پیش‌فرض ----------
    if data == "tag:export":
        if not is_owner(query.from_user.id if query.from_user else None):
            await query.message.reply_text("🔒 فقط مالک ربات می‌تواند Export کند.")
            return
        payload = build_defaults_export_payload(query.from_user.id)
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        buf = BytesIO(raw)
        buf.name = "default_tags.json"
        await query.message.reply_document(
            document=buf,
            filename="default_tags.json",
            caption="📤 خروجی Default Tags (Single + Album). این فایل را برای Import بعدی نگه دار.",
        )
        return

    if data == "tag:import":
        if not is_owner(query.from_user.id if query.from_user else None):
            await query.message.reply_text("🔒 فقط مالک ربات می‌تواند Import کند.")
            return
        context.user_data["waiting"] = "defaults_import_file"
        await query.message.reply_text(
            "📥 فایل `default_tags.json` را که قبلاً Export کرده‌ای به صورت Document بفرست.\n"
            "قبل از اعمال، خلاصه تنظیمات نمایش داده می‌شود و تأیید می‌گیرم.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    if data == "tag:import_confirm":
        if not is_owner(query.from_user.id if query.from_user else None):
            await query.message.reply_text("🔒 فقط مالک ربات می‌تواند Import کند.")
            return
        pending = context.user_data.pop("defaults_import_pending", None)
        context.user_data.pop("waiting", None)
        if not pending:
            await query.message.reply_text("درخواست Import منقضی شده است. دوباره از منو Import را بزن.")
            return
        try:
            apply_defaults_import(query.from_user.id, pending.get("single") or {}, pending.get("album") or {})
        except Exception as exc:
            await query.message.reply_text(f"❌ اعمال Import ناموفق بود؛ تنظیمات قبلی حفظ شد.\n{exc}")
            return
        await query.message.reply_text(
            "✅ Default Tags با موفقیت Import شد (Single و Album).",
            reply_markup=tag_config_keyboard(),
        )
        return

    if data == "tag:import_cancel":
        context.user_data.pop("defaults_import_pending", None)
        context.user_data["waiting"] = None
        await query.message.reply_text(
            "Import لغو شد. تنظیمات فعلی بدون تغییر ماند.",
            reply_markup=tag_config_keyboard(),
        )
        return

    if data == "tag:menu" or data == "tag:close":
        if data == "tag:close":
            await safe_edit_message_text(query.message, "بسته شد.")
        else:
            await safe_edit_message_text(
                query.message,
                "⚙️ **Tag Defaults Configuration**",
                reply_markup=tag_config_keyboard(),
                parse_mode=ParseMode.MARKDOWN,
            )
        return

    if data == "tag:single" or data == "tag:album":
        mode = "single" if data == "tag:single" else "album"
        user_defaults = get_user_defaults(query.from_user.id)
        current = user_defaults[mode]
        text = f"⚙️ Current **{mode}** defaults:\n\n"
        for k in DEFAULT_FIELD_ORDER:
            mstate = _default_mode(current, k)
            if mstate == "remove":
                state = "🗑 Remove"
            elif mstate == "keep":
                state = "⏸ Keep"
            else:
                state = f"✅ Apply `{escape_md(current.get(k, ''))}`"
            text += f"• {FIELDS.get(k, k)}: {state}\n"
        text += "\nدکمه وضعیت را بزن تا بین Apply / Keep / Remove جابه‌جا شوی. دکمه ✏️ برای ویرایش مقدار Apply است."
        await safe_edit_message_text(
            query.message,
            text,
            reply_markup=defaults_fields_keyboard(mode, current),
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    if data.startswith("defaulttoggle:"):
        _, mode, key = data.split(":", 2)
        all_data = load_all_defaults()
        uid = str(query.from_user.id)
        if uid not in all_data:
            all_data[uid] = {"single": DEFAULT_SINGLE.copy(), "album": DEFAULT_ALBUM.copy()}
        current = all_data[uid].setdefault(mode, (DEFAULT_SINGLE if mode == "single" else DEFAULT_ALBUM).copy())
        modes = dict(current.get("_modes") or {})
        # migrate legacy disabled once
        disabled = set(current.get("_disabled", []))
        for dk in disabled:
            modes.setdefault(dk, "keep")
        cur = modes.get(key) or ("keep" if key in disabled else "apply")
        nxt = {"apply": "keep", "keep": "remove", "remove": "apply"}.get(cur, "apply")
        modes[key] = nxt
        current["_modes"] = modes
        current["_disabled"] = sorted([k for k, v in modes.items() if v == "keep"])
        save_all_defaults(all_data)
        label = {"apply": "✅ Apply", "keep": "⏸ Keep", "remove": "🗑 Remove"}[nxt]
        await query.message.reply_text(f"{FIELDS.get(key, key)} → {label}")
        lines = []
        for k in DEFAULT_FIELD_ORDER:
            mstate = _default_mode(current, k)
            if mstate == "remove":
                state = "🗑 Remove"
            elif mstate == "keep":
                state = "⏸ Keep"
            else:
                state = f"✅ Apply `{escape_md(current.get(k, ''))}`"
            lines.append(f"• {FIELDS.get(k, k)}: {state}")
        await safe_edit_message_text(
            query.message,
            "⚙️ تنظیم تگ‌های پیش‌فرض\n\n" + "\n".join(lines) +
            "\n\nدکمه وضعیت را بزن تا بین Apply / Keep / Remove جابه‌جا شوی. دکمه ✏️ برای ویرایش مقدار Apply است.",
            reply_markup=defaults_fields_keyboard(mode, current),
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    if data.startswith("setdefault:"):
        _, mode, key = data.split(":", 2)
        context.user_data["waiting"] = f"setdefault:{mode}:{key}"
        await query.message.reply_text(
            f"مقدار جدید برای **{FIELDS.get(key, key)}** ({mode}) را بفرست:"
        )
        return

    # ---------- ابزارهای آلبوم v4.3 ----------
    if data == "albumwizard:artists_ok":
        artists = context.user_data.get("album_main_artists_draft") or []
        if not artists:
            context.user_data["waiting"] = "album_main_artists"
            await send_temporary_chat_prompt(query.message.chat, context, "نام آرتیست‌ها را وارد کن؛ هر آرتیست را در یک خط بنویس.")
            return
        context.user_data["main_artists"] = artists
        context.user_data["waiting"] = "album_name"
        await safe_delete_message(query.message)
        await send_temporary_chat_prompt(query.message.chat, context, "💿 نام آلبوم را وارد کن:", reply_markup=album_exit_keyboard())
        return

    if data == "albumwizard:artists_back":
        await safe_delete_message(query.message)
        context.user_data["waiting"] = "album_main_artists"
        await send_temporary_chat_prompt(query.message.chat, context, "نام آرتیست‌ها را وارد کن؛ هر آرتیست را در یک خط بنویس.", reply_markup=album_exit_keyboard())
        return

    if data == "albumwizard:name_back":
        await safe_delete_message(query.message)
        context.user_data["waiting"] = "album_main_artists"
        await send_temporary_chat_prompt(query.message.chat, context, "نام آرتیست‌ها را وارد کن؛ هر آرتیست را در یک خط بنویس.", reply_markup=album_exit_keyboard())
        return

    if data == "albumwizard:name_ok":
        album_name = context.user_data.pop("album_name_draft", "")
        if not album_name:
            context.user_data["waiting"] = "album_name"
            await send_temporary_chat_prompt(query.message.chat, context, "نام آلبوم را وارد کن:")
            return
        context.user_data["album_name"] = album_name
        context.user_data["waiting"] = "album_tracks"
        context.user_data.setdefault("album_seen_message_ids", set())
        folder = context.user_data.get("album_folder")
        if not folder or not os.path.isdir(folder):
            folder = tempfile.mkdtemp(prefix="album_")
            context.user_data["album_folder"] = folder
        await safe_delete_message(query.message)
        await query.message.chat.send_message(
            f"✅ نام آلبوم: {album_name}\n\n🎵 حالا فایل‌های MP3 آلبوم را بفرست.\nپس از پایان، دکمه Finish Uploading را بزن.",
            reply_markup=album_uploading_keyboard(),
        )
        return

    if data == "albumwizard:cancel":
        context.user_data["waiting"] = None
        context.user_data["album_mode"] = False
        folder = context.user_data.get("album_folder")
        if folder and os.path.isdir(folder):
            shutil.rmtree(folder, ignore_errors=True)
        for key in ("album_main_artists_draft", "album_name_draft", "album_folder", "album_tracks"):
            context.user_data.pop(key, None)
        await safe_delete_message(query.message)
        await query.message.chat.send_message("ورود اطلاعات آلبوم لغو شد.", reply_markup=main_reply_keyboard())
        return

    if data == "album:tools":
        await safe_delete_message(query.message)
        await query.message.reply_text("🧰 **Album Tools**\nابزارهای پیشرفته مدیریت آلبوم:", reply_markup=album_tools_keyboard(), parse_mode=ParseMode.MARKDOWN)
        return

    if data == "albumtools:renumber":
        await safe_delete_message(query.message)
        context.user_data["waiting"] = "albumtools_renumber_start"
        await send_temporary_chat_prompt(query.message.chat, context, "شماره شروع را بفرست (مثلاً 1).", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ابزارهای آلبوم", callback_data="album:tools")]]))
        return

    if data == "albumtools:renumber_confirm":
        await safe_delete_message(query.message)
        tracks = context.user_data.get("album_tracks", [])
        start = int(context.user_data.pop("albumtools_renumber_start", 1))
        backups = []
        try:
            for pos, item in enumerate(tracks):
                path = item["path"]
                backup = path + ".v43bak"
                shutil.copy2(path, backup); backups.append((path, backup))
                set_tag(path, "track", str(start + pos))
            for _, backup in backups:
                if os.path.exists(backup): os.remove(backup)
        except Exception as exc:
            for path, backup in reversed(backups):
                if os.path.exists(backup): shutil.copy2(backup, path); os.remove(backup)
            await query.message.chat.send_message(f"شماره‌گذاری انجام نشد و تغییرات برگشت داده شد: {exc}")
            return
        await query.message.chat.send_message(f"✅ شماره {len(tracks)} ترک از {start} به‌ترتیب فعلی تنظیم شد.")
        await show_album_overview(query, context)
        return

    if data == "albumtools:disc":
        await safe_delete_message(query.message)
        context.user_data["waiting"] = "albumtools_disc_value"
        await send_temporary_chat_prompt(query.message.chat, context, "شماره دیسک را بفرست (مثلاً 1 یا 2):", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ابزارهای آلبوم", callback_data="album:tools")]]))
        return

    if data == "albumtools:reorder":
        await safe_delete_message(query.message)
        rows = []
        tracks = context.user_data.get("album_tracks", [])
        for pos, item in enumerate(tracks):
            tags = get_tags(item["path"])
            title = tags.get("title", "—")
            controls = []
            if pos > 0: controls.append(InlineKeyboardButton("⬆️", callback_data=f"albumtools:move:{item['index']}:up"))
            if pos < len(tracks)-1: controls.append(InlineKeyboardButton("⬇️", callback_data=f"albumtools:move:{item['index']}:down"))
            rows.append([InlineKeyboardButton(f"{pos+1}. {title}"[:48], callback_data="albumtools:noop")] + controls)
        rows.append([InlineKeyboardButton("🔙 ابزارهای آلبوم", callback_data="album:tools")])
        await query.message.chat.send_message("برای تغییر ترتیب از فلش‌ها استفاده کن:", reply_markup=InlineKeyboardMarkup(rows))
        return

    if data.startswith("albumtools:move:"):
        _, _, raw_idx, direction = data.split(":")
        tracks = context.user_data.get("album_tracks", [])
        pos = next((i for i,t in enumerate(tracks) if int(t.get("index",-1)) == int(raw_idx)), None)
        if pos is not None:
            target = pos - 1 if direction == "up" else pos + 1
            if 0 <= target < len(tracks): tracks[pos], tracks[target] = tracks[target], tracks[pos]
        # refresh the reorder controls
        rows=[]
        for i,item in enumerate(tracks):
            title=get_tags(item["path"]).get("title","—"); controls=[]
            if i>0: controls.append(InlineKeyboardButton("⬆️",callback_data=f"albumtools:move:{item['index']}:up"))
            if i<len(tracks)-1: controls.append(InlineKeyboardButton("⬇️",callback_data=f"albumtools:move:{item['index']}:down"))
            rows.append([InlineKeyboardButton(f"{i+1}. {title}"[:48],callback_data="albumtools:noop")]+controls)
        rows.append([InlineKeyboardButton("🔙 ابزارهای آلبوم",callback_data="album:tools")])
        await query.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(rows))
        return

    if data == "albumtools:filters":
        await safe_delete_message(query.message)
        tracks=context.user_data.get("album_tracks",[])
        missing,duplicates=_album_missing_and_duplicates(tracks)
        lines=["🔎 **بررسی آلبوم**",f"تعداد ترک‌ها: {len(tracks)}",f"بدون شماره ترک: {len(missing)}",f"شماره تکراری: {len(duplicates)}"]
        if missing: lines.append("\nبدون شماره: "+", ".join(str(t['index']) for t in missing))
        if duplicates: lines.append("\nتکراری: "+", ".join(f"{a['index']} و {b['index']} (دیسک {k[0]}، ترک {k[1]})" for a,b,k in duplicates))
        await query.message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ابزارهای آلبوم",callback_data="album:tools")]]), parse_mode=ParseMode.MARKDOWN)
        return

    if data == "albumtools:copy":
        await safe_delete_message(query.message)
        context.user_data["waiting"] = "albumtools_copy_fields"
        await send_temporary_chat_prompt(query.message.chat, context, "فیلدهایی را که می‌خواهی کپی شوند انتخاب کن:", reply_markup=copy_field_keyboard())
        return

    if data.startswith("copyfield:"):
        key = data.split(":", 1)[1]
        if key == "cancel":
            await safe_delete_message(query.message)
            await query.message.chat.send_message("کپی تگ لغو شد.", reply_markup=album_tools_keyboard())
            return
        allowed = {"title", "artist", "album", "year", "genre", "albumartist", "composer", "publisher", "lyrics", "comment"}
        if key not in allowed:
            await query.answer("فیلد نامعتبر است.", show_alert=True)
            return
        context.user_data["albumtools_copy_keys"] = [key]
        context.user_data["waiting"] = "albumtools_copy_source"
        await safe_delete_message(query.message)
        await send_temporary_chat_prompt(query.message.chat, context, "شماره ترک مبدأ را بفرست:", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 ابزارهای آلبوم", callback_data="album:tools")]]))
        return

    if data == "albumtools:convert_artist":
        await safe_delete_message(query.message)
        tracks = context.user_data.get("album_tracks", [])
        if not tracks:
            await query.message.chat.send_message("آلبوم فعالی برای Convert Artist وجود ندارد.", reply_markup=album_tools_keyboard())
            return
        context.user_data.pop("cvartist_pending", None)
        sent = await query.message.chat.send_message(
            "🔄 **تبدیل هنرمند**\n\nنوع تبدیل را انتخاب کن. سایر تگ‌ها و کاور حفظ می‌شوند.",
            reply_markup=convert_artist_menu_keyboard(),
            parse_mode=ParseMode.MARKDOWN,
        )
        nav_push(context, "convert_artist", sent.message_id, parent="album_tools")
        return

    if data.startswith("cvartist:"):
        action = data.split(":", 1)[1]
        await safe_delete_message(query.message)
        tracks = context.user_data.get("album_tracks", [])
        if not tracks:
            await query.message.chat.send_message("آلبوم فعالی وجود ندارد.", reply_markup=album_tools_keyboard())
            return
        if action == "find_replace":
            context.user_data["waiting"] = "cvartist_find"
            context.user_data.pop("cvartist_pending", None)
            await query.message.chat.send_message(
                "متن دقیق برای جستجو در فیلد Artist را بفرست:",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 تبدیل هنرمند", callback_data="albumtools:convert_artist")]]),
            )
            return
        if action == "set_artist":
            context.user_data["waiting"] = "cvartist_set"
            await query.message.chat.send_message(
                "نام جدید Artist را بفرست (اعمال روی همه ترک‌های آلبوم):",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 تبدیل هنرمند", callback_data="albumtools:convert_artist")]]),
            )
            return
        # immediate actions
        changed = 0
        skipped = 0
        backups = []
        try:
            for t in tracks:
                path = t.get("path")
                if not path or not os.path.isfile(path):
                    skipped += 1
                    continue
                tags = get_tags(path)
                cover = get_cover(path)
                artist = (tags.get("artist") or "").strip()
                albumartist = (tags.get("albumartist") or "").strip()
                new_artist = artist
                new_albumartist = albumartist
                if action == "from_albumartist":
                    if not albumartist:
                        skipped += 1
                        continue
                    new_artist = albumartist
                elif action == "to_albumartist":
                    if not artist:
                        skipped += 1
                        continue
                    new_albumartist = artist
                elif action == "reformat_main":
                    main_artists = context.user_data.get("main_artists") or []
                    title = (tags.get("title") or "").strip() or "Unknown"
                    # rebuild artist display using same ordering rules as filename helper
                    parts = split_artists(artist) if artist else []
                    if main_artists:
                        main_norm = {normalize_name(a) for a in main_artists}
                        ordered_mains = [a for a in main_artists if any(normalize_name(p) == normalize_name(a) for p in parts)] or list(main_artists)
                        guests = [p for p in parts if normalize_name(p) not in main_norm]
                        if ordered_mains and guests:
                            new_artist = " , ".join(ordered_mains) + " Ft. " + " , ".join(guests)
                        elif ordered_mains:
                            new_artist = " , ".join(ordered_mains)
                        else:
                            new_artist = " , ".join(parts) if parts else artist
                    else:
                        skipped += 1
                        continue
                else:
                    skipped += 1
                    continue
                backup_path = path + ".cvartist.bak"
                shutil.copy2(path, backup_path)
                backups.append((path, backup_path))
                if new_artist != artist:
                    set_tag(path, "artist", new_artist)
                if new_albumartist != albumartist:
                    set_tag(path, "albumartist", new_albumartist)
                if cover:
                    try:
                        set_cover(path, cover[0], cover[1] if len(cover) > 1 else "image/jpeg")
                    except Exception:
                        pass
                changed += 1
            for _, bp in backups:
                if os.path.exists(bp):
                    os.remove(bp)
            record_stat(edit_ops=changed, tracks_processed=changed, ops_success=1 if changed else 0)
            await query.message.chat.send_message(
                f"✅ Convert Artist انجام شد.\nتغییر یافته: {changed}\nرد شده: {skipped}",
                reply_markup=convert_artist_menu_keyboard(),
            )
        except Exception as exc:
            for path, bp in reversed(backups):
                if os.path.exists(bp):
                    shutil.copy2(bp, path)
                    os.remove(bp)
            record_stat(ops_failed=1)
            await query.message.chat.send_message(f"❌ خطا؛ تغییرات برگشت داده شد.\n{exc}", reply_markup=convert_artist_menu_keyboard())
        return

    if data == "albumtools:noop":
        return

    # ---------- حذف یک آرتیست از فیلد Artist تمام ترک‌های آلبوم ----------
    if data == "album:remove_artist":
        await safe_delete_message(query.message)
        tracks = context.user_data.get("album_tracks", [])
        if not tracks:
            await query.message.chat.send_message("آلبوم فعالی برای ویرایش وجود ندارد.")
            return
        context.user_data["waiting"] = "album_remove_artist_name"
        context.user_data.pop("album_remove_artist_pending", None)
        await query.message.reply_text(
            "نام دقیق آرتیست یا نام تبلیغاتی را که باید از فیلد Artist حذف شود بفرست.\n\n"
            "مثال: Promo Channel\n"
            "فقط تطبیق کامل نام حذف می‌شود؛ نام خواننده‌های دیگر دست‌نخورده می‌ماند.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")]]),
        )
        return

    if data == "album:remove_artist_cancel":
        await safe_delete_message(query.message)
        context.user_data.pop("album_remove_artist_pending", None)
        await show_album_overview(query, context)
        return

    if data == "album:remove_artist_confirm":
        await safe_delete_message(query.message)
        pending = context.user_data.pop("album_remove_artist_pending", None)
        if not pending:
            await query.message.reply_text("درخواست حذف منقضی شده؛ دوباره از منوی آلبوم شروع کن.")
            return
        target_norm = normalize_name(pending["name"])
        backups = []
        changed = []
        try:
            for item in pending["matches"]:
                track_path = item["path"]
                if not os.path.isfile(track_path):
                    raise RuntimeError(f"فایل ترک {item.get('index')} پیدا نشد.")
                backup_path = track_path + ".removeartist.bak"
                shutil.copy2(track_path, backup_path)
                backups.append((track_path, backup_path))
                current = str(get_tags(track_path).get("artist", "") or "").strip()
                remaining = [part for part in split_artists(current) if normalize_name(part) != target_norm]
                new_artist = " & ".join(remaining) if remaining else ""
                # Write directly so failures trigger rollback instead of being swallowed by set_tag.
                audio_file = mt_load(track_path)
                mt_key = MT_KEYS.get("artist", "artist")
                if new_artist:
                    audio_file[mt_key] = new_artist
                else:
                    try:
                        audio_file.remove_tag(mt_key)
                    except Exception:
                        pass
                audio_file.save()
                changed.append(item.get("index"))
            for _, backup_path in backups:
                if os.path.exists(backup_path):
                    os.remove(backup_path)
        except Exception as exc:
            for track_path, backup_path in reversed(backups):
                if os.path.exists(backup_path):
                    shutil.copy2(backup_path, track_path)
                    os.remove(backup_path)
            await query.message.reply_text(f"حذف انجام نشد؛ تغییرات برگشت داده شد.\nجزئیات: {exc}")
            return
        await query.message.reply_text(
            f"✅ نام «{pending['name']}» از فیلد Artist تعداد {len(changed)} ترک حذف شد.\n"
            f"ترک‌های بدون فایل قابل‌ویرایش و ردشده: {pending['skipped']}"
        )
        await show_album_overview(query, context)
        return

    # ---------- حالت آلبوم ----------


    if data.startswith("afield:"):
        key = data.split(":", 1)[1]
        if key == "cancel":
            await safe_delete_message(query.message)
            await show_album_overview(query, context)
            return
        context.user_data["waiting"] = "album_all_value"
        context.user_data["album_all_key"] = key
        await safe_delete_message(query.message)
        await send_temporary_chat_prompt(
            query.message.chat, context,
            f"مقدار جدید برای **{FIELDS.get(key, key)}** را بفرست (اعمال روی همه ترک‌ها):",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")]]),
        )
        return

    if data.startswith("gfield:"):
        key = data.split(":", 1)[1]
        if key == "cancel":
            await safe_delete_message(query.message)
            await show_album_overview(query, context)
            return
        context.user_data["waiting"] = "album_selected_value"
        context.user_data["album_selected_key"] = key
        await safe_delete_message(query.message)
        await send_temporary_chat_prompt(
            query.message.chat, context,
            f"مقدار جدید برای **{FIELDS.get(key, key)}** را بفرست (اعمال روی ترک‌های انتخاب‌شده):",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")]]),
        )
        return

    if data == "album:exit":
        # Cancel album mode session
        album_folder = context.user_data.get("album_folder")
        if album_folder and os.path.isdir(album_folder):
            shutil.rmtree(album_folder, ignore_errors=True)
        for k in ("album_mode", "editing_album_track", "album_tracks", "main_artists", "album_name",
                  "album_folder", "album_summary_draft", "album_summary_confirmed", "waiting",
                  "album_main_artists_draft", "album_name_draft",
                  "af_album_tracks", "album_selected", "album_seen_message_ids", "album_receive_attempt"):
            context.user_data.pop(k, None)
        context.user_data["album_mode"] = False
        context.user_data["waiting"] = None
        await finish_progress_dashboard(context, "album", keep=False)
        await safe_delete_message(query.message)
        await query.message.chat.send_message(
            "✅ از حالت آلبوم خارج شدی.",
            reply_markup=main_reply_keyboard(),
        )
        return

    if data == "album:pick_tracks":
        tracks = context.user_data.get("album_tracks", [])
        await safe_delete_message(query.message)
        sent = await query.message.chat.send_message(
            "✏️ یک ترک را برای ویرایش انتخاب کن:",
            reply_markup=album_track_pick_keyboard(tracks, page=0),
        )
        nav_push(context, "album_pick", sent.message_id, parent="album_menu")
        return

    if data.startswith("album:pickpage:"):
        try:
            page = int(data.split(":")[2])
        except Exception:
            page = 0
        tracks = context.user_data.get("album_tracks", [])
        try:
            await safe_edit_reply_markup(query.message, reply_markup=album_track_pick_keyboard(tracks, page=page))
        except TelegramError:
            await query.message.chat.send_message(
                "✏️ یک ترک را برای ویرایش انتخاب کن:",
                reply_markup=album_track_pick_keyboard(tracks, page=page),
            )
        return

    if data == "album:pick_back":
        await safe_delete_message(query.message)
        await show_album_overview(query, context)
        return

    if data == "album:finish":
        await safe_delete_message(query.message)
        tracks = context.user_data.get("album_tracks", [])
        if not tracks:
            await query.message.reply_text("هنوز هیچ ترکی دریافت نشده.")
            return
        main_artists = context.user_data.get("main_artists", [])
        sort_album_tracks(tracks)
        for t in tracks:
            p = t.get("path")
            if not p or not os.path.isfile(p):
                continue
            tags = get_tags(p)
            artist = tags.get("artist", "—")
            set_tag(p, "albumartist", " , ".join(main_artists) if main_artists else artist)
            album_name = context.user_data.get("album_name")
            if album_name:
                set_tag(p, "album", album_name)
        # دیگر فایل جدید به آلبوم اضافه نشود
        context.user_data["album_mode"] = False
        await finish_progress_dashboard(context, "album", keep=False)
        await show_album_overview(query, context)
        return

    if data == "album:select_menu":
        await safe_delete_message(query.message)
        tracks = context.user_data.get("album_tracks", [])
        context.user_data["album_selected"] = []
        await query.message.chat.send_message("ترک‌هایی را که می‌خواهی ویرایش گروهی شوند انتخاب کن:", reply_markup=album_select_keyboard(tracks, set()))
        return

    if data == "album:select_all":
        tracks = context.user_data.get("album_tracks", [])
        context.user_data["album_selected"] = [t.get("index") for t in tracks]
        await safe_edit_reply_markup(query.message, reply_markup=album_select_keyboard(tracks, set(context.user_data["album_selected"])))
        return

    if data == "album:select_none":
        tracks = context.user_data.get("album_tracks", [])
        context.user_data["album_selected"] = []
        await safe_edit_reply_markup(query.message, reply_markup=album_select_keyboard(tracks, set()))
        return

    if data.startswith("album:select:"):
        idx = int(data.split(":")[2])
        selected = set(context.user_data.get("album_selected", []))
        if idx in selected: selected.remove(idx)
        else: selected.add(idx)
        context.user_data["album_selected"] = sorted(selected)
        await safe_edit_reply_markup(query.message, reply_markup=album_select_keyboard(context.user_data.get("album_tracks", []), selected))
        return

    if data == "album:select_done":
        selected = context.user_data.get("album_selected", [])
        if not selected:
            await query.message.reply_text("حداقل یک ترک را انتخاب کن.")
            return
        if context.user_data.pop("albumtools_copy_mode", False):
            await safe_delete_message(query.message)
            source = _album_track_by_index(context.user_data.get("album_tracks", []), context.user_data.get("albumtools_copy_source"))
            targets = [t for t in context.user_data.get("album_tracks", []) if t.get("index") in set(selected) and t is not source]
            keys = context.user_data.get("albumtools_copy_keys", [])
            backups=[]
            try:
                src_tags=get_tags(source["path"])
                for item in targets:
                    path=item["path"]; backup=path+".v43bak"; shutil.copy2(path,backup); backups.append((path,backup))
                    for key in keys:
                        val=src_tags.get(key,"—")
                        if val not in (None,"","—"): set_tag(path,key,val)
            except Exception as exc:
                for path,backup in reversed(backups):
                    if os.path.exists(backup): shutil.copy2(backup,path); os.remove(backup)
                await query.message.chat.send_message(f"کپی تگ انجام نشد و تغییرات برگشت داده شد: {exc}")
                return
            for _,backup in backups:
                if os.path.exists(backup): os.remove(backup)
            context.user_data["album_selected"]=[]
            await query.message.chat.send_message(f"✅ {len(targets)} ترک با فیلدهای انتخاب‌شده به‌روزرسانی شد.")
            await show_album_overview(query,context)
            return
        context.user_data["waiting"] = "album_selected_field"
        await safe_delete_message(query.message)
        sent = await query.message.chat.send_message(
            f"✅ {len(selected)} ترک انتخاب شد. فیلد موردنظر را انتخاب کن:",
            reply_markup=field_pick_keyboard("gfield"),
        )
        nav_push(context, "group_field", sent.message_id, parent="album_menu")
        return
        return

    if data == "album:back":
        # Keep the Album Summary itself visible; other transient screens are removed.
        current_text = getattr(query.message, "text", None) or getattr(query.message, "caption", None) or ""
        is_album_summary = "Album Summary" in current_text
        is_saved_media = bool(getattr(query.message, "audio", None) or getattr(query.message, "document", None))
        if not is_album_summary and not is_saved_media:
            await safe_delete_message(query.message)
        await show_album_overview(query, context)
        return

    if data.startswith("album:edit:"):
        await safe_delete_message(query.message)
        idx = int(data.split(":")[2])
        tracks = context.user_data.get("album_tracks", [])
        track = next((t for t in tracks if t["index"] == idx), None)
        if not track:
            return
        context.user_data["path"] = track["path"]
        context.user_data["folder"] = context.user_data["album_folder"]
        context.user_data["filename"] = Path(track["original_name"]).stem
        context.user_data["editing_album_track"] = True
        context.user_data["original_cover"] = track.get("original_cover")
        context.user_data["original_duration"] = track.get("original_duration")
        await show_editor(update, context, is_album=True)
        return

    if data == "action:unreleased":
        await safe_delete_message(query.message)
        if not path or not os.path.exists(path):
            await query.message.reply_text("اول یک آهنگ را باز کن.")
            return
        has_cover = UNRELEASED_COVER_FILE.exists()
        rows = []
        if has_cover:
            rows.append([InlineKeyboardButton("🖼️ جایگزینی کاور با کاور پیش‌فرض", callback_data="unrel:replace")])
        else:
            rows.append([InlineKeyboardButton("🖼️ کاور پیش‌فرض ثبت نشده", callback_data="unrel:no_cover")])
        rows.extend([
            [InlineKeyboardButton("⏭ حفظ کاور فعلی و فقط تغییر تگ", callback_data="unrel:keep")],
            [InlineKeyboardButton("❌ لغو عملیات", callback_data="unrel:cancel")],
        ])
        await query.message.reply_text(
            "🏷️ **Unreleased Track**\n\nیکی از گزینه‌ها را انتخاب کن:",
            reply_markup=InlineKeyboardMarkup(rows), parse_mode=ParseMode.MARKDOWN,
        )
        return
    if data == "unrel:no_cover":
        await safe_delete_message(query.message)
        await query.message.chat.send_message("ابتدا از منوی مدیریت کاور، یک تصویر پیش‌فرض ثبت کن.")
        await show_editor(update, context, is_album=context.user_data.get("editing_album_track", False))
        return

    if data == "album:all":
        await safe_delete_message(query.message)
        sent = await query.message.chat.send_message(
            "کدام فیلد را می‌خواهی روی **همه ترک‌ها** اعمال کنی؟",
            reply_markup=field_pick_keyboard("afield"),
            parse_mode=ParseMode.MARKDOWN,
        )
        nav_push(context, "album_all_field", sent.message_id, parent="album_menu")

    if data == "album:defaults":
        tracks = context.user_data.get("album_tracks", [])
        if not tracks:
            await query.message.reply_text("ترکی وجود ندارد.")
            return
        if context.user_data.get("op_busy"):
            await query.answer("عملیات در حال انجام است.", show_alert=False)
            return
        context.user_data["op_busy"] = True
        await safe_delete_message(query.message)
        status = await query.message.chat.send_message("⏳ در حال اعمال تگ‌های پیش‌فرض هستیم...")
        try:
            for dots in (".", "..", "..."):
                await asyncio.sleep(1)
                try:
                    await status.edit_text(f"⏳ در حال اعمال تگ‌های پیش‌فرض هستیم{dots}")
                except Exception:
                    pass
            user_id = query.from_user.id
            defaults = get_user_defaults(user_id)["album"]
            applied = 0
            for t in tracks:
                p = t.get("path")
                if not p or not os.path.isfile(p):
                    continue
                apply_defaults_to_file(p, defaults, is_single=False)
                if t.get("original_cover"):
                    restore_cover_from_backup(p, t["original_cover"])
                applied += 1
            try:
                await status.edit_text(f"✅ تگ‌های پیش‌فرض آلبوم روی {applied} ترک اعمال شد.")
            except Exception:
                await query.message.chat.send_message(f"✅ تگ‌های پیش‌فرض آلبوم روی {applied} ترک اعمال شد.")
            await show_album_overview(query, context)
        finally:
            context.user_data["op_busy"] = False
        return

    if data == "album:summary":
        await safe_delete_message(query.message)
        await send_album_summary(query, context)
        return

    if data.startswith("albumsummary:"):
        draft = context.user_data.get("album_summary_draft")
        if not draft:
            await query.message.reply_text("خلاصه فعالی برای ویرایش وجود ندارد. دوباره Album Summary را باز کن.")
            return
        action = data.split(":", 1)[1]
        entries = draft.get("entries", [])
        if action == "menu":
            # Keep the Album Summary message; open editor UI as a new message
            draft_text = build_album_summary_text(entries, context.user_data.get("main_artists", []), draft.get("album_name", ""))
            await query.message.reply_text(
                "✏️ ویرایش خلاصه آلبوم:",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("➕ افزودن آهنگ", callback_data="albumsummary:add")],
                    [InlineKeyboardButton("✏️ ویرایش آهنگ موجود", callback_data="albumsummary:edit")],
                    [InlineKeyboardButton("🗑 حذف آهنگ", callback_data="albumsummary:delete")],
                    [InlineKeyboardButton("✅ تأیید و ثبت خلاصه", callback_data="albumsummary:confirm")],
                    [InlineKeyboardButton("↩️ لغو ویرایش", callback_data="albumsummary:cancel")],
                ]),
            )
        elif action == "add":
            try:
                await query.message.delete()
            except TelegramError:
                pass
            context.user_data["waiting"] = "albumsummary:add_position"
            await send_temporary_chat_prompt(query.message.chat, context, f"جایگاه آهنگ جدید را مشخص کن (۱ تا {len(entries)+1}):")
        elif action == "edit":
            try:
                await query.message.delete()
            except TelegramError:
                pass
            if not entries:
                await query.message.chat.send_message("فهرست آهنگ خالی است.")
            else:
                context.user_data["waiting"] = "albumsummary:edit_position"
                await send_temporary_chat_prompt(query.message.chat, context, f"شماره آهنگی را که می‌خواهی ویرایش کنی بفرست (۱ تا {len(entries)}):")
        elif action == "delete":
            try:
                await query.message.delete()
            except TelegramError:
                pass
            if not entries:
                await query.message.chat.send_message("فهرست آهنگ خالی است.")
            else:
                context.user_data["waiting"] = "albumsummary:delete_position"
                await send_temporary_chat_prompt(query.message.chat, context, f"شماره آهنگی را که می‌خواهی حذف کنی بفرست (۱ تا {len(entries)}):")
        elif action == "confirm":
            try:
                await query.message.delete()
            except TelegramError:
                pass
            # Store only the edited summary text/data; never mutate MP3 tags or files.
            context.user_data["album_summary_confirmed"] = dict(draft)
            context.user_data["album_summary_draft"] = None
            context.user_data["waiting"] = None
            final_text = build_album_summary_text(entries, context.user_data.get("main_artists", []), draft.get("album_name", ""))
            await query.message.reply_text("✅ خلاصه آلبوم نهایی شد:\n\n" + final_text, parse_mode=ParseMode.MARKDOWN)
        elif action == "cancel":
            try:
                await query.message.delete()
            except TelegramError:
                pass
            context.user_data["album_summary_draft"] = None
            context.user_data["waiting"] = None
            # The original Album Summary message is intentionally kept visible.
            return
        return

    if data == "album:save_all":
        await save_album_all(query, context)
        return

    # ---------- Auto Forward callbacks ----------
    if isinstance(data, str) and data.startswith("autofw:"):
        uid = query.from_user.id if query.from_user else None
        if not can_auto_forward(uid):
            await query.message.reply_text(
                "⛔ شما اجازه استفاده از قابلیت Auto Forward را ندارید. این قابلیت فقط برای مالک و ادمین‌های ربات فعال است."
            )
            return

        # Single / Archive: autofw:single:1 or autofw:archive:2 (legacy autofw:single → slot 1)
        if data.startswith("autofw:single") or data.startswith("autofw:archive"):
            parts = data.split(":")
            slot = parts[2] if len(parts) >= 3 else "1"
            ch = get_af_destination(context, slot, uid)
            if not ch:
                await query.message.reply_text("کانال مقصد انتخاب‌شده تنظیم نشده یا در دسترس نیست.")
                return
            info = context.user_data.get("af_last_output")
            if not info or not info.get("output_path"):
                await query.message.reply_text("فایل خروجی برای Auto Forward در دسترس نیست. دوباره Save کن.")
                return
            st = _status_for_slot(info, slot)
            if st == "sending":
                await query.message.reply_text("در حال ارسال است؛ لطفاً صبر کن.")
                return
            if st == "sent":
                await query.message.reply_text("این آهنگ قبلاً با موفقیت به این کانال ارسال شده است.")
                return
            _set_status_for_slot(info, slot, "sending")
            status, detail = await send_processed_to_channel(
                context.bot,
                ch["chat_id"],
                info["output_path"],
                filename=info.get("filename") or "track.mp3",
                title=info.get("title"),
                performer=info.get("performer"),
                duration=info.get("duration"),
                cover=info.get("cover"),
                user_id=uid,
                caption_mode=("fa" if str(slot).startswith("dyn_") else ("main" if str(slot) == "1" else "fa")),
                artist=info.get("performer"),
            )
            _set_status_for_slot(info, slot, status)
            label = af_destination_label(context, slot, uid)
            if status == "sent":
                await update_full_archive_counter_after_success(
                    context.bot, uid, int(ch["chat_id"]),
                    tracks_delta=1,
                    operation_id=f"single:{info.get('operation_id') or uuid.uuid4().hex}:{int(ch['chat_id'])}",
                )
                extra = " (به‌صورت Document)" if detail == "document" else ""
                await query.message.reply_text(f"✅ با موفقیت به «{label}» ارسال شد{extra}.")
            elif status == "unknown":
                await query.message.reply_text(
                    f"⚠️ وضعیت ارسال به «{label}» نامشخص است.\n{detail}\n"
                    "لطفاً کانال را بررسی کن. برای جلوگیری از ارسال تکراری، دوباره ارسال خودکار انجام نشد."
                )
            else:
                await query.message.reply_text(f"❌ ارسال به «{label}» ناموفق بود.\n{detail}\nمی‌تونی دوباره دکمه را بزنی.")
            return

        if data.startswith("autofw:album_toggle:"):
            parts = data.split(":")
            try:
                slot = parts[2]
                idx = int(parts[3])
            except (IndexError, ValueError):
                return
            tracks = context.user_data.get("af_album_tracks") or []
            for t in tracks:
                if t.get("index") == idx and _status_for_slot(t, slot) in ("pending", "failed"):
                    t["selected"] = not bool(t.get("selected", False))
                    break
            try:
                await query.message.edit_reply_markup(
                    reply_markup=af_album_selected_keyboard(tracks, slot, context, uid)
                )
            except TelegramError:
                pass
            return

        if data.startswith("autofw:album_noop:"):
            await query.answer("این ترک قابل انتخاب مجدد نیست.", show_alert=False)
            return

        if data.startswith("autofw:album_all:"):
            slot = data.split(":")[2]
            tracks = context.user_data.get("af_album_tracks") or []
            for t in tracks:
                if _status_for_slot(t, slot) in ("pending", "failed"):
                    t["selected"] = True
            try:
                await query.message.edit_reply_markup(
                    reply_markup=af_album_selected_keyboard(tracks, slot, context, uid)
                )
            except TelegramError:
                pass
            return

        if data.startswith("autofw:album_none:"):
            slot = data.split(":")[2]
            tracks = context.user_data.get("af_album_tracks") or []
            for t in tracks:
                t["selected"] = False
            try:
                await query.message.edit_reply_markup(
                    reply_markup=af_album_selected_keyboard(tracks, slot, context, uid)
                )
            except TelegramError:
                pass
            return

        if data == "autofw:album_selected_menu":
            tracks = context.user_data.get("af_album_tracks") or []
            slot = str(context.user_data.get("af_album_slot") or "1")
            if not get_af_destination(context, slot, uid):
                await query.message.reply_text("ابتدا یکی از مقصدهای Auto Forward را از منوی اصلی انتخاب کن.")
                return
            context.user_data["af_album_view"] = "selected"
            try:
                await safe_edit_message_text(
                    query.message,
                    f"🎵 انتخاب ترک‌ها برای مقصد «{af_destination_label(context, slot, uid)}»:",
                    reply_markup=af_album_selected_keyboard(tracks, slot, context, uid),
                )
            except TelegramError:
                pass
            return

        if data == "autofw:album_back":
            tracks = context.user_data.get("af_album_tracks") or []
            context.user_data["af_album_view"] = "main"
            slot = str(context.user_data.get("af_album_slot") or "1")
            try:
                await safe_edit_message_text(
                    query.message,
                    f"🎛 منوی Auto Forward آلبوم\nمقصد فعلی: «{af_destination_label(context, slot, uid)}»",
                    reply_markup=af_album_main_keyboard(context, tracks, uid),
                )
            except TelegramError:
                pass
            return

        if data.startswith("autofw:album_slot:"):
            slot = data.split(":", 2)[2]
            if not get_af_destination(context, slot, uid):
                await query.message.reply_text("این مقصد دیگر در تنظیمات Dynamic Auto Forward وجود ندارد.")
                return
            context.user_data["af_album_slot"] = slot
            context.user_data["af_album_view"] = "main"
            tracks = context.user_data.get("af_album_tracks") or []
            try:
                await safe_edit_message_text(
                    query.message,
                    f"🎛 منوی Auto Forward آلبوم\nمقصد فعلی: «{af_destination_label(context, slot, uid)}»",
                    reply_markup=af_album_main_keyboard(context, tracks, uid),
                )
            except TelegramError:
                pass
            return

        if data.startswith("autofw:album_guest:"):
            try:
                _, _, idx_raw, chat_raw = data.split(":", 3)
                idx, chat_id = int(idx_raw), int(chat_raw)
            except (ValueError, TypeError):
                return
            tracks = context.user_data.get("af_album_tracks") or []
            track = _album_track_by_index(tracks, idx)
            dest = next((x for x in (track or {}).get("guest_destinations", [])
                         if int(x.get("chat_id", 0)) == chat_id), None)
            if not track or not dest:
                await query.answer("مقصد مهمان برای این ترک پیدا نشد.", show_alert=True)
                return
            if context.user_data.get("af_album_busy"):
                await query.answer("عملیات دیگری در حال اجراست؛ کمی صبر کن.", show_alert=False)
                return
            key = f"dyn_{chat_id}"
            st = _status_for_slot(track, key)
            if st == "sent":
                await query.answer("این ترک قبلاً به این آرشیو ارسال شده است.")
                return
            if st == "sending":
                await query.answer("در حال ارسال است.")
                return
            _set_status_for_slot(track, key, "sending")
            context.user_data["af_album_busy"] = True
            try:
                status, detail = await send_processed_to_channel(
                    context.bot, chat_id, track.get("output_path"),
                    filename=track.get("filename") or "track.mp3",
                    title=track.get("title"), performer=track.get("artist"),
                    duration=track.get("duration"), cover=track.get("cover"),
                    user_id=uid, caption_mode="fa", artist=track.get("artist"),
                )
            except Exception as exc:
                status, detail = "failed", str(exc)
            finally:
                context.user_data["af_album_busy"] = False
            _set_status_for_slot(track, key, status)
            label = dest.get("artist") or "Guest Archive"
            if status == "sent":
                await update_full_archive_counter_after_success(
                    context.bot, uid, chat_id,
                    tracks_delta=1,
                    operation_id=f"guest:{track.get('operation_id') or uuid.uuid4().hex}:{chat_id}",
                )
                await query.message.reply_text(f"✅ ترک «{track.get('title', '—')}» به آرشیو «{label}» ارسال شد.")
            elif status == "unknown":
                await query.message.reply_text(f"⚠️ وضعیت ارسال به «{label}» نامشخص است؛ کانال را بررسی کن.")
            else:
                await query.message.reply_text(f"❌ ارسال به «{label}» ناموفق بود. دوباره تلاش کن.")
            slot = str(context.user_data.get("af_album_slot") or "1")
            try:
                await query.message.edit_reply_markup(
                    reply_markup=af_album_selected_keyboard(tracks, slot, context, uid)
                )
            except TelegramError:
                pass
            return

        if data == "autofw:album_skip":
            context.user_data["album_mode"] = False
            context.user_data["album_tracks"] = []
            context.user_data.pop("af_album_tracks", None)
            context.user_data["af_album_busy"] = False
            await query.message.reply_text(
                "Auto Forward رد شد. از حالت آلبوم خارج شدی.",
                reply_markup=main_reply_keyboard(),
            )
            return

        # ---- Album Media Group via dedicated Source Channel (independent path) ----
        if data == "autofw:album_mg_send_active" or data.startswith("autofw:album_mg_send:"):
            slot = str(context.user_data.get("af_album_slot") or "1") if data == "autofw:album_mg_send_active" else data.rsplit(":", 1)[-1]
            dest = get_af_destination(context, slot, uid)
            source1 = get_af_channel(context, "source", uid)
            if not source1:
                await query.message.reply_text(
                    "کانال Source تنظیم نشده است.\n"
                    "برای Media Group ابتدا /addsource را برای کانال واسطه (staging) تنظیم کن."
                )
                return
            if not dest:
                await query.message.reply_text(
                    f"مقصد «{af_destination_label(context, slot, uid)}» تنظیم نشده یا در دسترس نیست."
                )
                return
            if int(source1["chat_id"]) == int(dest["chat_id"]):
                await query.message.reply_text(
                    "برای Media Group باید کانال Source و کانال مقصد متفاوت باشند.\n"
                    "با /addsource یک کانال واسطه جدا و یک مقصد متفاوت برای ارسال انتخاب کن."
                )
                return
            tracks = context.user_data.get("af_album_tracks") or []
            if context.user_data.get("af_album_busy"):
                await query.message.reply_text("در حال ارسال است؛ لطفاً صبر کن.")
                return
            targets = [
                t for t in tracks
                if t.get("selected")
                and _status_for_slot(t, slot) in ("pending", "failed")
            ]
            if not targets:
                # if nothing selected, use all pending/failed
                targets = [t for t in tracks if _status_for_slot(t, slot) in ("pending", "failed")]
            targets = sorted(targets, key=lambda t: (t.get("index") is None, t.get("index", 0)))
            if len(targets) < 2:
                await query.message.reply_text(
                    f"برای Media Group حداقل ۲ ترک لازم است (الان {len(targets)}).\n"
                    "برای یک ترک از «ارسال انتخاب‌شده‌ها» استفاده کن."
                )
                return
            context.user_data["af_album_busy"] = True
            try:
                # Match the single-track AF flow: cover + the exact Album Summary
                # must be posted to the chosen destination before any audio group.
                if not await ensure_album_cover_posted(context.bot, context, int(dest["chat_id"])):
                    await query.message.reply_text(
                        "❌ ارسال کاور/خلاصه آلبوم ناموفق بود؛ برای حفظ ترتیب، ارسال Media Group شروع نشد. دوباره تلاش کن."
                    )
                    return
                summary = await run_album_media_group_pipeline(
                    context,
                    owner_id=uid,
                    source1_chat_id=int(source1["chat_id"]),
                    dest_chat_id=int(dest["chat_id"]),
                    targets=targets,
                    dest_slot=str(slot),
                    progress_message=query.message,
                )
                await query.message.reply_text(summary)
                # Pin only after the complete album (not merely a selected subset)
                # has been delivered successfully to this destination.
                expected_count = int(context.user_data.get("af_album_expected_track_count") or len(tracks))
                if (tracks and len(tracks) == expected_count and
                        all(_status_for_slot(item, slot) == "sent" for item in tracks)):
                    album_key = str(tracks[0].get("album_operation_id") or uuid.uuid4().hex)
                    await update_full_archive_counter_after_success(
                        context.bot, uid, int(dest["chat_id"]), albums_delta=1,
                        operation_id=f"album-complete:{album_key}:{int(dest['chat_id'])}",
                    )
                    await pin_album_cover_if_complete(
                        context.bot, context, int(dest["chat_id"]), slot, uid
                    )
            except Exception as exc:
                print("album MG pipeline error:", repr(exc))
                await query.message.reply_text(f"❌ خطای Media Group: {exc}")
            finally:
                context.user_data["af_album_busy"] = False
            try:
                await query.message.edit_reply_markup(reply_markup=af_album_main_keyboard(context, tracks, uid))
            except TelegramError:
                pass
            return

        if data == "autofw:album_mg_cleanup":
            op_id = context.user_data.get("af_mg_last_op_id")
            if not op_id:
                await query.message.reply_text("عملیات Media Group فعالی برای پاک‌سازی پیدا نشد.")
                return
            store = get_mg_store()
            op = store.get_operation(op_id)
            if not op:
                await query.message.reply_text("شناسه عملیات نامعتبر است.")
                return
            if not store.groups_all_sent(op_id) and op.get("status") not in (
                album_media_group.ST_CLEANUP_PENDING,
                album_media_group.ST_COMPLETED,
            ):
                await query.message.reply_text(
                    "پاک‌سازی Source Channel فقط پس از ارسال موفق تمام گروه‌ها مجاز است."
                )
                return
            ok, detail = await cleanup_source1_for_op(context.bot, store, op_id)
            await query.message.reply_text(detail)
            return

        if (data.startswith("autofw:album_send:") or data.startswith("autofw:album_retry:")
                or data == "autofw:album_playlist_selected"):
            if data == "autofw:album_playlist_selected":
                slot = "1"
                is_retry = False
            else:
                slot = data.split(":")[2]
                is_retry = data.startswith("autofw:album_retry:")
            ch = get_af_destination(context, slot, uid)
            if not ch:
                await query.message.reply_text("مقصد انتخاب‌شده تنظیم نشده یا در دسترس نیست.")
                return
            tracks = context.user_data.get("af_album_tracks") or []
            if context.user_data.get("af_album_busy"):
                await query.message.reply_text("در حال ارسال است؛ لطفاً صبر کن.")
                return
            if is_retry:
                targets = [t for t in tracks if _status_for_slot(t, slot) == "failed"]
                for t in targets:
                    t["selected"] = True
            else:
                targets = [
                    t for t in tracks
                    if t.get("selected")
                    and _status_for_slot(t, slot) in ("pending", "failed")
                ]
            if not targets:
                await query.message.reply_text("هیچ ترک مجازی برای ارسال انتخاب نشده است.")
                return
            context.user_data["af_album_busy"] = True
            targets = [t for t in targets if _status_for_slot(t, slot) != "sent"]
            targets = sorted(targets, key=lambda t: (t.get("index") is None, t.get("index", 0)))
            sent_n = failed_n = unknown_n = 0
            if not await ensure_album_cover_posted(context.bot, context, int(ch["chat_id"])):
                context.user_data["af_album_busy"] = False
                await query.message.reply_text(
                    "❌ ارسال کاور آلبوم ناموفق بود؛ برای حفظ ترتیب، ارسال آهنگ‌ها شروع نشد. دوباره تلاش کن."
                )
                return
            for i, t in enumerate(targets):
                if _status_for_slot(t, slot) == "sent":
                    continue
                _set_status_for_slot(t, slot, "sending")
                if i == 0 or i == len(targets) - 1 or i % 5 == 0:
                    try:
                        await safe_edit_reply_markup(
                            query.message,
                            reply_markup=af_album_selected_keyboard(tracks, slot, context, uid),
                        )
                    except TelegramError:
                        pass
                status, detail = await send_processed_to_channel(
                    context.bot,
                    ch["chat_id"],
                    t.get("output_path"),
                    filename=t.get("filename") or "track.mp3",
                    title=t.get("title"),
                    performer=t.get("artist"),
                    duration=t.get("duration"),
                    cover=t.get("cover"),
                    user_id=uid,
                    caption_mode=("fa" if str(slot).startswith("dyn_") or str(slot) == "2" else "main"),
                    artist=t.get("artist") or t.get("performer"),
                )
                _set_status_for_slot(t, slot, status)
                t["selected"] = False
                if status == "sent":
                    sent_n += 1
                    await update_full_archive_counter_after_success(
                        context.bot, uid, int(ch["chat_id"]),
                        tracks_delta=1,
                        operation_id=f"album-track:{t.get('operation_id') or uuid.uuid4().hex}:{int(ch['chat_id'])}",
                    )
                elif status == "unknown":
                    unknown_n += 1
                else:
                    failed_n += 1
                if i + 1 < len(targets):
                    await asyncio.sleep(0.35)
            context.user_data["af_album_busy"] = False
            expected_track_count = int(context.user_data.get("af_album_expected_track_count") or len(tracks))
            if tracks and len(tracks) == expected_track_count and all(
                _status_for_slot(track_item, slot) == "sent" for track_item in tracks
            ):
                album_key = str(tracks[0].get("album_operation_id") or uuid.uuid4().hex)
                await update_full_archive_counter_after_success(
                    context.bot, uid, int(ch["chat_id"]),
                    albums_delta=1,
                    operation_id=f"album-complete:{album_key}:{int(ch['chat_id'])}",
                )
                await pin_album_cover_if_complete(
                    context.bot, context, int(ch["chat_id"]), slot, uid
                )
            try:
                display_slot = str(context.user_data.get("af_album_slot") or slot)
                await query.message.edit_reply_markup(
                    reply_markup=af_album_selected_keyboard(tracks, display_slot, context, uid)
                )
            except TelegramError:
                pass
            label = af_destination_label(context, slot, uid)
            parts = [f"✅ موفق: {sent_n}", f"❌ ناموفق: {failed_n}"]
            if unknown_n:
                parts.append(f"❓ نامشخص: {unknown_n}")
            msg = f"گزارش Auto Forward آلبوم → {label}:\n" + " | ".join(parts)
            if failed_n:
                msg += "\nترک‌های ناموفق را می‌توانی دوباره انتخاب یا از «تلاش مجدد ناموفق‌ها» استفاده کنی."
            if unknown_n:
                msg += "\nبرای موارد نامشخص کانال را بررسی کن؛ ارسال خودکار مجدد انجام نشد."
            await query.message.reply_text(msg)
            return

        return

    # ---------- عملیات روی فیلد ----------
    if data.startswith("field:"):
        field = data.split(":", 1)[1]
        if not path or not os.path.exists(path):
            await query.message.reply_text("اول یک آهنگ بفرست.")
            return
        await safe_delete_message(query.message)
        # Read real value from file (or session filename) — do not rely only on DB keys
        if field == "filename":
            current = context.user_data.get("filename", "") or ""
        else:
            current = get_tags(path).get(field, "")
        is_empty = _field_is_empty(current)
        display_value = "❌" if is_empty else str(current)
        emoji = FIELD_EMOJI.get(field, "🏷️")
        name = FIELD_DISPLAY_NAME.get(field, FIELDS.get(field, field))
        # Minimal prompt: "🎵 Genre: Rap" or "🎵 Genre: ❌"
        prompt = f"{emoji} {name}: {display_value}"
        context.user_data["waiting"] = field
        context.user_data["waiting_mode"] = "field_edit"
        await send_temporary_chat_prompt(
            query.message.chat, context,
            prompt,
            reply_markup=field_action_keyboard(field, "" if is_empty else str(current)),
        )
        return

    if data.startswith(("add:", "replace:")):
        action, field = data.split(":", 1)
        if field == "filename" or field not in MT_KEYS:
            await query.answer("برای این فیلد تگ پیش‌فرضی تعریف نشده است!", show_alert=True)
            return
        if not path or not os.path.isfile(path):
            await query.answer("فایل آهنگ در دسترس نیست.", show_alert=True)
            return
        defaults_all = get_user_defaults(query.from_user.id)
        defaults_mode = "album" if context.user_data.get("editing_album_track", False) else "single"
        defaults = defaults_all.get(defaults_mode, {})
        default_value = str(defaults.get(field, "") or "").strip()
        if not default_value or _default_mode(defaults, field) != "apply":
            # Standard Telegram alert popup with OK — do not change file or menu
            await query.answer(
                "امکان انجام این عملیات وجود ندارد؛ مقدار Default Tag برای این فیلد تنظیم نشده است.",
                show_alert=True,
            )
            return
        if action == "replace":
            new_value = default_value
        else:
            # Add only when field already has content; still safe if somehow empty
            current_value = get_tags(path).get(field, "")
            current_value = "" if current_value in (None, "—") else str(current_value).strip()
            new_value = f"{current_value}\n\n{default_value}" if current_value else default_value
        try:
            await query.answer()  # success path acknowledgement
            await safe_delete_message(query.message)
            context.user_data["waiting"] = None
            context.user_data["waiting_mode"] = None
            set_tag(path, field, new_value)
            await show_editor(update, context, is_album=context.user_data.get("editing_album_track", False))
        except Exception as exc:
            try:
                await query.answer()
            except TelegramError:
                pass
            await query.message.chat.send_message(f"اعمال مقدار پیش‌فرض انجام نشد: {exc}")
        return

    if data.startswith("delete:"):
        field = data.split(":", 1)[1]
        if field == "filename":
            # Keep previous safe behavior: do not delete the audio file; only clear session name if possible
            await query.answer("نام فایل را نمی‌توان حذف کرد.", show_alert=True)
            return
        try:
            await query.answer()
        except TelegramError:
            pass
        await safe_delete_message(query.message)
        if path and os.path.exists(path):
            delete_tag(path, field)
            context.user_data["waiting"] = None
            context.user_data["waiting_mode"] = None
            await show_editor(
                update,
                context,
                is_album=context.user_data.get("editing_album_track", False),
            )
        return

    if data.startswith("copy:"):
        await query.answer("از دکمهٔ کپی مستقیم استفاده کن.", show_alert=True)
        return

    if data == "action:cancel_field":
        context.user_data["waiting"] = None
        context.user_data["waiting_mode"] = None
        await safe_delete_message(query.message)
        await show_editor(
            update,
            context,
            is_album=context.user_data.get("editing_album_track", False),
        )
        return

    # ---------- کارهای اصلی ----------
    if data == "action:showlyrics":
        if not path:
            return
        await safe_delete_message(query.message)
        tags = get_tags(path)
        lyrics = tags.get("lyrics", "—")
        text = lyrics if lyrics != "—" else "متنی ثبت نشده."
        sent = await query.message.chat.send_message(
            text[:4000],
            reply_markup=lyrics_back_keyboard(),
        )
        nav_push(context, "showlyrics", sent.message_id, parent="editor")
        return

    if data == "action:picture":
        await safe_delete_message(query.message)
        context.user_data["waiting"] = "picture"
        sent = await send_temporary_chat_prompt(
            query.message.chat, context,
            "🖼️ تصویر جدید کاور را به صورت عکس یا فایل بفرست.",
            reply_markup=picture_cancel_keyboard(),
        )
        nav_push(context, "picture", sent.message_id, parent="editor")
        return

    if data == "action:remove":
        await safe_delete_message(query.message)
        sent = await query.message.chat.send_message(
            "⚠️ آیا مطمئنی می‌خواهی **همه تگ‌ها و کاور** را حذف کنی؟",
            reply_markup=confirm_remove_keyboard(),
            parse_mode=ParseMode.MARKDOWN,
        )
        nav_push(context, "remove_confirm", sent.message_id, parent="editor")
        return

    if data == "confirm:remove_yes":
        await safe_delete_message(query.message)
        if path and os.path.exists(path):
            try:
                remove_all_tags(path)
            except Exception as e:
                print("remove all error:", e)
            context.user_data["original_cover"] = None
            update_album_track_cover(context, path, None)
            await show_editor(
                update,
                context,
                is_album=context.user_data.get("editing_album_track", False),
            )
        return

    if data == "confirm:remove_no":
        await safe_delete_message(query.message)
        await show_editor(
            update,
            context,
            is_album=context.user_data.get("editing_album_track", False),
        )
        return

    if data == "action:defaults":
        if not path:
            return
        if context.user_data.get("op_busy"):
            await query.answer("عملیات در حال انجام است.", show_alert=False)
            return
        context.user_data["op_busy"] = True
        await safe_delete_message(query.message)
        status = await query.message.chat.send_message("⏳ در حال اعمال تگ‌های پیش‌فرض هستیم...")
        try:
            for dots in (".", "..", "..."):
                await asyncio.sleep(1)
                try:
                    await status.edit_text(f"⏳ در حال اعمال تگ‌های پیش‌فرض هستیم{dots}")
                except Exception:
                    pass
            user_id = query.from_user.id
            defaults = get_user_defaults(user_id)
            is_single = not context.user_data.get("editing_album_track", False)
            apply_defaults_to_file(
                path,
                defaults["single"] if is_single else defaults["album"],
                is_single=is_single,
            )
            if context.user_data.get("original_cover"):
                restore_cover_from_backup(path, context.user_data["original_cover"])
            tags = get_tags(path)
            new_filename = generate_filename(
                tags.get("artist", ""), tags.get("title", "")
            )
            context.user_data["filename"] = new_filename
            try:
                await status.edit_text(
                    f"✅ تگ‌های پیش‌فرض اعمال شدند.\nاسم فایل: `{escape_md(new_filename)}`",
                    parse_mode=ParseMode.MARKDOWN,
                )
            except Exception:
                await query.message.chat.send_message(
                    f"✅ تگ‌های پیش‌فرض اعمال شدند.\nاسم فایل: `{escape_md(new_filename)}`",
                    parse_mode=ParseMode.MARKDOWN,
                )
            await show_editor(
                update,
                context,
                is_album=context.user_data.get("editing_album_track", False),
            )
        finally:
            context.user_data["op_busy"] = False
        return

    if data == "action:save":
        if not path or not os.path.exists(path):
            return
        if context.user_data.get("op_busy"):
            await query.answer("عملیات در حال انجام است.", show_alert=False)
            return
        context.user_data["op_busy"] = True
        await safe_delete_message(query.message)
        status = await query.message.chat.send_message("💾 در حال ذخیره آهنگ هستیم...")
        try:
            for dots in (".", "..", "..."):
                await asyncio.sleep(1)
                try:
                    await status.edit_text(f"💾 در حال ذخیره آهنگ هستیم{dots}")
                except Exception:
                    pass
        except Exception:
            pass
        try:
            await status.delete()
        except Exception:
            pass
        tags = get_tags(path)
        main_artists = (
            context.user_data.get("main_artists")
            if context.user_data.get("editing_album_track")
            else None
        )
        suggested = generate_filename(
            tags.get("artist", ""), tags.get("title", ""), main_artists
        )
        filename = context.user_data.get("filename") or suggested
        filename = sanitize_filename(filename)

        preserve_and_save(path)

        output_path = os.path.join(
            context.user_data.get("folder", tempfile.gettempdir()),
            filename + ".mp3",
        )

        # با ffmpeg کاور رو تمیز بچسبون
        cover = context.user_data.get("original_cover")
        if cover:
            attach_cover_with_ffmpeg(path, cover, output_path)
        else:
            shutil.copy2(path, output_path)

        duration = context.user_data.get("original_duration")

        # Keep output available for Auto Forward until user finishes or session ends
        context.user_data["af_last_output"] = {
            "operation_id": uuid.uuid4().hex,
            "output_path": output_path,
            "filename": filename + ".mp3",
            "title": tags.get("title") if tags.get("title") != "—" else filename,
            "performer": tags.get("artist") if tags.get("artist") != "—" else None,
            "duration": duration,
            "cover": cover,
            "status": "pending",
            "statuses": {"1": "pending", "2": "pending"},
        }

        in_archive = bool(
            context.user_data.get("archive")
            and isinstance(context.user_data.get("archive_current"), int)
        )
        uid = query.from_user.id if query.from_user else None
        reply_kb = (
            af_archive_keyboard(context, uid)
            if in_archive
            else af_single_keyboard(context, uid)
        )
        if context.user_data.get("editing_album_track"):
            rows = list(reply_kb.inline_keyboard) if reply_kb else []
            rows.append([InlineKeyboardButton("🔙 Back to Album", callback_data="album:back")])
            reply_kb = InlineKeyboardMarkup(rows)

        try:
            with open(output_path, "rb") as f:
                await query.message.reply_audio(
                    audio=f,
                    filename=filename + ".mp3",
                    title=tags.get("title")
                    if tags.get("title") != "—"
                    else filename,
                    performer=tags.get("artist")
                    if tags.get("artist") != "—"
                    else None,
                    duration=duration,
                    thumbnail=make_telegram_thumbnail(cover) if cover else None,
                    caption="تگ‌های آهنگ ذخیره شدند! 🎵",
                    reply_markup=reply_kb,
                )
        except Exception as e:
            print("reply_audio error, falling back to document:", e)
            with open(output_path, "rb") as f:
                await query.message.reply_document(
                    document=f,
                    filename=filename + ".mp3",
                    caption="تگ‌های آهنگ ذخیره شدند! 🎵",
                    reply_markup=reply_kb,
                )
        # Archive tracks are marked complete only after the explicit button press.
        # Single-track and album workflows remain unchanged.
        finally:
            context.user_data["op_busy"] = False
        return


def _parse_track_disc(value):
    """Parse ID3-style values such as 03, 3/12, or 2/3 into sortable numbers."""
    value = str(value or "").strip()
    m = re.match(r"^(\d+)(?:\s*/\s*(\d+))?", value)
    return (int(m.group(1)), int(m.group(2)) if m and m.group(2) else None) if m else (None, None)


def sort_album_tracks(tracks):
    """Sort by disc number, then track number; unknown numbers remain at the end."""
    def key(item):
        if not item.get("path") or not os.path.isfile(item.get("path", "")):
            return (1, 1, 10**9, item.get("index", 10**9))
        tags = get_tags(item["path"])
        track_no, _ = _parse_track_disc(tags.get("track"))
        disc_no, _ = _parse_track_disc(tags.get("disc"))
        return (0 if track_no is not None else 1,
                disc_no if disc_no is not None else 1,
                track_no if track_no is not None else 10**9,
                item.get("index", 10**9))
    tracks.sort(key=key)
    return tracks


def album_select_keyboard(tracks, selected):
    rows = []
    for t in tracks:
        idx = t["index"]
        tags = get_tags(t["path"]) if t.get("path") and os.path.isfile(t["path"]) else {}
        mark = "☑️" if idx in selected else "⬜"
        title = tags.get("title", t.get("summary_title", "—"))
        album = (tags.get("album", "—") if tags else t.get("summary_album", "—")) or "—"
        rows.append([InlineKeyboardButton(f"{mark} {idx}. {title} · {album}"[:60], callback_data=f"album:select:{idx}")])
    rows.append([
        InlineKeyboardButton("☑️ انتخاب همه", callback_data="album:select_all"),
        InlineKeyboardButton("⬜ لغو انتخاب همه", callback_data="album:select_none"),
    ])
    rows.append([InlineKeyboardButton("✅ ادامه با انتخاب‌ها", callback_data="album:select_done")])
    rows.append([InlineKeyboardButton("🔙 بازگشت", callback_data="album:back")])
    return InlineKeyboardMarkup(rows)


def album_tools_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔢 شماره‌گذاری مجدد ترک‌ها", callback_data="albumtools:renumber")],
        [InlineKeyboardButton("💿 تنظیم شماره دیسک", callback_data="albumtools:disc")],
        [InlineKeyboardButton("↕️ جابه‌جایی دستی ترک‌ها", callback_data="albumtools:reorder")],
        [InlineKeyboardButton("🔎 فیلتر و بررسی ترک‌ها", callback_data="albumtools:filters")],
        [InlineKeyboardButton("📋 کپی تگ از یک ترک", callback_data="albumtools:copy")],
        [InlineKeyboardButton("🔄 تبدیل هنرمند", callback_data="albumtools:convert_artist")],
        [InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")],
    ])

def convert_artist_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 آرتیست ← آلبوم‌آرتیست", callback_data="cvartist:from_albumartist")],
        [InlineKeyboardButton("👥 آلبوم‌آرتیست ← آرتیست", callback_data="cvartist:to_albumartist")],
        [InlineKeyboardButton("✨ بازآرایی با آرتیست‌های اصلی", callback_data="cvartist:reformat_main")],
        [InlineKeyboardButton("🔎 جستجو و جایگزینی در آرتیست", callback_data="cvartist:find_replace")],
        [InlineKeyboardButton("✏️ تنظیم آرتیست (همه ترک‌ها)", callback_data="cvartist:set_artist")],
        [InlineKeyboardButton("🔙 ابزارهای آلبوم", callback_data="album:tools")],
    ])

def admin_stats_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📅 امروز", callback_data="admin:stats:today"),
         InlineKeyboardButton("📆 این هفته", callback_data="admin:stats:week")],
        [InlineKeyboardButton("🗓 این ماه", callback_data="admin:stats:month"),
         InlineKeyboardButton("📈 مجموع کل", callback_data="admin:stats:totals")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="admin:back")],
    ])

def admin_backup_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 Backup کامل", callback_data="admin:backup:full")],
        [InlineKeyboardButton("📥 Restore کامل", callback_data="admin:backup:restore")],
        [InlineKeyboardButton("📊 Export Statistics", callback_data="admin:backup:export_stats")],
        [InlineKeyboardButton("📥 Import Statistics", callback_data="admin:backup:import_stats")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="admin:back")],
    ])


def _album_track_by_index(tracks, idx):
    return next((t for t in tracks if int(t.get("index", -1)) == int(idx)), None)


def _album_missing_and_duplicates(tracks):
    missing, seen, duplicates = [], {}, []
    for t in tracks:
        if not t.get("path") or not os.path.isfile(t["path"]):
            missing.append(t)
            continue
        tags = get_tags(t["path"])
        n, _ = _parse_track_disc(tags.get("track"))
        d, _ = _parse_track_disc(tags.get("disc"))
        if n is None:
            missing.append(t)
        else:
            key = (d or 1, n)
            if key in seen:
                duplicates.append((seen[key], t, key))
            else:
                seen[key] = t
    return missing, duplicates


async def show_album_overview(query, context):
    tracks = context.user_data.get("album_tracks", [])
    main_artists = context.user_data.get("main_artists", [])
    text = "💿 **Album Tracks**\n\n"
    text += f"Main Artists: {' , '.join(main_artists) if main_artists else '—'}\n"
    text += f"Total tracks: {len(tracks)}\n\n"
    for position, t in enumerate(tracks, 1):
        if t.get("path") and os.path.isfile(t["path"]):
            tags = get_tags(t["path"])
            title, artist = tags.get("title", "—"), tags.get("artist", "—")
            album = (tags.get("album", "—") or "—").strip()
            fname = generate_filename(artist, title, main_artists)
            extra = f"   💿 Album: {album}\n   📁 {fname}\n"
        else:
            title = t.get("summary_title") or Path(t.get("original_name", "track")).stem
            artist = t.get("summary_artist", "—")
            album = t.get("summary_album", "—") or "—"
            extra = f"   💿 Album: {album}\n   ⚠️ فقط اطلاعات تلگرام؛ فایل دانلود نشده\n"
        text += f"{position}. {title} — {artist}\n" + extra

    buttons = [
        [InlineKeyboardButton("✏️ Edit Selected Track", callback_data="album:pick_tracks")],
        [InlineKeyboardButton("📌 Apply Default Tags (Album)", callback_data="album:defaults")],
        [InlineKeyboardButton("📝 Apply to All Tracks", callback_data="album:all")],
        [InlineKeyboardButton("🎯 Select Tracks for Group Edit", callback_data="album:select_menu")],
        [InlineKeyboardButton("🧰 Album Tools", callback_data="album:tools")],
        [InlineKeyboardButton("🗑 Remove Artist from All Tracks", callback_data="album:remove_artist")],
        [InlineKeyboardButton("📊 Album Summary", callback_data="album:summary")],
        [InlineKeyboardButton("📩 Save All & Send", callback_data="album:save_all")],
    ]

    message = query.message if hasattr(query, "message") else query.effective_message
    await message.chat.send_message(
        text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=ParseMode.MARKDOWN
    )


def build_album_summary_text(entries, main_artists, album_name):
    all_artists = set()
    total_duration = 0
    lines = []
    for i, item in enumerate(entries, 1):
        title = str(item.get("title") or "—").strip()
        artist = str(item.get("artist") or "—").strip()
        duration = int(item.get("duration") or 0)
        total_duration += duration
        for artist_name in split_artists(artist):
            if artist_name and artist_name != "—": all_artists.add(artist_name)
        dtext = f"{duration // 60}:{duration % 60:02d}" if duration else "unavailable"
        suffix = " ⚠️" if item.get("downloaded") is False else ""
        lines.append(f"{i}. {title} ({dtext}) — {artist}{suffix}")
    return (
        "📊 **Album Summary**\n\n"
        f"Album Artist(s): {', '.join(main_artists) if main_artists else 'unavailable'}\n"
        f"Album Name: {album_name or 'unavailable'}\n"
        f"Number of main album artists: {len(main_artists)}\n"
        f"Number of unique artists across all tracks: {len(all_artists)}\n"
        f"Total number of tracks: {len(entries)}\n"
        f"Total album duration: {total_duration // 60}:{total_duration % 60:02d}\n\n"
        "Track list:\n" + "\n".join(lines)
    )


def album_summary_entries(context):
    entries = []
    for t in context.user_data.get("album_tracks", []):
        if t.get("path") and os.path.isfile(t["path"]):
            tags = get_tags(t["path"])
            try: duration = int(MP3(t["path"]).info.length)
            except Exception: duration = int(t.get("original_duration") or 0)
            entries.append({"title": tags.get("title", "—"), "artist": tags.get("artist", "—"), "duration": duration, "downloaded": True})
        else:
            entries.append({"title": t.get("summary_title") or Path(t.get("original_name", "track")).stem, "artist": t.get("summary_artist", "—"), "duration": int(t.get("summary_duration") or 0), "downloaded": False})
    return entries


async def send_album_summary(query, context):
    tracks = context.user_data.get("album_tracks", [])
    if not tracks:
        message = query.message if hasattr(query, "message") else query.effective_message
        await message.chat.send_message("هنوز ترکی برای خلاصه آلبوم وجود ندارد.")
        return
    confirmed = context.user_data.get("album_summary_confirmed")
    if confirmed:
        entries = [dict(x) for x in confirmed.get("entries", [])]
        album_name = confirmed.get("album_name", "")
    else:
        entries = album_summary_entries(context)
        album_names = []
        for t in tracks:
            if t.get("path") and os.path.isfile(t["path"]):
                name = (get_tags(t["path"]).get("album", "") or "").strip()
                if name and name != "—" and name not in album_names: album_names.append(name)
        album_name = " / ".join(album_names)
    context.user_data["album_summary_draft"] = {"entries": entries, "album_name": album_name}
    text = build_album_summary_text(entries, context.user_data.get("main_artists", []), album_name)
    message = query.message if hasattr(query, "message") else query.effective_message
    await message.chat.send_message(text, parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ ویرایش خلاصه آلبوم", callback_data="albumsummary:menu")],
        [InlineKeyboardButton("🔙 بازگشت به آلبوم", callback_data="album:back")],
    ]))


async def show_album_summary_draft(message, context):
    draft = context.user_data.get("album_summary_draft") or {}
    entries = draft.get("entries", [])
    text = build_album_summary_text(entries, context.user_data.get("main_artists", []), draft.get("album_name", ""))
    await message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ افزودن آهنگ", callback_data="albumsummary:add")],
        [InlineKeyboardButton("✏️ ویرایش آهنگ موجود", callback_data="albumsummary:edit")],
        [InlineKeyboardButton("🗑 حذف آهنگ", callback_data="albumsummary:delete")],
        [InlineKeyboardButton("✅ تأیید و ثبت خلاصه", callback_data="albumsummary:confirm")],
        [InlineKeyboardButton("↩️ لغو ویرایش", callback_data="albumsummary:cancel")],
    ]))


def album_summary_text_for_forward(context, tracks):
    """Use the exact existing Album Summary builder and its confirmed edits."""
    summary_data = context.user_data.get("album_summary_confirmed") or context.user_data.get("album_summary_draft")
    if summary_data:
        entries = [dict(x) for x in summary_data.get("entries", [])]
        album_name = summary_data.get("album_name", "")
    else:
        entries = album_summary_entries(context)
        album_names = []
        for item in tracks:
            path = item.get("path")
            if path and os.path.isfile(path):
                name = (get_tags(path).get("album", "") or "").strip()
                if name and name != "—" and name not in album_names:
                    album_names.append(name)
        album_name = " / ".join(album_names)
    return build_album_summary_text(
        entries, context.user_data.get("main_artists", []), album_name
    )


async def ensure_album_cover_posted(bot, context, chat_id: int) -> bool:
    """Post album artwork + the same Album Summary once per destination, before tracks."""
    cover_file_id = context.user_data.get("album_cover_file_id")
    if not cover_file_id:
        return True
    posts = context.user_data.setdefault("af_album_cover_posts", {})
    key = str(int(chat_id))
    if posts.get(key):
        return True
    summary = str(context.user_data.get("af_album_summary_text") or "").strip()
    if not summary:
        summary = "📊 Album Summary"
    try:
        # Telegram photo captions are limited to 1024 characters.
        if len(summary) <= 1024:
            sent = await bot.send_photo(
                chat_id=int(chat_id), photo=cover_file_id,
                caption=summary, parse_mode=ParseMode.MARKDOWN,
            )
        else:
            sent = await bot.send_photo(
                chat_id=int(chat_id), photo=cover_file_id,
                caption="📊 Album Summary",
            )
            # Preserve the complete summary when Telegram's caption limit is exceeded.
            summary_message = await bot.send_message(
                chat_id=int(chat_id), text=summary, parse_mode=ParseMode.MARKDOWN
            )
            context.user_data.setdefault("af_album_summary_message_ids", {})[key] = int(summary_message.message_id)
        posts[key] = int(sent.message_id)
        context.user_data.setdefault("af_album_cover_message_ids", {})[key] = int(sent.message_id)
        return True
    except Exception as exc:
        print("Album cover forwarding failed:", repr(exc))
        return False


async def pin_album_cover_if_complete(bot, context, chat_id: int, slot: str, user_id: int) -> None:
    tracks = context.user_data.get("af_album_tracks") or []
    if not tracks or not all(_status_for_slot(item, slot) == "sent" for item in tracks):
        return
    message_id = (context.user_data.get("af_album_cover_message_ids") or {}).get(str(int(chat_id)))
    if not message_id:
        return
    pinned = context.user_data.setdefault("af_album_cover_pinned", {})
    if pinned.get(str(int(chat_id))):
        return
    try:
        await bot.pin_chat_message(
            chat_id=int(chat_id), message_id=int(message_id), disable_notification=True
        )
        summary_id = (context.user_data.get("af_album_summary_message_ids") or {}).get(str(int(chat_id)))
        if summary_id:
            await bot.pin_chat_message(
                chat_id=int(chat_id), message_id=int(summary_id), disable_notification=True
            )
        pinned[str(int(chat_id))] = True
    except TelegramError as exc:
        print("Album cover/summary pin failed (check can_pin_messages permission):", repr(exc))


async def save_album_all(query, context):
    tracks = context.user_data.get("album_tracks", [])
    main_artists = context.user_data.get("main_artists", [])
    if context.user_data.get("op_busy"):
        try:
            await query.answer("عملیات در حال انجام است.", show_alert=False)
        except Exception:
            pass
        return
    context.user_data["op_busy"] = True
    await safe_delete_message(query.message)
    status_msg = await query.message.chat.send_message("⏳ در حال آماده‌سازی و ارسال آهنگ‌های آلبوم هستیم...")
    try:
        for dots in (".", "..", "..."):
            await asyncio.sleep(1)
            try:
                await status_msg.edit_text(f"⏳ در حال آماده‌سازی و ارسال آهنگ‌های آلبوم هستیم{dots}")
            except Exception:
                pass
        try:
            await status_msg.delete()
        except Exception:
            pass
    except Exception:
        pass
    try:
        await _save_album_all_body(query, context, tracks, main_artists)
    finally:
        context.user_data["op_busy"] = False


async def _save_album_all_body(query, context, tracks, main_artists):
    for t in tracks:
        path = t.get("path")
        if not path or not os.path.isfile(path):
            continue
        tags = get_tags(path)
        filename = generate_filename(
            tags.get("artist", ""), tags.get("title", ""), main_artists
        )
        preserve_and_save(path)
        output_path = os.path.join(
            context.user_data["album_folder"], filename + ".mp3"
        )
        cover = t.get("original_cover")
        if cover:
            attach_cover_with_ffmpeg(path, cover, output_path)
        else:
            shutil.copy2(path, output_path)
        duration = t.get("original_duration")
        try:
            with open(output_path, "rb") as f:
                await query.message.reply_audio(
                    audio=f,
                    filename=filename + ".mp3",
                    title=tags.get("title")
                    if tags.get("title") != "—"
                    else filename,
                    performer=tags.get("artist")
                    if tags.get("artist") != "—"
                    else None,
                    duration=duration,
                    thumbnail=make_telegram_thumbnail(cover) if cover else None,
                )
        except Exception:
            with open(output_path, "rb") as f:
                await query.message.reply_document(
                    document=f, filename=filename + ".mp3"
                )
    # Resolve album owners from Album Artist first; fall back to Artist only when empty.
    album_main_artists = []
    for source_track in tracks:
        source_path = source_track.get("path")
        if source_path and os.path.isfile(source_path):
            source_tags = get_tags(source_path)
            album_artist_value = str(source_tags.get("albumartist") or "").strip()
            if album_artist_value and album_artist_value != "—":
                album_main_artists = split_artists(album_artist_value)
                break
    if not album_main_artists:
        for source_track in tracks:
            source_path = source_track.get("path")
            if source_path and os.path.isfile(source_path):
                source_tags = get_tags(source_path)
                artist_value = str(source_tags.get("artist") or "").strip()
                if artist_value and artist_value != "—":
                    album_main_artists = split_artists(artist_value)
                    break
    if not album_main_artists:
        album_main_artists = list(context.user_data.get("main_artists") or [])
    main_artists = list(album_main_artists)

    # Build Auto Forward list from real output files (keep files until AF finishes)
    af_tracks = []
    album_operation_id = uuid.uuid4().hex
    for idx, t in enumerate(tracks):
        path = t.get("path")
        if not path or not os.path.isfile(path):
            continue
        tags = get_tags(path)
        filename = generate_filename(
            tags.get("artist", ""), tags.get("title", ""), main_artists
        )
        output_path = os.path.join(
            context.user_data["album_folder"], filename + ".mp3"
        )
        if not os.path.isfile(output_path):
            continue
        final_artist = tags.get("artist") if tags.get("artist") != "—" else ""
        main_norms = {normalize_name(x) for x in album_main_artists}
        guest_destinations = []
        guest_seen = set()
        for artist_part in split_artists(final_artist):
            if normalize_name(artist_part) in main_norms:
                continue
            guest_channel = dynamic_af_for_artist(
                query.from_user.id if query.from_user else None, artist_part
            )
            if guest_channel and int(guest_channel["chat_id"]) not in guest_seen:
                guest_destinations.append({
                    "chat_id": int(guest_channel["chat_id"]),
                    "artist": guest_channel.get("artist") or artist_part,
                })
                guest_seen.add(int(guest_channel["chat_id"]))
        af_tracks.append({
            "index": idx,
            "operation_id": f"{album_operation_id}:{idx}",
            "album_operation_id": album_operation_id,
            "title": tags.get("title") if tags.get("title") != "—" else filename,
            "artist": final_artist,
            "filename": filename + ".mp3",
            "output_path": output_path,
            "duration": t.get("original_duration"),
            "cover": t.get("original_cover"),
            "guest_destinations": guest_destinations,
            "status": "pending",
            "statuses": {"1": "pending", "2": "pending"},
            "selected": False,
            "selected_slots": {"1": False, "2": False},
        })
    context.user_data["af_album_tracks"] = af_tracks
    context.user_data["af_album_expected_track_count"] = len(tracks)
    context.user_data["af_album_main_artists"] = album_main_artists
    context.user_data["af_album_summary_text"] = album_summary_text_for_forward(context, tracks)
    context.user_data["af_album_cover_posts"] = {}
    context.user_data["af_album_cover_message_ids"] = {}
    context.user_data["af_album_summary_message_ids"] = {}
    context.user_data["af_album_cover_pinned"] = {}
    context.user_data["af_album_busy"] = False
    context.user_data["af_album_view"] = "main"
    uid = query.from_user.id if query.from_user else None
    initial_dest = None
    if get_af_channel(context, "1", uid):
        initial_dest = "1"
    elif get_af_channel(context, "2", uid):
        initial_dest = "2"
    else:
        main_dests = dynamic_af_main_destinations(context, uid, album_main_artists)
        if main_dests:
            initial_dest = f"dyn_{int(main_dests[0]['chat_id'])}"
    context.user_data["af_album_slot"] = initial_dest or "1"
    # Keep album_folder and tracks until user finishes or skips Auto Forward
    context.user_data["editing_album_track"] = False
    if af_tracks and can_auto_forward(uid):
        if initial_dest:
            await query.message.reply_text(
                f"✅ همه ترک‌های آلبوم ارسال شدند ({len(af_tracks)} ترک).\n"
                f"مقصد فعلی Auto Forward: «{af_destination_label(context, initial_dest, uid)}»",
                reply_markup=af_album_main_keyboard(context, af_tracks, uid),
            )
        else:
            await query.message.reply_text(
                f"✅ همه ترک‌های آلبوم ارسال شدند ({len(af_tracks)} ترک).\n"
                "هیچ مقصد Auto Forward تنظیم نشده است. ابتدا /setchannel1، /setchannel2 یا /dynamicaf را تنظیم کن.",
                reply_markup=main_reply_keyboard(),
            )
            context.user_data["album_mode"] = False
            context.user_data["album_tracks"] = []
    elif af_tracks:
        await query.message.reply_text(
            f"✅ همه ترک‌های آلبوم ارسال شدند ({len(af_tracks)} ترک).\nاز حالت آلبوم خارج شدی.",
            reply_markup=main_reply_keyboard(),
        )
        context.user_data["album_mode"] = False
        context.user_data["album_tracks"] = []
    else:
        context.user_data["album_mode"] = False
        context.user_data["album_tracks"] = []
        await query.message.reply_text(
            "✅ همه ترک‌های آلبوم ارسال شدند.\nاز حالت آلبوم خارج شدی.",
            reply_markup=main_reply_keyboard(),
        )


# ==================== Auto Forward ====================
def is_owner(user_id: Optional[int]) -> bool:
    return bool(OWNER_ID and user_id and int(user_id) == int(OWNER_ID))


def can_auto_forward(user_id: Optional[int]) -> bool:
    """Owner always; admins listed in ADMIN_IDS; otherwise denied."""
    if not user_id:
        return False
    uid = int(user_id)
    if OWNER_ID and uid == int(OWNER_ID):
        return True
    return uid in ADMIN_IDS or uid in managed_admin_ids()


def load_af_channels_data() -> dict:
    """Load per-Telegram-user Auto Forward destinations from persistent JSON."""
    ensure_data_dir()
    try:
        data = json.loads(AF_CHANNELS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def save_af_channels_data(data: dict):
    """Atomically persist all users' Auto Forward channel settings."""
    ensure_data_dir()
    tmp = AF_CHANNELS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, AF_CHANNELS_FILE)


def _af_channels(context: ContextTypes.DEFAULT_TYPE, user_id: Optional[int]) -> dict:
    if not user_id:
        return {}
    all_channels = context.application.bot_data.setdefault("auto_forward_channels_cache", None)
    if all_channels is None:
        all_channels = load_af_channels_data()
        context.application.bot_data["auto_forward_channels_cache"] = all_channels
    return all_channels.setdefault(str(int(user_id)), {})


def get_af_channel(context: ContextTypes.DEFAULT_TYPE, slot: str, user_id: Optional[int] = None):
    """Return this Telegram user's configured channel for slot 1, 2, or source."""
    ch = _af_channels(context, user_id).get(str(slot))
    return ch if ch and ch.get("chat_id") else None


def set_af_channel(context: ContextTypes.DEFAULT_TYPE, slot: str, chat_id, title: str = "", user_id: Optional[int] = None):
    if not user_id:
        raise ValueError("user_id is required for per-user Auto Forward settings")
    all_channels = context.application.bot_data.setdefault("auto_forward_channels_cache", None)
    if all_channels is None:
        all_channels = load_af_channels_data()
        context.application.bot_data["auto_forward_channels_cache"] = all_channels
    user_channels = all_channels.setdefault(str(int(user_id)), {})
    user_channels[str(slot)] = {"chat_id": int(chat_id), "title": title or str(chat_id)}
    save_af_channels_data(all_channels)


def af_channel_label(context: ContextTypes.DEFAULT_TYPE, slot: str, user_id: Optional[int] = None) -> str:
    ch = get_af_channel(context, slot, user_id)
    defaults = {"1": "Main Channel", "2": "Full Archive", "source": "Source Channel"}
    default = defaults.get(str(slot), f"Channel {slot}")
    if not ch:
        return default
    return ch.get("title") or default



# ==================== Dynamic Auto Forward ====================
DYNAMIC_AF_REQUEST_ID = 20


def load_dynamic_af_data() -> dict:
    ensure_data_dir()
    try:
        value = json.loads(DYNAMIC_AF_FILE.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def save_dynamic_af_data(data: dict) -> None:
    ensure_data_dir()
    tmp = DYNAMIC_AF_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, DYNAMIC_AF_FILE)



DEFAULT_MAIN_CAPTION = "<a href='https://t.me/Nistplay'>@Playnis</a> / <a href='https://t.me/Full_archive_Playnist'>@Full Archive</a>"
DEFAULT_FA_CAPTION = "<a href='https://t.me/Nistplay'>🎵Playnist</a>"


def load_auto_captions() -> dict:
    return _load_json_store(AUTO_CAPTIONS_FILE)


def save_auto_captions(data: dict) -> None:
    _save_json_store(AUTO_CAPTIONS_FILE, data)


def auto_caption_user(user_id: int) -> dict:
    data = load_auto_captions()
    value = data.get(str(int(user_id)), {})
    if not isinstance(value, dict):
        value = {}
    value.setdefault("main", DEFAULT_MAIN_CAPTION)
    value.setdefault("fa_default", DEFAULT_FA_CAPTION)
    value.setdefault("fa_channels", {})
    return value


def set_auto_caption_value(user_id: int, key: str, value: str, channel_id: Optional[int] = None) -> None:
    data = load_auto_captions()
    user = data.setdefault(str(int(user_id)), {})
    user.setdefault("main", DEFAULT_MAIN_CAPTION)
    user.setdefault("fa_default", DEFAULT_FA_CAPTION)
    user.setdefault("fa_channels", {})
    if key == "main":
        user["main"] = value
    elif key == "fa_default":
        user["fa_default"] = value
    elif key == "fa_channel" and channel_id is not None:
        user["fa_channels"][str(int(channel_id))] = value
    save_auto_captions(data)


def auto_caption_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎵 کانال اصلی (Playnist)", callback_data="caption:main")],
        [InlineKeyboardButton("📚 کانال‌های فول آرشیو (FA)", callback_data="caption:fa")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="caption:close")],
    ])


def auto_caption_fa_keyboard(user_id: int):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🌐 تنظیم کپشن برای همه کانال‌ها", callback_data="caption:fa_all")],
        [InlineKeyboardButton("🎯 تنظیم کپشن اختصاصی", callback_data="caption:fa_one")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="caption:menu")],
    ])


def auto_caption_channel_keyboard(user_id: int):
    rows = []
    for ch in dynamic_af_channels(user_id):
        cid = int(ch.get("chat_id"))
        artist = str(ch.get("artist") or "Archive")
        rows.append([InlineKeyboardButton(f"🎵 {artist[:48]}", callback_data=f"caption:ch:{cid}")])
    rows.append([InlineKeyboardButton("🔙 بازگشت", callback_data="caption:fa")])
    return InlineKeyboardMarkup(rows)


def build_auto_caption(user_id: Optional[int], chat_id: int, output_path: str,
                       artist: Optional[str], caption_mode: str) -> Optional[str]:
    if not user_id:
        return None
    settings = auto_caption_user(user_id)
    if caption_mode == "fa":
        custom = (settings.get("fa_channels") or {}).get(str(int(chat_id)))
        template = custom if custom is not None else settings.get("fa_default", DEFAULT_FA_CAPTION)
    elif caption_mode == "main":
        template = settings.get("main", DEFAULT_MAIN_CAPTION)
    else:
        return None
    parts = []
    if caption_mode == "main" and artist:
        links = []
        seen_chat_ids = set()
        for candidate in split_artists(str(artist)):
            matched = dynamic_af_for_artist(user_id, candidate)
            if not matched:
                continue
            try:
                matched_id = int(matched.get("chat_id", 0))
            except (TypeError, ValueError):
                continue
            if matched_id in seen_chat_ids:
                continue
            seen_chat_ids.add(matched_id)
            username = str(matched.get("username") or "").strip().lstrip("@")
            invite = str(matched.get("invite_link") or "").strip()
            url = f"https://t.me/{username}" if username else invite
            if not url:
                continue
            label = escape_html(f"{matched.get('artist') or candidate} Full Archive")
            links.append(f'<a href="{escape_html(url)}">{label}</a>')
        if links:
            parts.append("\n".join(links))
    try:
        album_value = str((get_tags(output_path) or {}).get("album") or "").strip()
        if normalize_name(album_value) == normalize_name("Unreleased Track"):
            parts.append("<blockquote>Unreleased Track</blockquote>")
    except Exception as exc:
        print("Auto caption album tag read error:", repr(exc))
    if template:
        parts.append(str(template))
    return "\n\n".join(x for x in parts if x)


def dynamic_af_channels(user_id: Optional[int]) -> list:
    if not user_id:
        return []
    entries = load_dynamic_af_data().get(str(int(user_id)), [])
    return [x for x in entries if isinstance(x, dict) and x.get("chat_id") and x.get("artist")]


def full_archive_counter_menu_text(channels: list, user_id: int) -> str:
    records = full_archive_counts.list_records(DATA_DIR, user_id)
    lines = ["📊 مدیریت شمارنده‌های Full Archive", "", "آرشیو موردنظر را انتخاب کن:"]
    for i, ch in enumerate(channels, 1):
        rec = records.get(str(int(ch.get("chat_id", 0)))) or {}
        if rec:
            status = f"ثبت‌شده · 📼 {rec.get('albums', 0)} · 🎵 {rec.get('tracks', 0)}"
        else:
            status = "نیازمند ثبت پیام اطلاعاتی"
        lines.append(f"{i}. {ch.get('artist') or 'Archive'} — {status}")
    if not channels:
        lines.append("هنوز آرشیوی در Dynamic AF ثبت نشده است.")
    lines.append("")
    lines.append("برای ثبت اولیه، آرشیو را انتخاب و پیام اطلاعاتی فعلی آن را فوروارد کن.")
    return "\n".join(lines)


def full_archive_counter_menu_keyboard(channels: list, user_id: int) -> InlineKeyboardMarkup:
    records = full_archive_counts.list_records(DATA_DIR, user_id)
    rows = []
    for ch in channels:
        chat_id = int(ch.get("chat_id", 0))
        artist = str(ch.get("artist") or "Archive")
        rec = records.get(str(chat_id)) or {}
        mark = "✅" if rec else "📝"
        rows.append([InlineKeyboardButton(
            f"{mark} {artist[:48]}",
            callback_data=f"facounts:select:{chat_id}",
        )])
    rows.append([InlineKeyboardButton("🔄 تازه‌سازی فهرست", callback_data="facounts:menu")])
    rows.append([InlineKeyboardButton("🔙 بازگشت به منوی اصلی", callback_data="facounts:close")])
    return InlineKeyboardMarkup(rows)


async def full_archive_counts_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message
    if not user or not message:
        return
    if not can_auto_forward(user.id):
        await message.reply_text("🔒 فقط مالک یا ادمین Auto Forward می‌تواند شمارنده‌های Full Archive را مدیریت کند.")
        return
    channels = dynamic_af_channels(user.id)
    screen_text = full_archive_counter_menu_text(channels, user.id)
    screen_markup = full_archive_counter_menu_keyboard(channels, user.id)
    existing = context.user_data.get("facounts_screen")
    # Each /facounts invocation starts a fresh screen. Never edit a stale screen
    # from an earlier session; remove it only as UI cleanup when possible.
    if existing:
        try:
            await context.bot.delete_message(
                chat_id=int(existing[0]), message_id=int(existing[1])
            )
        except TelegramError:
            pass
    sent = await message.reply_text(screen_text, reply_markup=screen_markup)
    context.user_data["facounts_screen"] = (sent.chat_id, sent.message_id)
    context.user_data["waiting"] = None
    context.user_data.pop("facounts_selected_chat_id", None)
    try:
        await message.delete()
    except TelegramError:
        pass


async def _edit_facounts_screen(context, text: str, reply_markup=None):
    target = context.user_data.get("facounts_screen")
    if target:
        try:
            await context.bot.edit_message_text(
                chat_id=int(target[0]), message_id=int(target[1]),
                text=text, reply_markup=reply_markup,
            )
            return
        except BadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            try:
                await context.bot.delete_message(chat_id=int(target[0]), message_id=int(target[1]))
            except TelegramError:
                pass
        except (TimedOut, NetworkError) as exc:
            print("Full Archive counter screen edit status unknown:", repr(exc))
            return
        except TelegramError:
            try:
                await context.bot.delete_message(chat_id=int(target[0]), message_id=int(target[1]))
            except TelegramError:
                pass
    chat = context.user_data.get("facounts_screen")
    if chat:
        try:
            sent = await context.bot.send_message(chat_id=int(chat[0]), text=text, reply_markup=reply_markup)
            context.user_data["facounts_screen"] = (sent.chat_id, sent.message_id)
        except TelegramError as exc:
            print("Full Archive counter screen update failed:", repr(exc))


async def publish_full_archive_counter(bot, user_id: int, chat_id: int) -> None:
    """Publish a fresh counter post after forwarded content so it remains the channel's newest post."""
    record = full_archive_counts.get_record(DATA_DIR, user_id, chat_id)
    if not record:
        return
    try:
        text = full_archive_counts.render_info_text(
            record.get("template", ""), int(record.get("albums", 0)), int(record.get("tracks", 0))
        )
    except Exception as exc:
        print("Full Archive counter render failed:", repr(exc))
        return

    old_id = record.get("managed_message_id")
    # Send the replacement as a NEW post (never edit in place): this makes it
    # newer than the newly-forwarded track/album and therefore the channel tail.
    try:
        sent = await bot.send_message(chat_id=int(chat_id), text=text)
    except TelegramError as exc:
        # Keep the old counter visible if Telegram rejects the replacement.
        print("Full Archive counter replacement send failed:", repr(exc))
        return

    try:
        full_archive_counts.set_managed_message_id(DATA_DIR, user_id, chat_id, sent.message_id)
    except Exception as exc:
        print("Full Archive counter message ID save failed:", repr(exc))

    # Delete the previous managed post only after the new one exists. If deletion
    # is denied, the fresh counter is still the newest channel message.
    if old_id and int(old_id) != int(sent.message_id):
        try:
            await bot.delete_message(chat_id=int(chat_id), message_id=int(old_id))
        except TelegramError as exc:
            print("Old Full Archive counter message could not be deleted:", repr(exc))


async def update_full_archive_counter_after_success(
    bot, user_id: Optional[int], chat_id: int, *,
    albums_delta: int = 0, tracks_delta: int = 0, operation_id: str,
) -> None:
    if not user_id or not operation_id:
        return
    # Only registered Dynamic AF Full Archive channels are eligible.
    if not any(int(x.get("chat_id", 0)) == int(chat_id) for x in dynamic_af_channels(user_id)):
        return
    try:
        changed, _record = full_archive_counts.apply_delta(
            DATA_DIR, user_id, chat_id,
            albums_delta=albums_delta, tracks_delta=tracks_delta,
            operation_id=operation_id,
        )
        if changed:
            await publish_full_archive_counter(bot, int(user_id), int(chat_id))
    except Exception as exc:
        print("Full Archive counter update failed after successful forward:", repr(exc))


async def receive_full_archive_counter_template(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return
    try:
        chat_id = int(context.user_data.get("facounts_selected_chat_id") or 0)
    except (TypeError, ValueError):
        chat_id = 0
    selected = next((x for x in dynamic_af_channels(user.id)
                     if int(x.get("chat_id", 0)) == chat_id), None)
    if not selected:
        context.user_data["waiting"] = None
        await _edit_facounts_screen(
            context, "این آرشیو دیگر در فهرست Dynamic AF وجود ندارد.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به فهرست", callback_data="facounts:menu")]]),
        )
        return
    parsed = full_archive_counts.parse_info_text(text)
    if not parsed:
        await _edit_facounts_screen(
            context,
            f"❌ نتوانستم هر دو شمارنده را از پیام «{selected.get('artist')}» استخراج کنم.\n\n"
            "پیام باید شامل خط تعداد آلبوم‌ها و خط تعداد موزیک‌ها باشد. دوباره همان پیام را فوروارد یا متنش را ارسال کن.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به فهرست", callback_data="facounts:menu")]]),
        )
        try:
            await message.delete()
        except TelegramError:
            pass
        return
    origin = getattr(message, "forward_origin", None)
    origin_chat = getattr(origin, "chat", None)
    origin_chat_id = getattr(origin_chat, "id", None)
    origin_message_id = getattr(origin, "message_id", None)
    if origin_chat_id is not None and int(origin_chat_id) != chat_id:
        await _edit_facounts_screen(
            context,
            f"❌ پیام فورواردشده از کانال دیگری است، نه آرشیو «{selected.get('artist')}».\n\n"
            "پیام درست را فوروارد کن یا متن آن را کپی و ارسال کن.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به فهرست", callback_data="facounts:menu")]]),
        )
        try:
            await message.delete()
        except TelegramError:
            pass
        return
    try:
        bot_chat = await context.bot.get_chat(chat_id)
        me = await context.bot.get_me()
        member = await context.bot.get_chat_member(chat_id, me.id)
        status = getattr(member, "status", None)
        can_post = status == "creator" or (
            status == "administrator" and bool(getattr(member, "can_post_messages", False))
        )
        if status not in ("administrator", "creator") or not can_post:
            raise RuntimeError("ربات باید در کانال ادمین و دارای مجوز Post Messages باشد.")
        sent = await context.bot.send_message(chat_id=chat_id, text=text)
    except Exception as exc:
        await _edit_facounts_screen(
            context,
            f"❌ ثبت پیام در کانال «{selected.get('artist')}» انجام نشد.\n{exc}\n\n"
            "دسترسی ادمین و مجوز ارسال پیام را بررسی کن.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به فهرست", callback_data="facounts:menu")]]),
        )
        try:
            await message.delete()
        except TelegramError:
            pass
        return

    try:
        full_archive_counts.set_record(
            DATA_DIR, user.id, chat_id,
            template=text,
            albums=parsed["albums"],
            tracks=parsed["tracks"],
            managed_message_id=sent.message_id,
            source_chat_id=origin_chat_id,
            source_message_id=origin_message_id,
        )
    except Exception as exc:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=sent.message_id)
        except TelegramError:
            pass
        await _edit_facounts_screen(
            context, f"❌ پیام در کانال ارسال شد اما ذخیره اطلاعات محلی ناموفق بود: {exc}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به فهرست", callback_data="facounts:menu")]]),
        )
        return

    old_post_removed = False
    if origin_chat_id is not None and origin_message_id is not None and int(origin_chat_id) == chat_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=int(origin_message_id))
            old_post_removed = True
        except TelegramError as exc:
            print("Original Full Archive info post could not be deleted:", repr(exc))
    context.user_data["waiting"] = None
    context.user_data.pop("facounts_selected_chat_id", None)
    try:
        await message.delete()
    except TelegramError:
        pass
    channels = dynamic_af_channels(user.id)
    tail = (
        "\nپیام قبلی کانال حذف و با نسخه مدیریتی جایگزین شد."
        if old_post_removed else
        "\nنسخه مدیریتی ثبت شد؛ اگر پیام قبلی هنوز در کانال هست، آن را دستی حذف کن."
    )
    await _edit_facounts_screen(
        context,
        f"✅ شمارنده «{selected.get('artist')}» ثبت شد.\n"
        f"📼 آلبوم‌ها: {parsed['albums']}\n🎵 موزیک‌ها: {parsed['tracks']}\n"
        f"پیام مدیریتی: ثبت شد.{tail}\n\n"
        "برای آرشیو بعدی، از فهرست انتخاب کن.",
        reply_markup=full_archive_counter_menu_keyboard(channels, user.id),
    )




def _dynamic_artist_name(title: str) -> str:
    name = re.sub(r"\s+", " ", str(title or "").strip())
    name = re.sub(r"\s*Full\s+Archive\s*$", "", name, flags=re.IGNORECASE).strip()
    return name


def _dynamic_artist_match(a: str, b: str) -> bool:
    # Exact name match after harmless case/whitespace normalization only.
    return normalize_name(str(a or "")) == normalize_name(str(b or ""))


def dynamic_af_for_artist(user_id: Optional[int], artist: str) -> Optional[dict]:
    for ch in dynamic_af_channels(user_id):
        if _dynamic_artist_match(ch.get("artist", ""), artist):
            return ch
    return None


def dynamic_af_main_destinations(context, user_id: Optional[int], main_artists: list) -> list:
    found, seen = [], set()
    for artist in main_artists or []:
        ch = dynamic_af_for_artist(user_id, artist)
        if ch and int(ch["chat_id"]) not in seen:
            found.append(ch)
            seen.add(int(ch["chat_id"]))
    return found


def get_af_destination(context, key: str, user_id: Optional[int] = None):
    key = str(key)
    if key in ("1", "2", "source"):
        return get_af_channel(context, key, user_id)
    if key.startswith("dyn_"):
        chat_id = key[4:]
        return next((x for x in dynamic_af_channels(user_id)
                     if str(x.get("chat_id")) == chat_id), None)
    return None


def af_destination_label(context, key: str, user_id: Optional[int] = None) -> str:
    ch = get_af_destination(context, key, user_id)
    if not ch:
        return "مقصد تنظیم‌نشده"
    if str(key).startswith("dyn_"):
        return str(ch.get("artist") or ch.get("title") or "Archive")
    return af_channel_label(context, key, user_id)


def dynamic_af_management_keyboard(channels: list) -> InlineKeyboardMarkup:
    rows = []
    for ch in channels:
        artist = str(ch.get("artist") or "Archive")
        chat_id = int(ch.get("chat_id"))
        rows.append([InlineKeyboardButton(
            f"🗑 حذف {artist}"[:60],
            callback_data=f"dynamicaf:askdel:{chat_id}",
        )])
    return InlineKeyboardMarkup(rows) if rows else None


def dynamic_af_picker_keyboard() -> ReplyKeyboardMarkup:
    request = KeyboardButtonRequestChat(
        request_id=DYNAMIC_AF_REQUEST_ID,
        chat_is_channel=True,
        request_title=True,
        request_username=True,
    )
    return ReplyKeyboardMarkup(
        [[KeyboardButton("➕ افزودن کانال", request_chat=request)],
         [KeyboardButton("❌ لغو")]],
        resize_keyboard=True,
        one_time_keyboard=False,
        is_persistent=True,
    )


def dynamic_af_management_text(channels: list) -> str:
    lines = ["✨ Dynamic Auto Forward", "", "آرشیوهای ثبت‌شده:"]
    if channels:
        lines.extend(f"{i}. {x['artist']}" for i, x in enumerate(channels, 1))
        lines.append("\nبرای حذف هر آرشیو، دکمهٔ حذف همان هنرمند را بزن.")
    else:
        lines.append("هنوز آرشیوی ثبت نشده است.")
    lines.append("\nبرای افزودن آرشیو جدید، دکمهٔ «افزودن کانال» را بزن.")
    return "\n".join(lines)


async def dynamicaf_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message
    if not user or not message:
        return
    if not can_auto_forward(user.id):
        await message.reply_text("🔒 فقط مالک یا ادمین Auto Forward می‌تواند آرشیوهای Dynamic AF را مدیریت کند.")
        return
    channels = dynamic_af_channels(user.id)
    context.user_data["waiting"] = "set_dynamic_af_channel"
    await message.reply_text(
        dynamic_af_management_text(channels),
        reply_markup=dynamic_af_management_keyboard(channels),
    )
    await message.reply_text(
        "از دکمهٔ زیر برای افزودن کانال استفاده کن؛ برای پایان «لغو» را بزن.",
        reply_markup=dynamic_af_picker_keyboard(),
    )


# request_id mapping for repo channel picker (avoids clash with AF 1/2)
REPO_SLOT_REQUEST_IDS = {"source_a": 10, "source_b": 11, "dest": 12}
REPO_REQUEST_ID_TO_SLOT = {v: k for k, v in REPO_SLOT_REQUEST_IDS.items()}


def channel_picker_keyboard(slot: str) -> ReplyKeyboardMarkup:
    """Show a persistent bottom button that opens Telegram's native channel picker.

    Do not pass a partially initialized ChatAdministratorRights object here:
    python-telegram-bot 21.10 requires the full rights structure, and that
    constructor error previously prevented /setchannel1 and /setchannel2
    from sending any reply at all. The picker only needs the channel filter.
    """
    # AF slots are "1"/"2"; source uses 3; repo slots use fixed request_ids 10/11/12
    if slot in REPO_SLOT_REQUEST_IDS:
        req_id = REPO_SLOT_REQUEST_IDS[slot]
    elif slot == "source":
        req_id = 3
    else:
        req_id = int(slot)
    request = KeyboardButtonRequestChat(
        request_id=req_id,
        chat_is_channel=True,
        request_title=True,
        request_username=True,
    )
    return ReplyKeyboardMarkup(
        [[KeyboardButton("➕ افزودن کانال", request_chat=request)],
         [KeyboardButton("❌ لغو")]],
        resize_keyboard=True,
        one_time_keyboard=False,
        is_persistent=True,
    )


def repo_menu_keyboard(user_id: int) -> InlineKeyboardMarkup:
    a = channel_repo.get_repo_channel(DATA_DIR, user_id, "source_a")
    b = channel_repo.get_repo_channel(DATA_DIR, user_id, "source_b")
    d = channel_repo.get_repo_channel(DATA_DIR, user_id, "dest")
    na = channel_repo.count_tracks(DATA_DIR, user_id, "source_a")
    nb = channel_repo.count_tracks(DATA_DIR, user_id, "source_b")

    def label(ch, name, count=None):
        if ch:
            t = (ch.get("title") or str(ch.get("chat_id")))[:28]
            extra = f" ({count})" if count is not None else ""
            return f"✅ {name}: {t}{extra}"
        return f"➕ انتخاب {name}"

    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label(a, "Source A", na), callback_data="repo:set:source_a")],
        [InlineKeyboardButton(label(b, "Source B", nb), callback_data="repo:set:source_b")],
        [InlineKeyboardButton(label(d, "Destination"), callback_data="repo:set:dest")],
        [InlineKeyboardButton("🔄 بررسی دسترسی ربات", callback_data="repo:check_access")],
        [InlineKeyboardButton("🔄 Reset Source 1 Counter", callback_data="repo:reset:source_a")],
        [InlineKeyboardButton("🔄 Reset Source 2 Counter", callback_data="repo:reset:source_b")],
        [InlineKeyboardButton("📊 آمار مخزن", callback_data="repo:stats")],
        [InlineKeyboardButton("🔙 منوی آرشیو", callback_data="arch:menu")],
    ])


async def _start_repo_channel_setup(update, context, slot: str):
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return
    context.user_data["waiting"] = f"set_repo_channel:{slot}"
    names = {"source_a": "Source A", "source_b": "Source B", "dest": "Destination Channel"}
    slot_name = names.get(slot, slot)
    try:
        markup = channel_picker_keyboard(slot)
        await message.reply_text(
            f"📢 تنظیم {slot_name} (مخزن کانال‌ها)\n\n"
            "دکمه «➕ افزودن کانال» پایین صفحه را لمس کن و کانال را از فهرست رسمی تلگرام انتخاب کن.\n"
            "ربات باید در کانال ادمین باشد.\n"
            "برای لغو ❌ لغو یا /cancel را بزن.",
            reply_markup=markup,
        )
    except Exception as exc:
        print(f"REPO_CHANNEL_PICKER_ERROR slot={slot}: {exc!r}")
        await message.reply_text(
            f"📢 تنظیم {slot_name}\n\n"
            "دکمه انتخاب کانال قابل نمایش نیست. آیدی عددی کانال را همین‌جا بفرست.\n"
            "برای لغو /cancel را بزن.",
            reply_markup=ReplyKeyboardRemove(),
        )


async def receive_chat_shared(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    shared = message.chat_shared if message else None
    if not shared or not user:
        return
    waiting = context.user_data.get("waiting")

    # --- Dynamic Auto Forward channel picker ---
    if waiting == "set_dynamic_af_channel":
        if not can_auto_forward(user.id):
            context.user_data["waiting"] = None
            await message.reply_text("🔒 اجازه افزودن آرشیو Dynamic AF را نداری.", reply_markup=ReplyKeyboardRemove())
            return
        if int(shared.request_id) != DYNAMIC_AF_REQUEST_ID:
            await message.reply_text("درخواست انتخاب کانال با مرحله فعلی هماهنگ نیست. دوباره /dynamicaf را اجرا کن.")
            return
        try:
            chat = await context.bot.get_chat(shared.chat_id)
            me = await context.bot.get_me()
            member = await context.bot.get_chat_member(chat.id, me.id)
            status = getattr(member, "status", None)
            if status not in ("administrator", "creator"):
                await message.reply_text("❌ ربات در این کانال ادمین نیست. ابتدا ربات را ادمین کانال کن.")
                return
            if status == "administrator" and not bool(getattr(member, "can_post_messages", False)):
                await message.reply_text("❌ مجوز Post Messages برای ربات فعال نیست.")
                return
            title = getattr(shared, "title", None) or getattr(chat, "title", None) or str(chat.id)
            artist_name = _dynamic_artist_name(title)
            if not artist_name:
                await message.reply_text("❌ نتوانستم نام هنرمند را از عنوان کانال استخراج کنم.")
                return
            data = load_dynamic_af_data()
            entries = data.setdefault(str(user.id), [])
            if any(int(x.get("chat_id", 0)) == int(chat.id) for x in entries):
                await message.reply_text("این کانال قبلاً ثبت شده است.")
                return
            if any(_dynamic_artist_match(x.get("artist", ""), artist_name) for x in entries):
                await message.reply_text(f"برای هنرمند «{artist_name}» قبلاً آرشیو ثبت شده است.")
                return
            invite_link = ""
            if not getattr(chat, "username", None):
                try:
                    invite_link = await context.bot.export_chat_invite_link(chat.id)
                except TelegramError:
                    invite_link = ""
            entries.append({
                "chat_id": int(chat.id),
                "title": str(title),
                "artist": artist_name,
                "username": getattr(chat, "username", None) or "",
                "invite_link": invite_link,
            })
            save_dynamic_af_data(data)
            context.user_data["waiting"] = "set_dynamic_af_channel"
            updated = dynamic_af_channels(user.id)
            await message.reply_text(
                f"✅ آرشیو «{artist_name}» با موفقیت به Dynamic Auto Forward اضافه شد.\n\n"
                + dynamic_af_management_text(updated),
                reply_markup=dynamic_af_management_keyboard(updated),
            )
            await message.reply_text(
                "برای افزودن آرشیو بعدی، دکمهٔ افزودن کانال را بزن؛ برای پایان «لغو» را بزن.",
                reply_markup=dynamic_af_picker_keyboard(),
            )
            return
        except TelegramError as exc:
            await message.reply_text(f"❌ تأیید کانال ناموفق بود. مطمئن شو ربات ادمین کانال است.\n{exc}")
            return

    # --- Repo channel picker ---
    if isinstance(waiting, str) and waiting.startswith("set_repo_channel:"):
        try:
            slot = waiting.rsplit(":", 1)[1]
            expected_rid = REPO_SLOT_REQUEST_IDS.get(slot)
            if expected_rid is not None and int(shared.request_id) != int(expected_rid):
                await message.reply_text("درخواست انتخاب کانال با مرحله فعلی هماهنگ نیست. دوباره از منوی مخزن انتخاب کن.")
                return
            chat = await context.bot.get_chat(shared.chat_id)
            me = await context.bot.get_me()
            member = await context.bot.get_chat_member(chat.id, me.id)
            status = getattr(member, "status", None)
            if status not in ("administrator", "creator"):
                await message.reply_text("❌ ربات در این کانال ادمین نیست. ابتدا ربات را ادمین کن و دوباره انتخاب کن.")
                return
            title = getattr(shared, "title", None) or getattr(chat, "title", None) or str(chat.id)
            username = getattr(chat, "username", None) or ""
            channel_repo.set_repo_channel(DATA_DIR, user.id, slot, chat.id, title, username)
            context.user_data["waiting"] = None
            names = {"source_a": "Source A", "source_b": "Source B", "dest": "Destination"}
            await message.reply_text(
                f"✅ کانال {names.get(slot, slot)} تنظیم شد.\n"
                f"• عنوان: {title}\n• شناسه: `{chat.id}`\n\n"
                "تنظیمات مخزن جدا از Auto Forward ذخیره می‌شوند و پس از Restart باقی می‌مانند.",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=ReplyKeyboardRemove(),
            )
            await message.reply_text("🗂 منوی مخزن کانال‌ها", reply_markup=repo_menu_keyboard(user.id))
        except TelegramError as exc:
            await message.reply_text(
                f"❌ تأیید کانال ناموفق بود.\n{exc}\nمطمئن شو ربات ادمین کانال است."
            )
        return

    # --- Auto Forward channel picker (unchanged behavior) ---
    if not (isinstance(waiting, str) and waiting.startswith("set_auto_forward_channel:")):
        return
    if not can_auto_forward(user.id):
        context.user_data["waiting"] = None
        await message.reply_text("🔒 اجازه تنظیم کانال Auto Forward را نداری.", reply_markup=ReplyKeyboardRemove())
        return
    try:
        slot = waiting.rsplit(":", 1)[1]
        expected_req = 3 if slot == "source" else int(slot)
        if str(shared.request_id) != str(expected_req):
            await message.reply_text("درخواست انتخاب کانال با مرحله فعلی هماهنگ نیست. دوباره دستور تنظیم کانال را اجرا کن.")
            return
        chat = await context.bot.get_chat(shared.chat_id)
        me = await context.bot.get_me()
        member = await context.bot.get_chat_member(chat.id, me.id)
        status = getattr(member, "status", None)
        if status not in ("administrator", "creator"):
            await message.reply_text("❌ ربات در این کانال ادمین نیست. ابتدا ربات را ادمین کن و دوباره کانال را انتخاب کن.")
            return
        if status == "administrator" and not bool(getattr(member, "can_post_messages", False)):
            await message.reply_text("❌ مجوز Post Messages برای ربات فعال نیست. این مجوز را فعال کن و دوباره انتخاب کن.")
            return
        title = getattr(shared, "title", None) or getattr(chat, "title", None) or str(chat.id)
        set_af_channel(context, slot, chat.id, title, user.id)
        context.user_data["waiting"] = None
        log_admin_activity(f"SET_CHANNEL slot={slot} chat_id={chat.id} actor={user.id} via=chat_picker")
        if slot == "1":
            slot_name = "Main Channel"
        elif slot == "2":
            slot_name = "Full Archive"
        elif slot == "source":
            slot_name = "Source Channel"
        else:
            slot_name = f"Channel {slot}"
        await message.reply_text(
            f"✅ کانال {slot_name} تنظیم شد.\n• عنوان: {title}\n• شناسه: `{chat.id}`\n\nاین تنظیم فقط برای حساب خودت ذخیره شد و پس از ری‌استارت باقی می‌ماند.",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=ReplyKeyboardRemove(),
        )
    except TelegramError as exc:
        await message.reply_text(
            f"❌ نتوانستم کانال انتخاب‌شده را تأیید کنم.\n{exc}\n\nمطمئن شو ربات ادمین کانال و دارای مجوز Post Messages است.",
        )


# Backward-compat helpers now remain user-scoped.
def get_af_chat_id(context: ContextTypes.DEFAULT_TYPE, user_id: Optional[int] = None):
    ch = get_af_channel(context, "1", user_id)
    return ch["chat_id"] if ch else None


def get_af_chat_title(context: ContextTypes.DEFAULT_TYPE, user_id: Optional[int] = None) -> str:
    ch = get_af_channel(context, "1", user_id)
    return ch.get("title") or "" if ch else ""


def set_af_destination(context: ContextTypes.DEFAULT_TYPE, chat_id, title: str = "", user_id: Optional[int] = None):
    set_af_channel(context, "1", chat_id, title, user_id)

def _is_audio_media_error(exc: BaseException) -> bool:
    """True only for errors that clearly relate to sending as Telegram Audio."""
    msg = str(exc).lower()
    keywords = (
        "audio", "voice", "thumbnail", "thumb", "duration", "title",
        "performer", "wrong file", "file must be", "media_empty",
        "wrong type", "unsupported", "too big for audio",
    )
    return any(k in msg for k in keywords)



async def stage_one_track_to_source1(bot, source1_chat_id: int, track: dict) -> tuple:
    """Send one processed track to Source Channel. Returns (status, info_dict_or_error)."""
    output_path = track.get("output_path")
    if not output_path or not os.path.isfile(output_path):
        return "failed", "فایل خروجی در دسترس نیست."
    filename = track.get("filename") or "track.mp3"
    title = track.get("title")
    performer = track.get("artist") or track.get("performer")
    duration = track.get("duration")
    cover = track.get("cover")
    thumb = None
    try:
        if cover:
            thumb = make_telegram_thumbnail(cover)
    except Exception:
        thumb = None
    try:
        with open(output_path, "rb") as f:
            msg = await bot.send_audio(
                chat_id=source1_chat_id,
                audio=f,
                filename=filename,
                title=title or None,
                performer=performer or None,
                duration=duration,
                thumbnail=thumb,
                caption=None,
            )
        audio = getattr(msg, "audio", None) or getattr(msg, "document", None)
        file_id = getattr(audio, "file_id", None) if audio else None
        file_unique_id = getattr(audio, "file_unique_id", "") if audio else ""
        if not file_id:
            return "failed", "file_id پس از ارسال به Source Channel دریافت نشد."
        return "sent", {
            "message_id": msg.message_id,
            "file_id": file_id,
            "file_unique_id": file_unique_id or "",
        }
    except RetryAfter as e:
        wait_seconds = max(1, int(getattr(e, "retry_after", 1)))
        print(f"MG stage flood control: wait {wait_seconds}s")
        await asyncio.sleep(wait_seconds + 1)
        return await stage_one_track_to_source1(bot, source1_chat_id, track)
    except (TimedOut, NetworkError) as e:
        print("MG stage network:", repr(e))
        return "unknown", str(e)
    except Exception as e:
        print("MG stage error:", repr(e))
        return "failed", str(e)


async def ensure_dynamic_archive_link(bot, user_id: Optional[int], artist: Optional[str]) -> None:
    """Best-effort cache invite links for every registered artist in an Artist tag."""
    if not user_id or not artist:
        return
    candidates = split_artists(str(artist))
    if not candidates:
        return
    store = load_dynamic_af_data()
    entries = store.get(str(int(user_id)), [])
    changed = False
    for candidate in candidates:
        matched = next((entry for entry in entries
                        if _dynamic_artist_match(entry.get("artist", ""), candidate)), None)
        if not matched:
            continue
        if matched.get("username") or matched.get("invite_link") or matched.get("invite_link_attempted"):
            continue
        try:
            invite_link = await bot.export_chat_invite_link(int(matched["chat_id"]))
        except TelegramError as exc:
            print("Could not create private archive invite link:", repr(exc))
            invite_link = ""
        matched["invite_link_attempted"] = True
        if invite_link:
            matched["invite_link"] = invite_link
        changed = True
    if changed:
        try:
            save_dynamic_af_data(store)
        except Exception as exc:
            print("Could not save private archive invite links:", repr(exc))


async def send_mg_group_to_dest(bot, dest_chat_id: int, staged_tracks: list, *, user_id: int, dest_slot: str) -> tuple:
    """Send a media group to destination using staged file_ids (no host re-download)."""
    if not staged_tracks:
        return "failed", "گروه خالی است."
    if len(staged_tracks) > 10:
        return "failed", "گروه بیشتر از ۱۰ ترک است."
    media = []
    caption_mode = "fa" if str(dest_slot).startswith("dyn_") or str(dest_slot) == "2" else "main"
    for t in staged_tracks:
        if caption_mode == "main":
            await ensure_dynamic_archive_link(bot, user_id, t.get("artist") or t.get("performer"))
        caption = build_auto_caption(
            user_id,
            int(dest_chat_id),
            t.get("output_path") or "",
            t.get("artist") or t.get("performer"),
            caption_mode,
        )
        media.append(
            InputMediaAudio(
                media=t["file_id"],
                filename=t.get("filename") or "track.mp3",
                title=t.get("title") or None,
                performer=t.get("performer") or t.get("artist") or None,
                duration=t.get("duration"),
                caption=caption,
                parse_mode=ParseMode.HTML if caption else None,
            )
        )
    try:
        await bot.send_media_group(chat_id=dest_chat_id, media=media)
        return "sent", "ok"
    except RetryAfter as e:
        wait_seconds = max(1, int(getattr(e, "retry_after", 1)))
        print(f"MG media-group flood control: wait {wait_seconds}s")
        await asyncio.sleep(wait_seconds + 1)
        return await send_mg_group_to_dest(bot, dest_chat_id, staged_tracks, user_id=user_id, dest_slot=dest_slot)
    except (TimedOut, NetworkError) as e:
        print("MG send_media_group network:", repr(e))
        return "unknown", str(e)
    except Exception as e:
        print("MG send_media_group error:", repr(e))
        return "failed", str(e)


async def cleanup_source1_for_op(bot, store, op_id: str) -> tuple:
    """Delete only this operation's staged messages from Source Channel."""
    op = store.get_operation(op_id)
    if not op:
        return False, "عملیات پیدا نشد."
    chat_id = int(op["source1_chat_id"])
    ids = store.staged_message_ids(op_id)
    if not ids:
        store.set_operation_status(op_id, album_media_group.ST_COMPLETED)
        return True, "پیامی برای حذف نبود؛ وضعیت Completed ثبت شد."
    deleted = 0
    failed = 0
    for mid in ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=int(mid))
            deleted += 1
        except TelegramError as e:
            failed += 1
            print(f"MG cleanup delete failed mid={mid}: {e!r}")
        await asyncio.sleep(0.05)
    if failed == 0:
        store.set_operation_status(op_id, album_media_group.ST_COMPLETED)
        return True, f"✅ پاک‌سازی Source Channel انجام شد ({deleted} پیام)."
    store.set_operation_status(op_id, album_media_group.ST_CLEANUP_PENDING)
    return False, f"⚠️ پاک‌سازی ناقص: حذف‌شده {deleted}، ناموفق {failed}. می‌توانی دوباره تلاش کنی."


async def run_album_media_group_pipeline(
    context,
    *,
    owner_id: int,
    source1_chat_id: int,
    dest_chat_id: int,
    targets: list,
    dest_slot: str,
    progress_message=None,
) -> str:
    """Stage → group → send_media_group → cleanup. Memory-friendly sequential staging."""
    store = get_mg_store()
    # Prepare track payloads without holding all file bytes
    track_payloads = []
    for t in targets:
        track_payloads.append({
            "index": t.get("index", 0),
            "filename": t.get("filename") or "track.mp3",
            "title": t.get("title"),
            "artist": t.get("artist") or t.get("performer"),
            "duration": t.get("duration"),
            "output_path": t.get("output_path"),
            "cover": t.get("cover"),
            "operation_id": t.get("operation_id"),
            "album_operation_id": t.get("album_operation_id"),
        })
    op_id = store.create_operation(
        owner_id=owner_id,
        source1_chat_id=source1_chat_id,
        dest_chat_id=dest_chat_id,
        tracks=track_payloads,
        meta={"dest_slot": dest_slot},
    )
    context.user_data["af_mg_last_op_id"] = op_id
    store.set_operation_status(op_id, album_media_group.ST_PENDING)

    # Stage one-by-one
    staged_ok = 0
    for i, t in enumerate(track_payloads):
        status, info = await stage_one_track_to_source1(context.bot, source1_chat_id, t)
        if status == "sent":
            store.mark_track_staged(
                op_id,
                int(t["index"]),
                int(info["message_id"]),
                info["file_id"],
                info.get("file_unique_id") or "",
            )
            staged_ok += 1
            # free heavy cover bytes from payload after stage
            t["cover"] = None
            if isinstance(targets[i], dict):
                # keep path for potential retry of single AF; cover can stay if needed
                pass
        elif status == "unknown":
            store.mark_track_failed(op_id, int(t["index"]))
            return (
                f"❌ انتقال به Source Channel در ترک {t.get('index')} نامشخص ماند (شبکه).\n"
                f"عملیات {op_id[:8]}… متوقف شد؛ پیام‌های staged باقی ماندند."
            )
        else:
            store.mark_track_failed(op_id, int(t["index"]))
            return (
                f"❌ انتقال ترک {t.get('index')} به Source Channel ناموفق بود: {info}\n"
                f"ارسال گروهی شروع نشد."
            )
        await asyncio.sleep(0.35)

    if not store.all_tracks_staged(op_id):
        return "❌ همه ترک‌ها در Source Channel تأیید نشدند؛ Media Group شروع نشد."

    store.set_operation_status(op_id, album_media_group.ST_STAGED)
    groups = store.ensure_groups(op_id)
    db_tracks = {int(tr["track_index"]): tr for tr in store.get_tracks(op_id)}

    sent_g = failed_g = unknown_g = 0
    for g in groups:
        if g.get("status") == album_media_group.ST_SENT:
            sent_g += 1
            continue
        idxs = json.loads(g["track_indexes_json"])
        staged = []
        for ti in idxs:
            tr = db_tracks.get(int(ti))
            if not tr or not tr.get("file_id"):
                store.set_group_status(op_id, int(g["group_index"]), album_media_group.ST_FAILED, "missing file_id")
                failed_g += 1
                staged = None
                break
            original_track = next((x for x in track_payloads if int(x.get("index", -1)) == int(ti)), {})
            staged.append({
                **dict(tr),
                "output_path": original_track.get("output_path"),
                "artist": original_track.get("artist") or tr.get("performer"),
            })
        if staged is None:
            continue
        store.set_group_status(op_id, int(g["group_index"]), album_media_group.ST_SENDING)
        status, detail = await send_mg_group_to_dest(
            context.bot, dest_chat_id, staged, user_id=owner_id, dest_slot=dest_slot
        )
        if status == "sent":
            store.set_group_status(op_id, int(g["group_index"]), album_media_group.ST_SENT)
            # Mark each audio track and count it with the same stable ID used by
            # the single-track AF route. Cover and summary messages are never counted.
            for ti in idxs:
                for t in targets:
                    if int(t.get("index", -1)) == int(ti):
                        _set_status_for_slot(t, dest_slot, "sent")
                        t["selected"] = False
                        stable_track_id = t.get("operation_id") or next(
                            (x.get("operation_id") for x in track_payloads if int(x.get("index", -1)) == int(ti)),
                            None,
                        )
                        if stable_track_id:
                            await update_full_archive_counter_after_success(
                                context.bot, owner_id, int(dest_chat_id), tracks_delta=1,
                                operation_id=f"album-track:{stable_track_id}:{int(dest_chat_id)}",
                            )
            sent_g += 1
        elif status == "unknown":
            store.set_group_status(op_id, int(g["group_index"]), album_media_group.ST_UNKNOWN, str(detail))
            unknown_g += 1
            return (
                f"❓ گروه {int(g['group_index'])+1} وضعیت نامشخص (شبکه).\n"
                f"گروه‌های قبلی ارسال‌شده مجدداً فرستاده نمی‌شوند.\n"
                f"op={op_id[:8]}… | موفق {sent_g} | نامشخص {unknown_g}"
            )
        else:
            store.set_group_status(op_id, int(g["group_index"]), album_media_group.ST_FAILED, str(detail))
            failed_g += 1
            return (
                f"❌ گروه {int(g['group_index'])+1} ناموفق: {detail}\n"
                f"پیام‌های Source Channel حفظ شدند. op={op_id[:8]}…"
            )
        await asyncio.sleep(0.5)

    if not store.groups_all_sent(op_id):
        return f"ارسال ناقص. موفق {sent_g} | ناموفق {failed_g} | نامشخص {unknown_g}"

    # Album count is intentionally handled by the caller only when every
    # original album track is confirmed sent. This pipeline counts audio tracks
    # individually above, with stable IDs, and never counts cover/summary posts.
    store.set_operation_status(op_id, album_media_group.ST_CLEANUP_PENDING)
    ok, cleanup_msg = await cleanup_source1_for_op(context.bot, store, op_id)
    sizes = [len(json.loads(g["track_indexes_json"])) for g in store.get_groups(op_id)]
    return (
        f"✅ Media Group تمام شد.\n"
        f"ترک‌ها: {len(track_payloads)} | گروه‌ها: {sizes}\n"
        f"{cleanup_msg}"
    )


async def send_album_tracks_as_media_groups(bot, chat_id, targets: list) -> tuple:
    """Backward-compatible name: sequential single sends (no Media Group)."""
    sent_n = failed_n = unknown_n = 0
    ordered = sorted(
        [t for t in targets if t.get("_last_send_status") != "sent"],
        key=lambda t: (t.get("index") is None, t.get("index", 0)),
    )
    for i, t in enumerate(ordered):
        status, detail = await send_processed_to_channel(
            bot,
            chat_id,
            t.get("output_path"),
            filename=t.get("filename") or "track.mp3",
            title=t.get("title"),
            performer=t.get("artist"),
            duration=t.get("duration"),
            cover=t.get("cover"),
        )
        t["_last_send_status"] = status
        if status == "sent":
            sent_n += 1
        elif status == "unknown":
            unknown_n += 1
        else:
            failed_n += 1
        if i + 1 < len(ordered):
            await asyncio.sleep(0.35)
    return sent_n, failed_n, unknown_n


async def send_processed_to_channel(
    bot,
    chat_id,
    output_path: str,
    *,
    filename: str,
    title: Optional[str] = None,
    performer: Optional[str] = None,
    duration: Optional[int] = None,
    cover: Optional[bytes] = None,
    user_id: Optional[int] = None,
    caption_mode: Optional[str] = None,
    artist: Optional[str] = None,
) -> tuple:
    """
    Send processed file to destination channel.
    Returns (status, detail) where status is 'sent', 'failed', or 'unknown'.
    Uses send_audio first; falls back to send_document only on clear audio-media errors.
    Network/timeout/permission errors do NOT auto-fallback (avoids possible duplicates).
    """
    if not output_path or not os.path.isfile(output_path):
        return "failed", "فایل خروجی در دسترس نیست."

    effective_artist = artist or performer
    if caption_mode == "main":
        await ensure_dynamic_archive_link(bot, user_id, effective_artist)
    caption = build_auto_caption(user_id, int(chat_id), output_path, effective_artist, caption_mode or "")
    thumb = None
    try:
        if cover:
            thumb = make_telegram_thumbnail(cover)
    except Exception:
        thumb = None

    try:
        with open(output_path, "rb") as f:
            await bot.send_audio(
                chat_id=chat_id,
                audio=f,
                filename=filename,
                title=title or None,
                performer=performer or None,
                duration=duration,
                thumbnail=thumb,
                caption=caption,
                parse_mode=ParseMode.HTML if caption else None,
            )
        return "sent", "audio"
    except (TimedOut, NetworkError) as e:
        print("AF send_audio network/timeout:", repr(e))
        return "unknown", f"وضعیت ارسال نامشخص (شبکه/تایم‌اوت): {e}"
    except TelegramError as e:
        if not _is_audio_media_error(e):
            print("AF send_audio non-media error:", repr(e))
            return "failed", str(e)
        print("AF send_audio media error, trying document:", repr(e))
    except Exception as e:
        print("AF send_audio unexpected:", repr(e))
        return "failed", str(e)

    try:
        with open(output_path, "rb") as f:
            await bot.send_document(
                chat_id=chat_id,
                document=f,
                filename=filename,
                caption=caption,
                parse_mode=ParseMode.HTML if caption else None,
            )
        return "sent", "document"
    except (TimedOut, NetworkError) as e:
        print("AF send_document network/timeout:", repr(e))
        return "unknown", f"وضعیت ارسال نامشخص (شبکه/تایم‌اوت): {e}"
    except Exception as e:
        print("AF send_document error:", repr(e))
        return "failed", str(e)


def _status_for_slot(info: dict, slot: str) -> str:
    statuses = info.get("statuses") or {}
    if str(slot) in statuses:
        return statuses[str(slot)]
    # legacy single status
    if str(slot) == "1" and info.get("status"):
        return info.get("status")
    return "pending"


def _set_status_for_slot(info: dict, slot: str, status: str):
    statuses = info.setdefault("statuses", {})
    statuses[str(slot)] = status
    if str(slot) == "1":
        info["status"] = status


def af_single_keyboard(context: ContextTypes.DEFAULT_TYPE, user_id: Optional[int] = None) -> Optional[InlineKeyboardMarkup]:
    if user_id is not None and not can_auto_forward(user_id):
        return None
    rows = []
    ch1 = get_af_channel(context, "1", user_id)
    ch2 = get_af_channel(context, "2", user_id)
    if ch1:
        rows.append([InlineKeyboardButton(
            f"🚀 AF — {af_channel_label(context, '1', user_id)[:40]}",
            callback_data="autofw:single:1",
        )])
    if ch2:
        rows.append([InlineKeyboardButton(
            f"🚀 AF — {af_channel_label(context, '2', user_id)[:40]}",
            callback_data="autofw:single:2",
        )])
    info = context.user_data.get("af_last_output") or {}
    artist = str(info.get("performer") or "")
    for ch in dynamic_af_channels(user_id):
        if any(_dynamic_artist_match(ch.get("artist", ""), part) for part in split_artists(artist)):
            rows.append([InlineKeyboardButton(
                f"🚀 AF — {ch.get('artist', 'Archive')[:40]}",
                callback_data=f"autofw:single:dyn_{int(ch['chat_id'])}",
            )])
    if not rows:
        return None
    return InlineKeyboardMarkup(rows)


def af_archive_keyboard(context: ContextTypes.DEFAULT_TYPE, user_id: Optional[int] = None) -> InlineKeyboardMarkup:
    rows = []
    if user_id is None or can_auto_forward(user_id):
        ch1 = get_af_channel(context, "1", user_id)
        ch2 = get_af_channel(context, "2", user_id)
        if ch1:
            rows.append([InlineKeyboardButton(
                f"🚀 AF — {af_channel_label(context, '1', user_id)[:40]}",
                callback_data="autofw:archive:1",
            )])
        if ch2:
            rows.append([InlineKeyboardButton(
                f"🚀 AF — {af_channel_label(context, '2', user_id)[:40]}",
                callback_data="autofw:archive:2",
            )])
        info = context.user_data.get("af_last_output") or {}
        artist = str(info.get("performer") or "")
        for ch in dynamic_af_channels(user_id):
            if any(_dynamic_artist_match(ch.get("artist", ""), part) for part in split_artists(artist)):
                rows.append([InlineKeyboardButton(
                    f"🚀 AF — {ch.get('artist', 'Archive')[:40]}",
                    callback_data=f"autofw:archive:dyn_{int(ch['chat_id'])}",
                )])
    rows.extend([
        [InlineKeyboardButton("✅ این آهنگ تموم شد", callback_data="arch:finish_current")],
        [InlineKeyboardButton("⏭ آهنگ بعدی", callback_data="arch:next")],
        [InlineKeyboardButton("⏮ آهنگ قبلی", callback_data="arch:previous")],
        [InlineKeyboardButton("⏩ رد کردن این آهنگ بدون ارسال فایل", callback_data="arch:skip_current")],
    ])
    return InlineKeyboardMarkup(rows)


def af_album_main_keyboard(context, tracks: List[dict], user_id: Optional[int]) -> InlineKeyboardMarkup:
    rows = []
    destinations = []
    if get_af_channel(context, "1", user_id):
        destinations.append(("1", f"🚀 AF — Playlist"))
    if get_af_channel(context, "2", user_id):
        destinations.append(("2", f"🚀 AF — {af_channel_label(context, '2', user_id)[:34]}"))
    main_artists = context.user_data.get("af_album_main_artists") or []
    for ch in dynamic_af_main_destinations(context, user_id, main_artists):
        destinations.append((f"dyn_{int(ch['chat_id'])}", f"🚀 AF — {ch.get('artist', 'Archive')[:34]}"))
    for key, label in destinations:
        rows.append([InlineKeyboardButton(label, callback_data=f"autofw:album_slot:{key}")])
    rows.append([InlineKeyboardButton("📦 ارسال Media Group", callback_data="autofw:album_mg_send_active")])
    rows.append([InlineKeyboardButton("🧹 پاکسازی Source Channel (عملیات جاری)", callback_data="autofw:album_mg_cleanup")])
    rows.append([InlineKeyboardButton("🎵 Auto Forward Selected Tracks", callback_data="autofw:album_selected_menu")])
    rows.append([InlineKeyboardButton("⏭️ Skip Auto Forward", callback_data="autofw:album_skip")])
    return InlineKeyboardMarkup(rows)


def af_album_selected_keyboard(
    tracks: List[dict],
    slot: str,
    context,
    user_id: Optional[int] = None,
) -> InlineKeyboardMarkup:
    rows = []
    for t in tracks:
        st = _status_for_slot(t, slot)
        sel = bool(t.get("selected", False))
        idx = t.get("index", 0)
        title = (t.get("title") or "—")[:34]
        if st == "sent":
            prefix = "✅"
        elif st == "sending":
            prefix = "⏳"
        elif st == "failed":
            prefix = "❌" if not sel else "☑️"
        elif st == "unknown":
            prefix = "❓"
        else:
            prefix = "☑️" if sel else "☐"
        cb = f"autofw:album_toggle:{slot}:{idx}" if st in ("pending", "failed") else f"autofw:album_noop:{slot}:{idx}"
        rows.append([InlineKeyboardButton(f"{prefix} {idx+1:02d}. {title}", callback_data=cb)])
        for guest in (t.get("guest_destinations") or []):
            guest_id = int(guest["chat_id"])
            guest_status = _status_for_slot(t, f"dyn_{guest_id}")
            guest_prefix = "✅" if guest_status == "sent" else ("⏳" if guest_status == "sending" else ("❌" if guest_status == "failed" else "🚀"))
            rows.append([InlineKeyboardButton(
                f"{guest_prefix} AF — {guest.get('artist', 'Guest')[:32]} (Track {idx+1:02d})",
                callback_data=f"autofw:album_guest:{idx}:{guest_id}",
            )])
    rows.append([
        InlineKeyboardButton("✅ انتخاب همه", callback_data=f"autofw:album_all:{slot}"),
        InlineKeyboardButton("⬜ لغو همه", callback_data=f"autofw:album_none:{slot}"),
    ])
    rows.append([InlineKeyboardButton("🚀 ارسال انتخاب‌شده‌ها", callback_data=f"autofw:album_send:{slot}")])
    rows.append([InlineKeyboardButton("🔄 تلاش مجدد ناموفق‌ها", callback_data=f"autofw:album_retry:{slot}")])
    if get_af_channel(context, "1", user_id):
        rows.append([InlineKeyboardButton("🚀 Auto Forward — Playlist", callback_data="autofw:album_playlist_selected")])
    rows.append([InlineKeyboardButton("🔙 Back", callback_data="autofw:album_back")])
    return InlineKeyboardMarkup(rows)


# ==================== عضویت اجباری کانال ====================
REQUIRED_CHANNEL = "@Nistplay"
REQUIRED_CHANNEL_URL = "https://t.me/Nistplay"


def membership_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 عضویت در کانال", url=REQUIRED_CHANNEL_URL)],
        [InlineKeyboardButton("✅ عضو شدم", callback_data="membership:check")],
    ])


async def membership_gate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Block every user-facing update until the user joins the required channel."""
    user = update.effective_user
    if user is None:
        return
    remember_seen_user(user)

    query = update.callback_query
    is_member = False
    check_error = None
    try:
        member = await context.bot.get_chat_member(
            chat_id=REQUIRED_CHANNEL,
            user_id=user.id,
        )
        status = getattr(member, "status", "")
        is_member = status in ("member", "administrator", "creator") or (
            status == "restricted" and bool(getattr(member, "is_member", False))
        )
    except TelegramError as exc:
        check_error = exc
        print(f"Required-channel membership check failed for {user.id}: {exc!r}")

    if is_member:
        if query and query.data == "membership:check":
            await query.answer("عضویت شما تأیید شد ✅")
            if query.message:
                await query.message.reply_text(
                    "✅ عضویت شما تأیید شد. حالا می‌تونی از ربات استفاده کنی.",
                    reply_markup=main_reply_keyboard(),
                )
            raise ApplicationHandlerStop
        return

    if query:
        await query.answer(
            "ابتدا باید عضو کانال شوید." if not check_error
            else "بررسی عضویت فعلاً ممکن نیست؛ کمی بعد دوباره تلاش کن.",
            show_alert=True,
        )
        if query.message:
            await query.message.reply_text(
                "🔒 برای استفاده از ربات، ابتدا عضو کانال زیر شو و سپس «عضو شدم» را بزن.\n\n"
                + ("⚠️ در حال حاضر بررسی عضویت با خطا مواجه شده؛ بعداً دوباره تلاش کن."
                   if check_error else ""),
                reply_markup=membership_keyboard(),
            )
    elif update.effective_message:
        message = (
            "🔒 برای استفاده از ربات، ابتدا عضو کانال زیر شو و سپس «عضو شدم» را بزن."
            if not check_error else
            "⚠️ در حال حاضر امکان بررسی عضویت وجود ندارد. کمی بعد دوباره تلاش کن."
        )
        await update.effective_message.reply_text(
            message,
            reply_markup=membership_keyboard(),
        )

    # Stop processing this update so no command, callback, or file handler can run.
    raise ApplicationHandlerStop


async def receive_channel_repo_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ingest audio posts from configured Source A / Source B repository channels.

    Stores only Telegram references + metadata. Does not download audio to host.
    """
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat or chat.type != "channel":
        return
    audio = message.audio or (message.document if message.document and is_audio_mime(getattr(message.document, "mime_type", None) or "") else None)
    if not audio:
        return
    chat_id = chat.id
    # Find which owners have this channel as source_a or source_b
    all_ch = channel_repo.load_repo_channels(DATA_DIR)
    matched_owners = []
    for owner_str, slots in all_ch.items():
        for slot_name in ("source_a", "source_b"):
            ch = (slots or {}).get(slot_name)
            if ch and int(ch.get("chat_id") or 0) == int(chat_id):
                try:
                    matched_owners.append((int(owner_str), slot_name))
                except ValueError:
                    pass
    if not matched_owners:
        return
    file_id = getattr(audio, "file_id", "") or ""
    file_unique_id = getattr(audio, "file_unique_id", "") or ""
    file_name = getattr(audio, "file_name", None) or getattr(audio, "title", None) or ""
    title = getattr(audio, "title", None) or ""
    performer = getattr(audio, "performer", None) or ""
    duration = int(getattr(audio, "duration", 0) or 0)
    file_size = int(getattr(audio, "file_size", 0) or 0)
    mime_type = getattr(audio, "mime_type", None) or ""
    for owner_id, source in matched_owners:
        try:
            channel_repo.upsert_track(
                DATA_DIR, owner_id, source, chat_id, message.message_id,
                file_id=file_id,
                file_unique_id=file_unique_id,
                file_name=file_name or "",
                title=title or "",
                performer=performer or "",
                duration=duration,
                file_size=file_size,
                mime_type=mime_type or "",
                status="received",
            )
            print(f"REPO_TRACK owner={owner_id} source={source} msg={message.message_id} title={title!r}")
        except Exception as exc:
            print(f"REPO_TRACK upsert error: {exc!r}")


async def error_handler(update, context):
    import traceback
    err = context.error
    # Temporary network/gateway failures are retried by the updater; log briefly.
    safe_error = str(err).replace(TOKEN or "__NO_TOKEN__", "[REDACTED]")
    if isinstance(err, (NetworkError, TimedOut)):
        print(f"BOT TRANSIENT NETWORK ERROR (will retry): {safe_error}")
        log_admin_error(f"TRANSIENT_NETWORK: {safe_error}")
        return
    print("BOT ERROR:", safe_error)
    log_admin_error(safe_error)
    traceback.print_exception(type(err), err, err.__traceback__)



async def playnist_import_intake(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Store cover, summary text and audio track references from the registered Import channel."""
    message=update.effective_message
    chat=update.effective_chat
    if not message or not chat or chat.type != 'channel':
        return
    print(f"PLAYNIST_IMPORT_DIAG: received channel_post chat_id={chat.id} message_id={getattr(message, 'message_id', 0)}")
    record_path = DATA_DIR/'playnist_import_channel.json'
    try:
        record=json.loads(record_path.read_text(encoding='utf-8'))
    except Exception as exc:
        print(f"PLAYNIST_IMPORT_DIAG: registration file missing/unreadable path={record_path.name} error={type(exc).__name__}: {exc}")
        return
    try:
        registered_id = int(record.get('chat_id',0))
    except (TypeError, ValueError):
        registered_id = 0
    if registered_id != int(chat.id):
        print(f"PLAYNIST_IMPORT_DIAG: channel mismatch received={chat.id} registered={registered_id}")
        return
    kind=''; file_id=''; unique=''; title=''; performer=''; filename=''; mime=''; duration=None; thumb=''
    if message.photo:
        media=message.photo[-1]; kind='cover'; file_id=media.file_id; unique=media.file_unique_id
    elif message.audio:
        media=message.audio; kind='track'; file_id=media.file_id; unique=media.file_unique_id
        title=media.title or ''; performer=media.performer or ''; filename=media.file_name or ''; mime=media.mime_type or ''
        try: duration=int(media.duration) if media.duration is not None else None
        except (TypeError, ValueError): duration=None
        th=getattr(media, 'thumbnail', None)
        if th is not None:
            thumb=getattr(th, 'file_id', '') or ''
    elif message.document and (message.document.mime_type or '').lower().startswith('audio/'):
        media=message.document; kind='track'; file_id=media.file_id; unique=media.file_unique_id
        filename=media.file_name or ''; mime=media.mime_type or ''
        th=getattr(media, 'thumbnail', None)
        if th is not None:
            thumb=getattr(th, 'file_id', '') or ''
    elif message.text or message.caption:
        kind='summary'
    else:
        print(f"PLAYNIST_IMPORT_DIAG: ignored unsupported post chat_id={chat.id} message_id={message.message_id}")
        return
    print(f"PLAYNIST_IMPORT_DIAG: classified kind={kind} chat_id={chat.id} message_id={message.message_id} title={title!r} filename={filename!r} duration={duration} thumb={bool(thumb)}")
    ok=playnist_sync.publish_import_event(
        OWNER_ID,chat.id,message.message_id,kind,file_id,unique,title,performer,filename,
        message.caption or message.text or '',mime,duration,thumb)
    if ok:
        print(f"PLAYNIST_IMPORT_DIAG: API accepted kind={kind} message_id={message.message_id}")
    else:
        print(f"PLAYNIST_IMPORT_INTAKE_FAILED: API publish returned false kind={kind} channel={chat.id} message={message.message_id}")

async def playnist_import_channel_forward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Register the owner's Playnist Import channel from a forwarded channel post."""
    message = update.effective_message
    user = update.effective_user
    if not message or not user or int(user.id) != int(OWNER_ID):
        return

    origin = getattr(message, "forward_origin", None)
    if not origin or getattr(origin, "type", None) != "channel":
        await message.reply_text(
            "⚠️ این پیام از یک کانال فوروارد نشده است. یک پیام معمولی از کانال Playnist Import را به گفت‌وگوی خصوصی بات فوروارد کن."
        )
        return

    source_chat = getattr(origin, "chat", None)
    if not source_chat or not getattr(source_chat, "id", None):
        await message.reply_text("❌ اطلاعات کانال از پیام فورواردشده قابل تشخیص نبود. دوباره یک پیام از کانال فوروارد کن.")
        return

    record = {
        "chat_id": int(source_chat.id),
        "title": str(getattr(source_chat, "title", "") or ""),
        "username": str(getattr(source_chat, "username", "") or ""),
        "linked_at": int(time.time()),
        "linked_by": int(user.id),
    }
    ensure_data_dir()
    target = DATA_DIR / "playnist_import_channel.json"
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, target)

    synced = playnist_sync.publish_import_channel(user.id, record)
    username_line = (f"\nشناسه عمومی: @{record['username']}" if record["username"]
                    else "\nنوع کانال: خصوصی یا بدون نام کاربری")
    await message.reply_text(
        "✅ کانال Playnist Import ثبت شد.\n\n"
        f"نام کانال: {record['title'] or 'بدون عنوان'}\n"
        f"شناسه عددی: `{record['chat_id']}`"
        f"{username_line}\n\n"
        + ("☁️ اطلاعات با موفقیت به Playnist API ارسال شد." if synced else
           "⚠️ کانال روی بات ذخیره شد، اما همگام‌سازی API ناموفق بود. تنظیمات اتصال API را بررسی کن."),
        parse_mode=ParseMode.MARKDOWN,
    )


async def miniapp_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Open the private Playnist Telegram Mini App."""
    user = update.effective_user
    if not user or int(user.id) != int(OWNER_ID):
        if update.effective_message:
            await update.effective_message.reply_text("این بخش فقط برای مالک ربات فعال است.")
        return
    url = (os.getenv("MINI_APP_URL") or "").strip()
    if not url.startswith("https://"):
        if update.effective_message:
            await update.effective_message.reply_text(
                "آدرس HTTPS مینی‌اپ هنوز تنظیم نشده است. ابتدا پوشه miniapp را روی یک هاست استاتیک منتشر کن و سپس آدرس آن را در متغیر MINI_APP_URL قرار بده."
            )
        return
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("🎵 باز کردن Playnist", web_app=WebAppInfo(url=url))
    ]])
    await update.effective_message.reply_text(
        "🎧 *Playnist Manager*\n\nمدیریت و مرور آرشیو موسیقی در تلگرام.",
        reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN,
    )

async def appcode_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message
    chat = update.effective_chat
    if not user or not message:
        return
    if int(user.id) != int(OWNER_ID):
        await message.reply_text("این بخش فقط برای مالک ربات فعال است.")
        return
    if not chat or chat.type != "private":
        await message.reply_text("برای امنیت، /appcode را فقط در گفت‌وگوی خصوصی بات اجرا کن.")
        return
    code = f"{secrets.randbelow(900_000) + 100_000:06d}"
    if not playnist_sync.publish_login_code(user.id, code, ttl_seconds=300):
        await message.reply_text("اتصال API هنوز آماده نیست یا همگام‌سازی ناموفق بود؛ کد صادر نشد.")
        return
    await message.reply_text(
        "🔐 کد اتصال Playnist Manager\n\n"
        f"`{code}`\n\n"
        "این کد فقط یک‌بار قابل استفاده است و ۵ دقیقه اعتبار دارد. آن را برای کسی نفرست.",
        parse_mode=ParseMode.MARKDOWN,
    )


def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing!")

    ensure_data_dir()
    if OWNER_ID and os.getenv("PLAYNIST_API_URL"):
        playnist_sync.start_snapshot_loop(DATA_DIR, OWNER_ID, interval=60)

    async def post_init(application):
        # Commands shown in Telegram's built-in menu button.
        await application.bot.set_my_commands([
            BotCommand("start", "🏠 شروع و نمایش منوی اصلی"),
            BotCommand("app", "🎵 بازکردن Playnist Mini App"),
            BotCommand("appcode", "🔐 کد اتصال Playnist Manager"),
            BotCommand("single", "🎧 فعال‌کردن حالت آهنگ تکی"),
            BotCommand("album", "💿 شروع حالت آلبوم"),
            BotCommand("archive", "📚 بازکردن آرشیو موسیقی"),
            BotCommand("poster", "🖼️ ساخت پوستر آرتیست"),
            BotCommand("tag", "⚙️ تنظیم تگ‌های پیش‌فرض"),
            BotCommand("version", "ℹ️ نمایش نسخهٔ ربات"),
            BotCommand("unreleasedcover", "🖼️ مدیریت کاور Unreleased Track"),
            BotCommand("setchannel1", "📢 تنظیم کانال اصلی AF"),
            BotCommand("setchannel2", "📢 تنظیم کانال Full Archive AF"),
            BotCommand("dynamicaf", "✨ مدیریت آرشیوهای Dynamic Auto Forward"),
            BotCommand("facounts", "📊 مدیریت شمارنده‌های Full Archive"),
            BotCommand("addsource", "📥 افزودن کانال منبع"),
            BotCommand("sources", "📋 وضعیت منابع"),
            BotCommand("channelstatus", "ℹ️ وضعیت کانال‌ها"),
            BotCommand("cancel", "❌ لغو عملیات فعلی"),
        ])

    # Separate HTTP clients: long read timeout for getUpdates long-polling,
    # and resilient timeouts for regular Bot API calls.
    request = HTTPXRequest(
        connection_pool_size=20, connect_timeout=30, read_timeout=90,
        write_timeout=90, pool_timeout=30,
    )
    updates_request = HTTPXRequest(
        connection_pool_size=8, connect_timeout=30, read_timeout=90,
        write_timeout=60, pool_timeout=30,
    )
    install_telegram_resilience()
    app = (
        Application.builder()
        .token(TOKEN)
        .request(request)
        .get_updates_request(updates_request)
        .post_init(post_init)
        .concurrent_updates(False)  # avoid overlapping update processing
        .build()
    )

    app.add_handler(TypeHandler(Update, membership_gate), group=-1)

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("app", miniapp_command))
    app.add_handler(CommandHandler("appcode", appcode_command))
    app.add_handler(CommandHandler("single", single_mode_command))
    app.add_handler(CommandHandler("archive", archive_start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("tag", tag_command))
    app.add_handler(CommandHandler("album", album_command))
    app.add_handler(CommandHandler("version", version_command))
    app.add_handler(CommandHandler("poster", poster_command))
    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(CommandHandler("M9", m9_command))
    app.add_handler(CommandHandler("m9", m9_command))
    app.add_handler(CommandHandler("unreleasedcover", unreleased_cover_command))
    app.add_handler(CommandHandler("setchannel", setchannel_command))
    app.add_handler(CommandHandler("setchannel1", setchannel1_command))
    app.add_handler(CommandHandler("setchannel2", setchannel2_command))
    app.add_handler(CommandHandler("dynamicaf", dynamicaf_command))
    app.add_handler(CommandHandler("facounts", full_archive_counts_command))
    app.add_handler(CommandHandler("addsource", addsource_command))
    app.add_handler(CommandHandler("sources", sources_command))
    app.add_handler(CommandHandler("channelstatus", channelstatus_command))

    app.add_handler(CallbackQueryHandler(admin_callback_handler, pattern=r"^admin:"))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.CHAT_SHARED, receive_chat_shared))
    # Owner-only Playnist Import channel registration via forwarded channel post.
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & filters.FORWARDED, playnist_import_channel_forward)
    )
    # Playnist Import channel intake: photos become covers, text becomes summary, audio becomes tracks.
    app.add_handler(MessageHandler(
        filters.ChatType.CHANNEL & (filters.PHOTO | filters.AUDIO | filters.Document.ALL | filters.TEXT),
        playnist_import_intake,
    ), group=-2)
    # Channel repository intake (Source A / B posts) — must see channel updates
    app.add_handler(
        MessageHandler(
            filters.ChatType.CHANNEL & (filters.AUDIO | filters.Document.ALL),
            receive_channel_repo_audio,
        )
    )

    app.add_handler(
        MessageHandler(
            filters.AUDIO | filters.Document.ALL, receive_audio
        )
    )
    app.add_handler(
        MessageHandler(filters.PHOTO | filters.Document.IMAGE, receive_picture)
    )
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text)
    )

    app.add_error_handler(error_handler)

    print("Music Tag Bot is running...")
    # drop_pending_updates=False keeps backlog; bootstrap_retries=-1 retries
    # temporary network failures (e.g. Bad Gateway) during startup forever.
    # PTB's updater already applies backoff on NetworkError during getUpdates.
    app.run_polling(
        drop_pending_updates=False,
        bootstrap_retries=-1,
        poll_interval=1.0,
        timeout=30,
        allowed_updates=None,
    )


if __name__ == "__main__":
    main()
