"""业务域 Mixin：AccountsMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import re
import shutil
from urllib.parse import quote

from .. import imap_client, smtp_client
from ..errors import ApiError
from ..imap_client import MailError, describe_error
from ..oauth import PROVIDERS as OAUTH_PROVIDERS, OAUTH_META as OAUTH_META_MAP
from ..providers import ACCOUNT_COLORS, PROVIDERS, detect_provider, provider_public
from ._shared import COLOR_RE, EMAIL_RE, log
from typing import Any



class AccountsMixin:
    def _account_row(self, account_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM accounts WHERE id=?", (int(account_id),))
        if row is None:
            raise ApiError("邮箱账户不存在", 404)
        return row

    def account_public(self, row: Any, *, unread: int | None = None, total: int | None = None) -> dict[str, Any]:
        provider = row["provider"]
        label = PROVIDERS.get(provider, {}).get("label", "演示邮箱" if provider == "demo" else "自定义邮箱")
        out: dict[str, Any] = {
            "id": int(row["id"]),
            "email": row["email"],
            "display_name": row["display_name"],
            "provider": provider,
            "provider_label": label,
            "color": row["color"],
            "auth_type": row["auth_type"],
            "imap_host": row["imap_host"],
            "imap_port": int(row["imap_port"]),
            "imap_security": row["imap_security"],
            "smtp_host": row["smtp_host"],
            "smtp_port": int(row["smtp_port"]),
            "smtp_security": row["smtp_security"],
            "username": row["username"],
            "enabled": bool(row["enabled"]),
            "created_at": row["created_at"],
            "last_sync_at": row["last_sync_at"],
            "last_error": row["last_error"],
            "syncing": self.sync.is_syncing(int(row["id"])),
            "is_demo": provider == "demo",
        }
        if unread is not None:
            out["unread"] = int(unread)
        if total is not None:
            out["total"] = int(total)
        return out

    def list_accounts(self) -> list[dict[str, Any]]:
        now = self._now()
        rows = self.db.query(
            "SELECT a.*, COALESCE(c.total, 0) AS xmail_total, COALESCE(c.unread, 0) AS xmail_unread "
            "FROM accounts a LEFT JOIN ("
            "SELECT account_id, COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END), 0) AS unread "
            "FROM messages WHERE folder_role='inbox' AND category<>'promo' "
            "AND (snoozed_until IS NULL OR snoozed_until <= ?) GROUP BY account_id"
            ") c ON c.account_id=a.id ORDER BY a.id",
            (now,),
        )
        return [
            self.account_public(r, unread=int(r["xmail_unread"] or 0), total=int(r["xmail_total"] or 0))
            for r in rows
        ]

    def _validate_connection_fields(self, data: dict[str, Any]) -> dict[str, Any]:
        def text(key: str, label: str, required: bool = True, limit: int = 255) -> str:
            value = str(data.get(key) or "").strip()
            if required and not value:
                raise ApiError(f"{label}不能为空")
            return value[:limit]

        def port(key: str, default: int) -> int:
            raw = data.get(key, default)
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise ApiError("端口必须是数字") from None
            if not (1 <= value <= 65535):
                raise ApiError("端口范围应为 1-65535")
            return value

        def security(key: str) -> str:
            value = str(data.get(key) or "ssl").lower()
            if value not in ("ssl", "starttls", "none"):
                raise ApiError("加密方式仅支持 ssl、starttls 或 none")
            return value

        return {
            "imap_host": text("imap_host", "IMAP 服务器"),
            "imap_port": port("imap_port", 993),
            "imap_security": security("imap_security"),
            "smtp_host": text("smtp_host", "SMTP 服务器"),
            "smtp_port": port("smtp_port", 465),
            "smtp_security": security("smtp_security"),
        }

    def _validate_new_account(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        email_addr = str(data.get("email") or "").strip().lower()
        if not email_addr or not EMAIL_RE.match(email_addr):
            raise ApiError("请输入有效的邮箱地址")
        provider = str(data.get("provider") or "").strip()
        if provider not in PROVIDERS:
            provider = detect_provider(email_addr)
        p = PROVIDERS[provider]
        auth_type = str(data.get("auth_type") or "password").strip()
        if auth_type not in ("password", "oauth2"):
            raise ApiError("不支持的认证方式")
        if auth_type == "oauth2":
            raise ApiError("OAuth 邮箱请使用「授权登录」方式添加")
        if auth_type not in p.get("auth_modes", []):
            raise ApiError(f"{p['label']} 不支持密码/授权码登录，请使用授权登录")
        secret = str(data.get("secret") or "").strip()
        if not secret:
            raise ApiError("请填写授权码/密码")
        conn = self._validate_connection_fields(data)
        username = str(data.get("username") or "").strip() or email_addr
        display_name = str(data.get("display_name") or "").strip()[:80] or email_addr.split("@")[0]
        color = str(data.get("color") or "").strip()
        if not COLOR_RE.match(color):
            existing = {r["color"] for r in self.db.query("SELECT color FROM accounts")}
            choices = [c for c in ACCOUNT_COLORS if c not in existing] or ACCOUNT_COLORS
            count = int(self.db.scalar("SELECT COUNT(*) FROM accounts", default=0))
            color = choices[count % len(choices)]
        return {
            "email": email_addr,
            "display_name": display_name,
            "provider": provider,
            "color": color,
            "auth_type": auth_type,
            "secret": secret,
            "username": username[:320],
            **conn,
        }

    def test_account(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        email_addr = str(data.get("email") or "").strip()
        if not email_addr or not EMAIL_RE.match(email_addr):
            raise ApiError("请输入有效的邮箱地址")
        username = str(data.get("username") or "").strip() or email_addr
        secret = str(data.get("secret") or "").strip()
        if not secret:
            raise ApiError("请填写授权码/密码")
        conn = self._validate_connection_fields(data)
        imap_ok = smtp_ok = False
        imap_error = smtp_error = ""
        extra: dict[str, Any] = {}
        try:
            info = imap_client.test_connection(conn["imap_host"], conn["imap_port"], conn["imap_security"], username, secret)
            imap_ok = True
            extra = info
        except MailError as exc:
            imap_error = str(exc)
        except Exception as exc:  # noqa: BLE001
            imap_error = describe_error(exc, "测试 IMAP")
        if imap_ok:
            try:
                smtp_client.test_connection(conn["smtp_host"], conn["smtp_port"], conn["smtp_security"], username, secret)
                smtp_ok = True
            except MailError as exc:
                smtp_error = str(exc)
            except Exception as exc:  # noqa: BLE001
                smtp_error = describe_error(exc, "测试 SMTP")
        return {
            "ok": imap_ok and smtp_ok,
            "imap_ok": imap_ok,
            "smtp_ok": smtp_ok,
            "imap_error": imap_error,
            "smtp_error": smtp_error,
            **extra,
        }

    def create_account(self, data: dict[str, Any]) -> dict[str, Any]:
        vals = self._validate_new_account(data)
        existing = self.db.query_one("SELECT id FROM accounts WHERE lower(email)=lower(?)", (vals["email"],))
        if existing:
            raise ApiError("该邮箱已添加，无需重复添加", 409)
        secret_enc = self.crypto.encrypt(vals.pop("secret"))
        now = self.db.now()
        cur = self.db.execute(
            "INSERT INTO accounts(email, display_name, provider, color, auth_type, secret_enc, imap_host, imap_port, "
            "imap_security, smtp_host, smtp_port, smtp_security, username, enabled, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (
                vals["email"], vals["display_name"], vals["provider"], vals["color"], vals["auth_type"], secret_enc,
                vals["imap_host"], vals["imap_port"], vals["imap_security"], vals["smtp_host"], vals["smtp_port"],
                vals["smtp_security"], vals["username"], now,
            ),
        )
        row = self._account_row(int(cur.lastrowid))
        return self.account_public(row, unread=0, total=0)

    def create_oauth_account(self, provider: str, tokens: dict[str, Any]) -> dict[str, Any]:
        if provider not in OAUTH_PROVIDERS:
            raise ApiError("不支持的授权服务商")
        email_addr = self.oauth.resolve_email(provider, tokens).lower()
        refresh_token = tokens.get("refresh_token") or ""
        if not refresh_token:
            raise ApiError("授权结果未包含刷新令牌，请重新授权（Google 需在授权页勾选同意离线访问）")
        existing = self.db.query_one("SELECT id FROM accounts WHERE lower(email)=lower(?)", (email_addr,))
        if existing:
            raise ApiError("该邮箱已添加；如需重新授权，请先在设置中删除原账户", 409)
        p = OAUTH_PROVIDERS[provider]
        key = str(OAUTH_META_MAP.get(provider, {}).get("account_provider_key") or provider)
        existing_colors = {r["color"] for r in self.db.query("SELECT color FROM accounts")}
        choices = [c for c in ACCOUNT_COLORS if c not in existing_colors] or ACCOUNT_COLORS
        count = int(self.db.scalar("SELECT COUNT(*) FROM accounts", default=0))
        now = self.db.now()
        cur = self.db.execute(
            "INSERT INTO accounts(email, display_name, provider, color, auth_type, secret_enc, imap_host, imap_port, "
            "imap_security, smtp_host, smtp_port, smtp_security, username, enabled, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (
                email_addr, email_addr.split("@")[0], key, choices[count % len(choices)], "oauth2",
                self.crypto.encrypt(refresh_token), p["imap_host"], int(p["imap_port"]), p["imap_security"],
                p["smtp_host"], int(p["smtp_port"]), p["smtp_security"], email_addr, now,
            ),
        )
        row = self._account_row(int(cur.lastrowid))
        return self.account_public(row, unread=0, total=0)

    def update_account(self, account_id: int, data: dict[str, Any]) -> dict[str, Any]:
        row = self._account_row(account_id)
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        sets: list[str] = []
        params: list[Any] = []
        if "display_name" in data:
            name = str(data.get("display_name") or "").strip()[:80]
            sets.append("display_name=?"); params.append(name or row["email"].split("@")[0])
        if "color" in data:
            color = str(data.get("color") or "").strip()
            if not COLOR_RE.match(color):
                raise ApiError("颜色格式无效")
            sets.append("color=?"); params.append(color)
        if "enabled" in data:
            sets.append("enabled=?"); params.append(1 if data.get("enabled") else 0)
        if row["auth_type"] != "oauth2":
            if data.get("secret"):
                sets.append("secret_enc=?"); params.append(self.crypto.encrypt(str(data["secret"]).strip()))
                sets.append("last_error=?"); params.append(None)
            conn_keys = ("imap_host", "imap_port", "imap_security", "smtp_host", "smtp_port", "smtp_security")
            if any(k in data for k in conn_keys):
                merged = {k: data.get(k, row[k]) for k in conn_keys}
                conn = self._validate_connection_fields(merged)
                for k, v in conn.items():
                    sets.append(f"{k}=?"); params.append(v)
                sets.append("last_error=?"); params.append(None)
            if data.get("username"):
                sets.append("username=?"); params.append(str(data["username"]).strip()[:320])
        if sets:
            params.append(int(account_id))
            self.db.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE id=?", params)
        row = self._account_row(account_id)
        return self.account_public(row)

    def delete_account(self, account_id: int) -> None:
        row = self._account_row(account_id)
        self.db.execute(
            "DELETE FROM jobs WHERE dedupe_key IN (SELECT 'snooze:' || id FROM messages WHERE account_id=?)",
            (int(account_id),),
        )
        self.db.execute("DELETE FROM accounts WHERE id=?", (int(account_id),))
        shutil.rmtree(self.data_dir / "mail" / str(int(account_id)), ignore_errors=True)
        self.oauth.invalidate(int(account_id))

    def providers_public(self) -> list[dict[str, Any]]:
        out = []
        for key in PROVIDERS:
            p = provider_public(key)
            okey = p.get("oauth_provider") or ""
            p["oauth_configured"] = bool(okey and self.oauth.configured(okey))
            if okey:
                p["oauth_label"] = (OAUTH_PROVIDERS.get(okey) or {}).get("label", okey)
            out.append(p)
        return out

    # ---------- 供 HTTP 路由调用的公开门面（不暴露 oauth/sync/私有 DAO） ----------
    SYNC_SCOPES = ("inbox", "full")

    def request_sync_public(
        self, account_id: int | None = None, scope: str = "inbox", *, force_reconcile: bool = True,
    ) -> dict[str, Any]:
        scope = str(scope or "inbox").strip().lower()
        if scope not in self.SYNC_SCOPES:
            raise ApiError("同步范围只能是 inbox 或 full", 400)
        aid: int | None = None
        if account_id is not None:
            aid = int(account_id)
            self._account_row(aid)
        return self.sync.request_sync(aid, scope=scope, force_reconcile=force_reconcile)

    def sync_status_public(self) -> dict[str, Any]:
        return self.sync.status()

    def oauth_status_public(self, origin: str) -> dict[str, Any]:
        return self.oauth.status(origin)

    def save_oauth_settings(self, data: dict[str, Any]) -> None:
        for prov in OAUTH_PROVIDERS:
            keys = (f"{prov}_client_id", f"{prov}_client_secret", f"clear_{prov}_secret")
            if any(k in data for k in keys):
                cid = str(data.get(f"{prov}_client_id", self.oauth.credentials(prov)[0]) or "").strip()
                secret = data.get(f"{prov}_client_secret")
                self.oauth.save_credentials(
                    prov, cid, str(secret) if secret else None, bool(data.get(f"clear_{prov}_secret")),
                )
        if "public_url" in data:
            url = str(data.get("public_url") or "").strip().rstrip("/")
            if url and not re.match(r"^https?://[^\s/]+(/[^\s]*)?$", url):
                raise ApiError("回调基地址必须是 http(s) URL")
            self.oauth.set_public_url(url)

    def start_oauth_flow(self, provider: str, session_key: str, origin: str, login_hint: str = "") -> dict[str, str]:
        if provider not in OAUTH_PROVIDERS:
            raise ApiError("接口不存在", 404)
        if not self.oauth.configured(provider):
            raise ApiError(f"尚未配置 {OAUTH_PROVIDERS[provider]['label']} OAuth 应用凭据，请先到设置中填写")
        redirect_uri = self.oauth.redirect_uri(origin)
        state = self.oauth.create_state(provider, session_key)
        url = self.oauth.build_auth_url(provider, redirect_uri, state, str(login_hint or ""))
        return {"url": url, "redirect_uri": redirect_uri}

    def oauth_callback_redirect(
        self, qs: dict[str, list[str]], token: str, origin: str, session_key: str, authenticated: bool,
    ) -> str:
        def fail(message: str) -> str:
            return "/?oauth=error&message=" + quote(str(message)[:300])

        if not authenticated:
            return fail("登录状态已失效，请重新登录后再授权")
        if qs.get("error"):
            return fail((qs.get("error_description") or qs.get("error") or ["授权被取消"])[0])
        state = (qs.get("state") or [""])[0]
        code = (qs.get("code") or [""])[0]
        rec = self.oauth.consume_state(state)
        if not rec or rec.get("session") != session_key:
            return fail("授权状态已失效，请返回设置重试")
        provider = rec["provider"]
        redirect_uri = self.oauth.redirect_uri(origin)
        try:
            tokens = self.oauth.exchange_code(provider, code, redirect_uri)
            account = self.create_oauth_account(provider, tokens)
            try:
                self.sync.request_sync(int(account["id"]))
            except Exception:  # noqa: BLE001
                pass
            return "/?oauth=ok&account_id=" + str(account["id"])
        except Exception as exc:  # noqa: BLE001
            log.warning("oauth callback failed: %s", exc)
            return fail(str(exc))
