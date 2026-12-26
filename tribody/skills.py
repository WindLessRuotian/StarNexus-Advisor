"""技能：可复用的提示词，存成 data/skills/<名字>.md，在输入框里用 /名字 调用。"""

from __future__ import annotations

import re
from pathlib import Path

STARTERS = {
    "查错": "找出下面内容里真正会造成后果的错误。每条写清位置、触发情形和改法，没有问题就直说，不要凑数。",
    "写测试": "为指定的代码补测试。先看现有测试的写法并沿用，覆盖正常情况、边界和出错路径，不改动被测代码。",
    "讲明白": "用通俗的话解释，先给一句话结论，再讲原理，最后举一个具体例子。",
}
_NAME = re.compile(r"^[^\s/\\:*?\"<>|.][^\s/\\:*?\"<>|]{0,39}$")


class Skills:
    def __init__(self, folder: Path):
        self.folder = folder
        if not folder.exists():
            folder.mkdir(parents=True)
            for name, text in STARTERS.items():
                self.save(name, text)

    def _path(self, name: str) -> Path:
        if not _NAME.match(name):
            raise ValueError("技能名不能有空格和 / \\ : * ? \" < > |，最长 40 个字")
        return self.folder / f"{name}.md"

    def all(self) -> list[dict[str, str]]:
        return [{"name": p.stem, "text": p.read_text(encoding="utf-8")} for p in sorted(self.folder.glob("*.md"))]

    def save(self, name: str, text: str) -> None:
        if not text.strip():
            raise ValueError("技能内容不能为空")
        self._path(name).write_text(text.strip() + "\n", encoding="utf-8")

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)

    def expand(self, text: str) -> str:
        match = re.match(r"/(\S+)\s*", text)
        if not match or not _NAME.match(match[1]):
            return text
        path = self._path(match[1])
        if not path.is_file():
            return text
        return f"{path.read_text(encoding='utf-8').strip()}\n\n{text[match.end():]}".strip()
