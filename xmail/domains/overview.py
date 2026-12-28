"""业务域 Mixin：OverviewMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import calendar
import time

from ..classifier import CATEGORIES, CATEGORY_LABELS
from ..parser import ATTACHMENT_KINDS
from ._shared import _parse_tz
from datetime import date, timedelta
from typing import Any



class OverviewMixin:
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

    def capabilities(self) -> dict[str, Any]:
        return {
            "search": self.search.status_public(),
            "features": self.feature_flags(),
            "privacy_images": self.privacy_policy(),
            "translation": self.translation_status(include_app_id=False),
        }
