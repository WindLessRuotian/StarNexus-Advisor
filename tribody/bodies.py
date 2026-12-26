"""三个 CLI 的适配器：拼参数、解析各自的事件流、统一成同一种结果。

提示词一律走标准输入，不进命令行：既避开 Windows 的长度限制，也避免 .cmd 转义问题。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import FROZEN, helper
from .process import NO_WINDOW, run_stream

LABELS = {"claude": "Claude", "gpt": "GPT", "gemini": "Gemini"}
API_KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY",
            "GEMINI_API_KEY", "GOOGLE_API_KEY")
READ_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"
# agy 没有“只读”开关，而且会默默忽略不认识的 --mode，落到自动放行编辑的 auto。
# 2026-12-26 实测：只有显式的拒绝规则能真正挡住写文件和跑命令。
AGY_READ_ONLY = json.dumps({"permissions": {"deny": ["write_file(*)", "command(*)", "mcp(*)"]}})
IMAGES = (".png", ".jpg", ".jpeg", ".gif", ".webp")

Progress = Callable[[str, str], None]  # (tool|text, 内容)


@dataclass
class Result:
    ok: bool
    text: str = ""
    data: Any = None
    session: str | None = None
    status: str = "ok"  # ok | quota | auth | missing | hang | timeout | cancelled | error
    error: str = ""
    seconds: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    resets_at: float | None = None
    quota: list[dict] = field(default_factory=list)
    streamed: str = ""


_AUTH = re.compile(r"not logged in|please run /login|authentication[ _](required|failed|error)|unauthorized|"
                   r"\b401\b|sign in again|login required|invalid.{0,20}(credential|token)|token.{0,20}expired|"
                   r"not eligible|codex login", re.I)
_QUOTA = re.compile(r"(hit|reached|exceeded).{0,40}limit|usage limit|rate.?limit|quota|\b429\b|"
                    r"resource.?exhausted|too many requests|out of (extra )?usage", re.I)


def classify(message: str) -> str:
    if _AUTH.search(message):
        return "auth"
    return "quota" if _QUOTA.search(message) else "error"


def extract_json(text: str) -> Any:
    """模型没按结构化通道返回时，从正文里找出第一个完整的 JSON 对象。"""
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text or ""):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


_VERBS = {"Read": "读", "view_file": "读", "read_file": "读", "Grep": "搜索", "grep_search": "搜索", "Glob": "找文件", "find_by_name": "找文件",
          "list_dir": "看目录", "Edit": "修改", "Write": "写", "MultiEdit": "修改", "write_to_file": "写", "replace_file_content": "修改",
          "multi_replace_file_content": "修改", "Bash": "运行", "PowerShell": "运行", "run_command": "运行", "WebSearch": "搜网页", "search_web": "搜网页",
          "WebFetch": "读网页", "read_url_content": "读网页", "invoke_subagent": "派子任务", "Task": "派子任务", "Agent": "派子任务"}


def tool_line(name: str, params: dict[str, Any]) -> str:
    """把各家的工具调用写成人能看懂的一行，长路径只留最后两段。"""
    keys = {k.lower().replace("_", ""): v for k, v in params.items() if isinstance(v, str) and v.strip()}
    detail = next((keys[k] for k in ("filepath", "absolutepath", "targetfile", "path", "directorypath", "commandline", "command", "pattern", "query",
                                     "searchpath", "searchdirectory", "url", "description") if k in keys), "").strip().split("\n")[0]
    if re.match(r"^([A-Za-z]:[\\/]|/)", detail) and " " not in name:
        detail = "/".join(re.split(r"[\\/]+", detail.rstrip("\\/"))[-2:])
    return f"{_VERBS.get(name, name)} {detail[:160]}".strip()


def parse_reset(text: str, now: datetime | None = None) -> float | None:
    """读懂 Claude Code 写的重置时间：“Dec 26, 4:30pm (Europe/Amsterdam)”“Jan 1, 2027, 9pm”“4:30pm”。"""
    match = re.match(r"\s*(?:([A-Z][a-z]{2}) (\d{1,2}), )?(?:(\d{4}), )?(\d{1,2})(?::(\d{2}))?\s*(am|pm)(?:\s*\(([\w/+\-]+)\))?", text)
    if not match:
        return None
    month, day, year, hour, minute, half, zone = match.groups()
    tz = None
    if zone:
        try:
            tz = ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            pass  # Windows 上可能没有时区库；CLI 写的本来就是本机时区
    now = now.astimezone(tz) if now else datetime.now().astimezone(tz)
    try:
        when = now.replace(hour=int(hour) % 12 + (12 if half == "pm" else 0), minute=int(minute or 0), second=0, microsecond=0)
        if month:
            when = when.replace(year=int(year or now.year), month=_MONTHS.index(month) + 1, day=int(day))
            if not year and when < now - timedelta(days=2):  # 没写年份又早已过去，说的是明年
                when = when.replace(year=now.year + 1)
        elif when < now:
            when += timedelta(days=1)
    except ValueError:
        return None
    return when.timestamp()


def _num(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


class Body:
    name = ""
    exe = ""
    read_hint = ""  # 只读时补充的说明

    def __init__(self, cfg: dict[str, Any], pass_api_keys: bool = False):
        self.cfg = cfg
        self.pass_api_keys = pass_api_keys
        self.folders: list[Path] = []  # 附件所在的文件夹，只放行这几个
        self.images: list[Path] = []

    # —— 找程序 ——
    def known_paths(self) -> list[Path]:
        return []

    def shim_targets(self) -> list[str]:
        """npm 的 .cmd 外壳背后真正的程序，相对 .cmd 所在目录。"""
        return []

    def command(self) -> list[str] | None:
        # 演练模式和测试用的替身；是列表，只能由代码传入，配置文件里写不了。
        if isinstance(self.cfg.get("command"), list):
            return list(self.cfg["command"])
        custom = self.cfg.get("bin")
        found = custom if custom else shutil.which(self.exe)
        if found and not Path(found).is_absolute():
            found = shutil.which(found)
        if not found:
            found = next((str(p) for p in self.known_paths() if p.is_file()), None)
        if not found or not Path(found).is_file():
            return None
        path = Path(found)
        if path.suffix.lower() in (".cmd", ".bat", ".ps1") or (os.name == "nt" and not path.suffix):
            for rel in self.shim_targets():
                target = path.parent / rel
                if target.is_file():
                    if target.suffix == ".js":
                        node = shutil.which("node")
                        return [node, str(target)] if node else None
                    return [str(target)]
            if path.suffix.lower() == ".ps1":
                return None
        return [str(path)]

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        for key in list(env):
            # 从 Claude 桌面端里启动星枢时，会带上宿主会话的变量，CLI 会误以为自己是子会话。
            if key.startswith("CLAUDE_CODE_") or key in ("CLAUDECODE", "ANTHROPIC_BASE_URL"):
                env.pop(key)
        if not self.pass_api_keys:
            for key in API_KEYS:
                env.pop(key, None)
        env["PYTHONUTF8"] = "1"
        return env

    def _query(self, *args: str, timeout: float = 30) -> subprocess.CompletedProcess | None:
        cmd = self.command()
        if not cmd:
            return None
        try:
            return subprocess.run([*cmd, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout,
                                  env=self.env(), creationflags=NO_WINDOW)
        except (subprocess.TimeoutExpired, OSError):
            return None

    # —— 子类实现 ——
    def args(self, write: bool, model: str, session: str | None, schema_file: Path | None) -> list[str]:
        raise NotImplementedError

    def stdin(self, prompt: str) -> str:
        return prompt

    def on_event(self, ev: dict, out: Result, progress: Progress) -> None:
        raise NotImplementedError

    def login_state(self) -> bool | None:
        """True 已登录，False 未登录，None 无法判断。"""
        return None

    def read_quota(self, session: str | None = None) -> list[dict]:
        return []

    # —— 统一执行 ——
    def run(self, prompt: str, cwd: Path, *, write: bool, light: bool = False, session: str | None = None,
            schema: dict | None = None, cancel: threading.Event, progress: Progress,
            total_timeout: float, scratch: Path) -> Result:
        cmd = self.command()
        if not cmd:
            return Result(False, status="missing", error=f"没找到 {self.exe} 程序")
        schema_file = None
        if schema:
            scratch.mkdir(parents=True, exist_ok=True)
            schema_file = scratch / f"schema-{time.time_ns()}.json"
            schema_file.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        model = (self.cfg.get("light_model") if light else "") or self.cfg.get("model") or ""
        out = Result(False, status="error")
        noise: list[str] = []

        def on_line(line: str) -> None:
            if not line.strip():
                return
            try:
                ev = json.loads(line)
            except ValueError:
                noise.append(line[:500])
                del noise[:-20]
                return
            if isinstance(ev, dict):
                self.on_event(ev, out, progress)

        try:
            proc = run_stream([*cmd, *self.args(write, model, session, schema_file)], cwd, self.stdin(prompt if write else prompt + self.read_hint),
                              on_line, self.env(), cancel, float(self.cfg["idle_timeout_s"]), total_timeout)
        except OSError as exc:
            return Result(False, status="error", error=f"启动失败：{exc}")
        finally:
            if schema_file:
                schema_file.unlink(missing_ok=True)
        out.seconds = proc.seconds

        if proc.ended == "cancelled":
            out.ok, out.status, out.error = False, "cancelled", "已取消"
        elif out.ok and proc.ended == "exit" and proc.code in (0, None):
            out.status = "ok"
        elif proc.ended == "idle":
            out.ok, out.status = False, "hang"
            out.error = f"{self.cfg['idle_timeout_s']} 秒没有任何输出，已终止"
        elif proc.ended == "timeout":
            out.ok, out.status, out.error = False, "timeout", "超过单步时限，已终止"
        else:
            out.ok = False
            out.error = (out.error or proc.stderr or "\n".join(noise) or f"退出码 {proc.code}，没有返回结果").strip()[-1500:]
            if out.status not in ("quota", "auth"):
                out.status = classify(out.error)
        if out.ok and schema and not isinstance(out.data, dict):
            out.data = extract_json(out.text)
            if out.data is None:
                out.ok, out.status, out.error = False, "error", "没有按要求返回结构化结果"
        return out


class Claude(Body):
    name, exe = "claude", "claude"

    def known_paths(self) -> list[Path]:
        return [Path.home() / ".local/bin/claude.exe", Path.home() / ".local/bin/claude"]

    def shim_targets(self) -> list[str]:
        return ["node_modules/@anthropic-ai/claude-code/bin/claude.exe",
                "node_modules/@anthropic-ai/claude-code/cli.js"]

    def args(self, write, model, session, schema_file):
        args = ["-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config"]
        for folder in self.folders:
            args += ["--add-dir", str(folder)]
        args += ["--permission-prompts", "none"]
        if write:
            args += ["--permission-mode", "auto" if self.cfg.get("allow_commands") else "acceptEdits"]
        else:
            args += ["--tools", READ_TOOLS, "--allowedTools", READ_TOOLS]
        if model:
            args += ["--model", model]
        if self.cfg.get("effort"):
            args += ["--effort", self.cfg["effort"]]
        if schema_file:
            args += ["--json-schema", schema_file.read_text(encoding="utf-8")]
        if session:
            args += ["--resume", session]
        return args

    def on_event(self, ev, out, progress):
        kind = ev.get("type")
        out.session = ev.get("session_id") or out.session
        if kind == "assistant" and not ev.get("parent_tool_use_id"):
            for block in (ev.get("message") or {}).get("content") or []:
                if block.get("type") == "text":
                    progress("text", block.get("text", ""))
                elif block.get("type") == "tool_use":
                    if block.get("name") != "StructuredOutput":
                        progress("tool", tool_line(str(block.get("name") or ""), block.get("input") or {}))
        elif kind == "rate_limit_event":
            info = ev.get("rate_limit_info") or {}
            if info.get("status") == "rejected":
                out.status, out.resets_at = "quota", info.get("resetsAt")
        elif kind == "result":
            usage = ev.get("usage") or {}
            out.tokens_in = sum(_num(usage.get(k)) for k in
                                ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            out.tokens_out = _num(usage.get("output_tokens"))
            out.text = str(ev.get("result") or "")
            out.data = ev.get("structured_output")
            out.ok = ev.get("subtype") == "success" and not ev.get("is_error")
            if not out.ok:
                out.error = out.text or "; ".join(map(str, ev.get("errors") or [])) or str(ev.get("subtype"))

    def login_state(self):
        res = self._query("auth", "status")
        info = extract_json(res.stdout) if res else None
        return info.get("loggedIn") if info else None

    def read_quota(self, session=None):
        """/usage 是 Claude Code 自带的查询，不调用模型，也不消耗额度。"""
        res = self._query("-p", "/usage", "--output-format", "json")
        info = extract_json(res.stdout) if res else None
        out = []
        for line in str((info or {}).get("result") or "").splitlines():
            match = re.match(r"Current (session|week)(?: \(([^)]+)\))?:\s*([\d.]+)% used(?:.*?resets (.+))?", line.strip())
            if match:
                span = "5h" if match[1] == "session" else "weekly"
                only = f" · {match[2]}" if match[2] and match[2].lower() != "all models" else ""
                out.append({"window": span + only, "left_pct": round(max(0, 100 - float(match[3])), 1), "resets_at": parse_reset(match[4] or "")})
        return out


class Codex(Body):
    name, exe = "gpt", "codex"

    def known_paths(self) -> list[Path]:
        local = os.environ.get("LOCALAPPDATA")
        return [Path(local) / "Programs/OpenAI/Codex/bin/codex.exe"] if local else []

    def shim_targets(self) -> list[str]:
        return ["node_modules/@openai/codex/bin/codex.js"]

    def args(self, write, model, session, schema_file):
        # -i 可以接多个值，后面必须紧跟别的开关，否则会吞掉子命令。
        images = [x for p in self.images for x in ("-i", str(p))]
        args = ["exec", *images, "--json", "--skip-git-repo-check", "--sandbox", "workspace-write" if write else "read-only"]
        if os.name == "nt":
            # 没选沙箱时，Codex 在 Windows 上会悄悄把可写降成只读，连读文件的命令也会被拒。
            args += ["-c", "features.prefer_mxc=true"]
        if model:
            args += ["--model", model]
        if self.cfg.get("effort"):
            args += ["-c", f"model_reasoning_effort={self.cfg['effort']}"]
        if schema_file:
            args += ["--output-schema", str(schema_file)]
        return args + (["resume", session, "-"] if session else ["-"])

    def on_event(self, ev, out, progress):
        kind = ev.get("type")
        if kind == "thread.started":
            out.session = ev.get("thread_id")
        elif kind in ("item.started", "item.completed"):
            item = ev.get("item") or {}
            what = item.get("type")
            if what == "agent_message" and kind == "item.completed":
                out.text = str(item.get("text") or "")
                progress("text", out.text)
            elif what == "command_execution" and kind == "item.started":
                progress("tool", f"运行 {item.get('command', '')}")
            elif what == "file_change" and kind == "item.completed":
                names = [str(c.get("path", "")) for c in item.get("changes") or [] if isinstance(c, dict)]
                progress("tool", "修改 " + ", ".join(names))
            elif what == "web_search" and kind == "item.completed":
                progress("tool", f"搜索 {item.get('query', '')}")
        elif kind == "turn.completed":
            usage = ev.get("usage") or {}
            out.tokens_in, out.tokens_out = _num(usage.get("input_tokens")), _num(usage.get("output_tokens"))
            out.ok = True
        elif kind in ("turn.failed", "error"):
            err = ev.get("error")
            out.error = str((err or {}).get("message") if isinstance(err, dict) else ev.get("message") or err or "")
            if kind == "turn.failed":
                out.ok = False

    def login_state(self):
        res = self._query("login", "status")
        return None if res is None else res.returncode == 0

    def read_quota(self, session=None):
        """exec 的事件流不含额度；Codex 自己的会话记录里有，只取其中的百分比和重置时间。"""
        if not session or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", session):
            return []
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        found = next(iter((home / "sessions").glob(f"*/*/*/*{session}.jsonl")), None)
        limits = None
        if found:
            with found.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"rate_limits"' in line:
                        try:
                            limits = (json.loads(line).get("payload") or {}).get("rate_limits") or limits
                        except ValueError:
                            continue
        out = []
        for key in ("primary", "secondary"):
            win = (limits or {}).get(key)
            if isinstance(win, dict) and isinstance(win.get("used_percent"), (int, float)):
                mins = _num(win.get("window_minutes"))
                label = "" if not mins else f"{mins // 1440} 天" if mins >= 1440 else f"{mins // 60} 小时"
                out.append({"window": label, "left_pct": round(max(0, 100 - win["used_percent"]), 1),
                            "resets_at": win.get("resets_at")})
        return out


class Gemini(Body):
    """走 Antigravity CLI（agy）。Gemini CLI 的个人账号登录已于 2026-06-18 停用。"""

    name, exe = "gemini", "agy"
    # 不说清楚的话，它会反复尝试用命令列目录，被拒后再派子任务，白花半分钟。
    read_hint = "\n\n（当前不能运行命令，也不要派子任务。看文件请直接用 list_dir、find_by_name、grep_search 和 view_file。）"

    def known_paths(self) -> list[Path]:
        local = os.environ.get("LOCALAPPDATA")
        return ([Path(local) / "agy/bin/agy.exe"] if local else []) + [Path.home() / ".local/bin/agy"]

    def args(self, write, model, session, schema_file):
        args = ["--input-format", "stream-json", "--output-format", "stream-json", "--sandbox"]
        args += ["--mode", "accept-edits"] if write else ["--settings", AGY_READ_ONLY]
        for folder in self.folders:
            args += ["--add-dir", str(folder)]
        if model:
            args += ["--model", model]
        if self.cfg.get("effort"):
            args += ["--effort", self.cfg["effort"]]
        if schema_file:
            args += ["--json-schema", str(schema_file)]
        if session:
            args += ["--conversation", session]
        return args

    def stdin(self, prompt):
        return json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"

    def on_event(self, ev, out, progress):
        kind = ev.get("event")
        out.session = ev.get("conversation_id") or out.session
        if kind == "step_update":
            step = ev.get("step_update") or {}
            if step.get("step_type") == "agent_response":
                if step.get("text_delta"):
                    out.streamed += step["text_delta"]
                    progress("text", step["text_delta"])
            elif step.get("state") == "DONE" and step.get("tool_name"):
                progress("tool", tool_line(str(step["tool_name"]), (step.get("tool_info") or {}).get("parameters") or {}))
        elif kind == "result":
            res = ev.get("result") or {}
            usage = res.get("usage") or {}
            out.session = res.get("conversation_id") or out.session
            out.tokens_in, out.tokens_out = _num(usage.get("input_tokens")), _num(usage.get("output_tokens"))
            # agy 有时在最终结果里漏掉正文，用前面逐段收到的补上。
            out.text = str(res.get("response") or "").strip() or out.streamed
            out.data = res.get("structured_output")
            out.ok = res.get("status") == "SUCCESS" and bool(out.text.strip() or out.data)
            if not out.ok:
                out.error = str(res.get("error") or f"状态 {res.get('status')}，没有内容")

    pool = "gemini"  # 只看自己那一份额度

    def _usage(self) -> list[dict] | None:
        res = self._query("usage", "--json")
        try:
            groups = json.loads(res.stdout)["command"]["data"]["groups"] if res and res.returncode == 0 else None
        except (ValueError, KeyError, TypeError):
            return None
        if not isinstance(groups, list):
            return None
        out = []
        for group in groups:
            for bucket in (group.get("buckets") or []) if isinstance(group, dict) else []:
                left = bucket.get("remaining_fraction")
                ident = f"{bucket.get('id', '')} {group.get('name', '')}".lower()
                if self.pool not in ident or not isinstance(left, (int, float)):
                    continue
                resets = None
                try:
                    resets = datetime.fromisoformat(str(bucket.get("reset_time")).replace("Z", "+00:00")).timestamp()
                except ValueError:
                    pass
                out.append({"window": str(bucket.get("window") or ""), "left_pct": round(left * 100, 1), "resets_at": resets})
        return out

    def login_state(self):
        return True if self._usage() is not None else None

    def read_quota(self, session=None):
        return self._usage() or []


class AgyClaude(Gemini):
    """反重力自带的 Claude：同一个 agy 程序，换模型，额度是单独的一份。"""

    name = "claude"
    pool = "claude"


CLASSES = {"claude": Claude, "gpt": Codex, "gemini": Gemini}


def make(name: str, config: dict[str, Any]) -> Body:
    kind = AgyClaude if name == "claude" and config["bodies"]["claude"].get("via") == "agy" else CLASSES[name]
    return kind(config["bodies"][name], bool(config.get("pass_api_keys")))


def demo_command(name: str) -> list[str]:
    if FROZEN:
        return helper("demo-cli", name)
    return [helper()[0], str(Path(__file__).with_name("demo_cli.py")), name]
