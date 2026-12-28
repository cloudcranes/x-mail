"""基础 / 鉴权 / 概览 / 偏好设置路由。"""
from __future__ import annotations

from .. import __version__
from ..errors import ApiError
from ..router import Ctx, Router


def _health(ctx: Ctx) -> None:
    ctx.json({"ok": True, "name": "x-mail", "version": __version__})


def _auth_status(ctx: Ctx) -> None:
    ctx.json({
        "required": ctx.auth.required,
        "authenticated": ctx.auth.is_authenticated(ctx._cookie_token()),
        "demo": ctx.app.config.demo,
        "version": __version__,
    })


def _login(ctx: Ctx) -> None:
    ctx._check_origin()
    body = ctx._read_json()
    try:
        new_token = ctx.auth.login(str(body.get("password") or ""), ctx.client_address[0])
    except PermissionError as exc:
        status = 429 if "过多" in str(exc) else 401
        raise ApiError(str(exc), status) from None
    ctx._send_json_with_cookie(200, {"ok": True}, new_token)


def _logout(ctx: Ctx) -> None:
    token = ctx._cookie_token()
    ctx.auth.logout(token)
    body = b'{"ok":true}'
    ctx.send_response(200)
    ctx.send_header("Content-Type", "application/json; charset=utf-8")
    ctx.send_header("Content-Length", str(len(body)))
    ctx._clear_session_cookie()
    ctx.send_header("Cache-Control", "no-store")
    ctx._security_headers()
    ctx.end_headers()
    ctx.wfile.write(body)


def _events(ctx: Ctx) -> None:
    ctx._sse()


def _overview(ctx: Ctx) -> None:
    ctx.json(ctx.svc.overview())


def _dashboard(ctx: Ctx) -> None:
    ctx.json(ctx.svc.dashboard(ctx.qparams()))


def _capabilities(ctx: Ctx) -> None:
    ctx.json(ctx.svc.capabilities())


def _search_rebuild(ctx: Ctx) -> None:
    ctx._read_json()
    ctx.json(ctx.svc.rebuild_search_index())


def _preferences_get(ctx: Ctx) -> None:
    ctx.json(ctx.svc.preferences_public())


def _preferences_put(ctx: Ctx) -> None:
    ctx.json(ctx.svc.update_preferences(ctx._read_json()))


def register(r: Router) -> None:
    r.add("GET", r"/api/health", _health, auth=False)
    r.add("GET", r"/api/auth/status", _auth_status, auth=False)
    r.add("POST", r"/api/auth/login", _login, auth=False)
    r.add("POST", r"/api/auth/logout", _logout)
    r.add("GET", r"/api/events", _events)
    r.add("GET", r"/api/overview", _overview)
    r.add("GET", r"/api/dashboard", _dashboard)
    r.add("GET", r"/api/capabilities", _capabilities)
    r.add("POST", r"/api/search/rebuild", _search_rebuild)
    r.add("GET", r"/api/settings/preferences", _preferences_get)
    r.add("PUT", r"/api/settings/preferences", _preferences_put)
