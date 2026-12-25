"""详情渲染的小型进程内 LRU 缓存。

键由正文内容哈希、主题与 allow_remote 组成；正文变化即自然失效。
限制条目数与总字节数，避免大邮件把内存撑高。
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

MAX_ENTRIES = 64
MAX_BYTES = 32 * 1024 * 1024

_CACHE: "OrderedDict[Any, tuple[Any, int]]" = OrderedDict()
_BYTES = 0
_LOCK = threading.Lock()


def get(key: Any) -> Any:
    global _BYTES
    with _LOCK:
        item = _CACHE.get(key)
        if item is None:
            return None
        _CACHE.move_to_end(key)
        return item[0]


def put(key: Any, value: Any, size: int) -> None:
    global _BYTES
    size = max(0, int(size))
    if size > MAX_BYTES:
        return
    with _LOCK:
        old = _CACHE.pop(key, None)
        if old is not None:
            _BYTES -= old[1]
        _CACHE[key] = (value, size)
        _BYTES += size
        while len(_CACHE) > MAX_ENTRIES or _BYTES > MAX_BYTES:
            _, (_, dropped) = _CACHE.popitem(last=False)
            _BYTES -= dropped


def clear() -> None:
    global _BYTES
    with _LOCK:
        _CACHE.clear()
        _BYTES = 0
