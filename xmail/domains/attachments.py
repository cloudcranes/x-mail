"""业务域 Mixin：AttachmentsMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import html as html_lib
import io
import json
import os
import re
import time
import zipfile

from ..errors import ApiError
from ..parser import ATTACHMENT_KINDS, can_thumbnail, extract_attachment, extract_attachments, force_img_no_referrer, print_document_csp, sniff_inline_image, text_to_html
from ..patch_compat import svc_global
from ..store import raw_abs
from ._shared import _parse_tz
from typing import Any

from ..parser import THUMBNAIL_MAX_BYTES as _DEFAULT_THUMBNAIL_MAX_BYTES
from ..limits import ZIP_MAX_BYTES as _DEFAULT_ZIP_MAX_BYTES
from ..parser import harden_blocked_fragment as _DEFAULT_harden_blocked_fragment


class AttachmentsMixin:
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
        ZIP_MAX_BYTES = svc_global("ZIP_MAX_BYTES", _DEFAULT_ZIP_MAX_BYTES)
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
        ZIP_MAX_BYTES = svc_global("ZIP_MAX_BYTES", _DEFAULT_ZIP_MAX_BYTES)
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
        THUMBNAIL_MAX_BYTES = svc_global("THUMBNAIL_MAX_BYTES", _DEFAULT_THUMBNAIL_MAX_BYTES)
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
        harden_blocked_fragment = svc_global("harden_blocked_fragment", _DEFAULT_harden_blocked_fragment)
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
        csp = print_document_csp(allow, nonce)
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
