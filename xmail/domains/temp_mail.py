"""业务域 Mixin：TempMailMixin（临时邮箱：经 Cloudflare temp-mail Worker 代理）。

上游 API（api.mail.mintmac.com，Cloudflare Worker）：
- 公开：POST /api/session（{password} -> {token, expiresAt}）
- Bearer：GET /api/bootstrap（域名 + 邮箱列表 + 当前邮箱邮件）、GET /api/sync（邮箱列表 + 当前邮箱邮件）、
  POST /api/mailboxes、PATCH|DELETE /api/mailboxes/<id>、.../messages/<mid>、.../messages/<mid>/read、
  /api/mailboxes/<id>/attachments/<aid>

访问密码与接口地址保存在服务端（meta 表加密存储 / 环境变量），浏览器只与 X-Mail 通信，不直连上游。
"""
from __future__ import annotations

import json
import re
import threading
import urllib.parse
from typing import Any

from .. import net_guard
from ..errors import ApiError
from ..parser import (
    harden_blocked_fragment,
    remote_resource_count,
    render_email_document,
    sanitize_email_html,
    strip_html,
    text_to_html,
)

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LOCAL_PART_RE = re.compile(r"^[a-z0-9]$|^[a-z0-9][a-z0-9._-]*[a-z0-9]$")
_DOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,253}$")
_CTYPE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+-]*/[A-Za-z0-9][A-Za-z0-9.+-]*$")
_EMAIL_IN_TEXT_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
_TOKEN_LOCK_GUARD = threading.Lock()


