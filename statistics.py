"""Persistent statistics for Music Tag Bot v9.0.0.

Tracks unique users, daily/weekly/monthly active users, operations,
processed songs, albums, and feature usage. Designed for restart safety
on EthioDeploy (atomic JSON writes under DATA_DIR).
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Optional

SCHEMA_VERSION = 1
APP_VERSION = "9.0.0"
STATS_FILENAME = "bot_statistics.json"


def _now() -> int:
    return int(time.time())


def _day_key(ts: Optional[int] = None) -> str:
    t = ts if ts is not None else _now()
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%d")


def _week_key(ts: Optional[int] = None) -> str:
    t = ts if ts is not None else _now()
    dt = datetime.fromtimestamp(t, tz=timezone.utc)
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _month_key(ts: Optional[int] = None) -> str:
    t = ts if ts is not None else _now()
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m")


class StatisticsStore:
    def __init__(self, data_dir: Path | str):
        self.root = Path(data_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / STATS_FILENAME

    def empty(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "created_at": _now(),
            "updated_at": _now(),
            "users": {},  # user_id -> {first_seen, last_seen, ops}
            "daily_active": {},  # YYYY-MM-DD -> set of user_ids (as list)
            "weekly_active": {},
            "monthly_active": {},
            "counters": {
                "total_operations": 0,
                "processed_songs": 0,
                "created_albums": 0,
                "archive_mode_usage": 0,
                "auto_forward_usage": 0,
                "archive_album_mode_usage": 0,
                "roulette_spins": 0,
            },
            "daily_ops": {},  # YYYY-MM-DD -> count
            "growth": [],  # list of {date, users, ops} snapshots (capped)
        }

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return self.empty()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return self.empty()
            # Ensure required keys
            base = self.empty()
            for k, v in base.items():
                if k not in data:
                    data[k] = v
            if "counters" not in data or not isinstance(data["counters"], dict):
                data["counters"] = base["counters"]
            else:
                for ck, cv in base["counters"].items():
                    data["counters"].setdefault(ck, cv)
            return data
        except Exception:
            return self.empty()

    def save(self, data: dict[str, Any]) -> None:
        data["updated_at"] = _now()
        data["app_version"] = APP_VERSION
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def record_user(self, user_id: int, username: str = "", first_name: str = "") -> None:
        if not user_id:
            return
        data = self.load()
        uid = str(int(user_id))
        now = _now()
        users = data.setdefault("users", {})
        if uid not in users:
            users[uid] = {
                "first_seen": now,
                "last_seen": now,
                "ops": 0,
                "username": username or "",
                "first_name": first_name or "",
            }
        else:
            users[uid]["last_seen"] = now
            if username:
                users[uid]["username"] = username
            if first_name:
                users[uid]["first_name"] = first_name

        day = _day_key(now)
        week = _week_key(now)
        month = _month_key(now)

        for bucket_name, key in (
            ("daily_active", day),
            ("weekly_active", week),
            ("monthly_active", month),
        ):
            bucket = data.setdefault(bucket_name, {})
            s = set(bucket.get(key) or [])
            s.add(uid)
            bucket[key] = sorted(s)

        # Prune old daily keys (keep ~120 days)
        self._prune_bucket(data.get("daily_active") or {}, keep=120)
        self._prune_bucket(data.get("weekly_active") or {}, keep=60)
        self._prune_bucket(data.get("monthly_active") or {}, keep=24)

        self.save(data)

    def record_operation(
        self,
        user_id: int,
        *,
        processed_songs: int = 0,
        created_albums: int = 0,
        archive_mode: bool = False,
        auto_forward: bool = False,
        archive_album_mode: bool = False,
        roulette_spin: bool = False,
        count: int = 1,
    ) -> None:
        if not user_id:
            return
        data = self.load()
        uid = str(int(user_id))
        now = _now()
        users = data.setdefault("users", {})
        if uid not in users:
            users[uid] = {
                "first_seen": now,
                "last_seen": now,
                "ops": 0,
                "username": "",
                "first_name": "",
            }
        users[uid]["last_seen"] = now
        users[uid]["ops"] = int(users[uid].get("ops") or 0) + max(1, count)

        day = _day_key(now)
        week = _week_key(now)
        month = _month_key(now)
        for bucket_name, key in (
            ("daily_active", day),
            ("weekly_active", week),
            ("monthly_active", month),
        ):
            bucket = data.setdefault(bucket_name, {})
            s = set(bucket.get(key) or [])
            s.add(uid)
            bucket[key] = sorted(s)

        counters = data.setdefault("counters", {})
        counters["total_operations"] = int(counters.get("total_operations") or 0) + max(1, count)
        if processed_songs:
            counters["processed_songs"] = int(counters.get("processed_songs") or 0) + processed_songs
        if created_albums:
            counters["created_albums"] = int(counters.get("created_albums") or 0) + created_albums
        if archive_mode:
            counters["archive_mode_usage"] = int(counters.get("archive_mode_usage") or 0) + 1
        if auto_forward:
            counters["auto_forward_usage"] = int(counters.get("auto_forward_usage") or 0) + 1
        if archive_album_mode:
            counters["archive_album_mode_usage"] = int(counters.get("archive_album_mode_usage") or 0) + 1
        if roulette_spin:
            counters["roulette_spins"] = int(counters.get("roulette_spins") or 0) + 1

        daily_ops = data.setdefault("daily_ops", {})
        daily_ops[day] = int(daily_ops.get(day) or 0) + max(1, count)

        # Growth snapshot once per day
        growth = data.setdefault("growth", [])
        if not growth or growth[-1].get("date") != day:
            growth.append({
                "date": day,
                "users": len(users),
                "ops": counters["total_operations"],
            })
            data["growth"] = growth[-365:]

        self.save(data)

    def _prune_bucket(self, bucket: dict, keep: int) -> None:
        if len(bucket) <= keep:
            return
        keys = sorted(bucket.keys())
        for k in keys[:-keep]:
            bucket.pop(k, None)

    def summary(self) -> dict[str, Any]:
        data = self.load()
        users = data.get("users") or {}
        now = _now()
        day = _day_key(now)
        week = _week_key(now)
        month = _month_key(now)
        counters = data.get("counters") or {}

        new_today = 0
        for u in users.values():
            if _day_key(int(u.get("first_seen") or 0)) == day:
                new_today += 1

        last_activity = 0
        for u in users.values():
            last_activity = max(last_activity, int(u.get("last_seen") or 0))

        return {
            "total_users": len(users),
            "daily_active": len(data.get("daily_active", {}).get(day) or []),
            "weekly_active": len(data.get("weekly_active", {}).get(week) or []),
            "monthly_active": len(data.get("monthly_active", {}).get(month) or []),
            "new_users_today": new_today,
            "total_operations": int(counters.get("total_operations") or 0),
            "processed_songs": int(counters.get("processed_songs") or 0),
            "created_albums": int(counters.get("created_albums") or 0),
            "archive_mode_usage": int(counters.get("archive_mode_usage") or 0),
            "auto_forward_usage": int(counters.get("auto_forward_usage") or 0),
            "archive_album_mode_usage": int(counters.get("archive_album_mode_usage") or 0),
            "roulette_spins": int(counters.get("roulette_spins") or 0),
            "last_activity": last_activity,
            "growth": list(data.get("growth") or [])[-30:],
            "updated_at": data.get("updated_at"),
        }

    def export_payload(self) -> dict[str, Any]:
        data = self.load()
        return {
            "backup_type": "bot_statistics",
            "schema_version": SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "backup_created_at": _now(),
            "data": data,
        }

    def import_payload(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or payload.get("backup_type") != "bot_statistics":
            raise ValueError("این فایل بکاپ آمار معتبر نیست.")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("نسخه ساختار فایل آمار پشتیبانی نمی‌شود.")
        inner = payload.get("data")
        if not isinstance(inner, dict):
            raise ValueError("بخش داده آمار وجود ندارد یا خراب است.")
        # Merge carefully: keep existing if import is empty
        current = self.load()
        # Full replace of stats data after validation
        clean = self.empty()
        for k in clean:
            if k in inner:
                clean[k] = inner[k]
        self.save(clean)
        return clean


def group_tracks_for_media(n: int) -> list[int]:
    """Return group sizes for Auto Forward media groups.

    Rules:
    - Prefer groups of 10
    - Min group size 4, max 10
    - If remainder is 1/2/3, borrow from previous group so last is >= 4

    Examples from spec:
    4-> [4], 10->[10], 11->[7,4], 12->[8,4], 13->[9,4], 14->[10,4],
    20->[10,10], 21->[10,7,4], 22->[10,8,4], 23->[10,9,4],
    30->[10,10,10], 31->[10,10,7,4]
    """
    if n <= 0:
        return []
    if n < 4:
        # Spec assumes valid counts; still return a single group for safety
        return [n]

    groups: list[int] = []
    remaining = n
    while remaining > 0:
        if remaining <= 10:
            if remaining >= 4:
                groups.append(remaining)
                remaining = 0
            else:
                # Need to borrow from previous
                if not groups:
                    groups.append(remaining)
                    remaining = 0
                else:
                    need = 4 - remaining
                    prev = groups[-1]
                    # Reduce previous as much as needed but keep it >= 4
                    take = min(need, prev - 4)
                    if take < need:
                        # Not enough room in last group alone; pull from more groups if possible
                        groups[-1] = prev - take
                        remaining = remaining + take
                        # redistribute remaining into last
                        groups.append(remaining)
                        remaining = 0
                    else:
                        groups[-1] = prev - need
                        groups.append(4)
                        remaining = 0
        else:
            groups.append(10)
            remaining -= 10

    # Final safety: if any group < 4 (except when total < 4), rebalance
    if n >= 4 and any(g < 4 for g in groups):
        # Fallback recompute with explicit remainder handling
        full = n // 10
        rem = n % 10
        if rem == 0:
            return [10] * full
        if rem >= 4:
            return [10] * full + [rem]
        # rem in 1,2,3 -> last full becomes 10-(4-rem) = 6+rem, last=4
        if full >= 1:
            return [10] * (full - 1) + [10 - (4 - rem), 4]
        return [n]
    return groups


def split_into_groups(items: list, sizes: list[int] | None = None) -> list[list]:
    """Split ordered items into groups according to group_tracks_for_media."""
    if not items:
        return []
    sizes = sizes or group_tracks_for_media(len(items))
    out = []
    idx = 0
    for sz in sizes:
        out.append(items[idx:idx + sz])
        idx += sz
    if idx < len(items):
        out.append(items[idx:])
    return out
