"""过滤规则 v2、发件人屏蔽与会话静音（入库自动应用 + 手动应用到现有邮件）。

旧列 match_*/action_* 继续读取并双写；新数据存 conditions_json / actions_json。
规则条件使用统一字段语义和 Python 匹配器，不执行客户端 SQL。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from typing import Any, Iterator

from . import imap_client
from . import query as querymod
from .classifier import CATEGORIES, CATEGORY_LABELS
from .db import Database
from .imap_client import MailError

log = logging.getLogger("xmail.rules")

MOVE_SPECIAL = {"archive": "归档", "junk": "垃圾邮件", "trash": "废纸篓"}
MAX_TEXT = 200
MAX_RULE_FILTERS = 10
MAX_RULE_ACTIONS = 10
_EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+$")
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

LEGACY_MATCH_KEYS = ("match_from", "match_subject", "match_to", "match_has_attachment", "match_category")
LEGACY_ACTION_KEYS = ("action_category", "action_star", "action_seen", "action_move")
RULE_CONDITION_FIELDS: dict[str, set[str]] = {
    "from": {"contains", "equals", "not_contains"},
    "to": {"contains", "equals", "not_contains"},
    "subject": {"contains", "equals", "not_contains"},
    "body": {"contains", "equals", "not_contains"},
    "has_attachment": {"eq"},
    "category": {"eq", "not_equals"},
}
ACTION_TYPES = {"category", "star", "seen", "label", "mute", "move"}
SINGLE_ACTIONS = {"category", "star", "seen", "move"}


class RuleNotFound(LookupError):
    pass


def _like(token: str) -> str:
    return "%" + token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _flag3(value: Any, label: str) -> int:
    if isinstance(value, bool):
        return 1 if value else 0
    if value in (None, ""):
        return 0
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label}参数无效") from None
    if num not in (0, 1, 2):
        raise ValueError(f"{label}参数无效")
    return num


def _bool01(value: Any, default: int = 1) -> int:
    if value is None:
        return default
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return 1
        if low in ("0", "false", "no", "off"):
            return 0
        raise ValueError("开关参数无效")
    return 1 if value else 0


def validate_move(value: Any) -> str:
    move = str(value or "").strip()
    if not move:
        return ""
    if move in MOVE_SPECIAL:
        return move
    if move.startswith("folder:"):
        name = move[len("folder:"):].strip()
        if not name or len(name) > MAX_TEXT or any(ord(c) < 32 for c in name):
            raise ValueError("目标文件夹名称无效")
        return f"folder:{name}"
    raise ValueError("无效的移动动作")


def _legacy_conditions_from(row: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for col, field in (("match_from", "from"), ("match_subject", "subject"), ("match_to", "to")):
        val = str(row[col] or "").strip() if col in row.keys() else ""
        if val:
            out.append({"field": field, "op": "contains", "value": val[:MAX_TEXT]})
    has = int(row["match_has_attachment"] or 0) if "match_has_attachment" in row.keys() else 0
    if has == 1:
        out.append({"field": "has_attachment", "op": "eq", "value": True})
    elif has == 2:
        out.append({"field": "has_attachment", "op": "eq", "value": False})
    cat = str(row["match_category"] or "") if "match_category" in row.keys() else ""
    if cat:
        out.append({"field": "category", "op": "eq", "value": cat})
    return out


def _legacy_actions_from(row: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cat = str(row["action_category"] or "") if "action_category" in row.keys() else ""
    if cat:
        out.append({"type": "category", "value": cat})
    star = int(row["action_star"] or 0) if "action_star" in row.keys() else 0
    if star in (1, 2):
        out.append({"type": "star", "value": 1 if star == 1 else 0})
    seen = int(row["action_seen"] or 0) if "action_seen" in row.keys() else 0
    if seen in (1, 2):
        out.append({"type": "seen", "value": 1 if seen == 1 else 0})
    move = str(row["action_move"] or "") if "action_move" in row.keys() else ""
    if move:
        out.append({"type": "move", "value": move})
    return out


def _parse_conditions_value(raw: Any, top_match: Any = None) -> tuple[list[dict[str, Any]], str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except (ValueError, TypeError):
            raise ValueError("规则条件格式错误") from None
    match_raw = top_match
    if isinstance(raw, dict):
        if "match" in raw and raw.get("match") not in (None, ""):
            match_raw = raw.get("match")
        raw = raw.get("filters", raw.get("conditions", []))
    if not isinstance(raw, list):
        raise ValueError("规则条件格式错误")
    if not raw or len(raw) > MAX_RULE_FILTERS:
        raise ValueError("规则需要 1–10 个匹配条件")
    match = str(match_raw or "all").strip().lower()
    if match not in ("all", "any"):
        raise ValueError("无效的匹配方式")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("规则条件格式错误")
        try:
            norm = querymod.normalize_filter(item)
        except querymod.QueryError as exc:
            raise ValueError(str(exc)) from None
        field, op = norm["field"], norm["op"]
        if field not in RULE_CONDITION_FIELDS or op not in RULE_CONDITION_FIELDS[field]:
            raise ValueError("不支持的规则条件")
        out.append(norm)
    return out, match


def _normalize_action(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("规则动作格式错误")
    typ = str(raw.get("type") or raw.get("action") or "").strip().lower()
    if typ not in ACTION_TYPES:
        raise ValueError("无效的规则动作")
    value = raw.get("value")
    if typ == "category":
        cat = str(value or "").strip()
        if cat not in CATEGORIES:
            raise ValueError("无效的动作分类")
        return {"type": "category", "value": cat}
    if typ in ("star", "seen"):
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("1", "true", "yes", "on"):
                num = 1
            elif low in ("0", "false", "no", "off"):
                num = 0
            else:
                raise ValueError("无效的标记动作")
        elif isinstance(value, bool):
            num = 1 if value else 0
        else:
            try:
                num = int(value)
            except (TypeError, ValueError):
                raise ValueError("无效的标记动作") from None
            if num not in (0, 1):
                raise ValueError("无效的标记动作")
        return {"type": typ, "value": num}
    if typ == "label":
        if isinstance(value, bool):
            raise ValueError("无效的标签动作")
        try:
            lid = int(value)
        except (TypeError, ValueError):
            raise ValueError("无效的标签动作") from None
        if lid <= 0:
            raise ValueError("无效的标签动作")
        return {"type": "label", "value": lid}
    if typ == "mute":
        if value in (False, 0, "0", "false", "no", "off"):
            raise ValueError("无效的静音动作")
        return {"type": "mute"}
    # move
    move = validate_move(value)
    if not move:
        raise ValueError("无效的移动动作")
    return {"type": "move", "value": move}


def _parse_actions_value(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (ValueError, TypeError):
            raise ValueError("规则动作格式错误") from None
    if isinstance(raw, dict):
        raw = raw.get("actions", [])
    if not isinstance(raw, list):
        raise ValueError("规则动作格式错误")
    if not raw or len(raw) > MAX_RULE_ACTIONS:
        raise ValueError("规则需要 1–10 个执行动作")
    out: list[dict[str, Any]] = []
    seen_single: set[str] = set()
    for item in raw:
        act = _normalize_action(item)
        if act["type"] in SINGLE_ACTIONS:
            if act["type"] in seen_single:
                raise ValueError("同一类动作只能设置一次")
            seen_single.add(act["type"])
        out.append(act)
    return out


def _legacy_columns(conditions: list[dict[str, Any]], match: str, actions: list[dict[str, Any]]) -> dict[str, Any]:
    legacy: dict[str, Any] = {
        "match_from": "", "match_subject": "", "match_to": "", "match_has_attachment": 0,
        "match_category": "", "action_category": "", "action_star": 0, "action_seen": 0,
        "action_move": "",
    }
    if match == "all":
        for item in conditions:
            field, op, value = item["field"], item["op"], item["value"]
            if field == "from" and op in ("contains", "equals") and not legacy["match_from"]:
                legacy["match_from"] = str(value)[:MAX_TEXT]
            elif field == "subject" and op in ("contains", "equals") and not legacy["match_subject"]:
                legacy["match_subject"] = str(value)[:MAX_TEXT]
            elif field == "to" and op in ("contains", "equals") and not legacy["match_to"]:
                legacy["match_to"] = str(value)[:MAX_TEXT]
            elif field == "has_attachment" and op == "eq" and not legacy["match_has_attachment"]:
                legacy["match_has_attachment"] = 1 if value else 2
            elif field == "category" and op == "eq" and not legacy["match_category"]:
                legacy["match_category"] = value
    for act in actions:
        typ = act["type"]
        if typ == "category" and not legacy["action_category"]:
            legacy["action_category"] = act["value"]
        elif typ == "star" and not legacy["action_star"]:
            legacy["action_star"] = 1 if act["value"] else 2
        elif typ == "seen" and not legacy["action_seen"]:
            legacy["action_seen"] = 1 if act["value"] else 2
        elif typ == "move" and not legacy["action_move"]:
            legacy["action_move"] = act["value"]
    return legacy


def rule_conditions(rule: Any) -> tuple[list[dict[str, Any]], str]:
    """读取规则条件（新 JSON 优先，回退旧列）。"""
    if isinstance(rule, dict) and "conditions" in rule and "match" in rule:
        return list(rule["conditions"]), str(rule["match"])
    keys = rule.keys() if hasattr(rule, "keys") else []
    raw = rule["conditions_json"] if "conditions_json" in keys else ""
    if raw:
        try:
            data = json.loads(raw)
            match = str(data.get("match") or "all") if isinstance(data, dict) else "all"
            items = data.get("filters", []) if isinstance(data, dict) else data
            if isinstance(items, list):
                out = []
                for item in items:
                    try:
                        norm = querymod.normalize_filter(item)
                    except querymod.QueryError:
                        continue
                    out.append(norm)
                if out:
                    return out, (match if match in ("all", "any") else "all")
        except (ValueError, TypeError):
            pass
    return _legacy_conditions_from(rule), "all"


def rule_actions(rule: Any) -> list[dict[str, Any]]:
    if isinstance(rule, dict) and "actions" in rule:
        return list(rule["actions"])
    keys = rule.keys() if hasattr(rule, "keys") else []
    raw = rule["actions_json"] if "actions_json" in keys else ""
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                data = data.get("actions", [])
            if isinstance(data, list):
                out = []
                for item in data:
                    try:
                        out.append(_normalize_action(item))
                    except ValueError:
                        continue
                if out:
                    return out
        except (ValueError, TypeError):
            pass
    return _legacy_actions_from(rule)


def validate_rule(data: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("请求内容格式错误")
    base = dict(existing or {})
    has_base = bool(base)

    def pick(key: str, default: Any = "") -> Any:
        return data[key] if key in data else base.get(key, default)

    def text(key: str, limit: int = MAX_TEXT) -> str:
        raw = pick(key, "")
        if raw is None:
            return ""
        return str(raw).strip()[:limit]

    name = text("name", 80)
    try:
        account_id = int(pick("account_id", 0) or 0)
    except (TypeError, ValueError):
        raise ValueError("账户参数无效") from None
    if account_id < 0:
        raise ValueError("账户参数无效")

    ex_conditions, ex_match = rule_conditions(base) if has_base else ([], "all")
    ex_actions = rule_actions(base) if has_base else []

    cond_keys = ("conditions", "conditions_json")
    action_keys = ("actions", "actions_json")
    if any(k in data for k in cond_keys):
        raw_cond = data.get("conditions", data.get("conditions_json"))
        conditions, match = _parse_conditions_value(raw_cond, data.get("match"))
    elif has_base and "conditions_json" not in base or (has_base and base.get("conditions_json") and not any(k in data for k in LEGACY_MATCH_KEYS) and "match" not in data):
        conditions, match = ex_conditions, ex_match
        if "match" in data:
            match = str(data.get("match") or "all").strip().lower()
            if match not in ("all", "any"):
                raise ValueError("无效的匹配方式")
    elif has_base and base.get("conditions_json") and not any(k in data for k in LEGACY_MATCH_KEYS):
        conditions, match = ex_conditions, ex_match
        if "match" in data:
            match = str(data.get("match") or "all").strip().lower()
            if match not in ("all", "any"):
                raise ValueError("无效的匹配方式")
    else:
        merged = {k: text(k) for k in ("match_from", "match_subject", "match_to")}
        merged["match_has_attachment"] = _flag3(pick("match_has_attachment", 0), "附件条件")
        mc = text("match_category")
        if mc and mc not in CATEGORIES:
            raise ValueError("无效的匹配分类")
        merged["match_category"] = mc
        match = str(data.get("match") or "all").strip().lower()
        if match not in ("all", "any"):
            raise ValueError("无效的匹配方式")
        if match == "any" and has_base and base.get("conditions_json"):
            match = ex_match
        conditions = _legacy_conditions_from(merged)
        if has_base and base.get("conditions_json") and not any(k in data for k in LEGACY_MATCH_KEYS):
            conditions, match = ex_conditions, ex_match

    if any(k in data for k in action_keys):
        raw_actions = data.get("actions", data.get("actions_json"))
        actions = _parse_actions_value(raw_actions)
    elif has_base and base.get("actions_json") and not any(k in data for k in LEGACY_ACTION_KEYS):
        actions = ex_actions
    else:
        merged_action = {
            "action_category": text("action_category"),
            "action_star": _flag3(pick("action_star", 0), "星标动作"),
            "action_seen": _flag3(pick("action_seen", 0), "已读动作"),
            "action_move": validate_move(pick("action_move", "")),
        }
        if merged_action["action_category"] and merged_action["action_category"] not in CATEGORIES:
            raise ValueError("无效的动作分类")
        actions = _legacy_actions_from(merged_action)
        if has_base and base.get("actions_json") and not any(k in data for k in LEGACY_ACTION_KEYS):
            actions = ex_actions

    if not conditions:
        raise ValueError("至少设置一个匹配条件")
    if not actions:
        raise ValueError("至少设置一个执行动作")

    stop_processing = _bool01(pick("stop_processing", 1), 1)
    try:
        priority = int(pick("priority", 0) or 0)
    except (TypeError, ValueError):
        raise ValueError("规则优先级无效") from None
    if priority < -100000 or priority > 100000:
        raise ValueError("规则优先级无效")

    legacy = _legacy_columns(conditions, match, actions)
    out = {
        "name": name,
        "enabled": _bool01(pick("enabled", 1), 1),
        "account_id": account_id,
        **legacy,
        "conditions_json": json.dumps({"match": match, "filters": conditions}, ensure_ascii=False),
        "actions_json": json.dumps(actions, ensure_ascii=False),
        "stop_processing": stop_processing,
        "priority": priority,
    }
    return out


def _summary_conditions(conditions: list[dict[str, Any]]) -> list[str]:
    parts: list[str] = []
    for item in conditions:
        field, op, value = item["field"], item["op"], item["value"]
        if field == "from":
            if op == "equals":
                parts.append(f"发件人为「{value}」")
            elif op == "not_contains":
                parts.append(f"发件人不含「{value}」")
            else:
                parts.append(f"发件人含「{value}」")
        elif field == "to":
            if op == "equals":
                parts.append(f"收件人为「{value}」")
            elif op == "not_contains":
                parts.append(f"收件人不含「{value}」")
            else:
                parts.append(f"收件人含「{value}」")
        elif field == "subject":
            if op == "equals":
                parts.append(f"主题为「{value}」")
            elif op == "not_contains":
                parts.append(f"主题不含「{value}」")
            else:
                parts.append(f"主题含「{value}」")
        elif field == "body":
            if op == "equals":
                parts.append(f"正文为「{value}」")
            elif op == "not_contains":
                parts.append(f"正文不含「{value}」")
            else:
                parts.append(f"正文含「{value}」")
        elif field == "has_attachment":
            parts.append("含附件" if value else "无附件")
        elif field == "category":
            label = CATEGORY_LABELS.get(value, value)
            parts.append(f"分类不为{label}" if op == "not_equals" else f"分类为{label}")
    return parts


def _summary_actions(actions: list[dict[str, Any]], label_names: dict[int, str] | None = None) -> list[str]:
    parts: list[str] = []
    for act in actions:
        typ = act["type"]
        if typ == "category":
            parts.append(f"分类为{CATEGORY_LABELS.get(act['value'], act['value'])}")
        elif typ == "star":
            parts.append("加星标" if act["value"] else "取消星标")
        elif typ == "seen":
            parts.append("标为已读" if act["value"] else "标为未读")
        elif typ == "label":
            names = label_names or {}
            label = names.get(int(act["value"]), f"#{act['value']}")
            parts.append(f"添加标签「{label}」")
        elif typ == "mute":
            parts.append("不提醒")
        elif typ == "move":
            move = act["value"]
            if move in MOVE_SPECIAL:
                parts.append(f"移至{MOVE_SPECIAL[move]}")
            elif move.startswith("folder:"):
                parts.append(f"移至「{move[len('folder:'):]}」")
    return parts


def rule_summary(rule: Any, label_names: dict[int, str] | None = None) -> str:
    conditions, match = rule_conditions(rule)
    actions = rule_actions(rule)
    conds = _summary_conditions(conditions)
    acts = _summary_actions(actions, label_names)
    if not conds or not acts:
        return ""
    joiner = " 或 " if match == "any" else "，"
    return joiner.join(conds) + " → " + "，".join(acts)


def rule_public(row: Any, label_names: dict[int, str] | None = None) -> dict[str, Any]:
    conditions, match = rule_conditions(row)
    actions = rule_actions(row)
    out = {
        "id": int(row["id"]),
        "name": row["name"],
        "enabled": bool(row["enabled"]),
        "account_id": int(row["account_id"]),
        "match_from": row["match_from"],
        "match_subject": row["match_subject"],
        "match_to": row["match_to"],
        "match_has_attachment": int(row["match_has_attachment"]),
        "match_category": row["match_category"],
        "action_category": row["action_category"],
        "action_star": int(row["action_star"]),
        "action_seen": int(row["action_seen"]),
        "action_move": row["action_move"],
        "conditions": conditions,
        "match": match,
        "actions": actions,
        "stop_processing": bool(row["stop_processing"]) if "stop_processing" in row.keys() else True,
        "priority": int(row["priority"] or 0) if "priority" in row.keys() else 0,
        "created_at": int(row["created_at"]),
        "updated_at": int(row["updated_at"]),
    }
    out["summary"] = rule_summary(out, label_names)
    return out


class RuleEngine:
    def __init__(self, db: Database, auth_fn: Any = None):
        self.db = db
        self.auth_fn = auth_fn

    # ---------- CRUD ----------
    def _label_names(self) -> dict[int, str]:
        return {int(r["id"]): str(r["name"]) for r in self.db.query("SELECT id, name FROM labels")}

    def list_rules(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM rules ORDER BY priority, id")
        names = self._label_names()
        return [rule_public(r, names) for r in rows]

    def get_row(self, rule_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM rules WHERE id=?", (int(rule_id),))
        if row is None:
            raise RuleNotFound("规则不存在")
        return row

    def _check_account(self, account_id: int) -> None:
        if account_id > 0 and self.db.query_one("SELECT id FROM accounts WHERE id=?", (account_id,)) is None:
            raise ValueError("账户不存在")

    def _check_refs(self, vals: dict[str, Any]) -> None:
        actions = _parse_actions_value(vals.get("actions_json", "[]"))
        for act in actions:
            if act["type"] == "label":
                if self.db.query_one("SELECT id FROM labels WHERE id=?", (int(act["value"]),)) is None:
                    raise ValueError("标签不存在")
        # 条件里若引用分类，已在 validate_rule 校验

    def create_rule(self, data: dict[str, Any]) -> dict[str, Any]:
        vals = validate_rule(data)
        self._check_account(vals["account_id"])
        self._check_refs(vals)
        now = self.db.now()
        cols = list(vals.keys())
        cur = self.db.execute(
            f"INSERT INTO rules({', '.join(cols)}, created_at, updated_at) VALUES({', '.join('?' for _ in cols)}, ?, ?)",
            [*vals.values(), now, now],
        )
        return rule_public(self.get_row(int(cur.lastrowid)), self._label_names())

    def update_rule(self, rule_id: int, data: dict[str, Any]) -> dict[str, Any]:
        row = self.get_row(rule_id)
        vals = validate_rule(data, dict(row))
        self._check_account(vals["account_id"])
        # 仅校验本次提交的动作引用：部分更新（如启停）不应因历史标签被删除而失败
        if isinstance(data, dict) and any(k in data for k in ("actions", "actions_json", *LEGACY_ACTION_KEYS)):
            self._check_refs(vals)
        cols = list(vals.keys())
        self.db.execute(
            f"UPDATE rules SET {', '.join(f'{k}=?' for k in cols)}, updated_at=? WHERE id=?",
            [*vals.values(), self.db.now(), int(rule_id)],
        )
        return rule_public(self.get_row(rule_id), self._label_names())

    def delete_rule(self, rule_id: int) -> None:
        self.get_row(rule_id)
        self.db.execute("DELETE FROM rules WHERE id=?", (int(rule_id),))

    def reorder_rules(self, ids: Any) -> list[dict[str, Any]]:
        if not isinstance(ids, list):
            raise ValueError("排序参数无效")
        clean: list[int] = []
        for raw in ids:
            try:
                rid = int(raw)
            except (TypeError, ValueError):
                raise ValueError("排序参数无效") from None
            if rid not in clean:
                clean.append(rid)
        with self.db.tx():
            for pos, rid in enumerate(clean):
                if self.db.query_one("SELECT id FROM rules WHERE id=?", (rid,)) is None:
                    continue
                self.db.execute(
                    "UPDATE rules SET priority=?, updated_at=? WHERE id=?", (pos, self.db.now(), rid)
                )
        return self.list_rules()

    # ---------- 屏蔽发件人 / 静音 ----------
    @staticmethod
    def _normalize_block(kind: str, value: str) -> tuple[str, str]:
        kind = (kind or "").strip().lower()
        raw = str(value or "").strip().lower()
        if kind == "address":
            addr = raw.strip("<>")
            if not _EMAIL_RE.match(addr) or len(addr) > 320:
                raise ValueError("发件人邮箱地址无效")
            return "address", addr
        if kind == "domain":
            domain = raw.lstrip("@").rstrip(".")
            if not _DOMAIN_RE.match(domain) or len(domain) > 253:
                raise ValueError("域名格式无效")
            return "domain", domain
        raise ValueError("无效的屏蔽类型")

    def list_blocks(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM sender_blocks ORDER BY id DESC")
        return [
            {"id": int(r["id"]), "account_id": int(r["account_id"] or 0), "kind": r["kind"],
             "value": r["value"], "created_at": int(r["created_at"])}
            for r in rows
        ]

    def add_block(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ValueError("请求内容格式错误")
        kind, value = self._normalize_block(str(data.get("kind") or ""), str(data.get("value") or ""))
        try:
            account_id = int(data.get("account_id") or 0)
        except (TypeError, ValueError):
            raise ValueError("账户参数无效") from None
        if account_id < 0:
            raise ValueError("账户参数无效")
        self._check_account(account_id)
        dup = self.db.query_one(
            "SELECT id FROM sender_blocks WHERE account_id=? AND kind=? AND value=?",
            (account_id, kind, value),
        )
        if dup is not None:
            raise ValueError("该发件人已被屏蔽")
        now = self.db.now()
        cur = self.db.execute(
            "INSERT INTO sender_blocks(account_id, kind, value, created_at) VALUES(?,?,?,?)",
            (account_id, kind, value, now),
        )
        return {"id": int(cur.lastrowid), "account_id": account_id, "kind": kind, "value": value, "created_at": now}

    def delete_block(self, block_id: int) -> None:
        row = self.db.query_one("SELECT id FROM sender_blocks WHERE id=?", (int(block_id),))
        if row is None:
            raise RuleNotFound("屏蔽记录不存在")
        self.db.execute("DELETE FROM sender_blocks WHERE id=?", (int(block_id),))

    def is_blocked(self, account_id: int, sender_email: str) -> bool:
        email_addr = (sender_email or "").strip().lower()
        if "@" not in email_addr:
            return False
        domain = email_addr.rsplit("@", 1)[1]
        row = self.db.query_one(
            "SELECT id FROM sender_blocks WHERE account_id IN (0, ?) AND "
            "((kind='address' AND value=?) OR (kind='domain' AND value=?)) LIMIT 1",
            (int(account_id), email_addr, domain),
        )
        return row is not None

    def is_thread_muted(self, account_id: int, thread_key: str) -> bool:
        if not thread_key:
            return False
        row = self.db.query_one(
            "SELECT 1 FROM thread_mutes WHERE account_id IN (0, ?) AND thread_key=? LIMIT 1",
            (int(account_id), thread_key),
        )
        return row is not None

    def set_thread_mute(self, thread_key: str, muted: bool, account_id: int | None = None) -> dict[str, Any]:
        key = str(thread_key or "").strip()
        if not re.fullmatch(r"[0-9a-f]{24}", key):
            raise ValueError("无效的会话标识")
        if account_id is None or account_id == 0:
            found = self.db.query_one(
                "SELECT account_id FROM messages WHERE thread_key=? ORDER BY account_id LIMIT 1", (key,)
            )
            account_id = int(found["account_id"]) if found is not None else 0
        else:
            try:
                account_id = int(account_id)
            except (TypeError, ValueError):
                raise ValueError("账户参数无效") from None
            self._check_account(account_id)
        now = self.db.now()
        with self.db.tx():
            if muted:
                self.db.execute(
                    "INSERT OR IGNORE INTO thread_mutes(account_id, thread_key, created_at) VALUES(?,?,?)",
                    (account_id, key, now),
                )
                self.db.execute(
                    "UPDATE messages SET notify_suppressed=1, updated_at=? WHERE thread_key=? AND (account_id=? OR ?=0)",
                    (now, key, account_id, account_id),
                )
            else:
                self.db.execute(
                    "DELETE FROM thread_mutes WHERE thread_key=? AND (account_id=? OR ?=0)",
                    (key, account_id, account_id),
                )
                self.db.execute(
                    "UPDATE messages SET notify_suppressed=0, updated_at=? WHERE thread_key=? AND (account_id=? OR ?=0)",
                    (now, key, account_id, account_id),
                )
        return {"ok": True, "thread_key": key, "muted": bool(muted), "account_id": account_id}

    # ---------- 目标文件夹 ----------
    def _folders(self, account_id: int) -> tuple[dict[str, str], dict[str, str]]:
        rows = self.db.query(
            "SELECT name, role FROM account_folders WHERE account_id=? ORDER BY name", (int(account_id),)
        )
        by_role: dict[str, str] = {}
        by_name: dict[str, str] = {}
        for r in rows:
            by_role.setdefault(r["role"], r["name"])
            by_name[r["name"]] = r["role"]
        return by_role, by_name

    def resolve_move_target(self, account: Any, action_move: str, imap: Any = None) -> tuple[str, str] | None:
        """解析规则/批量操作的移动目标，返回 (文件夹名, 目标角色)。"""
        if not action_move:
            return None
        account_id = int(account["id"])
        by_role, by_name = self._folders(account_id)
        if action_move == "archive":
            if by_role.get("archive"):
                return by_role["archive"], "archive"
            if by_role.get("all"):
                return by_role["all"], "archive"
            name = "Archive"
            if imap is not None:
                try:
                    imap_client.create_folder(imap, name)
                except MailError:
                    return None
                self.db.execute(
                    "INSERT INTO account_folders(account_id, name, role, delimiter, synced, updated_at) "
                    "VALUES(?,?,?,?,1,?) ON CONFLICT(account_id, name) DO UPDATE SET role='archive', synced=1",
                    (account_id, name, "archive", account["imap_delimiter"] or "", self.db.now()),
                )
            return name, "archive"
        if action_move == "junk":
            target = by_role.get("junk")
            return (target, "junk") if target else None
        if action_move == "trash":
            target = by_role.get("trash") or account["trash_folder"]
            return (target, "trash") if target else None
        if action_move.startswith("folder:"):
            name = action_move[len("folder:"):]
            if name in by_name:
                return name, by_name[name]
            return None
        return None

    def account_can_move(self, account: Any, action_move: str) -> bool:
        if not action_move:
            return True
        by_role, by_name = self._folders(int(account["id"]))
        if action_move == "archive":
            return True  # 缺失时自动创建 Archive
        if action_move == "junk":
            return bool(by_role.get("junk"))
        if action_move == "trash":
            return bool(by_role.get("trash") or account["trash_folder"])
        if action_move.startswith("folder:"):
            return action_move[len("folder:"):] in by_name
        return False

    # ---------- 匹配 ----------
    def _matches(self, rule: Any, row: Any) -> bool:
        if int(rule["account_id"] or 0) and int(rule["account_id"]) != int(row["account_id"]):
            return False
        conditions, match = rule_conditions(rule)
        if not conditions:
            return False
        return querymod.match_filters({"filters": conditions, "match": match}, row)

    def _enabled_rules(self, account_id: int) -> list[Any]:
        return self.db.query(
            "SELECT * FROM rules WHERE enabled=1 AND (account_id=0 OR account_id=?) ORDER BY priority, id",
            (int(account_id),),
        )

    def first_match(self, account_id: int, row: Any) -> Any:
        for rule in self._enabled_rules(account_id):
            if self._matches(rule, row):
                return rule
        return None

    # ---------- 应用 ----------
    def _apply_block(self, imap: Any, account: Any, row: Any, folder: str) -> bool:
        account_id = int(account["id"])
        remote = bool(row["uid"] is not None and account["provider"] != "demo" and account["imap_host"])
        now = self.db.now()
        self.db.execute("UPDATE messages SET notify_suppressed=1, updated_at=? WHERE id=?", (now, row["id"]))
        try:
            target = self.resolve_move_target(account, "junk", imap=imap if remote else None)
            if target is not None:
                dest, dest_role = target
                if not (row["folder_role"] == dest_role and row["folder"] == dest):
                    if remote:
                        if imap is None or folder != row["folder"]:
                            raise MailError("内部错误：IMAP 未选中文件夹")
                        located = imap_client.move_selected(imap, int(row["uid"]), dest)
                        if located is not None:
                            validity, uid = located
                            try:
                                self.db.execute(
                                    "UPDATE messages SET folder=?, folder_role=?, uid=?, uidvalidity=?, updated_at=? WHERE id=?",
                                    (dest, dest_role, int(uid), int(validity), now, row["id"]),
                                )
                            except sqlite3.IntegrityError:
                                log.warning("block move: uid %s already exists in %s, detaching", uid, dest)
                                self.db.execute(
                                    "UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=? WHERE id=?",
                                    (dest, dest_role, now, row["id"]),
                                )
                        else:
                            self.db.execute(
                                "UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=? WHERE id=?",
                                (dest, dest_role, now, row["id"]),
                            )
                    else:
                        self.db.execute(
                            "UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=? WHERE id=?",
                            (dest, dest_role, now, row["id"]),
                        )
            else:
                self.db.execute(
                    "UPDATE messages SET folder_role='junk', updated_at=? WHERE id=?", (now, row["id"])
                )
        except MailError:
            log.warning("block move failed for message %s", row["id"], exc_info=True)
            self.db.execute("UPDATE messages SET folder_role='junk', updated_at=? WHERE id=?", (now, row["id"]))
        return True

    def apply_on_ingest(self, imap: Any, account: Any, message_id: int, folder: str) -> bool:
        """同步入库后的新邮件：先处理屏蔽/静音，再按顺序执行规则。"""
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (int(message_id),))
        if row is None or row["folder_role"] != "inbox":
            return False
        account_id = int(account["id"])
        if self.is_blocked(account_id, row["sender_email"]):
            return self._apply_block(imap, account, row, folder)
        if self.is_thread_muted(account_id, row["thread_key"]):
            self.db.execute("UPDATE messages SET notify_suppressed=1 WHERE id=?", (row["id"],))
        matched_any = False
        imap_selected = folder if imap is not None else ""
        try:
            for rule in self._enabled_rules(account_id):
                row = self.db.query_one("SELECT * FROM messages WHERE id=?", (int(message_id),))
                if row is None:
                    break
                if not self._matches(rule, row):
                    continue
                matched_any = True
                actions = rule_actions(rule)
                needs_remote = any(a["type"] in ("star", "seen", "move") for a in actions) and bool(
                    row["uid"] is not None and account["provider"] != "demo" and account["imap_host"]
                )
                if needs_remote and imap is not None and row["folder"] != imap_selected:
                    try:
                        imap_client.select_folder(imap, row["folder"])
                        imap_selected = row["folder"]
                    except Exception:
                        log.warning("rule %s: select folder %s failed", rule["id"], row["folder"])
                        imap_selected = ""
                _changed, _failed = self._apply_rule_result(
                    account, rule, row, imap=imap if needs_remote else None,
                    imap_folder=imap_selected if imap is not None else None,
                )
                if bool(rule["stop_processing"] if "stop_processing" in rule.keys() else 1):
                    break
        finally:
            if imap is not None and imap_selected != folder:
                try:
                    imap_client.select_folder(imap, folder)
                except Exception as exc:
                    raise MailError(f"rule apply: restore folder {folder} failed: {exc}") from exc
        return matched_any

    def _apply_rule_result(
        self, account: Any, rule: Any, row: Any, *, imap: Any = None, imap_folder: str | None = None,
    ) -> tuple[bool, bool]:
        account_id = int(account["id"])
        remote = bool(row["uid"] is not None and account["provider"] != "demo" and account["imap_host"])
        folder = row["folder"]
        actions = rule_actions(rule)
        order = {"category": 0, "label": 1, "mute": 2, "star": 3, "seen": 4, "move": 5}
        actions = sorted(actions, key=lambda a: order.get(a["type"], 9))
        changed = False
        failed = False
        now = self.db.now()
        if remote and any(a["type"] in ("move", "star", "seen") for a in actions):
            if imap is None or imap_folder != folder:
                log.warning("rule %s: IMAP 未选中文件夹 %s", rule["id"], folder)
                return False, True
        try:
            for act in actions:
                typ = act["type"]
                if typ == "category":
                    if row["category"] != act["value"]:
                        self.db.execute(
                            "UPDATE messages SET category=?, updated_at=? WHERE id=?",
                            (act["value"], now, row["id"]),
                        )
                        changed = True
                elif typ == "label":
                    if self.db.query_one("SELECT id FROM labels WHERE id=?", (int(act["value"]),)) is None:
                        continue
                    cur = self.db.execute(
                        "INSERT OR IGNORE INTO message_labels(message_id, label_id, created_at) VALUES(?,?,?)",
                        (row["id"], int(act["value"]), now),
                    )
                    if cur.rowcount:
                        changed = True
                elif typ == "mute":
                    if not int(row["notify_suppressed"] or 0):
                        self.db.execute(
                            "UPDATE messages SET notify_suppressed=1, updated_at=? WHERE id=?", (now, row["id"])
                        )
                        changed = True
                elif typ == "star":
                    flag = int(act["value"])
                    if int(row["flagged"]) != flag:
                        if remote:
                            imap_client.store_flag_many(imap, [int(row["uid"])], "\\Flagged", bool(flag))
                        self.db.execute(
                            "UPDATE messages SET flagged=?, updated_at=? WHERE id=?", (flag, now, row["id"])
                        )
                        changed = True
                elif typ == "seen":
                    seen = int(act["value"])
                    if int(row["seen"]) != seen:
                        if remote:
                            imap_client.store_flag_many(imap, [int(row["uid"])], "\\Seen", bool(seen))
                        self.db.execute(
                            "UPDATE messages SET seen=?, updated_at=? WHERE id=?", (seen, now, row["id"])
                        )
                        changed = True
                elif typ == "move":
                    target = self.resolve_move_target(account, act["value"], imap=imap if remote else None)
                    if target is None:
                        continue
                    dest, dest_role = target
                    if not (row["folder_role"] == dest_role and folder == dest):
                        located = imap_client.move_selected(imap, int(row["uid"]), dest) if remote else None
                        if located is not None:
                            validity, uid = located
                            try:
                                self.db.execute(
                                    "UPDATE messages SET folder=?, folder_role=?, uid=?, uidvalidity=?, updated_at=?, "
                                    "snoozed_until=NULL WHERE id=?",
                                    (dest, dest_role, int(uid), int(validity), now, row["id"]),
                                )
                            except sqlite3.IntegrityError:
                                log.warning("rule %s: uid %s already exists in %s, detaching", rule["id"], uid, dest)
                                self.db.execute(
                                    "UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=?, "
                                    "snoozed_until=NULL WHERE id=?",
                                    (dest, dest_role, now, row["id"]),
                                )
                        else:
                            self.db.execute(
                                "UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=?, "
                                "snoozed_until=NULL WHERE id=?",
                                (dest, dest_role, now, row["id"]),
                            )
                        self.db.execute("DELETE FROM jobs WHERE dedupe_key=?", (f"snooze:{int(row['id'])}",))
                        changed = True
        except MailError:
            failed = True
            log.warning("rule %s action failed for message %s", rule["id"], row["id"], exc_info=True)
        return changed, failed

    def _apply_rule(self, account: Any, rule: Any, row: Any, *, imap: Any = None, imap_folder: str | None = None) -> bool:
        changed, _failed = self._apply_rule_result(account, rule, row, imap=imap, imap_folder=imap_folder)
        return changed

    # ---------- 现有邮件预览与批量执行 ----------
    def _labels_for(self, message_id: int) -> set[int]:
        return {
            int(r["label_id"]) for r in self.db.query(
                "SELECT label_id FROM message_labels WHERE message_id=?", (int(message_id),)
            )
        }

    def _needs_action(self, rule: Any, row: Any, account: Any, actions: list[dict[str, Any]]) -> bool:
        for act in actions:
            typ = act["type"]
            if typ == "category":
                if row["category"] != act["value"]:
                    return True
            elif typ == "star":
                if int(row["flagged"]) != int(act["value"]):
                    return True
            elif typ == "seen":
                if int(row["seen"]) != int(act["value"]):
                    return True
            elif typ == "label":
                if int(act["value"]) not in self._labels_for(int(row["id"])):
                    return True
            elif typ == "mute":
                if not int(row["notify_suppressed"] or 0):
                    return True
            elif typ == "move":
                if account is None or not self.account_can_move(account, act["value"]):
                    continue
                target = self.resolve_move_target(account, act["value"], imap=None)
                if target is not None:
                    dest, dest_role = target
                    if not (row["folder_role"] == dest_role and row["folder"] == dest):
                        return True
        return False

    def _eligible_for_rule(self, rule: Any) -> tuple[dict[int, Any], list[int]]:
        accounts = {int(a["id"]): a for a in self.db.query("SELECT * FROM accounts")}
        if int(rule["account_id"] or 0):
            eligible = [aid for aid in accounts if aid == int(rule["account_id"])]
        else:
            eligible = list(accounts)
        return accounts, eligible

    def _iter_inbox_candidates(self, eligible: list[int]) -> Iterator[Any]:
        if not eligible:
            return
        marks = ",".join("?" for _ in eligible)
        last_date: int | None = None
        last_id: int | None = None
        while True:
            params: list[Any] = [*eligible]
            sql = (
                f"SELECT m.* FROM messages m WHERE m.folder_role='inbox' AND m.account_id IN ({marks})"
            )
            if last_date is not None:
                sql += " AND (m.date_ts < ? OR (m.date_ts = ? AND m.id < ?))"
                params.extend([last_date, last_date, last_id])
            sql += " ORDER BY m.date_ts DESC, m.id DESC LIMIT 500"
            rows = self.db.query(sql, params)
            if not rows:
                return
            for r in rows:
                yield r
            if len(rows) < 500:
                return
            last_date = int(rows[-1]["date_ts"])
            last_id = int(rows[-1]["id"])

    def preview_rule(self, data: dict[str, Any], limit: int = 5000) -> dict[str, Any]:
        rule = validate_rule(data)
        self._check_account(rule["account_id"])
        self._check_refs(rule)
        accounts, eligible = self._eligible_for_rule(rule)
        actions = rule_actions(rule)
        matched = 0
        pending = 0
        for row in self._iter_inbox_candidates(eligible):
            if not self._matches(rule, row):
                continue
            matched += 1
            if self._needs_action(rule, row, accounts.get(int(row["account_id"])), actions):
                pending += 1
            if matched >= limit:
                break
        return {"ok": True, "matched": matched, "pending": pending, "truncated": matched >= limit}

    def apply_to_existing(self, rule_id: int, limit: int = 200) -> dict[str, Any]:
        """把一条规则应用到收件箱里尚未满足动作的现有邮件（每批最多 limit 封）。"""
        rule = self.get_row(rule_id)
        accounts, eligible = self._eligible_for_rule(rule)
        if not eligible:
            return {"ok": True, "updated": 0, "remaining": 0}
        actions = rule_actions(rule)
        needs_remote_action = any(a["type"] in ("star", "seen", "move") for a in actions)
        batch_limit = max(1, min(500, int(limit)))
        selected: list[Any] = []
        total_need = 0
        for row in self._iter_inbox_candidates(eligible):
            if not self._matches(rule, row):
                continue
            if not self._needs_action(rule, row, accounts.get(int(row["account_id"])), actions):
                continue
            total_need += 1
            if len(selected) < batch_limit:
                selected.append(row)
        remaining = max(0, total_need - len(selected))
        updated = 0
        failed = 0
        by_account: dict[int, list[Any]] = {}
        for row in selected:
            by_account.setdefault(int(row["account_id"]), []).append(row)
        for aid, msgs in by_account.items():
            account = accounts.get(aid)
            if account is None:
                failed += len(msgs)
                continue
            remote_msgs = [
                m for m in msgs
                if needs_remote_action and m["uid"] is not None and account["provider"] != "demo" and account["imap_host"]
            ]
            remote_ids = {int(m["id"]) for m in remote_msgs}
            for m in msgs:
                if int(m["id"]) in remote_ids:
                    continue
                changed, bad = self._apply_rule_result(account, rule, m, imap=None, imap_folder=None)
                if changed and not bad:
                    updated += 1
                if bad:
                    failed += 1
            if not remote_msgs:
                continue
            imap = None
            try:
                secret, token = self.auth_fn(account)
                imap = imap_client.connect(
                    account["imap_host"], int(account["imap_port"]), account["imap_security"],
                    account["username"] or account["email"], secret, auth_type=account["auth_type"], oauth_token=token,
                )
                by_folder: dict[str, list[Any]] = {}
                for m in remote_msgs:
                    by_folder.setdefault(m["folder"], []).append(m)
                for folder, folder_msgs in by_folder.items():
                    imap_client.select_folder(imap, folder)
                    for m in folder_msgs:
                        try:
                            changed, bad = self._apply_rule_result(
                                account, rule, m, imap=imap, imap_folder=folder
                            )
                            if changed and not bad:
                                updated += 1
                            if bad:
                                failed += 1
                        except Exception:  # noqa: BLE001
                            failed += 1
                            log.exception("apply rule %s to message %s failed", rule["id"], m["id"])
            except Exception as exc:  # noqa: BLE001
                failed += len(remote_msgs)
                log.warning("apply rule %s to account %s failed: %s", rule["id"], aid, exc)
            finally:
                if imap is not None:
                    try:
                        imap.logout()
                    except Exception:  # noqa: BLE001
                        pass
        out: dict[str, Any] = {"ok": True, "updated": updated, "remaining": remaining}
        if failed:
            out["failed"] = failed
        return out
