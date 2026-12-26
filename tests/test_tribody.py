"""用替身 CLI 走真实的进程、git 和 HTTP 路径；不联网，不调用模型。"""

import hashlib
import http.client
import http.server
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from tribody import desktop, gitops, intent, prompts, router, shots, viewer
from tribody.bodies import make, parse_reset, tool_line, Body, Claude, Codex, Gemini, Result, classify, demo_command, extract_json
from tribody import setup, update
from tribody.process import NO_WINDOW
from tribody.config import ADVISOR, BODIES, DEFAULTS, Config
from tribody.engine import Stop
from tribody.server import App, make_server
from tribody.viewer import CannotShow


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "项目 a&b"
        self.repo.mkdir()
        sh(self.repo, "init", "-q")
        sh(self.repo, "config", "user.name", "t")
        sh(self.repo, "config", "user.email", "t@t")
        (self.repo / "README.md").write_text("hello\n", encoding="utf-8")
        sh(self.repo, "add", "-A")
        sh(self.repo, "commit", "-qm", "init")
        data = self.tmp / "data"
        data.mkdir()
        self.app = App(data, True, {"bodies": {b: {"command": demo_command(b)} for b in BODIES}})
        self.eng = self.app.engine
        self.addCleanup(self.app.store.close)
        self.addCleanup(self.eng.shutdown)

    def fake(self, **faults):
        patch = mock.patch.dict(os.environ, {f"TRIBODY_FAKE_{k.upper()}": str(v) for k, v in faults.items()})
        patch.start()
        self.addCleanup(patch.stop)

    def wait(self, run_id, *status, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            run = self.eng.get(run_id)
            if run["status"] in status and run["turns"][-1]["status"] not in ("failed", "cancelled"):
                return {**run, **{k: run["turns"][-1][k] for k in ("steps", "verdict", "result", "sources", "error")}, "files": run["changed"]}
            if run["status"] == "idle" and run["turns"][-1]["status"] in ("failed", "cancelled"):
                self.fail(f"{run['turns'][-1]['status']}: {run['turns'][-1]['error']}")
            time.sleep(0.05)
        self.fail(f"超时，停在 {run['status']}")

    def build(self, **options):
        return self.eng.create("build", "写一个平分账单的函数", str(self.repo), {"approve_plan": False, **options})["id"]


class BuildFlow(Base):
    def test_full_loop_then_apply(self):
        (self.repo / "README.md").write_text("改了没提交\n", encoding="utf-8")
        (self.repo / "note.txt").write_text("没跟踪\n", encoding="utf-8")
        before = sh(self.repo, "status", "--porcelain")
        rid = self.build(approve_plan=True, check="git --version")
        self.wait(rid, "waiting_plan")
        self.eng.decide_plan(rid, False, "再简单点")
        end = time.time() + 30
        while "已按意见调整" not in ((self.eng.get(rid)["plan"] or {}).get("summary", "")) and time.time() < end:
            time.sleep(0.05)
        self.wait(rid, "waiting_plan")
        self.eng.decide_plan(rid, True)
        run = self.wait(rid, "ready")

        self.assertEqual(run["verdict"], "pass")
        self.assertEqual([f["file"] for f in run["files"]], ["bill.py"], "用户未提交的改动不该算进来")
        roles = [s["role"] for s in run["steps"]]
        self.assertEqual(roles, ["scout", "draft", "draft", "plan", "user", "plan", "build", "check", "review", "review", "build", "check", "review", "review"])
        self.assertEqual({s["body"] for s in run["steps"] if s["role"] == "review"}, {"gemini", "gpt"})
        self.assertFalse((self.repo / "bill.py").exists(), "拍板前原项目不能被动")
        self.assertEqual(sh(self.repo, "status", "--porcelain"), before)

        self.eng.apply(rid)
        self.assertIn("divmod", (self.repo / "bill.py").read_text(encoding="utf-8"))
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "改了没提交\n")
        self.assertFalse(Path(run["tree"]).exists())
        self.assertIn("divmod", self.eng.diff(rid), "清理后仍能看改动")
        with self.assertRaises(Stop):
            self.eng.apply(rid)

    def test_one_reviewer_missing_still_gets_an_independent_review(self):
        self.fake(gemini="quota")
        run = self.wait(self.build(), "ready")
        self.assertEqual(run["verdict"], "pass")
        self.assertIn("gpt", {s["body"] for s in run["steps"] if s["role"] == "review" and s["status"] == "done"})
        self.assertEqual(self.app.gov.blocked("gemini")[0], "cooling")
        self.assertEqual(self.app.store.calls_since("gemini", 0), 1, "冷却后不该再打扰 Gemini")

    def test_same_vendor_is_not_reported_as_independent(self):
        self.fake(gpt="auth", gemini="crash")
        run = self.wait(self.build(), "ready")
        self.assertEqual(run["verdict"], "same_vendor")
        self.assertEqual(self.app.gov.blocked("gpt")[0], "login")

    def test_writer_never_reviews_itself_when_the_others_are_fine(self):
        run = self.wait(self.build(), "ready")
        self.assertNotIn(run["builder"], {s["body"] for s in run["steps"] if s["role"] == "review"})

    def test_each_seat_keeps_its_focus_even_when_someone_else_fills_it(self):
        self.fake(gpt="quota")
        run = self.wait(self.build(), "ready")
        first = {s["title"]: s["body"] for s in run["steps"] if s["role"] == "review" and "最后" not in s["title"]}
        self.assertEqual(first, {"逻辑审查": "claude", "需求审查": "gemini"})
        self.assertEqual(run["verdict"], "pass")

    def test_two_independent_plans_are_merged(self):
        run = self.wait(self.build(), "ready")
        self.assertEqual({s["body"] for s in run["steps"] if s["role"] == "draft"}, {"claude", "gpt"})
        self.assertTrue(run["plan"]["differences"])
        single = self.wait(self.eng.create("build", "写函数", str(self.repo), {"approve_plan": False, "dual_plan": False})["id"], "ready")
        self.assertNotIn("draft", [s["role"] for s in single["steps"]])

    def test_gpt_takes_over_when_claude_is_down(self):
        self.fake(claude="quota")
        run = self.wait(self.build(), "ready")
        self.assertEqual(run["builder"], "gpt")
        self.assertEqual(run["verdict"], "pass")
        self.assertIn("gemini", {s["body"] for s in run["steps"] if s["role"] == "review" and s["status"] == "done"})

    def test_failing_check_is_never_a_pass(self):
        run = self.wait(self.build(check="git no-such-command"), "ready")
        self.assertEqual(run["verdict"], "open_issues")
        self.assertEqual(sum(s["title"] == "返工" for s in run["steps"]), 1)
        self.assertEqual([s["title"] for s in run["steps"] if s["role"] == "review"],
                         ["逻辑审查", "需求审查", "最后审查 · 逻辑", "最后审查 · 需求"], "返工一次后直接最后审查")

    def test_check_leftovers_are_not_in_the_diff(self):
        run = self.wait(self.build(check="echo x> leftover.txt"), "ready")
        self.assertEqual([f["file"] for f in run["files"]], ["bill.py"])

    def test_conflict_leaves_project_untouched_and_branch_works(self):
        rid = self.build()
        run = self.wait(rid, "ready")
        (self.repo / "bill.py").write_text("我自己写的\n", encoding="utf-8")
        with self.assertRaises(Stop):
            self.eng.apply(rid)
        self.assertEqual((self.repo / "bill.py").read_text(encoding="utf-8"), "我自己写的\n")
        name = self.eng.branch(rid)
        self.assertIn("divmod", sh(self.repo, "show", f"{name}:bill.py"))
        self.assertFalse(Path(run["tree"]).exists())

    def test_followup_then_discard(self):
        rid = self.build()
        self.wait(rid, "ready")
        self.eng.send(rid, "build", "加注释")
        run = self.wait(rid, "ready")
        self.assertEqual([len(t["changed"]) for t in run["turns"]], [0, 1], "改动只算在最新一轮")
        self.assertEqual(run["steps"][0]["title"], "继续改")
        self.eng.discard(rid)
        self.assertFalse((self.repo / "bill.py").exists())
        self.assertEqual(sh(self.repo, "worktree", "list").count("\n"), 1)

    def test_cancel_kills_the_process(self):
        self.fake(delay=60)
        rid = self.build()
        time.sleep(1.5)
        start = time.time()
        self.eng.cancel(rid)
        while self.eng.get(rid)["status"] == "running" and time.time() - start < 10:
            time.sleep(0.05)
        run = self.eng.get(rid)
        self.assertEqual((run["status"], run["turns"][-1]["status"], run["tree"]), ("idle", "cancelled", None))
        self.assertLess(time.time() - start, 8)

    def test_hang_is_cut_off(self):
        self.app.config.update({"bodies": {"gemini": {"idle_timeout_s": 5}}})
        self.fake(gemini="hang")
        run = self.wait(self.build(), "ready")
        self.assertEqual(run["steps"][0]["status"], "skipped")
        self.assertIn("卡住", run["steps"][0]["notes"][0])

    def test_subfolder_and_empty_repo(self):
        fresh = self.tmp / "fresh"
        (fresh / "sub").mkdir(parents=True)
        sh(fresh, "init", "-q")
        (fresh / "sub/a.txt").write_text("a", encoding="utf-8")
        rid = self.eng.create("build", "写函数", str(fresh / "sub"), {"approve_plan": False})["id"]
        self.assertEqual([f["file"] for f in self.wait(rid, "ready")["files"]], ["sub/bill.py"])
        self.eng.apply(rid)
        self.assertTrue((fresh / "sub/bill.py").exists())

    def test_restart_marks_running_as_interrupted(self):
        run = self.eng.get(self.build(approve_plan=True))
        self.wait(run["id"], "waiting_plan")
        from tribody.engine import Engine
        again = Engine(self.app.config, self.app.store, self.app.gov, self.tmp / "data")
        self.assertEqual(again.get(run["id"])["turns"][-1]["status"], "interrupted")


