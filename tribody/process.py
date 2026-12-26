"""启动一个 CLI、逐行读输出，并保证卡死或取消时整棵进程树都会结束。"""

from __future__ import annotations

import os
import queue
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class ProcResult:
    code: int | None
    stderr: str
    ended: str  # exit | idle | timeout | cancelled
    seconds: float


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def run_stream(
    argv: list[str] | str,
    cwd: Path,
    stdin_text: str,
    on_line: Callable[[str], None],
    env: dict[str, str],
    cancel: threading.Event,
    idle_timeout: float,
    total_timeout: float,
    shell: bool = False,
    merge_stderr: bool = False,
) -> ProcResult:
    start = time.monotonic()
    proc = subprocess.Popen(
        argv, cwd=str(cwd), env=env, shell=shell,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        creationflags=NO_WINDOW, start_new_session=os.name != "nt",
    )
    lines: queue.Queue[str | None] = queue.Queue()
    err_tail: deque[str] = deque(maxlen=60)

    def feed() -> None:
        try:
            proc.stdin.write(stdin_text.encode("utf-8"))
            proc.stdin.close()
        except OSError:
            pass  # 进程提前退出，原因由退出码和 stderr 说明

    def read_out() -> None:
        for raw in proc.stdout:
            lines.put(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
        lines.put(None)

    def read_err() -> None:
        for raw in proc.stderr:
            err_tail.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))

    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=read_out, daemon=True)]
    if not merge_stderr:
        threads.append(threading.Thread(target=read_err, daemon=True))
    for t in threads:
        t.start()

    ended = "exit"
    last = time.monotonic()
    try:
        while True:
            now = time.monotonic()
            if cancel.is_set():
                ended = "cancelled"
            elif now - start > total_timeout:
                ended = "timeout"
            elif now - last > idle_timeout:
                ended = "idle"
            if ended != "exit":
                break
            try:
                line = lines.get(timeout=0.2)
            except queue.Empty:
                # 主进程退了但孙进程还攥着管道时，不无限等。
                if proc.poll() is not None and now - last > 5:
                    break
                continue
            if line is None:
                break
            last = time.monotonic()
            on_line(line)
        if ended == "exit":
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
    finally:
        kill_tree(proc)
    # 读线程结束后才能关管道；孙进程仍攥着管道时跳过，交给系统回收。
    for thread, pipe in zip(threads[1:], (proc.stdout, proc.stderr)):
        thread.join(timeout=2)
        if not thread.is_alive():
            pipe.close()
    return ProcResult(proc.returncode, "\n".join(err_tail), ended, time.monotonic() - start)
