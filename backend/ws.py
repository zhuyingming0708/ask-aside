"""插件 WebSocket 端点：iframe 页面的唯一通道（请求/响应 + 事件推送）。"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from . import rpc
from .config import BODY_MAX_BYTES, ERROR_INVALID_PARAMS, ERROR_UNKNOWN_ACTION
from .conversation import public_snapshot
from .service import AskAsideService

logger = logging.getLogger("ask_aside.ws")

PROTOCOL_VERSION = 1


class AskAsideWebSocket:
    """帧格式与宿主 WebChannel 保持一致：

    - 请求 ``{"type":"req","id":"<id>","method":"plugin.ask_aside.xxx","params":{...}}``
    - 响应 ``{"type":"res","id":"<id>","ok":true,"payload":{...}}`` / ``{"ok":false,"error","code"}``
    - 事件 ``{"type":"event","event":"conversation.state|message.*|conversation.archived","payload":{...}}``
    - 订阅 ``{"type":"subscribe","conversation_id":"<uuid>|null"}`` → 立即回送一次 ``conversation.state``
    - 心跳 ``{"type":"ping"}`` → ``{"type":"pong"}``
    """

    def __init__(self, service: AskAsideService) -> None:
        self._service = service
        self._clients: set[Any] = set()
        self._send_locks: dict[int, asyncio.Lock] = {}
        self._clients_lock = asyncio.Lock()

    # ── 发送 ─────────────────────────────────────────────
    async def _send(self, websocket: Any, frame: dict[str, Any]) -> None:
        key = id(websocket)
        lock = self._send_locks.setdefault(key, asyncio.Lock())
        async with lock:
            try:
                await websocket.send_text(json.dumps(frame, ensure_ascii=False, separators=(",", ":")))
            except Exception:  # 连接已断开
                await self._drop(websocket)

    async def broadcast(self, event: str, payload: dict[str, Any]) -> None:
        frame = {"type": "event", "event": event, "payload": payload}
        for websocket in list(self._clients):
            await self._send(websocket, frame)

    async def _drop(self, websocket: Any) -> None:
        async with self._clients_lock:
            self._clients.discard(websocket)
            self._send_locks.pop(id(websocket), None)

    @property
    def client_count(self) -> int:
        return len(self._clients)

    # ── 端点 ─────────────────────────────────────────────
    async def endpoint(self, websocket: Any) -> None:
        await websocket.accept()
        async with self._clients_lock:
            self._clients.add(websocket)
        await self._send(websocket, {"type": "ready", "protocol": PROTOCOL_VERSION})
        try:
            while True:
                raw = await websocket.receive_text()
                if len(raw.encode("utf-8", errors="replace")) > BODY_MAX_BYTES:
                    await websocket.close(code=1009, reason="frame too large")
                    break
                await self._handle_frame(websocket, raw)
        except Exception as exc:  # WebSocketDisconnect 或客户端断开
            logger.debug("[ask-aside] websocket 结束: %s", exc)
        finally:
            await self._drop(websocket)

    async def _handle_frame(self, websocket: Any, raw: str) -> None:
        try:
            frame = json.loads(raw)
        except ValueError:
            await self._send(websocket, {"type": "res", "id": None, "ok": False, "error": "帧不是合法 JSON", "code": ERROR_INVALID_PARAMS})
            return
        if not isinstance(frame, dict):
            return
        frame_type = frame.get("type")
        if frame_type == "ping":
            await self._send(websocket, {"type": "pong"})
            return
        if frame_type == "subscribe":
            conversation_id = frame.get("conversation_id")
            if not isinstance(conversation_id, str):
                conversation_id = None
            result = await rpc.dispatch("plugin.ask_aside.conversation.get", {"conversation_id": conversation_id} if conversation_id else {}, self._service)
            conversation = result["payload"].get("conversation") if result["ok"] else None
            if result["ok"] and conversation is None and conversation_id:
                # 指定的会话已不存在：退回当前会话
                fallback = await rpc.dispatch("plugin.ask_aside.conversation.get", {}, self._service)
                conversation = fallback["payload"].get("conversation") if fallback["ok"] else None
            await self._send(websocket, {"type": "event", "event": "conversation.state", "payload": {"conversation": conversation or public_snapshot(None)}})
            return
        if frame_type == "req":
            req_id = frame.get("id")
            if not isinstance(req_id, str):
                return
            method = frame.get("method")
            params = frame.get("params")
            if not isinstance(method, str):
                await self._send(websocket, {"type": "res", "id": req_id, "ok": False, "error": "缺少 method", "code": ERROR_INVALID_PARAMS})
                return
            result = await rpc.dispatch(method, params, self._service)
            response: dict[str, Any] = {"type": "res", "id": req_id, "ok": bool(result["ok"]), "payload": result["payload"]}
            if not result["ok"]:
                response["error"] = result["error"]
                response["code"] = result["code"]
            await self._send(websocket, response)
            return
        if isinstance(frame.get("id"), str):
            await self._send(websocket, {"type": "res", "id": frame["id"], "ok": False, "error": f"未知帧类型：{frame_type}", "code": ERROR_UNKNOWN_ACTION})

    async def close_all(self) -> None:
        for websocket in list(self._clients):
            try:
                await websocket.close(code=1001, reason="plugin shutting down")
            except Exception:  # noqa: BLE001
                pass
        await self._drop_all()

    async def _drop_all(self) -> None:
        async with self._clients_lock:
            self._clients.clear()
            self._send_locks.clear()
