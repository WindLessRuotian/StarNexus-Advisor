"""对话引擎：一个对话有多轮，每一轮是直答、三方会审或协作开发。"""

from __future__ import annotations

import json
import os
import queue
import random
import re
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import gitops, intent, models, preview, prompts
from .bodies import IMAGES, LABELS, Body, Result, make
from .config import FROZEN, Config, data_dir, validate
from .governor import Governor
from .documents import Library, keep
from .process import run_stream
from .router import DeepSeek, clean
from .skills import Skills
from .store import Store
from .viewer import Viewer

MODES = ("auto", "solo", "council", "build")
LIVE = ("running", "waiting_plan", "waiting_quota")
SMALL = ("answer", "scout", "synth", "route")  # 小活：额度偏低时可以用省的型号
SERIOUS = ("blocker", "major")
TAIL = 6000
ERRORS = {"quota": "额度用完", "auth": "需要登录", "missing": "未安装", "hang": "卡住", "timeout": "超时", "error": "出错"}
VERDICTS = {
    "pass": "其他厂商的模型审查过，没有未解决的严重问题", "same_vendor": "审查者和主笔来自同一家，独立性有限",
    "unreviewed": "没有人审查过", "open_issues": "最后审查仍有意见，等用户决定", "empty": "没有改动任何文件",
    "unfinished": "中途停下，改动没有审查完",
}
OUTCOMES = {"applied": "已应用到项目", "branched": "已存为分支", "discarded": "已丢弃"}


class Cancelled(Exception):
    pass


class Stop(Exception):
    """可以直接给用户看的失败原因。"""


