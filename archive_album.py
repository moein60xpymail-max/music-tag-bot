"""Archive Album Mode — persistent multi-album processing for Music Tag Bot v9.

Stores initial track fingerprints (Telegram refs + original tags) and album
assignment state so processing can resume after restart.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Optional

SCHEMA_VERSION = 1
APP_VERSION = "9.0.0"
STATUS_PENDING = "pending"
STATUS_ASSIGNED = "assigned"
STATUS_COMPLETED = "completed"


class ArchiveAlbumError(ValueError):
    pass


class ArchiveAlbumStore:
    def __init__(self, data_dir: Path | str):
        self.root = Path(data_dir) / "archive_album"
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, user_id: int) -> Path:
        return self.root / f"{int(user_id)}.json"

    def empty(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "session_id": None,
            "artist_name": "",
            "artist_id": None,
            "album_count": 0,
            "current_album_index": 0,  # 0-based
            "phase": "idle",  # idle|collect_all|album_name|album_tracks|album_edit|singles|done
            "tracks": [],  # initial registry
            "albums": [],  # [{name, track_ids, status}]
            "created_at": int(time.time()),
            "updated_at": int(time.time()),
        }

    def load(self, user_id: int) -> dict[str, Any]:
        p = self.path(user_id)
        if not p.exists():
            return self.empty()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return self.empty()
            base = self.empty()
            for k, v in base.items():
                data.setdefault(k, v)
            return data
        except Exception:
            raise ArchiveAlbumError("فایل وضعیت Archive Album قابل خواندن نیست.")

    def save(self, user_id: int, data: dict[str, Any]) -> None:
        data["updated_at"] = int(time.time())
        data["app_version"] = APP_VERSION
        p = self.path(user_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)

    def clear(self, user_id: int) -> None:
        p = self.path(user_id)
        if p.exists():
            p.unlink()

    def start_session(
        self,
        user_id: int,
        *,
        artist_name: str = "",
        artist_id: Optional[str] = None,
        album_count: int = 1,
    ) -> dict[str, Any]:
        data = self.empty()
        data["session_id"] = uuid.uuid4().hex
        data["artist_name"] = (artist_name or "").strip()
        data["artist_id"] = artist_id
        data["album_count"] = max(1, int(album_count))
        data["current_album_index"] = 0
        data["phase"] = "collect_all"
        data["tracks"] = []
        data["albums"] = [
            {"name": "", "track_ids": [], "status": "pending"}
            for _ in range(data["album_count"])
        ]
        self.save(user_id, data)
        return data

    def register_track(
        self,
        user_id: int,
        *,
        file_id: str = "",
        file_unique_id: str = "",
        message_id: Optional[int] = None,
        chat_id: Optional[int] = None,
        file_name: str = "",
        title: str = "",
        artist: str = "",
        album: str = "",
        duration: int = 0,
        order: Optional[int] = None,
    ) -> dict[str, Any]:
        data = self.load(user_id)
        if data.get("phase") not in ("collect_all", "album_tracks"):
            # Allow registration during collect_all primarily
            pass
        tid = uuid.uuid4().hex
        entry = {
            "id": tid,
            "file_id": file_id or "",
            "file_unique_id": file_unique_id or "",
            "message_id": message_id,
            "chat_id": chat_id,
            "file_name": file_name or "",
            "original_title": title or "",
            "original_artist": artist or "",
            "original_album": album or "",
            "duration": int(duration or 0),
            "order": order if order is not None else len(data.get("tracks") or []),
            "status": STATUS_PENDING,
            "assigned_album_index": None,
            "local_path": None,
            "registered_at": int(time.time()),
        }
        data.setdefault("tracks", []).append(entry)
        self.save(user_id, data)
        return entry

    def finish_collect_all(self, user_id: int) -> dict[str, Any]:
        data = self.load(user_id)
        if not data.get("tracks"):
            raise ArchiveAlbumError("هنوز آهنگی ثبت نشده است.")
        data["phase"] = "album_name"
        data["current_album_index"] = 0
        self.save(user_id, data)
        return data

    def set_album_name(self, user_id: int, name: str) -> dict[str, Any]:
        data = self.load(user_id)
        idx = int(data.get("current_album_index") or 0)
        albums = data.get("albums") or []
        if idx < 0 or idx >= len(albums):
            raise ArchiveAlbumError("شاخص آلبوم نامعتبر است.")
        albums[idx]["name"] = (name or "").strip()
        data["albums"] = albums
        data["phase"] = "album_tracks"
        self.save(user_id, data)
        return data

    def _match_key(self, track: dict) -> tuple:
        return (
            (track.get("file_unique_id") or "").strip(),
            (track.get("file_id") or "").strip(),
            (track.get("file_name") or "").casefold().strip(),
            (track.get("original_title") or "").casefold().strip(),
            int(track.get("duration") or 0),
        )

    def match_incoming(
        self,
        user_id: int,
        *,
        file_id: str = "",
        file_unique_id: str = "",
        file_name: str = "",
        title: str = "",
        duration: int = 0,
    ) -> tuple[Optional[dict], str]:
        """Return (track, reason). reason: matched|ambiguous|not_found|already_assigned."""
        data = self.load(user_id)
        pending = [
            t for t in (data.get("tracks") or [])
            if t.get("status") == STATUS_PENDING
        ]
        if not pending:
            return None, "not_found"

        fu = (file_unique_id or "").strip()
        fid = (file_id or "").strip()
        fname = (file_name or "").casefold().strip()
        ttl = (title or "").casefold().strip()
        dur = int(duration or 0)

        # 1) unique file id
        if fu:
            hits = [t for t in pending if (t.get("file_unique_id") or "").strip() == fu]
            if len(hits) == 1:
                return hits[0], "matched"
            if len(hits) > 1:
                return None, "ambiguous"

        if fid:
            hits = [t for t in pending if (t.get("file_id") or "").strip() == fid]
            if len(hits) == 1:
                return hits[0], "matched"
            if len(hits) > 1:
                return None, "ambiguous"

        # 2) filename + duration
        if fname:
            hits = [
                t for t in pending
                if (t.get("file_name") or "").casefold().strip() == fname
                and (not dur or int(t.get("duration") or 0) == dur or not t.get("duration"))
            ]
            if len(hits) == 1:
                return hits[0], "matched"
            if len(hits) > 1:
                # try title disambiguation
                if ttl:
                    hits2 = [t for t in hits if (t.get("original_title") or "").casefold().strip() == ttl]
                    if len(hits2) == 1:
                        return hits2[0], "matched"
                return None, "ambiguous"

        # 3) title + duration
        if ttl:
            hits = [
                t for t in pending
                if (t.get("original_title") or "").casefold().strip() == ttl
                and (not dur or int(t.get("duration") or 0) == dur or not t.get("duration"))
            ]
            if len(hits) == 1:
                return hits[0], "matched"
            if len(hits) > 1:
                return None, "ambiguous"

        return None, "not_found"

    def assign_track(self, user_id: int, track_id: str, album_index: Optional[int] = None) -> dict[str, Any]:
        data = self.load(user_id)
        idx = album_index if album_index is not None else int(data.get("current_album_index") or 0)
        track = next((t for t in data.get("tracks") or [] if t.get("id") == track_id), None)
        if not track:
            raise ArchiveAlbumError("آهنگ پیدا نشد.")
        if track.get("status") != STATUS_PENDING:
            raise ArchiveAlbumError("این آهنگ قبلاً اختصاص داده شده است.")
        track["status"] = STATUS_ASSIGNED
        track["assigned_album_index"] = idx
        albums = data.get("albums") or []
        if 0 <= idx < len(albums):
            ids = albums[idx].setdefault("track_ids", [])
            if track_id not in ids:
                ids.append(track_id)
        self.save(user_id, data)
        return track

    def mark_album_completed(self, user_id: int, album_index: Optional[int] = None) -> dict[str, Any]:
        data = self.load(user_id)
        idx = album_index if album_index is not None else int(data.get("current_album_index") or 0)
        albums = data.get("albums") or []
        if 0 <= idx < len(albums):
            albums[idx]["status"] = "completed"
            # mark tracks completed
            for tid in albums[idx].get("track_ids") or []:
                for t in data.get("tracks") or []:
                    if t.get("id") == tid:
                        t["status"] = STATUS_COMPLETED
        # advance
        next_idx = idx + 1
        if next_idx < int(data.get("album_count") or 0):
            data["current_album_index"] = next_idx
            data["phase"] = "album_name"
        else:
            remaining = [t for t in data.get("tracks") or [] if t.get("status") == STATUS_PENDING]
            if remaining:
                data["phase"] = "singles"
            else:
                data["phase"] = "done"
        self.save(user_id, data)
        return data

    def pending_tracks(self, user_id: int) -> list[dict]:
        data = self.load(user_id)
        return [t for t in (data.get("tracks") or []) if t.get("status") == STATUS_PENDING]

    def progress_text(self, user_id: int) -> str:
        data = self.load(user_id)
        total = len(data.get("tracks") or [])
        pending = sum(1 for t in data.get("tracks") or [] if t.get("status") == STATUS_PENDING)
        assigned = sum(1 for t in data.get("tracks") or [] if t.get("status") == STATUS_ASSIGNED)
        completed = sum(1 for t in data.get("tracks") or [] if t.get("status") == STATUS_COMPLETED)
        idx = int(data.get("current_album_index") or 0) + 1
        count = int(data.get("album_count") or 0)
        artist = data.get("artist_name") or "—"
        phase = data.get("phase") or "idle"
        album_name = ""
        albums = data.get("albums") or []
        if 0 <= idx - 1 < len(albums):
            album_name = albums[idx - 1].get("name") or ""
        lines = [
            f"📚 Archive Album Mode",
            f"آرتیست: {artist}",
            f"فاز: {phase}",
            f"آلبوم: {idx} از {count}" + (f" — {album_name}" if album_name else ""),
            f"آهنگ‌ها: کل {total} | در انتظار {pending} | اختصاص‌یافته {assigned} | تکمیل {completed}",
        ]
        return "\n".join(lines)
