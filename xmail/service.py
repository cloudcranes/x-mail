"""业务服务层：账户、邮件查询、操作、发信、附件。"""
from __future__ import annotations

import base64
import email.policy
import html as html_lib
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import uuid
import zipfile
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid
from pathlib import Path
from typing import Any

from . import imap_client, smtp_client
from .classifier import CATEGORIES, CATEGORY_LABELS
from .config import Config
from .crypto import Crypto
from .db import Database
from .events import EventBus
from .imap_client import MailError, describe_error
from .oauth import PROVIDERS as OAUTH_PROVIDERS, GraphError, OAuthError, OAuthManager, graph_send_mail
from .parser import extract_attachment, extract_attachments, force_img_no_referrer, render_email_document, sanitize_email_html, strip_html, text_to_html
from .providers import ACCOUNT_COLORS, PROVIDERS, detect_provider, provider_public
from .rules import RuleEngine, RuleNotFound
from .store import _remove_raw, delete_message_rows, ingest_message, raw_abs
from .sync import SyncManager

MAX_UPLOAD = 20 * 1024 * 1024
MAX_TOTAL_ATTACHMENTS = 25 * 1024 * 1024
MAX_ATTACHMENTS = 20
EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$|^[^@\s<>]+@[^@\s<>]+$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
CTYPE_RE = re.compile(r"^[A-Za-z0-9][\w.+-]*/[\w.+-]+$")


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class MailService:
    def __init__(self, config: Config):
        self.config = config
        self.data_dir = Path(config.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "mail").mkdir(exist_ok=True)
        (self.data_dir / "uploads").mkdir(exist_ok=True)
        self.db = Database(self.data_dir / "xmail.db")
        self.crypto = Crypto(self.data_dir, config.master_key)
        self.oauth = OAuthManager(self.db, self.crypto, config)
        self.events = EventBus()
        self.rules = RuleEngine(self.db, self._action_auth)
        self.sync = SyncManager(self.db, self.crypto, self.oauth, self.data_dir, config)
        self.sync.rules = self.rules
        self.sync.events = self.events
        self._contacts_lock = threading.Lock()
        self._contacts_cache: tuple[float, list[dict[str, Any]]] | None = None
        self.cleanup_uploads()

    # ---------- 账户 ----------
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
        rows = self.db.query("SELECT * FROM accounts ORDER BY id")
        counts = {
            int(r["account_id"]): (int(r["total"]), int(r["unread"]))
            for r in self.db.query(
                "SELECT account_id, COUNT(*) AS total, COALESCE(SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END),0) AS unread "
                "FROM messages WHERE folder_role='inbox' AND category<>'promo' GROUP BY account_id"
            )
        }
        out = []
        for r in rows:
            total, unread = counts.get(int(r["id"]), (0, 0))
            out.append(self.account_public(r, unread=unread, total=total))
        return out

    def overview(self) -> dict[str, Any]:
        accounts = self.list_accounts()
        inbox_counts = self.db.query_one(
            "SELECT COUNT(*) AS total, COALESCE(SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END),0) AS unread, "
            "COALESCE(SUM(CASE WHEN flagged=1 THEN 1 ELSE 0 END),0) AS starred, "
            "COALESCE(SUM(CASE WHEN has_attachments=1 THEN 1 ELSE 0 END),0) AS attachments "
            "FROM messages WHERE folder_role='inbox' AND category<>'promo'"
        )
        cat_rows = self.db.query("SELECT category, COUNT(*) AS c FROM messages WHERE folder_role='inbox' GROUP BY category")
        categories = {c: 0 for c in CATEGORIES}
        for r in cat_rows:
            categories[r["category"]] = int(r["c"])
        role_rows = self.db.query("SELECT folder_role, COUNT(*) AS c FROM messages GROUP BY folder_role")
        role_totals = {str(r["folder_role"]): int(r["c"]) for r in role_rows}
        folder_rows = self.db.query(
            "SELECT af.account_id, af.name, af.role, COUNT(m.id) AS total, "
            "COALESCE(SUM(CASE WHEN m.seen=0 THEN 1 ELSE 0 END),0) AS unread "
            "FROM account_folders af LEFT JOIN messages m ON m.account_id=af.account_id AND m.folder=af.name "
            "WHERE af.synced=1 GROUP BY af.account_id, af.name ORDER BY af.account_id, af.name"
        )
        latest = self.db.query_one(
            "SELECT id, subject, sender_name, sender_email, date_ts, seen FROM messages "
            "WHERE folder_role='inbox' AND category<>'promo' ORDER BY id DESC LIMIT 1"
        )
        latest_inbox = None if latest is None else {
            "id": int(latest["id"]),
            "subject": latest["subject"],
            "sender_name": latest["sender_name"],
            "sender_email": latest["sender_email"],
            "date_ts": int(latest["date_ts"]),
            "seen": bool(latest["seen"]),
        }
        return {
            "accounts": accounts,
            "counts": {
                "inbox": int(inbox_counts["total"]),
                "unread": int(inbox_counts["unread"]),
                "starred": int(inbox_counts["starred"]),
                "attachments": int(inbox_counts["attachments"]),
                "sent": role_totals.get("sent", 0),
                "archive": role_totals.get("archive", 0),
                "junk": role_totals.get("junk", 0),
                "trash": role_totals.get("trash", 0),
            },
            "folders": [
                {
                    "account_id": int(r["account_id"]),
                    "name": r["name"],
                    "role": r["role"],
                    "total": int(r["total"]),
                    "unread": int(r["unread"]),
                }
                for r in folder_rows
            ],
            "categories": categories,
            "sync": self.sync.status(),
            "server_time": int(time.time()),
            "demo": self.config.demo,
            "latest_inbox": latest_inbox,
        }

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
        key = "gmail" if provider == "google" else "outlook"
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
        self.db.execute("DELETE FROM accounts WHERE id=?", (int(account_id),))
        shutil.rmtree(self.data_dir / "mail" / str(int(account_id)), ignore_errors=True)
        self.oauth.invalidate(int(account_id))

    # ---------- 邮件查询 ----------
    def _escape_like(self, token: str) -> str:
        return token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _split_search(self, q: str) -> list[str]:
        tokens: list[str] = []
        buf: list[str] = []
        quoted = False
        for ch in q:
            if ch == '"':
                quoted = not quoted
                continue
            if ch.isspace() and not quoted:
                if buf:
                    tokens.append("".join(buf))
                    buf = []
            else:
                buf.append(ch)
        if buf:
            tokens.append("".join(buf))
        return tokens

    def _search_clauses(self, q: Any) -> tuple[list[str], list[Any]]:
        text = str(q or "").strip()[:200]
        clauses: list[str] = []
        params: list[Any] = []
        if not text:
            return clauses, params
        for token in self._split_search(text)[:8]:
            key, sep, value = token.partition(":")
            op = key.lower() if sep else ""
            value = value.strip()
            if op and value:
                pattern = "%" + self._escape_like(value) + "%"
                if op == "from":
                    clauses.append("(m.sender_name LIKE ? ESCAPE '\\' OR m.sender_email LIKE ? ESCAPE '\\')")
                    params.extend([pattern, pattern])
                    continue
                if op == "to":
                    clauses.append("(m.recipients_to LIKE ? ESCAPE '\\' OR m.recipients_cc LIKE ? ESCAPE '\\')")
                    params.extend([pattern, pattern])
                    continue
                if op == "subject":
                    clauses.append("m.subject LIKE ? ESCAPE '\\'")
                    params.append(pattern)
                    continue
                if op == "body":
                    clauses.append("(m.body_text LIKE ? ESCAPE '\\' OR m.snippet LIKE ? ESCAPE '\\')")
                    params.extend([pattern, pattern])
                    continue
                if op == "has" and value.lower() in ("attachment", "attachments", "file", "files"):
                    clauses.append("m.has_attachments=1")
                    continue
                if op == "is":
                    flag = {
                        "unread": "m.seen=0", "read": "m.seen=1",
                        "starred": "m.flagged=1", "flagged": "m.flagged=1", "unstarred": "m.flagged=0",
                    }.get(value.lower())
                    if flag:
                        clauses.append(flag)
                        continue
            pattern = "%" + self._escape_like(token) + "%"
            clauses.append(
                "(m.subject LIKE ? ESCAPE '\\' OR m.sender_name LIKE ? ESCAPE '\\' OR m.sender_email LIKE ? ESCAPE '\\' "
                "OR m.snippet LIKE ? ESCAPE '\\' OR m.body_text LIKE ? ESCAPE '\\' OR m.code_value LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern] * 6)
        return clauses, params

    VIEW_ROLES = {
        "inbox": "inbox", "unread": "inbox", "starred": "inbox", "attachments": "inbox",
        "sent": "sent", "archive": "archive", "junk": "junk", "trash": "trash",
    }

    def _promo_hidden(self, view: str, category: str) -> bool:
        return not category and self.VIEW_ROLES.get(view) == "inbox"

    def _message_filter(self, params: dict[str, Any]) -> tuple[list[str], list[Any], str, str, str]:
        view = str(params.get("view") or "inbox")
        if view not in (*self.VIEW_ROLES, "folder"):
            raise ApiError("无效的视图")
        category = str(params.get("category") or "").strip()
        if category and category not in CATEGORIES:
            raise ApiError("无效的分类")
        where: list[str] = []
        args: list[Any] = []
        folder = str(params.get("folder") or "").strip()[:255]
        account_raw = params.get("account_id")
        account_id: int | None = None
        if account_raw not in (None, "", "all", 0, "0"):
            try:
                account_id = int(account_raw)
            except (TypeError, ValueError):
                raise ApiError("账户参数无效") from None
        if view == "folder":
            if account_id is None:
                raise ApiError("请指定文件夹所属账户")
            if not folder:
                raise ApiError("请指定文件夹")
            where.append("m.account_id=?")
            args.append(account_id)
            where.append("m.folder=?")
            args.append(folder)
        else:
            where.append("m.folder_role=?")
            args.append(self.VIEW_ROLES[view])
            if account_id is not None:
                where.append("m.account_id=?")
                args.append(account_id)
        if view == "unread":
            where.append("m.seen=0")
        elif view == "starred":
            where.append("m.flagged=1")
        elif view == "attachments":
            where.append("m.has_attachments=1")
        clauses, clause_params = self._search_clauses(params.get("q") or "")
        where.extend(clauses)
        args.extend(clause_params)
        return where, args, view, category, folder

    _LIST_COLUMNS = (
        "m.id, m.account_id, m.folder, m.subject, m.sender_name, m.sender_email, m.date_ts, m.snippet, "
        "m.has_attachments, m.code_value, m.category, m.seen, m.flagged, m.size, m.uid IS NOT NULL AS remote"
    )

    def _list_item(self, r: Any) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "account_id": int(r["account_id"]),
            "folder": r["folder"],
            "subject": r["subject"],
            "sender_name": r["sender_name"],
            "sender_email": r["sender_email"],
            "date_ts": int(r["date_ts"]),
            "snippet": r["snippet"],
            "has_attachments": bool(r["has_attachments"]),
            "code_value": r["code_value"],
            "category": r["category"],
            "seen": bool(r["seen"]),
            "flagged": bool(r["flagged"]),
            "size": int(r["size"]),
        }

    def _page_args(self, params: dict[str, Any]) -> tuple[int, int]:
        try:
            limit = max(1, min(100, int(params.get("limit") or 50)))
        except (TypeError, ValueError):
            limit = 50
        try:
            offset = max(0, int(params.get("offset") or 0))
        except (TypeError, ValueError):
            offset = 0
        return limit, offset

    def _category_counts(self, base_sql: str, base_params: list[Any]) -> tuple[dict[str, int], dict[str, int]]:
        cat_rows = self.db.query(
            "SELECT m.category AS category, COUNT(*) AS c, "
            "COALESCE(SUM(CASE WHEN m.seen=0 THEN 1 ELSE 0 END), 0) AS u "
            f"FROM messages m WHERE {base_sql} GROUP BY m.category",
            base_params,
        )
        category_counts = {c: 0 for c in CATEGORIES}
        unread_by_category = {c: 0 for c in CATEGORIES}
        for r in cat_rows:
            key = str(r["category"])
            category_counts[key] = int(r["c"])
            unread_by_category[key] = int(r["u"])
        return category_counts, unread_by_category

    def list_messages(self, params: dict[str, Any]) -> dict[str, Any]:
        thread_key = str(params.get("thread") or "").strip()
        if thread_key:
            if not re.fullmatch(r"[0-9a-f]{24}", thread_key):
                raise ApiError("无效的会话标识")
            return self._list_thread_messages(thread_key, params)
        where, base_params, view, category, folder = self._message_filter(params)
        base_sql = " AND ".join(where)
        category_counts, unread_by_category = self._category_counts(base_sql, base_params)
        total = sum(category_counts.values())
        query_where = base_sql
        query_params = list(base_params)
        if category:
            query_where += " AND m.category=?"
            query_params.append(category)
            total = category_counts[category]
            unread_total = unread_by_category.get(category, 0)
        elif self._promo_hidden(view, category):
            query_where += " AND m.category<>'promo'"
            total = sum(v for k, v in category_counts.items() if k != "promo")
            unread_total = sum(v for k, v in unread_by_category.items() if k != "promo")
        else:
            unread_total = sum(unread_by_category.values())
        limit, offset = self._page_args(params)
        threaded = str(params.get("threads") or "").lower() in ("1", "true", "yes")
        if threaded:
            result = self._list_threads(query_where, query_params, view, category, category_counts, total, limit, offset)
            result["folder"] = folder
            result["unread_total"] = unread_total
            return result
        rows = self.db.query(
            f"SELECT {self._LIST_COLUMNS} FROM messages m WHERE {query_where} "
            "ORDER BY m.date_ts DESC, m.id DESC LIMIT ? OFFSET ?",
            [*query_params, limit, offset],
        )
        return {
            "items": [self._list_item(r) for r in rows],
            "total": total,
            "unread_total": unread_total,
            "offset": offset,
            "limit": limit,
            "category_counts": category_counts,
            "view": view,
            "category": category,
            "folder": folder,
        }

    def _list_thread_messages(self, thread_key: str, params: dict[str, Any]) -> dict[str, Any]:
        scope = {k: params.get(k) for k in ("view", "account_id", "folder", "q", "category")}
        where, base_params, view, category, folder = self._message_filter(scope)
        if category:
            where.append("m.category=?")
            base_params.append(category)
        elif self._promo_hidden(view, category):
            where.append("m.category<>'promo'")
        where.append("m.thread_key=?")
        base_params.append(thread_key)
        base_sql = " AND ".join(where)
        category_counts, unread_by_category = self._category_counts(base_sql, base_params)
        unread_total = sum(unread_by_category.values())
        limit, offset = self._page_args(params)
        rows = self.db.query(
            f"SELECT {self._LIST_COLUMNS} FROM messages m WHERE {base_sql} "
            "ORDER BY m.date_ts DESC, m.id DESC LIMIT ? OFFSET ?",
            [*base_params, limit, offset],
        )
        return {
            "items": [self._list_item(r) for r in rows],
            "total": sum(category_counts.values()),
            "unread_total": unread_total,
            "offset": offset,
            "limit": limit,
            "category_counts": category_counts,
            "view": view,
            "category": category,
            "folder": folder,
        }

    def _list_threads(
        self, query_where: str, query_params: list[Any], view: str, category: str,
        category_counts: dict[str, int], message_total: int, limit: int, offset: int,
    ) -> dict[str, Any]:
        gkey = "(CASE WHEN thread_key<>'' THEN thread_key ELSE 'id:'||id END)"
        thread_total = int(self.db.scalar(
            f"SELECT COUNT(DISTINCT {gkey}) FROM messages m WHERE {query_where}", query_params, default=0,
        ))
        rows = self.db.query(
            f"WITH filtered AS (SELECT m.* FROM messages m WHERE {query_where}), "
            f"ranked AS (SELECT filtered.*, "
            f"COUNT(*) OVER (PARTITION BY {gkey}) AS thread_count, "
            f"SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END) OVER (PARTITION BY {gkey}) AS thread_unread, "
            f"MAX(CASE WHEN flagged=1 THEN 1 ELSE 0 END) OVER (PARTITION BY {gkey}) AS thread_flagged, "
            f"ROW_NUMBER() OVER (PARTITION BY {gkey} ORDER BY date_ts DESC, id DESC) AS rn "
            "FROM filtered) "
            "SELECT * FROM ranked WHERE rn=1 ORDER BY date_ts DESC, id DESC LIMIT ? OFFSET ?",
            [*query_params, limit, offset],
        )
        keys = [str(r["thread_key"]) for r in rows if r["thread_key"]]
        ids_by_key: dict[str, list[int]] = {}
        unread_by_key: dict[str, list[int]] = {}
        if keys:
            marks = ",".join("?" for _ in keys)
            id_rows = self.db.query(
                f"SELECT m.id, m.thread_key, m.seen FROM messages m WHERE {query_where} AND m.thread_key IN ({marks}) "
                "ORDER BY m.date_ts DESC, m.id DESC",
                [*query_params, *keys],
            )
            for r in id_rows:
                tk = str(r["thread_key"])
                ids_by_key.setdefault(tk, []).append(int(r["id"]))
                if not r["seen"]:
                    unread_by_key.setdefault(tk, []).append(int(r["id"]))
        items = []
        for r in rows:
            item = self._list_item(r)
            tk = str(r["thread_key"])
            item["thread_key"] = tk
            item["thread_count"] = int(r["thread_count"])
            item["thread_unread"] = int(r["thread_unread"])
            item["thread_flagged"] = bool(r["thread_flagged"])
            item["thread_ids"] = ids_by_key.get(tk, [int(r["id"])]) if tk else [int(r["id"])]
            item["thread_unread_ids"] = unread_by_key.get(tk, []) if tk else ([] if r["seen"] else [int(r["id"])])
            items.append(item)
        return {
            "items": items,
            "total": thread_total,
            "message_total": message_total,
            "threaded": True,
            "offset": offset,
            "limit": limit,
            "category_counts": category_counts,
            "view": view,
            "category": category,
        }

    def get_message(self, message_id: int, *, images: bool = True, theme: str = "light", compact: bool = False) -> dict[str, Any]:
        if theme not in ("light", "dark"):
            raise ApiError("无效的主题")
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (int(message_id),))
        if row is None:
            raise ApiError("邮件不存在", 404)
        account = self.db.query_one("SELECT * FROM accounts WHERE id=?", (row["account_id"],))
        fragment = row["body_html"] or text_to_html(row["body_text"])
        fragment_images = row["body_html_images"] or fragment
        try:
            to_list = json.loads(row["recipients_to"] or "[]")
            cc_list = json.loads(row["recipients_cc"] or "[]")
            attachments = json.loads(row["attachments_json"] or "[]")
        except Exception:  # noqa: BLE001
            to_list, cc_list, attachments = [], [], []
        out = {
            "id": int(row["id"]),
            "account_id": int(row["account_id"]),
            "folder": row["folder"],
            "folder_role": row["folder_role"] or "inbox",
            "message_id": row["message_id"],
            "in_reply_to": row["in_reply_to"],
            "refs": row["refs"],
            "subject": row["subject"],
            "sender_name": row["sender_name"],
            "sender_email": row["sender_email"],
            "to": to_list,
            "cc": cc_list,
            "date_ts": int(row["date_ts"]),
            "date_raw": row["date_raw"],
            "snippet": row["snippet"],
        }
        if not compact:
            out["body_text"] = row["body_text"]
        out["plain_text"] = row["body_text"] or strip_html(row["body_html"] or "")[:20000]
        if not compact or not images:
            out["html"] = render_email_document(fragment, allow_remote=False, theme=theme)
        out.update({
            "has_remote_images": 'data-xmail-src="' in (row["body_html"] or ""),
            "has_attachments": bool(row["has_attachments"]),
            "attachments": [a for a in attachments if not a.get("inline")],
            "code_value": row["code_value"],
            "category": row["category"],
            "category_label": CATEGORY_LABELS.get(row["category"], row["category"]),
            "seen": bool(row["seen"]),
            "flagged": bool(row["flagged"]),
            "size": int(row["size"]),
            "account": self.account_public(account) if account else None,
        })
        if images:
            out["html_images"] = render_email_document(fragment_images, allow_remote=True, theme=theme)
        return out

    # ---------- 邮件操作 ----------
    def _action_auth(self, account: Any) -> tuple[str, str]:
        if account["auth_type"] == "oauth2":
            return "", self.oauth.get_access_token(account)
        secret = self.crypto.decrypt(account["secret_enc"] or "")
        if not secret:
            raise MailError("邮箱凭据为空")
        return secret, ""

    ACTIONS = ("read", "unread", "star", "unstar", "delete", "archive", "junk", "notjunk", "move")

    def _eligible_accounts(self, action: str, target: str) -> list[int]:
        accounts = self.db.query("SELECT * FROM accounts ORDER BY id")
        if action in ("move", "junk"):
            move_key = f"folder:{target}" if action == "move" else "junk"
            return [int(a["id"]) for a in accounts if self.rules.account_can_move(a, move_key)]
        if action == "archive":
            return [int(a["id"]) for a in accounts]
        return [int(a["id"]) for a in accounts]

    def bulk_action(self, ids: Any, action: str, scope: Any = None, folder: Any = None) -> dict[str, Any]:
        if action not in self.ACTIONS:
            raise ApiError("无效的操作")
        target_name = str(folder or "").strip()[:255]
        if action == "move" and not target_name:
            raise ApiError("请选择目标文件夹")
        remaining: int | None = None
        if scope is not None:
            if not isinstance(scope, dict):
                raise ApiError("无效的操作范围")
            scope_params = {k: scope.get(k) for k in ("view", "category", "account_id", "q", "folder")}
            where, where_args, scope_view, scope_category, _ = self._message_filter(scope_params)
            if scope_category:
                where.append("m.category=?")
                where_args.append(scope_category)
            elif self._promo_hidden(scope_view, scope_category):
                where.append("m.category<>'promo'")
            need = {
                "read": "m.seen=0",
                "unread": "m.seen=1",
                "star": "m.flagged=0",
                "unstar": "m.flagged=1",
                "archive": "m.folder_role NOT IN ('archive','all')",
                "junk": "m.folder_role<>'junk'",
                "notjunk": "m.folder_role<>'inbox'",
                "move": "m.folder<>?",
            }.get(action)
            if action in ("archive", "junk", "notjunk", "move"):
                eligible = self._eligible_accounts(action, target_name)
                if not eligible:
                    return {"ok": True, "updated": 0, "remaining": 0}
                where.append("m.account_id IN (" + ",".join("?" for _ in eligible) + ")")
                where_args.extend(eligible)
            if need:
                where.append(need)
                if action == "move":
                    where_args.append(target_name)
            excludes = scope.get("exclude_ids") or []
            clean_ex: list[int] = []
            seen_ex: set[int] = set()
            if isinstance(excludes, list):
                for v in excludes:
                    try:
                        nid = int(v)
                    except (TypeError, ValueError):
                        continue
                    if nid in seen_ex:
                        continue
                    seen_ex.add(nid)
                    clean_ex.append(nid)
                    if len(clean_ex) > 5000:
                        raise ApiError("排除的邮件过多，请分批操作")
            if clean_ex:
                where.append("m.id NOT IN (" + ",".join("?" for _ in clean_ex) + ")")
                where_args.extend(clean_ex)
            base_sql = " AND ".join(where)
            total_need = int(self.db.scalar(f"SELECT COUNT(*) FROM messages m WHERE {base_sql}", where_args, default=0))
            rows = self.db.query(
                f"SELECT m.* FROM messages m WHERE {base_sql} ORDER BY m.date_ts DESC, m.id DESC LIMIT 200",
                where_args,
            )
            remaining = max(0, total_need - len(rows))
            if not rows:
                return {"ok": True, "updated": 0, "remaining": 0}
        else:
            if not isinstance(ids, list) or not ids:
                raise ApiError("请选择邮件")
            clean_ids: list[int] = []
            seen_ids: set[int] = set()
            for v in ids:
                try:
                    nid = int(v)
                except (TypeError, ValueError):
                    continue
                if nid in seen_ids:
                    continue
                seen_ids.add(nid)
                clean_ids.append(nid)
                if len(clean_ids) > 5000:
                    raise ApiError("一次最多操作 5000 封邮件")
            if not clean_ids:
                raise ApiError("请选择邮件")
            rows = []
            for i in range(0, len(clean_ids), 200):
                chunk = clean_ids[i:i + 200]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(self.db.query(f"SELECT * FROM messages WHERE id IN ({placeholders})", chunk))
            if not rows:
                raise ApiError("邮件不存在", 404)
        updated, skipped = self._apply_action_rows(rows, action, target_name)
        if updated:
            self.events.publish("change", {"scope": "messages", "action": action})
        if scope is not None:
            result: dict[str, Any] = {"ok": True, "updated": updated, "remaining": remaining}
        else:
            result = {"ok": True, "updated": updated}
        if skipped:
            result["skipped"] = skipped
        return result

    def _move_local_row(self, m: Any, dest: str, dest_role: str, located: tuple[int, int] | None = None) -> None:
        now = self.db.now()
        if located is not None:
            validity, uid = located
            self.db.execute(
                "UPDATE messages SET folder=?, folder_role=?, uid=?, uidvalidity=?, updated_at=? WHERE id=?",
                (dest, dest_role, int(uid), int(validity), now, m["id"]),
            )
            return
        if (m["folder"] or "").lower() == dest.lower():
            self.db.execute("UPDATE messages SET folder_role=?, updated_at=? WHERE id=?", (dest_role, now, m["id"]))
            return
        self.db.execute(
            "UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=? WHERE id=?",
            (dest, dest_role, now, m["id"]),
        )

    def _apply_action_rows(self, rows: list[Any], action: str, target_name: str = "") -> tuple[int, int]:
        accounts = {int(r["id"]): r for r in self.db.query("SELECT * FROM accounts")}
        updated = 0
        skipped = 0
        # 按账户 + 文件夹 + 是否远程分组
        groups: dict[tuple[int, str, bool], list[Any]] = {}
        for row in rows:
            acc = accounts.get(int(row["account_id"]))
            if acc is None:
                skipped += 1
                continue
            remote = bool(row["uid"] is not None and acc["provider"] != "demo" and acc["imap_host"])
            groups.setdefault((int(acc["id"]), row["folder"], remote), []).append(row)
        flag_ops = {
            "read": ("\\Seen", True, "seen=1"),
            "unread": ("\\Seen", False, "seen=0"),
            "star": ("\\Flagged", True, "flagged=1"),
            "unstar": ("\\Flagged", False, "flagged=0"),
        }
        for (account_id, folder, remote), msgs in groups.items():
            acc = accounts[account_id]
            if action in flag_ops:
                flag, add, set_sql = flag_ops[action]
                if not remote:
                    now = self.db.now()
                    self.db.executemany(
                        f"UPDATE messages SET {set_sql}, updated_at=? WHERE id=?",
                        [(now, m["id"]) for m in msgs],
                    )
                    updated += len(msgs)
                    continue
                imap = None
                try:
                    imap = self._open_action_imap(acc)
                    imap_client.select_folder(imap, folder)
                    imap_client.store_flag_many(imap, [int(m["uid"]) for m in msgs], flag, add)
                    now = self.db.now()
                    self.db.executemany(
                        f"UPDATE messages SET {set_sql}, updated_at=? WHERE id=?",
                        [(now, m["id"]) for m in msgs],
                    )
                    updated += len(msgs)
                except (MailError, OAuthError, ValueError) as exc:
                    raise ApiError(str(exc), 502) from exc
                finally:
                    self._close_imap(imap)
                continue
            if action == "delete":
                permanent = [m for m in msgs if (m["folder_role"] or "") == "trash"]
                normal = [m for m in msgs if (m["folder_role"] or "") != "trash"]
                if permanent:
                    if remote:
                        imap = None
                        try:
                            imap = self._open_action_imap(acc)
                            imap_client.select_folder(imap, folder)
                            imap_client.delete_permanently_selected(imap, [int(m["uid"]) for m in permanent])
                        except (MailError, OAuthError, ValueError) as exc:
                            raise ApiError(str(exc), 502) from exc
                        finally:
                            self._close_imap(imap)
                    for m in permanent:
                        self._delete_local_message(m)
                    updated += len(permanent)
                if normal:
                    trash = self._trash_target(acc)
                    if trash is None and not remote:
                        trash = ("Trash", "trash")
                    if trash is None:
                        skipped += len(normal)
                        continue
                    trash_name, trash_role = trash
                    if remote:
                        imap = None
                        try:
                            imap = self._open_action_imap(acc)
                            imap_client.select_folder(imap, folder)
                            for m in normal:
                                located = None
                                if m["folder"].lower() != trash_name.lower():
                                    located = imap_client.move_selected(imap, int(m["uid"]), trash_name)
                                self._move_local_row(m, trash_name, trash_role, located)
                        except (MailError, OAuthError, ValueError) as exc:
                            raise ApiError(str(exc), 502) from exc
                        finally:
                            self._close_imap(imap)
                    else:
                        for m in normal:
                            self._move_local_row(m, trash_name, trash_role)
                    updated += len(normal)
                continue
            # 归档 / 垃圾邮件 / 非垃圾邮件 / 移动到指定文件夹
            if action == "notjunk":
                dest: tuple[str, str] | None = ("INBOX", "inbox")
            elif action == "move":
                role_row = self.db.query_one(
                    "SELECT role FROM account_folders WHERE account_id=? AND name=?", (account_id, target_name)
                )
                dest = (target_name, str(role_row["role"]) if role_row else "custom") if role_row else None
                if remote and dest is None:
                    # 服务器上存在但尚未入册的文件夹：允许尝试移动
                    dest = (target_name, "custom")
            else:
                dest = None
            imap = None
            if remote:
                try:
                    imap = self._open_action_imap(acc)
                    imap_client.select_folder(imap, folder)
                    if dest is None:
                        dest = self.rules.resolve_move_target(acc, action, imap=imap)
                    if dest is None:
                        skipped += len(msgs)
                        continue
                    dest_name, dest_role = dest
                    for m in msgs:
                        located = None
                        if m["folder"].lower() != dest_name.lower():
                            located = imap_client.move_selected(imap, int(m["uid"]), dest_name)
                        self._move_local_row(m, dest_name, dest_role, located)
                    updated += len(msgs)
                except (MailError, OAuthError, ValueError) as exc:
                    raise ApiError(str(exc), 502) from exc
                finally:
                    self._close_imap(imap)
                continue
            if dest is None:
                dest = self.rules.resolve_move_target(acc, action, imap=None)
            if dest is None:
                skipped += len(msgs)
                continue
            dest_name, dest_role = dest
            for m in msgs:
                self._move_local_row(m, dest_name, dest_role)
            updated += len(msgs)
        return updated, skipped

    def _open_action_imap(self, acc: Any) -> Any:
        secret, token = self._action_auth(acc)
        return imap_client.connect(
            acc["imap_host"], int(acc["imap_port"]), acc["imap_security"],
            acc["username"] or acc["email"], secret, auth_type=acc["auth_type"], oauth_token=token,
        )

    @staticmethod
    def _close_imap(imap: Any) -> None:
        if imap is not None:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001
                pass

    def _trash_target(self, acc: Any) -> tuple[str, str] | None:
        return self.rules.resolve_move_target(acc, "trash", imap=None)

    def _apply_local_action(self, m: Any, action: str) -> None:
        now = self.db.now()
        if action == "read":
            self.db.execute("UPDATE messages SET seen=1, updated_at=? WHERE id=?", (now, m["id"]))
        elif action == "unread":
            self.db.execute("UPDATE messages SET seen=0, updated_at=? WHERE id=?", (now, m["id"]))
        elif action == "star":
            self.db.execute("UPDATE messages SET flagged=1, updated_at=? WHERE id=?", (now, m["id"]))
        elif action == "unstar":
            self.db.execute("UPDATE messages SET flagged=0, updated_at=? WHERE id=?", (now, m["id"]))
        elif action == "delete":
            self._delete_local_message(m)

    def _delete_local_message(self, m: Any) -> None:
        _remove_raw(self.data_dir, m["raw_path"] or "")
        self.db.execute("DELETE FROM messages WHERE id=?", (m["id"],))

    def get_attachment(self, message_id: int, idx: int) -> tuple[str, str, bytes]:
        row = self.db.query_one("SELECT raw_path FROM messages WHERE id=?", (int(message_id),))
        if row is None:
            raise ApiError("邮件不存在", 404)
        raw_path = raw_abs(self.data_dir, row["raw_path"] or "")
        if not raw_path.is_file():
            raise ApiError("原始邮件文件已丢失，无法下载附件", 404)
        found = extract_attachment(raw_path.read_bytes(), int(idx))
        if found is None:
            raise ApiError("附件不存在", 404)
        return found

    def _message_row(self, message_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (int(message_id),))
        if row is None:
            raise ApiError("邮件不存在", 404)
        return row

    def _raw_bytes(self, row: Any) -> bytes:
        path = raw_abs(self.data_dir, row["raw_path"] or "")
        if not path.is_file():
            raise ApiError("原始邮件文件已丢失", 404)
        return path.read_bytes()

    @staticmethod
    def _safe_download_stem(name: str, fallback: str, limit: int = 80) -> str:
        clean = re.sub(r'[\x00-\x1f\x7f"\\/:*?<>|]+', "_", (name or "").strip())
        clean = re.sub(r"\s+", " ", clean).strip(" .")[:limit].strip()
        return clean or fallback

    def get_attachments_zip(self, message_id: int) -> tuple[str, bytes]:
        row = self._message_row(message_id)
        raw = self._raw_bytes(row)
        files = [(a["filename"], a["data"]) for a in extract_attachments(raw) if not a["inline"]]
        if not files:
            raise ApiError("该邮件没有可下载的附件", 404)
        if sum(len(d) for _, d in files) > 100 * 1024 * 1024:
            raise ApiError("附件总大小超过 100 MB，无法打包下载", 413)
        buf = io.BytesIO()
        used: dict[str, int] = {}
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in files:
                base = os.path.basename((name or "").replace("\\", "/")).strip() or "附件"
                base = re.sub(r"[\x00-\x1f\x7f]", "", base)[:150] or "附件"
                stem, ext = os.path.splitext(base)
                count = used.get(base.lower(), 0)
                used[base.lower()] = count + 1
                zf.writestr(base if count == 0 else f"{stem} ({count + 1}){ext}", data)
        stem = self._safe_download_stem(row["subject"] or "", "附件", 60)
        return f"{stem}.zip", buf.getvalue()

    def get_raw_message(self, message_id: int) -> tuple[str, bytes]:
        row = self._message_row(message_id)
        raw = self._raw_bytes(row)
        stem = self._safe_download_stem(row["subject"] or "", f"message-{int(row['id'])}")
        return f"{stem}.eml", raw

    def print_document(self, message_id: int, images: bool, theme: str, nonce: str) -> str:
        if theme not in ("light", "dark"):
            raise ApiError("无效的主题")
        row = self._message_row(message_id)
        if images and row["body_html_images"]:
            fragment = force_img_no_referrer(row["body_html_images"])
        else:
            fragment = force_img_no_referrer(row["body_html"] or text_to_html(row["body_text"]))

        def addrs(raw_json: str) -> str:
            try:
                items = json.loads(raw_json or "[]")
            except Exception:  # noqa: BLE001
                items = []
            out = []
            for item in items:
                if not isinstance(item, dict) or not item.get("email"):
                    continue
                name = str(item.get("name") or "").strip()
                email_addr = str(item.get("email") or "").strip()
                out.append(f"{name} <{email_addr}>" if name else email_addr)
            return "、".join(out)

        subject = row["subject"] or "（无主题）"
        sender = f"{row['sender_name']} <{row['sender_email']}>" if row["sender_email"] else row["sender_name"]
        when = row["date_raw"] or time.strftime("%Y-%m-%d %H:%M", time.localtime(int(row["date_ts"] or 0)))
        meta = [f"发件人：{html_lib.escape(sender or '未知发件人')}", f"收件人：{html_lib.escape(addrs(row['recipients_to']) or '（无）')}"]
        cc = addrs(row["recipients_cc"])
        if cc:
            meta.append(f"抄送：{html_lib.escape(cc)}")
        meta.append(f"时间：{html_lib.escape(when)}")
        img_src = "data: https: http:" if images else "data:"
        csp = (
            f"default-src 'none'; img-src {img_src}; style-src 'unsafe-inline'; "
            f"script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        theme_attr = ' data-xmail-theme="dark"' if theme == "dark" else ""
        title = html_lib.escape(subject)
        return (
            f'<!doctype html><html lang="zh-CN"{theme_attr}><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
            f"<title>{title}</title><style>"
            "body{margin:0;background:#f6f4ef;color:#1f241f;font:14px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif}"
            ".xmail-print-bar{position:sticky;top:0;z-index:2;display:flex;gap:8px;justify-content:flex-end;padding:10px 16px;background:#fff;border-bottom:1px solid #e5e0d5}"
            ".xmail-print-bar button{font:inherit;padding:6px 16px;border-radius:8px;border:1px solid #cfc8b8;background:#fff;color:#1f241f;cursor:pointer}"
            ".xmail-print-doc{max-width:840px;margin:0 auto;padding:24px 16px 48px}"
            ".xmail-print-head{background:#fff;border:1px solid #e5e0d5;border-radius:12px;padding:18px 22px;margin-bottom:16px}"
            ".xmail-print-head h1{font-size:20px;margin:0 0 10px;line-height:1.4;overflow-wrap:anywhere}"
            ".xmail-print-meta{font-size:13px;color:#5b625a;line-height:1.8;overflow-wrap:anywhere}"
            ".xmail-print-body{background:#fff;border:1px solid #e5e0d5;border-radius:12px;padding:22px;overflow-wrap:anywhere}"
            ".xmail-print-body img{max-width:100%;height:auto}"
            'html[data-xmail-theme="dark"] body{background:#141715;color:#e8ebe4}'
            'html[data-xmail-theme="dark"] .xmail-print-bar,html[data-xmail-theme="dark"] .xmail-print-head,html[data-xmail-theme="dark"] .xmail-print-body{background:#1d211e;border-color:#333a34;color:#e8ebe4}'
            'html[data-xmail-theme="dark"] .xmail-print-bar button{background:#252b26;border-color:#3b433c;color:#e8ebe4}'
            'html[data-xmail-theme="dark"] .xmail-print-meta{color:#aeb6ab}'
            "@media print{body{background:#fff!important;color:#000!important}.xmail-print-bar{display:none!important}"
            ".xmail-print-doc{max-width:none;padding:0}.xmail-print-head,.xmail-print-body{border:0;padding:0;background:#fff!important;color:#000!important}"
            "html[data-xmail-theme=dark] .xmail-print-head,html[data-xmail-theme=dark] .xmail-print-body{background:#fff!important;color:#000!important}"
            "html[data-xmail-theme=dark] .xmail-print-meta{color:#444!important}}"
            "</style></head><body>"
            '<div class="xmail-print-bar"><button id="xmail-print-btn" type="button">打印</button>'
            '<button id="xmail-close-btn" type="button">关闭</button></div>'
            f'<div class="xmail-print-doc"><div class="xmail-print-head"><h1>{title}</h1>'
            f'<div class="xmail-print-meta">{"<br>".join(meta)}</div></div>'
            f'<div class="xmail-print-body">{fragment}</div></div>'
            f"<script nonce=\"{nonce}\">"
            "document.getElementById('xmail-print-btn').addEventListener('click',function(){window.print();});"
            "document.getElementById('xmail-close-btn').addEventListener('click',function(){window.close();});"
            "window.addEventListener('load',function(){setTimeout(function(){window.print();},250);});"
            "</script></body></html>"
        )

    # ---------- 过滤规则 ----------
    def list_rules(self) -> dict[str, Any]:
        return {"rules": self.rules.list_rules()}

    def create_rule(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            rule = self.rules.create_rule(data)
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        self.events.publish("change", {"scope": "rules"})
        return rule

    def update_rule(self, rule_id: int, data: dict[str, Any]) -> dict[str, Any]:
        try:
            rule = self.rules.update_rule(rule_id, data)
        except RuleNotFound as exc:
            raise ApiError(str(exc), 404) from None
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        self.events.publish("change", {"scope": "rules"})
        return rule

    def delete_rule(self, rule_id: int) -> None:
        try:
            self.rules.delete_rule(rule_id)
        except RuleNotFound as exc:
            raise ApiError(str(exc), 404) from None
        self.events.publish("change", {"scope": "rules"})

    def apply_rule(self, rule_id: int) -> dict[str, Any]:
        try:
            res = self.rules.apply_to_existing(rule_id)
        except RuleNotFound as exc:
            raise ApiError(str(exc), 404) from None
        if res.get("updated"):
            self.events.publish("change", {"scope": "messages", "action": "rule"})
        return res

    # ---------- 附件上传 ----------
    def cleanup_uploads(self) -> None:
        cutoff = self.db.now() - 24 * 3600
        rows = self.db.query("SELECT id, path FROM uploads WHERE created_at<?", (cutoff,))
        for r in rows:
            try:
                p = raw_abs(self.data_dir, r["path"])
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
            self.db.execute("DELETE FROM uploads WHERE id=?", (r["id"],))

    def create_upload(self, filename: str, content_type: str, data: bytes) -> dict[str, Any]:
        if not data:
            raise ApiError("附件内容为空")
        if len(data) > MAX_UPLOAD:
            raise ApiError("单个附件不能超过 20 MB", 413)
        name = os.path.basename((filename or "").replace("\\", "/")).strip()
        name = re.sub(r"[\x00-\x1f\x7f]", "", name)[:180] or "附件"
        ctype = (content_type or "").strip().lower()
        if not CTYPE_RE.match(ctype):
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        uid = uuid.uuid4().hex
        rel = f"uploads/{uid}.bin"
        raw_abs(self.data_dir, rel).write_bytes(data)
        self.db.execute(
            "INSERT INTO uploads(id, filename, content_type, size, path, created_at) VALUES(?,?,?,?,?,?)",
            (uid, name, ctype, len(data), rel, self.db.now()),
        )
        return {"id": uid, "filename": name, "content_type": ctype, "size": len(data)}

    def delete_upload(self, upload_id: str) -> None:
        row = self.db.query_one("SELECT * FROM uploads WHERE id=?", (upload_id,))
        if row:
            _remove_raw(self.data_dir, row["path"])
            self.db.execute("DELETE FROM uploads WHERE id=?", (upload_id,))

    # ---------- 发信 ----------
    def _parse_recipients(self, value: Any, label: str) -> list[tuple[str, str]]:
        if value is None:
            return []
        if isinstance(value, list):
            raw = ", ".join(str(v) for v in value)
        else:
            raw = str(value)
        if "\r" in raw or "\n" in raw:
            raise ApiError(f"{label} 地址中不能包含换行")
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for name, addr in getaddresses([raw]):
            addr = (addr or "").strip()
            if not addr:
                continue
            if not EMAIL_RE.match(addr) or any(ord(c) < 32 for c in addr):
                raise ApiError(f"{label} 中的邮箱地址无效：{addr[:80]}")
            low = addr.lower()
            if low in seen:
                continue
            seen.add(low)
            out.append((re.sub(r"[\r\n]", " ", name or "").strip()[:120], addr))
        return out

    def _send_outlook_graph(
        self, account: Any, account_id: int, to: list[tuple[str, str]], cc: list[tuple[str, str]], bcc: list[tuple[str, str]],
        subject: str, text: str, html_clean: str, attachments: list[dict[str, Any]], reply_mid: str, reply_refs: str,
    ) -> str:
        def recipients_json(items: list[tuple[str, str]]) -> list[dict[str, Any]]:
            out = []
            for name, addr in items:
                email_address: dict[str, str] = {"address": addr}
                if name:
                    email_address["name"] = name
                out.append({"emailAddress": email_address})
            return out

        message: dict[str, Any] = {
            "subject": subject,
            "body": {"contentType": "HTML" if html_clean else "Text", "content": html_clean or text},
        }
        if to:
            message["toRecipients"] = recipients_json(to)
        if cc:
            message["ccRecipients"] = recipients_json(cc)
        if bcc:
            message["bccRecipients"] = recipients_json(bcc)
        headers = []
        if reply_mid:
            headers.append({"name": "In-Reply-To", "value": f"<{reply_mid}>"})
        if reply_refs:
            headers.append({"name": "References", "value": " ".join(f"<{r}>" for r in reply_refs.split())})
        if headers:
            message["internetMessageHeaders"] = headers
        if attachments:
            file_attachments = []
            for att in attachments:
                ctype = att["content_type"] or "application/octet-stream"
                if "/" not in ctype:
                    ctype = "application/octet-stream"
                file_attachments.append({
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": att["filename"],
                    "contentType": ctype,
                    "contentBytes": base64.b64encode(att["data"]).decode("ascii"),
                })
            message["attachments"] = file_attachments
        if len(json.dumps(message).encode("utf-8")) > 4_000_000:
            raise ApiError("Outlook 通过 Microsoft Graph 发信时，附件编码后的邮件整体不能超过约 4 MB", 413)
        token = self.oauth.get_graph_token(account)
        try:
            return graph_send_mail(token, message)
        except GraphError as exc:
            if exc.status != 401:
                raise
            self.oauth.invalidate(account_id)
            return graph_send_mail(self.oauth.get_graph_token(account, force=True), message)

    def _smtp_auth(self, account: Any) -> tuple[str, str]:
        if account["auth_type"] == "oauth2":
            return "", self.oauth.get_access_token(account)
        secret = self.crypto.decrypt(account["secret_enc"] or "")
        if not secret:
            raise MailError("邮箱凭据为空")
        return secret, ""

    def send_message(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApiError("请求内容格式错误")
        try:
            account_id = int(payload.get("account_id"))
        except (TypeError, ValueError):
            raise ApiError("请选择发件邮箱") from None
        account = self._account_row(account_id)
        if account["provider"] == "demo" or not account["imap_host"]:
            raise ApiError("演示账户不能发信，请先添加真实邮箱")
        to = self._parse_recipients(payload.get("to"), "收件人")
        cc = self._parse_recipients(payload.get("cc"), "抄送")
        bcc = self._parse_recipients(payload.get("bcc"), "密送")
        if not (to or cc or bcc):
            raise ApiError("请至少填写一个收件人")
        if len(to) + len(cc) + len(bcc) > 50:
            raise ApiError("收件人总数不能超过 50 个")
        subject = re.sub(r"[\r\n]+", " ", str(payload.get("subject") or "")).strip()[:500] or "（无主题）"
        text = str(payload.get("text") or "")[:300_000]
        html_raw = str(payload.get("html") or "")[:500_000]
        html_clean = ""
        if html_raw.strip():
            _, html_clean = sanitize_email_html(html_raw, {})
            if not html_clean.strip():
                html_clean = ""
        if not text.strip() and html_clean:
            text = strip_html(html_clean)
        if not (text.strip() or html_clean.strip()):
            if not payload.get("attachments"):
                raise ApiError("邮件内容不能为空")
            text = "（见附件）"

        upload_ids = payload.get("attachments") or []
        if not isinstance(upload_ids, list) or len(upload_ids) > MAX_ATTACHMENTS:
            raise ApiError(f"附件数量不能超过 {MAX_ATTACHMENTS} 个")
        attachments: list[dict[str, Any]] = []
        total_size = 0
        for uid in upload_ids:
            row = self.db.query_one("SELECT * FROM uploads WHERE id=?", (str(uid),))
            if row is None:
                raise ApiError("附件已失效，请重新上传")
            p = raw_abs(self.data_dir, row["path"])
            if not p.is_file():
                raise ApiError("附件文件已丢失，请重新上传")
            data = p.read_bytes()
            total_size += len(data)
            attachments.append({"id": row["id"], "path": row["path"], "filename": row["filename"], "content_type": row["content_type"], "data": data})
        forward_of = payload.get("forward_of_id")
        if forward_of not in (None, "", 0, "0"):
            try:
                forward_id = int(forward_of)
            except (TypeError, ValueError):
                raise ApiError("原邮件无效") from None
            orig = self.db.query_one("SELECT raw_path FROM messages WHERE id=?", (forward_id,))
            if orig is None:
                raise ApiError("原邮件不存在", 404)
            orig_path = raw_abs(self.data_dir, orig["raw_path"] or "")
            if not orig_path.is_file():
                raise ApiError("原始邮件文件已丢失，无法附带原附件", 404)
            for a in extract_attachments(orig_path.read_bytes()):
                if a.get("inline"):
                    continue
                data = a["data"]
                total_size += len(data)
                attachments.append({
                    "id": None, "path": "", "filename": a["filename"], "content_type": a["content_type"], "data": data,
                })
            if len(attachments) > MAX_ATTACHMENTS:
                raise ApiError(f"附件数量不能超过 {MAX_ATTACHMENTS} 个")
        if total_size > MAX_TOTAL_ATTACHMENTS:
            raise ApiError("附件总大小不能超过 25 MB", 413)

        reply_mid = ""
        reply_refs = ""
        reply_to_id = payload.get("reply_to_id")
        if reply_to_id not in (None, "", 0, "0"):
            try:
                orig = self.db.query_one("SELECT message_id, refs FROM messages WHERE id=?", (int(reply_to_id),))
            except (TypeError, ValueError):
                orig = None
            if orig and orig["message_id"]:
                reply_mid = orig["message_id"]
                refs = (orig["refs"] or "").split()
                if reply_mid not in refs:
                    refs.append(reply_mid)
                reply_refs = " ".join(refs[:30])

        domain = account["email"].split("@")[-1] or "x-mail.local"
        msg = EmailMessage(policy=email.policy.SMTP)
        msg["From"] = formataddr((account["display_name"] or "", account["email"]))
        if to:
            msg["To"] = ", ".join(formataddr((n, a)) for n, a in to)
        if cc:
            msg["Cc"] = ", ".join(formataddr((n, a)) for n, a in cc)
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=domain)
        if reply_mid:
            msg["In-Reply-To"] = f"<{reply_mid}>"
        if reply_refs:
            msg["References"] = " ".join(f"<{r}>" for r in reply_refs.split())
        msg.set_content(text)
        if html_clean:
            msg.add_alternative(html_clean, subtype="html")
        for att in attachments:
            ctype = att["content_type"] or "application/octet-stream"
            if "/" not in ctype:
                ctype = "application/octet-stream"
            maintype, subtype = ctype.split("/", 1)
            try:
                msg.add_attachment(att["data"], maintype=maintype, subtype=subtype, filename=att["filename"])
            except Exception as exc:  # noqa: BLE001
                raise ApiError(f"附件「{att['filename']}」无法添加：{exc}") from exc
        raw = msg.as_bytes(policy=email.policy.SMTP)
        recipients = [a for _, a in to] + [a for _, a in cc] + [a for _, a in bcc]
        if account["provider"] == "outlook" and account["auth_type"] == "oauth2":
            # Outlook OAuth 账户走 Microsoft Graph 发信：不依赖 SMTP 端口，并可避免已发送副本 message-id 不一致
            try:
                graph_mid = self._send_outlook_graph(
                    account, account_id, to, cc, bcc, subject, text, html_clean, attachments, reply_mid, reply_refs,
                )
            except (OAuthError, MailError, ValueError) as exc:
                raise ApiError(str(exc), 502) from exc
            if graph_mid:
                msg.replace_header("Message-ID", graph_mid)
                raw = msg.as_bytes(policy=email.policy.SMTP)
        else:
            username = account["username"] or account["email"]
            secret, token = self._smtp_auth(account)
            try:
                try:
                    smtp_client.send_raw(
                        account["smtp_host"], int(account["smtp_port"]), account["smtp_security"],
                        username, secret, account["email"], recipients, raw,
                        auth_type=account["auth_type"], oauth_token=token,
                    )
                except MailError as exc:
                    if account["auth_type"] == "oauth2" and ("登录" in str(exc) or "auth" in str(exc).lower()):
                        self.oauth.invalidate(account_id)
                        secret, token = self._smtp_auth(account)
                        smtp_client.send_raw(
                            account["smtp_host"], int(account["smtp_port"]), account["smtp_security"],
                            username, secret, account["email"], recipients, raw,
                            auth_type=account["auth_type"], oauth_token=token,
                        )
                    else:
                        raise
            except (MailError, OAuthError, ValueError) as exc:
                raise ApiError(str(exc), 502) from exc

        # 本地保存一份已发送副本；后续同步已发送文件夹时按 Message-ID 去重合并
        folder = account["sent_folder"] or "Sent"
        sent_id = ingest_message(
            self.db, self.data_dir, account_id, folder, raw,
            uid=None, flags=None, seen_override=1, category_override="sent",
        )
        for att in attachments:
            if att.get("id"):
                self.delete_upload(att["id"])
        self._contacts_cache = None
        return {"ok": True, "id": sent_id, "message_id": msg["Message-ID"]}

    # ---------- 联系人自动补全 ----------
    def _build_contacts(self) -> list[dict[str, Any]]:
        own = {str(r["email"] or "").strip().lower() for r in self.db.query("SELECT email FROM accounts")}
        rows = self.db.query(
            "SELECT sender_name, sender_email, recipients_to, recipients_cc, date_ts "
            "FROM messages ORDER BY date_ts DESC, id DESC LIMIT 5000"
        )
        contacts: dict[str, dict[str, Any]] = {}

        def add(name: Any, email: Any, ts: Any, weight: int) -> None:
            em = str(email or "").strip().lower()
            if not em or em in own or len(em) > 320 or not EMAIL_RE.match(em):
                return
            clean_name = re.sub(r"[\r\n]", " ", str(name or "")).strip()[:120]
            c = contacts.get(em)
            if c is None:
                contacts[em] = {"name": clean_name, "email": em, "ts": int(ts or 0), "count": 1, "weight": weight}
            else:
                c["count"] += 1
                if weight > c["weight"]:
                    c["weight"] = weight
                if int(ts or 0) > c["ts"]:
                    c["ts"] = int(ts or 0)
                if clean_name and not c["name"]:
                    c["name"] = clean_name

        for r in rows:
            add(r["sender_name"], r["sender_email"], r["date_ts"], 2)
            for col in ("recipients_to", "recipients_cc"):
                try:
                    arr = json.loads(r[col] or "[]")
                except Exception:  # noqa: BLE001
                    arr = []
                if not isinstance(arr, list):
                    continue
                for item in arr:
                    if isinstance(item, dict):
                        add(item.get("name"), item.get("email"), r["date_ts"], 1)
        return list(contacts.values())

    def _all_contacts(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._contacts_lock:
            cache = self._contacts_cache
            if cache and now - cache[0] < 60:
                return cache[1]
            items = self._build_contacts()
            self._contacts_cache = (now, items)
            return items

    def contacts(self, q: Any = "", limit: Any = 8) -> dict[str, Any]:
        query = str(q or "").strip().lower()[:100]
        try:
            cap = max(1, min(20, int(limit or 8)))
        except (TypeError, ValueError):
            cap = 8
        items = self._all_contacts()
        if query:
            matched = [c for c in items if query in c["email"] or query in (c["name"] or "").lower()]
        else:
            matched = list(items)
        matched.sort(key=lambda c: (
            0 if (c["email"].startswith(query) or (c["name"] or "").lower().startswith(query)) else 1,
            -c["ts"], -c["count"], c["email"],
        ))
        return {"items": [{"name": c["name"], "email": c["email"]} for c in matched[:cap]]}

    # ---------- OAuth 账户 ----------
    def providers_public(self) -> list[dict[str, Any]]:
        out = []
        for key in PROVIDERS:
            p = provider_public(key)
            p["oauth_configured"] = bool(p.get("oauth_provider") and self.oauth.configured(p["oauth_provider"]))
            out.append(p)
        return out
