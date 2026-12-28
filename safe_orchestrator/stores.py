"""运行态存储：只增审计日志、幂等键、撤销快照。

默认全部是线程安全的内存实现，方便离线运行与单测；生产环境按同样的接口
替换为 PostgreSQL（审计/快照）与 Redis（幂等）即可，编排层代码不用改。
"""
from __future__ import annotations

import copy
import threading
import time
from typing import Any


class AuditStore:
    """只增审计日志：``append`` 之后不可修改，``entries`` 返回深拷贝。"""

    def __init__(self) -> None:
        self._entries: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def append(
        self,
        event: str,
        *,
        trace_id: str = "",
        thread_id: str = "",
        user_id: str = "",
        tool: str = "",
        detail: dict | None = None,
    ) -> dict:
        entry = {
            "ts": round(time.time(), 3),
            "event": event,
            "trace_id": trace_id,
            "thread_id": thread_id,
            "user_id": user_id,
            "tool": tool,
            "detail": copy.deepcopy(detail or {}),
        }
        with self._lock:
            self._entries.append(entry)
        return copy.deepcopy(entry)

    def entries(self, *, thread_id: str | None = None, trace_id: str | None = None) -> list[dict]:
        with self._lock:
            items = list(self._entries)
        if thread_id is not None:
            items = [item for item in items if item.get("thread_id") == thread_id]
        if trace_id is not None:
            items = [item for item in items if item.get("trace_id") == trace_id]
        return copy.deepcopy(items)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class IdempotencyStore:
    """幂等键存储：同一个键只认第一次结果，重复触发直接回放。"""

    def __init__(self) -> None:
        self._data: dict[str, dict] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> dict | None:
        with self._lock:
            value = self._data.get(key)
        return copy.deepcopy(value) if value is not None else None

    def put(self, key: str, value: dict) -> None:
        with self._lock:
            self._data[key] = copy.deepcopy(value)

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


class SnapshotStore:
    """撤销快照：保存写操作成功后返回的 ``undo_token``，供 ``/undo`` 回滚。

    每条记录有 ``undone`` 标记；``latest_for_thread`` 返回该会话最近一条**未撤销**的快照。
    """

    def __init__(self) -> None:
        self._items: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def save(
        self,
        *,
        trace_id: str,
        thread_id: str,
        user_id: str,
        tool: str,
        args: dict,
        undo_token: dict,
    ) -> dict:
        record = {
            "trace_id": trace_id,
            "thread_id": thread_id,
            "user_id": user_id,
            "tool": tool,
            "args": copy.deepcopy(args or {}),
            "undo_token": copy.deepcopy(undo_token or {}),
            "undone": False,
            "ts": round(time.time(), 3),
        }
        with self._lock:
            self._items.append(record)
        return copy.deepcopy(record)

    def latest_for_thread(self, thread_id: str) -> dict | None:
        with self._lock:
            for record in reversed(self._items):
                if record["thread_id"] == thread_id and not record["undone"]:
                    return copy.deepcopy(record)
        return None

    def mark_undone(self, thread_id: str, trace_id: str) -> bool:
        with self._lock:
            for record in reversed(self._items):
                if record["thread_id"] == thread_id and record["trace_id"] == trace_id:
                    record["undone"] = True
                    return True
        return False

    def entries(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._items)
