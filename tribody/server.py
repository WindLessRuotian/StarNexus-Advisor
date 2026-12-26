"""本机 HTTP 服务。只监听 127.0.0.1，并校验 Host 和页面令牌，防止别的网页冒充界面下指令。"""

from __future__ import annotations

import json
import mimetypes
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from . import __version__, desktop, gitops, models, preview, shots
from .bodies import IMAGES, make
from .config import BODIES, FROZEN, ROOT, Config
from .engine import Engine, Stop
from .governor import Governor
from .update import Updater
from .setup import Setup, refresh_path
from .store import Store
from .viewer import CannotShow, inside, tree

WEB = ROOT / "web"
MAX_BODY = 2_000_000
MAX_UPLOAD = 100_000_000
UPLOADS = ("/api/upload", "/api/library-upload")
CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: http://*.localhost:*; media-src http://*.localhost:*; frame-src http: https:; frame-ancestors 'none'; base-uri 'none'"


class App:
    def __init__(self, data: Path, demo: bool = False, overrides: dict | None = None, profile: dict | None = None):
        self.demo, self.edition = demo, "顾问版" if profile else ""
        self.config = Config(data / "config.json", overrides, profile)
        self.store = Store(data / "tribody.db")
        self.gov = Governor(self.config, self.store)
        self.engine = Engine(self.config, self.store, self.gov, data)
        self.preview = preview.Preview(self._folder)
        self.engine.shoot = self._shooter
        self.setup = Setup(self.config, self.gov, self.detect, self.store.bump, demo)
        self.updater = Updater(self.config, self.store.bump, data / "updates", FROZEN and not demo)
        self.closing = False  # 要装新版了，让后台尽快退出
        self.token = secrets.token_urlsafe(24)
        self._seen = time.monotonic()

    def _folder(self, run_id: str) -> Path:
        """改动还没处理时看副本，否则看项目本身。"""
        run = self.engine.get(run_id)
        return self.engine._cwd(run)

    def _shooter(self, run_id: str, changed: list[str]) -> Any:
        """没有该看的网页就返回 None；否则返回一个真正去截图的函数。"""
        folder = self._folder(run_id)
        page = shots.choose(changed, preview.pages(folder))
        if not page:
            return None

        def go(dest: Path, cancel: threading.Event) -> tuple[list[dict[str, str]], str]:
            if shots.needs_build((folder / page).read_text(encoding="utf-8", errors="replace")):
                return [], f"{page} 要靠开发服务器编译才能显示，没有截图。"
            env = make("claude", self.config.get()).env()
            got = shots.take(self.preview.origin(run_id), page, dest, env, cancel)
            return got, page if got else "没截到图，审查者只看代码。"

        return go

    def image(self, path: str) -> tuple[bytes, str]:
        """界面显示截图和附件用；只给上传目录里的图片。"""
        roots, file = [(self.engine.data / d).resolve() for d in ("uploads", "library")], Path(path).resolve()
        if not any(file.is_relative_to(r) for r in roots) or file.suffix.lower() not in IMAGES or not file.is_file():
            raise KeyError
        return file.read_bytes(), mimetypes.guess_type(file.name)[0] or "image/png"

    def _root(self, scope: str) -> Path:
        """scope：run:<对话>、dir:<文件夹>，或 file（附件和资料库）。"""
        kind, _, value = scope.partition(":")
        if kind == "run":
            if not self.engine.get(value)["workspace"]:
                raise CannotShow("这个对话没有选文件夹")
            return self._folder(value)
        if kind == "dir" and Path(value).is_absolute() and Path(value).is_dir():
            return Path(value)
        raise CannotShow("文件夹不存在")

    def _find(self, scope: str, path: str) -> tuple[Path, Path]:
        """返回 (文件, 它所属的根)。"""
        if scope == "file":
            file = Path(path).resolve()
            for name in ("uploads", "library"):
                if file.is_relative_to((self.engine.data / name).resolve()):
                    return file, file.parent
            raise CannotShow("只能看附件和资料库里的文件")
        root = self._root(scope)
        # 模型给的常是副本里的完整路径，副本清理后换成项目里的同一个文件。
        trimmed = re.sub(r"^(?:file:/*)?.*?[\\/]worktrees[\\/][^\\/]+[\\/]", "", path) if "worktrees" in path else re.sub(r"^file:/*", "", path)
        return inside(root, trimmed), root.resolve()

    def view(self, scope: str, path: str, how: str, dark: bool) -> dict[str, Any]:
        file, root = self._find(scope, path)
        got = self.engine.viewer.show(file, root, how, dark)
        if "file" in got:
            got["url"] = self.preview.file_url(got.pop("file"), file.parent)
        return {**got, "path": file.relative_to(root).as_posix()}

    def pages(self, run_id: str) -> dict[str, Any]:
        run = self.engine.get(run_id)
        if not run["workspace"]:
            return {"origin": "", "pages": [], "copy": False}
        found = preview.pages(self._folder(run_id))
        changed = [f["file"] for t in run["turns"] for f in t["changed"]]
        found.sort(key=lambda p: not any(c == p or c.endswith("/" + p) for c in changed))  # 刚改过的排最前
        return {"origin": self.preview.origin(run_id), "pages": found, "copy": bool(run["tree"])}

    def busy(self) -> bool:
        return any(r["status"] == "running" for r in self.engine.summaries())

    def in_use(self) -> bool:
        """界面每 20 秒内必来取一次数据；45 秒没来就当窗口已经关了。"""
        return not self.closing and time.monotonic() - self._seen < 45 or self.busy()

    def state(self) -> dict[str, Any]:
        return {"rev": self.store.rev, "demo": self.demo, "edition": self.edition, "version": __version__,
                "config": self.config.get(), "bodies": self.gov.view(), "setup": self.setup.view(), "update": self.updater.view(), "runs": self.engine.summaries(),
                "models": self.store.kv_get("models") or {}, "skills": self.engine.skills.all(),
                "deepseek": {"key": self.engine.deepseek.has_key(), "note": self.engine.deepseek.note,
                             "balance": self.engine.deepseek.balance, "balance_at": self.engine.deepseek.balance_at}}

    def detect(self) -> None:
        refresh_path()
        self.gov.detect()
        self.engine.deepseek.read_balance()
        self.store.kv_set("models", models.catalog(self.config.get()))
        self.store.bump()

    def refresh_quota(self, older_than: float) -> None:
        """更新剩余额度和余额。都在后台做，界面收到变化会自己刷新。"""
        for name in BODIES:
            self.gov.refresh(name, older_than)

        def balance() -> None:
            if self.engine.deepseek.read_balance(older_than):
                self.store.bump()

        threading.Thread(target=balance, daemon=True).start()

    def keep_fresh(self) -> None:
        """界面开着时每 5 分钟更新一次；没人看就不查。"""
        while True:
            time.sleep(300)
            self.updater.tick()
            if self.in_use():
                self.refresh_quota(240)

    def exam(self) -> dict[str, Any]:
        if not self.engine.deepseek.has_key():
            raise Stop("先填 DeepSeek 的 API key")
        got = self.engine.deepseek.exam()
        for row in got["rows"]:
            self.store.add_call("deepseek", "exam", "", row["status"], row["seconds"], row["tokens_in"], row["tokens_out"])
        passed = got["right"] == got["total"]
        self.config.update({"workflow": {"router": "deepseek" if passed else "claude"}})
        self.store.bump()
        return {**got, "enabled": passed}

    def usage(self) -> dict[str, Any]:
        self.refresh_quota(60)  # 打开用量页时顺便更新
        now = time.time()
        return {"bodies": {b: {"h5": self.store.usage(b, now - 5 * 3600), "d7": self.store.usage(b, now - 7 * 86400)} for b in BODIES},
                "days": self.store.daily(now - 14 * 86400), "ratings": self.engine.ratings(),
                "live": self.engine.live(), "log": self.store.recent_calls(300),
                "deepseek": {"h5": self.store.usage("deepseek", now - 5 * 3600), "d7": self.store.usage("deepseek", now - 7 * 86400)}}

    def get(self, path: list[str], query: dict[str, str]) -> Any:
        if path == ["state"]:
            return self.state()
        if path == ["changes"]:
            self._seen = time.monotonic()
            since = int(query.get("since", 0))
            self.store.wait(since, 20)
            return self.state()
        if len(path) == 2 and path[0] == "runs":
            return self.engine.get(path[1])
        if len(path) == 3 and path[0] == "runs" and path[2] == "diff":
            return {"diff": self.engine.diff(path[1], query.get("turn", ""))}
        if len(path) == 3 and path[0] == "runs" and path[2] == "export":
            return {"text": self.engine.export(path[1])}
        if len(path) == 3 and path[0] == "runs" and path[2] == "preview":
            return self.pages(path[1])
        if path == ["tree"]:
            root = self._root(query.get("scope", ""))
            return {"root": str(root), "items": tree(root, query.get("path", ""))}
        if path == ["view"]:
            return self.view(query.get("scope", ""), query.get("path", ""), query.get("how", "auto"), query.get("dark") == "1")
        if path == ["search"]:
            return self.engine.search(query.get("q", ""))
        if path == ["library"]:
            return {"docs": self.engine.docs.all(), "items": self.engine.outputs()}
        if path == ["usage"]:
            return self.usage()
        raise KeyError

    def post(self, path: list[str], body: dict[str, Any]) -> Any:
        eng = self.engine
        if path == ["runs"]:
            return eng.create(str(body.get("mode", "")), str(body.get("text", "")), str(body.get("workspace") or ""),
                              body.get("options") or {}, body.get("files") or [])
        if len(path) == 3 and path[0] == "runs":
            run_id, action = path[1], path[2]
            if action == "plan":
                eng.decide_plan(run_id, body.get("approve") is True, str(body.get("note") or ""))
            elif action == "send":
                eng.send(run_id, str(body.get("mode", "")), str(body.get("text", "")), body.get("options") or {}, body.get("files") or [])
            elif action == "update":
                eng.update(run_id, body.get("title"), body.get("pinned"), body.get("workspace"))
            elif action == "rate":
                eng.rate(run_id, str(body.get("turn", "")), str(body.get("rating", "")))
            elif action == "unqueue":
                eng.unqueue(run_id, str(body.get("message", "")))
            elif action == "go-on":
                eng.go_on(run_id)
            elif action == "fork":
                return eng.fork(run_id)
            elif action in ("cancel", "apply", "branch", "discard", "delete", "flush"):
                getattr(eng, action)(run_id)
            else:
                raise KeyError
            return {"ok": True}
        if path == ["config"]:
            if any("command" in b for b in (body.get("bodies") or {}).values() if isinstance(b, dict)):
                raise ValueError("不支持修改 command")
            self.config.update(body)
            self.store.bump()
            return self.state()
        if path == ["detect"]:
            self.detect()
            return self.state()
        if path == ["deepseek"]:
            if body.get("exam") is True:
                return self.exam()
            if body.get("delete") is True:
                eng.deepseek.delete()
                self.config.update({"workflow": {"router": "claude"}})
            else:
                eng.deepseek.save(str(body.get("key", "")))
                self.refresh_quota(60)
            self.store.bump()
            return self.state()
        if len(path) == 3 and path[0] == "library":
            doc = eng.docs.get(path[1])
            if not doc:
                raise Stop("这份文档已经不在了")
            if path[2] == "delete":
                eng.docs.delete(path[1])
            elif path[2] == "open":
                desktop.open_file(Path(doc["path"]))
            else:
                raise KeyError
            return {"ok": True}
        if path == ["skills"]:
            name = str(body.get("name", "")).strip()
            eng.skills.delete(name) if body.get("delete") is True else eng.skills.save(name, str(body.get("text", "")))
            self.store.bump()
            return self.state()
        if len(path) == 3 and path[0] == "bodies" and path[1] in BODIES:
            if path[2] == "test":
                return eng.test_body(path[1])
            if path[2] == "wake":
                self.gov.wake(path[1])
                self.detect()
                return self.state()
        if len(path) == 2 and path[0] == "update":
            if path[1] == "check":
                self.updater.check()
            elif path[1] == "download":
                self.updater.download()
            elif path[1] == "install":
                if self.busy():
                    raise Stop("还有任务在跑，等它做完再更新")
                self.updater.install()
                self.closing = True
            else:
                raise KeyError
            return self.state()
        if len(path) == 3 and path[0] == "setup":
            if path[2] == "cancel":
                self.setup.cancel(path[1])
            else:
                self.setup.start(path[1], path[2])
            return self.state()
        if path == ["dictate"]:
            return {"ok": desktop.dictate()}
        if path == ["open-file"]:
            desktop.open_file(self._find(str(body.get("scope") or ""), str(body.get("path") or ""))[0])
            return {"ok": True}
        if path == ["open-url"]:
            return {"ok": desktop.open_external(str(body.get("url") or ""))}
        if path == ["pick-folder"]:
            return {"path": desktop.pick_folder(str(body.get("initial") or ""))}
        if path == ["workspace"]:
            folder = Path(str(body.get("path") or ""))
            if not folder.is_absolute() or not folder.is_dir():
                raise Stop("项目文件夹不存在")
            if body.get("init") is True:
                gitops.init_repo(folder)
            root = gitops.repo_root(folder)
            return {"path": str(folder), "git": bool(root), "root": str(root or "")}
        raise KeyError


