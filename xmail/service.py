"""业务服务层：账户、邮件查询、操作、发信、附件。"""
from __future__ import annotations

import base64
import calendar
import email.policy
import hashlib
import html as html_lib
import io
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile
from datetime import date, timedelta
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid
from pathlib import Path
from typing import Any

import unicodedata
from urllib.parse import urlsplit

from . import imap_client, net_guard, query as querymod, render_cache, smtp_client, translate as translate_mod
from .classifier import CATEGORIES, CATEGORY_LABELS
from .config import Config
from .crypto import Crypto
from .db import Database
from .events import EventBus
from .imap_client import MailError, describe_error
from .meta import message_meta
from .oauth import PROVIDERS as OAUTH_PROVIDERS, GraphError, OAuthError, OAuthManager, graph_send_mail
from .parser import (
    ATTACHMENT_KINDS, THUMBNAIL_MAX_BYTES, can_thumbnail, extract_attachment,
    extract_attachments, force_img_no_referrer, harden_blocked_fragment, remote_resource_count,
    render_email_document, sanitize_email_html, sniff_inline_image, strip_html, text_to_html,
)
from .providers import ACCOUNT_COLORS, PROVIDERS, detect_provider, provider_public
from .rules import RuleEngine, RuleNotFound
from .search import SearchIndex
from .store import _remove_raw, delete_message_rows, ingest_message, raw_abs
from .sync import SyncManager
from .worker import JobRunner, cancel_job, cancel_jobs, enqueue as enqueue_job, enqueue_many as enqueue_jobs

MAX_UPLOAD = 20 * 1024 * 1024
MAX_TOTAL_ATTACHMENTS = 25 * 1024 * 1024
MAX_ATTACHMENTS = 20
ZIP_MAX_BYTES = 100 * 1024 * 1024
EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$|^[^@\s<>]+@[^@\s<>]+$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
CTYPE_RE = re.compile(r"^[A-Za-z0-9][\w.+-]*/[\w.+-]+$")
TRANSLATION_UTC_OFFSET = 8 * 3600

log = logging.getLogger("xmail.service")


def _translation_day(ts: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(int(ts) + TRANSLATION_UTC_OFFSET))


