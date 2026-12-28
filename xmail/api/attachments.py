"""附件中心、下载、打包与打印路由。"""
from __future__ import annotations

import secrets

from ..parser import print_document_csp
from ..router import Ctx, Router


def _list(ctx: Ctx) -> None:
    ctx.json(ctx.svc.list_attachments(ctx.qparams()))


def _tree(ctx: Ctx) -> None:
    ctx.json(ctx.svc.attachment_tree(ctx.qparams()))


def _zip_many(ctx: Ctx) -> None:
    body = ctx._read_json()
    name, data = ctx.svc.get_attachments_zip_many(body.get("items"))
    ctx._send_bytes(200, data, "application/zip", {
        "Content-Disposition": ctx._content_disposition(name, "attachments.zip"),
        "Cache-Control": "private, no-store",
    })


def _download(ctx: Ctx, message_id: str, idx: str) -> None:
    mid, i = int(message_id), int(idx)
    inline = ctx.q1("inline").lower() in ("1", "true", "yes")
    if inline:
        filename, ctype, data = ctx.svc.get_attachment_inline(mid, i)
        ctx._send_bytes(200, data, ctype, {
            "Content-Disposition": ctx._content_disposition(filename, "attachment", disposition="inline"),
            "Cache-Control": "private, max-age=600",
            "Vary": "Cookie",
            "Cross-Origin-Resource-Policy": "same-origin",
        }, csp="default-src 'none'; sandbox")
        return
    filename, ctype, data = ctx.svc.get_attachment(mid, i)
    ctx._send_bytes(200, data, ctype, {
        "Content-Disposition": ctx._content_disposition(filename, "attachment"),
        "Cache-Control": "private, no-store",
    })


def _zip_single(ctx: Ctx, message_id: str) -> None:
    name, data = ctx.svc.get_attachments_zip(int(message_id))
    ctx._send_bytes(200, data, "application/zip", {
        "Content-Disposition": ctx._content_disposition(name, "attachments.zip"),
        "Cache-Control": "private, no-store",
    })


def _raw(ctx: Ctx, message_id: str) -> None:
    name, data = ctx.svc.get_raw_message(int(message_id))
    ctx._send_bytes(200, data, "message/rfc822", {
        "Content-Disposition": ctx._content_disposition(name, "message.eml"),
        "Cache-Control": "private, no-store",
    })


def _print(ctx: Ctx, message_id: str) -> None:
    raw_images = (ctx.qs.get("images") or [None])[0]
    images = None if raw_images is None else raw_images.lower() not in ("0", "false", "no")
    theme = ctx.q1("theme", "light")
    nonce = secrets.token_urlsafe(16)
    doc, allow = ctx.svc.print_document(int(message_id), images, theme, nonce)
    csp = print_document_csp(allow, nonce)
    ctx._send_bytes(200, doc.encode("utf-8"), "text/html; charset=utf-8", {
        "Cache-Control": "private, no-store",
    }, csp=csp)


def register(r: Router) -> None:
    r.add("GET", r"/api/attachments", _list)
    r.add("GET", r"/api/attachments/tree", _tree)
    r.add("POST", r"/api/attachments/zip", _zip_many)
    r.add("GET", r"/api/messages/(\d+)/attachments/(\d+)", _download)
    r.add("GET", r"/api/messages/(\d+)/attachments\.zip", _zip_single)
    r.add("GET", r"/api/messages/(\d+)/raw", _raw)
    r.add("GET", r"/api/messages/(\d+)/print", _print)
