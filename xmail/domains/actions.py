"""业务域 Mixin：ActionsMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import os
import shutil
import sqlite3
import uuid

from .. import imap_client
from ..errors import ApiError
from ..imap_client import MailError, describe_error
from ..oauth import OAuthError
from ..store import _remove_raw, delete_message_rows, raw_abs
from ..worker import cancel_job, enqueue as enqueue_job
from ._shared import log
from typing import Any



class ActionsMixin:
    _ACTION_COLUMNS = "id, account_id, folder, folder_role, uid, raw_path"
    _ACTION_COLUMNS_M = "m.id, m.account_id, m.folder, m.folder_role, m.uid, m.raw_path"
    ACTIONS = (
        "read", "unread", "star", "unstar", "delete", "archive", "junk", "notjunk", "move",
        "add_label", "remove_label",
    )

    def _action_auth(self, account: Any) -> tuple[str, str]:
        if account["auth_type"] == "oauth2":
            return "", self.oauth.get_access_token(account)
        secret = self.crypto.decrypt(account["secret_enc"] or "")
        if not secret:
            raise MailError("邮箱凭据为空")
        return secret, ""

    def _eligible_accounts(self, action: str, target: str) -> list[int]:
        accounts = self.db.query("SELECT * FROM accounts ORDER BY id")
        if action in ("move", "junk"):
            move_key = f"folder:{target}" if action == "move" else "junk"
            return [int(a["id"]) for a in accounts if self.rules.account_can_move(a, move_key)]
        if action == "archive":
            return [int(a["id"]) for a in accounts]
        return [int(a["id"]) for a in accounts]

    def bulk_action(
        self, ids: Any, action: str, scope: Any = None, folder: Any = None, label_id: Any = None,
    ) -> dict[str, Any]:
        if action not in self.ACTIONS:
            raise ApiError("无效的操作")
        target_name = str(folder or "").strip()[:255]
        if action == "move" and not target_name:
            raise ApiError("请选择目标文件夹")
        label_row = None
        if action in ("add_label", "remove_label"):
            try:
                lid = int(label_id or 0)
            except (TypeError, ValueError):
                raise ApiError("请选择标签") from None
            if lid <= 0:
                raise ApiError("请选择标签")
            label_row = self._label_row(lid)
        remaining: int | None = None
        if scope is not None:
            if not isinstance(scope, dict):
                raise ApiError("无效的操作范围")
            scope_params = {
                k: scope.get(k)
                for k in ("view", "category", "account_id", "q", "folder", "filters", "match", "as_of_id", "view_id", "sort")
            }
            state = self._message_filter_full(scope_params)
            where = list(state["where"])
            where_args = list(state["args"])
            scope_view, scope_category = state["view"], state["category"]
            if scope_category:
                where.append("m.category=?")
                where_args.append(scope_category)
            elif self._promo_hidden(scope_view, scope_category):
                where.append("m.category<>'promo'")
            need = {
                "read": "m.seen=0",
                "unread": "m.seen=1",
                "star": "m.flagged=0",
                "unstar": "m.flagged=1",
                "archive": "m.folder_role NOT IN ('archive','all')",
                "junk": "m.folder_role<>'junk'",
                "notjunk": "m.folder_role<>'inbox'",
                "move": "m.folder<>?",
                "add_label": "m.id NOT IN (SELECT message_id FROM message_labels WHERE label_id=?)",
                "remove_label": "m.id IN (SELECT message_id FROM message_labels WHERE label_id=?)",
            }.get(action)
            if action in ("archive", "junk", "notjunk", "move"):
                eligible = self._eligible_accounts(action, target_name)
                if not eligible:
                    return {"ok": True, "updated": 0, "remaining": 0}
                where.append("m.account_id IN (" + ",".join("?" for _ in eligible) + ")")
                where_args.extend(eligible)
            if need:
                where.append(need)
                if action == "move":
                    where_args.append(target_name)
                elif action in ("add_label", "remove_label"):
                    where_args.append(int(label_row["id"]))
            excludes = scope.get("exclude_ids") or []
            clean_ex: list[int] = []
            seen_ex: set[int] = set()
            if isinstance(excludes, list):
                for v in excludes:
                    try:
                        nid = int(v)
                    except (TypeError, ValueError):
                        continue
                    if nid in seen_ex:
                        continue
                    seen_ex.add(nid)
                    clean_ex.append(nid)
                    if len(clean_ex) > 5000:
                        raise ApiError("排除的邮件过多，请分批操作")
            if clean_ex:
                where.append("m.id NOT IN (" + ",".join("?" for _ in clean_ex) + ")")
                where_args.extend(clean_ex)
            base_sql = " AND ".join(where)
            total_need = int(self.db.scalar(f"SELECT COUNT(*) FROM messages m WHERE {base_sql}", where_args, default=0))
            rows = self.db.query(
                f"SELECT {self._ACTION_COLUMNS_M} FROM messages m WHERE {base_sql} "
                "ORDER BY m.date_ts DESC, m.id DESC LIMIT 200",
                where_args,
            )
            remaining = max(0, total_need - len(rows))
            if not rows:
                return {"ok": True, "updated": 0, "remaining": 0}
        else:
            if not isinstance(ids, list) or not ids:
                raise ApiError("请选择邮件")
            clean_ids: list[int] = []
            seen_ids: set[int] = set()
            for v in ids:
                try:
                    nid = int(v)
                except (TypeError, ValueError):
                    continue
                if nid in seen_ids:
                    continue
                seen_ids.add(nid)
                clean_ids.append(nid)
                if len(clean_ids) > 5000:
                    raise ApiError("一次最多操作 5000 封邮件")
            if not clean_ids:
                raise ApiError("请选择邮件")
            rows = []
            for i in range(0, len(clean_ids), 200):
                chunk = clean_ids[i:i + 200]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(self.db.query(f"SELECT {self._ACTION_COLUMNS} FROM messages WHERE id IN ({placeholders})", chunk))
            if not rows:
                raise ApiError("邮件不存在", 404)
        if action in ("add_label", "remove_label"):
            updated, skipped = self._apply_label_action(rows, action, int(label_row["id"]))
        else:
            updated, skipped = self._apply_action_rows(rows, action, target_name)
        if updated:
            self.events.publish("change", {"scope": "messages", "action": action})
            if action in ("add_label", "remove_label"):
                self.events.publish("change", {"scope": "labels"})
        if scope is not None:
            result: dict[str, Any] = {"ok": True, "updated": updated, "remaining": remaining}
        else:
            result = {"ok": True, "updated": updated}
        if skipped:
            result["skipped"] = skipped
        return result

    def _apply_label_action(self, rows: list[Any], action: str, label_id: int) -> tuple[int, int]:
        now = self._now()
        ids = [(int(r["id"]),) for r in rows]
        if not ids:
            return 0, 0
        with self.db.tx():
            if action == "add_label":
                before = self.db.scalar("SELECT COUNT(*) FROM message_labels WHERE label_id=? AND message_id IN (" + ",".join("?" for _ in ids) + ")", [label_id, *[i[0] for i in ids]], default=0)
                self.db.executemany(
                    "INSERT OR IGNORE INTO message_labels(message_id, label_id, created_at) VALUES(?,?,?)",
                    [(row_id, label_id, now) for (row_id,) in ids],
                )
                return len(ids) - int(before or 0), 0
            cur = self.db.execute(
                "DELETE FROM message_labels WHERE label_id=? AND message_id IN (" + ",".join("?" for _ in ids) + ")",
                [label_id, *[i[0] for i in ids]],
            )
            return int(cur.rowcount or 0), 0

    def _detach_raw_path(self, m: Any) -> str:
        """把共享的原始邮件文件复制一份独立副本并指向它，避免删除本行时影响其他行。"""
        rel = str(m["raw_path"] or "")
        if not rel:
            return ""
        src = raw_abs(self.data_dir, rel)
        if not src.is_file():
            return ""
        rel_dir = rel.rsplit("/", 1)[0] if "/" in rel else "mail"
        name = f"local-{uuid.uuid4().hex}.eml"
        tmp = src.parent / f".{name}.{uuid.uuid4().hex}.tmp"
        dst = src.parent / name
        try:
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return ""
        new_rel = f"{rel_dir}/{name}"
        self.db.execute("UPDATE messages SET raw_path=? WHERE id=?", (new_rel, int(m["id"])))
        return new_rel

    def _resolve_move_uid_conflict(
        self, m: Any, dest: str, dest_role: str, validity: int, uid: int, now: int, *, clear_snooze: bool,
    ) -> Any:
        """移动 UPDATE 撞上 (account, folder, uid) 唯一索引时的收敛：返回被合并删除的行（无则 None）。"""
        other = self.db.query_one(
            "SELECT id, uidvalidity, snoozed_until FROM messages "
            "WHERE account_id=? AND folder=? AND uid=? AND id<>?",
            (int(m["account_id"]), dest, int(uid), int(m["id"])),
        )
        if other is None:
            raise sqlite3.IntegrityError(f"uid conflict row not found for {dest} uid={uid}")
        other_id = int(other["id"])
        if int(other["uidvalidity"] or 0) != validity:
            # 冲突行属于旧的 UIDVALIDITY 代次：它的 UID 已失效，清掉后让本行占用新 UID
            self.db.execute(
                "UPDATE messages SET uid=NULL, uidvalidity=0, updated_at=? WHERE id=?", (now, other_id),
            )
            self.db.execute(
                "UPDATE messages SET folder=?, folder_role=?, uid=?, uidvalidity=?, updated_at=? WHERE id=?",
                (dest, dest_role, int(uid), int(validity), now, int(m["id"])),
            )
            return None
        # 同一 UIDVALIDITY 下的同一条远程邮件：标签并入保留行、稍后提醒迁移后删除本行
        self.db.execute(
            "INSERT OR IGNORE INTO message_labels(message_id, label_id, created_at) "
            "SELECT ?, label_id, created_at FROM message_labels WHERE message_id=?",
            (other_id, int(m["id"])),
        )
        if not clear_snooze:
            m_row = self.db.query_one("SELECT snoozed_until FROM messages WHERE id=?", (int(m["id"]),))
            m_until = int(m_row["snoozed_until"]) if m_row is not None and m_row["snoozed_until"] is not None else 0
            other_until = int(other["snoozed_until"]) if other["snoozed_until"] is not None else 0
            if m_until > other_until:
                self.db.execute(
                    "UPDATE messages SET snoozed_until=?, updated_at=? WHERE id=?", (m_until, now, other_id),
                )
                enqueue_job(
                    self.db, "snooze", {"message_id": other_id, "until": m_until},
                    run_at=m_until, dedupe_key=f"snooze:{other_id}", now=now, conn=self.db.conn(),
                )
        cancel_job(self.db, self._snooze_dedupe_key(int(m["id"])))
        self.db.execute("DELETE FROM messages WHERE id=?", (int(m["id"]),))
        return m

    def _move_local_row(self, m: Any, dest: str, dest_role: str, located: tuple[int, int] | None = None) -> Any:
        """移动本地行；返回因唯一索引冲突被合并删除的行（调用方在事务提交后清理其 raw 文件）。"""
        now = self.db.now()
        clear_snooze = dest_role != "inbox"
        snooze_sql = ", snoozed_until=NULL" if clear_snooze else ""
        removed = None
        if located is not None:
            validity, uid = located
            try:
                self.db.execute(
                    f"UPDATE messages SET folder=?, folder_role=?, uid=?, uidvalidity=?, updated_at=?{snooze_sql} WHERE id=?",
                    (dest, dest_role, int(uid), int(validity), now, m["id"]),
                )
            except sqlite3.IntegrityError:
                removed = self._resolve_move_uid_conflict(
                    m, dest, dest_role, int(validity), int(uid), now, clear_snooze=clear_snooze,
                )
        elif (m["folder"] or "").lower() == dest.lower():
            self.db.execute(
                f"UPDATE messages SET folder_role=?, updated_at=?{snooze_sql} WHERE id=?",
                (dest_role, now, m["id"]),
            )
        else:
            self._detach_raw_path(m)
            self.db.execute(
                f"UPDATE messages SET folder=?, folder_role=?, uid=NULL, uidvalidity=0, updated_at=?{snooze_sql} WHERE id=?",
                (dest, dest_role, now, m["id"]),
            )
        if clear_snooze:
            cancel_job(self.db, self._snooze_dedupe_key(int(m["id"])))
        return removed

    def _move_local_rows(
        self, msgs: list[Any], dest_name: str, dest_role: str,
        located_map: dict[int, tuple[int, int]] | None = None,
    ) -> None:
        located_map = located_map or {}
        removed_rows: list[Any] = []
        with self.db.tx():
            for m in msgs:
                located = located_map.get(int(m["uid"])) if m["uid"] is not None else None
                removed = self._move_local_row(m, dest_name, dest_role, located)
                if removed is not None:
                    removed_rows.append(removed)
        for row in removed_rows:
            _remove_raw(self.data_dir, row["raw_path"] or "", self.db)

    def _apply_action_rows(self, rows: list[Any], action: str, target_name: str = "") -> tuple[int, int]:
        accounts = {int(r["id"]): r for r in self.db.query("SELECT * FROM accounts")}
        updated = 0
        skipped = 0
        # 按账户 + 文件夹 + 是否远程分组
        groups: dict[tuple[int, str, bool], list[Any]] = {}
        for row in rows:
            acc = accounts.get(int(row["account_id"]))
            if acc is None:
                skipped += 1
                continue
            remote = bool(row["uid"] is not None and acc["provider"] != "demo" and acc["imap_host"])
            groups.setdefault((int(acc["id"]), row["folder"], remote), []).append(row)
        flag_ops = {
            "read": ("\\Seen", True, "seen=1"),
            "unread": ("\\Seen", False, "seen=0"),
            "star": ("\\Flagged", True, "flagged=1"),
            "unstar": ("\\Flagged", False, "flagged=0"),
        }
        for (account_id, folder, remote), msgs in groups.items():
            acc = accounts[account_id]
            if action in flag_ops:
                flag, add, set_sql = flag_ops[action]
                if not remote:
                    now = self.db.now()
                    with self.db.tx() as conn:
                        conn.executemany(
                            f"UPDATE messages SET {set_sql}, updated_at=? WHERE id=?",
                            [(now, m["id"]) for m in msgs],
                        )
                    updated += len(msgs)
                    continue
                imap = None
                try:
                    imap = self._open_action_imap(acc)
                    imap_client.select_folder(imap, folder)
                    imap_client.store_flag_many(imap, [int(m["uid"]) for m in msgs], flag, add)
                    now = self.db.now()
                    with self.db.tx() as conn:
                        conn.executemany(
                            f"UPDATE messages SET {set_sql}, updated_at=? WHERE id=?",
                            [(now, m["id"]) for m in msgs],
                        )
                    updated += len(msgs)
                except (MailError, OAuthError, ValueError) as exc:
                    raise ApiError(str(exc), 502) from exc
                finally:
                    self._close_imap(imap)
                continue
            if action == "delete":
                permanent = [m for m in msgs if (m["folder_role"] or "") == "trash"]
                normal = [m for m in msgs if (m["folder_role"] or "") != "trash"]
                if permanent:
                    if remote:
                        imap = None
                        try:
                            imap = self._open_action_imap(acc)
                            imap_client.select_folder(imap, folder)
                            imap_client.delete_permanently_selected(imap, [int(m["uid"]) for m in permanent])
                        except (MailError, OAuthError, ValueError) as exc:
                            raise ApiError(str(exc), 502) from exc
                        except Exception as exc:  # noqa: BLE001
                            log.exception("permanent delete failed")
                            raise ApiError(describe_error(exc, "永久删除"), 502) from exc
                        finally:
                            self._close_imap(imap)
                    delete_message_rows(self.db, self.data_dir, permanent)
                    updated += len(permanent)
                if normal:
                    trash = self._trash_target(acc)
                    if trash is None and not remote:
                        trash = ("Trash", "trash")
                    if trash is None:
                        skipped += len(normal)
                        continue
                    trash_name, trash_role = trash
                    if remote:
                        imap = None
                        try:
                            imap = self._open_action_imap(acc)
                            imap_client.select_folder(imap, folder)
                            move_msgs = [
                                m for m in normal if (m["folder"] or "").lower() != trash_name.lower()
                            ]
                            moved: set[int] = set()
                            located_map = imap_client.move_many_selected(
                                imap, [int(m["uid"]) for m in move_msgs], trash_name, moved_uids=moved,
                            ) if move_msgs else {}
                            move_ids = {int(m["id"]) for m in move_msgs}
                            ok_msgs: list[Any] = []
                            failed_msgs: list[Any] = []
                            for m in normal:
                                if int(m["id"]) not in move_ids:
                                    ok_msgs.append(m)
                                    continue
                                uid = int(m["uid"])
                                if uid in located_map or uid in moved:
                                    ok_msgs.append(m)
                                else:
                                    failed_msgs.append(m)
                            self._move_local_rows(ok_msgs, trash_name, trash_role, located_map)
                            if any(
                                m["uid"] is not None and int(m["uid"]) in moved and int(m["uid"]) not in located_map
                                for m in ok_msgs
                            ):
                                try:
                                    self.sync.run_folder_sync_now(
                                        imap, account_id, trash_name, self.config.initial_sync, None,
                                        role=trash_role, scope="background", claim_null_uid=True,
                                    )
                                except Exception:  # noqa: BLE001
                                    log.warning("inline claim sync failed for %s", trash_name, exc_info=True)
                            updated += len(ok_msgs)
                            skipped += len(failed_msgs)
                        except (MailError, OAuthError, ValueError) as exc:
                            raise ApiError(str(exc), 502) from exc
                        except Exception as exc:  # noqa: BLE001
                            log.exception("delete action failed")
                            raise ApiError(describe_error(exc, "删除"), 502) from exc
                        finally:
                            self._close_imap(imap)
                    else:
                        self._move_local_rows(normal, trash_name, trash_role)
                        updated += len(normal)
                continue
            # 归档 / 垃圾邮件 / 非垃圾邮件 / 移动到指定文件夹
            if action == "notjunk":
                dest: tuple[str, str] | None = ("INBOX", "inbox")
            elif action == "move":
                role_row = self.db.query_one(
                    "SELECT role FROM account_folders WHERE account_id=? AND name=?", (account_id, target_name)
                )
                dest = (target_name, str(role_row["role"]) if role_row else "custom") if role_row else None
                if remote and dest is None:
                    # 服务器上存在但尚未入册的文件夹：允许尝试移动
                    dest = (target_name, "custom")
            else:
                dest = None
            imap = None
            if remote:
                try:
                    imap = self._open_action_imap(acc)
                    imap_client.select_folder(imap, folder)
                    if dest is None:
                        dest = self.rules.resolve_move_target(acc, action, imap=imap)
                    if dest is None:
                        skipped += len(msgs)
                        continue
                    dest_name, dest_role = dest
                    move_msgs = [m for m in msgs if (m["folder"] or "").lower() != dest_name.lower()]
                    moved: set[int] = set()
                    located_map = imap_client.move_many_selected(
                        imap, [int(m["uid"]) for m in move_msgs], dest_name, moved_uids=moved,
                    ) if move_msgs else {}
                    move_ids = {int(m["id"]) for m in move_msgs}
                    ok_msgs: list[Any] = []
                    failed_msgs: list[Any] = []
                    for m in msgs:
                        if int(m["id"]) not in move_ids:
                            ok_msgs.append(m)
                            continue
                        uid = int(m["uid"])
                        if uid in located_map or uid in moved:
                            ok_msgs.append(m)
                        else:
                            failed_msgs.append(m)
                    self._move_local_rows(ok_msgs, dest_name, dest_role, located_map)
                    if any(
                        m["uid"] is not None and int(m["uid"]) in moved and int(m["uid"]) not in located_map
                        for m in ok_msgs
                    ):
                        try:
                            self.sync.run_folder_sync_now(
                                imap, account_id, dest_name, self.config.initial_sync, None,
                                role=dest_role, scope="background", claim_null_uid=True,
                            )
                        except Exception:  # noqa: BLE001
                            log.warning("inline claim sync failed for %s", dest_name, exc_info=True)
                    updated += len(ok_msgs)
                    skipped += len(failed_msgs)
                except (MailError, OAuthError, ValueError) as exc:
                    raise ApiError(str(exc), 502) from exc
                except Exception as exc:  # noqa: BLE001
                    log.exception("move action failed")
                    raise ApiError(describe_error(exc, "移动"), 502) from exc
                finally:
                    self._close_imap(imap)
                continue
            if dest is None:
                dest = self.rules.resolve_move_target(acc, action, imap=None)
            if dest is None:
                skipped += len(msgs)
                continue
            dest_name, dest_role = dest
            self._move_local_rows(msgs, dest_name, dest_role)
            updated += len(msgs)
        return updated, skipped

    def _open_action_imap(self, acc: Any) -> Any:
        secret, token = self._action_auth(acc)
        return imap_client.connect(
            acc["imap_host"], int(acc["imap_port"]), acc["imap_security"],
            acc["username"] or acc["email"], secret, auth_type=acc["auth_type"], oauth_token=token,
        )

    @staticmethod
    def _close_imap(imap: Any) -> None:
        if imap is not None:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001
                pass

    def _trash_target(self, acc: Any) -> tuple[str, str] | None:
        return self.rules.resolve_move_target(acc, "trash", imap=None)

    def _delete_local_message(self, m: Any) -> None:
        cancel_job(self.db, self._snooze_dedupe_key(int(m["id"])))
        self.db.execute("DELETE FROM messages WHERE id=?", (m["id"],))
        _remove_raw(self.data_dir, m["raw_path"] or "", self.db)
