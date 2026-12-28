"""过滤规则、屏蔽发件人与会话静音路由。"""
from __future__ import annotations

from ..router import Ctx, Router


def _rules_list(ctx: Ctx) -> None:
    ctx.json(ctx.svc.list_rules())


def _rules_create(ctx: Ctx) -> None:
    ctx.json(ctx.svc.create_rule(ctx._read_json()), 201)


def _rule_patch(ctx: Ctx, rule_id: str) -> None:
    ctx.json(ctx.svc.update_rule(int(rule_id), ctx._read_json()))


def _rule_put(ctx: Ctx, rule_id: str) -> None:
    ctx.json(ctx.svc.update_rule(int(rule_id), ctx._read_json()))


def _rule_delete(ctx: Ctx, rule_id: str) -> None:
    ctx.svc.delete_rule(int(rule_id))
    ctx.json({"ok": True})


def _rule_apply(ctx: Ctx, rule_id: str) -> None:
    ctx._read_json()
    ctx.json(ctx.svc.apply_rule(int(rule_id)))


def _rules_preview(ctx: Ctx) -> None:
    ctx.json(ctx.svc.preview_rule(ctx._read_json()))


def _rules_reorder(ctx: Ctx) -> None:
    body = ctx._read_json()
    ctx.json(ctx.svc.reorder_rules(body.get("ids")))


def _blocks_list(ctx: Ctx) -> None:
    ctx.json(ctx.svc.list_blocks())


def _blocks_create(ctx: Ctx) -> None:
    ctx.json(ctx.svc.create_block(ctx._read_json()), 201)


def _blocks_delete(ctx: Ctx, block_id: str) -> None:
    ctx.svc.delete_block(int(block_id))
    ctx.json({"ok": True})


def _thread_mute(ctx: Ctx, thread_key: str) -> None:
    body = ctx._read_json()
    ctx.json(ctx.svc.set_thread_mute(thread_key, bool(body.get("muted", True)), body.get("account_id")))


def register(r: Router) -> None:
    r.add("GET", r"/api/rules", _rules_list, feature="rules_v2")
    r.add("POST", r"/api/rules", _rules_create, feature="rules_v2")
    r.add("PATCH", r"/api/rules/(\d+)", _rule_patch, feature="rules_v2")
    r.add("PUT", r"/api/rules/(\d+)", _rule_put, feature="rules_v2")
    r.add("DELETE", r"/api/rules/(\d+)", _rule_delete, feature="rules_v2")
    r.add("POST", r"/api/rules/(\d+)/apply", _rule_apply, feature="rules_v2")
    r.add("POST", r"/api/rules/preview", _rules_preview, feature="rules_v2")
    r.add("POST", r"/api/rules/reorder", _rules_reorder, feature="rules_v2")
    r.add("GET", r"/api/blocks", _blocks_list, feature="sender_blocks")
    r.add("POST", r"/api/blocks", _blocks_create, feature="sender_blocks")
    r.add("DELETE", r"/api/blocks/(\d+)", _blocks_delete, feature="sender_blocks")
    r.add("POST", r"/api/threads/([0-9a-f]{24})/mute", _thread_mute, feature="sender_blocks")
