"""业务域 Mixin：MessagesMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import hashlib
import json
import re

from .. import render_cache
from ..classifier import CATEGORIES, CATEGORY_LABELS
from ..errors import ApiError
from ..meta import message_meta
from ..parser import remote_resource_count, strip_html, text_to_html
from ..patch_compat import svc_global
from typing import Any

from ..parser import harden_blocked_fragment as _DEFAULT_harden_blocked_fragment
from ..parser import render_email_document as _DEFAULT_render_email_document


class MessagesMixin:
    _LIST_COLUMNS = (
        "m.id, m.account_id, m.folder, m.folder_role, m.subject, m.sender_name, m.sender_email, m.date_ts, m.snippet, "
        "m.has_attachments, m.code_value, m.category, m.seen, m.flagged, m.size, m.uid IS NOT NULL AS remote, "
        "m.snoozed_until, m.notify_suppressed"
    )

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
        harden_blocked_fragment = svc_global("harden_blocked_fragment", _DEFAULT_harden_blocked_fragment)
        render_email_document = svc_global("render_email_document", _DEFAULT_render_email_document)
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

    def _message_row(self, message_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (int(message_id),))
        if row is None:
            raise ApiError("邮件不存在", 404)
        return row