class Engine:
    def __init__(self, config: Config, store: Store, governor: Governor, data: Path | None = None):
        self.config, self.store, self.gov = config, store, governor
        self.data = data or data_dir()
        self.skills = Skills(self.data / "skills")
        self.deepseek = DeepSeek(self.data)
        self.viewer = Viewer(self.data / "cache")
        self.docs = Library(self.data / "library", store, self.viewer.office_pdf)
        # 自动新建的项目放在显眼的地方，别埋在 data 里。
        self.works = Path.home() / "Documents" / "星枢作品" if FROZEN else self.data.parent / "作品" if self.data.name == "data" else self.data / "作品"
        self._lock = threading.RLock()
        self._runs: dict[str, dict[str, Any]] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._decide: dict[str, queue.Queue] = {}
        self._saved_at: dict[str, float] = {}
        # 给网页截图的函数，由服务端接上：(对话编号, 改动的文件, 存放文件夹, 取消信号) → (截图, 说明)
        self.shoot = None
        for run in store.load_runs():
            if "turns" not in run:
                continue  # 0.1 版的记录没有对话结构，留在库里不显示
            if run["status"] in LIVE:
                turn = run["turns"][-1]
                turn.update(status="interrupted", error="星枢在这一轮进行中被关闭了", ended=time.time())
                self._close_steps(turn, "cancelled")
                self._settle(run)
                store.save_run(run)
            self._runs[run["id"]] = run

    # —— 读取 ——
    def summaries(self) -> list[dict[str, Any]]:
        keys = ("id", "title", "status", "created", "updated", "workspace", "rev", "pinned", "parent")
        with self._lock:
            return [{k: r.get(k) for k in keys} for r in sorted(self._runs.values(), key=lambda r: -r["updated"])]

    def _run(self, run_id: str) -> dict[str, Any]:
        run = self._runs.get(run_id)
        if not run:
            raise Stop("找不到这个对话")
        return run

    def get(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._run(run_id)))

    def search(self, text: str) -> list[dict[str, Any]]:
        needle, out = text.strip().lower(), []
        if not needle:
            return out
        with self._lock:
            for run in sorted(self._runs.values(), key=lambda r: -r["updated"]):
                for where in [run["title"], *(t[k] for t in run["turns"] for k in ("text", "result"))]:
                    at = where.lower().find(needle)
                    if at >= 0:
                        out.append({"id": run["id"], "title": run["title"], "workspace": run["workspace"],
                                    "snippet": ("…" if at > 30 else "") + where[max(0, at - 30):at + 90].replace("\n", " ")})
                        break
        return out[:50]

    def live(self) -> list[dict[str, Any]]:
        """此刻谁在做什么。"""
        with self._lock:
            return [{"run": run["id"], "title": run["title"], "body": s["body"] or ("deepseek" if s["role"] == "route" else ""), "step": s["title"], "started": s["started"]}
                    for run in self._runs.values() if run["status"] == "running" for s in run["turns"][-1]["steps"] if s["status"] == "running"]

    def _all_turns(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """每一轮只算一次：派生的对话会带着原来的轮次，以最早的那个对话为准。"""
        seen: set[str] = set()
        out = []
        for run in sorted(self._runs.values(), key=lambda r: r["created"]):
            for turn in run["turns"]:
                if turn["id"] not in seen:
                    seen.add(turn["id"])
                    out.append((run, turn))
        return out

    def outputs(self) -> list[dict[str, Any]]:
        """所有对话产出的东西：代码改动、会审结论，以及发过的附件。"""
        out = []
        with self._lock:
            for run, turn in self._all_turns():
                item = {"run": run["id"], "turn": turn["id"], "title": turn["text"][:80], "at": turn["at"], "workspace": run["workspace"]}
                if turn["changed"]:
                    out.append({**item, "kind": "change", "files": turn["changed"], "outcome": turn["outcome"]})
                if turn["mode"] == "council" and turn["status"] == "done":
                    out.append({**item, "kind": "council"})
                out += [{**item, "kind": "file", "name": f["name"]} for f in turn["files"]]
        return sorted(out, key=lambda x: -x["at"])

    def ratings(self) -> dict[str, dict[str, int]]:
        out = {b: {"good": 0, "ok": 0, "bad": 0} for b in LABELS}
        with self._lock:
            for _, turn in self._all_turns():
                if turn["rating"] in ("good", "ok", "bad") and turn["lead"]:
                    out[turn["lead"]][turn["rating"]] += 1
        return out

    def export(self, run_id: str) -> str:
        run = self.get(run_id)
        parts = [f"# {run['title']}", f"项目：{run['workspace'] or '无'}"]
        for turn in run["turns"]:
            parts.append(f"## 你\n\n{turn['text']}")
            for step in turn["steps"]:
                if step["role"] == "route":
                    continue
                who = f"（{LABELS[step['body']]}）" if step["body"] else ""
                body = step["text"] or (json.dumps(step["data"], ensure_ascii=False, indent=2) if step["data"] else "")
                if body:
                    parts.append(f"### {step['title']}{who}\n\n{body}")
            if turn["outcome"]:
                parts.append(f"改动：{OUTCOMES[turn['outcome']]}")
        return "\n\n".join(parts) + "\n"

    def diff(self, run_id: str, turn_id: str = "") -> str:
        run = self.get(run_id)
        turn = next((t for t in run["turns"] if t["id"] == turn_id), None) if turn_id else None
        if run["tree"] and (turn is None or not turn["patch"]):
            return gitops.diff_text(Path(run["tree"]), run["base"])
        name = turn["patch"] if turn else next((t["patch"] for t in reversed(run["turns"]) if t["patch"]), None)
        patch = self.data / "patches" / name if name else None
        return patch.read_text(encoding="utf-8", errors="replace") if patch and patch.exists() else ""

    # —— 写入 ——
    def _touch(self, run: dict[str, Any], force: bool = True) -> None:
        """改动后调用。日志类更新最多每 0.7 秒落盘一次。"""
        with self._lock:
            now = time.time()
            if not force and now - self._saved_at.get(run["id"], 0) < 0.7:
                return
            self._saved_at[run["id"]] = now
            run["rev"] = self.store.bump()
            if run["id"] in self._runs:
                self.store.save_run(run)
        self.store.bump()

    def _step(self, run: dict[str, Any], role: str, title: str) -> dict[str, Any]:
        step = {"id": uuid.uuid4().hex[:8], "role": role, "title": title, "body": "", "status": "running",
                "started": time.time(), "ended": None, "text": "", "data": None, "log": [], "notes": []}
        with self._lock:
            run["turns"][-1]["steps"].append(step)
        self._touch(run)
        return step

    def _end(self, run: dict[str, Any], step: dict[str, Any], status: str, text: str = "", data: Any = None) -> None:
        with self._lock:
            step.update(status=status, ended=time.time(), text=text or step["text"], data=data)
            step["log"] = [[k, t[:300]] for k, t in step["log"] if k == "tool"]
        self._touch(run)

    @staticmethod
    def _close_steps(turn: dict[str, Any], status: str) -> None:
        for step in turn["steps"]:
            if step["status"] == "running":
                step.update(status=status, ended=time.time())

    def _settle(self, run: dict[str, Any]) -> None:
        """一轮结束后决定对话停在哪：有待定的改动就等用户拍板，否则清掉空副本。"""
        if run["tree"] and Path(run["tree"]).is_dir() and run["changed"]:
            run["status"] = "ready"
            return
        run["status"] = "idle"
        if run["tree"]:
            self._cleanup(run)

    # —— 用户操作 ——
    def _message(self, mode: str, text: str, workspace: str, options: dict | None, files: list | None) -> dict[str, Any]:
        """校验一条消息。任何问题都在这里报给用户，不留到后台线程。"""
        text, options = text.strip(), options or {}
        if mode not in MODES:
            raise Stop("未知的模式")
        if not text:
            raise Stop("先写点什么")
        if mode == "build":
            if not workspace:
                raise Stop("协作开发需要先选项目文件夹")
            if not gitops.repo_root(Path(workspace)):
                raise Stop("这个文件夹还不是 git 仓库，星枢需要 git 来隔离和还原改动")
        flow = self.config.get()["workflow"]
        chosen = options.get("body") in LABELS  # 用户点名要谁
        clean = {"body": options["body"] if chosen else self.config.get()["roles"]["answer"][0], "chosen": chosen, "model": str(options.get("model") or ""), "effort": str(options.get("effort") or ""),
                 "approve_plan": bool(options.get("approve_plan", flow["approve_plan"])),
                 "use_scout": bool(options.get("use_scout", flow["use_scout"])),
                 "dual_plan": bool(options.get("dual_plan", flow["dual_plan"])),
                 "check": str(options.get("check") or "").strip(), "setup": str(options.get("setup") or "").strip()}
        self._config(clean)
        roots = [(self.data / d).resolve() for d in ("uploads", "library")]
        kept = []
        for f in files or []:
            path = Path(str(f.get("path") if isinstance(f, dict) else f)).resolve()
            if not any(path.is_relative_to(r) for r in roots) or not path.is_file():
                raise Stop("附件不见了，请重新添加")
            side = next((s for s in (path.with_name(path.name + ".text.md"), path.with_name(path.name + ".text.pdf")) if s.is_file()), path)
            kept.append({"name": path.name, "path": str(path), "image": path.suffix.lower() in IMAGES, "text": str(side) if side != path else ""})
        return {"id": uuid.uuid4().hex[:8], "mode": mode, "text": text, "prompt": self.skills.expand(text), "options": clean, "files": kept}

    def _config(self, options: dict[str, Any]) -> dict[str, Any]:
        cfg = self.config.get()
        if options["model"] or options["effort"]:
            models.override(cfg, options["body"], options["model"], options["effort"])
            validate(cfg)
        return cfg

    @staticmethod
    def check_workspace(workspace: str) -> str:
        if not workspace:
            return ""
        path = Path(workspace)
        if not path.is_absolute() or not path.is_dir():
            raise Stop("项目文件夹不存在")
        return str(path)

    def create(self, mode: str, text: str, workspace: str = "", options: dict | None = None, files: list | None = None) -> dict[str, Any]:
        workspace = self.check_workspace(workspace)
        msg = self._message(mode, text, workspace, options, files)
        now = time.time()
        run = {"id": time.strftime("%m%d-") + uuid.uuid4().hex[:6], "title": msg["text"].splitlines()[0][:40], "workspace": workspace,
               "status": "idle", "created": now, "updated": now, "rev": 0, "pinned": False, "parent": None, "turns": [], "queue": [],
               "sessions": {}, "plan": None, "changed": [], "builder": None, "base": None, "root": None, "tree": None}
        with self._lock:
            self._runs[run["id"]] = run
            self._begin(run, msg)
        return self.get(run["id"])

    def send(self, run_id: str, mode: str, text: str, options: dict | None = None, files: list | None = None) -> None:
        with self._lock:
            run = self._run(run_id)
            msg = self._message(mode, text, run["workspace"], options, files)
            if run["status"] == "waiting_plan":
                self._answer_plan(run, "revise", prompts.with_files(msg["prompt"], msg["files"]), msg["text"])
            elif run["status"] in LIVE:
                run["queue"].append(msg)
                self._touch(run)
            else:
                self._begin(run, msg)

    def unqueue(self, run_id: str, msg_id: str) -> None:
        with self._lock:
            run = self._run(run_id)
            run["queue"] = [m for m in run["queue"] if m["id"] != msg_id]
        self._touch(run)

    def flush(self, run_id: str) -> None:
        with self._lock:
            run = self._run(run_id)
            if run["status"] not in LIVE and run["queue"]:
                self._begin(run, run["queue"].pop(0))

    def _begin(self, run: dict[str, Any], msg: dict[str, Any]) -> None:
        """开始一轮。调用者持有锁。"""
        now = time.time()
        turn = {**msg, "asked": msg["mode"], "open": "", "need": "", "created": "", "at": now, "ended": None, "status": "running", "steps": [], "result": "", "error": "", "verdict": None,
                "changed": [], "open": [], "outcome": None, "branch": None, "patch": None, "sources": {}, "rating": None, "lead": None, "notes": [],
                "quota_from": {b: self.gov.left(b) for b in LABELS}, "asked_for": [], "light": False}
        run["turns"].append(turn)
        run.update(status="running", updated=now)
        self._cancel[run["id"]] = threading.Event()
        self._decide[run["id"]] = queue.Queue()
        if run["workspace"]:
            saved = {"at": now}
            if msg["mode"] == "build":
                saved.update(check=msg["options"]["check"], setup=msg["options"]["setup"])
            self.config.update({"projects": {run["workspace"]: saved}})
        self._touch(run)
        work = {"auto": self._auto, "build": self._build, "council": self._council, "solo": self._solo}[msg["mode"]]
        page = intent.page(msg["text"])
        if page:  # 整句话就是打开网页，哪种模式都直接打开
            work = lambda r, t: self._open(t, page)
        threading.Thread(target=self._guard, args=(run, turn, work), daemon=True).start()

    def _guard(self, run: dict[str, Any], turn: dict[str, Any], work) -> None:
        status, error = "done", ""
        try:
            work(run, turn)
        except Cancelled:
            status = "cancelled"
        except (Stop, gitops.GitError) as exc:
            status, error = "failed", str(exc)
        except Exception as exc:  # 线程边界：不接住的话对话会永远显示“进行中”
            traceback.print_exc()
            status, error = "failed", f"内部错误：{type(exc).__name__}: {exc}"
        with self._lock:
            self._close_steps(turn, "cancelled" if status == "cancelled" else "failed")
            turn.update(status=status, error=error, ended=time.time())
            if status != "done" and turn["mode"] == "build" and run["changed"]:
                turn["verdict"], turn["changed"] = "unfinished", run["changed"]
            self._settle(run)
            run["updated"] = time.time()
            # 停止或失败后不自动发送排队的消息，留给用户决定。
            if status == "done" and run["queue"]:
                self._begin(run, run["queue"].pop(0))
        self._touch(run)

    def cancel(self, run_id: str) -> None:
        with self._lock:
            run = self._run(run_id)
            if run["status"] not in LIVE:
                raise Stop("现在没有在进行的任务")
            self._cancel[run_id].set()
            self._decide[run_id].put(("cancel", ""))

    def _answer_plan(self, run: dict[str, Any], action: str, note: str, shown: str = "") -> None:
        # 立即改状态，防止连点两次把同一个决定提交两遍。
        run["status"] = run["turns"][-1]["status"] = "running"
        if shown or note:
            run["turns"][-1]["steps"].append({"id": uuid.uuid4().hex[:8], "role": "user", "title": "", "body": "", "status": "done",
                                              "started": time.time(), "ended": time.time(), "text": shown or note, "data": None, "log": [], "notes": []})
        self._decide[run["id"]].put((action, note))
        self._touch(run)

    def decide_plan(self, run_id: str, approve: bool, note: str = "") -> None:
        with self._lock:
            run = self._run(run_id)
            if run["status"] != "waiting_plan":
                raise Stop("现在没有等你确认的计划")
            if not approve and not note.strip():
                raise Stop("写一下希望计划怎么改")
            self._answer_plan(run, "approve" if approve else "revise", note.strip())

    def go_on(self, run_id: str) -> None:
        """额度提醒后，用户选择继续。"""
        with self._lock:
            run = self._run(run_id)
            if run["status"] != "waiting_quota":
                raise Stop("现在没有等你决定的额度提醒")
            run["status"] = run["turns"][-1]["status"] = "running"
            self._decide[run_id].put(("go", ""))
        self._touch(run)

    # —— 省额 ——
    def _spread(self, chain: list[str], keep: int = 0) -> list[str]:
        """额度多的排前面，同一档保持原来的顺序；前 keep 个是用户点名的，不动。"""
        return chain[:keep] + sorted(chain[keep:], key=self.gov.level)

    def _cheap(self, turn: dict[str, Any], role: str, name: str, strong: bool) -> bool:
        """这一步要不要用省的型号：额度偏低时的小活，或者整个任务就很简单。"""
        if strong or (turn["options"]["chosen"] and name == turn["options"]["body"]):
            return False  # 用户点名的那家，用户选什么就是什么
        light = turn["light"] and role in ("answer", "scout", "plan", "build")  # 审查始终用强的
        return light or (role in SMALL and self.gov.level(name) > 0)

    def _saving(self, run: dict[str, Any], done: list[str]) -> None:
        """少做了什么要让用户看得见。"""
        if done:
            self._end(run, self._step(run, "saver", "省额"), "done", "\n".join(f"- {x}" for x in done))

    def _gate(self, run: dict[str, Any], turn: dict[str, Any], chain: list[str]) -> None:
        """要花大额度之前：接手的人快到底了，或者这个任务已经用掉太多，就停下来问。每种原因每家只问一次。"""
        saver = self.config.get()["saver"]
        who = next((b for b in chain if not self.gov.blocked(b)), None)
        if not saver["on"]:
            return
        why, keys = [], []
        if who and self.gov.level(who) == 2:
            keys.append(f"low:{who}")
            why.append(f"接下来由 {LABELS[who]} 来做，它的额度只剩 {self.gov.left(who):g}%。")
        for b in LABELS:
            start, now = turn["quota_from"].get(b), self.gov.left(b)
            if start is not None and now is not None and saver["task_pct"] and start - now >= saver["task_pct"]:
                keys.append(f"task:{b}")
                why.append(f"这个任务已经用掉 {LABELS[b]} {start - now:g}% 的额度，还剩 {now:g}%。")
        fresh = [w for w, k in zip(why, keys) if k not in turn["asked_for"]]
        if not fresh:
            return
        with self._lock:
            turn["asked_for"] += keys
            turn["ask"] = "\n".join(fresh)
            run["status"] = turn["status"] = "waiting_quota"
        self._touch(run)
        self._decide[run["id"]].get()
        if self._cancel[run["id"]].is_set():
            raise Cancelled

    def _pending(self, run_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        run = self._run(run_id)
        if run["status"] != "ready":
            raise Stop("现在没有等你处理的改动")
        return run, next(t for t in reversed(run["turns"]) if t["changed"])

    def _resolve(self, run: dict[str, Any], turn: dict[str, Any], outcome: str, patch: bytes) -> None:
        folder = self.data / "patches"
        folder.mkdir(parents=True, exist_ok=True)
        turn["patch"], turn["outcome"] = f"{run['id']}-{turn['id']}.patch", outcome
        (folder / turn["patch"]).write_bytes(patch)
        run.update(status="idle", changed=[], plan=None, builder=None, updated=time.time())
        self._cleanup(run)
        self._touch(run)

    def apply(self, run_id: str) -> None:
        with self._lock:
            run, turn = self._pending(run_id)
            patch = gitops.diff_bytes(Path(run["tree"]), run["base"])
            try:
                gitops.apply_patch(Path(run["root"]), patch)
            except gitops.GitError as exc:
                raise Stop("原项目在这期间改过同样的位置，没法直接应用，原文件没有变动。"
                           f"可以改用“存为分支”再手动合并。\n{exc}") from exc
            self._resolve(run, turn, "applied", patch)

    def branch(self, run_id: str) -> str:
        with self._lock:
            run, turn = self._pending(run_id)
            tree = Path(run["tree"])
            turn["branch"] = f"tribody/{run['id']}-{turn['id']}"
            gitops.make_branch(Path(run["root"]), turn["branch"], gitops.head(tree))
            self._resolve(run, turn, "branched", gitops.diff_bytes(tree, run["base"]))
            return turn["branch"]

    def discard(self, run_id: str) -> None:
        with self._lock:
            run, turn = self._pending(run_id)
            self._resolve(run, turn, "discarded", gitops.diff_bytes(Path(run["tree"]), run["base"]))

    def update(self, run_id: str, title: Any = None, pinned: Any = None, workspace: Any = None) -> None:
        with self._lock:
            run = self._run(run_id)
            if title is not None:
                if not str(title).strip():
                    raise Stop("名字不能为空")
                run["title"] = str(title).strip()[:80]
            if pinned is not None:
                run["pinned"] = bool(pinned)
            if workspace is not None:
                if run["workspace"] or run["status"] in LIVE:
                    raise Stop("这个对话已经绑定了项目，换项目请新建对话")
                run["workspace"] = self.check_workspace(str(workspace))
        self._touch(run)

    def rate(self, run_id: str, turn_id: str, rating: str) -> None:
        if rating not in ("good", "ok", "bad", "skip"):
            raise Stop("未知的评价")
        with self._lock:
            run = self._run(run_id)
            for turn in run["turns"]:
                if turn["id"] == turn_id:
                    turn["rating"] = rating
        self._touch(run)

    def fork(self, run_id: str) -> dict[str, Any]:
        """从当前内容另开一个对话。没处理的改动留在原对话。"""
        with self._lock:
            run = self.get(run_id)
            if run["status"] in LIVE:
                raise Stop("等这一轮结束再派生")
            now = time.time()
            run.update(id=time.strftime("%m%d-") + uuid.uuid4().hex[:6], title=run["title"][:74] + "（派生）", parent=run_id, pinned=False,
                       created=now, updated=now, status="idle", queue=[], sessions={}, plan=None, changed=[], builder=None, base=None, root=None, tree=None)
            for turn in run["turns"]:
                if turn["changed"] and not turn["outcome"]:
                    turn["changed"] = []
            self._runs[run["id"]] = run
        self._touch(run)
        return self.get(run["id"])

    def delete(self, run_id: str) -> None:
        with self._lock:
            run = self._run(run_id)
            if run["status"] in LIVE:
                raise Stop("先停止这一轮，再删除对话")
            if run["status"] == "ready":
                raise Stop("还有没处理的改动。先应用、存为分支或丢弃，再删除对话")
            del self._runs[run_id]
            self.store.delete_run(run_id)
        self.store.bump()

    def save_upload(self, name: str, content: bytes) -> dict[str, Any]:
        return keep(self.data / "uploads" / uuid.uuid4().hex[:10], name, content, self.viewer.office_pdf)

    def _cleanup(self, run: dict[str, Any]) -> None:
        if run["tree"]:
            try:
                gitops.remove_worktree(Path(run["root"]), Path(run["tree"]))
            except (gitops.GitError, OSError) as exc:
                run["turns"][-1]["notes"].append(f"隔离副本没能删除，可手动清理 {run['tree']}：{exc}")
            run["tree"] = None

    # —— 上下文 ——
    @staticmethod
    def _history(turns: list[dict[str, Any]]) -> str:
        parts = []
        for turn in turns:
            text = f"用户：{turn['prompt'][:3000]}"
            files = "，".join(f["path"] for f in turn["files"])
            text += f"\n（附件：{files}）" if files else ""
            text += f"\n助手（{LABELS.get(turn['lead'], '星枢')}）：{turn['result'][:4000] or turn['error'] or '（这一轮没有结果）'}"
            text += f"\n（改动{OUTCOMES[turn['outcome']]}）" if turn["outcome"] else ""
            parts.append(text)
        return "\n\n".join(parts)[-16000:]

    def _memory(self, run: dict[str, Any], cwd: Path, body: str) -> tuple[str | None, str]:
        """能续上这家自己的会话就续，并补上它没看到的几轮；不能就把全文带上。"""
        past, own = run["turns"][:-1], run["sessions"].get(body)
        if own and own["cwd"] == str(cwd):
            if own["turn"] == run["turns"][-1]["id"]:
                return own["id"], ""
            seen = next((i for i, t in enumerate(past) if t["id"] == own["turn"]), None)
            if seen is not None:
                return own["id"], self._history(past[seen + 1:])
        return None, self._history(past)

    # —— 派活 ——
    def _ask(self, run: dict[str, Any], step: dict[str, Any], role: str, chain: list[str], prompt: str, cwd: Path, *,
             write: bool = False, schema: dict | None = None, resume: bool = False,
             shots: list[dict[str, str]] | None = None, quick: bool = False, strong: bool = False) -> Result | None:
        """按顺序找人；一个失败就记下原因换下一个。全都不行时返回 None。"""
        turn, cancel = run["turns"][-1], self._cancel[run["id"]]
        cfg = self._config(turn["options"])
        base = gitops.head(cwd) if write else None
        for name in dict.fromkeys(chain):
            if cancel.is_set():
                raise Cancelled
            why = self.gov.blocked(name)
            if why:
                step["notes"].append(f"{LABELS[name]} 跳过：{why[1]}")
                continue
            with self._lock:
                step["body"], step["log"] = name, []
            self._touch(run)

            def progress(kind: str, text: str) -> None:
                with self._lock:
                    log = step["log"]
                    if kind == "text" and log and log[-1][0] == "text" and name == "gemini":
                        log[-1][1] = (log[-1][1] + text)[-6000:]  # agy 逐段输出，拼回一整段
                    elif text.strip():
                        log.append([kind, text.strip()[-6000:]])
                        del log[:-60]
                self._touch(run, force=False)

            session, text = None, prompt
            if resume:
                session, history = self._memory(run, cwd, name)
                text = prompts.with_history(prompt, history)
            if quick:
                models.quick(cfg, name)
            elif self._cheap(turn, role, name, strong):
                models.thrift(cfg, name)
            body: Body = make(name, cfg)
            files = [Path(f["path"]) for t in run["turns"] for f in t["files"]] + [Path(s["path"]) for s in shots or []]
            body.folders = list(dict.fromkeys(p.parent for p in files if p.is_file()))
            body.images = [Path(s["path"]) for s in shots] if shots else [Path(f["path"]) for f in turn["files"] if f["image"]]
            self.gov.begin(name)
            res = Result(False, status="error", error="未完成")
            try:
                res = body.run(text, cwd, write=write, light=role == "scout", session=session, schema=schema, cancel=cancel,
                               progress=progress, total_timeout=cfg["workflow"]["step_timeout_s"], scratch=self.data / "tmp")
            finally:
                self.gov.end(name, role, run["id"], res)
            if res.status == "cancelled":
                raise Cancelled
            if res.ok:
                with self._lock:
                    step["tokens"], step["model"] = [res.tokens_in, res.tokens_out], cfg["bodies"][name]["model"]
                    if resume and res.session:
                        run["sessions"][name] = {"id": res.session, "cwd": str(cwd), "turn": turn["id"]}
                return res
            step["notes"].append(f"{LABELS[name]} 没完成（{ERRORS.get(res.status, '出错')}）：{res.error[:400]}")
            if write:
                gitops.restore(cwd, base)  # 换人之前清掉写了一半的内容
            self._touch(run)
        return None

    @staticmethod
    def _why(step: dict[str, Any]) -> str:
        return " ".join(step["notes"])

    def _cwd(self, run: dict[str, Any]) -> Path:
        """有待定的改动就看副本，否则看项目；用户选的是子目录时，副本里也落到同一个子目录。"""
        if run["tree"]:
            rel = os.path.relpath(Path(run["workspace"]).resolve(), Path(run["root"]).resolve())
            path = (Path(run["tree"]) / rel).resolve()
            return path if path.is_dir() else Path(run["tree"])
        if run["workspace"]:
            self.check_workspace(run["workspace"])
            return Path(run["workspace"])
        path = self.data / "scratch" / run["id"]
        path.mkdir(parents=True, exist_ok=True)
        return path

    # —— 自动判断 ——
    @staticmethod
    def _open(turn: dict[str, Any], target: str) -> None:
        """真正打开由界面来做，这里只记下要打开什么。"""
        turn.update(mode="open", open=target, result=f"已在右侧打开 {target}")

    def _auto(self, run: dict[str, Any], turn: dict[str, Any]) -> None:
        pages = preview.pages(self._cwd(run)) if run["workspace"] else []
        step = self._step(run, "route", "判断")
        choice = self._deepseek(run, turn, step, pages)
        if choice:
            return self._follow(run, turn, step, choice, pages)
        empty = self.data / "scratch" / "route"  # 空文件夹，免得它顺手去翻项目
        empty.mkdir(parents=True, exist_ok=True)
        prompt = prompts.route(turn["prompt"], run["workspace"], pages, bool(run["tree"]), self._history(run["turns"][:-1])[-3000:],
                               [f["name"] for f in turn["files"]])
        res = self._ask(run, step, "route", self._spread(self.config.get()["roles"]["route"]), prompt, empty, schema=prompts.ROUTE_SCHEMA, quick=True)
        return self._follow(run, turn, step, res.data if res else None, pages)

    def _deepseek(self, run: dict[str, Any], turn: dict[str, Any], step: dict[str, Any], pages: list[str]) -> dict | None:
        """选了 DeepSeek 就先问它；没 key、出错或在歇着时返回 None，由 Claude 接手。"""
        if self.config.get()["workflow"]["router"] != "deepseek" or not self.deepseek.ready():
            return None
        # 只带最近两轮的开头，去掉代码和本机路径，也不说项目在哪。
        past = "\n".join(f"用户：{clean(t['text'])[:300]}\n助手：{clean(t['result'])[:200]}" for t in run["turns"][-3:-1])
        got = self.deepseek.ask(prompts.route(turn["text"], "已选好" if run["workspace"] else "", pages, bool(run["tree"]), past,
                                              [f["name"] for f in turn["files"]]))
        self.store.add_call("deepseek", "route", run["id"], got.status, got.seconds, got.tokens_in, got.tokens_out)
        if self._cancel[run["id"]].is_set():
            raise Cancelled
        if got.data:
            step["body"] = "deepseek"
        else:
            step["notes"].append(f"DeepSeek 没判断成（{got.error}），换 Claude")
        return got.data

    def _follow(self, run: dict[str, Any], turn: dict[str, Any], step: dict[str, Any], picked: dict | None, pages: list[str]) -> None:
        choice, res = picked or {}, picked
        action, target = choice.get("action"), str(choice.get("target") or "").strip()
        self._end(run, step, "done" if res else "skipped", str(choice.get("reason") or "没判断出来，当作提问处理"), choice)
        if action == "open" and (re.match(r"https?://", target) or target in pages):
            return self._open(turn, target)
        if action == "build":
            if not run["workspace"] and target:
                self._new_project(run, turn, target)
            if not run["workspace"]:
                turn["need"] = "folder"
                raise Stop("要改哪个项目？选好文件夹我就接着做。")
            if not gitops.repo_root(Path(run["workspace"])):
                turn["need"] = "git"
                raise Stop("这个文件夹还不是 git 仓库。改代码要靠 git 隔离和还原，初始化只会新建一个 .git 文件夹，不会动你的文件。")
        if action not in ("build", "council") and not turn["options"]["chosen"] and choice.get("who") in LABELS:
            flow = self.config.get()
            # 顾问不接日常问题，本该给它的交给中枢。
            turn["options"]["body"] = flow["roles"]["answer"][0] if choice["who"] == flow["workflow"]["advisor"] else choice["who"]
        turn["mode"] = action if action in ("build", "council") else "solo"
        # 会审是特意要几家认真讨论，不降级。
        turn["light"] = choice.get("size") == "light" and action != "council" and self.config.get()["workflow"]["auto_light"]
        self._touch(run)
        return {"build": self._build, "council": self._council, "solo": self._solo}[turn["mode"]](run, turn)

    def _new_project(self, run: dict[str, Any], turn: dict[str, Any], name: str) -> None:
        """从零做新东西时自动建一个项目文件夹。"""
        safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", name).strip(". ")[:30] or "新项目"
        path, n = self.works / safe, 2
        while path.exists():
            path, n = self.works / f"{safe} {n}", n + 1
        path.mkdir(parents=True)
        gitops.init_repo(path, own=True)
        with self._lock:
            run["workspace"] = turn["created"] = str(path)
        self.config.update({"projects": {str(path): {"at": time.time(), "check": "", "setup": ""}}})

    # —— 协作开发 ——
    def _build(self, run: dict[str, Any], turn: dict[str, Any]) -> None:
        task = prompts.with_files(turn["prompt"], turn["files"])
        if run["tree"]:  # 上次的改动还没处理，接着改
            reply = self._fix(run, turn, "", task)
        else:
            reply = self._first_build(run, turn, task)
        self._review_loop(run, turn, task)
        turn["result"] = f"{reply}\n\n（{VERDICTS[turn['verdict']]}）"

    def _first_build(self, run: dict[str, Any], turn: dict[str, Any], task: str) -> str:
        root = gitops.repo_root(Path(run["workspace"]))
        base, tree = gitops.snapshot(root), self.data / "worktrees" / f"{run['id']}-{turn['id']}"
        run.update(root=str(root), base=base, task=task, plan=None, changed=[], builder=None)
        gitops.add_worktree(root, tree, base)
        run["tree"] = str(tree)
        cwd, opts, roles = self._cwd(run), turn["options"], self.config.get()["roles"]
        history = self._history(run["turns"][:-1])
        lead = [opts["body"]] if opts["chosen"] else []  # 用户点名的排最前，否则按角色顺序

        keep, cut = len(lead), []
        self._gate(run, turn, self._spread([*lead, *roles["build"]], keep))
        if turn["light"] and not opts["chosen"]:
            cut.append("任务简单，写代码用轻量模型，只出一版方案，不侦察。审查仍用强模型；审出严重问题时，返工也换回强模型。")
        simple = turn["light"]
        planners = [b for b in self.config.get()["workflow"]["planners"] if self.gov.level(b)]
        if opts["dual_plan"] and planners and not simple:
            cut.append(f"{'、'.join(LABELS[b] for b in planners)} 额度偏低，只出一版方案，不再两家各写一版。")
        if opts["use_scout"] and self.gov.level(roles["scout"][0]) and not simple:
            cut.append(f"{LABELS[roles['scout'][0]]} 额度偏低，跳过侦察，由规划者自己看代码。")
        self._saving(run, cut)

        scouting = ""
        listing = gitops.git(tree, "ls-files").splitlines()
        if opts["use_scout"] and not simple and listing and not self.gov.level(roles["scout"][0]):  # 空项目没什么可侦察的
            step = self._step(run, "scout", "侦察")
            res = self._ask(run, step, "scout", roles["scout"], prompts.with_history(prompts.scout(task, "\n".join(listing[:300])), history), cwd)
            gitops.restore(tree, base)
            scouting = res.text if res else ""
            self._end(run, step, "done" if res else "skipped", scouting or "没有可用的侦察员，由规划者自己看代码。")

        feedback: list[str] = []
        notes: list[str] = []
        while True:
            drafts = self._drafts(run, task, scouting, history, cwd) if opts["dual_plan"] and not simple and not planners and not feedback else []
            step = self._step(run, "plan", "合并方案" if drafts else "计划" if not feedback else f"计划（第 {len(feedback) + 1} 版）")
            if drafts:
                prompt, schema = prompts.merge_plan(task, scouting, opts["check"], drafts), prompts.MERGED_SCHEMA
            else:
                prompt, schema = prompts.plan(task, scouting, opts["check"], feedback, run["plan"]), prompts.PLAN_SCHEMA
            res = self._ask(run, step, "plan", self._spread([*lead, *roles["plan"]], keep), prompts.with_history(prompt, history), cwd, schema=schema)
            gitops.restore(tree, base)
            if not res:
                raise Stop("没有可用的规划者。" + self._why(step))
            run["plan"] = res.data
            self._end(run, step, "done", data=res.data)
            if drafts and res.data.get("differences"):  # 有真分歧才值得问顾问
                advice = self._advise(run, "顾问 · 定方案", prompts.advise_plan(task, res.data))
                notes += [f"顾问的意见：{advice}"] if advice else []
            if not opts["approve_plan"]:
                break
            with self._lock:
                run["status"] = turn["status"] = "waiting_plan"
            self._touch(run)
            action, note = self._decide[run["id"]].get()
            if self._cancel[run["id"]].is_set():
                raise Cancelled
            if action == "approve":
                notes += [note] if note else []
                break
            feedback.append(note)

        chain = self._spread([*lead, *roles["build"]], keep)
        self._gate(run, turn, chain)
        step = self._step(run, "build", "动手")
        prompt = prompts.with_history(prompts.build(task, run["plan"], notes, opts["check"]), history)
        res = self._ask(run, step, "build", chain, prompt, cwd, write=True)
        if not res:
            raise Stop("没有可用的主笔。" + self._why(step))
        self._commit(run, turn, step, res)
        return res.text

    def _drafts(self, run: dict[str, Any], task: str, scouting: str, history: str, cwd: Path) -> list[tuple[str, dict]]:
        """几家同时各写一版方案。凑不够两版就返回空，走普通的单人计划。"""
        opts = run["turns"][-1]["options"]
        names = [b for b in dict.fromkeys([*([opts["body"]] if opts["chosen"] else []), *self.config.get()["workflow"]["planners"]]) if not self.gov.blocked(b)][:2]
        if len(names) < 2:
            return []
        prompt = prompts.with_history(prompts.plan(task, scouting, opts["check"], [], None), history)
        tags = random.sample("甲乙", 2)  # 随机编号，合并的人看不出哪版是自己写的

        def one(item: tuple[str, str]) -> tuple[str, dict] | None:
            tag, name = item
            step = self._step(run, "draft", f"方案{tag}")
            res = self._ask(run, step, "plan", [name], prompt, cwd, schema=prompts.PLAN_SCHEMA)
            self._end(run, step, "done" if res else "skipped", "" if res else "这一版没写成。", res.data if res else None)
            return (tag, res.data) if res else None

        with ThreadPoolExecutor(max_workers=2) as pool:
            got = [d for d in pool.map(one, zip(tags, names)) if d]
        return sorted(got, key=lambda d: "甲乙".index(d[0])) if len(got) == 2 else []

    def _commit(self, run: dict[str, Any], turn: dict[str, Any], step: dict[str, Any], res: Result) -> None:
        tree = Path(run["tree"])
        gitops.commit_all(tree, f"tribody: {step['title']}")
        with self._lock:
            run["builder"] = turn["lead"] = step["body"]
            for old in run["turns"][:-1]:  # 同一份副本接着改，只在最新一轮显示改动
                if not old["outcome"]:
                    old["changed"] = []
            run["changed"] = turn["changed"] = gitops.diff_files(tree, run["base"])
            if res.session:
                run["sessions"][step["body"]] = {"id": res.session, "cwd": str(self._cwd(run)), "turn": turn["id"]}
        self._end(run, step, "done", res.text)

    def _fix(self, run: dict[str, Any], turn: dict[str, Any], problems: str, feedback: str = "") -> str:
        chain = [*([run["builder"]] if run["builder"] else []), *self.config.get()["roles"]["build"]]
        self._gate(run, turn, chain)
        step = self._step(run, "build", "返工" if problems else "继续改")
        res = self._ask(run, step, "build", chain, prompts.fix(run["task"], run["plan"], problems, feedback), self._cwd(run), write=True, resume=True, strong=bool(problems))
        if not res:
            raise Stop("没有可用的主笔来返工。" + self._why(step))
        self._commit(run, turn, step, res)
        return res.text

    def _review_loop(self, run: dict[str, Any], turn: dict[str, Any], task: str) -> None:
        rounds, history = self.config.get()["workflow"]["max_rounds"], ""
        for attempt in range(rounds + 1):
            if not run["changed"]:
                turn["verdict"] = "empty"
                return
            checks = self._run_checks(run, turn)
            reviews = self._panel(run, task, checks, history, attempt, 0 < attempt == rounds, self._shots(run, turn))
            findings = [{**f, "by": r["body"]} for r in reviews for f in r["data"].get("findings", [])]
            serious = [f for f in findings if f.get("severity") in SERIOUS]
            failed = checks is not None and not checks["ok"]
            if not serious and not failed:
                independent = any(r["body"] != run["builder"] for r in reviews)
                turn["verdict"] = "unreviewed" if not reviews else "pass" if independent else "same_vendor"
                return
            if attempt == rounds:
                turn["verdict"], turn["open"] = "open_issues", serious
                if serious and history:
                    self._advise(run, "顾问 · 断争议", prompts.advise_dispute(task, serious, history.rsplit("主笔回应：", 1)[-1]))
                return
            problems = f"检查命令没通过（{checks['why']}）：\n{checks['output']}\n\n" if failed else ""
            if findings:
                problems += "审查意见：\n" + json.dumps(findings, ensure_ascii=False, indent=1)
            history = f"{problems}\n\n主笔回应：\n{self._fix(run, turn, problems)}"

    def _advise(self, run: dict[str, Any], title: str, prompt: str) -> str:
        """请教顾问。没设顾问就跳过；次数用完或没额度时说明一声，照常往下走。"""
        who = self.config.get()["workflow"]["advisor"]
        if not who:
            return ""
        empty = self.data / "scratch" / "advise"  # 空文件夹：顾问只看简报，不翻项目
        empty.mkdir(parents=True, exist_ok=True)
        step = self._step(run, "advise", title)
        res = self._ask(run, step, "advise", [who], prompt, empty, schema=prompts.ADVICE_SCHEMA)
        text = "" if not res else "\n\n".join(f"**{k}**：{res.data[f]}" for k, f in (("怎么选", "choice"), ("依据", "reason"), ("留意", "risk"), ("下一步", "next")) if res.data.get(f))
        self._end(run, step, "done" if res else "skipped", text or "这次没请教成，按原方案继续。", res.data if res else None)
        return text

    def _shots(self, run: dict[str, Any], turn: dict[str, Any]) -> list[dict[str, str]]:
        """改动涉及网页时截图。截不了不影响审查，只说明原因。"""
        if not self.shoot or not self.config.get()["workflow"]["screenshots"]:
            return []
        folder = self.data / "uploads" / f"shots-{run['id']}-{turn['id']}-{sum(s['role'] == 'shot' for s in turn['steps'])}"
        page = self.shoot(run["id"], [f["file"] for f in run["changed"]])
        if not page:
            return []
        step = self._step(run, "shot", "截图")
        shots, why = page(folder, self._cancel[run["id"]])
        if self._cancel[run["id"]].is_set():
            raise Cancelled
        self._end(run, step, "done" if shots else "skipped", why, {"shots": shots})
        return shots

    def _run_checks(self, run: dict[str, Any], turn: dict[str, Any]) -> dict[str, Any] | None:
        """运行用户自己填写的命令。模型提出的命令不会自动执行。"""
        opts, tree = turn["options"], Path(run["tree"])
        if not opts["check"]:
            return None
        commit = gitops.head(tree)
        first = not any(s["role"] == "check" for s in turn["steps"])
        step = self._step(run, "check", "检查")
        limit = self.config.get()["workflow"]["check_timeout_s"]
        env = make("claude", self.config.get()).env()
        output: list[str] = []
        ok, why = True, "通过"
        for label, command in (("准备", opts["setup"] if first else ""), ("检查", opts["check"])):
            if not command:
                continue
            output.append(f"$ {command}")

            def on_line(line: str) -> None:
                output.append(line)
                with self._lock:
                    step["log"] = [["tool", x] for x in output[-12:]]
                self._touch(run, force=False)

            res = run_stream(command, self._cwd(run), "", on_line, env, self._cancel[run["id"]], limit, limit, shell=True, merge_stderr=True)
            if res.ended == "cancelled":
                raise Cancelled
            if res.ended != "exit" or res.code != 0:
                ok, why = False, f"{label}命令" + (f"退出码 {res.code}" if res.ended == "exit" else "超时")
                break
        gitops.restore(tree, commit)  # 检查产生的文件不算进改动
        text = "\n".join(output)[-TAIL:]
        self._end(run, step, "done" if ok else "failed", text, {"ok": ok, "why": why})
        return {"ok": ok, "why": why, "output": text}

    def _panel(self, run: dict[str, Any], task: str, checks: dict | None, history: str, attempt: int, final: bool,
               shots: list[dict[str, str]]) -> list[dict[str, Any]]:
        cfg, tree = self.config.get(), Path(run["tree"])
        commit = gitops.head(tree)
        diff, result = gitops.diff_text(tree, run["base"]), f"{checks['why']}\n{checks['output'][-2000:]}" if checks else ""
        panel = list(dict.fromkeys(cfg["workflow"]["review_panel"]))
        writer = run["builder"]
        # 审查不能没有，但额度偏低的那席先歇着；都偏低就只留额度最多的一席。
        able = [b for b in panel if b != writer and not self.gov.blocked(b)]
        fit = [b for b in able if not self.gov.level(b)] or self._spread(able)[:1]
        rest = [b for b in panel if self.gov.level(b) and b not in fit]
        if rest and fit:
            self._saving(run, [f"{'、'.join(LABELS[b] for b in rest)} 额度偏低，这次由 {'、'.join(LABELS[b] for b in fit)} 审查。"])
            panel = fit
        viewer = "gemini" if "gemini" in panel else next(iter(panel), "")  # 看图的那一席
        others = sorted((b for b in cfg["roles"]["review"] if b not in panel), key=lambda b: b == writer)

        def one(seat: str) -> dict[str, Any] | None:
            # 每一席有固定的检查重点；坐席的人缺席或正好是主笔，就换名单外的人按同样的重点审。
            title, focus = prompts.FOCUS[seat]
            name = f"最后审查 · {title.removesuffix('审查')}" if final else title + (f"（第 {attempt + 1} 轮）" if attempt else "")
            step = self._step(run, "review", name)
            seen = shots if seat == viewer else None
            chain = [*others, seat] if seat == writer else [seat, *others]
            res = self._ask(run, step, "review", chain, prompts.review(task, run["plan"], diff, result, history, focus, final, seen),
                            self._cwd(run), schema=prompts.REVIEW_SCHEMA, shots=seen)
            if not res:
                self._end(run, step, "skipped", "这一席没有人能审。")
                return None
            self._end(run, step, "done", str(res.data.get("summary", "")), res.data)
            return step

        with ThreadPoolExecutor(max_workers=3) as pool:
            done = [s for s in pool.map(one, panel) if s]
        gitops.restore(tree, commit)
        return done

    # —— 会审与直答 ——
    def _guard_tree(self, run: dict[str, Any]) -> None:
        """只读的一轮若看的是副本，结束后确保副本没被动过。"""
        if run["tree"]:
            gitops.restore(Path(run["tree"]), gitops.head(Path(run["tree"])))

    def _council(self, run: dict[str, Any], turn: dict[str, Any]) -> None:
        cwd, question = self._cwd(run), prompts.with_files(turn["prompt"], turn["files"])
        seats = [b for b in LABELS if not self.gov.blocked(b)]
        fit = [b for b in seats if self.gov.level(b) < 2]
        if len(fit) >= 2:  # 够两家就能会审，快到底的歇着
            self._saving(run, [f"{'、'.join(LABELS[b] for b in seats if b not in fit)} 快到底了，这次不参加会审。"] if len(fit) < len(seats) else [])
        else:
            self._gate(run, turn, self._spread(seats)[::-1])
            fit = seats
        fit += [b for b in LABELS if b not in seats]  # 用不了的也列出来，说明为什么缺席
        prompt = prompts.with_history(prompts.answer(question, bool(run["workspace"])), self._history(run["turns"][:-1]))

        def one(name: str) -> tuple[str, str] | None:
            step = self._step(run, "answer", "独立回答")
            res = self._ask(run, step, "answer", [name], prompt, cwd)
            self._end(run, step, "done" if res else "skipped", res.text if res else "这一席缺席。")
            return (name, res.text) if res else None

        with ThreadPoolExecutor(max_workers=3) as pool:
            got = [a for a in pool.map(one, fit) if a]
        self._guard_tree(run)
        if not got:
            raise Stop("三家都不可用，没法会审。")
        random.shuffle(got)  # 打乱并匿名，综合者看不出哪份是自己写的
        tagged = list(zip("甲乙丙", got))
        turn["sources"] = {tag: name for tag, (name, _) in tagged}
        if len(got) == 1:
            turn.update(verdict="alone", result=got[0][1], lead=got[0][0])
            return
        step = self._step(run, "synth", "综合")
        res = self._ask(run, step, "synth", [*([turn["options"]["body"]] if turn["options"]["chosen"] else []), *self._spread(self.config.get()["roles"]["synth"])],
                        prompts.synth(question, [(tag, text) for tag, (_, text) in tagged]), cwd)
        if not res:
            raise Stop("没有人能做综合，各自的回答仍可查看。" + self._why(step))
        self._end(run, step, "done", res.text)
        turn.update(result=res.text, lead=step["body"])

    def _solo(self, run: dict[str, Any], turn: dict[str, Any]) -> None:
        step = self._step(run, "answer", "回答")
        question = prompts.with_files(turn["prompt"], turn["files"])
        # 用户点名的就只问那家；自动选的人不在，就换别家。
        chain = [turn["options"]["body"]] if turn["options"]["chosen"] else self._spread([turn["options"]["body"], *self.config.get()["roles"]["answer"]])
        res = self._ask(run, step, "answer", chain, prompts.answer(question, bool(run["workspace"])), self._cwd(run), resume=True)
        self._guard_tree(run)
        if not res:
            raise Stop("没能得到回答。" + self._why(step))
        self._end(run, step, "done", res.text)
        turn.update(result=res.text, lead=step["body"])

    # —— 其他 ——
    def test_body(self, name: str) -> dict[str, Any]:
        """真的发一句最短的话，确认能用。会消耗一点点额度。"""
        folder = self.data / "scratch" / "test"
        folder.mkdir(parents=True, exist_ok=True)
        self.gov.begin(name)
        res = Result(False, status="error", error="未完成")
        try:
            res = make(name, self.config.get()).run("[TRIBODY:ping]\n只回复两个字母：OK", folder, write=False, light=True,
                                                    cancel=threading.Event(), progress=lambda *_: None, total_timeout=180, scratch=self.data / "tmp")
        finally:
            self.gov.end(name, "test", "", res)
        return {"ok": res.ok, "text": res.text[:200], "error": res.error[:600], "seconds": round(res.seconds, 1)}

    def shutdown(self) -> None:
        with self._lock:
            for event in self._cancel.values():
                event.set()
            for box in self._decide.values():
                box.put(("cancel", ""))
        deadline = time.time() + 12
        while time.time() < deadline and any(r["status"] in LIVE for r in self._runs.values()):
            time.sleep(0.1)
        shutil.rmtree(self.data / "tmp", ignore_errors=True)
