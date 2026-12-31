"""业务域 Mixin：PreferencesMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import json

from ..errors import ApiError
from ._shared import EMAIL_RE
from typing import Any



class PreferencesMixin:
    FEATURE_KEYS = (
        "labels", "views", "rules_v2", "sender_blocks", "unsubscribe", "snooze",
        "privacy_images", "translation", "temp_mail",
    )

    def _setting_row(self, key: str) -> Any:
        return self.db.query_one("SELECT value_json FROM settings WHERE key=?", (key,))

    def get_preference(self, key: str, default: Any = None) -> Any:
        row = self._setting_row(key)
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except Exception:  # noqa: BLE001
            return default

    def _set_preference_raw(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT INTO settings(key, value_json, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), self._now()),
        )

    def privacy_policy(self) -> str:
        policy = str(self.get_preference("privacy_images", "load") or "load")
        return policy if policy in ("load", "prompt", "block") else "load"

    def image_allowlist(self) -> list[str]:
        raw = self.get_preference("image_allowlist", [])
        if not isinstance(raw, list):
            return []
        return [str(v).strip().lower() for v in raw if isinstance(v, str) and EMAIL_RE.match(str(v).strip())][:200]

    def preferences_public(self) -> dict[str, Any]:
        return {
            "privacy_images": self.privacy_policy(),
            "image_allowlist": self.image_allowlist(),
        }

    def update_preferences(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        policy: str | None = None
        if "privacy_images" in data:
            policy = str(data.get("privacy_images") or "").strip().lower()
            if policy not in ("load", "prompt", "block"):
                raise ApiError("无效的图片加载策略")
        clean: list[str] | None = None
        if "image_allowlist" in data:
            raw = data.get("image_allowlist")
            if not isinstance(raw, list):
                raise ApiError("图片白名单格式错误")
            clean = []
            for item in raw:
                addr = str(item or "").strip().lower()
                if not addr or not EMAIL_RE.match(addr):
                    raise ApiError("图片白名单包含无效邮箱地址")
                if addr not in clean:
                    clean.append(addr)
            if len(clean) > 200:
                raise ApiError("图片白名单最多 200 个地址")
        if policy is not None:
            self._set_preference_raw("privacy_images", policy)
        if clean is not None:
            self._set_preference_raw("image_allowlist", clean)
        self.events.publish("change", {"scope": "preferences"})
        return self.preferences_public()

    def set_sender_images_allowed(self, message_id: int, allow: Any = True) -> dict[str, Any]:
        row = self._message_row(message_id)
        sender = str(row["sender_email"] or "").strip().lower()
        if not sender or not EMAIL_RE.match(sender):
            raise ApiError("该邮件没有有效的发件地址")
        current = self.image_allowlist()
        if allow:
            if sender not in current:
                current.append(sender)
        else:
            current = [v for v in current if v != sender]
        if len(current) > 200:
            raise ApiError("图片白名单最多 200 个地址")
        self._set_preference_raw("image_allowlist", current)
        self.events.publish("change", {"scope": "preferences"})
        return {"ok": True, "sender_email": sender, "allowed": bool(allow), "image_allowlist": current}

    def _env_disabled_features(self) -> set[str]:
        raw = str(getattr(self.config, "features_disabled", "") or "")
        return {part.strip() for part in raw.split(",") if part.strip()}

    def feature_flags(self) -> dict[str, bool]:
        """返回 9 个可开关功能的生效状态（固定顺序）；环境变量禁用的项强制关闭。"""
        stored = self.get_preference("feature_flags", {})
        if not isinstance(stored, dict):
            stored = {}
        env_disabled = self._env_disabled_features()
        return {
            key: (key not in env_disabled and stored.get(key, True) is not False)
            for key in self.FEATURE_KEYS
        }

    def feature_enabled(self, key: str) -> bool:
        """单键判定：环境变量禁用优先，其次看数据库偏好（未配置默认开启）。"""
        key = str(key or "")
        if not key:
            return True
        if key in self._env_disabled_features():
            return False
        stored = self.get_preference("feature_flags", {})
        if not isinstance(stored, dict):
            stored = {}
        return stored.get(key, True) is not False

    def set_feature_flags(self, data: dict[str, Any]) -> dict[str, bool]:
        """原子更新功能开关：先全量校验 key 与布尔值，再一次性写库。"""
        if not isinstance(data, dict):
            raise ApiError("功能开关格式错误")
        clean: dict[str, bool] = {}
        for key, value in data.items():
            if not isinstance(key, str) or key not in self.FEATURE_KEYS:
                raise ApiError(f"不支持的功能开关：{key}")
            if not isinstance(value, bool):
                raise ApiError(f"功能开关 {key} 必须是布尔值")
            clean[key] = value
        stored = self.get_preference("feature_flags", {})
        if not isinstance(stored, dict):
            stored = {}
        merged = {k: v for k, v in stored.items() if k in self.FEATURE_KEYS}
        merged.update(clean)
        self._set_preference_raw("feature_flags", merged)
        self.events.publish("change", {"scope": "preferences"})
        return self.feature_flags()
