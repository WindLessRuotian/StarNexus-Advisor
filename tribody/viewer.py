"""右侧栏的文件查看：文件树，以及把各种格式变成浏览器能显示的样子。

浏览器自己会显示 PDF 和图片；代码、Markdown、LaTeX、Word 用 pandoc 排成网页；
PPT 和旧版 Office 用 WPS 转成 PDF。转换结果按文件内容的时间和大小缓存。
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import shutil
import subprocess
import threading
import zipfile
from pathlib import Path
from typing import Any

from . import documents
from .bodies import IMAGES
from .process import NO_WINDOW

MAX_TEXT = 2_000_000
MAX_COLOR = 400_000  # 再大就不上色，免得等
HIDDEN = {".git", "__pycache__", ".DS_Store"}
OFFICE = {".doc": "word", ".docx": "word", ".wps": "word", ".rtf": "word", ".xls": "excel", ".xlsx": "excel", ".xlsm": "excel", ".et": "excel",
          ".ppt": "ppt", ".pptx": "ppt", ".dps": "ppt"}
# 排版显示的格式 → pandoc 的读取器
RICH = {".md": "gfm+tex_math_dollars", ".markdown": "gfm+tex_math_dollars", ".tex": "latex", ".latex": "latex", ".docx": "docx", ".odt": "odt",
        ".rtf": "rtf", ".epub": "epub", ".ipynb": "ipynb", ".rst": "rst", ".org": "org", ".typ": "typst"}
SOURCE_TOO = (".md", ".markdown", ".tex", ".latex", ".rst", ".org", ".typ", ".csv", ".tsv", ".svg", ".ipynb")
LANG = {"py": "python", "pyw": "python", "js": "javascript", "mjs": "javascript", "cjs": "javascript", "jsx": "javascriptreact", "ts": "typescript", "tsx": "typescript",
        "html": "html", "htm": "html", "vue": "html", "svelte": "html", "css": "css", "scss": "scss", "less": "less", "json": "json", "jsonl": "json", "yaml": "yaml", "yml": "yaml",
        "toml": "toml", "ini": "ini", "cfg": "ini", "conf": "ini", "sh": "bash", "bash": "bash", "zsh": "zsh", "ps1": "powershell", "psm1": "powershell",
        "bat": "dosbat", "cmd": "dosbat", "c": "c", "h": "c", "cpp": "cpp", "cc": "cpp", "cxx": "cpp", "hpp": "cpp", "cs": "cs", "java": "java", "kt": "kotlin",
        "go": "go", "rs": "rust", "rb": "ruby", "php": "php", "sql": "sql", "r": "r", "m": "matlab", "jl": "julia", "lua": "lua", "pl": "perl", "swift": "swift",
        "scala": "scala", "tex": "latex", "latex": "latex", "sty": "latex", "cls": "latex", "bib": "bibtex", "xml": "xml", "svg": "xml", "md": "markdown", "markdown": "markdown",
        "diff": "diff", "patch": "diff", "cmake": "cmake", "gradle": "groovy", "dart": "dart", "ex": "elixir", "hs": "haskell", "v": "verilog", "f90": "fortranfree", "asm": "nasm"}
NAMES = {"dockerfile": "dockerfile", "makefile": "makefile", "cmakelists.txt": "cmake"}

STYLE = """:root{color-scheme:%(scheme)s}body{margin:0;padding:18px 22px;background:%(bg)s;color:%(ink)s;font:15px/1.75 "Segoe UI","Microsoft YaHei UI",sans-serif;overflow-wrap:anywhere}
main{max-width:820px;margin:0 auto}body.code{padding:10px 0}body.code main{max-width:none}h1{font-size:1.6em}h2{font-size:1.32em}h3{font-size:1.12em}h1,h2,h3,h4{line-height:1.35;margin:1.4em 0 .5em}
img{max-width:100%%;height:auto}a{color:%(link)s}table{border-collapse:collapse;margin:1em 0}th,td{border:1px solid %(line)s;padding:5px 11px;text-align:left}
pre,code{font-family:"Cascadia Code",Consolas,"Microsoft YaHei UI",monospace;font-size:13px;font-variant-ligatures:none}:not(pre)>code{background:%(soft)s;border-radius:4px;padding:1px 5px}
pre{background:%(soft)s;border-radius:8px;padding:12px 14px;overflow:auto;line-height:1.55}body.code pre{background:none;border-radius:0;padding:0;margin:0;overflow:visible}
blockquote{margin:1em 0;padding-left:14px;border-left:3px solid %(line)s;color:%(dim)s}.abstract{margin:1em 2em;color:%(dim)s}math{font-size:1.08em}math[display=block]{margin:1em 0;padding:.3em 0;overflow-x:auto;overflow-y:hidden}*{scrollbar-width:thin}
#title-block-header{text-align:center}.author,.date{color:%(dim)s}body.code .sourceCode{overflow:visible;background:none!important}body.code pre.numberSource{margin-left:3.6em;padding-left:12px;border-left:1px solid %(line)s}pre.numberSource code>span>a:first-child{text-decoration:none}pre.numberSource code>span>a:first-child::before{color:%(dim)s!important;background:none!important}"""
LIGHT = {"scheme": "light", "bg": "#f6f8fb", "ink": "#1d1d1c", "link": "#2f62cc", "line": "#d8d8d4", "soft": "#efefec", "dim": "#6a6a66"}
DARK = {"scheme": "dark", "bg": "#0a0e16", "ink": "#e4eaf4", "link": "#82a8f7", "line": "#263145", "soft": "#141b29", "dim": "#8f9db3"}


