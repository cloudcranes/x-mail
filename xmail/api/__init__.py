"""按业务域组织的 API 路由注册表。

外部模块可通过 `from xmail.api import build_router` 构建默认路由表，或在应用启动前
`app.router.add("GET", r"/api/my-ext", handler)` 注册自有路由（默认强制鉴权）。
"""
from __future__ import annotations

from ..router import Router
from . import accounts, attachments, compose, core, messages, organize, rules, settings, temp_mail


def build_router() -> Router:
    router = Router()
    for mod in (core, rules, organize, accounts, messages, attachments, compose, settings, temp_mail):
        mod.register(router)
    return router
