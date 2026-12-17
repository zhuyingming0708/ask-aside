"""会话模型与消息拼装（纯函数，无 I/O）。"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from .config import QUOTE_HEADER, SCOPE_HINT, STRATEGY_INHERIT, STRATEGY_QUOTE, TITLE_MAX_CHARS

ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
STATUS_STREAMING = "streaming"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_INTERRUPTED = "interrupted"

CONV_ACTIVE = "active"
CONV_ARCHIVED = "archived"
CONV_UNAVAILABLE = "unavailable"

_WS_RE = re.compile(r"\s+")


def new_conversation_id() -> str:
    return str(uuid.uuid4())


def new_message_id() -> str:
    return uuid.uuid4().hex


def now() -> float:
    return time.time()


def build_title(question: str) -> str:
    """标题 = 首个问题前 18 字（换行合并为空格，去首尾空白）。"""
    flat = _WS_RE.sub(" ", question or "").strip()
    return flat[:TITLE_MAX_CHARS]


def quote_block(quote: str) -> str:
    lines = (quote or "").splitlines() or [""]
    return "\n".join(f"> {line}" for line in lines)


def assemble_first_message(question: str, quote: str, strategy: str) -> str:
    """首条消息：可选“引用文本：”块 + 空行 + 问题 + 空行 + 范围提示。"""
    parts: list[str] = []
    if strategy == STRATEGY_QUOTE and quote:
        parts.append(f"{QUOTE_HEADER}\n{quote_block(quote)}")
    parts.append(question)
    parts.append(SCOPE_HINT)
    return "\n\n".join(parts)


def assemble_followup_message(question: str, quote: str, strategy: str) -> str:
    """后续消息：引文块（仅引文策略且有引文）+ 问题，不再附加范围提示。"""
    if strategy == STRATEGY_QUOTE and quote:
        return f"{QUOTE_HEADER}\n{quote_block(quote)}\n\n{question}"
    return question


def new_record(conversation_id: str, title: str, strategy: str, source_session_id: str) -> dict[str, Any]:
    stamp = now()
    return {
        "conversation_id": conversation_id,
        "title": title,
        "strategy": strategy,
        "source_session_id": source_session_id or "",
        "side_session_id": "",
        "status": CONV_ACTIVE,
        "generating": False,
        "created_at": stamp,
        "updated_at": stamp,
        "messages": [],
    }


def new_message(role: str, content: str, status: str = STATUS_DONE) -> dict[str, Any]:
    return {
        "id": new_message_id(),
        "role": role,
        "content": content,
        "status": status,
        "error": None,
        "created_at": now(),
    }


def last_message(record: dict[str, Any]) -> dict[str, Any] | None:
    messages = record.get("messages") or []
    return messages[-1] if messages else None


def public_snapshot(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """对外快照：不含绝对路径；只暴露前端需要的字段。"""
    if not record:
        return None
    return {
        "conversation_id": record.get("conversation_id"),
        "title": record.get("title", ""),
        "strategy": record.get("strategy", STRATEGY_QUOTE),
        "source_session_id": record.get("source_session_id", ""),
        "status": record.get("status", CONV_ACTIVE),
        "generating": bool(record.get("generating")),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "messages": [
            {
                "id": m.get("id"),
                "role": m.get("role"),
                "content": m.get("content", ""),
                "status": m.get("status", STATUS_DONE),
                "error": m.get("error"),
                "created_at": m.get("created_at"),
            }
            for m in record.get("messages") or []
        ],
    }


def extract_history_answer(history: list[Any], user_content: str) -> str:
    """从旁支会话历史中找出紧随指定用户消息之后的助手回答（用于中断回填）。

    只匹配 ``role == user`` 且内容与 ``user_content`` 相同的记录之后的助手消息；
    找不到返回空串。历史记录格式：``{"role", "content", "timestamp"}``。
    """
    index = -1
    for i, item in enumerate(history):
        if not isinstance(item, dict):
            continue
        if str(item.get("role", "")).lower() == ROLE_USER and str(item.get("content", "")) == user_content:
            index = i
    if index < 0:
        return ""
    chunks: list[str] = []
    for item in history[index + 1 :]:
        if not isinstance(item, dict):
            continue
        if str(item.get("role", "")).lower() == ROLE_ASSISTANT:
            text = str(item.get("content", "") or "")
            if text:
                chunks.append(text)
    return "\n\n".join(chunks).strip()
