"""账户、服务商、通讯录、同步与 OAuth 路由。"""
from __future__ import annotations

from ..router import Ctx, Router


def _providers(ctx: Ctx) -> None:
    ctx.json({"providers": ctx.svc.providers_public()})


def _contacts(ctx: Ctx) -> None:
    ctx.json(ctx.svc.contacts(ctx.q1("q"), ctx.q1("limit", "8")))


def _accounts_list(ctx: Ctx) -> None:
    ctx.json({"accounts": ctx.svc.list_accounts()})


def _accounts_test(ctx: Ctx) -> None:
    ctx.json(ctx.svc.test_account(ctx._read_json()))


def _accounts_create(ctx: Ctx) -> None:
    ctx.json(ctx.svc.create_account(ctx._read_json()), 201)


def _sync_request(ctx: Ctx) -> None:
    body = ctx._read_json()
    scope = str(body.get("scope") or "inbox").strip().lower()
    ctx.json(ctx.svc.request_sync_public(None, scope=scope, force_reconcile=True))


def _sync_status(ctx: Ctx) -> None:
    ctx.json(ctx.svc.sync_status_public())


def _account_patch(ctx: Ctx, account_id: str) -> None:
    ctx.json(ctx.svc.update_account(int(account_id), ctx._read_json()))


def _account_delete(ctx: Ctx, account_id: str) -> None:
    ctx.svc.delete_account(int(account_id))
    ctx.json({"ok": True})


def _account_sync(ctx: Ctx, account_id: str) -> None:
    body = ctx._read_json()
    scope = str(body.get("scope") or "inbox").strip().lower()
    ctx.json(ctx.svc.request_sync_public(int(account_id), scope=scope, force_reconcile=True))


def _oauth_settings_get(ctx: Ctx) -> None:
    ctx.json(ctx.svc.oauth_status_public(ctx._origin()))


def _oauth_settings_put(ctx: Ctx) -> None:
    ctx.svc.save_oauth_settings(ctx._read_json())
    ctx.json(ctx.svc.oauth_status_public(ctx._origin()))


def _oauth_start(ctx: Ctx, provider: str) -> None:
    body = ctx._read_json()
    token = ctx._cookie_token()
    ctx.json(ctx.svc.start_oauth_flow(provider, ctx.auth.session_key(token), ctx._origin(), str(body.get("login_hint") or "")))


def _oauth_callback(ctx: Ctx) -> None:
    token = ctx._cookie_token()
    target = ctx.svc.oauth_callback_redirect(ctx.qs, token, ctx._origin(), ctx.auth.session_key(token), ctx.auth.is_authenticated(token))
    ctx._redirect(target)


def register(r: Router) -> None:
    r.add("GET", r"/api/providers", _providers)
    r.add("GET", r"/api/contacts", _contacts)
    r.add("GET", r"/api/accounts", _accounts_list)
    r.add("POST", r"/api/accounts/test", _accounts_test)
    r.add("POST", r"/api/accounts", _accounts_create)
    r.add("POST", r"/api/sync", _sync_request)
    r.add("GET", r"/api/sync/status", _sync_status)
    r.add("PATCH", r"/api/accounts/(\d+)", _account_patch)
    r.add("DELETE", r"/api/accounts/(\d+)", _account_delete)
    r.add("POST", r"/api/accounts/(\d+)/sync", _account_sync)
    r.add("GET", r"/api/settings/oauth", _oauth_settings_get)
    r.add("PUT", r"/api/settings/oauth", _oauth_settings_put)
    r.add("POST", r"/api/oauth/([^/]+)/start", _oauth_start)
    r.add("GET", r"/api/oauth/callback", _oauth_callback, auth=False)
