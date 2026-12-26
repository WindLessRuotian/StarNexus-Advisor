"""配置：默认值写在代码里，用户改动存 data/config.json。"""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BODIES = ("claude", "gpt", "gemini")
EDITION = "advisor"  # 填 advisor 时，不带参数启动就是顾问版
FROZEN = bool(getattr(sys, "frozen", False))  # 打包成 exe 后为真


def _home() -> Path:
    """数据放哪：源码运行放项目里；装好的程序放用户目录，升级和卸载都不会动它。"""
    if os.environ.get("TRIBODY_HOME"):
        return Path(os.environ["TRIBODY_HOME"]).resolve()
    if not FROZEN:
        return ROOT
    return Path(os.environ["LOCALAPPDATA"]) / ("StarNexus-Advisor" if EDITION == "advisor" else "StarNexus")


HOME = _home()


def helper(*args: str) -> list[str]:
    """另起一个自己的进程做小事；源码运行时要在 ROOT 下启动。"""
    if FROZEN:
        return [sys.executable, *args]
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):
        exe = exe[:-5] + ".exe"
    return [exe, "-X", "utf8", "-m", "tribody", *args]

DEFAULTS: dict[str, Any] = {
    "bodies": {
        # reserve_pct：已知剩余额度低于这个百分比就不再派活。
        # 三家统一用中等思考强度；agy 的强度写在模型名里，所以 effort 留空。
        # cap_5h：5 小时内最多调用几次，0 表示不限。
        "claude": {
            # via：cli 用自己的 Claude 订阅，agy 用反重力自带的 Claude 额度。
            "via": "cli",
            "enabled": True, "bin": "", "model": "claude-opus-5-6", "light_model": "", "saver_model": "claude-sonnet-5-6",
            "effort": "medium", "reserve_pct": 5, "cap_5h": 0, "idle_timeout_s": 900,
            # 关：主笔只能读写文件，命令由星枢代跑。开：用 Claude Code 的 auto 权限模式。
            "allow_commands": False,
        },
        "gpt": {
            "enabled": True, "bin": "", "model": "gpt-6.3-astra", "light_model": "", "saver_model": "gpt-6-luna",
            "effort": "medium", "reserve_pct": 10, "cap_5h": 0, "idle_timeout_s": 900,
        },
        "gemini": {
            "enabled": True, "bin": "", "model": "gemini-4-neon-medium", "light_model": "", "saver_model": "",
            "effort": "", "reserve_pct": 10, "cap_5h": 0, "idle_timeout_s": 240,
        },
    },
    # 每个角色按顺序找人，前一个不可用就换下一个。
    # 按特长排的：Claude 写代码；GPT 查逻辑、也能接手写；Gemini 通读项目、看图、核对需求。
    "roles": {
        "scout": ["gemini"],
        "plan": ["claude", "gpt", "gemini"],
        "build": ["claude", "gpt", "gemini"],
        "review": ["gpt", "gemini", "claude"],
        "synth": ["claude", "gpt", "gemini"],
        "answer": ["claude", "gpt", "gemini"],
        "route": ["claude", "gpt", "gemini"],
    },
    "workflow": {
        # 同时请这几位审查，各有各的检查重点（见 prompts.FOCUS）。缺席的由名单外的人按同样的重点补上。
        "review_panel": ["gpt", "gemini"],
        # 各自独立出一版方案，再由主笔合并。
        "planners": ["claude", "gpt"],
        "dual_plan": True,
        # 审查不过时返工几次；最后一次返工之后做最后审查，仍有意见就交给用户定。
        "max_rounds": 1,
        "approve_plan": True,
        "use_scout": True,
        # 改动涉及网页时，自动截图给审查者看。
        "screenshots": True,
        # “自动”模式由谁判断意图：claude 或 deepseek（后者要先填 key）。
        "router": "claude",
        # 自动判断时，简单的任务用省的型号（各家的 saver_model）。用户点名了模型就不换。
        "auto_light": True,
        # 填 claude 时，它不写代码，只在方案有分歧、最后审查仍有争议时出主意。留空表示不用顾问。
        "advisor": "",
        "step_timeout_s": 2700,
        "check_timeout_s": 900,
    },
    # 省额规则：剩余低于 low_pct 就少走步骤、小活换省的型号；低于 ask_pct，开发和会审先停下来问用户；
    # 一个任务用掉某家 task_pct 个百分点也会停下来问。再低于各家的 reserve_pct 就不派活了。
    "saver": {"on": True, "low_pct": 30, "ask_pct": 15, "task_pct": 40},
    # 默认不把 API key 传给 CLI，避免绕过订阅、悄悄按量计费。
    "pass_api_keys": False,
    # 安装版每 6 小时看一次有没有新版本。
    "update_check": True,
    "projects": {},
}

