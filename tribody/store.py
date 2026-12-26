"""SQLite 存储。运行中的任务同时留在内存里，界面靠全局版本号拉取增量。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: Path):
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._cv = threading.Condition(threading.RLock())
        self.rev = 1
        with self._cv:
            self._db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, created REAL, data TEXT);
                CREATE TABLE IF NOT EXISTS calls(at REAL, body TEXT, role TEXT, run_id TEXT, status TEXT,
                                                 seconds REAL, tokens_in INTEGER, tokens_out INTEGER);
                CREATE INDEX IF NOT EXISTS calls_at ON calls(body, at);
                CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
            """)
            self._db.commit()

    def close(self) -> None:
        with self._cv:
            self._db.close()

    def bump(self) -> int:
        with self._cv:
            self.rev += 1
            self._cv.notify_all()
            return self.rev

    def wait(self, since: int, timeout: float) -> int:
        with self._cv:
            self._cv.wait_for(lambda: self.rev != since, timeout)
            return self.rev

    def load_runs(self) -> list[dict[str, Any]]:
        with self._cv:
            rows = self._db.execute("SELECT data FROM runs ORDER BY created").fetchall()
        return [json.loads(r[0]) for r in rows]

    def save_run(self, run: dict[str, Any]) -> None:
        body = json.dumps(run, ensure_ascii=False)
        with self._cv:
            self._db.execute("INSERT INTO runs VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                             (run["id"], run["created"], body))
            self._db.commit()

    def delete_run(self, run_id: str) -> None:
        with self._cv:
            self._db.execute("DELETE FROM runs WHERE id=?", (run_id,))
            self._db.commit()

    def add_call(self, body: str, role: str, run_id: str, status: str, seconds: float, tin: int, tout: int) -> None:
        with self._cv:
            self._db.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)",
                             (time.time(), body, role, run_id, status, seconds, tin, tout))
            self._db.commit()

    def calls_since(self, body: str, since: float) -> int:
        with self._cv:
            return self._db.execute("SELECT COUNT(*) FROM calls WHERE body=? AND at>=? AND status NOT IN ('missing','auth')",
                                    (body, since)).fetchone()[0]

    def usage(self, body: str, since: float) -> dict[str, int]:
        with self._cv:
            row = self._db.execute("SELECT COUNT(*), COALESCE(SUM(tokens_in),0), COALESCE(SUM(tokens_out),0) "
                                   "FROM calls WHERE body=? AND at>=? AND status NOT IN ('missing','auth')", (body, since)).fetchone()
        return {"calls_5h": row[0], "tokens_in_5h": row[1], "tokens_out_5h": row[2]}

    def recent_calls(self, limit: int) -> list[dict[str, Any]]:
        with self._cv:
            rows = self._db.execute("SELECT at, body, role, run_id, status, seconds, tokens_in + tokens_out FROM calls ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(zip(("at", "body", "role", "run", "status", "seconds", "tokens"), r)) for r in rows]

    def daily(self, since: float) -> list[dict[str, Any]]:
        with self._cv:
            rows = self._db.execute(
                "SELECT date(at,'unixepoch','localtime'), body, COUNT(*), SUM(tokens_in), SUM(tokens_out) FROM calls "
                "WHERE at>=? AND status NOT IN ('missing','auth') GROUP BY 1,2 ORDER BY 1", (since,)).fetchall()
        return [{"day": r[0], "body": r[1], "calls": r[2], "tokens_in": r[3], "tokens_out": r[4]} for r in rows]

    def kv_get(self, key: str) -> Any:
        with self._cv:
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def kv_set(self, key: str, value: Any) -> None:
        with self._cv:
            self._db.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (key, json.dumps(value, ensure_ascii=False)))
            self._db.commit()
