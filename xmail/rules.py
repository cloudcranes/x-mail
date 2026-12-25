"""过滤规则：校验、匹配与动作执行（新邮件入库时自动应用 + 手动应用到现有邮件）。"""
from __future__ import annotations

import logging
import time
from typing import Any

from . import imap_client
from .classifier import CATEGORIES, CATEGORY_LABELS
from .db import Database
from .imap_client import MailError

log = logging.getLogger("xmail.rules")

MOVE_SPECIAL = {"archive": "归档", "junk": "垃圾邮件", "trash": "废纸篓"}
MAX_TEXT = 200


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


def validate_rule(data: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("请求内容格式错误")
    base = dict(existing or {})

    def pick(key: str, default: Any = "") -> Any:
        return data[key] if key in data else base.get(key, default)

    def text(key: str, limit: int = MAX_TEXT) -> str:
        raw = pick(key, "")
        if raw is None:
            return ""
        return str(raw).strip()[:limit]

    def bool01(value: Any, default: int = 1) -> int:
        if value is None:
            return default
        if isinstance(value, str):
            return 1 if value.strip().lower() in ("1", "true", "yes", "on") else 0
        return 1 if value else 0

    name = text("name", 80)
    try:
        account_id = int(pick("account_id", 0) or 0)
    except (TypeError, ValueError):
        raise ValueError("账户参数无效") from None
    if account_id < 0:
        raise ValueError("账户参数无效")
    match_category = text("match_category")
    if match_category and match_category not in CATEGORIES:
        raise ValueError("无效的匹配分类")
    action_category = text("action_category")
    if action_category and action_category not in CATEGORIES:
        raise ValueError("无效的动作分类")
    move = validate_move(pick("action_move", ""))
    out = {
        "name": name,
        "enabled": bool01(pick("enabled", 1), 1),
        "account_id": account_id,
        "match_from": text("match_from"),
        "match_subject": text("match_subject"),
        "match_to": text("match_to"),
        "match_has_attachment": _flag3(pick("match_has_attachment", 0), "附件条件"),
        "match_category": match_category,
        "action_category": action_category,
        "action_star": _flag3(pick("action_star", 0), "星标动作"),
        "action_seen": _flag3(pick("action_seen", 0), "已读动作"),
        "action_move": move,
    }
    conditions = [out["match_from"], out["match_subject"], out["match_to"], out["match_category"]]
    if out["match_has_attachment"] == 0 and not any(conditions):
        raise ValueError("至少设置一个匹配条件")
    if not (out["action_category"] or out["action_star"] or out["action_seen"] or out["action_move"]):
        raise ValueError("至少设置一个执行动作")
    return out


def rule_summary(rule: Any) -> str:
    conds: list[str] = []
    if rule["match_from"]:
        conds.append(f"发件人含「{rule['match_from']}」")
    if rule["match_subject"]:
        conds.append(f"主题含「{rule['match_subject']}」")
    if rule["match_to"]:
        conds.append(f"收件人含「{rule['match_to']}」")
    if rule["match_has_attachment"] == 1:
        conds.append("含附件")
    elif rule["match_has_attachment"] == 2:
        conds.append("无附件")
    if rule["match_category"]:
        conds.append(f"分类为{CATEGORY_LABELS.get(rule['match_category'], rule['match_category'])}")
    acts: list[str] = []
    if rule["action_category"]:
        acts.append(f"分类为{CATEGORY_LABELS.get(rule['action_category'], rule['action_category'])}")
    if rule["action_star"] == 1:
        acts.append("加星标")
    elif rule["action_star"] == 2:
        acts.append("取消星标")
    if rule["action_seen"] == 1:
        acts.append("标为已读")
    elif rule["action_seen"] == 2:
        acts.append("标为未读")
    move = rule["action_move"]
    if move in MOVE_SPECIAL:
        acts.append(f"移至{MOVE_SPECIAL[move]}")
    elif move.startswith("folder:"):
        acts.append(f"移至「{move[len('folder:'):]}」")
    if not conds or not acts:
        return ""
    return "，".join(conds) + " → " + "，".join(acts)


def rule_public(row: Any) -> dict[str, Any]:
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
        "created_at": int(row["created_at"]),
        "updated_at": int(row["updated_at"]),
    }
    out["summary"] = rule_summary(out)
    return out