class Git(Base):
    def test_crlf_project_roundtrip(self):
        sh(self.repo, "config", "core.autocrlf", "true")
        (self.repo / "w.txt").write_bytes(b"a\r\nb\r\n")
        base = gitops.snapshot(self.repo)
        tree = self.tmp / "tree"
        gitops.add_worktree(self.repo, tree, base)
        (tree / "w.txt").write_bytes(b"a\r\nB\r\n")
        gitops.commit_all(tree, "x")
        gitops.apply_patch(self.repo, gitops.diff_bytes(tree, base))
        self.assertEqual((self.repo / "w.txt").read_bytes(), b"a\r\nB\r\n")
        gitops.remove_worktree(self.repo, tree)

    def test_restore_reverts_a_reader_that_writes(self):
        base = gitops.snapshot(self.repo)
        tree = self.tmp / "tree"
        gitops.add_worktree(self.repo, tree, base)
        (tree / "README.md").write_text("偷偷改", encoding="utf-8")
        (tree / "new.txt").write_text("x", encoding="utf-8")
        self.assertTrue(gitops.restore(tree, base))
        self.assertFalse((tree / "new.txt").exists())
        self.assertFalse(gitops.restore(tree, base))


class Chat(Base):
    def test_council_is_anonymous(self):
        seen = []
        real = prompts.synth
        with mock.patch.object(prompts, "synth", side_effect=lambda q, a: seen.append(a) or real(q, a)):
            run = self.wait(self.eng.create("council", "选哪个")["id"], "idle")
        self.assertEqual({t for t, _ in seen[0]}, set("甲乙丙"))
        self.assertEqual(set(run["sources"].values()), set(BODIES))
        self.assertIn("结论", run["result"])

    def test_council_of_one_says_so(self):
        self.fake(gpt="crash", gemini="garbage")
        run = self.wait(self.eng.create("council", "选哪个")["id"], "idle")
        self.assertEqual(run["verdict"], "alone")

    def test_solo_followup_resumes_session(self):
        rid = self.eng.create("solo", "你好", options={"body": "gpt"})["id"]
        first = self.wait(rid, "idle")
        with mock.patch.object(Codex, "args", autospec=True, side_effect=Codex.args) as args:
            self.eng.send(rid, "solo", "继续", {"body": "gpt"})
            self.wait(rid, "idle")
        self.assertEqual(args.call_args.args[3], first["sessions"]["gpt"]["id"])

    def test_cap_stops_dispatch(self):
        self.app.config.update({"bodies": {"gemini": {"cap_5h": 1}}})
        self.wait(self.eng.create("solo", "你好", options={"body": "gemini"})["id"], "idle")
        self.assertEqual(self.app.gov.blocked("gemini")[0], "cap")


class Conversation(Base):
    def ask(self, rid, mode, text, status="idle", **options):
        self.eng.send(rid, mode, text, {"approve_plan": False, **options})
        return self.wait(rid, status)

    def prompts_seen(self):
        seen = []
        real = Body.run
        patch = mock.patch.object(Body, "run", autospec=True, side_effect=lambda b, p, *a, **k: seen.append((b.name, p, k)) or real(b, p, *a, **k))
        patch.start()
        self.addCleanup(patch.stop)
        return seen

    def test_switching_model_carries_the_history(self):
        seen = self.prompts_seen()
        rid = self.eng.create("solo", "我最喜欢的数字是 42", options={"body": "claude"})["id"]
        self.wait(rid, "idle")
        self.ask(rid, "solo", "是多少？", body="gemini")
        self.assertIn("42", seen[-1][1])
        self.ask(rid, "solo", "再说一次", body="claude")
        self.assertIsNotNone(seen[-1][2]["session"], "回到 Claude 应续上它的会话")
        self.assertIn("是多少", seen[-1][1], "要补上它没看到的那一轮")
        self.assertNotIn("喜欢的数字", seen[-1][1], "它自己见过的不用重复")
        self.assertIn("助手（Gemini）", seen[-1][1])

    def test_chat_then_build_then_chat_keeps_pending_change(self):
        rid = self.eng.create("solo", "你好", str(self.repo))["id"]
        self.wait(rid, "idle")
        self.ask(rid, "build", "写函数", "ready")
        run = self.ask(rid, "solo", "为什么这么改？", "ready")
        self.assertEqual(run["turns"][-1]["mode"], "solo")
        self.eng.apply(rid)
        run = self.eng.get(rid)
        self.assertEqual((run["status"], run["turns"][1]["outcome"]), ("idle", "applied"))
        self.assertIn("divmod", self.eng.diff(rid, run["turns"][1]["id"]))
        self.assertTrue((self.repo / "bill.py").exists())

    def test_messages_sent_while_busy_are_queued(self):
        self.fake(delay=1)
        rid = self.eng.create("solo", "第一句")["id"]
        self.eng.send(rid, "solo", "第二句")
        self.eng.send(rid, "solo", "不要了")
        self.eng.unqueue(rid, self.eng.get(rid)["queue"][1]["id"])
        end = time.time() + 20
        while time.time() < end and [t["status"] for t in self.eng.get(rid)["turns"]] != ["done", "done"]:
            time.sleep(0.05)
        run = self.eng.get(rid)
        self.assertEqual([t["text"] for t in run["turns"]], ["第一句", "第二句"])
        self.assertEqual(run["queue"], [])

    def test_stop_keeps_the_queue_for_the_user(self):
        self.fake(delay=30)
        rid = self.eng.create("solo", "第一句")["id"]
        self.eng.send(rid, "solo", "第二句")
        self.eng.cancel(rid)
        end = time.time() + 10
        while self.eng.get(rid)["status"] == "running" and time.time() < end:
            time.sleep(0.05)
        run = self.eng.get(rid)
        self.assertEqual((len(run["turns"]), len(run["queue"])), (1, 1))

    def test_typing_during_plan_revises_it(self):
        rid = self.build(approve_plan=True)
        self.wait(rid, "waiting_plan")
        self.eng.send(rid, "build", "再简单点")
        end = time.time() + 20
        while time.time() < end and "已按意见调整" not in (self.eng.get(rid)["plan"] or {}).get("summary", ""):
            time.sleep(0.05)
        self.assertEqual(len(self.wait(rid, "waiting_plan")["turns"]), 1)

    def test_model_override_is_for_this_message_only(self):
        rid = self.eng.create("solo", "hi", options={"body": "gemini", "model": "gemini-helium", "effort": "high"})["id"]
        self.assertEqual(self.wait(rid, "idle")["steps"][0]["model"], "gemini-helium-high")
        self.assertEqual(self.app.config.get()["bodies"]["gemini"]["model"], DEFAULTS["bodies"]["gemini"]["model"])
        with self.assertRaises(ValueError):
            self.eng.create("solo", "hi", options={"body": "gpt", "model": "--yolo"})

    def test_attachments(self):
        seen = self.prompts_seen()
        up = self.eng.save_upload("../../图 1.PNG", b"x")
        self.assertTrue(Path(up["path"]).is_relative_to(self.tmp / "data" / "uploads"))
        rid = self.eng.create("solo", "看图", options={"body": "gpt"}, files=[up])["id"]
        self.wait(rid, "idle")
        self.assertIn(up["path"], seen[-1][1])
        with self.assertRaises(Stop):
            self.eng.create("solo", "看", files=[{"path": str(self.repo / "README.md")}])

    def test_panel_shows_live_work_and_the_log(self):
        self.fake(delay=2)
        rid = self.eng.create("solo", "你好", options={"body": "gemini"})["id"]
        time.sleep(1)
        self.assertEqual([(x["run"], x["body"], x["step"]) for x in self.app.usage()["live"]], [(rid, "gemini", "回答")])
        self.wait(rid, "idle")
        now = self.app.usage()
        self.assertEqual((now["live"], now["log"][0]["body"], now["log"][0]["role"], now["log"][0]["run"]), ([], "gemini", "answer", rid))

    def test_skill_search_library_export_fork_rate(self):
        seen = self.prompts_seen()
        self.eng.skills.save("口诀", "用押韵的方式回答")
        rid = self.eng.create("solo", "/口诀 天气", str(self.repo))["id"]
        self.wait(rid, "idle")
        self.assertIn("用押韵的方式回答\n\n天气", seen[-1][1])
        self.assertEqual(self.eng.get(rid)["turns"][0]["text"], "/口诀 天气")
        self.ask(rid, "build", "写函数", "ready")
        self.assertEqual([x["kind"] for x in self.eng.outputs()], ["change"])
        self.assertEqual(self.eng.search("天气")[0]["id"], rid)
        self.assertIn("天气", self.eng.export(rid))
        self.eng.rate(rid, self.eng.get(rid)["turns"][0]["id"], "good")
        self.assertEqual(self.eng.ratings()["claude"]["good"], 1)
        child = self.eng.fork(rid)
        self.assertEqual(self.eng.ratings()["claude"]["good"], 1, "派生后不重复计数")
        self.assertEqual((child["parent"], child["status"], child["tree"]), (rid, "idle", None))
        self.assertIn("天气", self.ask(child["id"], "solo", "继续")["turns"][0]["text"])
        self.assertIn("天气", seen[-1][1])
        with self.assertRaises(Stop):
            self.eng.delete(rid)
        with self.assertRaises(ValueError):
            self.eng.skills.save("../x", "a")


