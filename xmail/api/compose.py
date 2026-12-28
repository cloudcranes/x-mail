"""上传与发信路由。"""
from __future__ import annotations

from ..limits import MAX_UPLOAD
from ..router import Ctx, Router


def _upload(ctx: Ctx) -> None:
    filename = ctx.q1("filename")
    ctype = ctx.q1("type")
    if not ctype:
        header_ct = (ctx.headers.get("Content-Type") or "").split(";")[0].strip()
        if header_ct and header_ct != "application/octet-stream":
            ctype = header_ct
    data = ctx._read_raw(MAX_UPLOAD)
    ctx.json(ctx.svc.create_upload(filename, ctype, data), 201)


def _upload_delete(ctx: Ctx, upload_id: str) -> None:
    ctx.svc.delete_upload(upload_id)
    ctx.json({"ok": True})


def _send(ctx: Ctx) -> None:
    ctx.json(ctx.svc.send_message(ctx._read_json(limit=2_000_000)))


def register(r: Router) -> None:
    r.add("POST", r"/api/uploads", _upload)
    r.add("DELETE", r"/api/uploads/([a-f0-9]{32})", _upload_delete)
    r.add("POST", r"/api/send", _send)
