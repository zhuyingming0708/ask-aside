"""旁支会话网关：封装对 Core Agent 的 session.* / history.get / chat.send 调用。"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Awaitable, Callable

from .config import (
    HISTORY_TIMEOUT_SECONDS,
    SESSION_LIST_LIMIT,
    SESSION_LIST_TIMEOUT_SECONDS,
    SESSION_OP_TIMEOUT_SECONDS,
    ERROR_SESSION_UNAVAILABLE,
    ERROR_INTERNAL,
    UNTITLED_SESSION,
)

logger = logging.getLogger("ask_aside.agent")


class SideSessionError(RuntimeError):
    """Core Agent 调用失败；``code`` 为插件错误码。"""

    def __init__(self, message: str, code: str = ERROR_SESSION_UNAVAILABLE, detail: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail


def _import_protocol() -> tuple[Any, Any]:
    """返回 (E2AEnvelope 构造函数, ReqMethod)。兼容 jiuwenswarm.common.e2a / agent_gateway.common.e2a / e2a。"""
    candidates = (
        ("jiuwenswarm.common.e2a.gateway_normalize", "jiuwenswarm.common.schema.message"),
        ("agent_gateway.common.e2a.gateway_normalize", "agent_gateway.common.e2a.message"),
        ("e2a.gateway_normalize", "e2a.message"),
    )
    last: Exception | None = None
    for normalize_mod, message_mod in candidates:
        try:
            normalize = __import__(normalize_mod, fromlist=["e2a_from_agent_fields"])
            message = __import__(message_mod, fromlist=["ReqMethod"])
            return getattr(normalize, "e2a_from_agent_fields"), getattr(message, "ReqMethod")
        except Exception as exc:  # pragma: no cover - 取决于运行环境
            last = exc
    raise SideSessionError("Core Agent 协议模块不可用", ERROR_INTERNAL, str(last))


class SideSessionAgent:
    """通过 ``ApplicationPluginServices.require_agent_client()`` 取得的客户端访问 Core Agent。"""

    def __init__(self) -> None:
        self._services: Any = None
        self._client: Any = None
        self._protocol: tuple[Any, Any] | None = None
        self.channel_id = "web"

    # ── 绑定 ─────────────────────────────────────────────
    def bind(self, client: Any) -> None:
        self._client = client

    def bind_services(self, services: Any) -> None:
        self._services = services

    def available(self) -> bool:
        return self._client is not None or self._services is not None

    def _require_client(self) -> Any:
        if self._client is None and self._services is not None:
            try:
                self._client = self._services.require_agent_client()
            except Exception as exc:
                raise SideSessionError("Core Agent 服务不可用", ERROR_SESSION_UNAVAILABLE, str(exc)) from exc
        if self._client is None:
            raise SideSessionError("Core Agent 服务不可用", ERROR_SESSION_UNAVAILABLE)
        return self._client

    def _envelope(self, method_name: str, params: dict[str, Any], *, session_id: str | None, is_stream: bool) -> Any:
        if self._protocol is None:
            self._protocol = _import_protocol()
        build, req_method = self._protocol
        return build(
            request_id=f"ask-aside-{uuid.uuid4().hex}",
            channel_id=self.channel_id,
            session_id=session_id,
            req_method=getattr(req_method, method_name),
            params=params,
            is_stream=is_stream,
            timestamp=time.time(),
        )

    async def _unary(self, method_name: str, params: dict[str, Any], *, session_id: str | None = None,
                     timeout: float = SESSION_OP_TIMEOUT_SECONDS) -> dict[str, Any]:
        client = self._require_client()
        envelope = self._envelope(method_name, params, session_id=session_id, is_stream=False)
        try:
            response = await asyncio.wait_for(client.send_request(envelope), timeout)
        except asyncio.TimeoutError as exc:
            raise SideSessionError("Core Agent 响应超时", ERROR_SESSION_UNAVAILABLE, method_name) from exc
        except SideSessionError:
            raise
        except Exception as exc:
            raise SideSessionError("Core Agent 调用失败", ERROR_SESSION_UNAVAILABLE, str(exc)) from exc
        payload = getattr(response, "payload", None)
        payload = payload if isinstance(payload, dict) else {}
        if not getattr(response, "ok", False):
            raise SideSessionError(str(payload.get("error") or "Core Agent 拒绝请求"), ERROR_SESSION_UNAVAILABLE, method_name)
        return payload

    # ── session.* ────────────────────────────────────────
    async def create_session(self, title: str) -> str:
        """仅引文策略：新建空旁支会话（桌面端默认模型与模式）。"""
        payload = await self._unary(
            "SESSION_CREATE",
            {
                "create_token": uuid.uuid4().hex,
                "persist_session": True,
                "is_swarm": False,
                "project_id": "",
                "title": title,
            },
        )
        session_id = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
        if not session_id:
            raise SideSessionError("Core Agent 未返回 session_id")
        return session_id

    async def fork_session(self, source_session_id: str, title: str) -> str:
        """承接上下文策略：从活跃来源会话 fork。"""
        payload = await self._unary(
            "SESSION_FORK",
            {"source_session_id": source_session_id, "title": title},
        )
        session_id = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
        if not session_id:
            raise SideSessionError("Core Agent 未返回 session_id")
        return session_id

    async def archive_session(self, session_id: str) -> bool:
        try:
            payload = await self._unary("SESSION_ARCHIVE", {"session_ids": [session_id]})
        except SideSessionError as exc:
            logger.warning("[ask-aside] 归档旁支会话失败 %s: %s", session_id, exc.detail or exc)
            return False
        results = payload.get("results") or payload.get("sessions") or []
        if isinstance(results, list) and results:
            return all(bool(item.get("ok", True)) for item in results if isinstance(item, dict))
        return True

    async def list_sessions(self) -> list[dict[str, Any]]:
        payload = await self._unary(
            "SESSION_LIST",
            {"limit": SESSION_LIST_LIMIT, "offset": 0},
            timeout=SESSION_LIST_TIMEOUT_SECONDS,
        )
        raw = payload.get("sessions") or []
        items: list[dict[str, Any]] = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            session_id = str(item.get("session_id") or "").strip()
            if not session_id:
                continue
            title = str(item.get("title") or "").strip() or UNTITLED_SESSION
            updated = item.get("last_message_at") or item.get("updated_at") or item.get("created_at") or ""
            items.append({"session_id": session_id, "title": title, "updated_at": updated, "status": item.get("status", "")})
        return items

    async def get_history(self, session_id: str) -> list[dict[str, Any]]:
        payload = await self._unary(
            "HISTORY_GET",
            {"session_id": session_id},
            timeout=HISTORY_TIMEOUT_SECONDS,
        )
        messages = payload.get("messages") or []
        return [m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else []

    # ── chat.send（流式） ────────────────────────────────
    def chat_stream(self, session_id: str, content: str) -> Any:
        """返回 ``send_request_stream`` 的异步迭代器（调用方负责消费/关闭）。"""
        client = self._require_client()
        params = {
            "content": content,
            "query": content,
            "supports_user_interaction": False,
        }
        envelope = self._envelope("CHAT_SEND", params, session_id=session_id, is_stream=True)
        return client.send_request_stream(envelope)

    async def interrupt(self, session_id: str) -> None:
        try:
            client = self._require_client()
            envelope = self._envelope("CHAT_CANCEL", {}, session_id=session_id, is_stream=False)
            await asyncio.wait_for(client.send_request(envelope), 5.0)
        except Exception as exc:  # 尽力而为
            logger.debug("[ask-aside] 中断请求失败: %s", exc)


DeltaCallback = Callable[[str], Awaitable[None]]


async def consume_chat_stream(
    stream: Any,
    on_delta: DeltaCallback,
    *,
    idle_timeout: float,
) -> tuple[str, str | None]:
    """消费 chat.send 流；返回 ``(最终文本, 错误文本或 None)``。

    - ``chat.delta``：增量文本，回调后累加；
    - ``chat.final``：若带完整 ``content`` 则以其为准；
    - ``chat.error``：返回错误；
    - 交互请求（ask_user_question / plan.approval_required）：返回错误提示。
    """
    parts: list[str] = []
    final_text = ""
    error: str | None = None
    gen = stream
    aclose = getattr(gen, "aclose", None)
    try:
        while True:
            chunk = await asyncio.wait_for(gen.__anext__(), idle_timeout)
            payload = getattr(chunk, "payload", None)
            payload = payload if isinstance(payload, dict) else {}
            event_type = str(payload.get("event_type") or "")
            if event_type == "chat.delta":
                text = str(payload.get("content") or payload.get("delta") or "")
                if text:
                    parts.append(text)
                    await on_delta(text)
            elif event_type == "chat.final":
                final_text = str(payload.get("content") or "")
                break
            elif event_type == "chat.error":
                error = str(payload.get("error") or payload.get("message") or "智能体返回错误")
                break
            elif event_type in ("chat.ask_user_question", "plan.approval_required"):
                error = "智能体请求交互确认，旁支问答不支持，请在主会话中继续"
                break
            if getattr(chunk, "is_complete", False):
                break
    except asyncio.TimeoutError:
        error = error or "回答长时间无更新，已中断"
    except StopAsyncIteration:
        pass
    except Exception as exc:  # 网关/连接异常
        error = f"回答流中断：{exc}"
    finally:
        if callable(aclose):
            try:
                await aclose()
            except Exception:  # pragma: no cover
                pass
    text = final_text or "".join(parts)
    return text, error
