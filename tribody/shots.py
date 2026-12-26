"""给网页截图，交给会看图的审查者。用系统自带的 Edge 在后台打开，不弹窗口。"""

from __future__ import annotations

import re
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from . import desktop
from .process import run_stream

# (文件名, 说明, 宽, 高, 往下滚多少)
END = 10_000_000  # 滚到底
VIEWS = [("desktop", "电脑首屏 1280×800", 1280, 800, 0), ("desktop-end", "电脑页面底部", 1280, 800, END),
         ("phone", "手机首屏 390×844", 390, 844, 0), ("phone-end", "手机页面底部", 390, 844, END)]
WEB = (".html", ".htm", ".css", ".js", ".mjs", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif")
# 这类入口要靠开发服务器编译，直接打开只会是白页，截了反而误导。
_NEEDS_BUILD = re.compile(r"""<script[^>]+src=["'][^"']+\.(?:tsx?|jsx|vue|svelte)["']|<script[^>]+src=["']/src/""", re.I)


def choose(changed: list[str], pages: list[str]) -> str | None:
    """这次改动该看哪个网页。改了网页就看它，只改了样式或脚本就看首页，都没改就不截。"""
    hit = next((p for p in pages if any(c == p or c.endswith("/" + p) for c in changed)), None)
    if hit:
        return hit
    return pages[0] if pages and any(c.lower().endswith(WEB) for c in changed) else None


def needs_build(html: str) -> bool:
    return bool(_NEEDS_BUILD.search(html))


def take(origin: str, page: str, folder: Path, env: dict[str, str], cancel: threading.Event) -> list[dict[str, str]]:
    exe = desktop.browser()
    if not exe:
        return []
    folder.mkdir(parents=True, exist_ok=True)

    def one(view: tuple[str, str, int, int, int]) -> dict[str, str] | None:
        name, label, width, height, scroll = view
        path = folder / f"{name}.png"
        url = f"{origin}/.tribody-shot?page={quote(page)}&w={width}&h={height}&y={scroll}"
        with tempfile.TemporaryDirectory(prefix="tribody-shot-", ignore_cleanup_errors=True) as profile:
            run_stream([exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--mute-audio", "--no-first-run",
                        "--no-default-browser-check", "--disable-extensions", "--disable-sync", f"--user-data-dir={profile}",
                        f"--window-size={width},{height}", f"--screenshot={path}", url],
                       folder, "", lambda _: None, env, cancel, 40, 40, merge_stderr=True)
        return {"name": path.name, "label": label, "path": str(path)} if path.is_file() else None

    with ThreadPoolExecutor(max_workers=len(VIEWS)) as pool:
        return [s for s in pool.map(one, VIEWS) if s]