class RuleEngine:
    def __init__(self, db: Database, auth_fn: Any = None):
        self.db = db
        self.auth_fn = auth_fn

    # ---------- CRUD ----------
    def list_rules(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM rules ORDER BY id")
        return [rule_public(r) for r in rows]

    def get_row(self, rule_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM rules WHERE id=?", (int(rule_id),))
        if row is None:
            raise RuleNotFound("规则不存在")
        return row

    def _check_account(self, account_id: int) -> None:
        if account_id > 0 and self.db.query_one("SELECT id FROM accounts WHERE id=?", (account_id,)) is None:
            raise ValueError("账户不存在")

    def create_rule(self, data: dict[str, Any]) -> dict[str, Any]:
        vals = validate_rule(data)
        self._check_account(vals["account_id"])
        now = self.db.now()
        cols = list(vals.keys())
        cur = self.db.execute(
            f"INSERT INTO rules({', '.join(cols)}, created_at, updated_at) VALUES({', '.join('?' for _ in cols)}, ?, ?)",
            [*vals.values(), now, now],
        )
        return rule_public(self.get_row(int(cur.lastrowid)))

    def update_rule(self, rule_id: int, data: dict[str, Any]) -> dict[str, Any]:
        row = self.get_row(rule_id)
        vals = validate_rule(data, dict(row))
        self._check_account(vals["account_id"])
        cols = list(vals.keys())
        self.db.execute(
            f"UPDATE rules SET {', '.join(f'{k}=?' for k in cols)}, updated_at=? WHERE id=?",
            [*vals.values(), self.db.now(), int(rule_id)],
        )
        return rule_public(self.get_row(rule_id))

    def delete_rule(self, rule_id: int) -> None:
        self.get_row(rule_id)
        self.db.execute("DELETE FROM rules WHERE id=?", (int(rule_id),))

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
        if rule["match_from"]:
            needle = rule["match_from"].casefold()
            if needle not in (row["sender_name"] or "").casefold() and needle not in (row["sender_email"] or "").casefold():
                return False
        if rule["match_subject"]:
            if rule["match_subject"].casefold() not in (row["subject"] or "").casefold():
                return False
        if rule["match_to"]:
            needle = rule["match_to"].casefold()
            if needle not in (row["recipients_to"] or "").casefold() and needle not in (row["recipients_cc"] or "").casefold():
                return False
        has_att = int(rule["match_has_attachment"] or 0)
        if has_att == 1 and not row["has_attachments"]:
            return False
        if has_att == 2 and row["has_attachments"]:
            return False
        if rule["match_category"] and row["category"] != rule["match_category"]:
            return False
        return True

    def first_match(self, account_id: int, row: Any) -> Any:
        rows = self.db.query(
            "SELECT * FROM rules WHERE enabled=1 AND (account_id=0 OR account_id=?) ORDER BY id", (int(account_id),)
        )
        for rule in rows:
            if self._matches(rule, row):
                return rule
        return None

    # ---------- 应用 ----------
    def apply_on_ingest(self, imap: Any, account: Any, message_id: int, folder: str) -> bool:
        """同步入库后的新邮件：应用第一条命中的启用规则。"""
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (int(message_id),))
        if row is None or row["folder_role"] != "inbox":
            return False
        rule = self.first_match(int(account["id"]), row)
        if rule is None:
            return False
        self._apply_rule(account, rule, row, imap=imap, imap_folder=folder)
        return True

    def _apply_rule(self, account: Any, rule: Any, row: Any, *, imap: Any = None, imap_folder: str | None = None) -> bool:
        account_id = int(account["id"])
        remote = bool(row["uid"] is not None and account["provider"] != "demo" and account["imap_host"])
        folder = row["folder"]
        if remote and (imap is None or imap_folder != folder):
            raise MailError("内部错误：IMAP 未选中文件夹")
        changed = False
        now = self.db.now()
        try:
            if rule["action_seen"] in (1, 2):
                seen = 1 if rule["action_seen"] == 1 else 0
                if int(row["seen"]) != seen:
                    if remote:
                        imap_client.store_flag_many(imap, [int(row["uid"])], "\\Seen", bool(seen))
                    self.db.execute("UPDATE messages SET seen=?, updated_at=? WHERE id=?", (seen, now, row["id"]))
                    changed = True
            if rule["action_star"] in (1, 2):
                flag = 1 if rule["action_star"] == 1 else 0
                if int(row["flagged"]) != flag:
                    if remote:
                        imap_client.store_flag_many(imap, [int(row["uid"])], "\\Flagged", bool(flag))
                    self.db.execute("UPDATE messages SET flagged=?, updated_at=? WHERE id=?", (flag, now, row["id"]))
                    changed = True
            if rule["action_category"] and row["category"] != rule["action_category"]:
                self.db.execute(
                    "UPDATE messages SET category=?, updated_at=? WHERE id=?",
                    (rule["action_category"], now, row["id"]),
                )
                changed = True
            if rule["action_move"]:
                target = self.resolve_move_target(account, rule["action_move"], imap=imap if remote else None)
                if target is not None:
                    dest, dest_role = target
                    if not (row["folder_role"] == dest_role and folder == dest):
                        located = imap_client.move_selected(imap, int(row["uid"]), dest) if remote else None
                        if located is not None:
                            validity, uid = located
                            self.db.execute(
                                "UPDATE messages SET folder=?, folder_role=?, uid=?, uidvalidity=?, updated_at=? WHERE id=?",
                                (dest, dest_role, int(uid), int(validity), now, row["id"]),
                            )
                        else:
                            self.db.execute(
                                "UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=? WHERE id=?",
                                (dest, dest_role, now, row["id"]),
                            )
                        changed = True
        except MailError:
            log.warning("rule %s action failed for message %s", rule["id"], row["id"], exc_info=True)
            return changed
        return changed

    def _need_clause(self, rule: Any, *, include_move: bool = True) -> tuple[list[str], list[Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if rule["action_category"]:
            clauses.append("m.category<>?")
            args.append(rule["action_category"])
        if rule["action_star"] == 1:
            clauses.append("m.flagged=0")
        elif rule["action_star"] == 2:
            clauses.append("m.flagged=1")
        if rule["action_seen"] == 1:
            clauses.append("m.seen=0")
        elif rule["action_seen"] == 2:
            clauses.append("m.seen=1")
        if include_move:
            move = rule["action_move"] or ""
            if move == "archive":
                clauses.append("m.folder_role NOT IN ('archive','all')")
            elif move == "junk":
                clauses.append("m.folder_role<>'junk'")
            elif move == "trash":
                clauses.append("m.folder_role<>'trash'")
            elif move.startswith("folder:"):
                clauses.append("m.folder<>?")
                args.append(move[len("folder:"):])
        return clauses, args

    def apply_to_existing(self, rule_id: int, limit: int = 200) -> dict[str, Any]:
        """把一条规则应用到收件箱里尚未满足动作的现有邮件（每批最多 limit 封）。"""
        rule = self.get_row(rule_id)
        accounts = {int(a["id"]): a for a in self.db.query("SELECT * FROM accounts")}
        if rule["account_id"]:
            eligible = [aid for aid in accounts if aid == int(rule["account_id"])]
        else:
            eligible = list(accounts)
        if not eligible:
            return {"ok": True, "updated": 0, "remaining": 0}
        where = ["m.folder_role='inbox'"]
        args: list[Any] = []
        if rule["match_from"]:
            p = _like(rule["match_from"])
            where.append("(m.sender_name LIKE ? ESCAPE '\\' OR m.sender_email LIKE ? ESCAPE '\\')")
            args.extend([p, p])
        if rule["match_subject"]:
            where.append("m.subject LIKE ? ESCAPE '\\'")
            args.append(_like(rule["match_subject"]))
        if rule["match_to"]:
            p = _like(rule["match_to"])
            where.append("(m.recipients_to LIKE ? ESCAPE '\\' OR m.recipients_cc LIKE ? ESCAPE '\\')")
            args.extend([p, p])
        if rule["match_has_attachment"] == 1:
            where.append("m.has_attachments=1")
        elif rule["match_has_attachment"] == 2:
            where.append("m.has_attachments=0")
        if rule["match_category"]:
            where.append("m.category=?")
            args.append(rule["match_category"])
        move_action = rule["action_move"] or ""
        if move_action:
            # 目标文件夹缺失的账户只跳过移动，星标/已读/分类等动作仍照常应用
            movable = [aid for aid in eligible if self.account_can_move(accounts[aid], move_action)]
            movable_set = set(movable)
            fixed = [aid for aid in eligible if aid not in movable_set]
            need_all, need_all_args = self._need_clause(rule)
            need_fixed, need_fixed_args = self._need_clause(rule, include_move=False)
            parts: list[str] = []
            part_args: list[Any] = []
            if movable and need_all:
                marks = ",".join("?" for _ in movable)
                parts.append("(m.account_id IN (" + marks + ") AND (" + " OR ".join(need_all) + "))")
                part_args.extend(movable)
                part_args.extend(need_all_args)
            if fixed and need_fixed:
                marks = ",".join("?" for _ in fixed)
                parts.append("(m.account_id IN (" + marks + ") AND (" + " OR ".join(need_fixed) + "))")
                part_args.extend(fixed)
                part_args.extend(need_fixed_args)
            if not parts:
                return {"ok": True, "updated": 0, "remaining": 0}
            where.append("(" + " OR ".join(parts) + ")")
            args.extend(part_args)
        else:
            marks = ",".join("?" for _ in eligible)
            where.append(f"m.account_id IN ({marks})")
            args.extend(eligible)
            need, need_args = self._need_clause(rule)
            if need:
                where.append("(" + " OR ".join(need) + ")")
                args.extend(need_args)
        base_sql = " AND ".join(where)
        total_need = int(self.db.scalar(f"SELECT COUNT(*) FROM messages m WHERE {base_sql}", args, default=0))
        rows = self.db.query(
            f"SELECT m.* FROM messages m WHERE {base_sql} ORDER BY m.date_ts DESC, m.id DESC LIMIT ?",
            [*args, max(1, min(500, int(limit)))],
        )
        remaining = max(0, total_need - len(rows))
        updated = 0
        by_account: dict[int, list[Any]] = {}
        for row in rows:
            by_account.setdefault(int(row["account_id"]), []).append(row)
        for aid, msgs in by_account.items():
            account = accounts.get(aid)
            if account is None:
                continue
            remote_msgs = [
                m for m in msgs if m["uid"] is not None and account["provider"] != "demo" and account["imap_host"]
            ]
            remote_ids = {m["id"] for m in remote_msgs}
            for m in msgs:
                if m["id"] not in remote_ids and self._apply_rule(account, rule, m):
                    updated += 1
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
                            if self._apply_rule(account, rule, m, imap=imap, imap_folder=folder):
                                updated += 1
                        except Exception:  # noqa: BLE001
                            log.exception("apply rule %s to message %s failed", rule["id"], m["id"])
            except Exception as exc:  # noqa: BLE001
                log.warning("apply rule %s to account %s failed: %s", rule["id"], aid, exc)
            finally:
                if imap is not None:
                    try:
                        imap.logout()
                    except Exception:  # noqa: BLE001
                        pass
        return {"ok": True, "updated": updated, "remaining": remaining}