class TempMailMixin:
    DEFAULT_TEMPMAIL_API_BASE = "https://api.mail.mintmac.com"
    TEMPMAIL_API_BASE_KEY = "tempmail.api_base"
    TEMPMAIL_PASSWORD_KEY = "tempmail.password_enc"

    # ---------- 配置：接口地址与访问密码 ----------

    def _tempmail_api_base_from_env(self) -> bool:
        return bool(str(getattr(self.config, "tempmail_api_base", "") or "").strip())

    def _tempmail_password_from_env(self) -> bool:
        return bool(str(getattr(self.config, "tempmail_password", "") or "").strip())

    @staticmethod
    def _tempmail_validate_base(raw: Any) -> str:
        value = str(raw or "").strip().rstrip("/")
        if not value:
            raise ApiError("临时邮箱接口地址不能为空", 400, "tempmail_bad_base")
        try:
            parts = urllib.parse.urlsplit(value)
        except ValueError:
            raise ApiError("临时邮箱接口地址无效", 400, "tempmail_bad_base") from None
        if parts.scheme.lower() != "https" or not parts.hostname:
            raise ApiError("临时邮箱接口地址必须是 HTTPS 地址", 400, "tempmail_bad_base")
        if parts.username is not None or parts.password is not None:
            raise ApiError("临时邮箱接口地址不能包含用户名或密码", 400, "tempmail_bad_base")
        try:
            port = parts.port
        except ValueError:
            raise ApiError("临时邮箱接口地址端口无效", 400, "tempmail_bad_base") from None
        if port not in (None, 443):
            raise ApiError("临时邮箱接口地址只允许使用 443 端口", 400, "tempmail_bad_base")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise ApiError("临时邮箱接口地址不能带路径、查询或片段", 400, "tempmail_bad_base")
        return value

    def _tempmail_api_base(self) -> str:
        env = str(getattr(self.config, "tempmail_api_base", "") or "").strip()
        if env:
            return self._tempmail_validate_base(env)
        saved = str(self.db.get_meta(self.TEMPMAIL_API_BASE_KEY, "") or "").strip()
        if saved:
            try:
                return self._tempmail_validate_base(saved)
            except ApiError:
                pass
        return self.DEFAULT_TEMPMAIL_API_BASE

    def _tempmail_password(self) -> str:
        env = str(getattr(self.config, "tempmail_password", "") or "").strip()
        if env:
            return env
        enc = self.db.get_meta(self.TEMPMAIL_PASSWORD_KEY, "")
        if enc:
            try:
                return str(self.crypto.decrypt(enc) or "").strip()
            except ValueError:
                return ""
        return ""

    def tempmail_status(self) -> dict[str, Any]:
        base_err = ""
        try:
            base = self._tempmail_api_base()
        except ApiError as exc:
            base = str(getattr(self.config, "tempmail_api_base", "") or "").strip()
            base_err = exc.message
        has_password = bool(self._tempmail_password())
        return {
            "api_base": base,
            "default_api_base": self.DEFAULT_TEMPMAIL_API_BASE,
            "api_base_from_env": self._tempmail_api_base_from_env(),
            "api_base_error": base_err,
            "configured": has_password and not base_err,
            "has_password": has_password,
            "password_from_env": self._tempmail_password_from_env(),
        }

    def tempmail_save_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        changed = False
        if "api_base" in data:
            raw = str(data.get("api_base") or "").strip()
            if self._tempmail_api_base_from_env():
                if raw and raw.rstrip("/") != self._tempmail_api_base():
                    raise ApiError(
                        "临时邮箱接口地址由环境变量 XMAIL_TEMPMAIL_API_BASE 指定，不能在此修改",
                        400, "tempmail_env_locked",
                    )
            elif raw:
                base = self._tempmail_validate_base(raw)
                if base != str(self.db.get_meta(self.TEMPMAIL_API_BASE_KEY, "") or "").strip():
                    self.db.set_meta(self.TEMPMAIL_API_BASE_KEY, base)
                    changed = True
            elif self.db.get_meta(self.TEMPMAIL_API_BASE_KEY, ""):
                self.db.delete_meta(self.TEMPMAIL_API_BASE_KEY)
                changed = True
        if data.get("clear_password"):
            if self._tempmail_password_from_env():
                raise ApiError(
                    "临时邮箱访问密码由环境变量 XMAIL_TEMPMAIL_PASSWORD 指定，不能在此清除",
                    400, "tempmail_env_locked",
                )
            if self.db.get_meta(self.TEMPMAIL_PASSWORD_KEY, ""):
                self.db.delete_meta(self.TEMPMAIL_PASSWORD_KEY)
                changed = True
        elif "password" in data:
            password = str(data.get("password") or "")
            if password:
                if len(password) > 512:
                    raise ApiError("临时邮箱访问密码过长", 400)
                if self._tempmail_password_from_env():
                    raise ApiError(
                        "临时邮箱访问密码由环境变量 XMAIL_TEMPMAIL_PASSWORD 指定，不能在此修改",
                        400, "tempmail_env_locked",
                    )
                self.db.set_meta(self.TEMPMAIL_PASSWORD_KEY, self.crypto.encrypt(password))
                changed = True
        if changed:
            self._tempmail_reset_token()
        return self.tempmail_status()

    # ---------- 会话令牌（内存缓存，过期前 120 秒重登） ----------

    def _tempmail_token_cache(self) -> dict[str, Any]:
        state = getattr(self, "_tempmail_session", None)
        if isinstance(state, dict):
            return state
        with _TOKEN_LOCK_GUARD:
            state = getattr(self, "_tempmail_session", None)
            if not isinstance(state, dict):
                state = {"token": "", "expires_at": 0, "api_base": ""}
                self._tempmail_session = state
            return state

    def _tempmail_token_lock(self) -> threading.Lock:
        """串行化上游登录：并发请求共用一次登录令牌，避免重复登录触发上游限流。"""
        lock = getattr(self, "_tempmail_login_lock", None)
        if lock is None:
            with _TOKEN_LOCK_GUARD:
                lock = getattr(self, "_tempmail_login_lock", None)
                if lock is None:
                    lock = threading.Lock()
                    self._tempmail_login_lock = lock
        return lock

    def _tempmail_reset_token(self) -> None:
        with self._tempmail_token_lock():
            state = self._tempmail_token_cache()
            state["token"] = ""
            state["expires_at"] = 0
            state["api_base"] = ""

    def _tempmail_login(self, password: str) -> tuple[str, int]:
        resp = self._tempmail_http("POST", "/api/session", json_body={"password": password}, timeout=15.0)
        payload = self._tempmail_body_json(resp)
        if resp.status == 429:
            retry = self._tempmail_int(payload.get("retryAfter") if isinstance(payload, dict) else 0, 0)
            msg = "临时邮箱登录尝试过于频繁，请稍后再试"
            if retry > 0:
                msg = f"临时邮箱登录尝试过于频繁，请 {retry} 秒后再试"
            raise ApiError(msg, 429, "tempmail_rate_limited")
        if resp.status in (400, 401):
            raise ApiError("临时邮箱访问密码不正确", 400, "tempmail_invalid_password")
        if resp.status >= 400:
            raise self._tempmail_upstream_error(resp, payload)
        if not isinstance(payload, dict) or not payload.get("token"):
            raise ApiError("临时邮箱服务返回了异常响应", 502, "tempmail_bad_response")
        token = str(payload.get("token") or "")
        expires_at = self._tempmail_int(payload.get("expiresAt"), 0)
        return token, expires_at

    def _tempmail_token(self, *, force: bool = False, stale: str = "") -> str:
        """取上游会话令牌；并发时只登录一次。

        force=True 表示调用方刚用 stale 令牌收到了 401：拿到锁后若别的线程已经
        换上了新令牌（与 stale 不同），直接复用它，不再重复登录。
        """
        password = self._tempmail_password()
        if not password:
            raise ApiError("请先在「设置 → 临时邮箱」填写访问密码", 400, "tempmail_not_configured")
        base = self._tempmail_api_base()
        state = self._tempmail_token_cache()
        now = self._now()
        if (
            not force
            and state.get("token")
            and state.get("api_base") == base
            and self._tempmail_int(state.get("expires_at"), 0) - 120 > now
        ):
            return str(state["token"])
        with self._tempmail_token_lock():
            state = self._tempmail_token_cache()
            now = self._now()
            cached = str(state.get("token") or "")
            valid = (
                bool(cached)
                and state.get("api_base") == base
                and self._tempmail_int(state.get("expires_at"), 0) - 120 > now
            )
            if valid and (not force or (stale and cached != stale)):
                return cached
            token, expires_at = self._tempmail_login(password)
            if expires_at <= now:
                expires_at = now + 3600
            state.update({"token": token, "expires_at": expires_at, "api_base": base})
            return token

    # ---------- 上游 HTTP（统一走 net_guard） ----------

    def _tempmail_http(
        self, method: str, path: str, *, json_body: Any = None, token: str = "",
        timeout: float = 20.0, max_bytes: int = 262144,
    ) -> net_guard.NetResponse:
        url = self._tempmail_api_base() + path
        headers = {"Accept": "application/json"}
        body: bytes | None = None
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            return net_guard.safe_request(
                method, url, headers=headers, body=body, timeout=timeout, max_bytes=max_bytes,
                resolver=self.net_resolver, connector=self.net_connector,
                allowed_methods=("GET", "POST", "PATCH", "DELETE"),
                bearer_token=(token or None),
            )
        except net_guard.NetGuardError:
            raise ApiError("临时邮箱接口地址无效或不被允许", 400, "tempmail_bad_base") from None
        except net_guard.NetRequestError as exc:
            text = str(exc)
            if "响应内容过大" in text:
                raise ApiError("临时邮箱返回的内容过大", 413, "tempmail_too_large") from None
            raise ApiError(f"无法连接临时邮箱服务：{text}", 502, "tempmail_unreachable") from None

    @staticmethod
    def _tempmail_body_json(resp: net_guard.NetResponse) -> Any:
        if not resp.body:
            return {}
        try:
            return json.loads(resp.body.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _tempmail_int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _tempmail_upstream_error(self, resp: net_guard.NetResponse, payload: Any) -> ApiError:
        status = int(resp.status)
        raw = ""
        if isinstance(payload, dict):
            raw = str(payload.get("error") or payload.get("message") or "")
        low = raw.lower()
        if status == 401:
            return ApiError("临时邮箱访问密码不正确或会话已失效", 400, "tempmail_invalid_password")
        if status == 429:
            retry = self._tempmail_int(payload.get("retryAfter") if isinstance(payload, dict) else 0, 0)
            msg = "临时邮箱请求过于频繁，请稍后再试"
            if retry > 0:
                msg = f"临时邮箱请求过于频繁，请 {retry} 秒后再试"
            return ApiError(msg, 429, "tempmail_rate_limited")
        if status == 409 or "already exists" in low:
            return ApiError("该临时邮箱地址已存在", 409, "tempmail_conflict")
        if status == 410:
            return ApiError("临时邮箱附件内容已过期或被清理", 410, "tempmail_gone")
        if status == 404:
            return ApiError("临时邮箱资源不存在或已删除", 404, "tempmail_not_found")
        if status == 403:
            return ApiError("临时邮箱服务拒绝了请求", 502, "tempmail_forbidden")
        if status == 400:
            if "domain is not allowed" in low:
                return ApiError("该域名不在临时邮箱允许的域名列表中", 400, "tempmail_domain_not_allowed")
            if raw:
                return ApiError(f"临时邮箱服务拒绝了请求：{raw[:200]}", 400, "tempmail_bad_request")
            return ApiError("临时邮箱服务拒绝了请求", 400, "tempmail_bad_request")
        return ApiError(f"临时邮箱服务返回错误（HTTP {status}）", 502, "tempmail_upstream")

    def _tempmail_authed_http(
        self, method: str, path: str, *, json_body: Any = None,
        timeout: float = 20.0, max_bytes: int = 262144,
    ) -> net_guard.NetResponse:
        """带会话令牌的上游请求：401 时强制换一次令牌并重放。"""
        token = self._tempmail_token()
        resp = self._tempmail_http(method, path, json_body=json_body, token=token, timeout=timeout, max_bytes=max_bytes)
        if resp.status == 401:
            token = self._tempmail_token(force=True, stale=token)
            resp = self._tempmail_http(method, path, json_body=json_body, token=token, timeout=timeout, max_bytes=max_bytes)
        return resp

    def _tempmail_call(
        self, method: str, path: str, *, json_body: Any = None,
        timeout: float = 20.0, max_bytes: int = 262144,
    ) -> Any:
        resp = self._tempmail_authed_http(method, path, json_body=json_body, timeout=timeout, max_bytes=max_bytes)
        if resp.status >= 400:
            raise self._tempmail_upstream_error(resp, self._tempmail_body_json(resp))
        payload = self._tempmail_body_json(resp)
        if payload is None:
            raise ApiError("临时邮箱服务返回了无法解析的响应", 502, "tempmail_bad_response")
        return payload

    @staticmethod
    def _tempmail_clean_id(value: Any, what: str) -> str:
        ident = str(value or "")
        if not _ID_RE.match(ident):
            raise ApiError(f"{what}无效", 400, "tempmail_bad_id")
        return ident

    # ---------- 设置页：连通性与访问密码测试 ----------

    def tempmail_test(self) -> dict[str, Any]:
        """强制重新登录以验证连通性与访问密码，成功后刷新令牌缓存。"""
        password = self._tempmail_password()
        if not password:
            raise ApiError("请先填写临时邮箱访问密码", 400, "tempmail_not_configured")
        base = self._tempmail_api_base()
        with self._tempmail_token_lock():
            token, expires_at = self._tempmail_login(password)
            now = self._now()
            if expires_at <= now:
                expires_at = now + 3600
            self._tempmail_token_cache().update({"token": token, "expires_at": expires_at, "api_base": base})
        mailbox_count = 0
        try:
            mailbox_count = len(self.tempmail_sync().get("mailboxes") or [])
        except ApiError:
            mailbox_count = 0
        return {
            "ok": True,
            "api_base": self._tempmail_api_base(),
            "expires_at": expires_at,
            "mailbox_count": mailbox_count,
        }

    # ---------- 邮箱（mailbox） ----------

    def tempmail_create_mailbox(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        mode = str(data.get("mode") or "persistent").strip().lower()
        if mode not in ("persistent", "temp"):
            raise ApiError("邮箱模式只能是 persistent 或 temp", 400, "tempmail_bad_mode")
        body: dict[str, Any] = {"mode": mode}
        raw_local = data.get("local_part") if data.get("local_part") is not None else data.get("localPart")
        local_part = str(raw_local or "").strip().lower()
        if local_part:
            if len(local_part) > 32 or ".." in local_part or not _LOCAL_PART_RE.match(local_part):
                raise ApiError(
                    "邮箱前缀只能包含小写字母、数字、点、下划线和连字符，以字母或数字开头结尾（1-32 位）",
                    400, "tempmail_bad_local_part",
                )
            body["localPart"] = local_part
        domain = str(data.get("domain") or "").strip().lower()
        if domain:
            if ".." in domain or not _DOMAIN_RE.match(domain):
                raise ApiError("邮箱域名无效", 400, "tempmail_bad_domain")
            body["domain"] = domain
        label = str(data.get("label") or "").strip()[:40]
        if label:
            body["label"] = label
        created = self._tempmail_call("POST", "/api/mailboxes", json_body=body)
        return created if isinstance(created, dict) else {}

    def tempmail_update_mailbox(self, mailbox_id: str, data: Any) -> dict[str, Any]:
        mailbox_id = self._tempmail_clean_id(mailbox_id, "临时邮箱 ID ")
        if not isinstance(data, dict) or "label" not in data:
            raise ApiError("缺少标签字段", 400, "tempmail_bad_request")
        label = str(data.get("label") or "").strip()[:40]
        payload = self._tempmail_call("PATCH", f"/api/mailboxes/{mailbox_id}", json_body={"label": label})
        out: dict[str, Any] = {"ok": True, "id": mailbox_id, "label": label}
        if isinstance(payload, dict):
            if payload.get("id") is not None:
                out["id"] = str(payload.get("id"))
            if payload.get("label") is not None:
                out["label"] = str(payload.get("label"))
        return out

    def tempmail_delete_mailbox(self, mailbox_id: str) -> dict[str, Any]:
        mailbox_id = self._tempmail_clean_id(mailbox_id, "临时邮箱 ID ")
        payload = self._tempmail_call("DELETE", f"/api/mailboxes/{mailbox_id}")
        out: dict[str, Any] = {"ok": True}
        if isinstance(payload, dict) and payload.get("deletedAt") is not None:
            out["deleted_at"] = payload.get("deletedAt")
        return out

    # ---------- 邮件 ----------

    def _tempmail_parse_page_args(self, limit: Any, before: Any) -> tuple[int, int | None]:
        if limit in (None, ""):
            lim = 50
        else:
            lim = self._tempmail_int(limit, -1)
            if lim < 0:
                raise ApiError("分页参数无效", 400, "tempmail_bad_limit")
        lim = max(1, min(200, lim))
        before_value: int | None = None
        if before not in (None, ""):
            b = self._tempmail_int(before, -1)
            if b < 0:
                raise ApiError("分页参数无效", 400, "tempmail_bad_before")
            if b > 0:
                before_value = b
        return lim, before_value

    def _tempmail_state_query(self, mailbox_id: Any, limit: Any, before: Any) -> str:
        lim, before_value = self._tempmail_parse_page_args(limit, before)
        parts = [f"limit={lim}"]
        mid = str(mailbox_id or "").strip()
        if mid:
            mid = self._tempmail_clean_id(mid, "临时邮箱 ID ")
            parts.append("mailboxId=" + urllib.parse.quote(mid, safe=""))
        if before_value:
            parts.append(f"before={before_value}")
        return "?" + "&".join(parts)

    def _tempmail_page_payload(self, payload: Any, mailbox_id: str = "") -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApiError("临时邮箱服务返回了无法解析的响应", 502, "tempmail_bad_response")
        messages = payload.get("messages")
        out: dict[str, Any] = {
            "messages": messages if isinstance(messages, list) else [],
            "total": self._tempmail_int(payload.get("total"), 0),
            "unread_count": self._tempmail_int(payload.get("unreadCount"), 0),
            "code_count": self._tempmail_int(payload.get("codeCount"), 0),
            "expires_at": payload.get("expiresAt"),
            "has_more": bool(payload.get("hasMore")),
            "next_before": payload.get("nextBefore"),
        }
        mb = str(payload.get("mailboxId") or mailbox_id or "")
        if mb:
            out["mailbox_id"] = mb
        return out

    def tempmail_bootstrap(self, mailbox_id: Any = None, limit: Any = None, before: Any = None) -> dict[str, Any]:
        """上游 GET /api/bootstrap：域名 + 邮箱列表 + 当前邮箱邮件（一次请求）。"""
        path = "/api/bootstrap" + self._tempmail_state_query(mailbox_id, limit, before)
        payload = self._tempmail_call("GET", path)
        if not isinstance(payload, dict):
            raise ApiError("临时邮箱服务返回了无法解析的响应", 502, "tempmail_bad_response")
        domains = payload.get("domains")
        mailboxes = payload.get("mailboxes")
        active = payload.get("active")
        return {
            "domains": [str(d) for d in domains if isinstance(d, str) and d] if isinstance(domains, list) else [],
            "mailboxes": mailboxes if isinstance(mailboxes, list) else [],
            "active": self._tempmail_page_payload(active) if isinstance(active, dict) else None,
        }

    def tempmail_sync(self, mailbox_id: Any = None, limit: Any = None, before: Any = None) -> dict[str, Any]:
        """上游 GET /api/sync：邮箱列表 + 当前邮箱邮件（轮询用，一次请求）。"""
        path = "/api/sync" + self._tempmail_state_query(mailbox_id, limit, before)
        payload = self._tempmail_call("GET", path)
        if not isinstance(payload, dict):
            raise ApiError("临时邮箱服务返回了无法解析的响应", 502, "tempmail_bad_response")
        mailboxes = payload.get("mailboxes")
        active = payload.get("active")
        return {
            "mailboxes": mailboxes if isinstance(mailboxes, list) else [],
            "active": self._tempmail_page_payload(active) if isinstance(active, dict) else None,
        }

    def tempmail_get_message(
        self, mailbox_id: str, message_id: str, *, theme: str = "light", images: bool | None = None,
    ) -> dict[str, Any]:
        mailbox_id = self._tempmail_clean_id(mailbox_id, "临时邮箱 ID ")
        message_id = self._tempmail_clean_id(message_id, "邮件 ID ")
        if theme not in ("light", "dark"):
            raise ApiError("无效的主题")
        payload = self._tempmail_call(
            "GET", f"/api/mailboxes/{mailbox_id}/messages/{message_id}",
            timeout=30.0, max_bytes=MAX_MESSAGE_BYTES,
        )
        if not isinstance(payload, dict):
            raise ApiError("临时邮箱服务返回了无法解析的响应", 502, "tempmail_bad_response")
        body_html = str(payload.get("html_body") or "")
        body_text = str(payload.get("text_body") or "")
        raw_fragment = body_html or text_to_html(body_text)
        if body_html:
            blocked, allowed = sanitize_email_html(body_html)
            blocked_fragment = harden_blocked_fragment(blocked)
            allowed_fragment = allowed or blocked_fragment
        else:
            blocked_fragment = harden_blocked_fragment(raw_fragment)
            allowed_fragment = blocked_fragment
        remote_count = remote_resource_count(raw_fragment, allowed_fragment)
        from_addr = str(payload.get("from_addr") or "")
        match = _EMAIL_IN_TEXT_RE.search(from_addr)
        sender_email = match.group(0).lower() if match else ""
        policy = self.privacy_policy()
        sender_allowed = bool(sender_email) and sender_email in self.image_allowlist()
        if images is True:
            should_load = True
        elif images is False:
            should_load = False
        else:
            should_load = policy == "load" or sender_allowed
        attachments: list[dict[str, Any]] = []
        for item in payload.get("attachments") or []:
            if not isinstance(item, dict):
                continue
            attachment_id = str(item.get("id") or "")
            if not _ID_RE.match(attachment_id):
                continue
            attachments.append({
                "id": attachment_id,
                "filename": str(item.get("filename") or "attachment.bin"),
                "mime_type": str(item.get("mime_type") or "application/octet-stream"),
                "size": self._tempmail_int(item.get("size"), 0),
            })
        out: dict[str, Any] = {
            "id": str(payload.get("id") or message_id),
            "mailbox_id": mailbox_id,
            "from_addr": from_addr,
            "to_addr": str(payload.get("to_addr") or ""),
            "subject": str(payload.get("subject") or ""),
            "received_at": self._tempmail_int(payload.get("received_at"), 0),
            "read_at": payload.get("read_at"),
            "size": self._tempmail_int(payload.get("raw_size"), 0),
            "verification_code": str(payload.get("verification_code") or ""),
            "text_body": body_text,
            "plain_text": (body_text or strip_html(body_html))[:20000],
            "html": render_email_document(blocked_fragment, allow_remote=False, theme=theme),
            "theme": theme,
            "has_remote_images": remote_count > 0,
            "remote_image_count": remote_count,
            "remote_images_blocked": bool(not should_load and remote_count > 0),
            "images_loaded": bool(should_load),
            "image_loading": {"policy": policy, "sender_allowed": sender_allowed, "sender_email": sender_email},
            "attachments": attachments,
        }
        if should_load:
            out["html_images"] = render_email_document(allowed_fragment, allow_remote=True, theme=theme)
        return out

    def tempmail_mark_read(self, mailbox_id: str, message_id: str) -> dict[str, Any]:
        mailbox_id = self._tempmail_clean_id(mailbox_id, "临时邮箱 ID ")
        message_id = self._tempmail_clean_id(message_id, "邮件 ID ")
        payload = self._tempmail_call("POST", f"/api/mailboxes/{mailbox_id}/messages/{message_id}/read")
        out: dict[str, Any] = {"ok": True}
        if isinstance(payload, dict) and payload.get("readAt") is not None:
            out["read_at"] = payload.get("readAt")
        return out

    # ---------- 附件 ----------

    @staticmethod
    def _tempmail_filename_from_disposition(header: str) -> str:
        raw = str(header or "")
        match = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", raw)
        if match:
            try:
                name = urllib.parse.unquote(match.group(1).strip().strip('"'))
                if name:
                    return name[:200]
            except Exception:  # noqa: BLE001
                pass
        match = re.search(r'filename\s*=\s*"([^"]*)"', raw) or re.search(r"filename\s*=\s*([^;]+)", raw)
        if match:
            return match.group(1).strip().strip('"')[:200]
        return ""

    def tempmail_get_attachment(self, mailbox_id: str, attachment_id: str) -> tuple[str, str, bytes]:
        mailbox_id = self._tempmail_clean_id(mailbox_id, "临时邮箱 ID ")
        attachment_id = self._tempmail_clean_id(attachment_id, "附件 ID ")
        path = f"/api/mailboxes/{mailbox_id}/attachments/{attachment_id}"
        resp = self._tempmail_authed_http("GET", path, timeout=45.0, max_bytes=MAX_ATTACHMENT_BYTES)
        if resp.status >= 400:
            raise self._tempmail_upstream_error(resp, self._tempmail_body_json(resp))
        ctype = str(resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if not _CTYPE_RE.match(ctype):
            ctype = "application/octet-stream"
        filename = self._tempmail_filename_from_disposition(str(resp.headers.get("content-disposition") or ""))
        return filename or "attachment.bin", ctype, resp.body
