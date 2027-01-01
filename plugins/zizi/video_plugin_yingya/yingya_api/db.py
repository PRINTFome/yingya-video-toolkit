# -*- coding: utf-8 -*-
"""实时环形日志（自动密钥脱敏）与 SQLite 任务日志持久化。"""

from __future__ import annotations

import collections
import json
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import PLUGIN_DIR

TASK_LOG_DB_PATH = PLUGIN_DIR / "video_task_logs.db"

_LOG_BUFFER: collections.deque[dict[str, Any]] = collections.deque(maxlen=2000)
_LOG_INDEX = 0
_LOG_LOCK = threading.Lock()
_DB_LOCK = threading.RLock()

_SECRET_RE = re.compile(r"(Bearer\s+sk-|sk-|nap_)[A-Za-z0-9_\-]{8,}", re.I)


def redact_secrets(text: str) -> str:
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}***", str(text or ""))


def log(message: Any, level: str = "INFO") -> None:
    global _LOG_INDEX
    lvl = str(level or "INFO").upper()
    if lvl == "WARN":
        lvl = "WARNING"
    safe_msg = redact_secrets(str(message))
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[YingYaVideo][{lvl}] {safe_msg}")
    with _LOG_LOCK:
        _LOG_INDEX += 1
        _LOG_BUFFER.append(
            {
                "index": _LOG_INDEX,
                "time": ts,
                "level": lvl,
                "msg": safe_msg,
            }
        )


def get_buffered_logs(since_index: int = 0) -> list[dict[str, Any]]:
    try:
        cursor = int(since_index or 0)
    except Exception:
        cursor = 0
    with _LOG_LOCK:
        return [entry for entry in list(_LOG_BUFFER) if int(entry.get("index", 0)) > cursor]


def clear_buffered_logs() -> None:
    with _LOG_LOCK:
        _LOG_BUFFER.clear()


def _resolve_db_path(db_path: Path | str | None = None) -> Path:
    return Path(db_path) if db_path is not None else Path(TASK_LOG_DB_PATH)


def init_task_log_db(db_path: Path | str | None = None) -> None:
    path = _resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _DB_LOCK:
        conn = sqlite3.connect(str(path))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS video_task_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT DEFAULT '',
                    api_task_id TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'running',
                    model_name TEXT DEFAULT '',
                    model_display TEXT DEFAULT '',
                    resolution TEXT DEFAULT '',
                    aspect_ratio TEXT DEFAULT '',
                    duration TEXT DEFAULT '',
                    generation_mode TEXT DEFAULT '',
                    prompt TEXT DEFAULT '',
                    video_url TEXT DEFAULT '',
                    local_path TEXT DEFAULT '',
                    output_dir TEXT DEFAULT '',
                    base_url TEXT DEFAULT '',
                    error TEXT DEFAULT '',
                    metadata TEXT DEFAULT '{}'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_yy_video_logs_task_id ON video_task_logs(api_task_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_yy_video_logs_status ON video_task_logs(status)"
            )
            conn.commit()
        finally:
            conn.close()


