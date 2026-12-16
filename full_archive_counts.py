"""Persistent Full Archive information-message counters.

The store is a small JSON file under DATA_DIR and is included in full backups.
It tracks one managed information post per registered Dynamic AF channel.
"""
from __future__ import annotations

import json
import re
import tempfile
import os
from pathlib import Path
from typing import Optional

STORE_NAME = "full_archive_counts.json"


def _path(data_dir: Path | str) -> Path:
    return Path(data_dir) / STORE_NAME


def _load(data_dir: Path | str) -> dict:
    path = _path(data_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and payload.get("schema_version") == 1:
            if not isinstance(payload.get("users"), dict):
                payload["users"] = {}
            return payload
    except (OSError, ValueError, TypeError):
        pass
    return {"schema_version": 1, "users": {}}


def _save(data_dir: Path | str, payload: dict) -> None:
    path = _path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
        except OSError:
            pass


def _user_records(payload: dict, user_id: int) -> dict:
    users = payload.setdefault("users", {})
    return users.setdefault(str(int(user_id)), {})


def normalize_digits(value: str) -> str:
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return str(value or "").translate(table)


def parse_info_text(text: str) -> Optional[dict]:
    """Parse album and music counters from the user's existing info message."""
    if not isinstance(text, str) or not text.strip():
        return None
    normalized = normalize_digits(text)
    album_match = None
    music_match = None
    album_re = re.compile(
        r"(?im)^[ \t]*📼[ \t]*(?:(?:بدون)\s+آلبوم|(?:فقط\s*)?(\d+)\s*(?:تا\s*)?آلبوم)\s*$"
    )
    music_re = re.compile(r"(?im)^[ \t]*🎵[ \t]*(\d+)\s*تا\s*موزیک\s*$")
    for match in album_re.finditer(normalized):
        album_match = match
        break
    for match in music_re.finditer(normalized):
        music_match = match
        break
    if not album_match or not music_match:
        return None
    album_line = album_match.group(0)
    if "بدون" in album_line:
        albums = 0
    else:
        albums = int(album_match.group(1))
    tracks = int(music_match.group(1))
    if albums < 0 or tracks < 0:
        return None
    return {
        "albums": albums,
        "tracks": tracks,
        "album_line_index": normalized[:album_match.start()].count("\n"),
        "music_line_index": normalized[:music_match.start()].count("\n"),
    }


def render_info_text(template: str, albums: int, tracks: int) -> str:
    """Replace only the two counter lines; preserve all other text and line endings."""
    lines = str(template or "").splitlines(keepends=True)
    album_done = music_done = False
    album_re = re.compile(
        r"^[ \t]*📼[ \t]*(?:(?:بدون)[ \t]+آلبوم|(?:فقط[ \t]*)?\d+[ \t]*(?:تا[ \t]*)?آلبوم)[ \t]*$"
    )
    music_re = re.compile(r"^[ \t]*🎵[ \t]*\d+[ \t]*تا[ \t]*موزیک[ \t]*$")
    for i, raw_line in enumerate(lines):
        body = raw_line.rstrip("\r\n")
        ending = raw_line[len(body):]
        normalized = normalize_digits(body)
        if not album_done and album_re.match(normalized):
            if int(albums) == 0:
                body = "📼 بدون آلبوم"
            elif int(albums) == 1:
                body = "📼 فقط 1 آلبوم"
            else:
                body = f"📼 {int(albums)} تا آلبوم"
            lines[i] = body + ending
            album_done = True
        elif not music_done and music_re.match(normalized):
            body = f"🎵 {int(tracks)} تا موزیک"
            lines[i] = body + ending
            music_done = True
    if not album_done or not music_done:
        raise ValueError("قالب پیام باید هر دو خط تعداد آلبوم و موزیک را داشته باشد.")
    return "".join(lines)


def list_records(data_dir: Path | str, user_id: int) -> dict:
    payload = _load(data_dir)
    return dict(_user_records(payload, user_id))


def get_record(data_dir: Path | str, user_id: int, chat_id: int) -> Optional[dict]:
    payload = _load(data_dir)
    record = _user_records(payload, user_id).get(str(int(chat_id)))
    return dict(record) if isinstance(record, dict) else None


def set_record(
    data_dir: Path | str, user_id: int, chat_id: int, *,
    template: str, albums: int, tracks: int, managed_message_id: int,
    source_chat_id: Optional[int] = None, source_message_id: Optional[int] = None,
) -> dict:
    payload = _load(data_dir)
    records = _user_records(payload, user_id)
    old = records.get(str(int(chat_id))) if isinstance(records.get(str(int(chat_id))), dict) else {}
    record = {
        "chat_id": int(chat_id),
        "template": str(template),
        "albums": int(albums),
        "tracks": int(tracks),
        "managed_message_id": int(managed_message_id),
        "source_chat_id": int(source_chat_id) if source_chat_id is not None else None,
        "source_message_id": int(source_message_id) if source_message_id is not None else None,
        "seen_operations": list(old.get("seen_operations") or [])[-1000:],
    }
    records[str(int(chat_id))] = record
    _save(data_dir, payload)
    return dict(record)


def set_managed_message_id(data_dir: Path | str, user_id: int, chat_id: int, message_id: int) -> None:
    payload = _load(data_dir)
    record = _user_records(payload, user_id).get(str(int(chat_id)))
    if not isinstance(record, dict):
        return
    record["managed_message_id"] = int(message_id)
    _save(data_dir, payload)


def apply_delta(
    data_dir: Path | str, user_id: int, chat_id: int, *,
    albums_delta: int = 0, tracks_delta: int = 0, operation_id: str,
) -> tuple[bool, Optional[dict]]:
    """Apply a successful forwarding delta once. Returns (changed, updated_record)."""
    if not operation_id:
        return False, get_record(data_dir, user_id, chat_id)
    payload = _load(data_dir)
    record = _user_records(payload, user_id).get(str(int(chat_id)))
    if not isinstance(record, dict):
        return False, None
    seen = list(record.get("seen_operations") or [])
    op = str(operation_id)
    if op in seen:
        return False, dict(record)
    record["albums"] = max(0, int(record.get("albums", 0)) + int(albums_delta))
    record["tracks"] = max(0, int(record.get("tracks", 0)) + int(tracks_delta))
    seen.append(op)
    record["seen_operations"] = seen[-1000:]
    _save(data_dir, payload)
    return True, dict(record)
