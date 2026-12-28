"""标签与智能视图路由。"""
from __future__ import annotations

from ..router import Ctx, Router


def _labels_list(ctx: Ctx) -> None:
    ctx.json(ctx.svc.list_labels())


def _labels_create(ctx: Ctx) -> None:
    ctx.json(ctx.svc.create_label(ctx._read_json()), 201)


def _label_patch(ctx: Ctx, label_id: str) -> None:
    ctx.json(ctx.svc.update_label(int(label_id), ctx._read_json()))


def _label_put(ctx: Ctx, label_id: str) -> None:
    ctx.json(ctx.svc.update_label(int(label_id), ctx._read_json()))


def _label_delete(ctx: Ctx, label_id: str) -> None:
    ctx.svc.delete_label(int(label_id))
    ctx.json({"ok": True})


def _views_list(ctx: Ctx) -> None:
    ctx.json(ctx.svc.list_views())


def _views_create(ctx: Ctx) -> None:
    ctx.json(ctx.svc.create_view(ctx._read_json()), 201)


def _views_reorder(ctx: Ctx) -> None:
    body = ctx._read_json()
    ctx.json(ctx.svc.reorder_views(body.get("ids")))


def _view_patch(ctx: Ctx, view_id: str) -> None:
    ctx.json(ctx.svc.update_view(int(view_id), ctx._read_json()))


def _view_put(ctx: Ctx, view_id: str) -> None:
    ctx.json(ctx.svc.update_view(int(view_id), ctx._read_json()))


def _view_delete(ctx: Ctx, view_id: str) -> None:
    ctx.svc.delete_view(int(view_id))
    ctx.json({"ok": True})


def register(r: Router) -> None:
    r.add("GET", r"/api/labels", _labels_list, feature="labels")
    r.add("POST", r"/api/labels", _labels_create, feature="labels")
    r.add("PATCH", r"/api/labels/(\d+)", _label_patch, feature="labels")
    r.add("PUT", r"/api/labels/(\d+)", _label_put, feature="labels")
    r.add("DELETE", r"/api/labels/(\d+)", _label_delete, feature="labels")
    r.add("GET", r"/api/views", _views_list, feature="views")
    r.add("POST", r"/api/views", _views_create, feature="views")
    r.add("POST", r"/api/views/reorder", _views_reorder, feature="views")
    r.add("PATCH", r"/api/views/(\d+)", _view_patch, feature="views")
    r.add("PUT", r"/api/views/(\d+)", _view_put, feature="views")
    r.add("DELETE", r"/api/views/(\d+)", _view_delete, feature="views")
