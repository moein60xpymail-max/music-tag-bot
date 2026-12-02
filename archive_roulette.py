"""Persistent, per-user Archive Roulette data and JSON backup helpers."""
from __future__ import annotations
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
APP_VERSION = "9.0.0"
STATUSES = {"active", "removed", "archived"}

class RouletteError(ValueError):
    pass

class ArchiveRouletteStore:
    def __init__(self, data_dir: Path | str):
        self.root = Path(data_dir) / "archive_roulette"
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, user_id: int) -> Path:
        return self.root / f"{int(user_id)}.json"

    def empty(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "artists": [],
            "history": [],
            "last_result_id": None,
            "settings": {"animation": True},
            "created_at": int(time.time()),
            "updated_at": int(time.time()),
        }

    def load(self, user_id: int) -> dict[str, Any]:
        p = self.path(user_id)
        if not p.exists():
            return self.empty()
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return self.validate(data)
        except Exception:
            # Preserve a damaged source file; do not silently overwrite it.
            raise RouletteError("اطلاعات ذخیره‌شدهٔ گردونه قابل خواندن نیست. فایل فعلی دست‌نخورده باقی ماند.")

    def save(self, user_id: int, data: dict[str, Any]) -> None:
        clean = self.validate(data)
        clean["updated_at"] = int(time.time())
        clean["app_version"] = APP_VERSION
        p = self.path(user_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)

    def validate(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise RouletteError("ساختار فایل باید یک شیء JSON باشد.")
        if data.get("backup_type") not in (None, "archive_roulette") and "schema_version" not in data:
            raise RouletteError("این فایل، بکاپ Archive Roulette نیست.")
        version = data.get("schema_version", SCHEMA_VERSION)
        if version != SCHEMA_VERSION:
            raise RouletteError(f"نسخهٔ ساختار بکاپ ({version}) پشتیبانی نمی‌شود.")
        artists = data.get("artists")
        history = data.get("history", [])
        if not isinstance(artists, list) or not isinstance(history, list):
            raise RouletteError("فهرست آرتیست‌ها یا تاریخچه ساختار معتبری ندارد.")
        seen_ids, seen_names = set(), set()
        normalized = []
        for item in artists:
            if not isinstance(item, dict):
                raise RouletteError("یکی از رکوردهای آرتیست نامعتبر است.")
            aid = str(item.get("id", "")).strip()
            name = str(item.get("name", "")).strip()
            status = item.get("status", "active")
            if not aid or not name or status not in STATUSES:
                raise RouletteError("یکی از آرتیست‌ها شناسه، نام یا وضعیت معتبر ندارد.")
            if aid in seen_ids:
                raise RouletteError("شناسهٔ تکراری در فهرست آرتیست‌ها وجود دارد.")
            key = name.casefold()
            if key in seen_names:
                raise RouletteError("نام آرتیست تکراری در فایل وجود دارد.")
            seen_ids.add(aid); seen_names.add(key)
            entry = {
                "id": aid, "name": name, "status": status,
                "added_at": int(item.get("added_at") or time.time()),
                "updated_at": int(item.get("updated_at") or time.time()),
            }
            sh = item.get("status_history")
            if isinstance(sh, list):
                entry["status_history"] = sh[-50:]
            normalized.append(entry)
        for row in history:
            if not isinstance(row, dict) or not str(row.get("artist_id", "")):
                raise RouletteError("یکی از رکوردهای تاریخچه نامعتبر است.")
        settings = data.get("settings", {})
        if not isinstance(settings, dict):
            raise RouletteError("تنظیمات گردونه نامعتبر است.")
        result = {
            "schema_version": SCHEMA_VERSION,
            "app_version": str(data.get("app_version") or APP_VERSION),
            "artists": normalized,
            "history": history[-5000:],
            "last_result_id": data.get("last_result_id"),
            "settings": {"animation": bool(settings.get("animation", True))},
            "created_at": int(data.get("created_at") or time.time()),
            "updated_at": int(data.get("updated_at") or time.time()),
        }
        return result

    def add_artists(self, user_id: int, names: list[str], status: str = "active") -> tuple[list[dict[str, Any]], int]:
        if status not in STATUSES:
            raise RouletteError("وضعیت آرتیست برای ثبت معتبر نیست.")
        data = self.load(user_id)
        existing = {a["name"].casefold() for a in data["artists"]}
        added = []
        skipped = 0
        now = int(time.time())
        for raw in names:
            name = " ".join(str(raw).strip().split())
            if not name:
                continue
            if len(name) > 100:
                skipped += 1
                continue
            key = name.casefold()
            if key in existing:
                skipped += 1
                continue
            existing.add(key)
            added.append({
                "id": uuid.uuid4().hex, "name": name, "status": status,
                "added_at": now, "updated_at": now,
            })
        if not added and not skipped:
            raise RouletteError("نام آرتیست وارد نشده است.")
        if added:
            data["artists"].extend(added)
            self.save(user_id, data)
        return added, skipped

    def add_artist(self, user_id: int, name: str) -> dict[str, Any]:
        added, skipped = self.add_artists(user_id, [name])
        if not added:
            raise RouletteError("این آرتیست از قبل در فهرست وجود دارد یا نام آن معتبر نیست.")
        return added[0]

    def set_status(self, user_id: int, artist_id: str, status: str) -> dict[str, Any]:
        """Transfer artist to a new status while preserving stable id and history.

        Supports direct active/removed -> archived without delete+re-add.
        """
        if status not in STATUSES:
            raise RouletteError("وضعیت درخواستی معتبر نیست.")
        data = self.load(user_id)
        item = next((a for a in data["artists"] if a["id"] == artist_id), None)
        if not item:
            raise RouletteError("آرتیست پیدا نشد.")
        old_status = item.get("status")
        if old_status == status:
            return item
        now = int(time.time())
        history = item.setdefault("status_history", [])
        history.append({"from": old_status, "to": status, "at": now})
        item["status_history"] = history[-50:]
        item["status"] = status
        item["updated_at"] = now
        self.save(user_id, data)
        return item

    def delete_artist(self, user_id: int, artist_id: str) -> None:
        data = self.load(user_id)
        old = len(data["artists"])
        data["artists"] = [a for a in data["artists"] if a["id"] != artist_id]
        if len(data["artists"]) == old:
            raise RouletteError("آرتیست پیدا نشد.")
        self.save(user_id, data)

    def spin(self, user_id: int) -> dict[str, Any]:
        import random
        data = self.load(user_id)
        active = [a for a in data["artists"] if a["status"] == "active"]
        if not active:
            raise RouletteError("هیچ آرتیست فعالی در گردونه نیست.")
        chosen = random.choice(active)
        entry = {"id": uuid.uuid4().hex, "artist_id": chosen["id"],
                 "artist_name": chosen["name"], "selected_at": int(time.time())}
        data["history"].append(entry)
        data["history"] = data["history"][-5000:]
        data["last_result_id"] = entry["id"]
        self.save(user_id, data)
        return {"artist": chosen, "history": entry, "data": self.load(user_id)}

    def clear_history(self, user_id: int) -> dict[str, Any]:
        """Clear spin history without changing the artist roster or statuses."""
        data = self.load(user_id)
        data["history"] = []
        data["last_result_id"] = None
        self.save(user_id, data)
        return data

    def export_payload(self, user_id: int, backup_kind: str = "manual") -> dict[str, Any]:
        data = self.load(user_id)
        return {
            "backup_type": "archive_roulette",
            "schema_version": SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "backup_kind": backup_kind,
            "backup_created_at": int(time.time()),
            "data": data,
        }

    def import_payload(self, user_id: int, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or payload.get("backup_type") != "archive_roulette":
            raise RouletteError("این فایل بکاپ معتبر Archive Roulette نیست.")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise RouletteError("نسخهٔ ساختار فایل بکاپ پشتیبانی نمی‌شود.")
        inner = payload.get("data")
        if not isinstance(inner, dict):
            raise RouletteError("بخش اطلاعات بکاپ وجود ندارد یا خراب است.")
        data = self.validate(inner)
        self.save(user_id, data)
        return data

def make_backup_bytes(store: ArchiveRouletteStore, user_id: int, kind: str = "manual") -> bytes:
    payload = store.export_payload(user_id, kind)
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

def backup_filename(kind: str = "manual") -> str:
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    safe_kind = re.sub(r"[^a-zA-Z0-9_-]", "", kind) or "manual"
    return f"Archive_Roulette_{safe_kind}_{stamp}.json"
