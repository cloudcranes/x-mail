"""API 路由表：声明式注册 + 统一鉴权 / Origin / 功能开关守卫。

安全边界不后移（与历史 server.py `_api` 顺序保持一致）：
1. 公开白名单（`auth=False`，硬编码仅放行 4 个固定端点）；
2. 登录态校验（未登录 401 `unauthorized`）；
3. 写方法（POST/PATCH/PUT/DELETE）校验 Origin / Sec-Fetch-Site；
4. 按注册顺序匹配业务路由（`re.fullmatch`），命中后检查 `feature` 功能开关（403）并执行 handler；
5. 未命中返回 False，由调用方抛 404「接口不存在」（保留非白名单方法的 404 语义）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Pattern

from .errors import ApiError

PUBLIC_ALLOWLIST: frozenset[tuple[str, str]] = frozenset({
    ("GET", r"/api/health"),
    ("GET", r"/api/auth/status"),
    ("POST", r"/api/auth/login"),
    ("GET", r"/api/oauth/callback"),
})

WRITE_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    handler: Callable[..., Any]
    auth: bool = True
    feature: str = ""


class Ctx:
    """单次请求的上下文：封装 Handler 能力与常用解析工具。"""

    def __init__(self, h: Any, qs: dict[str, list[str]]):
        self.h = h
        self.app = h.app
        self.svc = h.app.service
        self.auth = h.app.auth
        self.qs = qs

    def __getattr__(self, name: str) -> Any:
        return getattr(self.__dict__["h"], name)

    def q1(self, key: str, default: str = "") -> str:
        vals = self.qs.get(key)
        return vals[0] if vals else default

    def qparams(self) -> dict[str, str]:
        return {k: v[0] for k, v in self.qs.items() if v}

    def json(self, payload: Any, status: int = 200) -> None:
        self.h._send_json(status, payload)


@dataclass
class _Entry:
    route: Route
    regex: Pattern[str] = field(repr=False)


class Router:
    def __init__(self) -> None:
        self._public: list[_Entry] = []
        self._private: list[_Entry] = []

    def add(
        self,
        method: str,
        pattern: str,
        handler: Callable[..., Any],
        *,
        auth: bool = True,
        feature: str = "",
        replace: bool = False,
    ) -> None:
        method = method.upper()
        if not auth and (method, pattern) not in PUBLIC_ALLOWLIST:
            raise ValueError(f"公开路由不在安全白名单内: {method} {pattern}")
        target = self._public if not auth else self._private
        existing = next((e for e in target if e.route.method == method and e.route.pattern == pattern), None)
        if existing is not None:
            if not replace:
                raise ValueError(f"重复注册路由: {method} {pattern}")
            target.remove(existing)
        entry = _Entry(Route(method, pattern, handler, auth=auth, feature=feature), re.compile(pattern))
        target.append(entry)

    def _match_list(self, entries: list[_Entry], method: str, path: str) -> tuple[Route, tuple[str, ...]] | None:
        for e in entries:
            if e.route.method != method:
                continue
            m = e.regex.fullmatch(path)
            if m:
                return e.route, m.groups()
        return None

    def _run(self, route: Route, ctx: Ctx, groups: tuple[str, ...]) -> None:
        if route.feature:
            checker = getattr(ctx.svc, "feature_enabled", None)
            if callable(checker) and not checker(route.feature):
                raise ApiError("该功能已被管理员关闭", 403, "feature_disabled")
        route.handler(ctx, *groups)

    def dispatch(self, ctx: Ctx, method: str, path: str, token: str) -> bool:
        method = method.upper()
        pub = self._match_list(self._public, method, path)
        if pub is not None:
            self._run(pub[0], ctx, pub[1])
            return True

        if not ctx.auth.is_authenticated(token):
            raise ApiError("请先登录", 401, "unauthorized")
        if method in WRITE_METHODS:
            ctx._check_origin()

        found = self._match_list(self._private, method, path)
        if found is None:
            return False
        self._run(found[0], ctx, found[1])
        return True