def make_server(app: App, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "TriBody"

        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, value: Any) -> None:
            self._send(code, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            port_now = self.server.server_address[1]
            return self.headers.get("Host", "") in (f"127.0.0.1:{port_now}", f"localhost:{port_now}")

        def _handle(self, method: str) -> None:
            try:
                self._route(method)
            except (BrokenPipeError, ConnectionError):
                self.close_connection = True

        def _route(self, method: str) -> None:
            # 先读完请求体，否则提前返回错误时会污染同一连接上的下一个请求。
            raw = b""
            if method == "POST":
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    size = -1
                upload = self.path.split("?")[0] in UPLOADS
                if not 0 <= size <= (MAX_UPLOAD if upload else MAX_BODY):
                    self.close_connection = True
                    return self._json(413, {"error": "内容太长"})
                raw = self.rfile.read(size)
            if not self._host_ok():
                return self._json(403, {"error": "拒绝访问"})
            url = urlsplit(self.path)
            if url.path == "/health":
                return self._json(200, {"app": "tribody", "demo": app.demo, "version": __version__})
            if not url.path.startswith("/api/"):
                return self._static(url.path) if method == "GET" else self._json(404, {"error": "不存在"})
            if not secrets.compare_digest(self.headers.get("X-TriBody-Token", "").encode(), app.token.encode()):
                return self._json(403, {"error": "页面已过期，请刷新"})
            parts = [p for p in url.path[5:].split("/") if p]
            try:
                if method == "GET" and parts == ["image"]:
                    return self._send(200, *app.image(parse_qs(url.query).get("path", [""])[0]))
                if method == "GET":
                    value = app.get(parts, {k: v[0] for k, v in parse_qs(url.query).items()})
                elif url.path in UPLOADS:
                    name = unquote(self.headers.get("X-File-Name", ""))
                    value = app.engine.save_upload(name, raw) if parts == ["upload"] else app.engine.docs.add(name, raw)
                else:
                    body = json.loads(raw or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError("请求格式不对")
                    value = app.post(parts, body)
            except KeyError:
                return self._json(404, {"error": "不存在"})
            except (Stop, CannotShow, ValueError, gitops.GitError) as exc:
                return self._json(400, {"error": str(exc)})
            return self._json(200, value)

        def _static(self, path: str) -> None:
            file = (WEB / (path.lstrip("/") or "index.html")).resolve()
            if not file.is_relative_to(WEB) or not file.is_file():
                return self._json(404, {"error": "不存在"})
            data = file.read_bytes()
            if file.name == "index.html":
                data = data.replace(b"__TOKEN__", app.token.encode())
            kind = {".js": "text/javascript", ".svg": "image/svg+xml"}.get(file.suffix) or \
                mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            self._send(200, data, f"{kind}; charset=utf-8")

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        # Windows 上 SO_REUSEADDR 会让两个进程同时占一个端口，必须关掉。
        allow_reuse_address = False

        def server_bind(self) -> None:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    return Server(("127.0.0.1", port), Handler)


def start(app: App, port: int) -> ThreadingHTTPServer:
    server = make_server(app, port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=app.detect, daemon=True).start()
    threading.Thread(target=app.updater.tick, daemon=True).start()
    threading.Thread(target=app.keep_fresh, daemon=True).start()
    return server
