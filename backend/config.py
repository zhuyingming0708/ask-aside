"""ask-aside 插件常量与校验规则（需求说明书 v1.1）。"""

from __future__ import annotations

import re

PLUGIN_ID = "ask-aside"
PLUGIN_VERSION = "1.0.0"
PLUGIN_TITLE = "问答"
WS_PATH = "/ws/plugins/ask-aside"
DATA_SUBPATH = ("plugin-data", "ask-aside")

METHOD_PREFIX = "plugin.ask_aside."
METHOD_STATUS = METHOD_PREFIX + "status"
METHOD_SESSIONS_LIST = METHOD_PREFIX + "sessions.list"
METHOD_CONVERSATION_GET = METHOD_PREFIX + "conversation.get"
METHOD_CONVERSATION_NEW = METHOD_PREFIX + "conversation.new"
METHOD_MESSAGE_SEND = METHOD_PREFIX + "message.send"
METHODS = frozenset(
    {
        METHOD_STATUS,
        METHOD_SESSIONS_LIST,
        METHOD_CONVERSATION_GET,
        METHOD_CONVERSATION_NEW,
        METHOD_MESSAGE_SEND,
    }
)

STRATEGY_QUOTE = "quote"
STRATEGY_INHERIT = "inherit"
STRATEGIES = (STRATEGY_QUOTE, STRATEGY_INHERIT)

# ── 容量限制 ─────────────────────────────────────────────
QUESTION_MAX_CHARS = 8000
QUOTE_MAX_CHARS = 2000
BODY_MAX_BYTES = 64 * 1024
STATE_FILE_MAX_BYTES = 16 * 1024
CONVERSATION_FILE_MAX_BYTES = 512 * 1024
CONVERSATION_MAX_MESSAGES = 200
CONVERSATION_MAX_FILES = 32
TITLE_MAX_CHARS = 18
SESSION_LIST_LIMIT = 100

# ── 超时（秒） ───────────────────────────────────────────
RPC_TIMEOUT_SECONDS = 5.0
SESSION_LIST_TIMEOUT_SECONDS = 8.0
SESSION_OP_TIMEOUT_SECONDS = 20.0
HISTORY_TIMEOUT_SECONDS = 10.0
STREAM_IDLE_TIMEOUT_SECONDS = 180.0
PERSIST_DELTA_INTERVAL = 20

# ── 文案 ─────────────────────────────────────────────────
SCOPE_HINT = "只回答当前问题，不执行任务，不调用工具，不继续其他会话中的待办"
QUOTE_HEADER = "引用文本："
UNTITLED_SESSION = "未命名会话"
NO_SOURCE_OPTION = "不使用来源会话"

ERROR_INVALID_PARAMS = "invalid-params"
ERROR_INVALID_SESSION_ID = "invalid-session-id"
ERROR_INVALID_STRATEGY = "invalid-strategy"
ERROR_CONVERSATION_NOT_FOUND = "conversation-not-found"
ERROR_SESSION_UNAVAILABLE = "session-unavailable"
ERROR_BODY_TOO_LARGE = "body-too-large"
ERROR_UNKNOWN_ACTION = "unknown-action"
ERROR_INTERNAL = "internal-error"

# ── 校验正则 ─────────────────────────────────────────────
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
CONVERSATION_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


class ValidationError(ValueError):
    """请求参数不合法；``code`` 为插件错误码。"""

    def __init__(self, message: str, code: str = ERROR_INVALID_PARAMS) -> None:
        super().__init__(message)
        self.code = code


def validate_session_id(value: object, *, field: str = "source_session_id") -> str:
    if not isinstance(value, str) or not SESSION_ID_RE.match(value):
        raise ValidationError(f"{field} 不合法", ERROR_INVALID_SESSION_ID)
    return value


def validate_conversation_id(value: object) -> str:
    if not isinstance(value, str) or not CONVERSATION_ID_RE.match(value):
        raise ValidationError("conversation_id 不合法")
    return value.lower()


def validate_question(value: object) -> str:
    if value is None or not isinstance(value, str):
        raise ValidationError("question 必须是字符串")
    text = value.strip()
    if not text:
        raise ValidationError("问题不能为空")
    if len(text) > QUESTION_MAX_CHARS:
        raise ValidationError(f"问题过长，最多 {QUESTION_MAX_CHARS} 字")
    return text


def validate_quote(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError("quote 必须是字符串")
    text = value.strip()
    if len(text) > QUOTE_MAX_CHARS:
        raise ValidationError(f"引文过长，最多 {QUOTE_MAX_CHARS} 字")
    return text


def validate_strategy(value: object, default: str = STRATEGY_QUOTE) -> str:
    if value is None or value == "":
        return default
    if value not in STRATEGIES:
        raise ValidationError("strategy 只能是 quote 或 inherit", ERROR_INVALID_STRATEGY)
    return str(value)
