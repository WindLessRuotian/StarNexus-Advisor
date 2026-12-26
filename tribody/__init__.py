"""星枢：让 Claude、GPT、Gemini 分工协作的桌面工作台。"""

import sys
from pathlib import Path

__version__ = "0.7.0"  # 前两位手动改；打包时第三位换成构建号
if getattr(sys, "frozen", False):
    __version__ = (Path(sys._MEIPASS) / "version.txt").read_text(encoding="utf-8").strip()
