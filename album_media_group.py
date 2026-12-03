"""Advanced Album Media Group Auto Forward via Source Channel staging.

Independent path for Album Mode only. Does not replace single-track AF.

Flow:
  1) Stage each track one-by-one to the configured Source Channel
  2) Persist message ids + operation state
  3) Build 4–10 sized groups (last group never < 4 when n >= 4)
  4) send_media_group to destination using file_ids (no host re-download)
  5) After all groups Sent, delete only this operation's messages from the Source Channel
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCHEMA = 1

# Status values
ST_PENDING = "Pending"
ST_STAGED = "Staged"
ST_SENDING = "Sending"
ST_SENT = "Sent"
ST_FAILED = "Failed"
ST_UNKNOWN = "Unknown"
ST_CLEANUP_PENDING = "Cleanup Pending"
ST_COMPLETED = "Completed"


def partition_album_sizes(n: int) -> List[int]:
    """Split tracks into Telegram media groups (2..10 tracks each).

    Two- and three-track albums are sent as one group. For larger albums,
    retain the established 4..10 distribution, including the 11-track
    special split requested by the application.
    """
    if n < 2:
        return []
    if n <= 3:
        return [n]
    if n == 11:
        return [4, 7]
    sizes: List[int] = []
    remaining = n
    while remaining > 0:
        if remaining <= 10:
            if remaining >= 4 or not sizes:
                sizes.append(remaining)
                remaining = 0
            else:
                # remainder 1..3: borrow from previous group
                need = 4 - remaining
                prev = sizes[-1]
                # prev was at least 4; after borrow still >= 4 because
                # we only enter this branch when remaining < 4 and we came from >10
                sizes[-1] = prev - need
                sizes.append(4)
                remaining = 0
        else:
            left_after_10 = remaining - 10
            if left_after_10 == 0 or left_after_10 >= 4:
                sizes.append(10)
                remaining -= 10
            else:
                # left would be 1,2,3 → take remaining-4 instead (between 7 and 9)
                take = remaining - 4
                if take > 10:
                    take = 10
                if take < 4:
                    take = remaining
                sizes.append(take)
                remaining -= take
    # final safety: clamp
    out = []
    for s in sizes:
        if s < 2 or s > 10:
            # should not happen; fall back to safe chunks
            return _fallback_partition(n)
        out.append(s)
    if sum(out) != n:
        return _fallback_partition(n)
    return out


def _fallback_partition(n: int) -> List[int]:
    if n < 2:
        return []
    sizes = []
    remaining = n
    while remaining:
        if remaining > 10:
            take = 10
            if remaining - take < 4:
                take = remaining - 4
            sizes.append(take)
            remaining -= take
        else:
            sizes.append(remaining)
            remaining = 0
    return sizes


def apply_partition(items: Sequence[Any], sizes: Sequence[int]) -> List[List[Any]]:
    groups: List[List[Any]] = []
    idx = 0
    for s in sizes:
        groups.append(list(items[idx : idx + s]))
        idx += s
    return groups


class AlbumMediaGroupStore:
    """Persistent store for album media-group operations."""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "album_media_group.sqlite3"
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS operations (
                    op_id TEXT PRIMARY KEY,
                    owner_id INTEGER NOT NULL,
                    source1_chat_id INTEGER NOT NULL,
                    dest_chat_id INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    expected_count INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    meta_json TEXT
                );
                CREATE TABLE IF NOT EXISTS tracks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    op_id TEXT NOT NULL,
                    track_index INTEGER NOT NULL,
                    order_pos INTEGER NOT NULL,
                    source1_message_id INTEGER,
                    file_id TEXT,
                    file_unique_id TEXT,
                    filename TEXT,
                    title TEXT,
                    performer TEXT,
                    duration INTEGER,
                    status TEXT NOT NULL,
                    UNIQUE(op_id, track_index)
                );
                CREATE TABLE IF NOT EXISTS groups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    op_id TEXT NOT NULL,
                    group_index INTEGER NOT NULL,
                    track_indexes_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    last_error TEXT,
                    UNIQUE(op_id, group_index)
                );
                CREATE INDEX IF NOT EXISTS idx_tracks_op ON tracks(op_id);
                CREATE INDEX IF NOT EXISTS idx_groups_op ON groups(op_id);
                CREATE INDEX IF NOT EXISTS idx_ops_owner ON operations(owner_id);
                """
            )

    def create_operation(
        self,
        owner_id: int,
        source1_chat_id: int,
        dest_chat_id: int,
        tracks: List[Dict[str, Any]],
        meta: Optional[Dict[str, Any]] = None,
    ) -> str:
        op_id = uuid.uuid4().hex
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO operations(op_id, owner_id, source1_chat_id, dest_chat_id, status, "
                "expected_count, created_at, updated_at, meta_json) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    op_id,
                    int(owner_id),
                    int(source1_chat_id),
                    int(dest_chat_id),
                    ST_PENDING,
                    len(tracks),
                    now,
                    now,
                    json.dumps(meta or {}, ensure_ascii=False),
                ),
            )
            for order_pos, t in enumerate(tracks):
                conn.execute(
                    "INSERT INTO tracks(op_id, track_index, order_pos, status, filename, title, performer, duration) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (
                        op_id,
                        int(t.get("index", order_pos)),
                        order_pos,
                        ST_PENDING,
                        t.get("filename") or "track.mp3",
                        t.get("title"),
                        t.get("artist") or t.get("performer"),
                        t.get("duration"),
                    ),
                )
        return op_id

    def get_operation(self, op_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM operations WHERE op_id=?", (op_id,)).fetchone()
            if not row:
                return None
            return dict(row)

    def list_open_operations(self, owner_id: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            if owner_id is None:
                rows = conn.execute(
                    "SELECT * FROM operations WHERE status NOT IN (?, ?) ORDER BY created_at",
                    (ST_COMPLETED, ST_FAILED),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM operations WHERE owner_id=? AND status NOT IN (?, ?) ORDER BY created_at",
                    (int(owner_id), ST_COMPLETED, ST_FAILED),
                ).fetchall()
            return [dict(r) for r in rows]

    def set_operation_status(self, op_id: str, status: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE operations SET status=?, updated_at=? WHERE op_id=?",
                (status, time.time(), op_id),
            )

    def get_tracks(self, op_id: str) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM tracks WHERE op_id=? ORDER BY order_pos ASC", (op_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_track_staged(
        self,
        op_id: str,
        track_index: int,
        message_id: int,
        file_id: str,
        file_unique_id: str = "",
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE tracks SET source1_message_id=?, file_id=?, file_unique_id=?, status=? "
                "WHERE op_id=? AND track_index=?",
                (int(message_id), file_id, file_unique_id or "", ST_STAGED, op_id, int(track_index)),
            )

    def mark_track_failed(self, op_id: str, track_index: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE tracks SET status=? WHERE op_id=? AND track_index=?",
                (ST_FAILED, op_id, int(track_index)),
            )

    def all_tracks_staged(self, op_id: str) -> bool:
        tracks = self.get_tracks(op_id)
        if not tracks:
            return False
        op = self.get_operation(op_id)
        if not op or len(tracks) != int(op["expected_count"]):
            return False
        return all(
            t.get("status") == ST_STAGED and t.get("source1_message_id") and t.get("file_id")
            for t in tracks
        )

    def ensure_groups(self, op_id: str) -> List[Dict[str, Any]]:
        """Create group rows from staged tracks if not present."""
        existing = self.get_groups(op_id)
        if existing:
            return existing
        tracks = self.get_tracks(op_id)
        sizes = partition_album_sizes(len(tracks))
        groups = apply_partition(tracks, sizes)
        with self._conn() as conn:
            for gi, gtracks in enumerate(groups):
                idxs = [int(t["track_index"]) for t in gtracks]
                conn.execute(
                    "INSERT INTO groups(op_id, group_index, track_indexes_json, status) VALUES (?,?,?,?)",
                    (op_id, gi, json.dumps(idxs), ST_PENDING),
                )
        return self.get_groups(op_id)

    def get_groups(self, op_id: str) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM groups WHERE op_id=? ORDER BY group_index ASC", (op_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    def set_group_status(self, op_id: str, group_index: int, status: str, last_error: str = "") -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE groups SET status=?, last_error=? WHERE op_id=? AND group_index=?",
                (status, last_error or "", op_id, int(group_index)),
            )

    def groups_all_sent(self, op_id: str) -> bool:
        groups = self.get_groups(op_id)
        return bool(groups) and all(g.get("status") == ST_SENT for g in groups)

    def staged_message_ids(self, op_id: str) -> List[int]:
        return [
            int(t["source1_message_id"])
            for t in self.get_tracks(op_id)
            if t.get("source1_message_id")
        ]