LINK, LINK_OUT = '<a href="http', '<a target="_blank" rel="noreferrer noopener" href="http'  # 外部链接交给系统浏览器


class CannotShow(Exception):
    """可以直接给用户看的原因。"""


def tree(root: Path, rel: str) -> list[dict[str, Any]]:
    folder = inside(root, rel)
    if not folder.is_dir():
        raise CannotShow("文件夹不存在")
    out = []
    for item in os.scandir(folder):
        if item.name in HIDDEN:
            continue
        try:
            is_dir = item.is_dir()
            out.append({"name": item.name, "dir": is_dir, "size": 0 if is_dir else item.stat().st_size})
        except OSError:
            continue
    out.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return out[:3000]


def inside(root: Path, rel: str) -> Path:
    root = root.resolve()
    path = (root / rel).resolve()
    if not path.is_relative_to(root):
        raise CannotShow("只能看所选文件夹里的文件")
    return path


def read_text(path: Path) -> tuple[str, bool]:
    with path.open("rb") as fh:
        raw = fh.read(MAX_TEXT + 1)
    cut, raw = len(raw) > MAX_TEXT, raw[:MAX_TEXT]
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace"), cut
    if b"\0" in raw[:8192]:
        raise CannotShow("这是二进制文件，看不了内容")
    try:
        return raw.decode("utf-8-sig"), cut
    except UnicodeDecodeError as exc:
        # 只差结尾几个字节，是截断造成的，不是编码不对。
        if cut and exc.start > len(raw) - 4:
            return raw[:exc.start].decode("utf-8-sig"), cut
        return raw.decode("gb18030", errors="replace"), cut


def _inline_tex(path: Path, root: Path, depth: int = 0) -> str:
    r"""把 \input、\include 的子文件并进来，只认项目文件夹以内的。"""
    text, _ = read_text(path)
    if depth > 6:
        return text

    def swap(match: re.Match) -> str:
        name = match[1].strip()
        for option in (name, name + ".tex"):
            try:
                child = inside(root, str((path.parent / option).resolve()))
            except CannotShow:
                continue
            if child.is_file():
                return _inline_tex(child, root, depth + 1)
        return match[0]

    return re.sub(r"(?<!\\)\\(?:input|include|subfile)\{([^}]+)\}", swap, text)


def _number_equations(text: str) -> str:
    r"""给公式编号，并把 \eqref、\ref 换成编号；pandoc 自己不做这件事，会显示成 [eq:1]。"""
    labels: dict[str, int] = {}
    count = 0

    def one(match: re.Match) -> str:
        nonlocal count
        env, body = match[1], match[2]
        # 矩阵之类的嵌套环境里也有换行，拆开会拆错，整体当一个公式。
        rows = [body] if env == "equation" or r"\begin{" in body else re.split(r"(?<!\\)\\\\(?:\[[^\]]*\])?", body)
        out = []
        for row in rows:
            tags = re.findall(r"\\label\{([^}]+)\}", row)
            row = re.sub(r"\\label\{[^}]+\}", "", row)
            if row.strip() and not re.search(r"\\(?:nonumber|notag)\b", row):
                count += 1
                labels.update(dict.fromkeys(tags, count))
                row = f"{row.rstrip()}\\qquad({count})\n"
            out.append(re.sub(r"\\(?:nonumber|notag)\b", "", row))
        return f"\\begin{{{env}}}" + "\\\\".join(out) + f"\\end{{{env}}}"

    text = re.sub(r"\\begin\{(equation|align|gather)\}(.*?)\\end\{\1\}", one, text, flags=re.S)
    text = re.sub(r"\\eqref\{([^}]+)\}", lambda m: f"({labels[m[1]]})" if m[1] in labels else m[0], text)
    return re.sub(r"\\(?:c|C|auto)?ref\{([^}]+)\}", lambda m: str(labels[m[1]]) if m[1] in labels else m[0], text)


