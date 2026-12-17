"""加载冒烟测试：用已安装 Workswarm 自带的 agent_gateway SDK 按宿主加载器的方式导入本插件。

用法：``python tests/smoke_load.py``。需要本机已安装 Workswarm 桌面端。
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTERNAL = Path(os.environ.get("WORKSWARM_BACKEND_INTERNAL", r"D:\software\WorkSwarm\WorkSwarm\resources\backend\_internal"))
# 冻结运行时里 e2a / jiuwenswarm 打包在 PYZ 内，本机测试用源码仓库替代
SOURCE_PATHS = [
    Path(os.environ.get("JIUWENSWARM_SOURCE", r"D:\DeepseekHarnessWorkspace\OpenJiuwen\Code\jiuwenswarm")),
    Path(os.environ.get("AGENT_PROTOCOL_SOURCE", r"D:\DeepseekHarnessWorkspace\OpenJiuwen\Code\agent-protocol\e2a")),
]
for p in reversed([INTERNAL, *SOURCE_PATHS]):
    sys.path.insert(0, str(p))
sys.path.insert(0, str(ROOT))
# 测试专用依赖目录（PyYAML 等），优先于 _internal 里只有 .pyd 的 yaml 残留
if (ROOT / "test-deps").is_dir():
    sys.path.insert(0, str(ROOT / "test-deps"))

os.environ["JIUWENSWARM_DATA_DIR"] = str(ROOT.parent / ".test-tmp" / "smoke-data")
Path(os.environ["JIUWENSWARM_DATA_DIR"]).mkdir(parents=True, exist_ok=True)

from agent_gateway.extensions.sdk import ApplicationPluginExtension  # noqa: E402


class FakeChannel:
    def __init__(self):
        self.methods = {}

    def register_method(self, method, handler, **kwargs):
        self.methods[method] = (handler, kwargs)

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.last = {"id": req_id, "ok": ok, "payload": payload, "error": error, "code": code}


class FakeRegistry:
    def __init__(self):
        self.plugins = []
        self.config = {}

    def register_application_plugin(self, ext):
        self.plugins.append(ext)


def import_like_loader(root: Path):
    """复刻 ``ExtensionLoader._import_module``：以 agent_gateway.loaded_extension.<name> 加载 extension.py。"""
    import importlib.util
    import types

    entry = root / "extension.py"
    parent = "agent_gateway.loaded_extension"
    if parent not in sys.modules:
        pkg = types.ModuleType(parent)
        pkg.__path__ = []
        sys.modules[parent] = pkg
    full_name = f"{parent}.{root.name}"
    spec = importlib.util.spec_from_file_location(full_name, entry)
    module = importlib.util.module_from_spec(spec)
    module.__path__ = [str(root.resolve())]
    module.__package__ = full_name
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


async def main() -> None:
    module = import_like_loader(ROOT)
    print("module name:", module.__name__)
    registry = FakeRegistry()
    extensions = await module.register_extensions(registry)
    assert len(extensions) == 1, extensions
    ext = extensions[0]
    assert isinstance(ext, ApplicationPluginExtension)
    ext.set_extension_dir(ROOT)
    await ext.initialize(registry.config)
    print("metadata:", ext.metadata.id, ext.metadata.package_type, ext.metadata.permissions)
    contributions = ext.frontend_contributions()
    print("frontend:", [(c.id, c.nav_key, c.title, c.render_mode, c.entrypoint, c.position) for c in contributions])
    routes = ext.websocket_routes()
    print("ws routes:", [(r.path, r.check_origin, r.available_when_disabled) for r in routes])
    print("asset root:", ext.frontend_asset_root(), (ext.frontend_asset_root() / "index.html").is_file())
    channel = FakeChannel()
    ext.bind_web_channel(channel, None)
    print("rpc methods:", sorted(channel.methods))
    assert all(kwargs.get("local_only") is True for _, kwargs in channel.methods.values())
    await ext._handle_rpc(None, "req-1", {}, "", _method="plugin.ask_aside.status")
    print("status rpc:", channel.last)
    await ext._handle_rpc(None, "req-2", {"question": ""}, "", _method="plugin.ask_aside.message.send")
    print("send rpc (expected invalid-params):", channel.last["code"], channel.last["error"])
    await ext.shutdown()
    print("SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())
