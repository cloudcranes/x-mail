"""临时邮箱（Cloudflare temp-mail Worker 代理）路由。"""
from __future__ import annotations

from ..router import Ctx, Router

_ID = r"([A-Za-z0-9_-]{1,64})"


def _status(ctx: Ctx) -> None:
    ctx.json(ctx.svc.tempmail_status())


def _settings_put(ctx: Ctx) -> None:
    ctx.json(ctx.svc.tempmail_save_settings(ctx._read_json()))


def _test(ctx: Ctx) -> None:
    ctx.json(ctx.svc.tempmail_test())


def _domains(ctx: Ctx) -> None:
    ctx.json(ctx.svc.tempmail_domains())


def _bootstrap(ctx: Ctx) -> None:
    ctx.json(ctx.svc.tempmail_bootstrap(
        mailbox_id=ctx.q1("mailbox_id", "") or None,
        limit=ctx.q1("limit", ""),
        before=ctx.q1("before", ""),
    ))


def _sync(ctx: Ctx) -> None:
    ctx.json(ctx.svc.tempmail_sync(
        mailbox_id=ctx.q1("mailbox_id", "") or None,
        limit=ctx.q1("limit", ""),
        before=ctx.q1("before", ""),
    ))


def _mailboxes(ctx: Ctx) -> None:
    ctx.json(ctx.svc.tempmail_list_mailboxes())


def _mailbox_create(ctx: Ctx) -> None:
    ctx.json(ctx.svc.tempmail_create_mailbox(ctx._read_json()))


def _mailbox_update(ctx: Ctx, mailbox_id: str) -> None:
    ctx.json(ctx.svc.tempmail_update_mailbox(mailbox_id, ctx._read_json()))


def _mailbox_delete(ctx: Ctx, mailbox_id: str) -> None:
    ctx.json(ctx.svc.tempmail_delete_mailbox(mailbox_id))


def _messages(ctx: Ctx, mailbox_id: str) -> None:
    ctx.json(ctx.svc.tempmail_list_messages(
        mailbox_id, limit=ctx.q1("limit", ""), before=ctx.q1("before", ""),
    ))


def _message(ctx: Ctx, mailbox_id: str, message_id: str) -> None:
    raw_images = ctx.q1("images", "")
    images = None if raw_images == "" else raw_images.lower() not in ("0", "false", "no", "off")
    ctx.json(ctx.svc.tempmail_get_message(
        mailbox_id, message_id, theme=ctx.q1("theme", "light"), images=images,
    ))


def _message_read(ctx: Ctx, mailbox_id: str, message_id: str) -> None:
    ctx.json(ctx.svc.tempmail_mark_read(mailbox_id, message_id))


def _attachment(ctx: Ctx, mailbox_id: str, attachment_id: str) -> None:
    filename, ctype, data = ctx.svc.tempmail_get_attachment(mailbox_id, attachment_id)
    ctx._send_bytes(200, data, ctype, {
        "Content-Disposition": ctx._content_disposition(filename, "attachment.bin"),
        "Cache-Control": "private, no-store",
    })


def register(r: Router) -> None:
    F = "temp_mail"
    r.add("GET", r"/api/temp-mail/status", _status, feature=F)
    r.add("PUT", r"/api/temp-mail/settings", _settings_put, feature=F)
    r.add("POST", r"/api/temp-mail/test", _test, feature=F)
    r.add("GET", r"/api/temp-mail/domains", _domains, feature=F)
    r.add("GET", r"/api/temp-mail/bootstrap", _bootstrap, feature=F)
    r.add("GET", r"/api/temp-mail/sync", _sync, feature=F)
    r.add("GET", r"/api/temp-mail/mailboxes", _mailboxes, feature=F)
    r.add("POST", r"/api/temp-mail/mailboxes", _mailbox_create, feature=F)
    r.add("PATCH", rf"/api/temp-mail/mailboxes/{_ID}", _mailbox_update, feature=F)
    r.add("DELETE", rf"/api/temp-mail/mailboxes/{_ID}", _mailbox_delete, feature=F)
    r.add("GET", rf"/api/temp-mail/mailboxes/{_ID}/messages", _messages, feature=F)
    r.add("POST", rf"/api/temp-mail/mailboxes/{_ID}/messages/{_ID}/read", _message_read, feature=F)
    r.add("GET", rf"/api/temp-mail/mailboxes/{_ID}/messages/{_ID}", _message, feature=F)
    r.add("GET", rf"/api/temp-mail/mailboxes/{_ID}/attachments/{_ID}", _attachment, feature=F)
