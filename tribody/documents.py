"""文档：把 Word、Excel、PPT 和非 UTF-8 文本的文字提出来，三家都能读；以及资料库的存取。

PDF 和图片三家能直接看，不处理。只用标准库，读的是文件里的文字，不执行宏。
"""

from __future__ import annotations

import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree

from .bodies import IMAGES
from .store import Store

PLAIN = (".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml", ".log", ".ini", ".srt", ".html", ".htm", ".css", ".js", ".ts", ".py")
OLD = {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx", ".wps": "docx", ".et": "xlsx", ".dps": "pptx"}
MAX_PART = 60_000_000   # 单个部件解压后的上限，防压缩炸弹
MAX_TEXT = 2_000_000
MAX_ROWS = 5000


def _part(book: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    try:
        info = book.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_PART:
        raise ValueError("文件太大")
    return ElementTree.fromstring(book.read(info))


def _tag(node: ElementTree.Element) -> str:
    return node.tag.rsplit("}", 1)[-1]


def _words(node: ElementTree.Element) -> str:
    out = []
    for item in node.iter():
        kind = _tag(item)
        if kind == "t":
            out.append(item.text or "")
        elif kind in ("tab",):
            out.append("\t")
        elif kind in ("br", "cr"):
            out.append("\n")
    return "".join(out)


def _docx(book: zipfile.ZipFile) -> str:
    root = _part(book, "word/document.xml")
    body = next((n for n in root.iter() if _tag(n) == "body"), None) if root is not None else None
    out = []
    for block in body if body is not None else []:
        if _tag(block) == "p":
            out.append(_words(block))
        elif _tag(block) == "tbl":
            for row in (n for n in block.iter() if _tag(n) == "tr"):
                out.append("| " + " | ".join(_words(c).strip().replace("\n", " ") for c in row if _tag(c) == "tc") + " |")
        elif _tag(block) == "sdt":
            out += [_words(p) for p in block.iter() if _tag(p) == "p"]
    return "\n".join(out)


def _pptx(book: zipfile.ZipFile) -> str:
    slides = sorted((n for n in book.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.search(r"\d+", n)[0]))
    out = []
    for i, name in enumerate(slides, 1):
        root = _part(book, name)
        out.append(f"## 第 {i} 页\n" + "\n".join(filter(str.strip, (_words(p) for p in root.iter() if p.tag.endswith("/drawingml/2006/main}p")))))
    return "\n\n".join(out)


def sheets(book: zipfile.ZipFile) -> list[tuple[str, list[list[str]]]]:
    shared_root = _part(book, "xl/sharedStrings.xml")
    shared = [_words(n) for n in shared_root if _tag(n) == "si"] if shared_root is not None else []
    rels_root = _part(book, "xl/_rels/workbook.xml.rels")
    rels = {n.get("Id"): n.get("Target", "") for n in rels_root} if rels_root is not None else {}
    out = []
    for sheet in (n for n in _part(book, "xl/workbook.xml").iter() if _tag(n) == "sheet"):
        target = rels.get(next((v for k, v in sheet.attrib.items() if k.endswith("}id")), ""), "")
        root = _part(book, target.lstrip("/") if target.startswith("/") else f"xl/{target}")
        rows = []
        for row in (n for n in root.iter() if _tag(n) == "row") if root is not None else []:
            if len(rows) >= MAX_ROWS:
                rows.append([f"（后面还有，只取了前 {MAX_ROWS} 行）"])
                break
            cells: list[str] = []
            for cell in (c for c in row if _tag(c) == "c"):
                letters = re.match(r"[A-Z]+", cell.get("r") or "")
                if letters:  # 空单元格在文件里会被省略，按列号补齐
                    col = 0
                    for ch in letters[0]:
                        col = col * 26 + ord(ch) - 64
                    cells += [""] * min(col - 1 - len(cells), 200)
                value = next((n.text or "" for n in cell if _tag(n) == "v"), "")
                if cell.get("t") == "s" and value.isdigit() and int(value) < len(shared):
                    value = shared[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = _words(cell)
                cells.append(value.replace("\n", " "))
            rows.append(cells)
        out.append((sheet.get("name") or "", rows))
    return out


def _xlsx(book: zipfile.ZipFile) -> str:
    return "\n\n".join(f"## 工作表：{name}\n" + "\n".join("\t".join(r) for r in rows) for name, rows in sheets(book))


def text_of(path: Path) -> tuple[str, str]:
    """返回 (提出来的文字, 给用户的提醒)。不需要提取时两个都是空。"""
    kind = path.suffix.lower()
    if kind in OLD:
        return "", f"{path.name} 是旧格式，读不了内容，请另存为 {OLD[kind]} 再添加"
    if kind in (".docx", ".pptx", ".xlsx", ".xlsm"):
        try:
            with zipfile.ZipFile(path) as book:
                text = {".docx": _docx, ".pptx": _pptx}.get(kind, _xlsx)(book)
        except (zipfile.BadZipFile, ElementTree.ParseError, ValueError, KeyError, AttributeError, TypeError, RuntimeError, OSError):
            return "", f"{path.name} 的内容读不出来，可能已损坏或加了密码"
        return (text[:MAX_TEXT], "") if text.strip() else ("", f"{path.name} 里没有文字，可能全是图片")
    if kind in PLAIN and path.stat().st_size <= MAX_PART:
        raw = path.read_bytes()
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:  # 国内老文件常是 GBK，模型的读文件工具会读成乱码
            return raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "gb18030", errors="replace")[:MAX_TEXT], ""
    return "", ""


def keep(folder: Path, name: str, content: bytes, to_pdf: Callable[[Path], Path] | None = None) -> dict[str, Any]:
    """存一个文件到新文件夹，需要时在旁边放一份文字版。"""
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(". ")[-80:] or "附件"
    folder.mkdir(parents=True)
    path = folder / safe
    path.write_bytes(content)
    text, note = text_of(path)
    side = folder / f"{safe}.text.md"
    if text:
        side.write_text(text, encoding="utf-8")
    elif path.suffix.lower() in OLD and to_pdf:
        try:  # 旧格式转成 PDF，三家都能读
            side = folder / f"{safe}.text.pdf"
            shutil.copyfile(to_pdf(path), side)
            text, note = "pdf", ""
        except Exception:  # 没装 WPS 或文件损坏，保留原来的提醒
            text = ""
    return {"name": safe, "path": str(path), "image": path.suffix.lower() in IMAGES, "text": str(side) if text else "", "note": note, "size": len(content)}


class Library:
    def __init__(self, folder: Path, store: Store, to_pdf: Callable[[Path], Path] | None = None):
        self.folder, self.store, self.to_pdf = folder, store, to_pdf
        self._lock = threading.Lock()  # 一次拖进来多个文件时会同时上传

    def all(self) -> list[dict[str, Any]]:
        return self.store.kv_get("library") or []

    def add(self, name: str, content: bytes) -> dict[str, Any]:
        doc_id = uuid.uuid4().hex[:10]
        doc = {"id": doc_id, "at": time.time(), **keep(self.folder / doc_id, name, content, self.to_pdf)}
        with self._lock:
            self.store.kv_set("library", [doc, *self.all()])
        self.store.bump()
        return doc

    def get(self, doc_id: str) -> dict[str, Any] | None:
        return next((d for d in self.all() if d["id"] == doc_id), None)

    def delete(self, doc_id: str) -> None:
        if self.get(doc_id):
            shutil.rmtree(self.folder / doc_id, ignore_errors=True)
            with self._lock:
                self.store.kv_set("library", [d for d in self.all() if d["id"] != doc_id])
            self.store.bump()