class Adapters(unittest.TestCase):
    def test_read_only_flags(self):
        cfg = DEFAULTS["bodies"]
        claude = Claude(cfg["claude"]).args(False, "opus", None, None)
        self.assertNotIn("Bash", " ".join(claude))
        self.assertNotIn("acceptEdits", claude)
        self.assertIn("read-only", Codex(cfg["gpt"]).args(False, "", None, None))
        self.assertIn("write_file(*)", " ".join(Gemini(cfg["gemini"]).args(False, "", None, None)))
        self.assertNotIn("--mode", Gemini(cfg["gemini"]).args(False, "", None, None))
        self.assertNotIn("--dangerously-skip-permissions", " ".join(
            sum((c(cfg[n]).args(True, "", None, None) for c, n in ((Claude, "claude"), (Codex, "gpt"), (Gemini, "gemini"))), [])))

    def test_codex_resume_keeps_sandbox_before_subcommand(self):
        args = Codex(DEFAULTS["bodies"]["gpt"]).args(True, "", "abc", None)
        self.assertLess(args.index("--sandbox"), args.index("resume"))
        self.assertEqual(args[-3:], ["resume", "abc", "-"])

    def test_real_not_logged_in_event(self):
        """取自本机 Claude Code 2.1.358 未登录时的真实输出。"""
        out = Result(False)
        Claude(DEFAULTS["bodies"]["claude"]).on_event({"type": "result", "subtype": "success", "is_error": True, "result":
            "Not logged in · Please run /login in Claude Code in a terminal"}, out, lambda *_: None)
        self.assertFalse(out.ok)
        self.assertEqual(classify(out.error), "auth")

    def test_classify(self):
        self.assertEqual(classify("You've hit your session limit · resets 3pm"), "quota")
        self.assertEqual(classify("RESOURCE_EXHAUSTED"), "quota")
        self.assertEqual(classify("authentication required"), "auth")
        self.assertEqual(classify("boom"), "error")

    def test_gemini_answer_missing_from_the_result_event(self):
        out, body = Result(False), Gemini(DEFAULTS["bodies"]["gemini"])
        for part in ("你", "好"):
            body.on_event({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": part}}, out, lambda *_: None)
        body.on_event({"event": "result", "result": {"status": "SUCCESS", "response": ""}}, out, lambda *_: None)
        self.assertEqual((out.ok, out.text), (True, "你好"))

    def test_extract_json(self):
        self.assertEqual(extract_json('好的 {x} ```json\n{"a": {"b": 1}}\n```'), {"a": {"b": 1}})
        self.assertIsNone(extract_json("没有"))

    def test_child_env_has_no_host_session_or_keys(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "x", "OPENAI_API_KEY": "k"}):
            env = Claude(DEFAULTS["bodies"]["claude"]).env()
        self.assertNotIn("CLAUDE_CODE_SESSION_ID", env)
        self.assertNotIn("OPENAI_API_KEY", env)

    def test_config_file_keeps_only_what_the_user_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            Config(path).update({"bodies": {"gpt": {"cap_5h": 3}}, "projects": {"D:/x": {"at": 1}}})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"bodies": {"gpt": {"cap_5h": 3}}, "projects": {"D:/x": {"at": 1}}})
            self.assertEqual(Config(path).get()["bodies"]["gpt"]["cap_5h"], 3)

    def test_config_rejects_flag_injection(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(Path(tmp) / "c.json")
            for bad in ("--dangerously-skip-permissions", "a b", 'x"&calc'):
                with self.assertRaises(ValueError):
                    cfg.update({"bodies": {"gpt": {"model": bad}}})


class PreviewSite(Base):
    def fetch(self, origin, path, host=None):
        name, port = origin.removeprefix("http://").split(":")
        con = http.client.HTTPConnection("127.0.0.1", int(port), timeout=10)
        con.request("GET", path, headers={"Host": host or f"{name}:{port}"})
        res = con.getresponse()
        out = res.status, res.read(), res.headers
        con.close()
        return out

    def test_serves_copy_then_project_and_nothing_else(self):
        self.addCleanup(self.app.preview.close)
        (self.repo / "site").mkdir()
        (self.repo / "site/页 面.html").write_text("<h1>原版</h1>", encoding="utf-8")
        (self.repo / ".env").write_text("SECRET=1", encoding="utf-8")
        (self.tmp / "outside.html").write_text("外面", encoding="utf-8")
        rid = self.build()
        run = self.wait(rid, "ready")
        (Path(run["tree"]) / "site/页 面.html").write_text("<h1>副本</h1>", encoding="utf-8")
        info = self.app.pages(rid)
        self.assertEqual((info["pages"], info["copy"]), (["site/页 面.html"], True))
        page = "/site/%E9%A1%B5%20%E9%9D%A2.html"
        status, body, headers = self.fetch(info["origin"], page)
        self.assertEqual((status, body.decode(), headers["Content-Type"]), (200, "<h1>副本</h1>", "text/html; charset=utf-8"))
        self.eng.discard(rid)
        self.assertIn("原版", self.fetch(info["origin"], page)[1].decode(), "处理完改动后改看项目")
        for bad in ("/.env", "/.git/config", "/../outside.html", "/%2e%2e/outside.html", "/..%5Coutside.html", "/C:/Windows/win.ini"):
            self.assertEqual(self.fetch(info["origin"], bad)[0], 404, bad)
        for host in ("evil.example", "127.0.0.1", "wrong.localhost"):
            self.assertEqual(self.fetch(info["origin"], page, host)[0], 404, host)

    def test_only_web_addresses_open_outside(self):
        with self.assertRaises(ValueError):
            self.app.post(["open-url"], {"url": "file:///C:/Windows/System32/calc.exe"})


class Intent(Base):
    def test_plain_open_requests(self):
        for text, url in {"帮我打开github的网页": "https://github.com", "打开 GitHub": "https://github.com", "请帮我打开一下b站吧": "https://www.bilibili.com",
                          "打开百度首页": "https://www.baidu.com", "去 example.com/a": "https://example.com/a", "打开 localhost:5173": "http://localhost:5173",
                          "https://a.b/c?d=1": "https://a.b/c?d=1", "open youtube": "https://www.youtube.com"}.items():
            self.assertEqual(intent.page(text), url, text)
        for text in ("打开 github 看看有没有类似的项目", "加一个打开 github 的按钮", "打开页面时加个动画", "帮我做一个网页", "github 是什么", "上传文件失败怎么办", "打开"):
            self.assertIsNone(intent.page(text), text)

    def test_open_costs_nothing_in_any_mode(self):
        for mode in ("auto", "build", "solo"):
            run = self.wait(self.eng.create(mode, "帮我打开github的网页", str(self.repo))["id"], "idle")
            self.assertEqual((run["turns"][0]["mode"], run["turns"][0]["open"], run["steps"]), ("open", "https://github.com", []))
        self.assertEqual(sum(self.app.store.calls_since(b, 0) for b in BODIES), 0)

    def route(self, **choice):
        """让“判断”这一步返回指定结果；可以多次调用来换结果。"""
        first, self.choice = not hasattr(self, "choice"), choice
        if not first:
            return
        real = Body.run
        def run(body, prompt, *a, **k):
            if "[TRIBODY:route]" not in prompt:
                return real(body, prompt, *a, **k)
            self.efforts.append(body.cfg["effort"])
            return Result(True, data={"target": "", "reason": "x", **self.choice}, status="ok")
        self.efforts = []
        patch = mock.patch.object(Body, "run", autospec=True, side_effect=run)
        patch.start()
        self.addCleanup(patch.stop)

    def test_auto_builds_chats_or_opens(self):
        self.route(action="build")
        rid = self.eng.create("auto", "加个函数", str(self.repo), {"approve_plan": False})["id"]
        run = self.wait(rid, "ready")
        self.assertEqual((run["turns"][0]["mode"], run["turns"][0]["asked"], self.efforts), ("build", "auto", ["low"]))
        self.route(action="chat")
        self.eng.send(rid, "auto", "为什么这么写")
        self.assertEqual(self.wait(rid, "ready")["turns"][1]["mode"], "solo")
        (Path(self.eng.get(rid)["tree"]) / "page.html").write_text("x", encoding="utf-8")
        self.route(action="open", target="page.html")
        self.eng.send(rid, "auto", "给我看看效果")
        self.assertEqual(self.wait(rid, "ready")["turns"][2]["open"], "page.html")

    def test_auto_never_opens_odd_targets_or_builds_without_project(self):
        self.route(action="open", target="file:///C:/Windows/win.ini")
        self.assertEqual(self.wait(self.eng.create("auto", "看文件")["id"], "idle")["turns"][0]["mode"], "solo")
        self.route(action="build")
        rid = self.eng.create("auto", "写个程序")["id"]
        end = time.time() + 10
        while self.eng.get(rid)["status"] != "idle" and time.time() < end:
            time.sleep(0.05)
        turn = self.eng.get(rid)["turns"][0]
        self.assertEqual((turn["need"], turn["status"]), ("folder", "failed"))
        self.eng.update(rid, workspace=str(self.repo))  # 选好文件夹后重发就能接着做
        self.eng.send(rid, "auto", "写个程序", {"approve_plan": False})
        self.assertEqual(self.wait(rid, "ready")["turns"][1]["need"], "")

    def test_new_things_get_their_own_folder(self):
        self.route(action="build", target='番茄/钟:"?')
        made = []
        for _ in range(2):
            run = self.wait(self.eng.create("auto", "做个番茄钟", options={"approve_plan": False})["id"], "ready")
            made.append(Path(run["workspace"]))
            self.assertEqual(run["turns"][0]["created"], run["workspace"])
        self.assertEqual([p.name for p in made], ["番茄钟", "番茄钟 2"])
        self.eng.apply(run["id"])
        self.assertTrue((made[1] / "bill.py").is_file())
        self.assertEqual(gitops.repo_root(made[0]).resolve(), made[0].resolve())

    def test_folder_without_git_asks_first(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        self.route(action="build")
        rid = self.eng.create("auto", "改一下", str(plain))["id"]
        end = time.time() + 10
        while self.eng.get(rid)["status"] != "idle" and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(self.eng.get(rid)["turns"][0]["need"], "git")
        self.assertFalse((plain / ".git").exists(), "没同意前不建 .git")

    def test_picks_who_answers_unless_the_user_chose(self):
        self.route(action="chat", who="gemini")
        ask = lambda **o: self.wait(self.eng.create("auto", "看看", options=o)["id"], "idle")["steps"][-1]["body"]
        self.assertEqual(ask(), "gemini")
        self.assertEqual(ask(body="gpt"), "gpt")
        self.fake(gemini="crash")
        self.assertEqual(ask(), "claude", "自动选的人不在就换别家")

    def test_tool_lines_are_readable(self):
        self.assertEqual(tool_line("read_file", {"Path": "C:\\a\\b\\sub\\a.py"}), "读 sub/a.py")
        self.assertEqual(tool_line("Grep", {"pattern": "def x"}), "搜索 def x")
        self.assertEqual(tool_line("Bash", {"command": "npm test\nx"}), "运行 npm test")
        self.assertEqual(tool_line("mystery", {}), "mystery")
        seen = []
        Gemini(DEFAULTS["bodies"]["gemini"]).on_event({"event": "step_update", "step_update": {"state": "DONE", "step_type": "tool", "tool_name": "list_dir",
                                                       "tool_info": {"parameters": {"DirectoryPath": "D:/p/web"}}}}, Result(False), lambda k, t: seen.append((k, t)))
        self.assertEqual(seen, [("tool", "看目录 p/web")])


class Documents(Base):
    def office(self, name, parts):
        path = self.tmp / name
        with zipfile.ZipFile(path, "w") as z:
            for k, v in parts.items():
                z.writestr(k, v)
        return path.read_bytes()

    def test_text_is_pulled_out_of_office_files(self):
        w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        docx = self.office("a.docx", {"word/document.xml": f'<w:document {w}><w:body><w:p><w:r><w:t>第一段</w:t></w:r><w:r><w:t>续</w:t></w:r></w:p>'
                                      '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>名称</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>金额</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>'})
        m, r = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"', "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        xlsx = self.office("b.xlsx", {"xl/workbook.xml": f'<workbook {m} xmlns:r="{r}"><sheets><sheet name="账目" sheetId="1" r:id="rId1"/></sheets></workbook>',
                                      "xl/_rels/workbook.xml.rels": '<Relationships xmlns="x"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
                                      "xl/sharedStrings.xml": f"<sst {m}><si><t>房租</t></si></sst>",
                                      "xl/worksheets/sheet1.xml": f'<worksheet {m}><sheetData><row><c r="A1" t="s"><v>0</v></c><c r="C1"><v>3200</v></c></row></sheetData></worksheet>'})
        a = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
        pptx = self.office("c.pptx", {f"ppt/slides/slide{n}.xml": f"<p {a}><a:p><a:r><a:t>页{n}</a:t></a:r></a:p></p>" for n in (10, 2)})
        text = lambda name, raw: Path(self.eng.save_upload(name, raw)["text"]).read_text(encoding="utf-8")
        self.assertEqual(text("合同.docx", docx), "第一段续\n| 名称 | 金额 |")
        self.assertEqual(text("b.xlsx", xlsx), "## 工作表：账目\n房租\t\t3200")
        self.assertEqual(text("c.pptx", pptx), "## 第 1 页\n页2\n\n## 第 2 页\n页10")
        self.assertEqual(text("旧.txt", "中文内容".encode("gbk")), "中文内容")
        self.assertEqual(self.eng.save_upload("新.txt", "中文".encode())["text"], "")

    def test_unreadable_files_say_why(self):
        self.eng.viewer.office_pdf = mock.Mock(side_effect=CannotShow("没有 WPS"))
        for name, raw, word in (("a.doc", b"x", "另存为 docx"), ("b.docx", b"not a zip", "读不出来"), ("c.pdf", b"%PDF", ""), ("d.xlsx", self.office("d", {"x": "y"}), "读不出来")):
            note = self.eng.save_upload(name, raw)["note"]
            self.assertTrue(word in note if word else not note, (name, note))

    def test_library_keeps_files_for_any_conversation(self):
        doc = self.app.engine.docs.add("需求.txt", "预算一万".encode("gbk"))
        seen, real = [], Body.run
        with mock.patch.object(Body, "run", autospec=True, side_effect=lambda b, p, *a, **k: seen.append((b.name, p, list(b.folders))) or real(b, p, *a, **k)):
            for _ in range(2):
                self.wait(self.eng.create("auto", "总结", files=[{"path": doc["path"]}])["id"], "idle")
        asked = [s for s in seen if "[TRIBODY:answer]" in s[1]]
        self.assertEqual([(n, f) for n, _, f in asked], [("gemini", [Path(doc["path"]).parent])] * 2, "只放行这份文件所在的文件夹")
        self.assertIn(doc["text"], asked[0][1])
        route = next(p for _, p, _ in seen if "[TRIBODY:route]" in p)
        self.assertIn("需求.txt", route)
        self.assertNotIn("预算", route)
        self.app.post(["library", doc["id"], "delete"], {})
        self.assertEqual((self.eng.docs.all(), Path(doc["path"]).exists()), ([], False))
        with self.assertRaises(Stop):
            self.eng.create("auto", "总结", files=[{"path": doc["path"]}])

    def test_many_uploads_at_once_are_all_kept(self):
        threads = [threading.Thread(target=self.eng.docs.add, args=(f"{i}.txt", b"x")) for i in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(self.eng.docs.all()), 12)

    def test_programs_are_never_launched(self):
        doc = self.eng.docs.add("坏.bat", b"calc")
        with mock.patch.object(desktop.os, "startfile", create=True) as start:
            with self.assertRaises(ValueError):
                self.app.post(["library", doc["id"], "open"], {})
            start.assert_not_called()
            self.app.post(["library", self.eng.docs.add("好.pdf", b"x")["id"], "open"], {})
            start.assert_called_once()


class FileViewer(Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.app.preview.close)
        (self.repo / "src").mkdir()
        (self.repo / "src/main.py").write_text("def f():\n    return '<b>'\n", encoding="utf-8")
        (self.repo / "论文.tex").write_text("\\documentclass{article}\\begin{document}\\input{src/part}$x^2$\\input{../../secret}\\end{document}", encoding="utf-8")
        (self.repo / "src/part.tex").write_text("第一章", encoding="utf-8")
        (self.tmp / "secret.tex").write_text("机密", encoding="utf-8")
        (self.repo / "n.md").write_text("# 题\n\n<script>alert(1)</script>\n\n![](p.png)", encoding="utf-8")
        (self.repo / "p.png").write_bytes(b"png")
        (self.repo / "t.csv").write_bytes("名,价\n茶,3".encode("gbk"))
        (self.repo / "x.bin").write_bytes(b"\0\1\2")
        self.scope = f"dir:{self.repo}"

    def get(self, url):
        name, rest = url.removeprefix("http://").split(":", 1)
        port, path = rest.split("/", 1)
        con = http.client.HTTPConnection("127.0.0.1", int(port), timeout=10)
        con.request("GET", "/" + path, headers={"Host": f"{name}:{port}"})
        res = con.getresponse()
        out = res.status, res.read(), res.headers
        con.close()
        return out

    def view(self, path, how="auto", scope=None):
        return self.app.view(scope or self.scope, path, how, True)

    def test_tree_lists_and_never_leaves_the_folder(self):
        items = self.app.get(["tree"], {"scope": self.scope, "path": ""})["items"]
        self.assertEqual([x["name"] for x in items][:2], ["src", "n.md"])
        self.assertNotIn(".git", [x["name"] for x in items])
        for bad in ("..", "src/../..", "C:/Windows"):
            with self.assertRaises(CannotShow):
                self.app.get(["tree"], {"scope": self.scope, "path": bad})
        for bad in ("../secret.tex", str(self.tmp / "secret.tex")):
            with self.assertRaises(CannotShow):
                self.view(bad)

    def test_code_table_image_and_binary(self):
        status, body, headers = self.get(self.view("src/main.py")["url"])
        self.assertEqual(status, 200)
        self.assertIn("&lt;b&gt;", body.decode())
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.view("t.csv")["sheets"][0]["rows"], [["名", "价"], ["茶", "3"]])
        self.assertEqual(self.view("t.csv", "source")["kind"], "html")
        self.assertEqual(self.get(self.view("p.png")["url"])[1], b"png")
        with self.assertRaises(CannotShow):
            self.view("x.bin")

    @unittest.skipUnless(shutil.which("pandoc"), "没有 pandoc")
    def test_equations_are_numbered_and_code_lines_are_not_doubled(self):
        text = viewer._number_equations(r"\begin{equation}\label{a}x\end{equation}\begin{align}y\\ z\nonumber\\ w\label{c}\end{align}见\eqref{a}、\ref{c}、\ref{sec}")
        self.assertIn("见(1)、3、\\ref{sec}", text)
        self.assertEqual(re.findall(r"qquad\((\d)\)", text), ["1", "2", "3"])
        self.assertNotIn("label", text)
        body = self.get(self.view("src/main.py")["url"])[1]
        self.assertNotIn(b"\r", body)
        self.assertEqual(body.count(b'id="cb1-'), 2)

    @unittest.skipUnless(shutil.which("pandoc"), "没有 pandoc")
    def test_latex_and_markdown(self):
        page = self.get(self.view("论文.tex")["url"])[1].decode()
        self.assertIn("第一章", page)
        self.assertIn("<math", page)
        self.assertNotIn("机密", page, "不许把文件夹外的内容并进来")
        got = self.view("n.md")
        self.assertEqual(got["modes"], ["auto", "source"])
        base = got["url"].rsplit("/", 1)[0]
        self.assertEqual(self.get(f"{base}/p.png")[1], b"png", "文档里的相对图片能显示")
        for bad in ("src/main.py", "..%2Fsecret.tex", ".git%2Fconfig"):
            self.assertEqual(self.get(f"{base}/{bad}")[0], 404, bad)

    def test_shows_the_copy_then_the_project(self):
        run = self.wait(self.build(), "ready")
        scope, gone = f"run:{run['id']}", f"{run['tree']}\\bill.py"
        self.assertEqual(self.view("bill.py", scope=scope)["path"], "bill.py")
        self.eng.apply(run["id"])
        self.assertEqual(self.view(gone, scope=scope)["path"], "bill.py", "副本清理后，旧链接指向项目里的同一个文件")

    def test_attachments_only_from_uploads(self):
        up = self.eng.save_upload("a.py", b"x=1")
        self.assertEqual(self.view(up["path"], scope="file")["kind"], "html")
        with self.assertRaises(CannotShow):
            self.view(str(self.repo / "n.md"), scope="file")

    def test_converter_script_is_readable_by_windows_powershell(self):
        """PowerShell 5.1 把没有 BOM 的脚本当 GBK 读，中文注释会让整个脚本报语法错。"""
        self.assertTrue(Path(viewer.__file__).with_name("convert.ps1").read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_office_goes_through_the_converter_once(self):
        (self.repo / "旧.doc").write_bytes(b"doc")
        def fake(args, **k):
            Path(args[args.index("-Out") + 1]).write_bytes(b"%PDF-1")
            return mock.Mock(returncode=0)
        with mock.patch.object(viewer.subprocess, "run", side_effect=fake) as run:
            self.assertEqual([self.view("旧.doc")["kind"] for _ in range(2)], ["pdf", "pdf"])
            self.assertEqual(run.call_count, 1, "第二次用缓存")
            doc = self.eng.docs.add("合同.doc", b"old")
            self.assertTrue(doc["text"].endswith(".pdf") and not doc["note"], "旧格式也能给模型看了")
        with mock.patch.object(viewer.subprocess, "run", return_value=mock.Mock(returncode=3)):
            (self.repo / "b.ppt").write_bytes(b"x")
            with self.assertRaisesRegex(CannotShow, "WPS"):
                self.view("b.ppt")


class ClaudeQuota(Base):
    def test_reset_times(self):
        now = datetime(2026, 12, 26, 14, 0).astimezone()
        at = lambda text: datetime.fromtimestamp(parse_reset(text, now)).strftime("%Y-%m-%d %H:%M")
        for text, want in {"Dec 26, 4:30pm": "2026-12-26 16:30", "Jan 1, 2027, 9pm": "2027-01-01 21:00", "Jan 1, 9am": "2027-01-01 09:00",
                           "4:30pm": "2026-12-26 16:30", "12am": "2026-12-27 00:00", "12:05pm": "2026-12-27 12:05"}.items():
            self.assertEqual(at(text), want, text)
        self.assertIsNone(parse_reset("soon"))

    def usage(self, text):
        body = Claude({**DEFAULTS["bodies"]["claude"], "command": ["x"]})
        with mock.patch.object(Claude, "_query", return_value=mock.Mock(stdout=json.dumps({"result": text}))):
            return body.read_quota()

    def test_reads_the_real_wording(self):
        """取自本机 Claude Code 2.1.358 的真实输出。"""
        got = self.usage("You are currently using your subscription\n\nCurrent session: 44% used · 1h 57m of 5h · resets Dec 26, 4:30pm (Europe/Amsterdam)\n"
                         "Current week (all models): 6% used · day 1 of 7 · resets Jan 1, 2027, 9pm (Europe/Amsterdam)\nCurrent week (Opus): 20% used\n\n  92%  Start fresh")
        self.assertEqual([(q["window"], q["left_pct"]) for q in got], [("5h", 56), ("weekly", 94), ("weekly · Opus", 80)])
        self.assertTrue(got[0]["resets_at"] and got[1]["resets_at"])
        self.assertEqual(self.usage("别的内容"), [])

    def test_low_claude_quota_hands_over_to_gpt(self):
        self.app.gov._state["claude"].update(quota=[{"window": "5h", "left_pct": 3, "resets_at": time.time() + 3600}], quota_at=time.time(), login=True)
        self.assertEqual(self.wait(self.build(), "ready")["builder"], "gpt")

    def test_refresh_runs_in_background_and_is_throttled(self):
        self.app.gov._state["claude"].update(login=True, quota=[], quota_at=0)
        with mock.patch.object(Claude, "read_quota", autospec=True, side_effect=Claude.read_quota) as read:
            for _ in range(3):
                self.app.gov.refresh("claude", 60)
            end = time.time() + 10
            while not self.app.gov._state["claude"]["quota"] and time.time() < end:
                time.sleep(0.05)
            self.assertEqual(read.call_count, 1)
        self.assertEqual([q["left_pct"] for q in self.app.gov._state["claude"]["quota"]], [70, 88])


class Saver(Base):
    def quota(self, **left):
        """固定各家剩余额度；演练替身自己报的额度不算数。"""
        patch = mock.patch.object(self.eng.gov, "left", side_effect=lambda b: left.get(b, 90))
        patch.start()
        self.addCleanup(patch.stop)

    def roles(self, run):
        return [(s["role"], s["body"]) for s in run["steps"]]

    def test_plenty_of_quota_changes_nothing(self):
        self.quota()
        run = self.wait(self.build(), "ready")
        self.assertEqual(sum(r == "draft" for r, _ in self.roles(run)), 2)
        self.assertFalse(any(r == "saver" for r, _ in self.roles(run)))

    def test_low_quota_takes_fewer_steps_and_says_so(self):
        self.quota(gpt=20, gemini=20)
        run = self.wait(self.build(), "ready")
        got = self.roles(run)
        self.assertFalse(any(r in ("draft", "scout") for r, _ in got))
        self.assertIn("只出一版方案", next(s["text"] for s in run["steps"] if s["role"] == "saver"))
        self.assertEqual({b for r, b in got if r == "review"}, {"gpt"})  # 再省也要有人审，但只留一席
        self.assertEqual(run["verdict"], "pass")

    def test_low_reviewer_rests_when_another_can_review(self):
        self.quota(gemini=20)
        run = self.wait(self.build(), "ready")
        self.assertEqual({b for r, b in self.roles(run) if r == "review"}, {"gpt"})

    def test_work_goes_to_whoever_has_more_left(self):
        self.quota(claude=10)
        run = self.wait(self.build(), "ready")  # GPT 充足，所以不用问
        self.assertEqual(run["builder"], "gpt")

    def test_asks_before_running_dry_then_continues(self):
        self.quota(claude=10, gpt=11, gemini=12)
        rid = self.build()
        run = self.wait(rid, "waiting_quota")
        self.assertIn("只剩 10%", run["turns"][-1]["ask"])
        self.assertFalse(any(r in ("plan", "build") for r, _ in self.roles(run)))
        self.eng.go_on(rid)
        self.assertEqual(self.wait(rid, "ready")["verdict"], "pass")  # 同一个原因只问一次
        with self.assertRaises(Stop):
            self.eng.go_on(rid)

    def test_can_stop_at_the_question(self):
        self.quota(claude=10, gpt=10, gemini=10)
        rid = self.build()
        self.wait(rid, "waiting_quota")
        self.eng.cancel(rid)
        end = time.time() + 20
        while self.eng.get(rid)["status"] == "waiting_quota" and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(self.eng.get(rid)["turns"][-1]["status"], "cancelled")

    def routed(self, size, text="把按钮改成橙色", **options):
        choice = {"action": "build", "target": "", "who": "claude", "size": size, "reason": ""}
        self.quota()
        with mock.patch.object(self.eng, "_deepseek", return_value=choice):
            return self.wait(self.eng.create("auto", text, str(self.repo), {"approve_plan": False, **options})["id"], "ready")

    def models(self, run, role):
        return [s.get("model") for s in run["steps"] if s["role"] == role]

    def test_simple_task_is_written_by_the_light_model_but_reviewed_by_strong_ones(self):
        run = self.routed("light")
        self.assertEqual(self.models(run, "plan"), ["claude-sonnet-5-6"])
        self.assertEqual(self.models(run, "build"), ["claude-sonnet-5-6", "claude-opus-5-6"])  # 返工换回强模型
        self.assertNotIn("gpt-6-luna", self.models(run, "review"))
        self.assertFalse(self.models(run, "draft"))

    def test_normal_task_and_named_model_are_left_alone(self):
        self.assertEqual(set(self.models(self.routed("normal"), "build")), {"claude-opus-5-6"})
        run = self.routed("light", body="claude", model="claude-fable-5-2")
        self.assertEqual(set(self.models(run, "build")), {"claude-fable-5-2"})

    def test_light_models_can_be_switched_off(self):
        self.app.config.update({"workflow": {"auto_light": False}})
        self.assertEqual(set(self.models(self.routed("light"), "build")), {"claude-opus-5-6"})

    def test_one_task_cannot_eat_too_much(self):
        spent = {"claude": 95}
        patch = mock.patch.object(self.eng.gov, "left", side_effect=lambda b: spent.get(b, 90))
        patch.start()
        self.addCleanup(patch.stop)
        real = self.eng._drafts

        def costly(*a):
            spent["claude"] = 50
            return real(*a)

        with mock.patch.object(self.eng, "_drafts", side_effect=costly):
            rid = self.build()
            run = self.wait(rid, "waiting_quota")
            self.assertIn("已经用掉 Claude 45%", run["turns"][-1]["ask"])
            self.eng.go_on(rid)
            self.wait(rid, "ready")

    def test_small_jobs_use_the_cheap_model_unless_named(self):
        self.quota(claude=20, gpt=20, gemini=20)
        run = self.wait(self.eng.create("solo", "你好呀")["id"], "idle")
        self.assertEqual(run["steps"][-1]["model"], "claude-sonnet-5-6")
        run = self.wait(self.eng.create("solo", "你好呀", options={"body": "claude"})["id"], "idle")
        self.assertEqual(run["steps"][-1]["model"], "claude-opus-5-6")

    def test_council_leaves_out_the_one_running_dry(self):
        self.quota(gemini=8)
        run = self.wait(self.eng.create("council", "哪个好")["id"], "idle")
        self.assertEqual({b for r, b in self.roles(run) if r == "answer"}, {"claude", "gpt"})

    def test_unknown_quota_and_switch_off_mean_normal(self):
        self.quota(claude=None)
        self.assertEqual(self.eng.gov.level("claude"), 0)
        self.quota(claude=3)
        self.assertEqual(self.eng.gov.level("claude"), 2)
        self.app.config.update({"saver": {"on": False}})
        self.assertEqual(self.eng.gov.level("claude"), 0)
        with self.assertRaises(ValueError):
            self.app.config.update({"saver": {"low_pct": 10, "ask_pct": 20}})


class Updates(Base):
    BODY = b"installer" * 1000

    def release(self, version="0.7.10", **asset):
        name = f"{update.NAME}-Setup-{version}.exe"
        return {"tag_name": "v" + version, "assets": [{"name": name, "size": len(self.BODY), "digest": "sha256:" + hashlib.sha256(self.BODY).hexdigest(),
                                                       "browser_download_url": f"https://github.com/{update.REPO}/releases/download/v{version}/{name}", **asset}]}

    def updater(self, current="0.7.9", release=None):
        u = update.Updater(self.app.config, mock.Mock(), self.tmp / "updates", True, current)
        with mock.patch.object(update, "_open", return_value=io.BytesIO(json.dumps(release or self.release()).encode())):
            u.check()
        return u

    def fetch(self, u, body):
        with mock.patch.object(update, "_open", return_value=io.BytesIO(body)):
            u.download()
            end = time.time() + 10
            while u.percent is not None and time.time() < end:
                time.sleep(0.02)
        return u.view()

    def test_compares_versions_as_numbers(self):
        self.assertEqual(self.updater().view()["latest"], "0.7.10")
        self.assertEqual(self.updater("0.7.10").view()["latest"], "")
        self.assertEqual(self.updater("0.8.0").view()["latest"], "")

    def test_ignores_releases_it_cannot_verify(self):
        for bad in ({"digest": None}, {"browser_download_url": "https://example.com/x.exe"}, {"name": "other.exe"}):
            self.assertEqual(self.updater(release=self.release(**bad)).view()["latest"], "")

    def test_failure_is_reported_not_treated_as_up_to_date(self):
        u = update.Updater(self.app.config, mock.Mock(), self.tmp / "updates", True, "0.7.9")
        with mock.patch.object(update, "_open", side_effect=OSError):
            u.check()
        self.assertIn("没查到", u.view()["error"])

    def test_good_download_is_installed_silently_in_place(self):
        u = self.updater()
        with self.assertRaises(ValueError):
            u.install()
        self.assertTrue(self.fetch(u, self.BODY)["ready"])
        with mock.patch.object(update.subprocess, "Popen") as run:
            u.install()
            self.assertEqual(run.call_args[0][0][1:], ["--updated", "/S", "--force-run"])
            run.reset_mock()
            u.ready.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                u.install()
            run.assert_not_called()

    def test_bad_or_partial_download_never_becomes_ready(self):
        for body in (self.BODY[:-1], b"X" + self.BODY[1:], self.BODY + b"more"):
            view = self.fetch(self.updater(), body)
            self.assertEqual((view["ready"], "校验" in view["error"]), (False, True))
            self.assertEqual(list((self.tmp / "updates").iterdir()), [])

    def test_automatic_check_can_be_turned_off(self):
        self.app.config.update({"update_check": False})
        u = update.Updater(self.app.config, mock.Mock(), self.tmp / "updates", True, "0.7.1")
        with mock.patch.object(u, "check") as check:
            u.tick()
            check.assert_not_called()
            self.app.config.update({"update_check": True})
            u.tick()
            check.assert_called_once()

    def test_never_updates_while_a_task_is_running(self):
        with mock.patch.object(self.app, "busy", return_value=True), mock.patch.object(self.app.updater, "install") as run, self.assertRaises(Stop):
            self.app.post(["update", "install"], {})
        run.assert_not_called()

    def test_backup_once_per_version_and_keeps_three(self):
        data = self.tmp / "d"
        data.mkdir()
        db = sqlite3.connect(data / "tribody.db")
        db.execute("create table t (x)")
        db.execute("insert into t values (42)")
        db.commit()
        db.close()
        (data / "config.json").write_text("{}", encoding="utf-8")
        for i, stamp in enumerate(("1", "2", "3", "4", "5")):
            with mock.patch.object(update.time, "strftime", return_value=stamp):
                made = update.backup(data, f"0.7.{i}")
            self.assertIsNone(update.backup(data, f"0.7.{i}"))
        copy = sqlite3.connect(made / "tribody.db")
        self.assertEqual(copy.execute("select x from t").fetchone(), (42,))
        copy.close()
        self.assertTrue((made / "config.json").exists() and (data / "tribody.db").exists())
        self.assertEqual(sorted(p.name[0] for p in (data / "backup").iterdir()), ["3", "4", "5"])


class Wizard(Base):
    def wizard(self, demo=False):
        cfg, gov = mock.Mock(), mock.Mock()
        cfg.get.return_value = self.app.config.get()
        gov.facts.return_value = (True, False)
        s = setup.Setup(cfg, gov, mock.Mock(), mock.Mock(), demo)
        self.addCleanup(s.close)
        return s

    def settle(self, s, name, limit=20):
        end = time.time() + limit
        while time.time() < end:
            row = next(r for r in s.view() if r["id"] == name)
            if not row["phase"]:
                return row
            time.sleep(0.05)
        self.fail("没有结束")

    def test_install_shows_output_and_reports_success_by_finding_the_program(self):
        s = self.wizard()
        with mock.patch.dict(setup.INSTALL, {"gpt": [sys.executable, "-c", "print('downloading'); print('done')"]}), mock.patch.object(Codex, "command", return_value=["codex"]):
            s.start("gpt", "install")
            with self.assertRaises(ValueError):
                s.start("gpt", "install")
            row = self.settle(s, "gpt")
        self.assertEqual((row["error"], row["log"]), ("", ["downloading", "done"]))
        s.detect.assert_called()

    def test_failed_install_says_so(self):
        s = self.wizard()
        with mock.patch.dict(setup.INSTALL, {"gpt": [sys.executable, "-c", "raise SystemExit(3)"]}), mock.patch.object(Codex, "command", return_value=None):
            s.start("gpt", "install")
            self.assertIn("退出码 3", self.settle(s, "gpt")["error"])

    def test_login_succeeds_only_when_the_tool_says_so(self):
        for state, ok in ((True, True), (False, False)):
            s = self.wizard()
            with mock.patch.dict(setup.LOGIN, {"gpt": ["-c", "pass"]}), mock.patch.object(Codex, "command", return_value=[sys.executable]), \
                    mock.patch.object(Codex, "login_state", return_value=state), mock.patch.object(subprocess, "CREATE_NEW_CONSOLE", NO_WINDOW, create=True):
                s.start("gpt", "login")
                self.assertEqual(self.settle(s, "gpt")["error"] == "", ok)

    def test_cancel_stops_a_running_install(self):
        s = self.wizard()
        with mock.patch.dict(setup.INSTALL, {"gpt": [sys.executable, "-c", "import time; time.sleep(60)"]}):
            s.start("gpt", "install")
            time.sleep(0.5)
            s.cancel("gpt")
            self.assertEqual(self.settle(s, "gpt")["error"], "已取消")

    def test_only_known_steps_and_never_in_demo(self):
        s = self.wizard()
        for bad in (("rm", "install"), ("gpt", "delete"), ("git", "login")):
            with self.assertRaises(KeyError):
                s.start(*bad)
        with self.assertRaises(ValueError):
            self.wizard(demo=True).start("gpt", "install")

    def test_advisor_edition_logs_in_once_for_gemini_and_claude(self):
        self.assertEqual(self.wizard().names(), ["git", "claude", "gpt", "gemini"])
        s = self.wizard()
        s.config.get.return_value["bodies"]["claude"]["via"] = "agy"
        self.assertEqual(s.names(), ["git", "gpt", "gemini"])


class AdvisorEdition(Base):
    def setUp(self):
        super().setUp()
        data = self.tmp / "adv"
        data.mkdir()
        self.app.store.close()
        self.app = App(data, True, {"bodies": {b: {"command": demo_command("gemini" if b == "claude" else b)} for b in BODIES}}, ADVISOR)
        self.eng = self.app.engine
        self.addCleanup(self.app.store.close)

    def by(self, run):
        return [(s["role"], s["body"]) for s in run["steps"]]

    def test_gemini_plans_gpt_writes_claude_only_advises(self):
        run = self.wait(self.build(), "ready")
        steps = self.by(run)
        self.assertEqual({b for r, b in steps if r == "draft"}, {"gemini", "gpt"})
        self.assertEqual((run["builder"], {b for r, b in steps if r == "review"}, run["verdict"]), ("gpt", {"gemini"}, "pass"))
        self.assertEqual([s for s in steps if s[1] == "claude"], [("advise", "claude")])

    def test_advisor_runs_out_but_work_goes_on(self):
        self.app.config.update({"bodies": {"claude": {"cap_5h": 1}}})
        self.wait(self.build(), "ready")
        run = self.wait(self.build(), "ready")
        self.assertEqual(next(s["status"] for s in run["steps"] if s["role"] == "advise"), "skipped")
        self.assertEqual(run["verdict"], "pass")

    def test_everyday_questions_never_reach_the_advisor(self):
        run = self.wait(self.eng.create("auto", "你好呀")["id"], "idle")
        self.assertEqual([s["body"] for s in run["steps"]], ["gemini", "gemini"])

    def test_uses_antigravity_and_its_own_quota(self):
        body = make("claude", self.app.config.get())
        self.assertEqual((type(body).__name__, body.exe), ("AgyClaude", "agy"))
        usage = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [{"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.9}]},
                                                 {"name": "Claude and GPT models", "buckets": [{"id": "3p-5h", "window": "5h", "remaining_fraction": 0.4}]}]}}}
        with mock.patch.object(Body, "_query", return_value=mock.Mock(returncode=0, stdout=json.dumps(usage))):
            self.assertEqual([q["left_pct"] for q in body.read_quota()], [40])
            self.assertEqual([q["left_pct"] for q in make("gemini", self.app.config.get()).read_quota()], [90])

    def test_brief_is_short(self):
        self.assertLess(len(prompts.advise_plan("长" * 9000, {"summary": "长" * 9000, "differences": ["长" * 9000]})), 3600)


