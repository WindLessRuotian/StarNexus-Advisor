"""检查、下载和安装新版本，以及换版本后的数据备份。

只访问 GitHub 上公开的 Release，不需要登录。安装包下载后要和 GitHub 给出的 SHA-256 对得上才会运行。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import EDITION, FROZEN, Config
from .process import NO_WINDOW

NAME = "StarNexus-Advisor" if EDITION == "advisor" else "StarNexus"
REPO = f"WindLessRuotian/{NAME}"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
EVERY = 6 * 3600
BACKUPS = 3
# 静默覆盖安装到原位置，装完自动重新打开。
INSTALL_ARGS = ["--updated", "/S", "--force-run"]


def number(text: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    return tuple(map(int, match.groups())) if match else None


def pick(release: dict[str, Any]) -> dict[str, Any] | None:
    """从 Release 里找出安装包。名字、网址或校验值不对就当没有，不冒险。"""
    version = number(str(release.get("tag_name", "")))
    if not version:
        return None
    text = ".".join(map(str, version))
    name = f"{NAME}-Setup-{text}.exe"
    for asset in release.get("assets") or []:
        digest = re.fullmatch(r"sha256:([0-9a-f]{64})", str(asset.get("digest") or ""))
        url = f"https://github.com/{REPO}/releases/download/v{text}/{name}"
        if asset.get("name") == name and asset.get("browser_download_url") == url and digest:
            return {"version": text, "name": name, "url": url, "size": int(asset["size"]), "sha256": digest[1]}
    return None


def _open(url: str, timeout: float = 30):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "StarNexus", "Accept": "application/vnd.github+json, */*"}), timeout=timeout)


class Updater:
    def __init__(self, config: Config, changed: Callable[[], Any], folder: Path, enabled: bool = FROZEN, current: str = __version__):
        self.config, self.changed, self.folder, self.enabled, self.current = config, changed, folder, enabled, current
        self.found: dict[str, Any] | None = None
        self.error = ""
        self.checked_at = 0.0
        self.percent: int | None = None  # 正在下载时是 0 到 100
        self.ready: Path | None = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        return bool(self.found) and number(self.found["version"]) > (number(self.current) or (0, 0, 0))

    def view(self) -> dict[str, Any]:
        new = self.found if self.available() else None
        return {"enabled": self.enabled, "current": self.current, "latest": new["version"] if new else "", "size_mb": round(new["size"] / 1048576) if new else 0,
                "error": self.error, "checked_at": self.checked_at, "percent": self.percent, "ready": bool(new and self.ready)}

    def tick(self) -> None:
        """定时来问一次；关掉自动检查，或者离上次不够久，就不查。"""
        if self.config.get()["update_check"] and time.time() - self.checked_at >= EVERY:
            self.check()

    def check(self) -> None:
        # 下载途中不换目标版本。
        if not self.enabled or self.percent is not None or not self._lock.acquire(blocking=False):
            return
        try:
            self.error = ""
            with _open(LATEST) as res:
                found = pick(json.load(res))
            if found != self.found:
                self.found, self.ready = found, None
        except (OSError, ValueError, KeyError, TypeError):
            self.error = "没查到：连不上 GitHub，过一会儿再试"
        finally:
            self.checked_at = time.time()
            self._lock.release()
            self.changed()

    def download(self) -> None:
        if not self.available():
            raise ValueError("已经是最新版")
        with self._lock:
            if self.percent is not None:
                return
            self.percent, self.error = 0, ""
        self.changed()
        threading.Thread(target=self._download, args=(self.found,), daemon=True).start()

    def _download(self, item: dict[str, Any]) -> None:
        part = self.folder / "download.part"
        try:
            shutil.rmtree(self.folder, ignore_errors=True)  # 只放安装包，旧的用不着了
            self.folder.mkdir(parents=True, exist_ok=True)
            seen, done = hashlib.sha256(), 0
            with _open(item["url"], 60) as res, part.open("wb") as out:
                while chunk := res.read(1 << 18):
                    done += len(chunk)
                    if done > item["size"]:
                        break
                    out.write(chunk)
                    seen.update(chunk)
                    percent = done * 100 // max(1, item["size"])
                    if percent != self.percent:
                        self.percent = percent
                        self.changed()
            if done != item["size"] or seen.hexdigest() != item["sha256"]:
                raise ValueError
            self.ready = part.rename(self.folder / item["name"])
        except ValueError:
            part.unlink(missing_ok=True)
            self.error = "下载的文件不完整或校验不对，已删除，请重试"
        except OSError:
            self.error = "下载中断了，请重试"
        finally:
            self.percent = None
            self.changed()

    def install(self) -> None:
        if not self.ready or not self.available() or not self.ready.is_file():
            raise ValueError("还没有下载好")
        with self.ready.open("rb") as fh:  # 下载后可能放了很久，运行前再核对一次
            if hashlib.file_digest(fh, "sha256").hexdigest() != self.found["sha256"]:
                self.ready = None
                raise ValueError("安装包被改动过，请重新下载")
        subprocess.Popen([str(self.ready), *INSTALL_ARGS], cwd=self.folder, creationflags=NO_WINDOW)


def backup(data: Path, version: str = __version__) -> Path | None:
    """换了版本后第一次启动：先把对话和设置另存一份，再让新版打开。只留最近几份。"""
    mark = data / "version"
    old = mark.read_text(encoding="utf-8").strip() if mark.exists() else ""
    if old == version:
        return None
    dest = None
    if (data / "tribody.db").exists():
        dest = data / "backup" / f"{time.strftime('%Y%m%d-%H%M%S')}-{old or '旧版'}"
        dest.mkdir(parents=True)
        source, target = sqlite3.connect(data / "tribody.db"), sqlite3.connect(dest / "tribody.db")
        try:
            source.backup(target)  # 连同还没并入主文件的内容一起备份
        finally:
            source.close()
            target.close()
        if (data / "config.json").exists():
            shutil.copy2(data / "config.json", dest)
        for extra in sorted(p for p in (data / "backup").iterdir() if p.is_dir())[:-BACKUPS]:
            shutil.rmtree(extra, ignore_errors=True)
    data.mkdir(parents=True, exist_ok=True)
    mark.write_text(version, encoding="utf-8")
    return dest
