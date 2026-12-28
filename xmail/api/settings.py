"""翻译设置与功能启停路由。"""
from __future__ import annotations

from ..router import Ctx, Router


def _translation_get(ctx: Ctx) -> None:
    ctx.json(ctx.svc.translation_status())


def _translation_put(ctx: Ctx) -> None:
    ctx.json(ctx.svc.save_translation_settings(ctx._read_json()))


def _features_get(ctx: Ctx) -> None:
    ctx.json({"features": ctx.svc.feature_flags()})


def _features_put(ctx: Ctx) -> None:
    body = ctx._read_json()
    if isinstance(body, dict) and set(body.keys()) == {"features"} and isinstance(body.get("features"), dict):
        body = body["features"]
    ctx.json({"features": ctx.svc.set_feature_flags(body)})


def register(r: Router) -> None:
    r.add("GET", r"/api/settings/translation", _translation_get)
    r.add("PUT", r"/api/settings/translation", _translation_put, feature="translation")
    r.add("GET", r"/api/settings/features", _features_get)
    r.add("PUT", r"/api/settings/features", _features_put)