class Viewer:
    def __init__(self, cache: Path):
        self.cache = cache
        self._office = threading.Lock()  # WPS 一次只转一个

    def _cached(self, path: Path, extra: str, suffix: str) -> Path:
        st = path.stat()
        self.cache.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(f"{path}|{st.st_mtime_ns}|{st.st_size}|{extra}".encode()).hexdigest()[:32]
        return self.cache / f"{key}{suffix}"

    # —— 转换 ——
    def office_pdf(self, path: Path) -> Path:
        kind = OFFICE.get(path.suffix.lower())
        out = self._cached(path, "pdf", ".pdf")
        if out.is_file():
            return out
        if not kind or os.name != "nt":
            raise CannotShow("这种格式转不了")
        with self._office:
            if out.is_file():
                return out
            # 复制一份再转：WPS 会在原文件旁边放临时锁文件，也可能正被用户打开着。
            work = self.cache / f"{out.stem}-in{path.suffix.lower()}"
            part = out.with_name(out.stem + "-part.pdf")
            shutil.copyfile(path, work)
            try:
                done = subprocess.run(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(Path(__file__).with_name("convert.ps1")),
                                       "-Kind", kind, "-In", str(work), "-Out", str(part)], capture_output=True, timeout=90, creationflags=NO_WINDOW)
                if done.returncode == 3:
                    raise CannotShow("需要 WPS 或微软 Office 才能显示这种格式")
                if done.returncode or not part.is_file():
                    raise CannotShow("WPS 没能打开这个文件，可能已损坏或加了密码")
                os.replace(part, out)
            except subprocess.TimeoutExpired as exc:
                raise CannotShow("转换超过 90 秒，已放弃。可以用系统程序打开") from exc
            finally:
                for junk in (work, part):
                    try:
                        junk.unlink(missing_ok=True)
                    except OSError:
                        pass
        return out

    @staticmethod
    def _pandoc(args: list[str], text: str | None, cwd: Path) -> str:
        exe = shutil.which("pandoc")
        if not exe:
            raise CannotShow("没有安装 pandoc")
        try:
            # --sandbox：文档里的指令读不到别的文件，也不能上网。
            done = subprocess.run([exe, "--sandbox", "-t", "html5", *args], input=text.encode("utf-8") if text is not None else None, cwd=str(cwd),
                                  capture_output=True, timeout=40, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired as exc:
            raise CannotShow("排版超时") from exc
        if done.returncode:
            raise CannotShow("排版失败：" + done.stderr.decode("utf-8", "replace").strip()[:300])
        return done.stdout.decode("utf-8", "replace").replace("\r\n", "\n")  # Windows 版 pandoc 输出 CRLF

    def _page(self, body: str, dark: bool, code: bool, css: str = "") -> str:
        look = STYLE % (DARK if dark else LIGHT)
        return (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><style>{css}\n{look}</style>'
                f'<body class="{"code" if code else "doc"}"><main>{body.replace(LINK, LINK_OUT)}</main></body></html>')

    def rich(self, path: Path, root: Path, dark: bool) -> Path:
        out = self._cached(path, f"rich4{dark}{root}", ".html")
        # LaTeX 会引用别的文件，主文件没变内容也可能变了，不用缓存。
        kind = path.suffix.lower()
        if out.is_file() and RICH[kind] != "latex":
            return out
        args = ["-f", RICH[kind], "--mathml", "--syntax-highlighting", "breezeDark" if dark else "tango", "-s", "--template", str(self._template())]
        if kind in (".docx", ".odt", ".epub", ".ipynb"):
            html = self._pandoc([*args, "--embed-resources", str(path)], None, path.parent)
        else:
            text = _number_equations(_inline_tex(path, root)) if RICH[kind] == "latex" else read_text(path)[0]
            if RICH[kind] == "latex":
                args.append("--number-sections")
                for name in re.findall(r"\\(?:bibliography|addbibresource)\{([^}]+)\}", text):
                    for one in name.split(","):
                        try:
                            bib = inside(root, str((path.parent / (one.strip().removesuffix(".bib") + ".bib")).resolve()))
                        except CannotShow:
                            continue
                        if bib.is_file():
                            args += ["--bibliography", str(bib)]
                if "--bibliography" in args:
                    args.append("--citeproc")
            html = self._pandoc(args, text, path.parent)
        css, _, body = html.partition("<!--body-->")
        out.write_text(self._page(body, dark, False, css), encoding="utf-8", newline="\n")
        return out

    def code(self, path: Path, dark: bool) -> tuple[Path, bool]:
        """返回 (网页, 有没有截断)。"""
        text, cut = read_text(path)
        out = self._cached(path, f"code5{dark}", ".html")
        if out.is_file():
            return out, cut
        lang = NAMES.get(path.name.lower()) or LANG.get(path.suffix.lower().lstrip("."), "")
        html = ""
        if len(text) <= MAX_COLOR:
            fence = "`" * max(3, 1 + max((len(m) for m in re.findall(r"`+", text)), default=0))
            try:
                html = self._pandoc(["-f", "markdown", "--syntax-highlighting", "breezeDark" if dark else "tango", "-s", "--template", str(self._template())],
                                    f"{fence}{{.{lang or 'default'} .numberLines}}\n{text}\n{fence}\n", path.parent)
            except CannotShow:
                pass  # 没有 pandoc 也要能看，只是不上色
        if not html:
            safe = text.replace("&", "&amp;").replace("<", "&lt;")
            html = f'<!--body--><pre style="padding:0 16px">{safe}</pre>'
        css, _, body = html.partition("<!--body-->")
        out.write_text(self._page(body, dark, True, css), encoding="utf-8", newline="\n")
        return out, cut

    def _template(self) -> Path:
        self.cache.mkdir(parents=True, exist_ok=True)
        path = self.cache / "page.template"
        if not path.is_file():
            path.write_text("$if(highlighting-css)$$highlighting-css$$endif$<!--body-->$if(title)$<header id=\"title-block-header\"><h1>$title$</h1>$for(author)$"
                            "<p class=\"author\">$author$</p>$endfor$$if(date)$<p class=\"date\">$date$</p>$endif$</header>$endif$"
                            "$if(abstract)$<div class=\"abstract\">$abstract$</div>$endif$$body$", encoding="utf-8")
        return path

    # —— 总入口 ——
    def show(self, path: Path, root: Path, how: str, dark: bool) -> dict[str, Any]:
        """how：auto 自动，source 看源码，exact 按原样（转 PDF）。返回里 file 是要显示的文件，由服务端换成网址。"""
        if not path.is_file():
            raise CannotShow("文件不存在")
        kind = path.suffix.lower()
        base = {"name": path.name, "size": path.stat().st_size, "modes": [], "note": ""}
        if kind in OFFICE and kind not in (".doc", ".wps", ".ppt", ".pptx", ".dps", ".xls", ".et"):
            base["modes"] = ["auto", "exact"]
        elif kind in SOURCE_TOO:
            base["modes"] = ["auto", "source"]
        if how == "source" and kind in SOURCE_TOO:
            page, cut = self.code(path, dark)
            return {**base, "kind": "html", "file": page, "note": "文件太大，只显示了前面一部分" if cut else ""}
        if how == "exact" or (kind in OFFICE and not base["modes"]):
            return {**base, "kind": "pdf", "file": self.office_pdf(path)}
        if kind == ".pdf":
            return {**base, "kind": "pdf", "file": path}
        if kind in (*IMAGES, ".bmp", ".ico", ".svg", ".avif"):
            return {**base, "kind": "image", "file": path}
        if kind in (".mp4", ".webm", ".mp3", ".wav", ".ogg", ".m4a", ".mov"):
            return {**base, "kind": "media", "file": path}
        if kind in (".xlsx", ".xlsm"):
            try:
                with zipfile.ZipFile(path) as book:
                    sheets = documents.sheets(book)
            except Exception as exc:  # 损坏的表格会从解析器里抛出各种错误，结果都一样：打不开
                raise CannotShow("表格读不出来，可能已损坏或加了密码") from exc
            return {**base, "kind": "table", "sheets": [{"name": n, "rows": r[:1000], "more": len(r) > 1000} for n, r in sheets]}
        if kind in (".csv", ".tsv"):
            text, cut = read_text(path)
            rows = list(csv.reader(io.StringIO(text), delimiter="\t" if kind == ".tsv" else ";" if text[:2000].count(";") > text[:2000].count(",") else ","))
            return {**base, "kind": "table", "sheets": [{"name": "", "rows": rows[:1000], "more": cut or len(rows) > 1000}]}
        if kind in RICH:
            try:
                return {**base, "kind": "html", "file": self.rich(path, root, dark)}
            except CannotShow as exc:
                if kind not in SOURCE_TOO:
                    raise
                page, _ = self.code(path, dark)
                return {**base, "kind": "html", "file": page, "note": f"{exc}，先显示源码"}
        page, cut = self.code(path, dark)
        return {**base, "kind": "html", "file": page, "note": "文件太大，只显示了前面一部分" if cut else ""}
