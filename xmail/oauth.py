"""Google / Microsoft OAuth2（授权码 + 刷新令牌，XOAUTH2）。"""
from __future__ import annotations

import base64
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .crypto import Crypto
from .db import Database
from .providers import PROVIDERS as MAIL_PROVIDERS


class OAuthError(Exception):
    pass


class GraphError(OAuthError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = int(status or 0)


PROVIDERS: dict[str, dict[str, str]] = {
    "google": {
        "label": "Google",
        "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email https://mail.google.com/",
        "imap_host": "imap.gmail.com",
        "imap_port": "993",
        "imap_security": "ssl",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": "465",
        "smtp_security": "ssl",
        "help": "在 Google Cloud Console 创建 OAuth 客户端（Web 应用），启用 Gmail API，并把下方回调地址加入「已获授权的重定向 URI」。",
    },
    "microsoft": {
        "label": "Microsoft",
        "authorize_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "userinfo_url": "https://graph.microsoft.com/oidc/userinfo",
        "scope": "offline_access openid email profile https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send",
        # 授权页一次收集两个资源的同意；令牌按资源分别获取（Microsoft 不允许单个令牌跨资源）
        # 发信先建草稿再发送：建草稿需要 Mail.ReadWrite，发送需要 Mail.Send（sendMail 动作不返回邮件 ID，且不允许自定义 Message-ID）
        "authorize_scope": "offline_access openid email profile https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send https://graph.microsoft.com/Mail.Send https://graph.microsoft.com/Mail.ReadWrite",
        "graph_scope": "https://graph.microsoft.com/Mail.Send https://graph.microsoft.com/Mail.ReadWrite offline_access",
        "imap_host": "outlook.office365.com",
        "imap_port": "993",
        "imap_security": "ssl",
        "smtp_host": "smtp.office365.com",
        "smtp_port": "587",
        "smtp_security": "starttls",
        "help": "在 Azure Portal 注册应用（Web 平台，账户类型需支持个人 Microsoft 账户），授予 Microsoft Graph 委托权限 offline_access、openid、email、profile、Mail.Send、Mail.ReadWrite 以及 Office 365 Exchange Online 的 IMAP.AccessAsUser.All、SMTP.Send，并创建客户端密码。",
    },
}


def _http_post_form(url: str, data: dict[str, str]) -> dict[str, Any]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "User-Agent": "x-mail/1.0",
    }
    raw = ""
    last_exc: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", "replace")
            last_exc = None
            break
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            last_exc = None
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
    if last_exc is not None:
        raise OAuthError(f"无法连接 OAuth 服务：{last_exc}") from last_exc
    try:
        payload = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        raise OAuthError("OAuth 服务返回了无法解析的响应") from exc
    if "error" in payload:
        raise OAuthError(str(payload.get("error_description") or payload["error"])[:240])
    return payload


def _http_get_json(url: str, access_token: str) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json", "User-Agent": "x-mail/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        raise OAuthError(f"读取 OAuth 用户信息失败：{exc}") from exc


