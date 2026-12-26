"""一眼就能看懂的请求：整句话就是“打开某个网页”。不问模型，立刻打开。

只认整句匹配，稍微复杂一点（“打开 github 看看有没有类似项目”）就交给模型判断。
"""

from __future__ import annotations

import re

SITES = {
    "github": "https://github.com", "git hub": "https://github.com", "百度": "https://www.baidu.com", "必应": "https://www.bing.com",
    "谷歌": "https://www.google.com", "google": "https://www.google.com", "b站": "https://www.bilibili.com", "哔哩哔哩": "https://www.bilibili.com",
    "bilibili": "https://www.bilibili.com", "知乎": "https://www.zhihu.com", "youtube": "https://www.youtube.com", "油管": "https://www.youtube.com",
    "chatgpt": "https://chatgpt.com", "claude": "https://claude.ai", "gemini": "https://gemini.google.com", "npm": "https://www.npmjs.com",
    "pypi": "https://pypi.org", "mdn": "https://developer.mozilla.org", "维基百科": "https://zh.wikipedia.org", "stackoverflow": "https://stackoverflow.com",
    "stack overflow": "https://stackoverflow.com", "掘金": "https://juejin.cn", "csdn": "https://www.csdn.net", "gitee": "https://gitee.com", "码云": "https://gitee.com",
}
_ASK = re.compile(r"^(?:请|麻烦|劳烦)?你?(?:帮我|给我|替我|帮忙|我想|我要|能不能|可以)?(?:打开|访问|浏览|进入|去|上|看看|看一下|open|go to)(?:一下|下)?\s*(.+?)$", re.I)
_TAIL = re.compile(r"(?:的)?\s*(?:官方网站|官方网页|官网|网站|网页|网址|首页|主页|页面)?\s*(?:吧|呗|吗|好吗|谢谢)?[。.!！?？~\s]*$")
_URL = re.compile(r"^https?://\S+$", re.I)
_DOMAIN = re.compile(r"^(?:localhost|127\.0\.0\.1|(?:[a-z0-9-]+\.)+(?:com|cn|org|net|io|dev|ai|app|co|me|tv|edu|gov|xyz|top|site|tech|info|cc))(?::\d{2,5})?(?:/\S*)?$", re.I)


def page(text: str) -> str | None:
    text = text.strip()
    match = _ASK.match(text)
    target = match[1].strip() if match else text
    if _URL.match(target):
        return target
    if not match:
        return None
    name = _TAIL.sub("", target).strip(" 「」“”\"'")
    if name.lower() in SITES:
        return SITES[name.lower()]
    if _DOMAIN.match(name):
        return ("http://" if name.startswith(("localhost", "127.")) else "https://") + name
    return None
