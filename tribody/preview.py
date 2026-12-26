"""内置浏览器的网页来源：把某个对话的副本或项目文件夹当成一个小网站。

模型写的网页会运行脚本，所以必须和星枢的界面隔开：单独的端口，每个对话一个随机子域名，
浏览器会把它们当成互不相干的网站，页面里的脚本拿不到星枢的令牌，也看不到别的项目。
"""

from __future__ import annotations

import mimetypes
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlsplit

# 截图用的外壳：等网页加载后滚到指定位置；那张慢图让浏览器多等几秒，入场动画才能播完。
SHOT = """<!doctype html><meta charset="utf-8"><style>*{{margin:0}}body{{overflow:hidden}}iframe{{border:0;display:block;width:{w}px;height:{h}px}}img{{position:absolute;opacity:0}}</style>
<iframe src="/{page}" onload="setTimeout(()=>this.contentWindow.scrollTo({{top:{y},behavior:'instant'}}),500)"></iframe><img src="/.tribody-wait">"""
WAIT_SECONDS = 3.5
SHOWN = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".avif"}
SKIP = {"node_modules", "__pycache__", "venv"}
TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".html": "text/html", ".htm": "text/html",
         ".svg": "image/svg+xml", ".json": "application/json", ".wasm": "application/wasm", ".webp": "image/webp", ".woff2": "font/woff2"}


def pages(root: Path, limit: int = 60) -> list[str]:
    """项目里的网页文件，浅层的排前面。"""
    found: list[str] = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP]
        found += [(Path(folder) / f).relative_to(root).as_posix() for f in files if f.lower().endswith((".html", ".htm"))]
        if len(found) > 500:
            break
    return sorted(found, key=lambda p: (p.count("/"), Path(p).stem.lower() != "index", p))[:limit]


def locate(root: Path, url_path: str) -> Path | None:
    """只给出文件夹以内的普通文件；点开头的（.env、.git）一律当不存在。"""
    parts = [p for p in unquote(url_path).replace("\\", "/").split("/") if p]
    if any(p.startswith(".") or ":" in p for p in parts):
        return None
    try:
        root = root.resolve()
        path = root.joinpath(*parts).resolve()
        if path.is_dir():
            path = path / "index.html"
        return path if path.is_relative_to(root) and path.is_file() else None
    except (OSError, ValueError):
        return None


class Preview:
    def __init__(self, folder: Callable[[str], Path]):
        self._folder = folder  # 对话编号 → 当前该看的文件夹
        self._names: dict[str, str] = {}
        self._files: dict[str, tuple[Path, Path]] = {}  # 编号 → (要显示的文件, 里面的图片从哪个文件夹找)
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None

    def origin(self, run_id: str) -> str:
        with self._lock:
            if not self._server:
                self._server = self._make()
                threading.Thread(target=self._server.serve_forever, daemon=True).start()
            name = next((n for n, r in self._names.items() if r == run_id), None)
            if not name:
                name = "p" + secrets.token_hex(12)
                self._names[name] = run_id
            return f"http://{name}.localhost:{self._server.server_address[1]}"

    def file_url(self, file: Path, near: Path) -> str:
        """右侧栏查看单个文件用的网址。"""
        origin = self.origin("files")
        with self._lock:
            key = next((k for k, v in self._files.items() if v == (file, near)), None) or secrets.token_hex(12)
            self._files[key] = (file, near)
        return f"{origin}/.tribody-file/{key}/{quote(file.name)}"

    def close(self) -> None:
        with self._lock:
            if self._server:
                self._server.shutdown()
                self._server.server_close()
                self._server = None

    def _make(self) -> ThreadingHTTPServer:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "TriBodyPreview"

            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                name = self.headers.get("Host", "").split(":")[0].removesuffix(".localhost")
                run_id = outer._names.get(name)
                url = urlsplit(self.path)
                if run_id and url.path == "/.tribody-wait":
                    time.sleep(WAIT_SECONDS)
                    return self._reply(200, "image/svg+xml", b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>')
                if run_id and url.path == "/.tribody-shot":
                    q = {k: v[0] for k, v in parse_qs(url.query).items()}
                    try:
                        size = {k: int(q[k]) for k in ("w", "h", "y")}
                    except (KeyError, ValueError):
                        return self._reply(404, "text/plain", b"")
                    return self._reply(200, "text/html; charset=utf-8", SHOT.format(page=quote(q.get("page", "")), **size).encode())
                if url.path.startswith("/.tribody-file/"):
                    return self._file(run_id, url.path)
                try:
                    file = locate(outer._folder(run_id), url.path) if run_id else None
                    body = file.read_bytes() if file else "这里没有这个文件".encode()
                except Exception:  # 对话已删除或文件夹不在了，对浏览器来说都是找不到
                    file, body = None, "这里没有这个文件".encode()
                kind = (TYPES.get(file.suffix.lower()) or mimetypes.guess_type(file.name)[0] or "application/octet-stream") if file else "text/plain"
                if kind.startswith("text/") or kind in ("application/json", "image/svg+xml"):
                    kind += "; charset=utf-8"
                self._reply(200 if file else 404, kind, body)

            def _file(self, name: str | None, path: str) -> None:
                parts = path.split("/", 3)[2:]
                known = outer._files.get(parts[0]) if name == "files" and len(parts) == 2 else None
                if not known:
                    return self._reply(404, "text/plain", b"")
                file, near = known
                want = unquote(parts[1])
                if want != file.name:  # 文档里引用的图片，只在它自己的文件夹以内找
                    found = locate(near, "/" + want) or next((f for e in (".png", ".jpg", ".jpeg", ".svg") if (f := locate(near, f"/{want}{e}"))), None)
                    file = found if found and found.suffix.lower() in SHOWN else None
                if not file or not file.is_file():
                    return self._reply(404, "text/plain", b"")
                kind = "application/pdf" if file.suffix.lower() == ".pdf" else TYPES.get(file.suffix.lower()) or mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                self._reply(200, kind + ("; charset=utf-8" if kind.startswith("text/") else ""), file.read_bytes(),
                            {} if kind == "application/pdf" else {"Content-Security-Policy": "default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'; font-src data:"})

            def _reply(self, status: int, kind: str, body: bytes, extra: dict[str, str] | None = None) -> None:
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", kind)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    for key, value in (extra or {}).items():
                        self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(body)
                except ConnectionError:
                    self.close_connection = True

        class Server(ThreadingHTTPServer):
            daemon_threads = True

        return Server(("127.0.0.1", 0), Handler)
