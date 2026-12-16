"""Full backup / restore helpers for Music Tag Bot v10.0.0."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import sqlite3
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BACKUP_SCHEMA = 1
BACKUP_TYPE = "music_tag_bot_full"

# Relative paths under DATA_DIR that should be included when present.
INCLUDE_RELATIVE = [
    # User and bot settings
    "user_defaults.json",
    "user_defaults.json.bak",
    "admin_registry.json",
    "admin_registry.json.bak",
    "auto_forward_channels.json",
    "dynamic_af_channels.json",
    "auto_captions.json",
    "full_archive_counts.json",
    "artist_mappings.json",
    "poster_settings.json",
    "audio_scanner_settings.json",
    "repo_channels.json",
    "statistics.json",
    "statistics.json.bak",
    "hidden_m9.json",
    "admin_activity.log",
    "recent_errors.log",
    "unreleased_track_cover.jpg",
    # Persistent databases (correct live filenames)
    "audio_scanner.sqlite3",
    "audio_scanner.sqlite3-wal",
    "channel_repo.sqlite3",
    "channel_repo.sqlite3-wal",
    "album_media_group.sqlite3",
    "album_media_group.sqlite3-wal",
    # Persistent data directories
    "archive_roulette",
    "sessions",
    "self_scan",
]


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def collect_manifest(data_dir: Path) -> Dict[str, Any]:
    data_dir = Path(data_dir)
    files: List[Dict[str, Any]] = []
    for rel in INCLUDE_RELATIVE:
        p = data_dir / rel
        if p.is_file():
            files.append({
                "path": rel.replace("\\", "/"),
                "kind": "file",
                "size": p.stat().st_size,
                "sha256": _file_sha256(p),
            })
        elif p.is_dir():
            for root, _dirs, names in os.walk(p):
                for name in names:
                    fp = Path(root) / name
                    if not fp.is_file():
                        continue
                    rel_path = fp.relative_to(data_dir).as_posix()
                    files.append({
                        "path": rel_path,
                        "kind": "file",
                        "size": fp.stat().st_size,
                        "sha256": _file_sha256(fp),
                    })
    return {
        "backup_type": BACKUP_TYPE,
        "schema_version": BACKUP_SCHEMA,
        "created_at": time.time(),
        "created_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": files,
        "file_count": len(files),
    }


def _checkpoint_sqlite_databases(data_dir: Path) -> None:
    """Checkpoint WAL-backed databases before copying their main database files."""
    for name in ("audio_scanner.sqlite3", "channel_repo.sqlite3", "album_media_group.sqlite3"):
        path = Path(data_dir) / name
        if not path.is_file():
            continue
        conn = None
        try:
            conn = sqlite3.connect(str(path), timeout=10)
            conn.execute("PRAGMA wal_checkpoint(FULL)")
        except sqlite3.Error:
            # A non-WAL or temporarily busy database is still included as-is.
            pass
        finally:
            if conn is not None:
                conn.close()


def make_backup_bytes(data_dir: Path, extra_meta: Optional[Dict[str, Any]] = None) -> bytes:
    data_dir = Path(data_dir)
    _checkpoint_sqlite_databases(data_dir)
    manifest = collect_manifest(data_dir)
    if extra_meta:
        manifest["meta"] = extra_meta
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for entry in manifest["files"]:
            src = data_dir / entry["path"]
            if src.is_file():
                zf.write(src, arcname=f"data/{entry['path']}")
    return buf.getvalue()


def backup_filename(kind: str = "manual") -> str:
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    return f"mtb_backup_{kind}_{stamp}.zip"


def validate_backup_bytes(raw: bytes) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    try:
        bio = io.BytesIO(raw)
        with zipfile.ZipFile(bio, "r") as zf:
            names = set(zf.namelist())
            if "manifest.json" not in names:
                return False, "manifest.json missing", None
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            if not isinstance(manifest, dict):
                return False, "invalid manifest", None
            if manifest.get("backup_type") != BACKUP_TYPE:
                return False, "unsupported backup_type", None
            if int(manifest.get("schema_version") or 0) != BACKUP_SCHEMA:
                return False, "unsupported schema_version", None
            files = manifest.get("files") or []
            if not isinstance(files, list):
                return False, "invalid files list", None
            for entry in files:
                arc = f"data/{entry.get('path')}"
                if arc not in names:
                    return False, f"missing file in archive: {entry.get('path')}", None
                info = zf.getinfo(arc)
                if int(entry.get("size", -1)) != info.file_size:
                    return False, f"size mismatch: {entry.get('path')}", None
                # soft check hash
                data = zf.read(arc)
                h = hashlib.sha256(data).hexdigest()
                if entry.get("sha256") and entry["sha256"] != h:
                    return False, f"hash mismatch: {entry.get('path')}", None
            return True, "ok", manifest
    except Exception as exc:
        return False, f"invalid zip: {exc}", None


def restore_backup_bytes(raw: bytes, data_dir: Path, dry_run: bool = False) -> Dict[str, Any]:
    ok, reason, manifest = validate_backup_bytes(raw)
    if not ok or not manifest:
        raise ValueError(reason)
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    restored: List[str] = []
    if dry_run:
        return {"ok": True, "files": [e["path"] for e in manifest["files"]], "dry_run": True}
    bio = io.BytesIO(raw)
    with zipfile.ZipFile(bio, "r") as zf:
        for entry in manifest["files"]:
            arc = f"data/{entry['path']}"
            target = data_dir / entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(arc) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            restored.append(entry["path"])
    return {"ok": True, "files": restored, "count": len(restored), "manifest": manifest}
