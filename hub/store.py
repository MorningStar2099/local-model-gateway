"""ModelHub SQLite 存储层：调用方（apps）、请求日志（requests）、事件日志（events）、按天汇总（daily_stats）。"""
from __future__ import annotations

import hashlib
import html
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hub.config import DATA_DIR

DB_PATH = DATA_DIR / "modelhub.db"


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def slugify_app_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        slug = "app-" + secrets.token_hex(2)
    return slug[:32]


def format_event_html(template: str, **kwargs: Any) -> str:
    """安全格式化事件文本：所有动态值先 HTML 转义，仅 bold_app 支持 <b> 加粗。"""
    safe_vals = {}
    for k, v in kwargs.items():
        if k == "bold_app":
            safe_vals[k] = f"<b>{html.escape(str(v))}</b>"
        else:
            safe_vals[k] = html.escape(str(v))
    return template.format(**safe_vals)


class Store:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS apps (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    key_prefix TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'gateway'
                );
                CREATE TABLE IF NOT EXISTS requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    app_id TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    path TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    duration_ms REAL NOT NULL,
                    req_bytes INTEGER NOT NULL DEFAULT 0,
                    resp_bytes INTEGER NOT NULL DEFAULT 0,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(ts);
                CREATE INDEX IF NOT EXISTS idx_requests_app_ts ON requests(app_id, ts);
                CREATE INDEX IF NOT EXISTS idx_requests_model_ts ON requests(model_id, ts);

                CREATE TABLE IF NOT EXISTS daily_stats (
                    day TEXT NOT NULL,
                    app_id TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    req_count INTEGER NOT NULL DEFAULT 0,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (day, app_id, model_id)
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    ts_iso TEXT NOT NULL,
                    level TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    text TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- Apps ----------
    def create_app(self, name: str) -> dict[str, Any]:
        base_id = slugify_app_id(name)
        with self._lock:
            app_id = base_id
            suffix = 2
            while self._conn.execute("SELECT 1 FROM apps WHERE id = ?", (app_id,)).fetchone():
                app_id = f"{base_id}-{suffix}"
                suffix += 1
            key_prefix = f"mh-{app_id}-"
            raw_key = key_prefix + secrets.token_urlsafe(18)[:24]
            key_hash = hash_api_key(raw_key)
            created_at = datetime.now().strftime("%Y-%m-%d")
            self._conn.execute(
                "INSERT INTO apps(id, name, key_hash, key_prefix, created_at, mode) VALUES (?, ?, ?, ?, ?, 'gateway')",
                (app_id, name, key_hash, key_prefix, created_at),
            )
            self._conn.commit()
        self.add_event("info", "app", format_event_html("新建调用方 {name}", name=name))
        return {"id": app_id, "name": name, "api_key": raw_key}

    def rotate_app_key(self, app_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT id, name, key_prefix FROM apps WHERE id = ?", (app_id,)).fetchone()
            if not row:
                return None
            raw_key = row["key_prefix"] + secrets.token_urlsafe(18)[:24]
            key_hash = hash_api_key(raw_key)
            self._conn.execute("UPDATE apps SET key_hash = ? WHERE id = ?", (key_hash, app_id))
            self._conn.commit()
            name = row["name"]
        self.add_event("info", "app", format_event_html("已轮换 {name} 的 API Key", name=name))
        return {"api_key": raw_key}

    def delete_app(self, app_id: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT name FROM apps WHERE id = ?", (app_id,)).fetchone()
            if not row:
                return False
            self._conn.execute("DELETE FROM apps WHERE id = ?", (app_id,))
            self._conn.commit()
            name = row["name"]
        self.add_event("info", "app", format_event_html("已删除调用方 {name}", name=name))
        return True

    def lookup_app_by_key(self, raw_key: str) -> dict[str, Any] | None:
        if not raw_key:
            return None
        kh = hash_api_key(raw_key)
        with self._lock:
            row = self._conn.execute(
                "SELECT id, name, key_prefix, created_at, mode FROM apps WHERE key_hash = ?",
                (kh,),
            ).fetchone()
            return dict(row) if row else None

    def list_apps(self) -> list[dict[str, Any]]:
        now = time.time()
        since_60s = now - 60.0
        since_24h = now - 86400.0
        today_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, key_prefix, created_at, mode FROM apps ORDER BY created_at DESC, id ASC"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                aid = r["id"]
                req_today = self._conn.execute(
                    "SELECT COUNT(*) FROM requests WHERE app_id = ? AND ts >= ?",
                    (aid, today_start),
                ).fetchone()[0]
                last_ts_row = self._conn.execute(
                    "SELECT MAX(ts) FROM requests WHERE app_id = ?",
                    (aid,),
                ).fetchone()
                last_ts = last_ts_row[0] if last_ts_row and last_ts_row[0] is not None else None
                last_seen_s = int(max(0, now - last_ts)) if last_ts is not None else 999999
                rpm = self._conn.execute(
                    "SELECT COUNT(*) FROM requests WHERE app_id = ? AND ts >= ?",
                    (aid, since_60s),
                ).fetchone()[0]
                model_rows = self._conn.execute(
                    "SELECT DISTINCT model_id FROM requests WHERE app_id = ? AND ts >= ?",
                    (aid, since_24h),
                ).fetchall()
                out.append(
                    {
                        "id": aid,
                        "name": r["name"],
                        "key_prefix": r["key_prefix"],
                        "created_at": r["created_at"],
                        "req_today": int(req_today),
                        "last_seen_s": last_seen_s,
                        "mode": r["mode"],
                        "models": [mr[0] for mr in model_rows],
                        "rpm": int(rpm),
                    }
                )
            return out

    # ---------- Requests & Metrics ----------
    def record_request(
        self,
        *,
        app_id: str,
        model_id: str,
        path: str,
        status_code: int,
        duration_ms: float,
        req_bytes: int = 0,
        resp_bytes: int = 0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        now = time.time()
        day = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO requests(ts, app_id, model_id, path, status_code, duration_ms, req_bytes, resp_bytes, prompt_tokens, completion_tokens)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    app_id,
                    model_id,
                    path,
                    status_code,
                    duration_ms,
                    req_bytes,
                    resp_bytes,
                    prompt_tokens,
                    completion_tokens,
                ),
            )
            self._conn.execute(
                """
                INSERT INTO daily_stats(day, app_id, model_id, req_count, prompt_tokens, completion_tokens)
                VALUES (?, ?, ?, 1, ?, ?)
                ON CONFLICT(day, app_id, model_id) DO UPDATE SET
                    req_count = req_count + 1,
                    prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                    completion_tokens = completion_tokens + excluded.completion_tokens
                """,
                (day, app_id, model_id, prompt_tokens, completion_tokens),
            )
            self._conn.commit()

    def get_model_callers(self) -> dict[str, dict[str, int]]:
        """返回 {model_id: {app_id: 最近60秒请求数}}，包含最近24小时调用过的调用方（空闲为0）。"""
        now = time.time()
        since_60s = now - 60.0
        since_24h = now - 86400.0
        result: dict[str, dict[str, int]] = {}
        with self._lock:
            rows_24h = self._conn.execute(
                "SELECT DISTINCT model_id, app_id FROM requests WHERE ts >= ?",
                (since_24h,),
            ).fetchall()
            for r in rows_24h:
                result.setdefault(r["model_id"], {})[r["app_id"]] = 0

            rows_60s = self._conn.execute(
                "SELECT model_id, app_id, COUNT(*) AS cnt FROM requests WHERE ts >= ? GROUP BY model_id, app_id",
                (since_60s,),
            ).fetchall()
            for r in rows_60s:
                result.setdefault(r["model_id"], {})[r["app_id"]] = int(r["cnt"])
        return result

    def get_overview_request_stats(self) -> tuple[int, int]:
        """返回 (active_apps_60s, req_last_min)。"""
        since_60s = time.time() - 60.0
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(DISTINCT app_id), COUNT(*) FROM requests WHERE ts >= ?",
                (since_60s,),
            ).fetchone()
            return int(row[0] or 0), int(row[1] or 0)

    def prune_old_details(self, retain_days: int = 90) -> int:
        """保留最近 90 天请求明细，daily_stats 永久保留。"""
        cutoff = (datetime.now() - timedelta(days=retain_days)).timestamp()
        with self._lock:
            cur = self._conn.execute("DELETE FROM requests WHERE ts < ?", (cutoff,))
            self._conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self._conn.commit()
            return cur.rowcount

    # ---------- Events ----------
    def add_event(self, level: str, kind: str, safe_html_text: str) -> None:
        now_dt = datetime.now(timezone.utc).astimezone()
        ts = now_dt.timestamp()
        ts_iso = now_dt.isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute(
                "INSERT INTO events(ts, ts_iso, level, kind, text) VALUES (?, ?, ?, ?, ?)",
                (ts, ts_iso, level, kind, safe_html_text),
            )
            self._conn.commit()

    def list_events(
        self,
        limit: int = 100,
        kind: str | None = None,
        level: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if level:
            clauses.append("level = ?")
            params.append(level)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT ts_iso, level, kind, text FROM events {where} ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 1000)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out = []
        for r in rows:
            ts_iso = r["ts_iso"]
            ts_hhmm = ts_iso[11:16] if len(ts_iso) >= 16 else ts_iso
            out.append(
                {
                    "ts": ts_hhmm,
                    "ts_iso": ts_iso,
                    "level": r["level"],
                    "kind": r["kind"],
                    "text": r["text"],
                }
            )
        return out
