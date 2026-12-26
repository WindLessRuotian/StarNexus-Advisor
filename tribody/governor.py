"""调度：记录每一体的状态和用量，决定这一步派给谁。"""

from __future__ import annotations

import threading
import time
from typing import Any

from .bodies import LABELS, Result, make
from .config import BODIES, Config
from .store import Store

COOL_QUOTA = 30 * 60
COOL_HANG = 10 * 60
WINDOW_5H = 5 * 3600


class Governor:
    def __init__(self, config: Config, store: Store):
        self.config = config
        self.store = store
        self._lock = threading.RLock()
        self._asked: dict[str, float] = {}
        saved = store.kv_get("bodies") or {}
        self._state: dict[str, dict[str, Any]] = {
            b: {"installed": None, "login": None, "cool_until": 0, "note": "", "quota": [], "quota_at": 0,
                **saved.get(b, {}), "busy": 0}
            for b in BODIES
        }

    def _save(self) -> None:
        self.store.kv_set("bodies", self._state)
        self.store.bump()

    def detect(self) -> None:
        """检查安装、登录和额度。只跑状态查询命令，不消耗模型额度。"""
        cfg = self.config.get()

        def probe(name: str) -> None:
            body = make(name, cfg)
            installed = body.command() is not None
            login = body.login_state() if installed else None
            quota = body.read_quota() if installed and login else []
            with self._lock:
                st = self._state[name]
                st["installed"], st["login"] = installed, login
                if quota:
                    st["quota"], st["quota_at"] = quota, time.time()
                self._save()

        threads = [threading.Thread(target=probe, args=(b,), daemon=True) for b in BODIES]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def refresh(self, name: str, older_than: float) -> None:
        """后台更新一家的剩余额度。GPT 只能在用过之后从会话记录里读，这里不处理。"""
        now = time.time()
        with self._lock:
            st = self._state[name]
            if name == "gpt" or st["login"] is not True or now - max(st["quota_at"], self._asked.get(name, 0)) < older_than:
                return
            self._asked[name] = now

        def go() -> None:
            quota = make(name, self.config.get()).read_quota()
            if quota:
                with self._lock:
                    self._state[name].update(quota=quota, quota_at=time.time())
                    self._save()

        threading.Thread(target=go, daemon=True).start()

    def facts(self, name: str) -> tuple[bool | None, bool | None]:
        """（装了没有，登录了没有）；None 表示还不知道。"""
        with self._lock:
            return self._state[name]["installed"], self._state[name]["login"]

    @staticmethod
    def _tightest(st: dict[str, Any]) -> float | None:
        now = time.time()
        live = [q["left_pct"] for q in st["quota"] if not (q.get("resets_at") and q["resets_at"] < now)]
        return min(live) if live else None

    def left(self, name: str) -> float | None:
        """最紧的一个窗口还剩百分之几；不知道就是 None。"""
        with self._lock:
            return self._tightest(self._state[name])

    def level(self, name: str) -> int:
        """0 正常，1 偏低，2 快到底。查不到额度时按正常算，靠用完后的冷却兜底。"""
        saver, left = self.config.get()["saver"], self.left(name)
        if not saver["on"] or left is None:
            return 0
        return 2 if left < saver["ask_pct"] else 1 if left < saver["low_pct"] else 0

    def blocked(self, name: str) -> tuple[str, str] | None:
        """返回 (状态, 原因)；可以派活时返回 None。"""
        cfg = self.config.get()["bodies"][name]
        with self._lock:
            st = dict(self._state[name])
        if not cfg["enabled"]:
            return "off", "已停用"
        if st["installed"] is False:
            return "missing", "未安装"
        if st["login"] is False:
            return "login", "未登录"
        if st["cool_until"] > time.time():
            return "cooling", st["note"] or "冷却中"
        left = self._tightest(st)
        if left is not None and left < cfg["reserve_pct"]:
            return "reserve", f"额度剩 {left:g}%，低于保留线 {cfg['reserve_pct']}%"
        if cfg["cap_5h"] and self.store.calls_since(name, time.time() - WINDOW_5H) >= cfg["cap_5h"]:
            return "cap", f"5 小时内已用满 {cfg['cap_5h']} 次"
        return None

    def begin(self, name: str) -> None:
        with self._lock:
            self._state[name]["busy"] += 1
        self.store.bump()

    def end(self, name: str, role: str, run_id: str, res: Result) -> None:
        now = time.time()
        self.store.add_call(name, role, run_id, res.status, res.seconds, res.tokens_in, res.tokens_out)
        quota = res.quota
        if name == "claude":
            self.refresh("claude", 45)  # 查一次要一秒，放到后台，不拖慢下一步
        elif res.ok and not quota:
            quota = make(name, self.config.get()).read_quota(res.session)
        with self._lock:
            st = self._state[name]
            st["busy"] = max(0, st["busy"] - 1)
            if quota:
                st["quota"], st["quota_at"] = quota, now
            if res.ok:
                st.update(installed=True, login=True, cool_until=0, note="")
            elif res.status == "quota":
                until = res.resets_at if res.resets_at and res.resets_at > now else now + COOL_QUOTA
                st.update(cool_until=until, note="额度用完")
            elif res.status == "auth":
                st["login"] = False
            elif res.status == "missing":
                st["installed"] = False
            elif res.status == "hang":
                st.update(cool_until=now + COOL_HANG, note="上次卡住没有响应")
            self._save()

    def wake(self, name: str) -> None:
        """用户手动解除冷却。"""
        with self._lock:
            self._state[name].update(cool_until=0, note="", quota=[], login=None, installed=None)
            self._save()

    def view(self) -> list[dict[str, Any]]:
        now = time.time()
        out = []
        for name in BODIES:
            why = self.blocked(name)
            with self._lock:
                st = dict(self._state[name])
            out.append({
                "id": name, "label": LABELS[name], "state": why[0] if why else "ready", "reason": why[1] if why else "",
                "verified": st["login"] is True, "level": self.level(name), "busy": st["busy"], "cool_until": st["cool_until"] if st["cool_until"] > now else 0,
                "quota": [q for q in st["quota"] if not (q.get("resets_at") and q["resets_at"] < now)],
                "quota_at": st["quota_at"], **self.store.usage(name, now - WINDOW_5H),
            })
        return out
