"""进程内事件总线：同步完成与数据变更时通知 SSE 订阅者。"""
from __future__ import annotations

import queue
import threading
from typing import Any

CLOSE = object()


class EventBus:
    def __init__(self, max_queue: int = 32):
        self._lock = threading.Lock()
        self._subs: set[queue.Queue] = set()
        self._closed = False
        self._max = max_queue

    @property
    def closed(self) -> bool:
        return self._closed

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self._max)
        with self._lock:
            if self._closed:
                q.put_nowait(CLOSE)
            else:
                self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, kind: str, data: dict[str, Any] | None = None) -> None:
        payload = {"kind": kind, **(data or {})}
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            subs = list(self._subs)
            self._subs.clear()
        for q in subs:
            try:
                q.put_nowait(CLOSE)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(CLOSE)
                except Exception:  # noqa: BLE001
                    pass