def verify_partition_examples() -> List[str]:
    """Return list of failure messages; empty means all required examples pass."""
    expected = {
        2: [2], 3: [3], 4: [4], 5: [5], 6: [6], 7: [7], 8: [8], 9: [9], 10: [10],
        11: [4, 7], 12: [8, 4], 13: [9, 4], 14: [10, 4], 15: [10, 5],
        16: [10, 6], 17: [10, 7], 18: [10, 8], 19: [10, 9], 20: [10, 10],
        21: [10, 7, 4], 22: [10, 8, 4], 23: [10, 9, 4], 24: [10, 10, 4],
        25: [10, 10, 5], 26: [10, 10, 6], 27: [10, 10, 7], 28: [10, 10, 8],
        29: [10, 10, 9], 30: [10, 10, 10], 31: [10, 10, 7, 4],
    }
    failures = []
    for n, want in expected.items():
        got = partition_album_sizes(n)
        if got != want:
            failures.append(f"n={n}: got {got} want {want}")
        if sum(got) != n:
            failures.append(f"n={n}: sum mismatch {sum(got)}")
        for s in got:
            if s < 2 or s > 10:
                failures.append(f"n={n}: invalid size {s}")
    # also random larger checks
    for n in range(32, 80):
        got = partition_album_sizes(n)
        if sum(got) != n or any(s < 4 or s > 10 for s in got):
            failures.append(f"n={n}: invalid {got}")
    return failures