def email_from_id_token(id_token: str) -> str:
    try:
        payload_b64 = id_token.split(".")[1]
        pad = "=" * ((4 - len(payload_b64) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64 + pad).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return ""
    for key in ("email", "preferred_username", "upn", "unique_name"):
        value = payload.get(key)
        if isinstance(value, str) and "@" in value:
            return value.strip()
    return ""


class OAuthManager:
    def __init__(self, db: Database, crypto: Crypto, config: Any):
        self.db = db
        self.crypto = crypto
        self.config = config
        self._tokens: dict[int, tuple[str, float]] = {}
        self._graph_tokens: dict[int, tuple[str, float]] = {}
        self._states: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    # ---------- 应用凭据 ----------
    def credentials(self, provider: str) -> tuple[str, str]:
        p = PROVIDERS[provider]
        env_id = getattr(self.config, f"{provider}_client_id", "") or ""
        env_secret = getattr(self.config, f"{provider}_client_secret", "") or ""
        client_id = env_id or self.db.get_meta(f"oauth.{provider}.client_id", "")
        secret = env_secret
        if not secret:
            enc = self.db.get_meta(f"oauth.{provider}.client_secret_enc", "")
            if enc:
                try:
                    secret = self.crypto.decrypt(enc)
                except ValueError:
                    secret = ""
        return client_id.strip(), secret.strip()

    def configured(self, provider: str) -> bool:
        cid, secret = self.credentials(provider)
        return bool(cid and secret)

    def save_credentials(self, provider: str, client_id: str, client_secret: str | None, clear_secret: bool = False) -> None:
        if provider not in PROVIDERS:
            raise OAuthError("不支持的 OAuth 服务商")
        self.db.set_meta(f"oauth.{provider}.client_id", (client_id or "").strip())
        if clear_secret:
            self.db.delete_meta(f"oauth.{provider}.client_secret_enc")
        elif client_secret is not None and client_secret.strip():
            self.db.set_meta(f"oauth.{provider}.client_secret_enc", self.crypto.encrypt(client_secret.strip()))

    def public_url(self) -> str:
        return (self.config.public_url or self.db.get_meta("public_url", "") or "").strip().rstrip("/")

    def set_public_url(self, url: str) -> None:
        self.db.set_meta("public_url", (url or "").strip().rstrip("/"))

    def redirect_uri(self, origin: str) -> str:
        base = self.public_url() or origin.rstrip("/")
        return base + "/api/oauth/callback"

    def status(self, origin: str) -> dict[str, Any]:
        out: dict[str, Any] = {"public_url": self.public_url(), "redirect_uri": self.redirect_uri(origin), "providers": {}}
        for key, p in PROVIDERS.items():
            cid, secret = self.credentials(key)
            out["providers"][key] = {
                "label": p["label"],
                "configured": bool(cid and secret),
                "client_id": cid,
                "has_secret": bool(secret),
                "from_env": bool(getattr(self.config, f"{key}_client_id", "") or getattr(self.config, f"{key}_client_secret", "")),
                "help": p["help"],
            }
        return out

    # ---------- 授权流程 ----------
    def create_state(self, provider: str, session_key: str) -> str:
        state = secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._states.items() if now - v["created"] > 900]:
                self._states.pop(k, None)
            self._states[state] = {"provider": provider, "session": session_key, "created": now}
        return state

    def consume_state(self, state: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._states.pop(state, None)
        if not rec:
            return None
        if time.time() - rec["created"] > 900:
            return None
        return rec

    def build_auth_url(self, provider: str, redirect_uri: str, state: str, login_hint: str = "") -> str:
        if provider not in PROVIDERS:
            raise OAuthError("不支持的 OAuth 服务商")
        client_id, secret = self.credentials(provider)
        if not (client_id and secret):
            raise OAuthError(f"尚未配置 {PROVIDERS[provider]['label']} OAuth 应用凭据")
        p = PROVIDERS[provider]
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": p.get("authorize_scope") or p["scope"],
            "state": state,
            "response_mode": "query",
        }
        if provider == "google":
            params["access_type"] = "offline"
            params["prompt"] = "consent"
            params["include_granted_scopes"] = "true"
        if login_hint:
            params["login_hint"] = login_hint
        return p["authorize_url"] + "?" + urllib.parse.urlencode(params)

    def exchange_code(self, provider: str, code: str, redirect_uri: str) -> dict[str, Any]:
        p = PROVIDERS[provider]
        client_id, secret = self.credentials(provider)
        data = {
            "client_id": client_id,
            "client_secret": secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        if provider == "microsoft":
            data["scope"] = p["scope"]
        tokens = _http_post_form(p["token_url"], data)
        if not tokens.get("access_token"):
            raise OAuthError("OAuth 未返回 access_token")
        return tokens

    def refresh(self, provider: str, refresh_token: str, scope: str = "") -> dict[str, Any]:
        p = PROVIDERS[provider]
        client_id, secret = self.credentials(provider)
        data = {
            "client_id": client_id,
            "client_secret": secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if provider == "microsoft":
            data["scope"] = scope or p["scope"]
        tokens = _http_post_form(p["token_url"], data)
        if not tokens.get("access_token"):
            raise OAuthError("OAuth 刷新未返回 access_token")
        return tokens

    def resolve_email(self, provider: str, tokens: dict[str, Any]) -> str:
        email_addr = email_from_id_token(tokens.get("id_token", "") or "")
        if email_addr:
            return email_addr
        access = tokens.get("access_token", "")
        if access:
            info = _http_get_json(PROVIDERS[provider]["userinfo_url"], access)
            for key in ("email", "preferred_username", "upn", "name"):
                value = info.get(key)
                if isinstance(value, str) and "@" in value:
                    return value.strip()
        raise OAuthError("无法从授权结果中获取邮箱地址")

    # ---------- 访问令牌缓存 ----------
    def get_access_token(self, account: Any, force: bool = False) -> str:
        return self._get_token(account, self._tokens, "", force)

    def get_graph_token(self, account: Any, force: bool = False) -> str:
        """用同一刷新令牌换取 Microsoft Graph 访问令牌（用于 Outlook 发信）。"""
        return self._get_token(account, self._graph_tokens, "graph_scope", force)

    def _get_token(self, account: Any, cache: dict[int, tuple[str, float]], scope_key: str, force: bool) -> str:
        account_id = int(account["id"])
        provider = account["provider"]
        if provider not in PROVIDERS:
            provider = (MAIL_PROVIDERS.get(provider) or {}).get("oauth_provider", "")
        if provider not in PROVIDERS:
            raise OAuthError("该账户不是 OAuth 账户")
        scope = PROVIDERS[provider].get(scope_key, "") if scope_key else ""
        if scope_key and not scope:
            raise OAuthError("该账户不支持 Microsoft Graph 授权")
        now = time.time()
        with self._lock:
            cached = cache.get(account_id)
            if cached and not force and cached[1] - now > 90:
                return cached[0]
        refresh_token = self.crypto.decrypt(account["secret_enc"] or "")
        if not refresh_token:
            raise OAuthError("OAuth 刷新令牌缺失，请重新授权该邮箱")
        tokens = self.refresh(provider, refresh_token, scope)
        access = tokens["access_token"]
        expires_in = float(tokens.get("expires_in", 3600) or 3600)
        with self._lock:
            cache[account_id] = (access, now + expires_in)
        new_refresh = tokens.get("refresh_token")
        if new_refresh and new_refresh != refresh_token:
            self.db.execute("UPDATE accounts SET secret_enc=? WHERE id=?", (self.crypto.encrypt(new_refresh), account_id))
        return access

    def invalidate(self, account_id: int) -> None:
        with self._lock:
            self._tokens.pop(int(account_id), None)
            self._graph_tokens.pop(int(account_id), None)


def graph_send_mail(access_token: str, message: dict[str, Any]) -> str:
    """通过 Microsoft Graph 创建草稿并发送，返回服务端分配的 internetMessageId。"""
    created = _graph_request("POST", "https://graph.microsoft.com/v1.0/me/messages", access_token, message)
    draft_id = str(created.get("id") or "")
    if not draft_id:
        raise GraphError("Microsoft Graph 未返回草稿 ID")
    _graph_request(
        "POST",
        "https://graph.microsoft.com/v1.0/me/messages/" + urllib.parse.quote(draft_id, safe="") + "/send",
        access_token,
    )
    return str(created.get("internetMessageId") or "")


def _graph_request(method: str, url: str, access_token: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json", "User-Agent": "x-mail/1.0"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    raw = ""
    last_exc: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", "replace")
            last_exc = None
            break
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            last_exc = None
            try:
                err = json.loads(raw).get("error") or {}
                desc = err.get("message") or raw
            except Exception:  # noqa: BLE001
                desc = raw
            raise GraphError(f"Microsoft Graph 返回错误（{exc.code}）：{str(desc)[:240]}", exc.code) from exc
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
    if last_exc is not None:
        raise GraphError(f"无法连接 Microsoft Graph 服务：{last_exc}") from last_exc
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