# 顾问版：策略参考 TriBody-Agents。Gemini 做中枢，GPT 执行，Claude 走反重力自带的额度，只在关键处请教。
ADVISOR: dict[str, Any] = {
    "bodies": {"claude": {"via": "agy", "model": "claude-opus-5-5-medium", "saver_model": "", "effort": "", "reserve_pct": 10, "cap_5h": 3, "idle_timeout_s": 240}},
    "roles": {"scout": ["gemini"], "plan": ["gemini", "gpt"], "build": ["gpt", "gemini"], "review": ["gemini", "gpt"], "synth": ["gemini", "gpt"],
              "answer": ["gemini", "gpt"], "route": ["gemini", "gpt"]},
    "workflow": {"planners": ["gemini", "gpt"], "review_panel": ["gemini"], "advisor": "claude"},
}


def data_dir() -> Path:
    override = os.environ.get("TRIBODY_DATA")
    path = Path(override).resolve() if override else HOME / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _changes(base: dict, new: dict) -> dict:
    """只留下和默认值不同的部分，这样以后默认分工调整时，没改过的设置会跟着更新。"""
    out = {}
    for key, value in new.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            inner = _changes(base[key], value)
            if inner:
                out[key] = inner
        elif key not in base or base[key] != value:
            out[key] = value
    return out


def _int(value: Any, low: int, high: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字")
    if not low <= int(value) <= high:
        raise ValueError(f"{name} 必须在 {low} 到 {high} 之间")
    return int(value)


def validate(cfg: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(cfg["update_check"], bool):
        raise ValueError("自动检查更新必须是开或关")
    for name in BODIES:
        body = cfg["bodies"][name]
        for key in ("enabled", "allow_commands"):
            if key in body and not isinstance(body[key], bool):
                raise ValueError(f"{name}.{key} 必须是开或关")
        for key in ("bin", "model", "light_model", "saver_model", "effort"):
            if not isinstance(body[key], str):
                raise ValueError(f"{name}.{key} 必须是文字")
        for key in ("model", "light_model", "saver_model", "effort"):
            # 这些值会成为命令行参数，不允许伪装成开关或夹带特殊字符。
            if body[key] and not all(c.isalnum() or c in "-._[]:/" for c in body[key]):
                raise ValueError(f"{name}.{key} 含有不支持的字符")
            if body[key].startswith("-"):
                raise ValueError(f"{name}.{key} 不能以 - 开头")
        body["reserve_pct"] = _int(body["reserve_pct"], 0, 100, "保留额度")
        body["cap_5h"] = _int(body["cap_5h"], 0, 10000, "5 小时调用上限")
        body["idle_timeout_s"] = _int(body["idle_timeout_s"], 5, 7200, "无响应超时")
    for role, chain in list(cfg["roles"].items()) + [(k, cfg["workflow"][k]) for k in ("review_panel", "planners")]:
        if not isinstance(chain, list) or any(b not in BODIES for b in chain):
            raise ValueError(f"{role} 只能填 {', '.join(BODIES)}")
    saver = cfg["saver"]
    if not isinstance(saver["on"], bool):
        raise ValueError("省额规则必须是开或关")
    for key, label in (("low_pct", "开始省着用"), ("ask_pct", "先问我"), ("task_pct", "单个任务上限")):
        saver[key] = _int(saver[key], 0, 100, label)
    if saver["ask_pct"] > saver["low_pct"]:
        raise ValueError("“先问我”的百分比不能高于“开始省着用”的")
    flow = cfg["workflow"]
    if cfg["bodies"]["claude"]["via"] not in ("cli", "agy"):
        raise ValueError("Claude 的来源只能是 cli 或 agy")
    if flow["advisor"] not in ("", *BODIES):
        raise ValueError("顾问只能填三家之一")
    if flow["router"] not in ("claude", "deepseek"):
        raise ValueError("意图判断只能选 claude 或 deepseek")
    flow["max_rounds"] = _int(flow["max_rounds"], 0, 5, "返工轮数")
    flow["step_timeout_s"] = _int(flow["step_timeout_s"], 10, 86400, "单步超时")
    flow["check_timeout_s"] = _int(flow["check_timeout_s"], 5, 86400, "检查超时")
    return cfg


class Config:
    def __init__(self, path: Path | None = None, overrides: dict | None = None, profile: dict | None = None):
        self._base = _merge(DEFAULTS, profile or {})  # 这个版本的默认值；用户改过的存在文件里
        self.path = path or data_dir() / "config.json"
        self._lock = threading.Lock()
        saved: dict[str, Any] = {}
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        self._data = validate(_merge(_merge(self._base, saved), overrides or {}))

    def get(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        unknown = set(patch) - set(DEFAULTS)
        if unknown:
            raise ValueError(f"未知配置项：{', '.join(sorted(unknown))}")
        with self._lock:
            new = validate(_merge(self._data, patch))
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(_changes(self._base, new), ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            self._data = new
            return copy.deepcopy(new)
