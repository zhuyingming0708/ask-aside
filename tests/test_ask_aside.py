"""ask-aside 单元测试（不依赖 Workswarm 运行时；用假 Agent 客户端）。

运行：``python -m unittest discover -s tests -v``（在 ask-aside 目录下）。
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
# 测试临时目录：插件目录外的同级 .test-tmp/<uuid>（避免污染插件目录；DSH 沙箱对 mkdtemp 创建的目录拒绝写入，故手工创建）
TMP_DIR = ROOT.parent / ".test-tmp"
TMP_DIR.mkdir(exist_ok=True)


def new_tmp() -> Path:
    path = TMP_DIR / uuid.uuid4().hex
    path.mkdir(parents=True, exist_ok=True)
    return path

from backend import conversation as conv  # noqa: E402
from backend import rpc  # noqa: E402
from backend.config import (  # noqa: E402
    BODY_MAX_BYTES,
    ERROR_BODY_TOO_LARGE,
    ERROR_CONVERSATION_NOT_FOUND,
    ERROR_INVALID_PARAMS,
    ERROR_INVALID_SESSION_ID,
    ERROR_INVALID_STRATEGY,
    ERROR_SESSION_UNAVAILABLE,
    ERROR_UNKNOWN_ACTION,
    QUOTE_MAX_CHARS,
    SCOPE_HINT,
    ValidationError,
)
from backend.service import AskAsideService  # noqa: E402
from backend.storage import Storage  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class FakeAgent:
    """模拟 SideSessionAgent：记录调用，返回可配置的流。"""

    def __init__(self, script=None, gate=False):
        self.script = list(script or [])
        self.gate = asyncio.Event() if gate else None  # gate=True 时流会等待测试放行
        self.calls: list[tuple[str, dict]] = []
        self.sessions = [{"session_id": "s-1", "title": "主会话", "last_message_at": 1.0, "status": "active"}]
        self.history: list[dict] = []
        self._counter = 0

    def available(self):
        return True

    async def create_session(self, title):
        self.calls.append(("create", {"title": title}))
        self._counter += 1
        return f"side-{self._counter}"

    async def fork_session(self, source_session_id, title):
        self.calls.append(("fork", {"source": source_session_id, "title": title}))
        self._counter += 1
        return f"fork-{self._counter}"

    async def archive_session(self, session_id):
        self.calls.append(("archive", {"session_id": session_id}))
        return True

    async def list_sessions(self):
        return [dict(s, title=s["title"] or "未命名会话") for s in self.sessions]

    async def get_history(self, session_id):
        self.calls.append(("history", {"session_id": session_id}))
        return self.history

    async def interrupt(self, session_id):
        self.calls.append(("interrupt", {"session_id": session_id}))

    def chat_stream(self, session_id, content):
        self.calls.append(("chat", {"session_id": session_id, "content": content}))
        script = self.script
        events = script.pop(0) if script else [("chat.delta", {"content": "好的"})]
        if isinstance(events, tuple):  # 单个事件视为一回合
            events = [events]

        async def gen():
            if self.gate is not None:
                await self.gate.wait()
            for event_type, payload in events:
                yield SimpleNamespace(payload={"event_type": event_type, **payload}, is_complete=False)
            yield SimpleNamespace(payload={"event_type": "chat.final", "content": ""}, is_complete=True)

        return gen()


def make_service(script=None, gate=False):
    tmp = new_tmp()
    service = AskAsideService(Storage(Path(tmp)), agent=FakeAgent(script, gate=gate))
    run(service.start())
    return service


async def finish(service, cid):
    """放行假流并等待回合任务结束（须在同一事件循环内调用）。"""
    if service.agent.gate is not None:
        service.agent.gate.set()
    task = service._tasks.get(cid)
    if task is not None:
        await task


def seed_generating(service, partial="部分"):
    """直接落盘一条“生成中”的记录，模拟服务重启前的状态。"""
    cid = conv.new_conversation_id()
    record = conv.new_record(cid, "标题", "quote", "")
    record["side_session_id"] = "side-seed"
    user = conv.new_message("user", conv.assemble_first_message("问题", "", "quote"))
    assistant = conv.new_message("assistant", partial, conv.STATUS_STREAMING)
    record["messages"] = [user, assistant]
    record["generating"] = True
    service.storage.save_conversation(record)
    service.storage.save_state({"conversation_id": cid})
    return cid, user


class ValidationTests(unittest.TestCase):
    def test_question_bounds(self):
        self.assertEqual(conv.build_title("  第一行\n第二行  "), "第一行 第二行")
        with self.assertRaises(ValidationError):
            from backend.config import validate_question
            validate_question("   ")
        with self.assertRaises(ValidationError):
            from backend.config import validate_question
            validate_question("x" * 8001)

    def test_quote_and_strategy(self):
        from backend.config import validate_quote, validate_strategy, validate_session_id
        self.assertEqual(validate_quote("  abc  "), "abc")
        with self.assertRaises(ValidationError) as ctx:
            validate_quote("x" * (QUOTE_MAX_CHARS + 1))
        self.assertEqual(ctx.exception.code, ERROR_INVALID_PARAMS)
        self.assertEqual(validate_strategy(None), "quote")
        with self.assertRaises(ValidationError) as ctx:
            validate_strategy("both")
        self.assertEqual(ctx.exception.code, ERROR_INVALID_STRATEGY)
        self.assertEqual(validate_session_id("a.b:c-1"), "a.b:c-1")
        for bad in ("", "/etc", "a b", "x" * 300, ".."):
            with self.assertRaises(ValidationError) as ctx:
                validate_session_id(bad)
            self.assertEqual(ctx.exception.code, ERROR_INVALID_SESSION_ID)


class AssemblyTests(unittest.TestCase):
    def test_first_message_with_quote(self):
        text = conv.assemble_first_message("这是什么？", "第一行\n第二行", "quote")
        self.assertEqual(text, f"引用文本：\n> 第一行\n> 第二行\n\n这是什么？\n\n{SCOPE_HINT}")

    def test_first_message_inherit(self):
        text = conv.assemble_first_message("继续", "ignored", "inherit")
        self.assertEqual(text, f"继续\n\n{SCOPE_HINT}")

    def test_followup(self):
        self.assertEqual(conv.assemble_followup_message("Q", "引", "quote"), "引用文本：\n> 引\n\nQ")
        self.assertEqual(conv.assemble_followup_message("Q", "引", "inherit"), "Q")

    def test_extract_history_answer(self):
        history = [
            {"role": "user", "content": "U1"},
            {"role": "assistant", "content": "A1"},
            {"role": "user", "content": "U2"},
            {"role": "assistant", "content": "A2-part1"},
            {"role": "assistant", "content": "A2-part2"},
        ]
        self.assertEqual(conv.extract_history_answer(history, "U2"), "A2-part1\n\nA2-part2")
        self.assertEqual(conv.extract_history_answer(history, "missing"), "")


class StorageTests(unittest.TestCase):
    def test_roundtrip_and_corrupt(self):
        store = Storage(new_tmp())
        store.ensure_layout()
        self.assertEqual(store.load_state(), {})
        store.save_state({"conversation_id": "abc"})
        self.assertEqual(store.load_state()["conversation_id"], "abc")
        store.state_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(Storage(store.root).load_state(), {})

    def test_conversation_limits(self):
        store = Storage(new_tmp())
        store.ensure_layout()
        cid = conv.new_conversation_id()
        record = conv.new_record(cid, "t", "quote", "")
        for i in range(250):
            record["messages"].append(conv.new_message("user", f"m{i}"))
        store.save_conversation(record)
        loaded = store.load_conversation(cid)
        self.assertEqual(len(loaded["messages"]), 200)
        self.assertEqual(loaded["messages"][0]["content"], "m50")

    def test_prune_keeps_32(self):
        store = Storage(new_tmp())
        store.ensure_layout()
        for i in range(40):
            cid = conv.new_conversation_id()
            store.save_conversation(conv.new_record(cid, f"t{i}", "quote", ""))
        self.assertEqual(len(store.list_conversation_ids()), 32)

    def test_invalid_id_rejected(self):
        store = Storage(new_tmp())
        store.ensure_layout()
        self.assertIsNone(store.load_conversation("../state"))


class ServiceTests(unittest.TestCase):
    def test_quote_flow_streams_answer(self):
        service = make_service([[("chat.delta", {"content": "你好"}), ("chat.delta", {"content": "，世界"})]], gate=True)
        events = []

        async def recorder(event, payload):
            events.append((event, payload))

        async def scenario():
            service.set_broadcaster(recorder)
            result = await service.send({"question": " 问题 ", "quote": "引文", "strategy": "quote"})
            cid = result["conversation_id"]
            self.assertEqual(result["state"]["title"], "问题")
            self.assertTrue(result["state"]["generating"])
            self.assertEqual(events[0][0], "conversation.state")
            await finish(service, cid)
            self.assertEqual(events[1][0], "message.started")
            self.assertEqual(events[-1][0], "conversation.state")
            self.assertIn(("message.delta", {"conversation_id": cid, "message_id": result["state"]["messages"][1]["id"], "seq": 1, "content": "你好"}), events)
            return cid

        cid = run(scenario())
        record = service.storage.load_conversation(cid)
        self.assertEqual(record["side_session_id"], "side-1")
        self.assertEqual(record["messages"][0]["content"], f"引用文本：\n> 引文\n\n问题\n\n{SCOPE_HINT}")
        self.assertEqual(record["messages"][1]["content"], "你好，世界")
        self.assertEqual(record["messages"][1]["status"], "done")
        self.assertFalse(record["generating"])
        self.assertEqual(service.storage.load_state()["conversation_id"], cid)

    def test_inherit_requires_source_and_forks(self):
        service = make_service(gate=True)

        async def scenario():
            with self.assertRaises(ValidationError):
                await service.send({"question": "q", "strategy": "inherit"})
            result = await service.send({"question": "q", "strategy": "inherit", "source_session_id": "s-1"})
            await finish(service, result["conversation_id"])
            return result

        result = run(scenario())
        self.assertEqual(service.agent.calls[0][0], "fork")
        self.assertEqual(result["state"]["source_session_id"], "s-1")
        self.assertEqual(service.agent.calls[1][0], "chat")
        self.assertNotIn("引用文本", service.agent.calls[1][1]["content"])

    def test_lock_and_generating_guard(self):
        service = make_service([("chat.delta", {"content": "a"}), ("chat.final", {"content": "b"})], gate=True)

        async def scenario():
            result = await service.send({"question": "q1"})
            cid = result["conversation_id"]
            with self.assertRaises(ValidationError):
                await service.send({"conversation_id": cid, "question": "q2"})  # 仍在生成
            await finish(service, cid)
            with self.assertRaises(ValidationError):
                await service.send({"conversation_id": cid, "question": "q2", "strategy": "inherit", "source_session_id": "s-1"})
            second = await service.send({"conversation_id": cid, "question": "q2", "strategy": "quote"})
            await finish(service, cid)
            self.assertEqual(second["state"]["messages"][2]["content"], "q2")

        run(scenario())
        record = service.storage.load_conversation(service.storage.load_state()["conversation_id"])
        self.assertEqual(len(record["messages"]), 4)
        self.assertEqual([m["status"] for m in record["messages"]], ["done", "done", "done", "done"])

    def test_failure_marks_message(self):
        service = make_service([("chat.error", {"error": "模型不可用"})], gate=True)

        async def scenario():
            result = await service.send({"question": "q"})
            await finish(service, result["conversation_id"])
            return result["conversation_id"]

        cid = run(scenario())
        record = service.storage.load_conversation(cid)
        self.assertEqual(record["messages"][1]["status"], "failed")
        self.assertIn("模型不可用", record["messages"][1]["error"])
        self.assertEqual(record["status"], "active")

    def test_unavailable_session_detected(self):
        service = make_service()
        service.agent.script = []

        def broken_stream(session_id, content):
            raise RuntimeError("session not found")

            # pragma: no cover

        service.agent.chat_stream = broken_stream

        async def scenario():
            result = await service.send({"question": "q"})
            await finish(service, result["conversation_id"])

        run(scenario())
        record = service.storage.load_conversation(service.storage.load_state()["conversation_id"])
        self.assertEqual(record["status"], "unavailable")
        with self.assertRaises(ValidationError):
            run(service.send({"question": "again"}))

    def test_new_conversation_archives(self):
        service = make_service(gate=True)

        async def scenario():
            result = await service.send({"question": "q"})
            await finish(service, result["conversation_id"])
            payload = await service.new_conversation()
            self.assertIsNone(payload["conversation"])

        run(scenario())
        self.assertEqual(service.storage.load_state(), {})
        self.assertIn(("archive", {"session_id": "side-1"}), service.agent.calls)

    def test_recovery_backfills_from_history(self):
        service = make_service()
        cid, user = seed_generating(service, partial="完整")
        service.agent.history = [{"role": "user", "content": user["content"]}, {"role": "assistant", "content": "完整回答"}]
        fresh = AskAsideService(service.storage, agent=service.agent)  # 模拟重启
        run(fresh.start())
        snapshot = run(fresh.get_conversation(cid))["conversation"]
        self.assertFalse(snapshot["generating"])
        self.assertEqual(snapshot["messages"][1]["status"], "done")
        self.assertEqual(snapshot["messages"][1]["content"], "完整回答")

    def test_recovery_without_history_marks_interrupted(self):
        service = make_service()
        cid, _ = seed_generating(service)
        service.agent.history = []
        fresh = AskAsideService(service.storage, agent=service.agent)
        run(fresh.start())
        snapshot = run(fresh.get_conversation(cid))["conversation"]
        self.assertFalse(snapshot["generating"])
        self.assertEqual(snapshot["messages"][1]["status"], "interrupted")
        self.assertIn("中断", snapshot["messages"][1]["error"])
        # 中断后仍可继续追问
        run(fresh.send({"question": "继续"}))



class RpcTests(unittest.TestCase):
    def test_dispatch_errors(self):
        service = make_service()
        res = run(rpc.dispatch("plugin.ask_aside.nope", {}, service))
        self.assertEqual(res["code"], ERROR_UNKNOWN_ACTION)
        res = run(rpc.dispatch("plugin.ask_aside.status", [], service))
        self.assertEqual(res["code"], ERROR_INVALID_PARAMS)
        res = run(rpc.dispatch("plugin.ask_aside.status", {"x": "y" * BODY_MAX_BYTES}, service))
        self.assertEqual(res["code"], ERROR_BODY_TOO_LARGE)
        res = run(rpc.dispatch("plugin.ask_aside.conversation.get", {"conversation_id": "not-a-uuid"}, service))
        self.assertEqual(res["code"], ERROR_INVALID_PARAMS)
        res = run(rpc.dispatch("plugin.ask_aside.conversation.get", {"conversation_id": "00000000-0000-4000-8000-000000000000"}, service))
        self.assertTrue(res["ok"])
        self.assertIsNone(res["payload"]["conversation"])

    def test_message_send_errors(self):
        service = make_service()
        res = run(rpc.dispatch("plugin.ask_aside.message.send", {"question": ""}, service))
        self.assertEqual(res["code"], ERROR_INVALID_PARAMS)
        res = run(rpc.dispatch("plugin.ask_aside.message.send", {"question": "q", "strategy": "inherit"}, service))
        self.assertEqual(res["code"], ERROR_INVALID_PARAMS)
        res = run(rpc.dispatch("plugin.ask_aside.message.send", {"question": "q", "conversation_id": "00000000-0000-4000-8000-000000000000"}, service))
        self.assertEqual(res["code"], ERROR_CONVERSATION_NOT_FOUND)

    def test_sessions_list(self):
        service = make_service()
        res = run(rpc.dispatch("plugin.ask_aside.sessions.list", {}, service))
        self.assertTrue(res["ok"])
        self.assertEqual(res["payload"]["sessions"][0]["session_id"], "s-1")


if __name__ == "__main__":
    unittest.main()
