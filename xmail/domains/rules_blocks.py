"""业务域 Mixin：RulesBlocksMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

from ..errors import ApiError
from ..rules import RuleNotFound
from typing import Any



class RulesBlocksMixin:
    def list_rules(self) -> dict[str, Any]:
        return {"rules": self.rules.list_rules()}

    def create_rule(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            rule = self.rules.create_rule(data)
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        self.events.publish("change", {"scope": "rules"})
        return rule

    def update_rule(self, rule_id: int, data: dict[str, Any]) -> dict[str, Any]:
        try:
            rule = self.rules.update_rule(rule_id, data)
        except RuleNotFound as exc:
            raise ApiError(str(exc), 404) from None
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        self.events.publish("change", {"scope": "rules"})
        return rule

    def delete_rule(self, rule_id: int) -> None:
        try:
            self.rules.delete_rule(rule_id)
        except RuleNotFound as exc:
            raise ApiError(str(exc), 404) from None
        self.events.publish("change", {"scope": "rules"})

    def apply_rule(self, rule_id: int) -> dict[str, Any]:
        try:
            res = self.rules.apply_to_existing(rule_id)
        except RuleNotFound as exc:
            raise ApiError(str(exc), 404) from None
        if res.get("updated"):
            self.events.publish("change", {"scope": "messages", "action": "rule"})
        return res

    def preview_rule(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.rules.preview_rule(data)
        except ValueError as exc:
            raise ApiError(str(exc)) from None

    def reorder_rules(self, ids: Any) -> dict[str, Any]:
        try:
            rules = self.rules.reorder_rules(ids)
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        self.events.publish("change", {"scope": "rules"})
        return {"rules": rules}

    def list_blocks(self) -> dict[str, Any]:
        return {"blocks": self.rules.list_blocks()}

    def create_block(self, data: dict[str, Any]) -> dict[str, Any]:
        try:
            block = self.rules.add_block(data)
        except ValueError as exc:
            status = 409 if "已被屏蔽" in str(exc) else 400
            raise ApiError(str(exc), status) from None
        self.events.publish("change", {"scope": "blocks"})
        return block

    def delete_block(self, block_id: int) -> None:
        try:
            self.rules.delete_block(block_id)
        except RuleNotFound as exc:
            raise ApiError(str(exc), 404) from None
        self.events.publish("change", {"scope": "blocks"})

    def set_thread_mute(self, thread_key: str, muted: Any, account_id: Any = None) -> dict[str, Any]:
        try:
            aid = None if account_id in (None, "", 0, "0") else int(account_id)
        except (TypeError, ValueError):
            raise ApiError("账户参数无效") from None
        try:
            res = self.rules.set_thread_mute(thread_key, bool(muted), aid)
        except ValueError as exc:
            raise ApiError(str(exc)) from None
        self.events.publish("change", {"scope": "messages", "action": "mute"})
        return res
