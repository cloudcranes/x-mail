"""后台同步引擎：IMAP 增量拉取、标记同步。"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from . import imap_client
from .config import Config
from .crypto import Crypto
from .db import Database
from .imap_client import MailError, describe_error
from .oauth import OAuthError, OAuthManager
from .store import delete_folder_messages, delete_message_rows, ingest_message

log = logging.getLogger("xmail.sync")


class SyncManager:
    def __init__(self, db: Database, crypto: Crypto, oauth: OAuthManager, data_dir: Any, config: Config):
        self.db = db
        self.crypto = crypto
        self.oauth = oauth
        self.data_dir = data_dir
        self.config = config
        self.rules: Any = None
        self.events: Any = None
        self._lock = threading.Lock()
        self._syncing: set[int] = set()
        self._pending: set[int] = set()
        self._errors: dict[int, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._idle_thread: threading.Thread | None = None
        self._idle_lock = threading.Lock()
        self._idle_stops: dict[int, threading.Event] = {}
        self._idle_threads: dict[int, threading.Thread] = {}
        self._idle_skip: set[int] = set()

    # ---------- 后台调度 ----------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="xmail-sync", daemon=True)
        self._thread.start()
        if self.config.idle_enabled and not (self._idle_thread and self._idle_thread.is_alive()):
            self._idle_thread = threading.Thread(target=self._idle_loop, name="xmail-idle-supervisor", daemon=True)
            self._idle_thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._idle_lock:
            for ev in self._idle_stops.values():
                ev.set()

    def _loop(self) -> None:
        if self._stop.wait(1.5):
            return
        if self.config.sync_on_start:
            try:
                self.sync_all()
            except Exception:  # noqa: BLE001
                log.exception("initial sync failed")
        while not self._stop.wait(self.config.sync_interval):
            try:
                self.sync_all()
            except Exception:  # noqa: BLE001
                log.exception("scheduled sync failed")

    def sync_all(self) -> None:
        rows = self.db.query("SELECT id FROM accounts WHERE enabled=1 AND provider<>'demo' ORDER BY id")
        for row in rows:
            if self._stop.is_set():
                break
            try:
                self.sync_account(int(row["id"]))
            except Exception:  # noqa: BLE001
                log.exception("sync account %s failed", row["id"])

    def request_sync(self, account_id: int | None = None) -> list[int]:
        if account_id is not None:
            row = self.db.query_one("SELECT id, provider, enabled FROM accounts WHERE id=?", (account_id,))
            if not row:
                raise MailError("账户不存在")
            if row["provider"] == "demo":
                return []
            targets = [int(row["id"])]
        else:
            rows = self.db.query("SELECT id FROM accounts WHERE enabled=1 AND provider<>'demo' ORDER BY id")
            targets = [int(r["id"]) for r in rows]
        started: list[int] = []
        for aid in targets:
            with self._lock:
                if aid in self._syncing:
                    # 当前同步结束后自动再同步一次，避免推送触发恰好撞上进行中的同步而丢失
                    self._pending.add(aid)
                    continue
            t = threading.Thread(target=self._request_sync_worker, args=(aid,), name=f"xmail-sync-{aid}", daemon=True)
            t.start()
            started.append(aid)
        return started

    def _request_sync_worker(self, account_id: int) -> None:
        res = self.sync_account(account_id)
        if res.get("skipped") and res.get("reason") == "正在同步":
            with self._lock:
                self._pending.add(int(account_id))

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"syncing": sorted(self._syncing), "errors": {str(k): v for k, v in self._errors.items()}}

    def is_syncing(self, account_id: int) -> bool:
        with self._lock:
            return int(account_id) in self._syncing

    # ---------- IMAP IDLE 推送 ----------
    def _idle_loop(self) -> None:
        """守护线程：为每个启用的账户维持一个 IDLE 监听连接，新邮件到达时立即触发同步。"""
        while not self._stop.is_set():
            try:
                rows = self.db.query("SELECT id FROM accounts WHERE enabled=1 AND provider<>'demo' ORDER BY id")
                with self._idle_lock:
                    wanted = {int(r["id"]) for r in rows} - self._idle_skip
                    alive = {aid for aid, t in self._idle_threads.items() if t.is_alive()}
                    for aid in list(self._idle_threads):
                        if aid not in alive:
                            self._idle_threads.pop(aid, None)
                            self._idle_stops.pop(aid, None)
                    for aid in wanted - alive:
                        ev = threading.Event()
                        t = threading.Thread(target=self._idle_account, args=(aid, ev), name=f"xmail-idle-{aid}", daemon=True)
                        self._idle_stops[aid] = ev
                        self._idle_threads[aid] = t
                        t.start()
                    for aid in alive - wanted:
                        ev = self._idle_stops.get(aid)
                        if ev:
                            ev.set()
            except Exception:  # noqa: BLE001
                log.exception("idle supervisor failed")
            self._stop.wait(10)

    def _idle_account(self, account_id: int, stop_ev: threading.Event) -> None:
        backoff = 5
        while not self._stop.is_set() and not stop_ev.is_set():
            imap = None
            pushed = False
            try:
                account = self.db.query_one("SELECT * FROM accounts WHERE id=?", (account_id,))
                if account is None or not account["enabled"] or account["provider"] == "demo":
                    return
                imap = self._connect(account)
                if "IDLE" not in (getattr(imap, "capabilities", ()) or ()):
                    log.info("account %s IMAP server does not support IDLE; using polling only", account_id)
                    with self._idle_lock:
                        self._idle_skip.add(account_id)
                    return
                imap_client.select_folder(imap, "INBOX", readonly=True)
                pushed = imap_client.idle_wait(imap, stop_ev)
                backoff = 5
            except Exception as exc:  # noqa: BLE001
                if self._stop.is_set() or stop_ev.is_set():
                    break
                log.warning("idle watcher account %s: %s", account_id, exc)
                if stop_ev.wait(backoff):
                    break
                backoff = min(backoff * 2, 60)
                continue
            finally:
                if imap is not None:
                    try:
                        imap.logout()
                    except Exception:  # noqa: BLE001
                        pass
            if pushed and not self._stop.is_set() and not stop_ev.is_set():
                try:
                    self.request_sync(account_id)
                except Exception:  # noqa: BLE001
                    log.warning("idle trigger sync failed for account %s", account_id, exc_info=True)

    # ---------- 同步单个账户 ----------
    def _auth_for(self, account: Any, force_refresh: bool = False) -> tuple[str, str]:
        if account["auth_type"] == "oauth2":
            token = self.oauth.get_access_token(account, force=force_refresh)
            return "", token
        secret = self.crypto.decrypt(account["secret_enc"] or "")
        if not secret:
            raise MailError("邮箱凭据为空，请重新填写授权码/密码")
        return secret, ""

    def _connect(self, account: Any) -> Any:
        username = account["username"] or account["email"]
        secret, token = self._auth_for(account)
        try:
            return imap_client.connect(
                account["imap_host"], int(account["imap_port"]), account["imap_security"],
                username, secret, auth_type=account["auth_type"], oauth_token=token,
            )
        except MailError as exc:
            if account["auth_type"] == "oauth2" and ("登录" in str(exc) or "auth" in str(exc).lower()):
                self.oauth.invalidate(int(account["id"]))
                secret, token = self._auth_for(account, force_refresh=True)
                return imap_client.connect(
                    account["imap_host"], int(account["imap_port"]), account["imap_security"],
                    username, secret, auth_type=account["auth_type"], oauth_token=token,
                )
            raise

    def _publish(self, kind: str, **data: Any) -> None:
        events = self.events
        if events is not None:
            try:
                events.publish(kind, data)
            except Exception:  # noqa: BLE001
                pass

    def sync_account(self, account_id: int, force: bool = False) -> dict[str, Any]:
        account_id = int(account_id)
        with self._lock:
            if account_id in self._syncing:
                return {"ok": False, "skipped": True, "reason": "正在同步"}
            self._syncing.add(account_id)
        imap = None
        fetched_total = 0
        try:
            account = self.db.query_one("SELECT * FROM accounts WHERE id=?", (account_id,))
            if account is None:
                return {"ok": False, "error": "账户不存在"}
            if account["provider"] == "demo":
                return {"ok": True, "skipped": True, "demo": True}
            if not account["enabled"] and not force:
                return {"ok": True, "skipped": True, "reason": "账户已暂停"}
            try:
                imap = self._connect(account)
                folders = imap_client.list_folders(imap)
                classed = imap_client.classify_folders(folders)
                special = imap_client.pick_special_folders(folders)
                self.db.execute(
                    "UPDATE accounts SET sent_folder=?, trash_folder=?, imap_delimiter=? WHERE id=?",
                    (special["sent"], special["trash"], special["delimiter"], account_id),
                )
                self._save_folders(account_id, classed, special["delimiter"] or account["imap_delimiter"] or "")
                fetched_total += self._sync_folder(
                    imap, account_id, "INBOX", self.config.initial_sync, None, role="inbox",
                )
                rank = {"sent": 1, "archive": 2, "junk": 4, "trash": 5, "custom": 6}
                rest = [f for f in classed if f["synced"] and f["name"] != "INBOX"]
                rest.sort(key=lambda f: (rank.get(f["role"], 9), f["name"]))
                custom_count = 0
                for f in rest:
                    if f["role"] == "custom":
                        custom_count += 1
                        if custom_count > 30:
                            continue
                    try:
                        fetched_total += self._sync_folder(
                            imap, account_id, f["name"], self.config.initial_sync,
                            "sent" if f["role"] == "sent" else None, role=f["role"],
                        )
                    except MailError as exc:
                        log.warning("sync folder %s of account %s failed: %s", f["name"], account_id, exc)
                    except Exception:  # noqa: BLE001
                        log.exception("sync folder %s of account %s failed", f["name"], account_id)
                now = self.db.now()
                self.db.execute(
                    "UPDATE accounts SET last_sync_at=?, last_error=NULL WHERE id=?",
                    (now, account_id),
                )
                with self._lock:
                    self._errors.pop(account_id, None)
                self._publish("sync", account_id=account_id, ok=True, fetched=fetched_total)
                return {"ok": True, "fetched": fetched_total}
            except OAuthError as exc:
                msg = str(exc)
            except MailError as exc:
                msg = str(exc)
            except ValueError as exc:
                msg = str(exc)
            except Exception as exc:  # noqa: BLE001
                log.exception("sync error")
                msg = describe_error(exc, "同步")
            self.db.execute("UPDATE accounts SET last_error=? WHERE id=?", (msg, account_id))
            with self._lock:
                self._errors[account_id] = msg
            self._publish("sync", account_id=account_id, ok=False)
            return {"ok": False, "error": msg}
        finally:
            if imap is not None:
                try:
                    imap.logout()
                except Exception:  # noqa: BLE001
                    pass
            again = False
            with self._lock:
                self._syncing.discard(account_id)
                if account_id in self._pending:
                    self._pending.discard(account_id)
                    again = True
            if again and not self._stop.is_set():
                try:
                    self.request_sync(account_id)
                except Exception:  # noqa: BLE001
                    pass

    def _save_folders(self, account_id: int, classed: list[dict[str, Any]], delimiter: str) -> None:
        """把本次发现的文件夹与用途写入 account_folders，并清理服务器上已消失的文件夹。"""
        now = self.db.now()
        known = {f["name"] for f in classed}
        old = {r["name"] for r in self.db.query("SELECT name FROM account_folders WHERE account_id=?", (account_id,))}
        with self.db.tx() as conn:
            conn.executemany(
                "INSERT INTO account_folders(account_id, name, role, delimiter, synced, updated_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(account_id, name) DO UPDATE SET role=excluded.role, delimiter=excluded.delimiter, "
                "synced=excluded.synced, updated_at=excluded.updated_at",
                [
                    (account_id, f["name"], f["role"], f["delimiter"] or delimiter, 1 if f["synced"] else 0, now)
                    for f in classed
                ],
            )
        if "INBOX" not in known:
            log.warning("folder list for account %s missing INBOX; keep cached folders", account_id)
            return
        removed = [name for name in old - known if name != "INBOX"]
        for name in removed:
            delete_folder_messages(self.db, self.data_dir, account_id, name)
        if removed:
            with self.db.tx() as conn:
                conn.executemany(
                    "DELETE FROM account_folders WHERE account_id=? AND name=?",
                    [(account_id, name) for name in removed],
                )
                conn.executemany(
                    "DELETE FROM folders WHERE account_id=? AND name=?",
                    [(account_id, name) for name in removed],
                )

    def _sync_folder(
        self, imap: Any, account_id: int, folder: str, initial_limit: int,
        category_override: str | None, *, role: str = "inbox",
    ) -> int:
        uidvalidity = imap_client.select_folder(imap, folder, readonly=False)
        row = self.db.query_one("SELECT * FROM folders WHERE account_id=? AND name=?", (account_id, folder))
        last_uid = int(row["last_uid"]) if row else 0
        stored_validity = int(row["uidvalidity"] or 0) if row else 0
        if row is not None and stored_validity and uidvalidity and stored_validity != uidvalidity:
            # UIDVALIDITY 变化：该文件夹旧 UID 全部失效
            delete_folder_messages(self.db, self.data_dir, account_id, folder)
            last_uid = 0
            self.db.execute(
                "UPDATE folders SET uidvalidity=?, last_uid=0, synced_at=NULL WHERE account_id=? AND name=?",
                (uidvalidity, account_id, folder),
            )
        elif row is None:
            self.db.execute(
                "INSERT INTO folders(account_id, name, uidvalidity, last_uid) VALUES(?,?,?,0)",
                (account_id, folder, uidvalidity),
            )
        elif uidvalidity and not stored_validity:
            self.db.execute(
                "UPDATE folders SET uidvalidity=? WHERE account_id=? AND name=?",
                (uidvalidity, account_id, folder),
            )

        all_uids = imap_client.search_all_uids(imap, strict=True)
        remote_set = set(all_uids)
        fetched = 0
        if last_uid <= 0:
            to_fetch = all_uids[-initial_limit:] if all_uids else []
            new_last = max(all_uids) if all_uids else 0
        else:
            new_uids = [u for u in all_uids if u > last_uid]
            if len(new_uids) > 500:
                # 极端积压时只取最新 500 封，避免一次同步占用过久
                to_fetch = new_uids[-500:]
            else:
                to_fetch = new_uids
            new_last = max(to_fetch) if to_fetch else 0

        if to_fetch:
            items = imap_client.fetch_messages(imap, to_fetch)
            account = self.db.query_one("SELECT * FROM accounts WHERE id=?", (account_id,))
            for item in items:
                try:
                    uid = int(item["uid"])
                    msg_id = ingest_message(
                        self.db, self.data_dir, account_id, folder, item["raw"],
                        uid=uid, uidvalidity=uidvalidity, flags=item["flags"],
                        category_override=category_override, folder_role=role,
                    )
                    fetched += 1
                    if role == "inbox" and self.rules is not None and account is not None:
                        try:
                            self.rules.apply_on_ingest(imap, account, msg_id, folder)
                        except Exception:  # noqa: BLE001
                            log.exception("rule apply failed for message %s", msg_id)
                except Exception:  # noqa: BLE001
                    log.exception("ingest failed for uid %s", item.get("uid"))
        self.db.execute(
            "UPDATE folders SET last_uid=?, uidvalidity=?, synced_at=? WHERE account_id=? AND name=?",
            (max(last_uid, new_last), uidvalidity, self.db.now(), account_id, folder),
        )
        self._reconcile_deletions(account_id, folder, remote_set)
        self._sync_flags(imap, account_id, folder)
        return fetched

    def _reconcile_deletions(self, account_id: int, folder: str, remote_uids: set[int]) -> int:
        """服务器上已不存在（被其他客户端移动/删除）的本地邮件同步移除。"""
        rows = self.db.query(
            "SELECT id, uid, raw_path FROM messages WHERE account_id=? AND folder=? AND uid IS NOT NULL",
            (account_id, folder),
        )
        gone = [r for r in rows if int(r["uid"]) not in remote_uids]
        if not gone:
            return 0
        removed = delete_message_rows(self.db, self.data_dir, gone)
        log.info("removed %s locally stale message(s) from %s of account %s", removed, folder, account_id)
        return removed

    def _sync_flags(self, imap: Any, account_id: int, folder: str) -> None:
        """把服务器上最近的已读/星标变化同步回本地。"""
        try:
            rows = self.db.query(
                "SELECT uid, seen, flagged FROM messages WHERE account_id=? AND folder=? AND uid IS NOT NULL "
                "ORDER BY uid DESC LIMIT 200",
                (account_id, folder),
            )
            if not rows:
                return
            local = {int(r["uid"]): (int(r["seen"]), int(r["flagged"])) for r in rows}
            remote = imap_client.fetch_flags(imap, list(local.keys()))
            now = self.db.now()
            updates = [
                (seen, flagged, now, account_id, folder, uid)
                for uid, flags in remote.items()
                if uid in local
                for seen, flagged in ((1 if "\\seen" in flags else 0, 1 if "\\flagged" in flags else 0),)
                if (seen, flagged) != local[uid]
            ]
            if updates:
                with self.db.tx() as conn:
                    conn.executemany(
                        "UPDATE messages SET seen=?, flagged=?, updated_at=? WHERE account_id=? AND folder=? AND uid=?",
                        updates,
                    )
        except Exception:  # noqa: BLE001
            log.warning("flag sync failed", exc_info=True)
