"""业务域 Mixin：SearchFilterMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import json
import math
import re

from .. import query as querymod
from ..classifier import CATEGORIES
from ..errors import ApiError
from typing import Any



class SearchFilterMixin:
    VIEW_ROLES = {
        "inbox": "inbox", "unread": "inbox", "attachments": "inbox",
        "sent": "sent", "archive": "archive", "junk": "junk", "trash": "trash",
        "snoozed": "inbox", "all": "all",
    }

    def rebuild_search_index(self) -> dict[str, Any]:
        status = self.search.rebuild()
        self.events.publish("change", {"scope": "search"})
        return status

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
