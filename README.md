# ask-aside

WorkSwarm 桌面端应用插件（`package_type: application`），提供独立的「问答」页面：基于手动粘贴的引文或指定来源会话的上下文发起旁支提问，不打断主会话，也不修改来源会话。

## 功能

| 策略 | 做法 | 对主会话的影响 |
| --- | --- | --- |
| 仅引文（默认） | 手动粘贴引文（可选，最多 2000 字）并提问；插件新建空白旁支会话发送 | 无 |
| 承接上下文 | 选择一个未归档的来源会话；插件 fork 出旁支会话后提问 | 无，来源会话本身不被修改 |

- 回答以流式方式显示，支持 Markdown 子集（代码块、标题、列表、粗体、行内代码）。
- 回答过程中关闭页面不影响后台继续接收；重新打开后自动恢复，已完成回答从旁支会话历史回填，未完成则标记为已中断。
- 「新对话」会归档当前旁支会话并清空页面。
- 旁支会话是普通会话，会出现在桌面端会话列表中，标题取首个问题前 18 字。

## 兼容性

- WorkSwarm 桌面端 0.2.9 及以上（`min_jiuwenswarm_version: "0.2.9"`）。
- 插件运行在桌面端自带的 Python 运行时中，无需另外安装 Python 或 Node。
- 桌面端需已配置可用的模型。

## 安装

1. 退出 WorkSwarm 桌面端。
2. 将 `ask-aside` 目录复制到用户插件目录 `~/.jiuwenswarm/application_plugins/ask-aside`，目标目录中应直接包含 `extension.yaml`、`extension.py`、`backend/`、`frontend/dist/index.html`，不得多套一层 `ask-aside/ask-aside`。
3. 启动桌面端。加载器会扫描 `application_plugins/` 下含 `extension.yaml` 的一级子目录并加载插件。
4. 在未修改宿主前端的标准桌面端中，左侧导航出现「问答」入口，点击后打开独立页面。

`extension.yaml` 中声明了 `placement: right`。当宿主支持右侧面板插件页签时，入口显示在聊天页右侧工作区；标准 0.2.9 宿主忽略该字段，入口仍位于左侧导航。

zip 安装包解压后以 `ask-aside/` 为顶层目录，解压至 `application_plugins/` 即可。

## 使用

- 「仅引文」：手动粘贴引文（可选）并输入问题，发送后由插件创建的旁支会话回答。回答只针对当前问题，不执行任务、不调用工具。
- 「承接上下文」：选择一个未归档的来源会话，再输入问题；插件从该会话 fork 出旁支会话后回答。来源会话已归档或不存在时会提示「无法继承来源会话」。
- 「新对话」：归档当前旁支会话并清空页面。
- 页面状态行显示「已连接」表示插件的 WebSocket 通道已建立。

## 目录结构

```
ask-aside/
├─ extension.yaml              插件清单（id、版本、前端贡献、权限）
├─ extension.py                入口：注册 RPC、WebSocket 路由与前端页面
├─ backend/
│  ├─ config.py                常量、限制与参数校验
│  ├─ storage.py               state.json / conversations/*.json 原子读写
│  ├─ conversation.py          会话模型、消息拼装与历史回填
│  ├─ agent.py                 Core Agent 调用封装
│  ├─ service.py               核心流程：创建旁支会话、流式回答、中断恢复
│  ├─ rpc.py                   RPC 分发（白名单、校验、错误码）
│  └─ ws.py                    插件 WebSocket 端点 /ws/plugins/ask-aside
├─ frontend/dist/
│  ├─ index.html               iframe 页面（无外部资源）
│  └─ assets/app.js, styles.css
└─ tests/
   ├─ test_ask_aside.py        单元测试
   └─ smoke_load.py            可选：验证插件可被已安装桌面端 SDK 加载
```

## 配置与数据

- 数据目录：`<数据根目录>/plugin-data/ask-aside/`。数据根目录默认为 `~/.jiuwenswarm`，可用环境变量 `JIUWENSWARM_DATA_DIR` 覆盖。
- `state.json` 记录当前对话 id；`conversations/<id>.json` 记录每个对话的消息（上限 200 条、512 KB，最多保留 32 个会话文件）。
- 插件不申请任何权限（`permissions: []`）。
- 默认不启用 WebSocket 来源校验；设置 `JIUWENSWARM_ENABLE_ORIGIN_CHECK=1` 时需将 `127.0.0.1,localhost` 加入 `JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS`。
- 在插件管理页停用插件后，RPC 返回 `APPLICATION_PLUGIN_DISABLED`，WebSocket 连接以代码 1008 关闭。

## 测试

```powershell
python tests\test_ask_aside.py
```

单元测试共 21 个用例，不依赖桌面端运行时。加载冒烟测试为可选项，需要 PyYAML，并会使用本机已安装桌面端的 `resources\backend\_internal\agent_gateway` 模块：

```powershell
python tests\smoke_load.py
```

## 已知限制

- 每次只维护一个当前对话；「新对话」会归档上一个旁支会话，不提供历史对话切换。
- 仅支持文本，引文需手动粘贴，不支持附件和图片。
- 回答不支持队列与中途取消；生成期间发送按钮禁用。
- 旁支会话使用桌面端默认模型，无法在页面内切换模型。
- 页面通过 `/api/application-plugins/` 路径推导 WebSocket 地址；通过带前缀的反向代理访问时，需保证同前缀下 `/ws/plugins/ask-aside` 可达。
