"""演练替身：按三个真实 CLI 的事件格式输出，不联网、不调用任何模型。

用法：python demo_cli.py claude|gpt|gemini [真实 CLI 的参数…]
环境变量 TRIBODY_FAKE_<体>=quota|auth|crash|hang|garbage 可以模拟故障。
"""

import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

GOOD = '''def split_bill(total, people):
    """平分账单，返回每人应付金额（分），余数由前几位各多付一分。"""
    if people <= 0:
        raise ValueError("人数必须大于 0")
    share, rest = divmod(total, people)
    return [share + 1 if i < rest else share for i in range(people)]
'''
BAD = '''def split_bill(total, people):
    """平分账单，返回每人应付金额（分）。"""
    return [total // people] * people
'''
PLAN = {
    "summary": "新增 bill.py，提供按分平摊账单的函数。",
    "steps": [{"title": "新建 bill.py", "detail": "实现 split_bill(total, people)，以分为单位计算。"},
              {"title": "处理除不尽", "detail": "余数由前几位各多付一分，保证总和不变。"}],
    "files": ["bill.py"], "acceptance": ["各人金额之和等于总额", "人数不大于 0 时报错"],
    "risks": [], "questions": [],
}


def respond(who, task, prompt):
    """返回 (正文, 结构化数据)。"""
    if task == "ping":
        return "OK", None
    if task == "route":
        said = prompt.split("用户说：")[-1].split("action 四选一")[0]
        action = "build" if re.search("写|做|改|加", said) else "chat"
        fresh = action == "build" and "项目文件夹：没有选" in prompt and "我项目" not in said
        return "", {"action": action, "target": "演练项目" if fresh else "", "who": "gemini" if "附上的文件" in prompt else "claude", "reason": "（演练）按关键词判断"}
    if task == "scout":
        return "（演练）项目里只有 README.md，没有现成的账单代码，可以直接新建 bill.py。", None
    if task in ("plan", "merge"):
        plan = dict(PLAN)
        if task == "merge":
            plan["differences"] = ["余数怎么分：甲主张前几位多付一分，乙主张最后一位补齐，采用甲，因为更平均。（演练）"]
        if "用户对计划的意见" in prompt:
            plan["summary"] += "（已按意见调整）"
        return "", plan
    if task == "build":
        Path("bill.py").write_text(BAD, encoding="utf-8")
        return "（演练）新建了 bill.py。没有运行测试。", None
    if task == "fix":
        Path("bill.py").write_text(GOOD, encoding="utf-8")
        return "（演练）余数和人数校验都已补上。", None
    if task == "review":
        if "divmod" in prompt:
            return "", {"verdict": "pass", "summary": "（演练）余数处理正确，没有发现新问题。", "findings": []}
        if who == "gpt":
            return "", {"verdict": "changes", "summary": "（演练）除不尽时会少收钱。", "findings": [
                {"severity": "blocker", "file": "bill.py", "line": 3,
                 "issue": "整除丢掉了余数：100 分 3 人平摊，总和只有 99 分。", "suggestion": "用 divmod 把余数分给前几位。"}]}
        return "", {"verdict": "changes", "summary": "（演练）缺少人数校验。", "findings": [
            {"severity": "major", "file": "bill.py", "line": 3,
             "issue": "people 为 0 时抛出 ZeroDivisionError，验收条件要求明确报错。", "suggestion": "先校验并抛出 ValueError。"}]}
    if task == "advise":
        return "", {"choice": "（演练）采用甲", "reason": "更平均", "risk": "", "next": "照做"}
    if task == "synth":
        return ("## 结论\n（演练）这是一段预设的综合结论，不是模型写的。\n\n## 共识\n三份回答都认为应该先小范围试行。\n\n"
                "## 分歧\n回答乙更看重成本，其余两份更看重速度。\n\n## 仍不确定\n真实结论需要接入模型后才有。"), None
    return f"（演练）这是 {who} 替身的预设回答，没有调用真实模型。", None


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    who, args = sys.argv[1], sys.argv[2:]
    if args[:2] == ["auth", "status"]:
        return print(json.dumps({"loggedIn": True}))
    if "/usage" in args:
        return print(json.dumps({"type": "result", "is_error": False, "result": "Current session: 30% used · resets Jan 1, 2099, 9pm\nCurrent week (all models): 12% used · resets Jan 1, 2099, 9pm"}))
    if args[:2] == ["login", "status"]:
        return None
    if args[:1] == ["usage"]:
        reset = "2099-01-01T00:00:00Z"
        return print(json.dumps({"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Gemini models", "buckets": [{"id": "gemini-weekly", "window": "weekly",
                                                   "remaining_fraction": 0.64, "reset_time": reset}]}]}}}))

    if args[:1] == ["models"]:
        return None  # 演练模式没有可选的模型

    prompt = sys.stdin.read()
    if who == "gemini":
        prompt = json.loads(prompt)["message"]["content"]
    session = str(uuid.uuid4())
    fault = os.environ.get(f"TRIBODY_FAKE_{who.upper()}", "")
    emit = lambda obj: print(json.dumps(obj, ensure_ascii=False), flush=True)
    pause = float(os.environ.get("TRIBODY_FAKE_DELAY", "0"))

    if fault == "crash":
        print("boom: 模拟崩溃", file=sys.stderr)
        sys.exit(3)
    if fault == "garbage":
        print("这不是 JSON")
        return None
    message = {"quota": "You've hit your usage limit", "auth": "Not logged in · Please run /login"}.get(fault, "")
    if who == "claude":
        emit({"type": "system", "subtype": "init", "session_id": session})
    elif who == "gpt":
        emit({"type": "thread.started", "thread_id": session})
        emit({"type": "turn.started"})
    else:
        emit({"event": "init", "conversation_id": session, "init": {}})
    if fault == "hang":
        time.sleep(600)
    if message:
        if who == "claude":
            emit({"type": "result", "subtype": "success", "is_error": True, "result": message, "session_id": session})
        elif who == "gpt":
            emit({"type": "turn.failed", "error": {"message": message}})
        else:
            emit({"event": "result", "result": {"status": "ERROR", "response": "", "error": message}})
        sys.exit(1)

    task = (re.search(r"\[TRIBODY:(\w+)\]", prompt) or [None, "answer"])[1]
    if who == "claude":
        emit({"type": "assistant", "session_id": session, "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "README.md"}}]}})
    elif who == "gpt":
        emit({"type": "item.started", "item": {"id": "1", "type": "command_execution", "command": "git diff --stat"}})
    time.sleep(pause)
    text, data = respond(who, task, prompt)
    body = text or json.dumps(data, ensure_ascii=False)
    if who == "claude":
        emit({"type": "assistant", "session_id": session, "message": {"content": [{"type": "text", "text": body}]}})
        done = {"type": "result", "subtype": "success", "is_error": False, "result": body, "session_id": session,
                "usage": {"input_tokens": 1200, "output_tokens": 300}}
        if data:
            done["structured_output"] = data
        emit(done)
    elif who == "gpt":
        emit({"type": "item.completed", "item": {"id": "2", "type": "agent_message", "text": body}})
        emit({"type": "turn.completed", "usage": {"input_tokens": 1100, "output_tokens": 250}})
    else:
        for piece in (body[:10], body[10:]):
            emit({"event": "step_update", "step_update": {"state": "ACTIVE", "step_type": "agent_response", "text_delta": piece}})
        done = {"conversation_id": session, "status": "SUCCESS", "response": body,
                "usage": {"input_tokens": 900, "output_tokens": 200}}
        if data:
            done["structured_output"] = data
        emit({"event": "result", "result": done})
    return None


if __name__ == "__main__":
    main()
