"""邮件列表、详情与动作路由。"""
from __future__ import annotations

from ..router import Ctx, Router


def _list(ctx: Ctx) -> None:
    ctx.json(ctx.svc.list_messages(ctx.qparams()))


def _action(ctx: Ctx) -> None:
    body = ctx._read_json()
    ctx.json(ctx.svc.bulk_action(
        body.get("ids"), str(body.get("action") or ""), scope=body.get("scope"),
        folder=body.get("folder"), label_id=body.get("label_id"),
    ))


def _snooze(ctx: Ctx) -> None:
    body = ctx._read_json()
    ctx.json(ctx.svc.snooze_messages(body.get("ids"), body.get("until")))


def _unsnooze(ctx: Ctx) -> None:
    body = ctx._read_json()
    ctx.json(ctx.svc.unsnooze_messages(body.get("ids")))


def _detail(ctx: Ctx, message_id: str) -> None:
    raw_images = (ctx.qs.get("images") or [None])[0]
    images = None if raw_images is None else raw_images.lower() not in ("0", "false", "no")
    theme = ctx.q1("theme", "light")
    compact = ctx.q1("compact", "0").lower() in ("1", "true", "yes")
    ctx.json(ctx.svc.get_message(int(message_id), images=images, theme=theme, compact=compact))


def _allow_images(ctx: Ctx, message_id: str) -> None:
    body = ctx._read_json()
    ctx.json(ctx.svc.set_sender_images_allowed(int(message_id), body.get("allow", True)))


def _unsubscribe(ctx: Ctx, message_id: str) -> None:
    ctx.json(ctx.svc.unsubscribe_message(int(message_id), ctx._read_json()))


def _translate(ctx: Ctx, message_id: str) -> None:
    ctx.json(ctx.svc.translate_message(int(message_id), ctx._read_json()))


def register(r: Router) -> None:
    r.add("GET", r"/api/messages", _list)
    r.add("POST", r"/api/messages/action", _action)
    r.add("POST", r"/api/messages/snooze", _snooze, feature="snooze")
    r.add("POST", r"/api/messages/unsnooze", _unsnooze, feature="snooze")
    r.add("GET", r"/api/messages/(\d+)", _detail)
    r.add("POST", r"/api/messages/(\d+)/allow-images", _allow_images, feature="privacy_images")
    r.add("POST", r"/api/messages/(\d+)/unsubscribe", _unsubscribe, feature="unsubscribe")
    r.add("POST", r"/api/messages/(\d+)/translate", _translate, feature="translation")