def insert_task_log(entry: dict[str, Any], db_path: Path | str | None = None) -> int:
    path = _resolve_db_path(db_path)
    init_task_log_db(path)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    meta = entry.get("metadata", {})
    if not isinstance(meta, str):
        meta = json.dumps(meta or {}, ensure_ascii=False)
    data = {
        "created_at": str(entry.get("created_at") or now),
        "updated_at": now,
        "completed_at": str(entry.get("completed_at") or ""),
        "api_task_id": str(entry.get("api_task_id") or ""),
        "status": str(entry.get("status") or "running"),
        "model_name": str(entry.get("model_name") or ""),
        "model_display": str(entry.get("model_display") or entry.get("model_name") or ""),
        "resolution": str(entry.get("resolution") or ""),
        "aspect_ratio": str(entry.get("aspect_ratio") or ""),
        "duration": str(entry.get("duration") or ""),
        "generation_mode": str(entry.get("generation_mode") or ""),
        "prompt": str(entry.get("prompt") or ""),
        "video_url": str(entry.get("video_url") or ""),
        "local_path": str(entry.get("local_path") or ""),
        "output_dir": str(entry.get("output_dir") or ""),
        "base_url": str(entry.get("base_url") or ""),
        "error": redact_secrets(str(entry.get("error") or "")),
        "metadata": meta,
    }
    with _DB_LOCK:
        conn = sqlite3.connect(str(path))
        try:
            cur = conn.execute(
                """
                INSERT INTO video_task_logs (
                    created_at, updated_at, completed_at, api_task_id, status,
                    model_name, model_display, resolution, aspect_ratio, duration,
                    generation_mode, prompt, video_url, local_path, output_dir,
                    base_url, error, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["created_at"],
                    data["updated_at"],
                    data["completed_at"],
                    data["api_task_id"],
                    data["status"],
                    data["model_name"],
                    data["model_display"],
                    data["resolution"],
                    data["aspect_ratio"],
                    data["duration"],
                    data["generation_mode"],
                    data["prompt"],
                    data["video_url"],
                    data["local_path"],
                    data["output_dir"],
                    data["base_url"],
                    data["error"],
                    data["metadata"],
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


_UPDATABLE_COLS = {
    "updated_at",
    "completed_at",
    "api_task_id",
    "status",
    "model_name",
    "model_display",
    "resolution",
    "aspect_ratio",
    "duration",
    "generation_mode",
    "prompt",
    "video_url",
    "local_path",
    "output_dir",
    "base_url",
    "error",
    "metadata",
}


def update_task_log(
    log_id: int, updates: dict[str, Any], db_path: Path | str | None = None
) -> None:
    if not log_id or not updates:
        return
    path = _resolve_db_path(db_path)
    init_task_log_db(path)
    payload = dict(updates)
    payload["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if "error" in payload and payload["error"] is not None:
        payload["error"] = redact_secrets(str(payload["error"]))
    if "metadata" in payload and not isinstance(payload["metadata"], str):
        payload["metadata"] = json.dumps(payload["metadata"] or {}, ensure_ascii=False)

    sets: list[str] = []
    values: list[Any] = []
    for key, val in payload.items():
        if key in _UPDATABLE_COLS:
            sets.append(f"{key} = ?")
            values.append(val)
    if not sets:
        return
    values.append(int(log_id))
    with _DB_LOCK:
        conn = sqlite3.connect(str(path))
        try:
            conn.execute(f"UPDATE video_task_logs SET {', '.join(sets)} WHERE id = ?", values)
            conn.commit()
        finally:
            conn.close()


def fetch_task_logs(
    limit: int = 200, status: str | None = None, db_path: Path | str | None = None
) -> list[dict[str, Any]]:
    path = _resolve_db_path(db_path)
    init_task_log_db(path)
    safe_limit = max(1, min(int(limit or 200), 500))
    status_filter = str(status or "").strip()
    with _DB_LOCK:
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        try:
            if status_filter:
                rows = conn.execute(
                    "SELECT * FROM video_task_logs WHERE status = ? ORDER BY id DESC LIMIT ?",
                    (status_filter, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM video_task_logs ORDER BY id DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()


def get_task_logs_by_ids(
    ids: list[int], db_path: Path | str | None = None
) -> list[dict[str, Any]]:
    clean_ids = [int(i) for i in (ids or []) if str(i).strip().isdigit()]
    if not clean_ids:
        return []
    path = _resolve_db_path(db_path)
    init_task_log_db(path)
    placeholders = ",".join("?" for _ in clean_ids)
    with _DB_LOCK:
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                f"SELECT * FROM video_task_logs WHERE id IN ({placeholders}) ORDER BY id DESC",
                clean_ids,
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()