def _parse_tz(params: dict[str, Any]) -> int:
    """解析前端传入的时区（分钟，东八区为 +480）；缺省 0，非法值一律 400。"""
    raw_tz = params.get("tz")
    if raw_tz in (None, ""):
        return 0
    try:
        tz = int(raw_tz)
    except (TypeError, ValueError):
        raise ApiError("时区参数无效", 400) from None
    if tz < -840 or tz > 840:
        raise ApiError("时区参数无效", 400)
    return tz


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
        self.clock = time.time
        self.worker = JobRunner(self.db, clock=self._now)
        self.worker.register("snooze", self._handle_snooze_due)
        self.search = SearchIndex(self.db, clock=self._now)
        self._unsub_hits: dict[str, list[float]] = {}
        self._unsub_lock = threading.Lock()
        self.net_resolver = None
        self.net_connector = None
        self.translate_sleep = time.sleep
        self.translate_interval = 0.15
        self._contacts_lock = threading.Lock()
        self._contacts_cache: tuple[float, list[dict[str, Any]]] | None = None
        self.cleanup_uploads()

    def _now(self) -> int:
        try:
            return int(self.clock())
        except Exception:  # noqa: BLE001
            return int(time.time())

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

    def overview(self) -> dict[str, Any]:
        accounts = self.list_accounts()
        now = self._now()
        cat_rows = self.db.query(
            "SELECT category, COUNT(*) AS c, "
            "COALESCE(SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END), 0) AS unread, "
            "COALESCE(SUM(CASE WHEN has_attachments=1 THEN 1 ELSE 0 END), 0) AS attachments "
            "FROM messages WHERE folder_role='inbox' "
            "AND (snoozed_until IS NULL OR snoozed_until <= ?) GROUP BY category",
            (now,),
        )
        categories = {c: 0 for c in CATEGORIES}
        inbox_total = inbox_unread = inbox_attachments = 0
        for r in cat_rows:
            cat = str(r["category"])
            count = int(r["c"])
            categories[cat] = count
            if cat == "promo":
                continue
            inbox_total += count
            inbox_unread += int(r["unread"])
            inbox_attachments += int(r["attachments"])
        starred_total = int(self.db.scalar(
            "SELECT COUNT(*) FROM messages WHERE flagged=1 AND folder_role NOT IN ('junk','trash') "
            "AND category<>'promo' AND (snoozed_until IS NULL OR snoozed_until <= ?)",
            (now,), default=0,
        ))
        role_rows = self.db.query("SELECT folder_role, COUNT(*) AS c FROM messages GROUP BY folder_role")
        role_totals = {str(r["folder_role"]): int(r["c"]) for r in role_rows}
        folder_rows = self.db.query(
            "SELECT af.account_id, af.name, af.role, COUNT(m.id) AS total, "
            "COALESCE(SUM(CASE WHEN m.seen=0 THEN 1 ELSE 0 END),0) AS unread "
            "FROM account_folders af LEFT JOIN messages m ON m.account_id=af.account_id AND m.folder=af.name "
            "AND (af.role<>'inbox' OR m.snoozed_until IS NULL OR m.snoozed_until <= ?) "
            "WHERE af.synced=1 GROUP BY af.account_id, af.name ORDER BY af.account_id, af.name",
            (now,),
        )
        latest = self.db.query_one(
            "SELECT id, subject, sender_name, sender_email, date_ts, seen, notify_suppressed FROM messages "
            "WHERE folder_role='inbox' AND category<>'promo' "
            "AND (snoozed_until IS NULL OR snoozed_until <= ?) ORDER BY id DESC LIMIT 1",
            (now,),
        )
        snooze_row = self.db.query_one(
            "SELECT COUNT(*) AS c, COALESCE(SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END),0) AS u "
            "FROM messages WHERE snoozed_until IS NOT NULL AND snoozed_until > ?",
            (now,),
        )
        latest_inbox = None if latest is None else {
            "id": int(latest["id"]),
            "subject": latest["subject"],
            "sender_name": latest["sender_name"],
            "sender_email": latest["sender_email"],
            "date_ts": int(latest["date_ts"]),
            "seen": bool(latest["seen"]),
            "notify_suppressed": bool(latest["notify_suppressed"]),
        }
        attachment_total = int(self.db.scalar(
            "SELECT COUNT(*) FROM message_attachments ma JOIN messages m ON m.id=ma.message_id "
            "WHERE ma.inline=0 AND m.folder_role NOT IN ('junk','trash')",
            default=0,
        ))
        return {
            "accounts": accounts,
            "counts": {
                "inbox": inbox_total,
                "unread": inbox_unread,
                "starred": starred_total,
                "attachments": inbox_attachments,
                "sent": role_totals.get("sent", 0),
                "archive": role_totals.get("archive", 0),
                "junk": role_totals.get("junk", 0),
                "trash": role_totals.get("trash", 0),
            },
            "attachment_total": attachment_total,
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
            "server_time": self._now(),
            "demo": self.config.demo,
            "latest_inbox": latest_inbox,
            "labels": self.list_labels()["labels"],
            "views": self.list_views()["views"],
            "snoozed": {"count": int(snooze_row["c"] or 0), "unread": int(snooze_row["u"] or 0)},
        }

    def dashboard(self, params: dict[str, Any]) -> dict[str, Any]:
        """看板聚合数据：KPI、近 30 天、分类、账户、附件类型、Top 发件人、近 12 个月。

        统计口径与 overview / attachment_tree 一致：
        - 收件箱/未读/分类：inbox、非 promo、未到期的稍后提醒；
        - 星标：非 junk/trash、非 promo、未到期的稍后提醒；
        - 附件、每日/每月趋势：不含 junk/trash；
        - Top 发件人：收件箱内非推广、未到期的稍后提醒（与点击下钻到收件箱的结果一致）；
        - 本地占用：全部 messages.size 之和。
        """
        now = self._now()
        tz = _parse_tz(params)
        offset = tz * 60

        cat_rows = self.db.query(
            "SELECT category, COUNT(*) AS c, "
            "COALESCE(SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END), 0) AS unread "
            "FROM messages WHERE folder_role='inbox' "
            "AND (snoozed_until IS NULL OR snoozed_until <= ?) GROUP BY category",
            (now,),
        )
        cat_counts = {c: 0 for c in CATEGORIES}
        inbox_total = inbox_unread = 0
        for r in cat_rows:
            cat = str(r["category"])
            count = int(r["c"])
            cat_counts[cat] = count
            if cat == "promo":
                continue
            inbox_total += count
            inbox_unread += int(r["unread"])
        categories = [
            {"key": c, "label": CATEGORY_LABELS.get(c, c), "count": cat_counts.get(c, 0)}
            for c in CATEGORIES
        ]

        starred_total = int(self.db.scalar(
            "SELECT COUNT(*) FROM messages WHERE flagged=1 AND folder_role NOT IN ('junk','trash') "
            "AND category<>'promo' AND (snoozed_until IS NULL OR snoozed_until <= ?)",
            (now,), default=0,
        ))
        att_row = self.db.query_one(
            "SELECT COUNT(*) AS c, COALESCE(SUM(ma.size), 0) AS s "
            "FROM message_attachments ma JOIN messages m ON m.id=ma.message_id "
            "WHERE ma.inline=0 AND m.folder_role NOT IN ('junk','trash')"
        )
        att_count = int(att_row["c"] or 0) if att_row is not None else 0
        att_size = int(att_row["s"] or 0) if att_row is not None else 0
        total_row = self.db.query_one("SELECT COUNT(*) AS c, COALESCE(SUM(size), 0) AS s FROM messages")
        total_messages = int(total_row["c"] or 0) if total_row is not None else 0
        total_size = int(total_row["s"] or 0) if total_row is not None else 0
        mail_total = int(self.db.scalar(
            "SELECT COUNT(*) FROM messages WHERE folder_role NOT IN ('junk','trash')", default=0
        ))

        # ---- 本地时区的日 / 月边界（固定偏移，不依赖服务器系统时区） ----
        tm = time.gmtime(now + offset)
        today_date = date(tm.tm_year, tm.tm_mon, tm.tm_mday)
        today_start = calendar.timegm((tm.tm_year, tm.tm_mon, tm.tm_mday, 0, 0, 0)) - offset
        daily_start = today_start - 29 * 86400
        daily_end = today_start + 86400
        day_rows = self.db.query(
            "SELECT strftime('%Y-%m-%d', date_ts + ?, 'unixepoch') AS d, COUNT(*) AS c "
            "FROM messages WHERE folder_role NOT IN ('junk','trash') "
            "AND date_ts >= ? AND date_ts < ? GROUP BY d",
            (offset, daily_start, daily_end),
        )
        day_counts = {str(r["d"]): int(r["c"]) for r in day_rows}
        daily = [
            {"date": (today_date - timedelta(days=i)).isoformat(),
             "count": day_counts.get((today_date - timedelta(days=i)).isoformat(), 0)}
            for i in range(29, -1, -1)
        ]

        months: list[tuple[int, int]] = []
        y, mo = tm.tm_year, tm.tm_mon
        for i in range(11, -1, -1):
            m = mo - i
            yy = y
            while m <= 0:
                m += 12
                yy -= 1
            months.append((yy, m))
        months_start = calendar.timegm((months[0][0], months[0][1], 1, 0, 0, 0)) - offset
        next_y, next_m = (y + 1, 1) if mo == 12 else (y, mo + 1)
        months_end = calendar.timegm((next_y, next_m, 1, 0, 0, 0)) - offset
        month_rows = self.db.query(
            "SELECT strftime('%Y-%m', date_ts + ?, 'unixepoch') AS m, COUNT(*) AS c "
            "FROM messages WHERE folder_role NOT IN ('junk','trash') "
            "AND date_ts >= ? AND date_ts < ? GROUP BY m",
            (offset, months_start, months_end),
        )
        month_counts = {str(r["m"]): int(r["c"]) for r in month_rows}
        monthly = [
            {"month": f"{yy:04d}-{mm:02d}", "count": month_counts.get(f"{yy:04d}-{mm:02d}", 0)}
            for yy, mm in months
        ]

        # ---- 账户分布 ----
        acct_stats = {
            int(r["account_id"]): (int(r["n"] or 0), int(r["s"] or 0))
            for r in self.db.query(
                "SELECT account_id, COUNT(*) AS n, COALESCE(SUM(size), 0) AS s "
                "FROM messages GROUP BY account_id"
            )
        }
        accounts: list[dict[str, Any]] = []
        for a in self.list_accounts():
            n, s = acct_stats.get(int(a["id"]), (0, 0))
            accounts.append({
                "id": int(a["id"]),
                "email": a["email"],
                "display_name": a["display_name"],
                "color": a["color"],
                "provider": a["provider"],
                "provider_label": a["provider_label"],
                "enabled": a["enabled"],
                "inbox_total": int(a.get("total", 0)),
                "inbox_unread": int(a.get("unread", 0)),
                "messages": n,
                "size": s,
                "last_sync_at": a.get("last_sync_at"),
                "last_error": a.get("last_error"),
                "syncing": bool(a.get("syncing")),
            })

        # ---- 附件类型 ----
        kind_rows = self.db.query(
            "SELECT ma.kind AS kind, COUNT(*) AS c, COALESCE(SUM(ma.size), 0) AS s "
            "FROM message_attachments ma JOIN messages m ON m.id=ma.message_id "
            "WHERE ma.inline=0 AND m.folder_role NOT IN ('junk','trash') GROUP BY ma.kind"
        )
        kind_map = {str(r["kind"]): (int(r["c"]), int(r["s"])) for r in kind_rows}
        attachment_kinds = []
        for kind in ATTACHMENT_KINDS:
            c, s = kind_map.get(kind, (0, 0))
            attachment_kinds.append({"kind": kind, "count": c, "size": s})

        # ---- Top 发件人 ----
        sender_rows = self.db.query(
            "SELECT lower(sender_email) AS email, COUNT(*) AS c, MAX(sender_name) AS name "
            "FROM messages WHERE folder_role='inbox' AND category<>'promo' "
            "AND (snoozed_until IS NULL OR snoozed_until <= ?) AND sender_email <> '' "
            "GROUP BY lower(sender_email) ORDER BY c DESC, email ASC LIMIT 10",
            (now,),
        )
        top_senders = [
            {"email": str(r["email"]), "name": str(r["name"] or ""), "count": int(r["c"])}
            for r in sender_rows
        ]

        return {
            "generated_at": now,
            "tz": tz,
            "totals": {
                "messages": total_messages,
                "mail": mail_total,
                "inbox": inbox_total,
                "unread": inbox_unread,
                "starred": starred_total,
                "attachments": att_count,
                "attachment_size": att_size,
                "accounts": len(accounts),
                "size": total_size,
                "today": daily[-1]["count"],
                "week": sum(x["count"] for x in daily[-7:]),
                "month": monthly[-1]["count"],
            },
            "categories": categories,
            "daily": daily,
            "monthly": monthly,
            "accounts": accounts,
            "attachment_kinds": attachment_kinds,
            "top_senders": top_senders,
        }

    def _setting_row(self, key: str) -> Any:
        return self.db.query_one("SELECT value_json FROM settings WHERE key=?", (key,))

    def get_preference(self, key: str, default: Any = None) -> Any:
        row = self._setting_row(key)
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except Exception:  # noqa: BLE001
            return default

    def _set_preference_raw(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT INTO settings(key, value_json, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), self._now()),
        )

    def privacy_policy(self) -> str:
        policy = str(self.get_preference("privacy_images", "load") or "load")
        return policy if policy in ("load", "prompt", "block") else "load"

    def image_allowlist(self) -> list[str]:
        raw = self.get_preference("image_allowlist", [])
        if not isinstance(raw, list):
            return []
        return [str(v).strip().lower() for v in raw if isinstance(v, str) and EMAIL_RE.match(str(v).strip())][:200]

    def preferences_public(self) -> dict[str, Any]:
        return {
            "privacy_images": self.privacy_policy(),
            "image_allowlist": self.image_allowlist(),
        }

    def update_preferences(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        policy: str | None = None
        if "privacy_images" in data:
            policy = str(data.get("privacy_images") or "").strip().lower()
            if policy not in ("load", "prompt", "block"):
                raise ApiError("无效的图片加载策略")
        clean: list[str] | None = None
        if "image_allowlist" in data:
            raw = data.get("image_allowlist")
            if not isinstance(raw, list):
                raise ApiError("图片白名单格式错误")
            clean = []
            for item in raw:
                addr = str(item or "").strip().lower()
                if not addr or not EMAIL_RE.match(addr):
                    raise ApiError("图片白名单包含无效邮箱地址")
                if addr not in clean:
                    clean.append(addr)
            if len(clean) > 200:
                raise ApiError("图片白名单最多 200 个地址")
        if policy is not None:
            self._set_preference_raw("privacy_images", policy)
        if clean is not None:
            self._set_preference_raw("image_allowlist", clean)
        self.events.publish("change", {"scope": "preferences"})
        return self.preferences_public()

    # ---------- 邮件翻译 ----------
    TRANSLATE_TARGET_KEY = "translate_target_lang"
    TRANSLATE_PROVIDER_KEY = "translate_provider"
    TRANSLATE_APP_KEY = "translate.baidu.app_id"
    TRANSLATE_SECRET_KEY = "translate.baidu.key_enc"
    TRANSLATE_CUSTOM_URL_KEY = "translate.custom.url"
    TRANSLATE_CUSTOM_MODEL_KEY = "translate.custom.model"
    TRANSLATE_CUSTOM_SECRET_KEY = "translate.custom.key_enc"
    TRANSLATE_CUSTOM_PROTOCOL_KEY = "translate.custom.protocol"

    def _translation_provider_from_env(self) -> bool:
        """XMAIL_TRANSLATE_PROVIDER 仅作初始默认平台（未在设置页保存过平台选择时生效），不锁定前端切换。"""
        raw = str(getattr(self.config, "translate_provider", "") or "").strip().lower()
        return raw in translate_mod.PROVIDER_LABELS

    def _translation_provider(self) -> str:
        saved = str(self.get_preference(self.TRANSLATE_PROVIDER_KEY, "") or "").strip().lower()
        if saved in translate_mod.PROVIDER_LABELS:
            return saved
        raw = str(getattr(self.config, "translate_provider", "") or "").strip().lower()
        if raw in translate_mod.PROVIDER_LABELS:
            return raw
        return translate_mod.DEFAULT_PROVIDER

    def _baidu_translation_env_flags(self) -> tuple[bool, bool]:
        env_app = str(getattr(self.config, "baidu_app_id", "") or "").strip()
        env_key = str(getattr(self.config, "baidu_key", "") or "").strip()
        return bool(env_app), bool(env_key)

    def _custom_translation_env_flags(self) -> tuple[bool, bool, bool]:
        env_url = str(getattr(self.config, "translate_api_url", "") or "").strip()
        env_model = str(getattr(self.config, "translate_model", "") or "").strip()
        env_key = str(getattr(self.config, "translate_api_key", "") or "").strip()
        return bool(env_url), bool(env_model), bool(env_key)

    def _baidu_translation_credentials(self) -> tuple[str, str, bool]:
        env_app = str(getattr(self.config, "baidu_app_id", "") or "").strip()
        env_key = str(getattr(self.config, "baidu_key", "") or "").strip()
        app_id = env_app or str(self.db.get_meta(self.TRANSLATE_APP_KEY, "") or "").strip()
        key = env_key
        if not key:
            enc = self.db.get_meta(self.TRANSLATE_SECRET_KEY, "")
            if enc:
                try:
                    key = self.crypto.decrypt(enc)
                except ValueError:
                    key = ""
        return app_id, str(key or "").strip(), bool(env_app or env_key)

    def _custom_translation_credentials(self) -> tuple[str, str, str, bool]:
        env_url = str(getattr(self.config, "translate_api_url", "") or "").strip()
        env_model = str(getattr(self.config, "translate_model", "") or "").strip()
        env_key = str(getattr(self.config, "translate_api_key", "") or "").strip()
        url = env_url or str(self.db.get_meta(self.TRANSLATE_CUSTOM_URL_KEY, "") or "").strip()
        model = env_model or str(self.db.get_meta(self.TRANSLATE_CUSTOM_MODEL_KEY, "") or "").strip()
        if env_key:
            key = env_key
        elif env_url:
            # 接口地址由环境变量指定但未提供 XMAIL_TRANSLATE_API_KEY：
            # 不能回落到数据库里的密钥，否则会把本地保存的密钥发往 env 指定的另一个主机。
            key = ""
        else:
            key = ""
            enc = self.db.get_meta(self.TRANSLATE_CUSTOM_SECRET_KEY, "")
            if enc:
                try:
                    key = self.crypto.decrypt(enc)
                except ValueError:
                    key = ""
        return url, model, str(key or "").strip(), bool(env_url or env_model or env_key)

    def _custom_translation_protocol_from_env(self) -> bool:
        raw = str(getattr(self.config, "translate_protocol", "") or "").strip().lower()
        return raw in translate_mod.CUSTOM_PROTOCOLS

    def _custom_translation_protocol(self) -> str:
        raw = str(getattr(self.config, "translate_protocol", "") or "").strip().lower()
        if raw in translate_mod.CUSTOM_PROTOCOLS:
            return raw
        saved = str(self.get_preference(self.TRANSLATE_CUSTOM_PROTOCOL_KEY, "") or "").strip().lower()
        if saved in translate_mod.CUSTOM_PROTOCOLS:
            return saved
        return translate_mod.DEFAULT_CUSTOM_PROTOCOL

    def _translation_credentials(self) -> tuple[str, str, bool]:
        return self._baidu_translation_credentials()

    def translation_target_lang(self) -> str:
        raw = str(self.get_preference(self.TRANSLATE_TARGET_KEY, translate_mod.DEFAULT_LANGUAGE) or "")
        return translate_mod.normalize_language(raw)

    def translation_usage(self, *, provider: str | None = None, now: int | None = None) -> dict[str, Any]:
        ts = self._now() if now is None else int(now)
        active_provider = translate_mod.normalize_provider(provider or self._translation_provider())
        today = _translation_day(ts)
        month = today[:7]
        month_start = month + "-01"
        month_end = month + "-31"
        row = self.db.query_one(
            "SELECT "
            "COALESCE(SUM(chars),0) AS total_chars, "
            "COALESCE(SUM(requests),0) AS total_requests, "
            "COALESCE(SUM(CASE WHEN day=? THEN chars ELSE 0 END),0) AS today_chars, "
            "COALESCE(SUM(CASE WHEN day=? THEN requests ELSE 0 END),0) AS today_requests, "
            "COALESCE(SUM(CASE WHEN day>=? AND day<=? THEN chars ELSE 0 END),0) AS month_chars, "
            "COALESCE(SUM(CASE WHEN day>=? AND day<=? THEN requests ELSE 0 END),0) AS month_requests, "
            "COALESCE(MAX(updated_at),0) AS last_used_at "
            "FROM translation_usage WHERE provider=?",
            (today, today, month_start, month_end, month_start, month_end, active_provider),
        )
        quota = self.config.translation_monthly_quota(active_provider)
        return {
            "provider": active_provider,
            "today_chars": int(row["today_chars"]),
            "today_requests": int(row["today_requests"]),
            "month_chars": int(row["month_chars"]),
            "month_requests": int(row["month_requests"]),
            "month_quota": int(quota),
            "total_chars": int(row["total_chars"]),
            "total_requests": int(row["total_requests"]),
            "last_used_at": int(row["last_used_at"]),
            "month": month,
            "timezone": "UTC+8",
        }

    def _record_translation_usage(
        self, provider: str, chars: int, requests: int, *, now: int | None = None
    ) -> bool:
        provider = translate_mod.normalize_provider(provider)
        chars = int(chars or 0)
        requests = int(requests or 0)
        if chars <= 0 or requests <= 0:
            return False
        ts = self._now() if now is None else int(now)
        day = _translation_day(ts)
        self.db.execute(
            "INSERT INTO translation_usage(provider, day, chars, requests, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(provider, day) DO UPDATE SET "
            "chars=translation_usage.chars+excluded.chars, "
            "requests=translation_usage.requests+excluded.requests, "
            "updated_at=MAX(translation_usage.updated_at, excluded.updated_at)",
            (provider, day, chars, requests, ts),
        )
        return True

    def _translation_provider_entry(self, provider: str, include_app_id: bool) -> dict[str, Any]:
        provider = translate_mod.normalize_provider(provider)
        entry: dict[str, Any] = {
            "id": provider,
            "label": translate_mod.provider_label(provider),
        }
        if provider == "custom":
            url, model, key, from_env = self._custom_translation_credentials()
            url_env, model_env, key_env = self._custom_translation_env_flags()
            protocol = self._custom_translation_protocol()
            shown_url, usable = self._custom_url_for_status(url, protocol)
            entry.update({
                "configured": bool(usable and model),
                "has_key": bool(key),
                "from_env": from_env,
                "base_url_from_env": url_env,
                "model_from_env": model_env,
                "key_from_env": key_env,
                "protocol": protocol,
                "protocol_label": translate_mod.custom_protocol_label(protocol),
            })
            if include_app_id:
                entry["base_url"] = shown_url
                entry["model"] = model
        else:
            app_id, key, from_env = self._baidu_translation_credentials()
            app_env, key_env = self._baidu_translation_env_flags()
            entry.update({
                "configured": bool(app_id and key),
                "has_key": bool(key),
                "from_env": from_env,
                "app_id_from_env": app_env,
                "key_from_env": key_env,
            })
            if include_app_id:
                entry["app_id"] = app_id
        return entry

    def translation_status(self, *, include_app_id: bool = True) -> dict[str, Any]:
        active = self._translation_provider()
        providers = [
            self._translation_provider_entry(pid, include_app_id)
            for pid in ("baidu", "custom")
        ]
        active_entry = next((item for item in providers if item["id"] == active), providers[0])
        baidu_app_id, _, _ = self._baidu_translation_credentials()
        protocol = self._custom_translation_protocol()
        custom_url, custom_model, _, _ = self._custom_translation_credentials()
        shown_url, _ = self._custom_url_for_status(custom_url, protocol)
        target_lang = self.translation_target_lang()
        out: dict[str, Any] = {
            "provider": active,
            "provider_label": translate_mod.provider_label(active),
            "providers": providers,
            "provider_from_env": self._translation_provider_from_env(),
            "configured": bool(active_entry.get("configured")),
            "has_key": bool(active_entry.get("has_key")),
            "from_env": bool(active_entry.get("from_env")),
            "protocol": protocol,
            "protocol_label": translate_mod.custom_protocol_label(protocol),
            "protocols": translate_mod.custom_protocol_options(),
            "protocol_from_env": self._custom_translation_protocol_from_env(),
            "target_lang": target_lang,
            "target_label": translate_mod.language_label(target_lang),
            "languages": translate_mod.language_options(),
            "usage": self.translation_usage(provider=active),
        }
        if include_app_id:
            out["app_id"] = baidu_app_id
            out["base_url"] = shown_url
            out["model"] = custom_model
        return out

    @staticmethod
    def _custom_url_for_status(raw: str, protocol: str | None = None) -> tuple[str, bool]:
        raw = str(raw or "").strip()
        if not raw:
            return "", False
        try:
            return translate_mod.normalize_custom_endpoint(
                raw, protocol or translate_mod.DEFAULT_CUSTOM_PROTOCOL
            ), True
        except translate_mod.TranslateError:
            return raw, False

    def _convert_custom_translation_url(self, protocol: str) -> None:
        raw = str(self.db.get_meta(self.TRANSLATE_CUSTOM_URL_KEY, "") or "").strip()
        if not raw:
            return
        try:
            normalized = translate_mod.normalize_custom_endpoint(raw, protocol)
        except translate_mod.TranslateError:
            return
        self.db.set_meta(self.TRANSLATE_CUSTOM_URL_KEY, normalized)

    def _save_baidu_translation_credentials(self, data: dict[str, Any]) -> None:
        current_app, current_key, _ = self._baidu_translation_credentials()
        app_env, key_env = self._baidu_translation_env_flags()
        has_key = bool(current_key)
        clear = bool(data.get("clear_key"))
        raw_key = data.get("key")
        new_key = None if raw_key is None else str(raw_key).strip()
        if clear and new_key:
            raise ApiError("不能同时填写新密钥和清除密钥")
        app_given = "app_id" in data
        next_app = str(data.get("app_id") or "").strip() if app_given else current_app
        if len(next_app) > 128:
            raise ApiError("APPID 过长")
        if new_key is not None and len(new_key) > 256:
            raise ApiError("密钥过长")
        # 环境变量逐字段锁定：只拒绝与生效值不同的修改，同值提交与其它字段仍可保存。
        if app_env and app_given and next_app != current_app:
            raise ApiError("百度翻译 APPID 由环境变量 XMAIL_BAIDU_APP_ID 提供，不能在此修改")
        if key_env and (clear or new_key):
            raise ApiError("百度翻译密钥由环境变量 XMAIL_BAIDU_KEY 提供，不能在此修改")
        if clear:
            if app_given and not app_env:
                self.db.set_meta(self.TRANSLATE_APP_KEY, next_app)
            self.db.delete_meta(self.TRANSLATE_SECRET_KEY)
            return
        if not next_app:
            raise ApiError("请填写 APPID")
        if not new_key and not has_key:
            raise ApiError("请填写密钥")
        if app_given and not app_env:
            self.db.set_meta(self.TRANSLATE_APP_KEY, next_app)
        if new_key:
            self.db.set_meta(self.TRANSLATE_SECRET_KEY, self.crypto.encrypt(new_key))

    def _save_custom_translation_credentials(
        self, data: dict[str, Any], protocol: str | None = None
    ) -> None:
        current_url, current_model, _current_key, _ = self._custom_translation_credentials()
        url_env, model_env, key_env = self._custom_translation_env_flags()
        protocol = translate_mod.normalize_custom_protocol(protocol)
        clear = bool(data.get("clear_key"))
        raw_key = data.get("key")
        new_key = None if raw_key is None else str(raw_key).strip()
        if clear and new_key:
            raise ApiError("不能同时填写新密钥和清除密钥")
        url_given = "base_url" in data
        raw_url = data.get("base_url") if url_given else current_url
        try:
            next_url = translate_mod.normalize_custom_endpoint(str(raw_url or ""), protocol)
        except translate_mod.TranslateError as exc:
            raise ApiError(exc.message, exc.status, exc.code) from None
        model_given = "model" in data
        next_model = str((data.get("model") or "") if model_given else (current_model or "")).strip()
        if not next_model:
            raise ApiError("请填写模型名称")
        if len(next_model) > 128:
            raise ApiError("模型名称过长")
        if new_key is not None:
            if len(new_key) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in new_key):
                raise ApiError("API Key 过长或包含无效字符")
            try:
                new_key.encode("latin-1")
            except UnicodeEncodeError:
                raise ApiError("API Key 包含无效字符") from None
        # 环境变量逐字段锁定：只拒绝与生效值不同的修改，同值提交与其它字段仍可保存。
        if url_env and url_given:
            try:
                env_norm = translate_mod.normalize_custom_endpoint(current_url, protocol)
            except translate_mod.TranslateError:
                env_norm = current_url
            if next_url != env_norm:
                raise ApiError("自选翻译平台接口地址由环境变量 XMAIL_TRANSLATE_API_URL 提供，不能在此修改")
        if model_env and model_given and next_model != current_model:
            raise ApiError("自选翻译平台模型由环境变量 XMAIL_TRANSLATE_MODEL 提供，不能在此修改")
        if key_env and (clear or new_key):
            raise ApiError("自选翻译平台 API Key 由环境变量 XMAIL_TRANSLATE_API_KEY 提供，不能在此修改")
        if url_env and not key_env and (clear or new_key):
            raise ApiError(
                "接口地址由环境变量 XMAIL_TRANSLATE_API_URL 提供且未设置 XMAIL_TRANSLATE_API_KEY，"
                "本地保存的 API Key 不会发送到该地址"
            )
        if url_given and not url_env:
            self.db.set_meta(self.TRANSLATE_CUSTOM_URL_KEY, next_url)
        if model_given and not model_env:
            self.db.set_meta(self.TRANSLATE_CUSTOM_MODEL_KEY, next_model)
        if clear:
            self.db.delete_meta(self.TRANSLATE_CUSTOM_SECRET_KEY)
        elif new_key:
            self.db.set_meta(self.TRANSLATE_CUSTOM_SECRET_KEY, self.crypto.encrypt(new_key))

    def save_translation_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        lang: str | None = None
        if "target_lang" in data:
            raw = str(data.get("target_lang") or "").strip().lower()
            if raw not in translate_mod.LANGUAGE_LABELS:
                raise ApiError("不支持的目标语言")
            lang = raw
        current_provider = self._translation_provider()
        current_protocol = self._custom_translation_protocol()
        provider = current_provider
        protocol = current_protocol
        if "protocol" in data:
            raw_protocol = str(data.get("protocol") or "").strip().lower()
            if raw_protocol not in translate_mod.CUSTOM_PROTOCOLS:
                raise ApiError("不支持的翻译接口协议")
            if self._custom_translation_protocol_from_env() and raw_protocol != current_protocol:
                raise ApiError("翻译接口协议由环境变量 XMAIL_TRANSLATE_PROTOCOL 指定，不能在此修改")
            protocol = raw_protocol
        if "provider" in data:
            raw_provider = str(data.get("provider") or "").strip().lower()
            if raw_provider not in translate_mod.PROVIDER_LABELS:
                raise ApiError("不支持的翻译平台")
            provider = raw_provider

        if provider == "baidu" and any(k in data for k in ("app_id", "key", "clear_key")):
            self._save_baidu_translation_credentials(data)
        if provider == "custom" and any(k in data for k in ("base_url", "model", "key", "clear_key")):
            self._save_custom_translation_credentials(data, protocol=protocol)
        elif provider == "custom" and protocol != current_protocol:
            url_env, _, _ = self._custom_translation_env_flags()
            if not url_env:
                self._convert_custom_translation_url(protocol)
        if "provider" in data and provider != current_provider:
            self._set_preference_raw(self.TRANSLATE_PROVIDER_KEY, provider)
        if "protocol" in data and protocol != current_protocol:
            self._set_preference_raw(self.TRANSLATE_CUSTOM_PROTOCOL_KEY, protocol)
        if lang is not None:
            self._set_preference_raw(self.TRANSLATE_TARGET_KEY, lang)
        self.events.publish("change", {"scope": "translation", "action": "settings"})
        return self.translation_status()

    def _make_translation_client(self, provider: str, target_lang: str) -> Any:
        provider = translate_mod.normalize_provider(provider)
        if provider == "custom":
            url, model, key, _ = self._custom_translation_credentials()
            if not url or not model:
                raise ApiError(
                    "请先在「设置 → 邮件翻译」中配置自选翻译平台", 400, "translation_not_configured"
                )
            protocol = self._custom_translation_protocol()
            translator_cls = (
                translate_mod.AnthropicCompatibleTranslator
                if protocol == "anthropic"
                else translate_mod.OpenAICompatibleTranslator
            )
            try:
                return translator_cls(
                    url, key, model, target_lang,
                    resolver=self.net_resolver, connector=self.net_connector, timeout=30.0,
                    min_interval=self.translate_interval, sleep=self.translate_sleep,
                )
            except translate_mod.TranslateError as exc:
                raise ApiError(exc.message, exc.status, exc.code) from None
        app_id, key, _ = self._baidu_translation_credentials()
        if not app_id or not key:
            raise ApiError(
                "请先在「设置 → 邮件翻译」中配置百度翻译 API", 400, "translation_not_configured"
            )
        return translate_mod.BaiduTranslator(
            app_id, key, target_lang,
            resolver=self.net_resolver, connector=self.net_connector, timeout=15.0,
            min_interval=self.translate_interval, sleep=self.translate_sleep,
        )

    def _translation_result(
        self, row: Any, stored: Any, target_lang: str, *, cached: bool, theme: str = "light",
        images_loaded: bool = True,
    ) -> dict[str, Any]:
        html_fragment = str(stored["body_html"] or "") if "body_html" in stored.keys() else ""
        if html_fragment:
            html_doc = render_email_document(
                harden_blocked_fragment(html_fragment), allow_remote=False, theme=theme
            )
            html_images = (
                render_email_document(html_fragment, allow_remote=True, theme=theme)
                if images_loaded else ""
            )
        else:
            plain_fragment = text_to_html(str(stored["body_text"] or ""))
            html_doc = render_email_document(plain_fragment, allow_remote=False, theme=theme)
            html_images = html_doc if images_loaded else ""
        provider = translate_mod.normalize_provider(stored["provider"] if "provider" in stored.keys() else "")
        out = {
            "ok": True,
            "message_id": int(row["id"]),
            "provider": provider,
            "provider_label": translate_mod.provider_label(provider),
            "target_lang": target_lang,
            "target_label": translate_mod.language_label(target_lang),
            "subject": str(stored["subject"] or ""),
            "body_text": str(stored["body_text"] or ""),
            "html": html_doc,
            "theme": theme,
            "cached": bool(cached),
            "truncated": bool(stored["truncated"]) if "truncated" in stored.keys() else False,
            "translated_at": int(stored["updated_at"] or 0),
        }
        if images_loaded:
            out["html_images"] = html_images
        return out

    def translate_message(self, message_id: int, data: Any = None) -> dict[str, Any]:
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        theme = str(data.get("theme") or "light").strip().lower()
        if theme not in ("light", "dark"):
            raise ApiError("无效的主题")
        raw_images = data.get("images")
        if raw_images is None:
            images: bool | None = None
        elif isinstance(raw_images, bool):
            images = raw_images
        else:
            images = str(raw_images).strip().lower() not in ("", "0", "false", "no")
        target_lang = self.translation_target_lang()
        if "target_lang" in data and str(data.get("target_lang") or "").strip():
            raw = str(data.get("target_lang") or "").strip().lower()
            if raw not in translate_mod.LANGUAGE_LABELS:
                raise ApiError("不支持的目标语言")
            target_lang = raw
        row = self._message_row(message_id)
        images_loaded, _ = self._image_loading(row, images)
        provider = self._translation_provider()
        translator = self._make_translation_client(provider, target_lang)
        cache_identity = str(getattr(translator, "cache_identity", "") or "")
        subject = str(row["subject"] or "")
        raw_plain = row["body_text"] or strip_html(row["body_html"] or "")
        body_source = raw_plain[:translate_mod.MAX_BODY_CHARS]
        html_source = str(row["body_html_images"] or row["body_html"] or "").strip()
        if (
            not subject.strip()
            and not body_source.strip()
            and not strip_html(html_source).strip()
        ):
            raise ApiError("这封邮件没有可翻译的内容", 400)
        hash_parts: list[str] = []
        if provider != "baidu":
            hash_parts.extend((provider, cache_identity))
        hash_parts.extend((subject, body_source, html_source))
        source_hash = hashlib.sha1(
            b"\0".join(part.encode("utf-8", "replace") for part in hash_parts)
        ).hexdigest()
        existing = self.db.query_one(
            "SELECT * FROM message_translations WHERE message_id=? AND provider=? AND target_lang=?",
            (int(row["id"]), provider, target_lang),
        )
        if (
            existing is not None
            and existing["source_hash"] == source_hash
            and (not html_source or existing["body_html"])
        ):
            return self._translation_result(
                row, existing, target_lang, cached=True, theme=theme, images_loaded=images_loaded
            )
        try:
            translated_subject = translator.translate(subject) if subject.strip() else ""
            if html_source:
                translated_html, truncated = translate_mod.translate_html(
                    translator, html_source, max_chars=translate_mod.MAX_BODY_CHARS
                )
                translated_body = strip_html(translated_html)
            else:
                translated_html = ""
                translated_body = translator.translate(body_source) if body_source.strip() else ""
                truncated = len(raw_plain) > translate_mod.MAX_BODY_CHARS
        except translate_mod.TranslateError as exc:
            raise ApiError(exc.message, exc.status, exc.code) from None
        finally:
            try:
                if self._record_translation_usage(provider, translator.usage_chars, translator.usage_requests):
                    self.events.publish("change", {"scope": "translation"})
            except Exception:  # noqa: BLE001
                pass
        now = self._now()
        self.db.execute(
            "INSERT INTO message_translations(message_id, provider, target_lang, source_hash, subject, body_text, "
            "body_html, truncated, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(message_id, provider, target_lang) DO UPDATE SET "
            "source_hash=excluded.source_hash, subject=excluded.subject, body_text=excluded.body_text, "
            "body_html=excluded.body_html, truncated=excluded.truncated, updated_at=excluded.updated_at",
            (
                int(row["id"]), provider, target_lang, source_hash, translated_subject, translated_body,
                translated_html, 1 if truncated else 0, now, now,
            ),
        )
        stored = self.db.query_one(
            "SELECT * FROM message_translations WHERE message_id=? AND provider=? AND target_lang=?",
            (int(row["id"]), provider, target_lang),
        )
        if stored is None:
            raise ApiError("译文缓存写入失败", 500)
        return self._translation_result(
            row, stored, target_lang, cached=False, theme=theme, images_loaded=images_loaded
        )

    def capabilities(self) -> dict[str, Any]:
        return {
            "search": self.search.status_public(),
            "features": {
                "labels": True,
                "views": True,
                "rules_v2": True,
                "sender_blocks": True,
                "unsubscribe": True,
                "snooze": True,
                "privacy_images": True,
                "translation": True,
            },
            "privacy_images": self.privacy_policy(),
            "translation": self.translation_status(include_app_id=False),
        }

    def rebuild_search_index(self) -> dict[str, Any]:
        status = self.search.rebuild()
        self.events.publish("change", {"scope": "search"})
        return status

    # ---------- 标签 ----------
    LABEL_COLORS = ("#5d7a6c", "#3b7dd8", "#d98b2b", "#c94f4f", "#8a63d2", "#2f9e8f", "#6c7a89", "#b85c9e")
    MAX_LABELS = 100

    @staticmethod
    def _label_fold(name: str) -> str:
        return unicodedata.normalize("NFKC", name or "").casefold()

    def _label_row(self, label_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM labels WHERE id=?", (int(label_id),))
        if row is None:
            raise ApiError("标签不存在", 404)
        return row

    def _label_public(self, row: Any) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "color": row["color"],
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def list_labels(self) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT l.*, COALESCE(agg.total, 0) AS total, COALESCE(agg.unread, 0) AS unread "
            "FROM labels l LEFT JOIN ("
            "SELECT ml.label_id AS label_id, COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN m.seen=0 THEN 1 ELSE 0 END), 0) AS unread "
            "FROM message_labels ml JOIN messages m ON m.id=ml.message_id "
            "WHERE m.folder_role<>'trash' GROUP BY ml.label_id"
            ") agg ON agg.label_id=l.id ORDER BY lower(l.name), l.id"
        )
        out = []
        for r in rows:
            item = self._label_public(r)
            item["count"] = int(r["total"] or 0)
            item["unread"] = int(r["unread"] or 0)
            out.append(item)
        return {"labels": out}

    def _validate_label_fields(self, data: dict[str, Any], existing: Any = None) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        name = existing["name"] if existing is not None else ""
        if "name" in data or existing is None:
            raw = data.get("name")
            name = unicodedata.normalize("NFC", str(raw or "").strip())
            if not name or len(name) > 40:
                raise ApiError("标签名称需为 1–40 个字符")
            if any(ord(c) < 32 or ord(c) == 127 for c in name):
                raise ApiError("标签名称包含无效字符")
        color = existing["color"] if existing is not None else self.LABEL_COLORS[0]
        if "color" in data or existing is None:
            raw_color = str(data.get("color") or color).strip()
            if not COLOR_RE.match(raw_color):
                if existing is None and "color" not in data:
                    color = self.LABEL_COLORS[0]
                else:
                    raise ApiError("标签颜色格式无效")
            else:
                color = raw_color.lower()
        folded = self._label_fold(name)
        dup = self.db.query_one("SELECT id FROM labels WHERE name_folded=?", (folded,))
        if dup is not None and (existing is None or int(dup["id"]) != int(existing["id"])):
            raise ApiError("标签已存在", 409)
        return {"name": name, "name_folded": folded, "color": color}

    def create_label(self, data: dict[str, Any]) -> dict[str, Any]:
        if int(self.db.scalar("SELECT COUNT(*) FROM labels", default=0)) >= self.MAX_LABELS:
            raise ApiError("标签数量已达上限")
        vals = self._validate_label_fields(data)
        now = self._now()
        cur = self.db.execute(
            "INSERT INTO labels(name, name_folded, color, created_at, updated_at) VALUES(?,?,?,?,?)",
            (vals["name"], vals["name_folded"], vals["color"], now, now),
        )
        item = self._label_public(self._label_row(int(cur.lastrowid)))
        item["count"] = 0
        item["unread"] = 0
        self.events.publish("change", {"scope": "labels"})
        return item

    def update_label(self, label_id: int, data: dict[str, Any]) -> dict[str, Any]:
        row = self._label_row(label_id)
        vals = self._validate_label_fields(data, row)
        self.db.execute(
            "UPDATE labels SET name=?, name_folded=?, color=?, updated_at=? WHERE id=?",
            (vals["name"], vals["name_folded"], vals["color"], self._now(), int(label_id)),
        )
        self.events.publish("change", {"scope": "labels"})
        return self._label_public(self._label_row(label_id))

    def delete_label(self, label_id: int) -> None:
        self._label_row(label_id)
        self.db.execute("DELETE FROM labels WHERE id=?", (int(label_id),))
        self.events.publish("change", {"scope": "labels"})

    # ---------- 智能视图 ----------
    VIEW_SCOPES = {"inbox", "unread", "starred", "attachments", "sent", "archive", "junk", "trash", "snoozed", "all"}
    MAX_VIEWS = 50
    _ICON_RE = re.compile(r"^[a-z0-9_-]{1,32}$")

    def _view_public(self, row: Any, known_label_ids: set[int] | None = None) -> dict[str, Any]:
        try:
            raw = json.loads(row["filters_json"] or "{}")
            norm = querymod.normalize_filters(raw)
            valid_filters = True
        except Exception:  # noqa: BLE001
            norm = {"filters": [], "match": "all", "sort": "date"}
            valid_filters = False
        label_ids: list[int] = []
        for item in norm["filters"]:
            if item["field"] == "label":
                vals = item["value"] if isinstance(item["value"], list) else [item["value"]]
                for v in vals:
                    if int(v) not in label_ids:
                        label_ids.append(int(v))
        missing: list[int] = []
        if label_ids:
            if known_label_ids is None:
                marks = ",".join("?" for _ in label_ids)
                known_label_ids = {
                    int(r["id"]) for r in self.db.query(f"SELECT id FROM labels WHERE id IN ({marks})", label_ids)
                }
            missing = [i for i in label_ids if i not in known_label_ids]
        scope = str(row["scope"] or "inbox")
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "icon": row["icon"],
            "scope": scope,
            "filters": {"filters": norm["filters"], "match": norm["match"]},
            "sort": row["sort"],
            "group_by": row["group_by"],
            "position": int(row["position"] or 0),
            "valid": bool(valid_filters and not missing),
            "missing_labels": missing,
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def list_views(self) -> dict[str, Any]:
        rows = self.db.query("SELECT * FROM views ORDER BY position, id")
        known_labels = {int(r["id"]) for r in self.db.query("SELECT id FROM labels")}
        return {"views": [self._view_public(r, known_labels) for r in rows]}

    def _view_row(self, view_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM views WHERE id=?", (int(view_id),))
        if row is None:
            raise ApiError("视图不存在", 404)
        return row

    def _validate_view_fields(self, data: dict[str, Any], existing: Any = None) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        base = dict(existing) if existing is not None else {}
        name = str(data.get("name", base.get("name", "")) or "").strip()
        if not name or len(name) > 60 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise ApiError("视图名称需为 1–60 个字符")
        icon = str(data.get("icon", base.get("icon", "filter")) or "filter").strip()
        if not self._ICON_RE.match(icon):
            raise ApiError("视图图标无效")
        scope = str(data.get("scope", base.get("scope", "inbox")) or "inbox").strip().lower()
        if scope not in self.VIEW_SCOPES:
            raise ApiError("无效的视图范围")
        group_by = str(data.get("group_by", base.get("group_by", "thread")) or "thread").strip().lower()
        if group_by not in ("thread", "message"):
            raise ApiError("无效的分组方式")
        raw_filters = data.get("filters", base.get("filters_json", "{}"))
        try:
            if isinstance(raw_filters, str):
                saved = json.loads(raw_filters or "{}")
            else:
                saved = raw_filters
            norm = querymod.normalize_filters(saved)
        except (ValueError, TypeError) as exc:
            raise ApiError(str(exc) or "筛选条件格式错误") from None
        sort = str(data.get("sort", base.get("sort", norm.get("sort") or "date")) or "date").strip().lower()
        if sort not in ("date", "relevance"):
            raise ApiError("无效的排序方式")
        label_ids: list[int] = []
        for item in norm["filters"]:
            if item["field"] == "label":
                vals = item["value"] if isinstance(item["value"], list) else [item["value"]]
                for v in vals:
                    if int(v) not in label_ids:
                        label_ids.append(int(v))
        if label_ids:
            marks = ",".join("?" for _ in label_ids)
            found = {int(r["id"]) for r in self.db.query(f"SELECT id FROM labels WHERE id IN ({marks})", label_ids)}
            missing = [i for i in label_ids if i not in found]
            if missing:
                raise ApiError("标签不存在", 404)
        position = data.get("position", base.get("position", 0))
        try:
            position = int(position or 0)
        except (TypeError, ValueError):
            raise ApiError("视图排序值无效") from None
        stored = {"filters": norm["filters"], "match": norm["match"]}
        return {
            "name": name, "icon": icon, "scope": scope, "group_by": group_by, "sort": sort,
            "filters_json": json.dumps(stored, ensure_ascii=False), "position": position,
        }

    def create_view(self, data: dict[str, Any]) -> dict[str, Any]:
        if int(self.db.scalar("SELECT COUNT(*) FROM views", default=0)) >= self.MAX_VIEWS:
            raise ApiError("视图数量已达上限")
        vals = self._validate_view_fields(data)
        if "position" not in data or data.get("position") is None:
            vals["position"] = int(self.db.scalar("SELECT COALESCE(MAX(position), -1)+1 FROM views", default=0))
        now = self._now()
        cur = self.db.execute(
            "INSERT INTO views(name, icon, filters_json, sort, group_by, position, scope, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (vals["name"], vals["icon"], vals["filters_json"], vals["sort"], vals["group_by"],
             vals["position"], vals["scope"], now, now),
        )
        self.events.publish("change", {"scope": "views"})
        return self._view_public(self._view_row(int(cur.lastrowid)))

    def update_view(self, view_id: int, data: dict[str, Any]) -> dict[str, Any]:
        row = self._view_row(view_id)
        vals = self._validate_view_fields(data, row)
        self.db.execute(
            "UPDATE views SET name=?, icon=?, filters_json=?, sort=?, group_by=?, position=?, scope=?, updated_at=? "
            "WHERE id=?",
            (vals["name"], vals["icon"], vals["filters_json"], vals["sort"], vals["group_by"],
             vals["position"], vals["scope"], self._now(), int(view_id)),
        )
        self.events.publish("change", {"scope": "views"})
        return self._view_public(self._view_row(view_id))

    def delete_view(self, view_id: int) -> None:
        self._view_row(view_id)
        self.db.execute("DELETE FROM views WHERE id=?", (int(view_id),))
        self.events.publish("change", {"scope": "views"})

    def reorder_views(self, ids: Any) -> dict[str, Any]:
        if not isinstance(ids, list):
            raise ApiError("排序参数无效")
        clean: list[int] = []
        for raw in ids:
            try:
                vid = int(raw)
            except (TypeError, ValueError):
                raise ApiError("排序参数无效") from None
            if vid not in clean:
                clean.append(vid)
        if len(clean) > self.MAX_VIEWS:
            raise ApiError("排序参数无效")
        with self.db.tx():
            for pos, vid in enumerate(clean):
                self.db.execute(
                    "UPDATE views SET position=?, updated_at=? WHERE id=? AND EXISTS (SELECT 1 FROM views WHERE id=?)",
                    (pos, self._now(), vid, vid),
                )
        self.events.publish("change", {"scope": "views"})
        return self.list_views()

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
        self.db.execute(
            "DELETE FROM jobs WHERE dedupe_key IN (SELECT 'snooze:' || id FROM messages WHERE account_id=?)",
            (int(account_id),),
        )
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
        "inbox": "inbox", "unread": "inbox", "attachments": "inbox",
        "sent": "sent", "archive": "archive", "junk": "junk", "trash": "trash",
        "snoozed": "inbox", "all": "all",
    }
    PROMO_HIDDEN_VIEWS = {"inbox", "unread", "starred", "attachments"}

    def _promo_hidden(self, view: str, category: str) -> bool:
        return not category and view in self.PROMO_HIDDEN_VIEWS

    def _resolve_view_params(self, params: dict[str, Any]) -> tuple[dict[str, Any], Any]:
        raw = params.get("view_id")
        if raw in (None, "", 0, "0"):
            return params, None
        try:
            view_id = int(raw)
        except (TypeError, ValueError):
            raise ApiError("无效的视图") from None
        row = self.db.query_one("SELECT * FROM views WHERE id=?", (view_id,))
        if row is None:
            raise ApiError("视图不存在", 404)
        p = dict(params)
        try:
            saved = json.loads(row["filters_json"] or "{}")
        except Exception:  # noqa: BLE001
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        if not p.get("filters"):
            p["filters"] = json.dumps(saved, ensure_ascii=False)
        p["view"] = str(row["scope"] or "inbox")
        p["sort"] = str(row["sort"] or saved.get("sort") or "date")
        if p.get("threads") in (None, ""):
            p["threads"] = "1" if row["group_by"] == "thread" else "0"
        return p, row

    def _parse_cursor(self, raw: Any) -> dict[str, Any] | None:
        text = str(raw or "").strip()
        if not text:
            return None
        if text.startswith("r:"):
            m = re.fullmatch(r"r:([^:]+):(\d+):(\d+)", text)
            if not m:
                raise ApiError("无效的分页游标")
            try:
                rank = float(m.group(1))
            except ValueError:
                raise ApiError("无效的分页游标") from None
            if not math.isfinite(rank):
                raise ApiError("无效的分页游标")
            return {"kind": "relevance", "rank": rank, "date_ts": int(m.group(2)), "id": int(m.group(3))}
        m = re.fullmatch(r"(\d+):(\d+)", text)
        if not m:
            raise ApiError("无效的分页游标")
        return {"kind": "date", "date_ts": int(m.group(1)), "id": int(m.group(2))}

    def _message_filter_full(self, params: dict[str, Any]) -> dict[str, Any]:
        params, view_row = self._resolve_view_params(params)
        view = str(params.get("view") or "inbox")
        if view not in (*self.VIEW_ROLES, "folder", "starred"):
            raise ApiError("无效的视图")
        category = str(params.get("category") or "").strip()
        if category and category not in CATEGORIES:
            raise ApiError("无效的分类")
        where: list[str] = []
        args: list[Any] = []
        now = self._now()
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
        elif view == "all":
            where.append("m.folder_role<>'trash'")
            if account_id is not None:
                where.append("m.account_id=?")
                args.append(account_id)
        elif view == "starred":
            # 星标是跨文件夹主视图：收件箱、归档、已发送与自定义文件夹都汇总，
            # 但排除垃圾邮件、废纸篓与稍后提醒中的邮件（与侧栏计数口径一致）。
            where.append("m.folder_role NOT IN ('junk','trash')")
            where.append("(m.snoozed_until IS NULL OR m.snoozed_until <= ?)")
            args.append(now)
            if account_id is not None:
                where.append("m.account_id=?")
                args.append(account_id)
        elif view == "snoozed":
            where.append("m.snoozed_until IS NOT NULL AND m.snoozed_until > ?")
            args.append(now)
            if account_id is not None:
                where.append("m.account_id=?")
                args.append(account_id)
        else:
            role = self.VIEW_ROLES[view]
            where.append("m.folder_role=?")
            args.append(role)
            if account_id is not None:
                where.append("m.account_id=?")
                args.append(account_id)
            if role == "inbox":
                where.append("(m.snoozed_until IS NULL OR m.snoozed_until <= ?)")
                args.append(now)
        if view == "unread":
            where.append("m.seen=0")
        elif view == "starred":
            where.append("m.flagged=1")
        elif view == "attachments":
            where.append("m.has_attachments=1")
        # 快照：固定 as_of_id，避免翻页时被新邮件/回填打乱
        try:
            requested_snapshot = int(params.get("as_of_id") or 0)
        except (TypeError, ValueError):
            raise ApiError("无效的快照标识") from None
        if requested_snapshot < 0:
            raise ApiError("无效的快照标识")
        snapshot_id = requested_snapshot or int(self.db.scalar("SELECT COALESCE(MAX(id),0) FROM messages", default=0))
        where.append("m.id<=?")
        args.append(snapshot_id)
        try:
            norm = querymod.normalize_filters(params.get("filters"))
        except querymod.QueryError as exc:
            raise ApiError(str(exc)) from None
        raw_match = str(params.get("match") or "").strip().lower()
        if raw_match:
            if raw_match not in querymod.MATCHES:
                raise ApiError("无效的匹配方式")
            norm["match"] = raw_match
        sort = str(params.get("sort") or norm.get("sort") or "date").strip().lower()
        if sort not in ("date", "relevance"):
            raise ApiError("无效的排序方式")
        clauses, clause_params = querymod.compile_filters(norm, "m")
        where.extend(clauses)
        args.extend(clause_params)
        q_clauses, q_params = self._search_clauses(params.get("q") or "")
        where.extend(q_clauses)
        args.extend(q_params)
        search_terms: list[tuple[str, str]] = []
        search_terms.extend(querymod.fts_terms(norm))
        search_terms.extend(self.search.search_tokens(str(params.get("q") or "")[:200], self._split_search))
        rank_expr, rank_params = "", []
        if search_terms and self.search.active:
            pre = self.search.prefilter(search_terms, alias="m")
            if pre["clauses"]:
                where.extend(pre["clauses"])
                args.extend(pre["params"])
            rank_expr = pre["rank_expr"]
            rank_params = list(pre["rank_params"])
        return {
            "where": where, "args": args, "view": view, "category": category, "folder": folder,
            "account_id": account_id, "filters": norm, "sort": sort, "as_of_id": snapshot_id,
            "rank_expr": rank_expr, "rank_params": rank_params, "view_row": view_row,
        }

    def _message_filter(self, params: dict[str, Any]) -> tuple[list[str], list[Any], str, str, str]:
        state = self._message_filter_full(params)
        return state["where"], state["args"], state["view"], state["category"], state["folder"]

    _LIST_COLUMNS = (
        "m.id, m.account_id, m.folder, m.folder_role, m.subject, m.sender_name, m.sender_email, m.date_ts, m.snippet, "
        "m.has_attachments, m.code_value, m.category, m.seen, m.flagged, m.size, m.uid IS NOT NULL AS remote, "
        "m.snoozed_until, m.notify_suppressed"
    )
    _ACTION_COLUMNS = "id, account_id, folder, folder_role, uid, raw_path"
    _ACTION_COLUMNS_M = "m.id, m.account_id, m.folder, m.folder_role, m.uid, m.raw_path"

    def _list_item(self, r: Any) -> dict[str, Any]:
        return {
            "id": int(r["id"]),
            "account_id": int(r["account_id"]),
            "folder": r["folder"],
            "folder_role": r["folder_role"] or "inbox",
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
            "snoozed_until": int(r["snoozed_until"]) if r["snoozed_until"] is not None else None,
            "notify_suppressed": bool(r["notify_suppressed"]),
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
        state = self._message_filter_full(params)
        view, category, folder = state["view"], state["category"], state["folder"]
        base_sql = " AND ".join(state["where"])
        base_params = list(state["args"])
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
        cursor = self._parse_cursor(params.get("cursor"))
        sort = state["sort"]
        rank_expr = state["rank_expr"] if (sort == "relevance" and state["rank_expr"]) else ""
        rank_params = state["rank_params"] if rank_expr else []
        if cursor is not None:
            if bool(rank_expr) != (cursor["kind"] == "relevance"):
                raise ApiError("无效的分页游标")
        threaded = str(params.get("threads") or "").lower() in ("1", "true", "yes")
        if threaded:
            result = self._list_threads(
                query_where, query_params, view, category, category_counts, total, limit, offset,
                rank_expr=rank_expr, rank_params=rank_params, cursor=cursor, snapshot_id=state["as_of_id"],
                sort=sort if rank_expr else "date",
            )
            result["folder"] = folder
            result["unread_total"] = unread_total
            result["as_of_id"] = state["as_of_id"]
            self._attach_labels(result["items"])
            return result
        eff_offset = offset
        if cursor is not None:
            eff_offset = 0
        if rank_expr:
            inner = f"SELECT {self._LIST_COLUMNS}, {rank_expr} AS xmail_rank FROM messages m WHERE {query_where}"
            params_all: list[Any] = [*rank_params, *query_params]
            outer_where = "1=1"
            if cursor is not None:
                outer_where = (
                    "(xmail_rank > ? OR (xmail_rank = ? AND (date_ts < ? OR (date_ts = ? AND id < ?))))"
                )
                params_all.extend([
                    cursor["rank"], cursor["rank"], cursor["date_ts"], cursor["date_ts"], cursor["id"],
                ])
            rows = self.db.query(
                f"SELECT * FROM ({inner}) WHERE {outer_where} "
                "ORDER BY xmail_rank ASC, date_ts DESC, id DESC LIMIT ? OFFSET ?",
                [*params_all, limit, eff_offset],
            )
        else:
            page_where = query_where
            page_params = list(query_params)
            if cursor is not None:
                page_where += " AND (m.date_ts < ? OR (m.date_ts = ? AND m.id < ?))"
                page_params.extend([cursor["date_ts"], cursor["date_ts"], cursor["id"]])
            rows = self.db.query(
                f"SELECT {self._LIST_COLUMNS} FROM messages m WHERE {page_where} "
                "ORDER BY m.date_ts DESC, m.id DESC LIMIT ? OFFSET ?",
                [*page_params, limit, eff_offset],
            )
        items = [self._list_item(r) for r in rows]
        self._attach_labels(items)
        last = rows[-1] if rows else None
        next_cursor = ""
        if last is not None and len(rows) == limit:
            if rank_expr:
                next_cursor = f"r:{repr(float(last['xmail_rank']))}:{int(last['date_ts'])}:{int(last['id'])}"
            else:
                next_cursor = f"{int(last['date_ts'])}:{int(last['id'])}"
        return {
            "items": items,
            "total": total,
            "unread_total": unread_total,
            "offset": eff_offset,
            "limit": limit,
            "category_counts": category_counts,
            "view": view,
            "category": category,
            "folder": folder,
            "sort": sort if rank_expr else "date",
            "as_of_id": state["as_of_id"],
            "next_cursor": next_cursor,
        }

    def _list_thread_messages(self, thread_key: str, params: dict[str, Any]) -> dict[str, Any]:
        scope = {
            k: params.get(k)
            for k in ("view", "account_id", "folder", "q", "category", "filters", "match", "as_of_id", "view_id")
        }
        state = self._message_filter_full(scope)
        where = list(state["where"])
        base_params = list(state["args"])
        view, category, folder = state["view"], state["category"], state["folder"]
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
        items = [self._list_item(r) for r in rows]
        self._attach_labels(items)
        return {
            "items": items,
            "total": sum(category_counts.values()),
            "unread_total": unread_total,
            "offset": offset,
            "limit": limit,
            "category_counts": category_counts,
            "view": view,
            "category": category,
            "folder": folder,
            "as_of_id": state["as_of_id"],
        }

    def _list_threads(
        self, query_where: str, query_params: list[Any], view: str, category: str,
        category_counts: dict[str, int], message_total: int, limit: int, offset: int,
        *, rank_expr: str = "", rank_params: list[Any] | None = None,
        cursor: dict[str, Any] | None = None, snapshot_id: int = 0, sort: str = "date",
    ) -> dict[str, Any]:
        gkey = "(CASE WHEN thread_key<>'' THEN thread_key ELSE 'id:'||id END)"
        thread_total = int(self.db.scalar(
            f"SELECT COUNT(DISTINCT {gkey}) FROM messages m WHERE {query_where}", query_params, default=0,
        ))
        rparams = list(rank_params or [])
        filtered = (
            f"filtered AS (SELECT {self._LIST_COLUMNS}, m.thread_key"
            + (f", {rank_expr} AS xmail_rank" if rank_expr else "")
            + f" FROM messages m WHERE {query_where})"
        )
        ranked_extra = ""
        if rank_expr:
            ranked_extra = f", MIN(xmail_rank) OVER (PARTITION BY {gkey}) AS thread_rank"
        outer_where = "rn=1"
        cursor_params: list[Any] = []
        if cursor is not None:
            if rank_expr:
                outer_where += (
                    " AND (thread_rank > ? OR (thread_rank = ? AND "
                    "(date_ts < ? OR (date_ts = ? AND id < ?))))"
                )
                cursor_params = [
                    cursor["rank"], cursor["rank"], cursor["date_ts"], cursor["date_ts"], cursor["id"],
                ]
            else:
                outer_where += " AND (date_ts < ? OR (date_ts = ? AND id < ?))"
                cursor_params = [cursor["date_ts"], cursor["date_ts"], cursor["id"]]
        outer_order = "date_ts DESC, id DESC"
        if rank_expr:
            outer_order = "thread_rank ASC, date_ts DESC, id DESC"
        eff_offset = 0 if cursor is not None else offset
        rows = self.db.query(
            f"WITH {filtered}, "
            f"ranked AS (SELECT filtered.*, "
            f"COUNT(*) OVER (PARTITION BY {gkey}) AS thread_count, "
            f"SUM(CASE WHEN seen=0 THEN 1 ELSE 0 END) OVER (PARTITION BY {gkey}) AS thread_unread, "
            f"MAX(CASE WHEN flagged=1 THEN 1 ELSE 0 END) OVER (PARTITION BY {gkey}) AS thread_flagged, "
            f"ROW_NUMBER() OVER (PARTITION BY {gkey} ORDER BY date_ts DESC, id DESC) AS rn{ranked_extra} "
            "FROM filtered) "
            f"SELECT * FROM ranked WHERE {outer_where} ORDER BY {outer_order} LIMIT ? OFFSET ?",
            [*rparams, *query_params, *cursor_params, limit, eff_offset],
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
        last = rows[-1] if rows else None
        next_cursor = ""
        if last is not None and len(rows) == limit:
            if rank_expr:
                next_cursor = f"r:{repr(float(last['thread_rank']))}:{int(last['date_ts'])}:{int(last['id'])}"
            else:
                next_cursor = f"{int(last['date_ts'])}:{int(last['id'])}"
        return {
            "items": items,
            "total": thread_total,
            "message_total": message_total,
            "threaded": True,
            "offset": eff_offset,
            "limit": limit,
            "category_counts": category_counts,
            "view": view,
            "category": category,
            "sort": sort,
            "as_of_id": snapshot_id,
            "next_cursor": next_cursor,
        }

    def _attach_labels(self, items: list[dict[str, Any]]) -> None:
        ids = [int(it["id"]) for it in items if it.get("id")]
        by_msg: dict[int, list[dict[str, Any]]] = {}
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            marks = ",".join("?" for _ in chunk)
            rows = self.db.query(
                f"SELECT ml.message_id, l.id, l.name, l.color FROM message_labels ml "
                f"JOIN labels l ON l.id=ml.label_id WHERE ml.message_id IN ({marks}) ORDER BY l.name",
                chunk,
            )
            for r in rows:
                by_msg.setdefault(int(r["message_id"]), []).append(
                    {"id": int(r["id"]), "name": r["name"], "color": r["color"]}
                )
        for it in items:
            it["labels"] = by_msg.get(int(it.get("id") or 0), [])

    def _image_loading(self, row: Any, images: bool | None) -> tuple[bool, dict[str, Any]]:
        policy = self.privacy_policy()
        sender = str(row["sender_email"] or "").strip().lower()
        sender_allowed = bool(sender) and sender in self.image_allowlist()
        if images is None:
            allow = policy == "load" or sender_allowed
        else:
            allow = bool(images)
        return allow, {
            "policy": policy,
            "sender_allowed": sender_allowed,
            "sender_email": sender,
        }

    def clear_render_cache(self) -> None:
        render_cache.clear()

    def get_message(
        self, message_id: int, *, images: bool | None = None, theme: str = "light", compact: bool = False,
    ) -> dict[str, Any]:
        if theme not in ("light", "dark"):
            raise ApiError("无效的主题")
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (int(message_id),))
        if row is None:
            raise ApiError("邮件不存在", 404)
        account = self.db.query_one("SELECT * FROM accounts WHERE id=?", (row["account_id"],))
        body_html = row["body_html"] or ""
        body_text = row["body_text"] or ""
        body_images = row["body_html_images"] or ""
        content_key = hashlib.sha1(
            b"\0".join(
                (body_html.encode("utf-8", "replace"), body_text.encode("utf-8", "replace"),
                 body_images.encode("utf-8", "replace"))
            )
        ).hexdigest()
        prep = render_cache.get(("prep", content_key))
        if prep is None:
            raw_blocked = body_html or text_to_html(body_text)
            blocked_fragment = harden_blocked_fragment(raw_blocked)
            allowed_fragment = body_images or blocked_fragment
            remote_count = remote_resource_count(raw_blocked, allowed_fragment)
            plain_text = body_text or strip_html(body_html)[:20000]
            prep = (blocked_fragment, allowed_fragment, remote_count, plain_text)
            render_cache.put(
                ("prep", content_key), prep,
                len(blocked_fragment) + len(allowed_fragment) + len(plain_text) + 64,
            )
        blocked_fragment, allowed_fragment, remote_count, plain_text = prep
        fragment_images = allowed_fragment
        should_load, image_state = self._image_loading(row, images)

        def render_doc(allow_remote: bool, fragment: str) -> str:
            key = ("doc", content_key, theme, allow_remote)
            cached = render_cache.get(key)
            if cached is not None:
                return cached
            doc = render_email_document(fragment, allow_remote=allow_remote, theme=theme)
            render_cache.put(key, doc, len(doc))
            return doc
        try:
            to_list = json.loads(row["recipients_to"] or "[]")
            cc_list = json.loads(row["recipients_cc"] or "[]")
            attachments = json.loads(row["attachments_json"] or "[]")
        except Exception:  # noqa: BLE001
            to_list, cc_list, attachments = [], [], []
        meta = message_meta(self.db, self.data_dir, row)
        labels = [
            {"id": int(r["id"]), "name": r["name"], "color": r["color"]}
            for r in self.db.query(
                "SELECT l.id, l.name, l.color FROM message_labels ml JOIN labels l ON l.id=ml.label_id "
                "WHERE ml.message_id=? ORDER BY l.name",
                (int(row["id"]),),
            )
        ]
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
            "reply_to": meta["reply_to"],
            "unsubscribe": meta["unsubscribe"],
            "date_ts": int(row["date_ts"]),
            "date_raw": row["date_raw"],
            "snippet": row["snippet"],
            "labels": labels,
        }
        if not compact:
            out["body_text"] = row["body_text"]
        out["plain_text"] = plain_text
        if not compact or not should_load:
            out["html"] = render_doc(False, blocked_fragment)
        blocked = bool(not should_load and remote_count > 0)
        out.update({
            "has_remote_images": remote_count > 0,
            "remote_image_count": remote_count,
            "remote_images_blocked": blocked,
            "images_loaded": should_load,
            "image_loading": image_state,
            "has_attachments": bool(row["has_attachments"]),
            "attachments": [a for a in attachments if not a.get("inline")],
            "code_value": row["code_value"],
            "category": row["category"],
            "category_label": CATEGORY_LABELS.get(row["category"], row["category"]),
            "seen": bool(row["seen"]),
            "flagged": bool(row["flagged"]),
            "snoozed_until": int(row["snoozed_until"]) if row["snoozed_until"] is not None else None,
            "notify_suppressed": bool(row["notify_suppressed"]),
            "thread_key": row["thread_key"] or "",
            "thread_muted": self.rules.is_thread_muted(int(row["account_id"]), row["thread_key"] or ""),
            "size": int(row["size"]),
            "account": self.account_public(account) if account else None,
        })
        if should_load:
            out["html_images"] = render_doc(True, fragment_images)
        return out

    def set_sender_images_allowed(self, message_id: int, allow: Any = True) -> dict[str, Any]:
        row = self._message_row(message_id)
        sender = str(row["sender_email"] or "").strip().lower()
        if not sender or not EMAIL_RE.match(sender):
            raise ApiError("该邮件没有有效的发件地址")
        current = self.image_allowlist()
        if allow:
            if sender not in current:
                current.append(sender)
        else:
            current = [v for v in current if v != sender]
        if len(current) > 200:
            raise ApiError("图片白名单最多 200 个地址")
        self._set_preference_raw("image_allowlist", current)
        self.events.publish("change", {"scope": "preferences"})
        return {"ok": True, "sender_email": sender, "allowed": bool(allow), "image_allowlist": current}

    # ---------- 退订 ----------
    def _unsubscribe_host(self, url: str) -> str:
        try:
            return (urlsplit(url).hostname or "").lower()[:255]
        except ValueError:
            return ""

    def _audit_unsubscribe(self, message_id: int, host: str, method: str, status: int, success: bool, error: str = "") -> None:
        try:
            self.db.execute(
                "INSERT INTO unsubscribe_log(message_id, host, method, status, success, error, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (int(message_id), host[:255], method[:20], int(status), 1 if success else 0, error[:200], self._now()),
            )
        except Exception:  # noqa: BLE001
            pass

    def _check_unsubscribe_rate(self, message_id: int) -> None:
        now = float(self.clock())
        cutoff = now - 3600
        with self._unsub_lock:
            msg_key = f"m:{int(message_id)}"
            for key in list(self._unsub_hits.keys()):
                hits = [t for t in self._unsub_hits[key] if t > cutoff]
                if hits:
                    self._unsub_hits[key] = hits
                else:
                    self._unsub_hits.pop(key, None)
            if len(self._unsub_hits.get(msg_key, [])) >= 3 or len(self._unsub_hits.get("all", [])) >= 20:
                raise ApiError("退订请求过于频繁，请稍后再试", 429)
            self._unsub_hits.setdefault(msg_key, []).append(now)
            self._unsub_hits.setdefault("all", []).append(now)

    def unsubscribe_message(self, message_id: int, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        row = self._message_row(message_id)
        method = str(data.get("method") or "").strip().lower()
        if method not in ("mailto", "link", "one_click"):
            raise ApiError("不支持的退订方式")
        meta = message_meta(self.db, self.data_dir, row)
        unsub = meta["unsubscribe"]
        if method == "mailto":
            items = unsub.get("mailto") or []
            if not items:
                raise ApiError("该邮件没有可用的退订邮箱", 400)
            item = items[0]
            url = str(item.get("url") or "")
            address = str(item.get("address") or "")
            if not url.lower().startswith("mailto:") or "@" not in address:
                raise ApiError("该邮件没有可用的退订邮箱", 400)
            host = address.rsplit("@", 1)[1].lower()[:255]
            return {"ok": True, "method": "mailto", "action": "mailto", "url": url, "address": address, "host": host}
        if method == "link":
            links = unsub.get("links") or []
            if not links:
                raise ApiError("该邮件没有可用的退订链接", 400)
            url = ""
            for item in links:
                try:
                    parts = urlsplit(item)
                except ValueError:
                    continue
                if parts.scheme.lower() in ("http", "https") and parts.netloc:
                    url = item
                    break
            if not url:
                raise ApiError("该邮件没有可用的退订链接", 400)
            host = self._unsubscribe_host(url)
            return {"ok": True, "method": "link", "action": "link", "url": url, "host": host}
        # one_click
        if not unsub.get("one_click") or not unsub.get("one_click_url"):
            raise ApiError("该邮件不支持一键退订", 400)
        url = str(unsub["one_click_url"])
        self._check_unsubscribe_rate(int(row["id"]))
        host = self._unsubscribe_host(url)
        body = b"List-Unsubscribe=One-Click"
        try:
            resp = net_guard.safe_request(
                "POST", url,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                body=body, timeout=10.0, max_bytes=16384,
                resolver=self.net_resolver, connector=self.net_connector,
                require_https=True, allowed_ports={443}, allowed_methods=("POST",),
            )
        except net_guard.NetGuardError as exc:
            self._audit_unsubscribe(int(row["id"]), host, "one_click", 0, False, str(exc))
            raise ApiError(str(exc), 400) from None
        except net_guard.NetRequestError as exc:
            self._audit_unsubscribe(int(row["id"]), host, "one_click", 0, False, str(exc))
            raise ApiError(str(exc), 502) from None
        success = 200 <= int(resp.status) < 300
        if not success:
            msg = "退订服务返回重定向，未跟随" if 300 <= int(resp.status) < 400 else f"退订服务返回 HTTP {int(resp.status)}"
            self._audit_unsubscribe(int(row["id"]), resp.host or host, "one_click", int(resp.status), False, msg)
            raise ApiError(msg, 502)
        self._audit_unsubscribe(int(row["id"]), resp.host or host, "one_click", int(resp.status), True)
        return {"ok": True, "method": "one_click", "success": True, "status": int(resp.status), "host": resp.host or host}

    # ---------- 邮件操作 ----------
    def _action_auth(self, account: Any) -> tuple[str, str]:
        if account["auth_type"] == "oauth2":
            return "", self.oauth.get_access_token(account)
        secret = self.crypto.decrypt(account["secret_enc"] or "")
        if not secret:
            raise MailError("邮箱凭据为空")
        return secret, ""

    ACTIONS = (
        "read", "unread", "star", "unstar", "delete", "archive", "junk", "notjunk", "move",
        "add_label", "remove_label",
    )

    def _eligible_accounts(self, action: str, target: str) -> list[int]:
        accounts = self.db.query("SELECT * FROM accounts ORDER BY id")
        if action in ("move", "junk"):
            move_key = f"folder:{target}" if action == "move" else "junk"
            return [int(a["id"]) for a in accounts if self.rules.account_can_move(a, move_key)]
        if action == "archive":
            return [int(a["id"]) for a in accounts]
        return [int(a["id"]) for a in accounts]

    def bulk_action(
        self, ids: Any, action: str, scope: Any = None, folder: Any = None, label_id: Any = None,
    ) -> dict[str, Any]:
        if action not in self.ACTIONS:
            raise ApiError("无效的操作")
        target_name = str(folder or "").strip()[:255]
        if action == "move" and not target_name:
            raise ApiError("请选择目标文件夹")
        label_row = None
        if action in ("add_label", "remove_label"):
            try:
                lid = int(label_id or 0)
            except (TypeError, ValueError):
                raise ApiError("请选择标签") from None
            if lid <= 0:
                raise ApiError("请选择标签")
            label_row = self._label_row(lid)
        remaining: int | None = None
        if scope is not None:
            if not isinstance(scope, dict):
                raise ApiError("无效的操作范围")
            scope_params = {
                k: scope.get(k)
                for k in ("view", "category", "account_id", "q", "folder", "filters", "match", "as_of_id", "view_id", "sort")
            }
            state = self._message_filter_full(scope_params)
            where = list(state["where"])
            where_args = list(state["args"])
            scope_view, scope_category = state["view"], state["category"]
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
                "add_label": "m.id NOT IN (SELECT message_id FROM message_labels WHERE label_id=?)",
                "remove_label": "m.id IN (SELECT message_id FROM message_labels WHERE label_id=?)",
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
                elif action in ("add_label", "remove_label"):
                    where_args.append(int(label_row["id"]))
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
                f"SELECT {self._ACTION_COLUMNS_M} FROM messages m WHERE {base_sql} "
                "ORDER BY m.date_ts DESC, m.id DESC LIMIT 200",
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
                rows.extend(self.db.query(f"SELECT {self._ACTION_COLUMNS} FROM messages WHERE id IN ({placeholders})", chunk))
            if not rows:
                raise ApiError("邮件不存在", 404)
        if action in ("add_label", "remove_label"):
            updated, skipped = self._apply_label_action(rows, action, int(label_row["id"]))
        else:
            updated, skipped = self._apply_action_rows(rows, action, target_name)
        if updated:
            self.events.publish("change", {"scope": "messages", "action": action})
            if action in ("add_label", "remove_label"):
                self.events.publish("change", {"scope": "labels"})
        if scope is not None:
            result: dict[str, Any] = {"ok": True, "updated": updated, "remaining": remaining}
        else:
            result = {"ok": True, "updated": updated}
        if skipped:
            result["skipped"] = skipped
        return result

    def _apply_label_action(self, rows: list[Any], action: str, label_id: int) -> tuple[int, int]:
        now = self._now()
        ids = [(int(r["id"]),) for r in rows]
        if not ids:
            return 0, 0
        with self.db.tx():
            if action == "add_label":
                before = self.db.scalar("SELECT COUNT(*) FROM message_labels WHERE label_id=? AND message_id IN (" + ",".join("?" for _ in ids) + ")", [label_id, *[i[0] for i in ids]], default=0)
                self.db.executemany(
                    "INSERT OR IGNORE INTO message_labels(message_id, label_id, created_at) VALUES(?,?,?)",
                    [(row_id, label_id, now) for (row_id,) in ids],
                )
                return len(ids) - int(before or 0), 0
            cur = self.db.execute(
                "DELETE FROM message_labels WHERE label_id=? AND message_id IN (" + ",".join("?" for _ in ids) + ")",
                [label_id, *[i[0] for i in ids]],
            )
            return int(cur.rowcount or 0), 0

    def _detach_raw_path(self, m: Any) -> str:
        """把共享的原始邮件文件复制一份独立副本并指向它，避免删除本行时影响其他行。"""
        rel = str(m["raw_path"] or "")
        if not rel:
            return ""
        src = raw_abs(self.data_dir, rel)
        if not src.is_file():
            return ""
        rel_dir = rel.rsplit("/", 1)[0] if "/" in rel else "mail"
        name = f"local-{uuid.uuid4().hex}.eml"
        tmp = src.parent / f".{name}.{uuid.uuid4().hex}.tmp"
        dst = src.parent / name
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return ""
        new_rel = f"{rel_dir}/{name}"
        self.db.execute("UPDATE messages SET raw_path=? WHERE id=?", (new_rel, int(m["id"])))
        return new_rel

    def _resolve_move_uid_conflict(
        self, m: Any, dest: str, dest_role: str, validity: int, uid: int, now: int, *, clear_snooze: bool,
    ) -> Any:
        """移动 UPDATE 撞上 (account, folder, uid) 唯一索引时的收敛：返回被合并删除的行（无则 None）。"""
        other = self.db.query_one(
            "SELECT id, uidvalidity, snoozed_until FROM messages "
            "WHERE account_id=? AND folder=? AND uid=? AND id<>?",
            (int(m["account_id"]), dest, int(uid), int(m["id"])),
        )
        if other is None:
            raise sqlite3.IntegrityError(f"uid conflict row not found for {dest} uid={uid}")
        other_id = int(other["id"])
        if int(other["uidvalidity"] or 0) != validity:
            # 冲突行属于旧的 UIDVALIDITY 代次：它的 UID 已失效，清掉后让本行占用新 UID
            self.db.execute(
                "UPDATE messages SET uid=NULL, uidvalidity=0, updated_at=? WHERE id=?", (now, other_id),
            )
            self.db.execute(
                "UPDATE messages SET folder=?, folder_role=?, uid=?, uidvalidity=?, updated_at=? WHERE id=?",
                (dest, dest_role, int(uid), int(validity), now, int(m["id"])),
            )
            return None
        # 同一 UIDVALIDITY 下的同一条远程邮件：标签并入保留行、稍后提醒迁移后删除本行
        self.db.execute(
            "INSERT OR IGNORE INTO message_labels(message_id, label_id, created_at) "
            "SELECT ?, label_id, created_at FROM message_labels WHERE message_id=?",
            (other_id, int(m["id"])),
        )
        if not clear_snooze:
            m_row = self.db.query_one("SELECT snoozed_until FROM messages WHERE id=?", (int(m["id"]),))
            m_until = int(m_row["snoozed_until"]) if m_row is not None and m_row["snoozed_until"] is not None else 0
            other_until = int(other["snoozed_until"]) if other["snoozed_until"] is not None else 0
            if m_until > other_until:
                self.db.execute(
                    "UPDATE messages SET snoozed_until=?, updated_at=? WHERE id=?", (m_until, now, other_id),
                )
                enqueue_job(
                    self.db, "snooze", {"message_id": other_id, "until": m_until},
                    run_at=m_until, dedupe_key=f"snooze:{other_id}", now=now, conn=self.db.conn(),
                )
        cancel_job(self.db, f"snooze:{int(m['id'])}")
        self.db.execute("DELETE FROM messages WHERE id=?", (int(m["id"]),))
        return m

    def _move_local_row(self, m: Any, dest: str, dest_role: str, located: tuple[int, int] | None = None) -> Any:
        """移动本地行；返回因唯一索引冲突被合并删除的行（调用方在事务提交后清理其 raw 文件）。"""
        now = self.db.now()
        clear_snooze = dest_role != "inbox"
        snooze_sql = ", snoozed_until=NULL" if clear_snooze else ""
        removed = None
        if located is not None:
            validity, uid = located
            try:
                self.db.execute(
                    f"UPDATE messages SET folder=?, folder_role=?, uid=?, uidvalidity=?, updated_at=?{snooze_sql} WHERE id=?",
                    (dest, dest_role, int(uid), int(validity), now, m["id"]),
                )
            except sqlite3.IntegrityError:
                removed = self._resolve_move_uid_conflict(
                    m, dest, dest_role, int(validity), int(uid), now, clear_snooze=clear_snooze,
                )
        elif (m["folder"] or "").lower() == dest.lower():
            self.db.execute(
                f"UPDATE messages SET folder_role=?, updated_at=?{snooze_sql} WHERE id=?",
                (dest_role, now, m["id"]),
            )
        else:
            self._detach_raw_path(m)
            self.db.execute(
                f"UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=?{snooze_sql} WHERE id=?",
                (dest, dest_role, now, m["id"]),
            )
        if clear_snooze:
            cancel_job(self.db, f"snooze:{int(m['id'])}")
        return removed

    def _move_local_rows(
        self, msgs: list[Any], dest_name: str, dest_role: str,
        located_map: dict[int, tuple[int, int]] | None = None,
    ) -> None:
        located_map = located_map or {}
        removed_rows: list[Any] = []
        with self.db.tx():
            for m in msgs:
                located = located_map.get(int(m["uid"])) if m["uid"] is not None else None
                removed = self._move_local_row(m, dest_name, dest_role, located)
                if removed is not None:
                    removed_rows.append(removed)
        for row in removed_rows:
            _remove_raw(self.data_dir, row["raw_path"] or "", self.db)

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
                    with self.db.tx() as conn:
                        conn.executemany(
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
                    with self.db.tx() as conn:
                        conn.executemany(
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
                        except Exception as exc:  # noqa: BLE001
                            log.exception("permanent delete failed")
                            raise ApiError(describe_error(exc, "永久删除"), 502) from exc
                        finally:
                            self._close_imap(imap)
                    delete_message_rows(self.db, self.data_dir, permanent)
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
                            move_msgs = [
                                m for m in normal if (m["folder"] or "").lower() != trash_name.lower()
                            ]
                            moved: set[int] = set()
                            located_map = imap_client.move_many_selected(
                                imap, [int(m["uid"]) for m in move_msgs], trash_name, moved_uids=moved,
                            ) if move_msgs else {}
                            move_ids = {int(m["id"]) for m in move_msgs}
                            ok_msgs: list[Any] = []
                            failed_msgs: list[Any] = []
                            for m in normal:
                                if int(m["id"]) not in move_ids:
                                    ok_msgs.append(m)
                                    continue
                                uid = int(m["uid"])
                                if uid in located_map or uid in moved:
                                    ok_msgs.append(m)
                                else:
                                    failed_msgs.append(m)
                            self._move_local_rows(ok_msgs, trash_name, trash_role, located_map)
                            if any(
                                m["uid"] is not None and int(m["uid"]) in moved and int(m["uid"]) not in located_map
                                for m in ok_msgs
                            ):
                                try:
                                    self.sync._sync_folder(
                                        imap, account_id, trash_name, self.config.initial_sync, None,
                                        role=trash_role, scope="background", claim_null_uid=True,
                                    )
                                except Exception:  # noqa: BLE001
                                    log.warning("inline claim sync failed for %s", trash_name, exc_info=True)
                            updated += len(ok_msgs)
                            skipped += len(failed_msgs)
                        except (MailError, OAuthError, ValueError) as exc:
                            raise ApiError(str(exc), 502) from exc
                        except Exception as exc:  # noqa: BLE001
                            log.exception("delete action failed")
                            raise ApiError(describe_error(exc, "删除"), 502) from exc
                        finally:
                            self._close_imap(imap)
                    else:
                        self._move_local_rows(normal, trash_name, trash_role)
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
                    move_msgs = [m for m in msgs if (m["folder"] or "").lower() != dest_name.lower()]
                    moved: set[int] = set()
                    located_map = imap_client.move_many_selected(
                        imap, [int(m["uid"]) for m in move_msgs], dest_name, moved_uids=moved,
                    ) if move_msgs else {}
                    move_ids = {int(m["id"]) for m in move_msgs}
                    ok_msgs: list[Any] = []
                    failed_msgs: list[Any] = []
                    for m in msgs:
                        if int(m["id"]) not in move_ids:
                            ok_msgs.append(m)
                            continue
                        uid = int(m["uid"])
                        if uid in located_map or uid in moved:
                            ok_msgs.append(m)
                        else:
                            failed_msgs.append(m)
                    self._move_local_rows(ok_msgs, dest_name, dest_role, located_map)
                    if any(
                        m["uid"] is not None and int(m["uid"]) in moved and int(m["uid"]) not in located_map
                        for m in ok_msgs
                    ):
                        try:
                            self.sync._sync_folder(
                                imap, account_id, dest_name, self.config.initial_sync, None,
                                role=dest_role, scope="background", claim_null_uid=True,
                            )
                        except Exception:  # noqa: BLE001
                            log.warning("inline claim sync failed for %s", dest_name, exc_info=True)
                    updated += len(ok_msgs)
                    skipped += len(failed_msgs)
                except (MailError, OAuthError, ValueError) as exc:
                    raise ApiError(str(exc), 502) from exc
                except Exception as exc:  # noqa: BLE001
                    log.exception("move action failed")
                    raise ApiError(describe_error(exc, "移动"), 502) from exc
                finally:
                    self._close_imap(imap)
                continue
            if dest is None:
                dest = self.rules.resolve_move_target(acc, action, imap=None)
            if dest is None:
                skipped += len(msgs)
                continue
            dest_name, dest_role = dest
            self._move_local_rows(msgs, dest_name, dest_role)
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
        cancel_job(self.db, f"snooze:{int(m['id'])}")
        self.db.execute("DELETE FROM messages WHERE id=?", (m["id"],))
        _remove_raw(self.data_dir, m["raw_path"] or "", self.db)

    # ---------- 稍后提醒 ----------
    def _normalize_selected_ids(self, ids: Any) -> list[int]:
        if not isinstance(ids, list) or not ids:
            raise ApiError("请选择邮件")
        clean: list[int] = []
        seen: set[int] = set()
        for v in ids:
            try:
                nid = int(v)
            except (TypeError, ValueError):
                continue
            if nid in seen:
                continue
            seen.add(nid)
            clean.append(nid)
            if len(clean) > 5000:
                raise ApiError("一次最多操作 5000 封邮件")
        if not clean:
            raise ApiError("请选择邮件")
        return clean

    def _rows_for_ids(self, clean_ids: list[int]) -> list[Any]:
        rows: list[Any] = []
        for i in range(0, len(clean_ids), 200):
            chunk = clean_ids[i:i + 200]
            placeholders = ",".join("?" for _ in chunk)
            rows.extend(self.db.query(f"SELECT id FROM messages WHERE id IN ({placeholders})", chunk))
        if not rows:
            raise ApiError("邮件不存在", 404)
        return rows

    def _parse_snooze_until(self, value: Any) -> int:
        if isinstance(value, bool):
            raise ApiError("无效的稍后提醒时间")
        if isinstance(value, float):
            if not value.is_integer():
                raise ApiError("无效的稍后提醒时间")
            until = int(value)
        elif isinstance(value, int):
            until = value
        elif isinstance(value, str) and re.fullmatch(r"-?\d{1,15}", value.strip()):
            until = int(value.strip())
        else:
            raise ApiError("无效的稍后提醒时间")
        now = self._now()
        if until <= now:
            raise ApiError("稍后提醒时间必须晚于当前时间")
        if until > now + 10 * 366 * 86400:
            raise ApiError("稍后提醒时间过于遥远")
        return until

    def snooze_messages(self, ids: Any, until: Any) -> dict[str, Any]:
        until_ts = self._parse_snooze_until(until)
        rows = self._rows_for_ids(self._normalize_selected_ids(ids))
        now = self._now()
        row_ids = sorted({int(r["id"]) for r in rows})
        with self.db.tx() as conn:
            conn.executemany(
                "UPDATE messages SET snoozed_until=?, updated_at=? WHERE id=?",
                [(until_ts, now, mid) for mid in row_ids],
            )
            enqueue_jobs(
                self.db, "snooze",
                [({"message_id": mid, "until": until_ts}, f"snooze:{mid}", until_ts) for mid in row_ids],
                now=now, conn=conn,
            )
        self.events.publish("change", {"scope": "messages", "action": "snooze", "ids": row_ids, "until": until_ts})
        self.worker.wake()
        return {"ok": True, "updated": len(row_ids), "until": until_ts}

    def unsnooze_messages(self, ids: Any) -> dict[str, Any]:
        rows = self._rows_for_ids(self._normalize_selected_ids(ids))
        now = self._now()
        row_ids = sorted({int(r["id"]) for r in rows})
        with self.db.tx() as conn:
            conn.executemany(
                "UPDATE messages SET snoozed_until=NULL, updated_at=? WHERE id=?",
                [(now, mid) for mid in row_ids],
            )
            cancel_jobs(self.db, [f"snooze:{mid}" for mid in row_ids])
        self.events.publish("change", {"scope": "messages", "action": "unsnooze", "ids": row_ids})
        return {"ok": True, "updated": len(row_ids)}

    def _handle_snooze_due(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            mid = int(payload.get("message_id"))
            until = int(payload.get("until"))
        except (TypeError, ValueError):
            return {"skipped": True}
        now = self._now()
        if until > now:
            raise RuntimeError("尚未到稍后提醒时间")
        with self.db.tx() as conn:
            row = conn.execute(
                "SELECT id, snoozed_until, folder_role, notify_suppressed FROM messages WHERE id=?", (mid,)
            ).fetchone()
            if row is None or row["snoozed_until"] is None or int(row["snoozed_until"]) != until:
                return {"skipped": True}
            cur = conn.execute(
                "UPDATE messages SET snoozed_until=NULL, updated_at=? WHERE id=? AND snoozed_until=?",
                (now, mid, until),
            )
            if cur.rowcount != 1:
                return {"skipped": True}
        notify = not bool(row["notify_suppressed"])
        self.events.publish(
            "change", {"scope": "messages", "action": "snooze_due", "ids": [mid], "notify": notify}
        )
        if notify:
            self.events.publish("notify", {"scope": "snooze", "message_id": mid, "ids": [mid]})
        return {"ok": True}

    def list_attachments(self, params: dict[str, Any]) -> dict[str, Any]:
        q = str(params.get("q") or "").strip().replace("\x00", "")[:200]
        kind = str(params.get("kind") or "").strip().lower()
        if kind and kind not in ATTACHMENT_KINDS:
            raise ApiError("无效的附件类型", 400)
        account_id: int | None = None
        raw_account = params.get("account_id")
        if raw_account not in (None, "", "all", 0, "0"):
            try:
                account_id = int(raw_account)
            except (TypeError, ValueError):
                raise ApiError("账户参数无效", 400) from None

        def _ts_param(name: str) -> int | None:
            raw = params.get(name)
            if raw in (None, ""):
                return None
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise ApiError("日期参数无效", 400) from None
            if value < 0:
                raise ApiError("日期参数无效", 400)
            return value

        date_from = _ts_param("date_from")
        date_to = _ts_param("date_to")
        if date_from is not None and date_to is not None and date_from > date_to:
            raise ApiError("日期范围无效", 400)
        try:
            limit = max(1, min(100, int(params.get("limit") or 40)))
        except (TypeError, ValueError):
            limit = 40
        try:
            requested_snapshot = int(params.get("as_of_id") or 0)
        except (TypeError, ValueError):
            raise ApiError("无效的快照标识", 400) from None
        if requested_snapshot < 0:
            raise ApiError("无效的快照标识", 400)
        as_of_id = requested_snapshot or int(
            self.db.scalar("SELECT COALESCE(MAX(id),0) FROM messages", default=0)
        )
        cursor_parts: tuple[int, int, int] | None = None
        cursor = str(params.get("cursor") or "").strip()
        if cursor:
            bits = cursor.split(":")
            if len(bits) != 3:
                raise ApiError("无效的分页游标", 400)
            try:
                cursor_parts = (int(bits[0]), int(bits[1]), int(bits[2]))
            except (TypeError, ValueError):
                raise ApiError("无效的分页游标", 400) from None
            if min(cursor_parts) < 0:
                raise ApiError("无效的分页游标", 400)

        where = ["ma.inline=0", "m.folder_role NOT IN ('junk','trash')", "m.id<=?"]
        args: list[Any] = [as_of_id]
        if account_id is not None:
            where.append("m.account_id=?")
            args.append(account_id)
        if kind:
            where.append("ma.kind=?")
            args.append(kind)
        if date_from is not None:
            where.append("m.date_ts>=?")
            args.append(date_from)
        if date_to is not None:
            where.append("m.date_ts<=?")
            args.append(date_to)
        if q:
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("ma.filename LIKE ? ESCAPE '\\'")
            args.append(f"%{escaped}%")

        base_sql = (
            "FROM message_attachments ma JOIN messages m ON m.id=ma.message_id WHERE "
            + " AND ".join(where)
        )
        total_row = self.db.query_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(ma.size),0) AS s " + base_sql, args
        )
        total = int(total_row["n"] or 0) if total_row is not None else 0
        total_size = int(total_row["s"] or 0) if total_row is not None else 0

        page_where = list(where)
        page_args = list(args)
        if cursor_parts is not None:
            c_date, c_mid, c_idx = cursor_parts
            page_where.append(
                "(m.date_ts<? OR (m.date_ts=? AND (m.id<? OR (m.id=? AND ma.idx>?))))"
            )
            page_args.extend([c_date, c_date, c_mid, c_mid, c_idx])
        page_sql = (
            "SELECT ma.message_id, ma.idx, ma.filename, ma.content_type, ma.size, ma.kind, "
            "m.subject, m.sender_name, m.sender_email, m.date_ts, m.account_id "
            "FROM message_attachments ma JOIN messages m ON m.id=ma.message_id WHERE "
            + " AND ".join(page_where)
            + " ORDER BY m.date_ts DESC, m.id DESC, ma.idx ASC LIMIT ?"
        )
        rows = self.db.query(page_sql, [*page_args, limit + 1])
        has_more = len(rows) > limit
        rows = rows[:limit]
        items = [
            {
                "message_id": int(r["message_id"]),
                "idx": int(r["idx"]),
                "filename": str(r["filename"] or ""),
                "content_type": str(r["content_type"] or ""),
                "size": int(r["size"] or 0),
                "kind": str(r["kind"] or "other"),
                "thumbnail": can_thumbnail(
                    r["filename"] or "", r["content_type"] or "", int(r["size"] or 0)
                ),
                "subject": str(r["subject"] or ""),
                "sender_name": str(r["sender_name"] or ""),
                "sender_email": str(r["sender_email"] or ""),
                "date_ts": int(r["date_ts"] or 0),
                "account_id": int(r["account_id"]),
            }
            for r in rows
        ]
        next_cursor = ""
        if has_more and items:
            last = items[-1]
            next_cursor = f"{last['date_ts']}:{last['message_id']}:{last['idx']}"
        return {
            "items": items,
            "total": total,
            "total_size": total_size,
            "as_of_id": as_of_id,
            "next_cursor": next_cursor,
        }

    def attachment_tree(self, params: dict[str, Any]) -> dict[str, Any]:
        tz = _parse_tz(params)
        offset = tz * 60
        rows = self.db.query(
            "SELECT m.account_id AS aid, "
            "CAST(strftime('%Y', m.date_ts + ?, 'unixepoch') AS INTEGER) AS y, "
            "CAST(strftime('%m', m.date_ts + ?, 'unixepoch') AS INTEGER) AS mo, "
            "COUNT(*) AS n, COALESCE(SUM(ma.size), 0) AS s "
            "FROM message_attachments ma JOIN messages m ON m.id=ma.message_id "
            "WHERE ma.inline=0 AND m.folder_role NOT IN ('junk','trash') "
            "GROUP BY aid, y, mo ORDER BY y DESC, mo DESC, aid ASC",
            (offset, offset),
        )
        years: dict[int, dict[str, Any]] = {}
        total = 0
        total_size = 0
        for r in rows:
            count = int(r["n"] or 0)
            if count <= 0:
                continue
            size = int(r["s"] or 0)
            year = int(r["y"] or 0)
            month = int(r["mo"] or 0)
            total += count
            total_size += size
            ynode = years.get(year)
            if ynode is None:
                ynode = {"year": year, "count": 0, "size": 0, "months": {}}
                years[year] = ynode
            ynode["count"] += count
            ynode["size"] += size
            mnode = ynode["months"].get(month)
            if mnode is None:
                mnode = {"month": month, "count": 0, "size": 0, "accounts": []}
                ynode["months"][month] = mnode
            mnode["count"] += count
            mnode["size"] += size
            mnode["accounts"].append({"account_id": int(r["aid"]), "count": count, "size": size})
        out_years: list[dict[str, Any]] = []
        for year in sorted(years, reverse=True):
            ynode = years[year]
            months: list[dict[str, Any]] = []
            for month in sorted(ynode["months"], reverse=True):
                mnode = ynode["months"][month]
                accounts = sorted(mnode["accounts"], key=lambda x: (-x["count"], x["account_id"]))
                months.append({
                    "month": month,
                    "count": mnode["count"],
                    "size": mnode["size"],
                    "accounts": accounts,
                })
            out_years.append({
                "year": year,
                "count": ynode["count"],
                "size": ynode["size"],
                "months": months,
            })
        return {"total": total, "total_size": total_size, "years": out_years}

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

    @staticmethod
    def _build_attachment_zip(files: list[tuple[str, bytes]]) -> bytes:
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
        return buf.getvalue()

    def get_attachments_zip(self, message_id: int) -> tuple[str, bytes]:
        row = self._message_row(message_id)
        # 先按索引表预估总大小，超限直接 413，避免把超大 .eml 全部解码进内存。
        size_row = self.db.query_one(
            "SELECT COALESCE(SUM(size), 0) AS total FROM message_attachments "
            "WHERE message_id=? AND inline=0",
            (message_id,),
        )
        if int(size_row["total"] or 0) > ZIP_MAX_BYTES:
            raise ApiError("附件总大小超过 100 MB，无法打包下载", 413)
        raw = self._raw_bytes(row)
        files: list[tuple[str, bytes]] = []
        total_bytes = 0
        for a in extract_attachments(raw):
            if a["inline"]:
                continue
            total_bytes += len(a["data"])
            if total_bytes > ZIP_MAX_BYTES:
                raise ApiError("附件总大小超过 100 MB，无法打包下载", 413)
            files.append((a["filename"], a["data"]))
        if not files:
            raise ApiError("该邮件没有可下载的附件", 404)
        stem = self._safe_download_stem(row["subject"] or "", "附件", 60)
        return f"{stem}.zip", self._build_attachment_zip(files)

    def get_attachments_zip_many(self, items: Any) -> tuple[str, bytes]:
        if not isinstance(items, list) or not items:
            raise ApiError("请选择要下载的附件", 400)
        if len(items) > 200:
            raise ApiError("一次最多下载 200 个附件", 400)
        grouped: dict[int, list[int]] = {}
        seen: set[tuple[int, int]] = set()
        for item in items:
            if not isinstance(item, dict):
                raise ApiError("附件参数无效", 400)
            try:
                message_id = int(item.get("message_id"))
                idx = int(item.get("idx"))
            except (TypeError, ValueError):
                raise ApiError("附件参数无效", 400) from None
            if message_id <= 0 or idx < 0:
                raise ApiError("附件参数无效", 400)
            key = (message_id, idx)
            if key in seen:
                continue
            seen.add(key)
            grouped.setdefault(message_id, []).append(idx)
        # 先按索引表预估「真正选中」的附件总大小，超限直接 413，不读任何 .eml。
        estimated = 0
        if seen:
            mids = sorted({mid for mid, _ in seen})
            marks = ",".join("?" for _ in mids)
            for r in self.db.query(
                f"SELECT message_id, idx, size FROM message_attachments "
                f"WHERE inline=0 AND message_id IN ({marks})",
                tuple(mids),
            ):
                if (int(r["message_id"]), int(r["idx"])) in seen:
                    estimated += int(r["size"] or 0)
            if estimated > ZIP_MAX_BYTES:
                raise ApiError("附件总大小超过 100 MB，无法打包下载", 413)
        files: list[tuple[str, bytes]] = []
        total_bytes = 0
        for message_id, indexes in grouped.items():
            try:
                row = self._message_row(message_id)
                raw = self._raw_bytes(row)
            except ApiError:
                continue
            atts = extract_attachments(raw)
            by_idx = {pos: att for pos, att in enumerate(atts) if not att.get("inline")}
            for idx in indexes:
                att = by_idx.get(idx)
                if att is not None:
                    total_bytes += len(att["data"])
                    if total_bytes > ZIP_MAX_BYTES:
                        raise ApiError("附件总大小超过 100 MB，无法打包下载", 413)
                    files.append((att["filename"], att["data"]))
        if not files:
            raise ApiError("所选附件不存在", 404)
        name = f"附件-{time.strftime('%Y%m%d-%H%M')}.zip"
        return name, self._build_attachment_zip(files)

    def get_attachment_inline(self, message_id: int, idx: int) -> tuple[str, str, bytes]:
        filename, _ctype, data = self.get_attachment(message_id, idx)
        if len(data) > THUMBNAIL_MAX_BYTES:
            raise ApiError("图片过大，无法内联预览", 413)
        sniffed = sniff_inline_image(data)
        if not sniffed:
            raise ApiError("该附件不支持内联预览", 415)
        return filename, sniffed, data

    def get_raw_message(self, message_id: int) -> tuple[str, bytes]:
        row = self._message_row(message_id)
        raw = self._raw_bytes(row)
        stem = self._safe_download_stem(row["subject"] or "", f"message-{int(row['id'])}")
        return f"{stem}.eml", raw

    def print_document(self, message_id: int, images: bool | None, theme: str, nonce: str) -> tuple[str, bool]:
        if theme not in ("light", "dark"):
            raise ApiError("无效的主题")
        row = self._message_row(message_id)
        allow, _state = self._image_loading(row, images)
        if allow and row["body_html_images"]:
            fragment = force_img_no_referrer(row["body_html_images"])
        else:
            fragment = force_img_no_referrer(
                harden_blocked_fragment(row["body_html"] or text_to_html(row["body_text"]))
            )
        allow = bool(allow)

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
        img_src = "data: https: http:" if allow else "data:"
        csp = (
            f"default-src 'none'; img-src {img_src}; style-src 'unsafe-inline'; "
            f"script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        theme_attr = ' data-xmail-theme="dark"' if theme == "dark" else ""
        title = html_lib.escape(subject)
        doc = (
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
        return doc, allow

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

    def preview_rule(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.rules.preview_rule(data)
        except ValueError as exc:
            raise ApiError(str(exc)) from None

    def reorder_rules(self, ids: Any) -> dict[str, Any]:
        try:
            rules = self.rules.reorder_rules(ids)
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        self.events.publish("change", {"scope": "rules"})
        return {"rules": rules}

    # ---------- 屏蔽发件人与静音 ----------
    def list_blocks(self) -> dict[str, Any]:
        return {"blocks": self.rules.list_blocks()}

    def create_block(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            block = self.rules.add_block(data)
        except ValueError as exc:
            status = 409 if "已被屏蔽" in str(exc) else 400
            raise ApiError(str(exc), status) from None
        self.events.publish("change", {"scope": "blocks"})
        return block

    def delete_block(self, block_id: int) -> None:
        try:
            self.rules.delete_block(block_id)
        except RuleNotFound as exc:
            raise ApiError(str(exc), 404) from None
        self.events.publish("change", {"scope": "blocks"})

    def set_thread_mute(self, thread_key: str, muted: Any, account_id: Any = None) -> dict[str, Any]:
        try:
            aid = None if account_id in (None, "", 0, "0") else int(account_id)
        except (TypeError, ValueError):
            raise ApiError("账户参数无效") from None
        try:
            res = self.rules.set_thread_mute(thread_key, bool(muted), aid)
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        self.events.publish("change", {"scope": "messages", "action": "mute"})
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
