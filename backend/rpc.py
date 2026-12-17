"""RPC 分发：白名单方法、参数校验、错误码映射。宿主 channel 与插件 WebSocket 共用。"""

from __future__ import annotations

import json
import logging
from typing import Any

from .agent import SideSessionError
from .config import (
    ERROR_BODY_TOO_LARGE,
    ERROR_CONVERSATION_NOT_FOUND,
    ERROR_INTERNAL,
    ERROR_INVALID_PARAMS,
    ERROR_SESSION_UNAVAILABLE,
    ERROR_UNKNOWN_ACTION,
    METHODS,
    BODY_MAX_BYTES,
    ValidationError,
)
from .service import AskAsideService

logger = logging.getLogger("ask_aside.rpc")


class RpcResult(dict):
    """``{"ok", "payload", "error", "code"}`` 帧。"""

    @classmethod
    def ok(cls, payload: dict[str, Any]) -> "RpcResult":
        return cls(ok=True, payload=payload, error=None, code=None)

    @classmethod
    def fail(cls, error: str, code: str) -> "RpcResult":
        return cls(ok=False, payload={}, error=error, code=code)


async def dispatch(method: str, params: Any, service: AskAsideService) -> RpcResult:
    if method not in METHODS:
        return RpcResult.fail(f"未知方法：{method}", ERROR_UNKNOWN_ACTION)
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return RpcResult.fail("params 必须是 JSON 对象", ERROR_INVALID_PARAMS)
    try:
        if len(json.dumps(params, ensure_ascii=False).encode("utf-8")) > BODY_MAX_BYTES:
            return RpcResult.fail("请求体过大（上限 64KB）", ERROR_BODY_TOO_LARGE)
    except (TypeError, ValueError):
        return RpcResult.fail("params 不是合法的 JSON", ERROR_INVALID_PARAMS)

    try:
        if method.endswith(".status"):
            return RpcResult.ok(await service.status())
        if method.endswith(".sessions.list"):
            return RpcResult.ok(await service.list_sessions())
        if method.endswith(".conversation.get"):
            return RpcResult.ok(await service.get_conversation(params.get("conversation_id")))
        if method.endswith(".conversation.new"):
            return RpcResult.ok(await service.new_conversation())
        if method.endswith(".message.send"):
            return RpcResult.ok(await service.send(params))
    except ValidationError as exc:
        return RpcResult.fail(str(exc), exc.code or ERROR_INVALID_PARAMS)
    except SideSessionError as exc:
        logger.warning("[ask-aside] %s 失败: %s (%s)", method, exc, exc.detail)
        return RpcResult.fail(str(exc), exc.code or ERROR_SESSION_UNAVAILABLE)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[ask-aside] %s 内部错误", method)
        return RpcResult.fail("插件内部错误", ERROR_INTERNAL)


__all__ = ["dispatch", "RpcResult"]
