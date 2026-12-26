"""可选模型清单。能从本机 CLI 查到的就查，查不到用配置里的那个。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .bodies import make

EFFORTS = ["low", "medium", "high", "xhigh", "max"]
# Claude Code 没有列模型的命令，这里是 2026-12 的在用型号；设置里可以手填别的。
CLAUDE = [("claude-opus-5-6", "Opus 5.6"), ("claude-sonnet-5-6", "Sonnet 5.6"), ("claude-fable-5-2", "Fable 5.2"),
          ("claude-opus-5-5", "Opus 5.5")]


def split_effort(slug: str) -> tuple[str, str]:
    """agy 把思考强度写在模型名末尾：gemini-4-neon-medium。"""
    base, _, tail = slug.rpartition("-")
    return (base, tail) if base and tail in EFFORTS else (slug, "")


def _codex() -> list[dict[str, Any]]:
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8"))["models"]
        return [{"id": m["slug"], "label": m.get("display_name") or m["slug"],
                 "efforts": [x["effort"] for x in m.get("supported_reasoning_levels") or [] if x["effort"] in EFFORTS]}
                for m in items if m.get("visibility") == "list"]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def by_slug(config: dict[str, Any], body: str) -> bool:
    """这家的思考强度是不是写在模型名里（走 agy 的都是）。"""
    return body == "gemini" or config["bodies"][body].get("via") == "agy"


def _agy(config: dict[str, Any], prefix: str = "gemini-") -> list[dict[str, Any]]:
    res = make("gemini", config)._query("models")
    found: dict[str, dict[str, Any]] = {}
    for line in (res.stdout if res and res.returncode == 0 else "").splitlines():
        slug, _, label = line.partition("\t")
        if not slug.startswith(prefix):
            continue
        base, effort = split_effort(slug.strip())
        item = found.setdefault(base, {"id": base, "label": label.split(" (")[0].strip() if effort else label.strip(), "efforts": []})
        if effort:
            item["efforts"].append(effort)
    for item in found.values():
        item["efforts"].sort(key=EFFORTS.index)
    return list(found.values())


def catalog(config: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    own = _agy(config, "claude-") if by_slug(config, "claude") else [{"id": i, "label": n, "efforts": EFFORTS} for i, n in CLAUDE]
    out = {"claude": own, "gpt": _codex(), "gemini": _agy(config)}
    for name, items in out.items():
        current = split_effort(config["bodies"][name]["model"])[0] if by_slug(config, name) else config["bodies"][name]["model"]
        if current and not any(m["id"] == current for m in items):
            items.insert(0, {"id": current, "label": current, "efforts": EFFORTS})
    return out


def quick(config: dict[str, Any], body: str) -> None:
    """只做个小判断时用低思考强度。"""
    override(config, body, "", "low")


def thrift(config: dict[str, Any], body: str) -> None:
    """额度偏低时的小活：有省的型号就换，没有就降思考强度。"""
    cheap = config["bodies"][body]["saver_model"]
    override(config, body, cheap, "" if cheap else "low")


def override(config: dict[str, Any], body: str, model: str, effort: str) -> None:
    """把对话里临时选的模型写进这一次用的配置副本。"""
    cfg = config["bodies"][body]
    if by_slug(config, body):
        base, old = split_effort(model or cfg["model"])
        level = effort or old
        cfg["model"], cfg["effort"] = f"{base}-{level}" if level else base, ""
    else:
        cfg["model"], cfg["effort"] = model or cfg["model"], effort or cfg["effort"]
    if model:
        cfg["light_model"] = ""
