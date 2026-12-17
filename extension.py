"""ask-aside：Workswarm 应用插件入口（独立 iframe“问答”页面）。

不修改 Workswarm 源码；通过 ``~/.jiuwenswarm/application_plugins/ask-aside/`` 加载。
"""

from __future__ import annotations

import functools
import logging
import os
from dataclasses import fields
from pathlib import Path
from typing import Any

from agent_gateway.extensions.sdk import (
    ApplicationPluginExtension,
    ApplicationPluginServices,
    FrontendContribution,
    WebSocketRouteContribution,
)

from .backend.config import (
    DATA_SUBPATH,
    METHODS,
    METHOD_PREFIX,
    PLUGIN_ID,
    PLUGIN_TITLE,
    PLUGIN_VERSION,
    WS_PATH,
)
from .backend import rpc
from .backend.service import AskAsideService
from .backend.storage import Storage
from .backend.ws import AskAsideWebSocket

logger = logging.getLogger("ask_aside.extension")


def resolve_data_dir() -> Path:
    """``<JIUWENSWARM_DATA_DIR 或 ~/.jiuwenswarm>/plugin-data/ask-aside``。"""
    root: Path | None = None
    try:
        from jiuwenswarm.common.utils import get_root_dir  # type: ignore

        root = Path(get_root_dir())
    except Exception:  # 运行在非 Workswarm 环境（如单元测试）
        env = os.getenv("JIUWENSWARM_DATA_DIR", "").strip()
        root = Path(env) if env else Path.home() / ".jiuwenswarm"
    return root.joinpath(*DATA_SUBPATH)


class AskAsideExtension(ApplicationPluginExtension):
    plugin_id = PLUGIN_ID

    def __init__(self, data_dir: Path | None = None) -> None:
        super().__init__()
        self._data_dir = data_dir
        self._service: AskAsideService | None = None
        self._ws: AskAsideWebSocket | None = None
        self._channel: Any = None
        self._services: ApplicationPluginServices | None = None

    # ── 生命周期 ─────────────────────────────────────────
    async def initialize(self, config: Any) -> None:
        data_dir = self._data_dir or resolve_data_dir()
        self._service = AskAsideService(Storage(data_dir))
        self._ws = AskAsideWebSocket(self._service)
        self._service.set_broadcaster(self._ws.broadcast)
        await self._service.start()
        if self._services is not None:
            self._service.bind_services(self._services)
        logger.info("[ask-aside] v%s 已初始化，数据目录 %s", PLUGIN_VERSION, data_dir)

    async def shutdown(self) -> None:
        if self._ws is not None:
            await self._ws.close_all()
        if self._service is not None:
            await self._service.shutdown()
        logger.info("[ask-aside] 已关闭")

    # ── 宿主 channel：注册 RPC（供宿主前端或未来集成调用） ──
    def bind_web_channel(self, channel: Any, services: ApplicationPluginServices) -> None:
        self._channel = channel
        self._services = services
        if self._service is not None:
            self._service.bind_services(services)
        for method in sorted(METHODS):
            channel.register_method(method, functools.partial(self._handle_rpc, _method=method), local_only=True)

    async def _handle_rpc(self, ws: Any, req_id: str, params: Any, session_id: str, *, _method: str) -> None:
        result = await rpc.dispatch(_method, params, self._require_service())
        await self._channel.send_response(
            ws,
            req_id,
            ok=bool(result["ok"]),
            payload=result["payload"],
            error=result["error"],
            code=result["code"],
        )

    def _require_service(self) -> AskAsideService:
        if self._service is None:
            self._service = AskAsideService(Storage(self._data_dir or resolve_data_dir()))
            if self._services is not None:
                self._service.bind_services(self._services)
        return self._service

    # ── WebSocket 路由（iframe 页面通道） ───────────────
    def websocket_routes(self) -> tuple[WebSocketRouteContribution, ...]:
        if self._ws is None:
            self._ws = AskAsideWebSocket(self._require_service())
            self._service.set_broadcaster(self._ws.broadcast)
        return (WebSocketRouteContribution(path=WS_PATH, endpoint=self._ws.endpoint, check_origin=True),)

    # ── 前端贡献：独立“问答”页 ─────────────────────────
    def frontend_contributions(self) -> tuple[FrontendContribution, ...]:
        params = {
            "id": "ask-aside-page",
            "nav_key": "app:ask-aside",
            "title": PLUGIN_TITLE,
            "render_mode": "iframe",
            "entrypoint": "index.html",
            "position": 85,
        }
        if "placement" in {field.name for field in fields(FrontendContribution)}:
            params["placement"] = "right"
        return (FrontendContribution(**params),)


async def register_extensions(registry: Any) -> list[AskAsideExtension]:
    extension = AskAsideExtension()
    registry.register_application_plugin(extension)
    return [extension]


__all__ = ["AskAsideExtension", "register_extensions", "resolve_data_dir", "METHOD_PREFIX"]
