"""配置向导的后台：装官方命令行、拉起登录、盯着结果。

安装只运行下面写死的官方命令；登录由用户自己在浏览器里完成，星枢不经手密码。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable

from .bodies import Body, make
from .config import Config
from .governor import Governor
from .process import NO_WINDOW, kill_tree


def _script(url: str) -> list[str]:
    return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
            f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ErrorActionPreference='Stop'; irm {url} | iex"]


SOURCES = {
    "git": "winget install Git.Git（微软软件源）",
    "claude": "https://claude.ai/install.ps1",
    "gpt": "https://chatgpt.com/codex/install.ps1",
    "gemini": "https://antigravity.google/cli/install.ps1",
}
INSTALL = {
    "git": ["winget", "install", "--id", "Git.Git", "-e", "--source", "winget", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"],
    **{name: _script(SOURCES[name]) for name in ("claude", "gpt", "gemini")},
}
LOGIN = {"claude": ["auth", "login"], "gpt": ["login"], "gemini": ["login"]}
# 能安静查询登录状态的两家边等边查；agy 等它自己退出再查。
POLLED = ("claude", "gpt")
INSTALL_LIMIT = 900
LOGIN_LIMIT = 900


def refresh_path() -> None:
    """刚装好的程序写进了系统 PATH，但本进程的 PATH 还是启动时的，从注册表补上。"""
    if os.name != "nt":
        return
    import winreg
    have = os.environ.get("PATH", "").split(os.pathsep)
    seen = {p.rstrip("\\").lower() for p in have}
    for hive, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
        try:
            with winreg.OpenKey(hive, key) as k:
                value = winreg.ExpandEnvironmentStrings(str(winreg.QueryValueEx(k, "Path")[0]))
        except OSError:
            continue
        for part in value.split(os.pathsep):
            if part and part.rstrip("\\").lower() not in seen:
                seen.add(part.rstrip("\\").lower())
                have.append(part)
    os.environ["PATH"] = os.pathsep.join(have)


class Setup:
    def __init__(self, config: Config, gov: Governor, detect: Callable[[], None], changed: Callable[[], Any], demo: bool = False):
        self.config, self.gov, self.detect, self.changed, self.demo = config, gov, detect, changed, demo
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def names(self) -> list[str]:
        """顾问版的 Claude 和 Gemini 共用 agy，不单独列。"""
        shared = self.config.get()["bodies"]["claude"]["via"] == "agy"
        return ["git", *([] if shared else ["claude"]), "gpt", "gemini"]

    def view(self) -> list[dict[str, Any]]:
        out = []
        for name in self.names():
            with self._lock:
                job = self._jobs.get(name) or {}
                row = {"id": name, "source": SOURCES[name], "phase": job.get("phase", ""), "error": job.get("error", ""), "log": list(job.get("log", ()))[-6:]}
            if name == "git":
                row["installed"], row["login"] = shutil.which("git") is not None, True
            else:
                row["installed"], row["login"] = self.gov.facts(name)
            out.append(row)
        return out

    def start(self, name: str, action: str) -> None:
        if name not in self.names() or action not in ("install", "login") or (name == "git" and action == "login"):
            raise KeyError
        if self.demo:
            raise ValueError("演练模式不安装也不登录")
        with self._lock:
            if self._jobs.get(name, {}).get("phase"):
                raise ValueError("这一项正在进行")
            self._jobs[name] = {"phase": action, "error": "", "log": deque(maxlen=40), "proc": None, "stop": False}
        self.changed()
        threading.Thread(target=self._go, args=(name, action), daemon=True).start()

    def cancel(self, name: str) -> None:
        with self._lock:
            job = self._jobs.get(name) or {}
            job["stop"] = True
            proc = job.get("proc")
        if proc:
            kill_tree(proc)

    def close(self) -> None:
        for name in list(self._jobs):
            if self._jobs[name].get("phase"):
                self.cancel(name)

    def _go(self, name: str, action: str) -> None:
        job = self._jobs[name]
        try:
            error = (self._install if action == "install" else self._login)(name, job)
        except OSError as exc:
            error = "没找到 winget。请到 https://git-scm.com/download/win 下载安装 Git，再点“重新检测”。" if name == "git" else f"启动失败：{exc}"
        refresh_path()
        self.detect()
        with self._lock:
            job["phase"], job["proc"], job["error"] = "", None, "已取消" if job["stop"] else error
        self.changed()

    def _install(self, name: str, job: dict[str, Any]) -> str:
        env = Body({}).env() | {"CODEX_NON_INTERACTIVE": "1"}
        proc = subprocess.Popen(INSTALL[name], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        job["proc"] = proc
        timer = threading.Timer(INSTALL_LIMIT, kill_tree, (proc,))
        timer.start()
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").strip().split("\r")[-1].strip()  # 进度条只留最后一帧
                if len(line) > 1:
                    job["log"].append(line[:200])
                    self.changed()
            code = proc.wait()
        finally:
            timer.cancel()
        refresh_path()
        found = shutil.which("git") if name == "git" else make(name, self.config.get()).command()
        if found:
            return ""
        return f"没有装成（退出码 {code}）。看看上面的输出；多半是网络连不上官方下载地址。"

    def _login(self, name: str, job: dict[str, Any]) -> str:
        body = make(name, self.config.get())
        cmd = body.command()
        if not cmd:
            return "还没安装"
        # 开一个看得见的窗口：它会自动打开浏览器；万一要粘贴验证码，也在这个窗口里粘贴。
        proc = subprocess.Popen([*cmd, *LOGIN[name]], env=body.env(), cwd=Path.home(), creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        job["proc"] = proc
        for _ in range(LOGIN_LIMIT // 3):
            try:
                proc.wait(timeout=3)
                break
            except subprocess.TimeoutExpired:
                if name in POLLED and body.login_state() is True:
                    try:
                        proc.wait(timeout=5)  # 让它自己收尾
                    except subprocess.TimeoutExpired:
                        kill_tree(proc)
                    break
        else:
            kill_tree(proc)
            return "等了 15 分钟还没登录完，已停下。可以再点一次。"
        return "" if body.login_state() is True else "还没登录成功。可以再点一次；如果浏览器里提示账号或地区不可用，要先在官网解决。"
