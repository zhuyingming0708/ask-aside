"""ask-aside 核心服务：会话生命周期、旁支会话创建、流式回答、事件广播。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from . import conversation as conv
from .agent import SideSessionAgent, SideSessionError, consume_chat_stream
from .config import (
    CONVERSATION_MAX_MESSAGES,
    ERROR_CONVERSATION_NOT_FOUND,
    ERROR_SESSION_UNAVAILABLE,
    PERSIST_DELTA_INTERVAL,
    PLUGIN_VERSION,
    STREAM_IDLE_TIMEOUT_SECONDS,
    STRATEGY_INHERIT,
    STRATEGY_QUOTE,
    ValidationError,
    validate_conversation_id,
    validate_question,
    validate_quote,
    validate_session_id,
    validate_strategy,
)
from .storage import Storage, StorageError

logger = logging.getLogger("ask_aside.service")

Broadcaster = Callable[[str, dict[str, Any]], Awaitable[None]]

_UNAVAILABLE_MARKERS = ("not found", "不存在", "archived", "已归档", "deleted", "已删除", "invalid session", "unknown session")


class AskAsideService:
    def __init__(self, storage: Storage, agent: SideSessionAgent | None = None) -> None:
        self.storage = storage
        self.agent = agent or SideSessionAgent()
        self.broadcast: Broadcaster | None = None
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()
        self._recovered = False

    # ── 生命周期 ─────────────────────────────────────────
    async def start(self) -> None:
        self.storage.ensure_layout()

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        for task in list(self._tasks.values()):
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 关闭阶段忽略
                pass
        self._tasks.clear()

    def bind_agent(self, client: Any) -> None:
        self.agent.bind(client)

    def bind_services(self, services: Any) -> None:
        self.agent.bind_services(services)

    def set_broadcaster(self, broadcaster: Broadcaster | None) -> None:
        self.broadcast = broadcaster

    async def _emit(self, event: str, payload: dict[str, Any]) -> None:
        if self.broadcast is None:
            return
        try:
            await self.broadcast(event, payload)
        except Exception as exc:  # 广播失败不影响主流程
            logger.debug("[ask-aside] 广播失败 %s: %s", event, exc)

    # ── 会话记录读写 ─────────────────────────────────────
    def _current_id(self) -> str:
        state = self.storage.load_state()
        return str(state.get("conversation_id") or "")

    def _set_current(self, conversation_id: str) -> None:
        try:
            self.storage.save_state({"conversation_id": conversation_id})
        except (StorageError, OSError) as exc:
            logger.warning("[ask-aside] 写入 state.json 失败: %s", exc)

    def _load(self, conversation_id: str) -> dict[str, Any] | None:
        if not conversation_id:
            return None
        record = self.storage.load_conversation(conversation_id)
        if record is None and conversation_id == self._current_id():
            self.storage.clear_state()
        return record

    def _save(self, record: dict[str, Any]) -> None:
        Storage.touch(record)
        try:
            self.storage.save_conversation(record)
        except (StorageError, OSError) as exc:
            logger.warning("[ask-aside] 写入会话文件失败 %s: %s", record.get("conversation_id"), exc)

    # ── 中断恢复 ─────────────────────────────────────────
    async def _ensure_recovered(self) -> None:
        if self._recovered:
            return
        self._recovered = True
        conversation_id = self._current_id()
        record = self._load(conversation_id)
        if not record or not record.get("generating"):
            return
        if self._tasks.get(conversation_id) and not self._tasks[conversation_id].done():
            return
        await self._recover_interrupted(record)

    async def _recover_interrupted(self, record: dict[str, Any]) -> None:
        """服务重启后：从旁支会话历史回填已完成回答，否则标记中断。"""
        assistant = conv.last_message(record)
        user = record["messages"][-2] if len(record.get("messages", [])) >= 2 else None
        side_session_id = str(record.get("side_session_id") or "")
        answer = ""
        if side_session_id and self.agent.available():
            try:
                history = await self.agent.get_history(side_session_id)
                if user is not None:
                    answer = conv.extract_history_answer(history, str(user.get("content", "")))
            except SideSessionError as exc:
                logger.info("[ask-aside] 回填历史失败: %s", exc.detail or exc)
                if _looks_unavailable(exc.detail or str(exc)):
                    record["status"] = conv.CONV_UNAVAILABLE
        record["generating"] = False
        if assistant is not None and assistant.get("role") == conv.ROLE_ASSISTANT:
            if answer:
                assistant["content"] = answer
                assistant["status"] = conv.STATUS_DONE
                assistant["error"] = None
            else:
                assistant["status"] = conv.STATUS_INTERRUPTED
                assistant["error"] = "回答已中断（服务重启或连接断开）"
        self._save(record)
        await self._emit_state(record)

    # ── RPC 实现 ─────────────────────────────────────────
    async def status(self) -> dict[str, Any]:
        await self._ensure_recovered()
        record = self._load(self._current_id())
        return {
            "plugin_id": "ask-aside",
            "version": PLUGIN_VERSION,
            "storage_writable": self.storage.writable(),
            "agent_available": self.agent.available(),
            "conversation_id": record.get("conversation_id") if record else None,
            "generating": bool(record and record.get("generating")),
        }

    async def list_sessions(self) -> dict[str, Any]:
        await self._ensure_recovered()
        record = self._load(self._current_id())
        side_session_id = str(record.get("side_session_id") or "") if record else ""
        try:
            sessions = await self.agent.list_sessions()
        except SideSessionError as exc:
            raise SideSessionError("无法获取会话列表", ERROR_SESSION_UNAVAILABLE, exc.detail or str(exc)) from exc
        sessions = [s for s in sessions if s["session_id"] != side_session_id]
        return {"sessions": sessions}

    async def get_conversation(self, conversation_id: str | None = None) -> dict[str, Any]:
        await self._ensure_recovered()
        if conversation_id:
            conversation_id = validate_conversation_id(conversation_id)
        cid = conversation_id or self._current_id()
        record = self._load(cid) if cid else None
        return {"conversation": conv.public_snapshot(record)}

    async def new_conversation(self) -> dict[str, Any]:
        async with self._lock:
            record = self._load(self._current_id())
            if record:
                task = self._tasks.get(record["conversation_id"])
                if task and not task.done():
                    task.cancel()
                side_session_id = str(record.get("side_session_id") or "")
                if side_session_id and record.get("status") == conv.CONV_ACTIVE:
                    if self.agent.available():
                        await self.agent.archive_session(side_session_id)
                    record["status"] = conv.CONV_ARCHIVED
                    self._save(record)
                self.storage.clear_state()
                await self._emit("conversation.archived", {"conversation_id": record["conversation_id"]})
        await self._emit_state(None)
        return {"conversation": None}

    async def send(self, params: dict[str, Any]) -> dict[str, Any]:
        question = validate_question(params.get("question"))
        quote = validate_quote(params.get("quote"))
        strategy = validate_strategy(params.get("strategy"))
        source_session_id = params.get("source_session_id")
        if source_session_id not in (None, ""):
            source_session_id = validate_session_id(source_session_id)
        else:
            source_session_id = ""
        if strategy == STRATEGY_INHERIT and not source_session_id:
            raise ValidationError("承接上下文策略需要选择来源会话")
        conversation_id = params.get("conversation_id")
        if conversation_id not in (None, ""):
            conversation_id = validate_conversation_id(conversation_id)
        else:
            conversation_id = ""

        async with self._lock:
            await self._ensure_recovered()
            record = self._load(conversation_id or self._current_id())
            if record is None:
                if conversation_id:
                    raise ValidationError("会话不存在", ERROR_CONVERSATION_NOT_FOUND)
                record = await self._create_conversation(question, strategy, source_session_id)
            else:
                if record.get("generating"):
                    raise ValidationError("当前回答仍在生成中，请稍候")
                if record.get("status") != conv.CONV_ACTIVE:
                    raise ValidationError("当前旁支会话不可用，请新建对话")
                # 策略与来源会话在首个对话后锁定
                if params.get("strategy") not in (None, "") and params["strategy"] != record.get("strategy"):
                    raise ValidationError("会话策略已锁定，不能切换")
                strategy = str(record.get("strategy") or STRATEGY_QUOTE)
            first_turn = not record.get("messages")
            content = (
                conv.assemble_first_message(question, quote, strategy)
                if first_turn
                else conv.assemble_followup_message(question, quote, strategy)
            )
            user_msg = conv.new_message(conv.ROLE_USER, content)
            assistant_msg = conv.new_message(conv.ROLE_ASSISTANT, "", conv.STATUS_STREAMING)
            record.setdefault("messages", []).extend([user_msg, assistant_msg])
            record["messages"] = record["messages"][-CONVERSATION_MAX_MESSAGES:]
            record["generating"] = True
            self._save(record)
            cid = str(record["conversation_id"])
        task = asyncio.create_task(self._run_turn(cid), name=f"ask-aside-turn-{cid}")
        self._tasks[cid] = task
        task.add_done_callback(lambda t, c=cid: self._tasks.pop(c, None) if t.done() else None)
        record = self._load(cid) or record
        await self._emit_state(record)
        return {
            "conversation_id": cid,
            "user_message_id": user_msg["id"],
            "state": conv.public_snapshot(record),
        }

    async def _create_conversation(self, question: str, strategy: str, source_session_id: str) -> dict[str, Any]:
        if not self.agent.available():
            raise SideSessionError("Core Agent 服务不可用", ERROR_SESSION_UNAVAILABLE)
        cid = conv.new_conversation_id()
        title = conv.build_title(question)
        record = conv.new_record(cid, title, strategy, source_session_id if strategy == STRATEGY_INHERIT else "")
        if strategy == STRATEGY_INHERIT:
            try:
                record["side_session_id"] = await self.agent.fork_session(source_session_id, title)
            except SideSessionError as exc:
                raise SideSessionError("无法继承来源会话", exc.code, exc.detail or str(exc)) from exc
        else:
            try:
                record["side_session_id"] = await self.agent.create_session(title)
            except SideSessionError as exc:
                raise SideSessionError("无法创建旁支会话", exc.code, exc.detail or str(exc)) from exc
        self._save(record)
        self._set_current(cid)
        return record

    # ── 回合执行 ─────────────────────────────────────────
    async def _run_turn(self, conversation_id: str) -> None:
        record = self._load(conversation_id)
        if not record:
            return
        assistant = conv.last_message(record)
        side_session_id = str(record.get("side_session_id") or "")
        message_id = str(assistant.get("id"))
        delta_count = 0

        async def on_delta(text: str) -> None:
            nonlocal delta_count
            assistant["content"] = str(assistant.get("content", "")) + text
            delta_count += 1
            if delta_count % PERSIST_DELTA_INTERVAL == 0:
                self._save(record)
            await self._emit(
                "message.delta",
                {"conversation_id": conversation_id, "message_id": message_id, "seq": delta_count, "content": text},
            )

        await self._emit("message.started", {"conversation_id": conversation_id, "message_id": message_id})
        error: str | None = None
        try:
            stream = self.agent.chat_stream(side_session_id, str(record["messages"][-2].get("content", "")))
            text, error = await consume_chat_stream(stream, on_delta, idle_timeout=STREAM_IDLE_TIMEOUT_SECONDS)
        except SideSessionError as exc:
            error = f"发送失败：{exc}"
            if _looks_unavailable(exc.detail or str(exc)):
                record["status"] = conv.CONV_UNAVAILABLE
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ask-aside] 回合异常")
            error = f"发送失败：{exc}"
        if error and "交互确认" in error:
            await self.agent.interrupt(side_session_id)
        if error:
            assistant["status"] = conv.STATUS_INTERRUPTED if ("交互确认" in error or "中断" in error) else conv.STATUS_FAILED
            assistant["error"] = error
            if _looks_unavailable(error):
                record["status"] = conv.CONV_UNAVAILABLE
        else:
            assistant["content"] = text or str(assistant.get("content", ""))
            if assistant["content"].strip():
                assistant["status"] = conv.STATUS_DONE
                assistant["error"] = None
            else:
                assistant["status"] = conv.STATUS_FAILED
                assistant["error"] = "未收到回答内容"
        record["generating"] = False
        self._save(record)
        event = "message.completed" if assistant["status"] == conv.STATUS_DONE else "message.failed"
        await self._emit(
            event,
            {
                "conversation_id": conversation_id,
                "message_id": message_id,
                "status": assistant["status"],
                "content": assistant["content"],
                "error": assistant.get("error"),
            },
        )
        await self._emit_state(record)

    async def _emit_state(self, record: dict[str, Any] | None) -> None:
        await self._emit("conversation.state", {"conversation": conv.public_snapshot(record)})


def _looks_unavailable(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _UNAVAILABLE_MARKERS)