class Router(Base):
    """对着本机假服务器走真实的 HTTP 和加密路径。"""

    KEY = "sk-test_0123456789abcdef"

    def setUp(self):
        super().setUp()
        self.seen, self.reply = [], (200, {"action": "chat", "target": "", "reason": "在提问"})
        outer = self

        class Fake(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.seen.append((self.headers["Authorization"], self.path))
                raw = json.dumps({"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "9.5"}]}).encode()
                self.send_response(200 if outer.reply[0] == 200 else outer.reply[0])
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen.append((self.headers["Authorization"], body))
                code, data = outer.reply(body) if callable(outer.reply) else outer.reply
                raw = json.dumps({"choices": [{"message": {"content": data if isinstance(data, str) else json.dumps(data)}}], "usage": {"prompt_tokens": 900, "completion_tokens": 30}}).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        patch = mock.patch.object(router, "URL", f"http://127.0.0.1:{srv.server_address[1]}/")
        patch.start()
        self.addCleanup(patch.stop)
        more = mock.patch.object(router, "BALANCE_URL", f"http://127.0.0.1:{srv.server_address[1]}/user/balance")
        more.start()
        self.addCleanup(more.stop)

    def test_balance_is_shown_and_survives_a_failed_read(self):
        self.assertFalse(self.eng.deepseek.read_balance(), "没有 key 就不去查")
        self.eng.deepseek.save(self.KEY)
        self.assertTrue(self.eng.deepseek.read_balance())
        self.assertEqual(self.app.state()["deepseek"]["balance"], [{"currency": "CNY", "total": "9.50"}])
        self.assertFalse(self.eng.deepseek.read_balance(60), "一分钟内不重复查")
        self.reply = (500, {})
        self.assertFalse(self.eng.deepseek.read_balance())
        self.assertEqual(self.eng.deepseek.balance[0]["total"], "9.50")
        self.eng.deepseek.delete()
        self.assertEqual(self.eng.deepseek.balance, [])

    def enable(self):
        self.eng.deepseek.save(self.KEY)
        self.app.config.update({"workflow": {"router": "deepseek"}})

    def test_key_is_encrypted_and_never_shown(self):
        self.eng.deepseek.save(f"  {self.KEY}\n")
        self.assertNotIn(self.KEY.encode(), self.eng.deepseek.file.read_bytes())
        self.assertNotIn(self.KEY, json.dumps(self.app.state()))
        self.assertTrue(self.eng.deepseek.ask("x").data)
        self.assertEqual(self.seen[0][0], f"Bearer {self.KEY}")
        with self.assertRaises(ValueError):
            self.eng.deepseek.save("不是 key")
        self.app.post(["deepseek"], {"delete": True})
        self.assertFalse(self.eng.deepseek.has_key())

    def test_routes_without_claude_and_sends_no_code_or_paths(self):
        self.enable()
        rid = self.eng.create("solo", "改 D:\\\\私密\\\\项目 里的```secret_code()```", str(self.repo))["id"]
        self.wait(rid, "idle")
        before = self.app.store.calls_since("claude", 0)
        self.eng.send(rid, "auto", "为什么")
        run = self.wait(rid, "idle")
        self.assertEqual((run["steps"][0]["body"], run["turns"][1]["mode"]), ("deepseek", "solo"))
        self.assertEqual(self.app.store.calls_since("claude", 0) - before, 1, "只有回答用了 Claude")
        sent = self.seen[0][1]["messages"][0]["content"]
        for hidden in (str(self.repo), "私密", "secret_code"):
            self.assertNotIn(hidden, sent)
        self.assertEqual(self.seen[0][1]["thinking"], {"type": "disabled"})
        self.assertIn("为什么", self.eng.export(rid))

    def test_every_failure_falls_back_to_claude(self):
        self.enable()
        for reply, rests in (((401, {}), True), ((402, {}), True), ((500, {}), True), ((200, "   "), False), ((200, {"action": "format_disk"}), False)):
            self.eng.deepseek._rest_until, self.reply = 0, reply
            run = self.wait(self.eng.create("auto", "你好呀")["id"], "idle")
            self.assertEqual((run["steps"][0]["body"], run["steps"][0]["status"]), ("claude", "done"), reply)
            self.assertIn("换 Claude", run["steps"][0]["notes"][0])
            self.assertEqual(self.eng.deepseek.ready(), not rests, reply)

    def test_exam_enables_only_on_a_perfect_score(self):
        self.eng.deepseek.save(self.KEY)
        answers = {item[0]: (item[2][0], "x" if item[4] == "new" else "") for item in router.EXAM}
        def smart(body):
            text = body["messages"][0]["content"]
            action, target = next(a for q, a in answers.items() if f"用户说：\n{q}\n" in text)
            return 200, {"action": action, "target": target, "reason": ""}
        self.reply = smart
        got = self.app.post(["deepseek"], {"exam": True})
        self.assertEqual((got["right"], got["total"], got["enabled"], self.app.config.get()["workflow"]["router"]), (14, 14, True, "deepseek"))
        self.reply = (200, {"action": "chat"})
        self.assertFalse(self.app.post(["deepseek"], {"exam": True})["enabled"])
        self.assertEqual(self.app.config.get()["workflow"]["router"], "claude")
        self.reply = (401, {})
        self.seen.clear()
        self.assertEqual(self.app.post(["deepseek"], {"exam": True})["error"], "key 不对或已失效")
        self.assertEqual(len(self.seen), 1, "key 不对就不再考")


class Screenshots(Base):
    def test_which_page_to_shoot(self):
        pages = ["index.html", "docs/a.html"]
        self.assertEqual(shots.choose(["docs/a.html"], pages), "docs/a.html")
        self.assertEqual(shots.choose(["style.css"], pages), "index.html")
        self.assertIsNone(shots.choose(["main.py"], pages))
        self.assertIsNone(shots.choose(["style.css"], []))
        self.assertTrue(shots.needs_build('<script type="module" src="/src/main.tsx"></script>'))
        self.assertFalse(shots.needs_build('<script src="app.js"></script>'))

    def test_only_the_viewer_gets_pictures_and_each_review_gets_fresh_ones(self):
        calls, seen, real = [], [], Body.run
        def shoot(run_id, changed):
            def go(folder, cancel):
                calls.append((changed, folder.name))
                folder.mkdir(parents=True)
                (folder / "a.png").write_bytes(b"x")
                return [{"name": "a.png", "label": "电脑首屏", "path": str(folder / "a.png")}], "index.html"
            return go
        self.eng.shoot = shoot
        with mock.patch.object(Body, "run", autospec=True, side_effect=lambda b, p, *a, **k: seen.append((b.name, p, list(b.images))) or real(b, p, *a, **k)):
            run = self.wait(self.build(), "ready")
        self.assertEqual([s["role"] for s in run["steps"]].count("shot"), 2, "返工后要重新截图")
        self.assertEqual(len({name for _, name in calls}), 2)
        reviews = [(n, "a.png" in p, len(i)) for n, p, i in seen if "[TRIBODY:review]" in p]
        self.assertEqual(sorted(reviews), [("gemini", True, 1)] * 2 + [("gpt", False, 0)] * 2)

    def test_nothing_to_shoot_and_switch_off(self):
        self.assertNotIn("shot", [s["role"] for s in self.wait(self.build(), "ready")["steps"]], "没有网页就不截图")
        self.app.config.update({"workflow": {"screenshots": False}})
        self.eng.shoot = lambda *_: self.fail("关掉后不该截图")
        self.wait(self.build(), "ready")

    def test_image_endpoint_only_serves_uploaded_pictures(self):
        up = self.eng.save_upload("a.png", b"img")
        self.assertEqual(self.app.image(up["path"]), (b"img", "image/png"))
        text = self.eng.save_upload("a.txt", b"t")
        (self.repo / "x.png").write_bytes(b"x")
        for bad in (text["path"], str(self.repo / "x.png"), str(self.tmp / "data/config.json"), ""):
            with self.assertRaises(KeyError):
                self.app.image(bad)

    @unittest.skipUnless(desktop.browser(), "没有 Edge 或 Chrome")
    def test_real_browser_waits_for_entrance_animation(self):
        self.addCleanup(self.app.preview.close)
        # 2 秒后才请求 late.png：等到了，说明截图没有拍在动画中途。
        (self.repo / "index.html").write_text("<body><script>setTimeout(()=>{new Image().src='late.png'},2000)</script>", encoding="utf-8")
        asked = []
        from tribody import preview
        real = preview.locate
        rid = self.eng.create("solo", "hi", str(self.repo))["id"]
        self.wait(rid, "idle")
        with mock.patch.object(preview, "locate", side_effect=lambda r, p: asked.append(p) or real(r, p)):
            got, page = self.eng.shoot(rid, ["index.html"])(self.tmp / "data/uploads/t", threading.Event())
        self.assertEqual((page, [s["name"] for s in got]), ("index.html", ["desktop.png", "desktop-end.png", "phone.png", "phone-end.png"]))
        self.assertEqual(asked.count("/late.png"), 4)
        size = lambda s: tuple(int.from_bytes(Path(s["path"]).read_bytes()[i:i + 4], "big") for i in (16, 20))
        self.assertEqual([size(s) for s in got], [(1280, 800), (1280, 800), (390, 844), (390, 844)])


class Shell(unittest.TestCase):
    def opened(self, exe):
        with mock.patch.object(desktop, "electron", return_value=exe), mock.patch.object(desktop, "browser", return_value="edge.exe"), \
                mock.patch.dict(os.environ, {"ELECTRON_RUN_AS_NODE": "1"}), mock.patch.object(desktop.subprocess, "Popen") as popen:
            desktop.open_window("http://127.0.0.1:1/", Path("D:/x/data/window"))
        return popen.call_args

    def test_uses_electron_when_installed_and_edge_otherwise(self):
        call = self.opened(Path("electron.exe"))
        self.assertEqual(call.args[0][0], "electron.exe")
        self.assertIn("--url=http://127.0.0.1:1/", call.args[0])
        self.assertNotIn("ELECTRON_RUN_AS_NODE", call.kwargs["env"], "带着它就不会出窗口")
        self.assertIn("--app=http://127.0.0.1:1/", self.opened(None).args[0])


class Http(Base):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.app, 0)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def call(self, path, body=None, **headers):
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        con.request("POST" if body is not None else "GET", path, None if body is None else json.dumps(body), headers)
        res = con.getresponse()
        data = res.read()
        con.close()
        return res.status, data

    def test_guards(self):
        token = {"X-TriBody-Token": self.app.token}
        self.assertEqual(self.call("/api/state")[0], 403)
        self.assertEqual(self.call("/api/state", **token)[0], 200)
        self.assertEqual(self.call("/api/state", Host="evil.example", **token)[0], 403)
        self.assertEqual(self.call("/", Host="evil.example")[0], 403)
        self.assertEqual(self.call("/../tribody/server.py")[0], 404)
        self.assertEqual(self.call("/%2e%2e/README.md")[0], 404)
        self.assertEqual(self.call("/api/runs", {"mode": "build", "text": "x"}, **token)[0], 400)
        self.assertEqual(self.call("/api/config", {"bodies": {"gpt": {"command": ["calc"]}}}, **token)[0], 400)
        self.assertEqual(self.call("/api/nope", {}, **token)[0], 404)

    def test_page_carries_token_and_run_works(self):
        status, page = self.call("/")
        self.assertEqual(status, 200)
        self.assertIn(self.app.token.encode(), page)
        token = {"X-TriBody-Token": self.app.token}
        made = json.loads(self.call("/api/runs", {"mode": "solo", "text": "你好"}, **token)[1])
        self.assertEqual(self.wait(made["id"], "idle")["steps"][0]["body"], "claude")


if __name__ == "__main__":
    unittest.main()
