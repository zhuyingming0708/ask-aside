"""插件数据落盘：``state.json`` + ``conversations/<id>.json``（原子写入、容量限制）。"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from .config import (
    CONVERSATION_FILE_MAX_BYTES,
    CONVERSATION_MAX_FILES,
    CONVERSATION_MAX_MESSAGES,
    CONVERSATION_ID_RE,
    STATE_FILE_MAX_BYTES,
)

logger = logging.getLogger("ask_aside.storage")


class StorageError(RuntimeError):
    """落盘失败或超出容量限制。"""


def _now() -> float:
    return time.time()


class Storage:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.state_path = self.root / "state.json"
        self.conversations_dir = self.root / "conversations"
        self._state: dict[str, Any] | None = None

    # ── 目录 ─────────────────────────────────────────────
    def ensure_layout(self) -> None:
        try:
            self.conversations_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # 数据目录不可写：插件仍可运行，只是不持久化
            logger.warning("[ask-aside] 无法创建数据目录 %s: %s", self.conversations_dir, exc)

    def writable(self) -> bool:
        return self.conversations_dir.is_dir()

    # ── 原子写 ───────────────────────────────────────────
    @staticmethod
    def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)

    @staticmethod
    def _read_json(path: Path, max_bytes: int) -> dict[str, Any] | None:
        try:
            if not path.is_file() or path.stat().st_size > max_bytes:
                return None
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    # ── state.json ───────────────────────────────────────
    def load_state(self) -> dict[str, Any]:
        if self._state is None:
            self._state = self._read_json(self.state_path, STATE_FILE_MAX_BYTES) or {}
        return dict(self._state)

    def save_state(self, state: dict[str, Any]) -> None:
        if len(json.dumps(state, ensure_ascii=False).encode("utf-8")) > STATE_FILE_MAX_BYTES:
            raise StorageError("state.json 超过 16KB 限制")
        self._atomic_write_json(self.state_path, state)
        self._state = dict(state)

    def clear_state(self) -> None:
        self._state = {}
        try:
            self.state_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("[ask-aside] 删除 state.json 失败: %s", exc)

    # ── conversations/<id>.json ──────────────────────────
    def _path_for(self, conversation_id: str) -> Path:
        if not CONVERSATION_ID_RE.match(conversation_id or ""):
            raise StorageError("非法会话文件名")
        return self.conversations_dir / f"{conversation_id.lower()}.json"

    def load_conversation(self, conversation_id: str) -> dict[str, Any] | None:
        try:
            path = self._path_for(conversation_id)
        except StorageError:
            return None
        return self._read_json(path, CONVERSATION_FILE_MAX_BYTES)

    def save_conversation(self, record: dict[str, Any]) -> None:
        messages = record.get("messages")
        if isinstance(messages, list) and len(messages) > CONVERSATION_MAX_MESSAGES:
            record["messages"] = messages[-CONVERSATION_MAX_MESSAGES:]
        path = self._path_for(str(record.get("conversation_id", "")))
        text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        if len(text.encode("utf-8")) > CONVERSATION_FILE_MAX_BYTES:
            # 超出单文件上限：逐条裁掉最早的消息，至少保留最后两条（当前问答）
            while len(record["messages"]) > 2:
                record["messages"].pop(0)
                text = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
                if len(text.encode("utf-8")) <= CONVERSATION_FILE_MAX_BYTES:
                    break
            else:
                raise StorageError("会话记录超过 512KB 限制")
        self._atomic_write_json(path, record)
        self.prune()

    def delete_conversation(self, conversation_id: str) -> None:
        try:
            self._path_for(conversation_id).unlink(missing_ok=True)
        except (OSError, StorageError) as exc:
            logger.debug("[ask-aside] 删除会话文件失败 %s: %s", conversation_id, exc)

    def list_conversation_ids(self) -> list[str]:
        """按修改时间从新到旧返回有效会话文件 id。"""
        if not self.conversations_dir.is_dir():
            return []
        items: list[tuple[float, str]] = []
        for path in self.conversations_dir.glob("*.json"):
            cid = path.stem
            if not CONVERSATION_ID_RE.match(cid):
                continue
            try:
                items.append((path.stat().st_mtime, cid))
            except OSError:
                continue
        items.sort(reverse=True)
        return [cid for _, cid in items]

    def prune(self) -> None:
        ids = self.list_conversation_ids()
        for cid in ids[CONVERSATION_MAX_FILES:]:
            self.delete_conversation(cid)

    @staticmethod
    def touch(record: dict[str, Any]) -> None:
        record["updated_at"] = _now()
