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
        "scope": "offline_access openid email https://outlook.office.com/IMAP.AccessAsUser.All https://outlook.office.com/SMTP.Send",
        "imap_host": "outlook.office365.com",
        "imap_port": "993",
        "imap_security": "ssl",
        "smtp_host": "smtp.office365.com",
        "smtp_port": "587",
        "smtp_security": "starttls",
        "help": "在 Azure Portal 注册应用（Web 平台），授予 Microsoft Graph 委托权限 offline_access、openid、email，以及 Office 365 Exchange Online 的 IMAP.AccessAsUser.All、SMTP.Send，并创建客户端密码。",
    },
}


def _http_post_form(url: str, data: dict[str, str]) -> dict[str, Any]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "x-mail/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
            desc = payload.get("error_description") or payload.get("error") or raw
        except Exception:  # noqa: BLE001
            desc = raw
        raise OAuthError(f"OAuth 服务返回错误：{str(desc)[:240]}") from exc
    except Exception as exc:  # noqa: BLE001
        raise OAuthError(f"无法连接 OAuth 服务：{exc}") from exc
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
            "scope": p["scope"],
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

    def refresh(self, provider: str, refresh_token: str) -> dict[str, Any]:
        p = PROVIDERS[provider]
        client_id, secret = self.credentials(provider)
        data = {
            "client_id": client_id,
            "client_secret": secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if provider == "microsoft":
            data["scope"] = p["scope"]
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
        account_id = int(account["id"])
        provider = account["provider"]
        if provider not in PROVIDERS:
            provider = (MAIL_PROVIDERS.get(provider) or {}).get("oauth_provider", "")
        if provider not in PROVIDERS:
            raise OAuthError("该账户不是 OAuth 账户")
        now = time.time()
        with self._lock:
            cached = self._tokens.get(account_id)
            if cached and not force and cached[1] - now > 90:
                return cached[0]
        refresh_token = self.crypto.decrypt(account["secret_enc"] or "")
        if not refresh_token:
            raise OAuthError("OAuth 刷新令牌缺失，请重新授权该邮箱")
        tokens = self.refresh(provider, refresh_token)
        access = tokens["access_token"]
        expires_in = float(tokens.get("expires_in", 3600) or 3600)
        with self._lock:
            self._tokens[account_id] = (access, now + expires_in)
        new_refresh = tokens.get("refresh_token")
        if new_refresh and new_refresh != refresh_token:
            self.db.execute("UPDATE accounts SET secret_enc=? WHERE id=?", (self.crypto.encrypt(new_refresh), account_id))
        return access

    def invalidate(self, account_id: int) -> None:
        with self._lock:
            self._tokens.pop(int(account_id), None)
