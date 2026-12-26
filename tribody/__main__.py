"""命令行入口：python -m tribody [app|serve|doctor] [--demo]"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from .bodies import LABELS, demo_command, make
from .config import ADVISOR, BODIES, EDITION, FROZEN, HOME, ROOT, Config, data_dir

INSTALL = {
    "claude": ("irm https://claude.ai/install.ps1 | iex", "claude  （打开后按提示登录订阅账号；用 npm 装的写成 claude.cmd）"),
    "gpt": ("npm.cmd install -g @openai/codex", "codex.cmd login"),
    "gemini": ("irm https://antigravity.google/cli/install.ps1 | iex", "agy  （打开后用 Google 账号登录）"),
}


def alert(text: str) -> None:
    """用 start.cmd 启动时没有控制台，只能弹窗告诉用户。"""
    if sys.stderr:
        print(text, file=sys.stderr)
    elif os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "星枢", 0x10)


def health(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as res:
            info = json.load(res)
        return info if info.get("app") == "tribody" else None
    except (OSError, ValueError):
        return None


def demo_setup() -> tuple[Path, dict]:
    data = HOME / "data-demo"
    project = data / "示例项目"
    if not (project / ".git").exists():
        project.mkdir(parents=True, exist_ok=True)
        (project / "README.md").write_text("# 示例项目\n\n演练模式用的空项目，可以随意改。\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    overrides = {"bodies": {b: {"command": demo_command(b)} for b in BODIES}, "projects": {str(project): {"at": 0}}}
    os.environ.setdefault("TRIBODY_FAKE_DELAY", "1.5")
    return data, overrides


def advisor_setup() -> tuple[Path, dict]:
    """顾问版有自己的数据目录。第一次用时沿用主版本里已经找到的程序路径和 DeepSeek key。"""
    main, data = data_dir(), HOME / "data-advisor"
    if not (data / "config.json").exists():  # 打包版的外壳会先建好这个文件夹
        data.mkdir(parents=True, exist_ok=True)
        saved = json.loads((main / "config.json").read_text(encoding="utf-8")) if (main / "config.json").exists() else {}
        bins = {b: {"bin": saved.get("bodies", {}).get(b, {}).get("bin", "")} for b in ("gpt", "gemini")}
        bins["claude"] = dict(bins["gemini"])  # 都是 agy
        first = {"bodies": bins}
        if (main / "deepseek.key").exists():
            shutil.copyfile(main / "deepseek.key", data / "deepseek.key")  # 仍是加密的
            first["workflow"] = {"router": "deepseek"}
        (data / "config.json").write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")
    return data, {}


def doctor(advisor: bool) -> int:
    config = (Config(advisor_setup()[0] / "config.json", profile=ADVISOR) if advisor else Config()).get()
    bad = 0
    for name in BODIES:
        body = make(name, config)
        cmd = body.command()
        install, login = INSTALL["gemini" if config["bodies"][name].get("via") == "agy" else name]
        print(f"\n{LABELS[name]}")
        if not cmd:
            bad += 1
            print(f"  未安装。在 PowerShell 里运行：{install}\n  然后登录：{login}")
            continue
        version = body._query("--version")
        print(f"  程序：{' '.join(cmd)}\n  版本：{(version.stdout.strip() if version else '') or '读取失败'}")
        state = body.login_state()
        if state is not True:
            bad += 1
        print({True: "  登录：正常", False: f"  登录：未登录。运行：{login}",
               None: f"  登录：查不到状态。先运行一次：{login}"}[state])
        for q in body.read_quota():
            print(f"  额度：{q['window']} 剩 {q['left_pct']}%")
    print("\n三家都已就绪。" if not bad else f"\n还有 {bad} 家没就绪。缺一两家也能用，任务会自动改派。")
    return 1 if bad else 0


def main() -> int:
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["pick-folder"]:
        from .desktop import pick_window
        pick_window((sys.argv[2:] or [""])[0])
        return 0
    if sys.argv[1:2] == ["demo-cli"]:
        from . import demo_cli
        del sys.argv[1]
        demo_cli.main()
        return 0
    if FROZEN and os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)  # 不让子进程错用打包在里面的 DLL
    parser = argparse.ArgumentParser(prog="tribody", description="星枢：Claude、GPT、Gemini 协作工作台")
    parser.add_argument("command", nargs="?", default="app", choices=["app", "serve", "host", "doctor"],
                        help="app 打开桌面窗口；serve 只起服务；host 由安装版的外壳调用，没人用就退出；doctor 检查三个 CLI")
    parser.add_argument("--demo", action="store_true", help="演练模式：用内置替身走完整流程，不调用模型")
    parser.add_argument("--advisor", action="store_true", default=EDITION == "advisor", help="顾问版：Claude 用反重力自带的额度，只当顾问；对话和设置单独存放")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    if args.command == "doctor":
        return doctor(args.advisor)

    from . import desktop, server, update  # 延后导入，doctor 不需要它们

    port = args.port or (8778 if args.demo else 8779 if args.advisor else 8777)
    data, overrides = demo_setup() if args.demo else advisor_setup() if args.advisor else (data_dir(), {})
    url = f"http://127.0.0.1:{port}/"
    if health(port):
        if args.command == "app":
            desktop.open_window(url, data / "window")
        else:
            print(f"已经在运行：{url}")
        return 0
    try:
        if FROZEN and not args.demo:
            update.backup(data)
        app = server.App(data, args.demo, overrides, ADVISOR if args.advisor else None)
        srv = server.start(app, port)
    except OSError as exc:
        alert(f"端口 {port} 用不了：{exc}。可以加 --port 换一个。")
        return 1
    print(f"星枢已启动：{url}")
    try:
        window = desktop.open_window(url, data / "window") if args.command == "app" else None
        # 桌面模式：窗口关了、界面不再来取数据、也没有任务在跑，才退出。
        while args.command == "serve" or (window and window.poll() is None) or app.in_use():
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        app.setup.close()
        app.engine.shutdown()
        srv.shutdown()
        app.preview.close()
        app.store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
