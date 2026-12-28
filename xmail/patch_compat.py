"""测试兼容辅助：运行时延迟读取 xmail.service 模块级符号。

既有测试通过 monkeypatch.setattr("xmail.service.<name>") 替换模块全局名；
拆分 Mixin 后各域模块持有自己的默认引用，使用点经 svc_global 读取即可保持 patch 生效。
"""
from __future__ import annotations

import sys
from typing import Any


def svc_global(name: str, fallback: Any) -> Any:
    mod = sys.modules.get("xmail.service")
    return fallback if mod is None else getattr(mod, name, fallback)
