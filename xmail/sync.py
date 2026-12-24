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
from .store import delete_folder_messages, ingest_message

log = logging.getLogger("xmail.sync")


class SyncManager:
    def __init__(self, db: Database, crypto: Crypto, oauth: OAuthManager, data_dir: Any, config: Config):
        self.db = db
        self.crypto = crypto
        self.oauth = oauth
        self.data_dir = data_dir
        self.config = config
        self._lock = threading.Lock()
        self._syncing: set[int] = set()
        self._errors: dict[int, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------- 后台调度 ----------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="xmail-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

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
                    continue
            t = threading.Thread(target=self.sync_account, args=(aid,), name=f"xmail-sync-{aid}", daemon=True)
            t.start()
            started.append(aid)
        return started

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"syncing": sorted(self._syncing), "errors": {str(k): v for k, v in self._errors.items()}}

    def is_syncing(self, account_id: int) -> bool:
        with self._lock:
            return int(account_id) in self._syncing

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
                special = imap_client.pick_special_folders(folders)
                self.db.execute(
                    "UPDATE accounts SET sent_folder=?, trash_folder=?, imap_delimiter=? WHERE id=?",
                    (special["sent"], special["trash"], special["delimiter"], account_id),
                )
                fetched_total += self._sync_folder(imap, account_id, "INBOX", self.config.initial_sync, None)
                sent = special["sent"]
                if sent and sent.upper() != "INBOX":
                    fetched_total += self._sync_folder(imap, account_id, sent, self.config.initial_sync, "sent")
                now = self.db.now()
                self.db.execute(
                    "UPDATE accounts SET last_sync_at=?, last_error=NULL WHERE id=?",
                    (now, account_id),
                )
                with self._lock:
                    self._errors.pop(account_id, None)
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
            return {"ok": False, "error": msg}
        finally:
            if imap is not None:
                try:
                    imap.logout()
                except Exception:  # noqa: BLE001
                    pass
            with self._lock:
                self._syncing.discard(account_id)

    def _sync_folder(self, imap: Any, account_id: int, folder: str, initial_limit: int, category_override: str | None) -> int:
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

        fetched = 0
        if last_uid <= 0:
            all_uids = imap_client.search_all_uids(imap)
            if not all_uids:
                self.db.execute(
                    "UPDATE folders SET synced_at=? WHERE account_id=? AND name=?",
                    (self.db.now(), account_id, folder),
                )
                return 0
            to_fetch = all_uids[-initial_limit:]
            new_last = max(all_uids)
        else:
            new_uids = imap_client.search_uids_since(imap, last_uid)
            if not new_uids:
                self._sync_flags(imap, account_id, folder)
                self.db.execute(
                    "UPDATE folders SET synced_at=? WHERE account_id=? AND name=?",
                    (self.db.now(), account_id, folder),
                )
                return 0
            if len(new_uids) > 500:
                # 极端积压时只取最新 500 封，避免一次同步占用过久
                to_fetch = new_uids[-500:]
            else:
                to_fetch = new_uids
            new_last = max(to_fetch)

        items = imap_client.fetch_messages(imap, to_fetch)
        for item in items:
            try:
                ingest_message(
                    self.db, self.data_dir, account_id, folder, item["raw"],
                    uid=int(item["uid"]), uidvalidity=uidvalidity, flags=item["flags"],
                    category_override=category_override,
                )
                fetched += 1
            except Exception:  # noqa: BLE001
                log.exception("ingest failed for uid %s", item.get("uid"))
        self.db.execute(
            "UPDATE folders SET last_uid=?, uidvalidity=?, synced_at=? WHERE account_id=? AND name=?",
            (max(last_uid, new_last), uidvalidity, self.db.now(), account_id, folder),
        )
        self._sync_flags(imap, account_id, folder)
        return fetched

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
            for uid, flags in remote.items():
                if uid not in local:
                    continue
                seen = 1 if "\\seen" in flags else 0
                flagged = 1 if "\\flagged" in flags else 0
                if (seen, flagged) != local[uid]:
                    self.db.execute(
                        "UPDATE messages SET seen=?, flagged=?, updated_at=? WHERE account_id=? AND folder=? AND uid=?",
                        (seen, flagged, self.db.now(), account_id, folder, uid),
                    )
        except Exception:  # noqa: BLE001
            log.warning("flag sync failed", exc_info=True)
