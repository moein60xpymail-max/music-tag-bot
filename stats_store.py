"""Persistent statistics for Music Tag Bot v8.3.5.

Stores daily counters that survive restarts. Weekly/monthly views are
derived from the daily buckets.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict

SCHEMA = 1
COUNTER_KEYS = (
    "tracks_processed",
    "edit_ops",
    "files_sent",
    "ops_success",
    "ops_failed",
)


class StatsStore:
    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.path = self.root / "statistics.json"
        self.root.mkdir(parents=True, exist_ok=True)

    def _empty(self) -> Dict[str, Any]:
        return {
            "schema": SCHEMA,
            "updated": time.time(),
            "days": {},  # YYYY-MM-DD -> counters
            "totals": {k: 0 for k in COUNTER_KEYS},
        }

    def load(self) -> Dict[str, Any]:
        for candidate in (self.path, self.path.with_suffix(".json.bak")):
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("schema") == SCHEMA:
                    data.setdefault("days", {})
                    data.setdefault("totals", {k: 0 for k in COUNTER_KEYS})
                    for k in COUNTER_KEYS:
                        data["totals"].setdefault(k, 0)
                    return data
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
        return self._empty()

    def save(self, data: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data = dict(data)
        data["schema"] = SCHEMA
        data["updated"] = time.time()
        tmp = self.path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if self.path.exists():
            shutil.copy2(self.path, self.path.with_suffix(".json.bak"))
        os.replace(tmp, self.path)

    def _day_key(self, d: date | None = None) -> str:
        return (d or date.today()).isoformat()

    def record(self, **kwargs: int) -> None:
        """Increment one or more counters for today and totals."""
        data = self.load()
        day = self._day_key()
        bucket = data["days"].setdefault(day, {k: 0 for k in COUNTER_KEYS})
        for k, v in kwargs.items():
            if k not in COUNTER_KEYS:
                continue
            n = int(v or 0)
            if n == 0:
                continue
            bucket[k] = int(bucket.get(k, 0)) + n
            data["totals"][k] = int(data["totals"].get(k, 0)) + n
        self.save(data)

    def _sum_range(self, start: date, end: date) -> Dict[str, int]:
        data = self.load()
        out = {k: 0 for k in COUNTER_KEYS}
        cur = start
        while cur <= end:
            bucket = data["days"].get(cur.isoformat(), {})
            for k in COUNTER_KEYS:
                out[k] += int(bucket.get(k, 0))
            cur += timedelta(days=1)
        return out

    def snapshot(self) -> Dict[str, Any]:
        today = date.today()
        week_start = today - timedelta(days=today.weekday())  # Monday
        month_start = today.replace(day=1)
        data = self.load()
        return {
            "today": self._sum_range(today, today),
            "week": self._sum_range(week_start, today),
            "month": self._sum_range(month_start, today),
            "totals": dict(data.get("totals") or {}),
            "updated": data.get("updated"),
            "days_count": len(data.get("days") or {}),
        }

    def export_dict(self) -> Dict[str, Any]:
        return self.load()

    def import_dict(self, payload: Dict[str, Any], merge: bool = False) -> None:
        if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
            raise ValueError("invalid statistics payload")
        if not merge:
            self.save(payload)
            return
        current = self.load()
        for day, bucket in (payload.get("days") or {}).items():
            if not isinstance(bucket, dict):
                continue
            cur_bucket = current["days"].setdefault(day, {k: 0 for k in COUNTER_KEYS})
            for k in COUNTER_KEYS:
                cur_bucket[k] = int(cur_bucket.get(k, 0)) + int(bucket.get(k, 0))
        for k in COUNTER_KEYS:
            current["totals"][k] = int(current["totals"].get(k, 0)) + int(
                (payload.get("totals") or {}).get(k, 0)
            )
        self.save(current)


def format_stats_block(title: str, counters: Dict[str, int]) -> str:
    return (
        f"**{title}**\n"
        f"• آهنگ‌های پردازش‌شده: {counters.get('tracks_processed', 0)}\n"
        f"• عملیات ویرایش: {counters.get('edit_ops', 0)}\n"
        f"• فایل‌های ارسال‌شده: {counters.get('files_sent', 0)}\n"
        f"• عملیات موفق: {counters.get('ops_success', 0)}\n"
        f"• عملیات ناموفق: {counters.get('ops_failed', 0)}"
    )
