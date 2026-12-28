"""后台同步引擎：IMAP 增量拉取、标记同步。"""
from __future__ import annotations

import json
import logging
import queue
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

SCOPES = ("inbox", "background", "full")
_SCOPE_RANK = {"inbox": 1, "background": 2, "full": 3}
BACKFILL_BATCH = 200
BACKFILL_MAX_RETRIES = 3


def normalize_scope(scope: str | None) -> str:
    value = str(scope or "inbox").strip().lower()
    if value in ("all", "due"):
        value = "background"
    if value not in SCOPES:
        raise MailError("不支持的同步范围")
    return value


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
        self._pending_scope: dict[int, str] = {}
        self._pending_force: set[int] = set()
        self._pending_reconcile: set[int] = set()
        self._errors: dict[int, str] = {}
        self._seq = 0
        self._last_done_at = 0
        self._stop = threading.Event()
        self._date_repair_stop = threading.Event()
        self._date_repair_thread: threading.Thread | None = None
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
        if self._date_repair_thread is None or not self._date_repair_thread.is_alive():
            self._date_repair_stop.clear()
            self._date_repair_thread = threading.Thread(
                target=self._date_repair_once, name="xmail-date-repair", daemon=True
            )
            self._date_repair_thread.start()
        self._thread = threading.Thread(target=self._loop, name="xmail-sync", daemon=True)
        self._thread.start()
        if self.config.idle_enabled and not (self._idle_thread and self._idle_thread.is_alive()):
            self._idle_thread = threading.Thread(target=self._idle_loop, name="xmail-idle-supervisor", daemon=True)
            self._idle_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._date_repair_stop.set()
        with self._idle_lock:
            for ev in self._idle_stops.values():
                ev.set()

    def _date_repair_once(self) -> None:
        if self._date_repair_stop.wait(3):
            return
        from .date_repair import repair_missing_dates

        for attempt in range(3):
            if self._date_repair_stop.is_set():
                return
            try:
                stats = repair_missing_dates(self.db, self.data_dir, sync_manager=self)
            except Exception:  # noqa: BLE001
                log.exception("background date repair failed")
                stats = {"repaired_local": 0, "repaired_remote": 0, "remaining": 1, "retryable": 1}
            if int(stats.get("repaired_local", 0)) + int(stats.get("repaired_remote", 0)) > 0:
                self._publish("change", scope="messages", action="date-repair")
            if not int(stats.get("retryable", 0)) or attempt >= 2:
                return
            if self._date_repair_stop.wait(60):
                return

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
        account_ids = [int(row["id"]) for row in rows]
        if not account_ids:
            return
        workers = max(1, min(int(getattr(self.config, "sync_workers", 3) or 3), len(account_ids)))
        if workers <= 1:
            for aid in account_ids:
                if self._stop.is_set():
                    break
                try:
                    self.sync_account(aid, scope="background", _queue_if_busy=True)
                except Exception:  # noqa: BLE001
                    log.exception("sync account %s failed", aid)
            return

        work: queue.Queue[int] = queue.Queue()
        for aid in account_ids:
            work.put(aid)

        def worker() -> None:
            while not self._stop.is_set():
                try:
                    aid = work.get_nowait()
                except queue.Empty:
                    return
                try:
                    self.sync_account(aid, scope="background", _queue_if_busy=True)
                except Exception:  # noqa: BLE001
                    log.exception("sync account %s failed", aid)

        threads = [
            threading.Thread(target=worker, name=f"xmail-sync-all-{i}", daemon=True)
            for i in range(workers)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    def request_sync(
        self, account_id: int | None = None, scope: str = "inbox", force: bool = False,
        force_reconcile: bool = False,
    ) -> dict[str, Any]:
        scope = normalize_scope(scope)
        if account_id is not None:
            row = self.db.query_one("SELECT id, provider, enabled FROM accounts WHERE id=?", (account_id,))
            if not row:
                raise MailError("账户不存在")
            if row["provider"] == "demo":
                return {"started": [], "running": [], "queued": [], "scope": scope, "seq": self._seq}
            targets = [int(row["id"])]
        else:
            rows = self.db.query("SELECT id FROM accounts WHERE enabled=1 AND provider<>'demo' ORDER BY id")
            targets = [int(r["id"]) for r in rows]

        started: list[int] = []
        running: list[int] = []
        queued: list[int] = []
        to_start: list[tuple[int, bool]] = []
        with self._lock:
            seq = self._seq
            for aid in targets:
                if aid in self._syncing:
                    running.append(aid)
                    self._queue_pending_locked(aid, scope, force, force_reconcile)
                elif aid in self._pending:
                    queued.append(aid)
                    self._queue_pending_locked(aid, scope, force, force_reconcile)
                else:
                    self._syncing.add(aid)
                    to_start.append((aid, force_reconcile))
                    started.append(aid)
        for aid, rec in to_start:
            self._start_claimed_worker(aid, scope, force, rec)
        return {"started": started, "running": running, "queued": queued, "scope": scope, "seq": seq}

    def _queue_pending_locked(
        self, account_id: int, scope: str, force: bool, force_reconcile: bool = False,
    ) -> None:
        self._pending.add(account_id)
        previous = self._pending_scope.get(account_id, "inbox")
        if _SCOPE_RANK.get(scope, 0) > _SCOPE_RANK.get(previous, 0):
            self._pending_scope[account_id] = scope
        else:
            self._pending_scope.setdefault(account_id, scope)
        if force:
            self._pending_force.add(account_id)
        if force_reconcile:
            self._pending_reconcile.add(account_id)

    def _start_claimed_worker(
        self, account_id: int, scope: str, force: bool, force_reconcile: bool = False,
    ) -> None:
        t = threading.Thread(
            target=self._request_sync_worker,
            args=(account_id, scope, force, force_reconcile),
            name=f"xmail-sync-{account_id}",
            daemon=True,
        )
        try:
            t.start()
        except Exception:  # noqa: BLE001
            with self._lock:
                self._syncing.discard(account_id)
                self._pending.discard(account_id)
                self._pending_scope.pop(account_id, None)
                self._pending_force.discard(account_id)
                self._pending_reconcile.discard(account_id)
            log.exception("failed to start sync worker for account %s", account_id)

    def _request_sync_worker(
        self, account_id: int, scope: str = "inbox", force: bool = False, force_reconcile: bool = False,
    ) -> None:
        self.sync_account(account_id, force=force, scope=scope, _claimed=True, _force_reconcile=force_reconcile)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "syncing": sorted(self._syncing),
                "pending": sorted(self._pending),
                "errors": {str(k): v for k, v in self._errors.items()},
                "seq": self._seq,
                "last_done_at": self._last_done_at,
            }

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
            idle_started = 0.0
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
                idle_started = time.monotonic()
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
            # 推送到达要同步；IDLE 超时/被正常结束也要补一次增量同步，兜住漏推送。
            if not self._stop.is_set() and not stop_ev.is_set():
                try:
                    self.request_sync(account_id, scope="inbox")
                except Exception:  # noqa: BLE001
                    log.warning("idle trigger sync failed for account %s", account_id, exc_info=True)
            if not pushed and not self._stop.is_set() and not stop_ev.is_set():
                # 服务器立即以 OK 结束 IDLE 时避免空转
                if time.monotonic() - idle_started < 1.0 and stop_ev.wait(1.0):
                    break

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

    def sync_account(
        self, account_id: int, force: bool = False, scope: str = "full",
        _claimed: bool = False, _queue_if_busy: bool = False, _force_reconcile: bool = False,
    ) -> dict[str, Any]:
        account_id = int(account_id)
        scope = normalize_scope(scope)
        if not _claimed:
            with self._lock:
                if account_id in self._syncing:
                    if _queue_if_busy:
                        self._queue_pending_locked(account_id, scope, force, _force_reconcile)
                    return {"ok": False, "skipped": True, "reason": "正在同步"}
                self._syncing.add(account_id)

        imap = None
        fetched_total = 0
        result: dict[str, Any] = {"ok": False, "error": "同步未完成"}
        done = False
        done_ok = False
        done_error: str | None = None
        again: tuple[str, bool] | None = None
        try:
            account = self.db.query_one("SELECT * FROM accounts WHERE id=?", (account_id,))
            if account is None:
                result = {"ok": False, "error": "账户不存在"}
            elif account["provider"] == "demo":
                result = {"ok": True, "skipped": True, "demo": True}
            elif not account["enabled"] and not force:
                result = {"ok": True, "skipped": True, "reason": "账户已暂停"}
            else:
                if scope == "inbox":
                    cached = self.db.query_one(
                        "SELECT COUNT(*) AS c FROM account_folders WHERE account_id=? AND synced=1",
                        (account_id,),
                    )
                    if cached is None or int(cached["c"] or 0) == 0:
                        scope = "full"
                done = True
                self._publish("sync_start", account_id=account_id, scope=scope)
                try:
                    imap = self._connect(account)
                    if scope == "inbox":
                        inbox_fetched = self._sync_folder(
                            imap, account_id, "INBOX", self.config.initial_sync, None,
                            role="inbox", scope="inbox", force_reconcile=_force_reconcile,
                        )
                        fetched_total += inbox_fetched
                        if inbox_fetched:
                            self._publish(
                                "change", scope="messages", action="sync", account_id=account_id,
                                folder="INBOX", fetched=inbox_fetched,
                            )
                    else:
                        folders = imap_client.list_folders(imap)
                        classed = imap_client.classify_folders(folders)
                        special = imap_client.pick_special_folders(folders)
                        self.db.execute(
                            "UPDATE accounts SET sent_folder=?, trash_folder=?, imap_delimiter=? WHERE id=?",
                            (special["sent"], special["trash"], special["delimiter"], account_id),
                        )
                        self._save_folders(
                            account_id, classed, special["delimiter"] or account["imap_delimiter"] or "",
                            raw_folders=folders, imap=imap,
                        )
                        inbox_fetched = self._sync_folder(
                            imap, account_id, "INBOX", self.config.initial_sync, None,
                            role="inbox", scope=scope, force_reconcile=_force_reconcile,
                        )
                        fetched_total += inbox_fetched
                        if inbox_fetched:
                            self._publish(
                                "change", scope="messages", action="sync", account_id=account_id,
                                folder="INBOX", fetched=inbox_fetched,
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
                                    "sent" if f["role"] == "sent" else None,
                                    role=f["role"], scope=scope,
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
                    result = {"ok": True, "fetched": fetched_total}
                    done_ok = True
                except OAuthError as exc:
                    done_error = str(exc)
                except MailError as exc:
                    done_error = str(exc)
                except ValueError as exc:
                    done_error = str(exc)
                except Exception as exc:  # noqa: BLE001
                    log.exception("sync error")
                    done_error = describe_error(exc, "同步")
                if done_error is not None:
                    self.db.execute("UPDATE accounts SET last_error=? WHERE id=?", (done_error, account_id))
                    with self._lock:
                        self._errors[account_id] = done_error
                    result = {"ok": False, "error": done_error}
                    done_ok = False
        finally:
            if imap is not None:
                try:
                    imap.logout()
                except Exception:  # noqa: BLE001
                    pass
            again: tuple[str, bool, bool] | None = None
            with self._lock:
                if done:
                    self._seq += 1
                    self._last_done_at = int(time.time())
                    self._publish(
                        "sync_done", account_id=account_id, ok=done_ok,
                        fetched=fetched_total if done_ok else 0, scope=scope,
                        seq=self._seq, error=done_error,
                    )
                if account_id in self._pending and not self._stop.is_set():
                    pending_scope = self._pending_scope.pop(account_id, "inbox")
                    pending_force = account_id in self._pending_force
                    pending_reconcile = account_id in self._pending_reconcile
                    self._pending_force.discard(account_id)
                    self._pending_reconcile.discard(account_id)
                    self._pending.discard(account_id)
                    again = (pending_scope, pending_force, pending_reconcile)
                else:
                    if account_id in self._pending:
                        self._pending_scope.pop(account_id, None)
                        self._pending_force.discard(account_id)
                        self._pending_reconcile.discard(account_id)
                        self._pending.discard(account_id)
                    self._syncing.discard(account_id)
            if again is not None:
                self._start_claimed_worker(account_id, again[0], again[1], again[2])
        return result

    def _save_folders(
        self, account_id: int, classed: list[dict[str, Any]], delimiter: str,
        raw_folders: list[dict[str, Any]] | None = None, imap: Any = None,
    ) -> None:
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
        raw_names = {imap_client.normalize_folder_name(str(f.get("name") or "")) for f in (raw_folders or [])}
        removed: list[str] = []
        for name in sorted(old - known):
            if name == "INBOX":
                continue
            if name in raw_names:
                # 单次 LIST 仍返回该邮箱（如 \Noselect 或被跳过的系统目录）：不删本地数据，只标记待重新同步。
                self.db.execute(
                    "UPDATE account_folders SET synced=0, updated_at=? WHERE account_id=? AND name=?",
                    (now, account_id, name),
                )
                continue
            listed = imap_client.folder_listed(imap, name) if imap is not None else None
            if listed is True:
                continue
            if listed is None:
                log.warning("folder %s of account %s: cannot verify removal, keep local data", name, account_id)
                continue
            removed.append(name)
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
                conn.executemany(
                    "DELETE FROM meta WHERE key=?",
                    [(self._backfill_key(account_id, name),) for name in removed]
                    + [(self._backfill_retry_key(account_id, name),) for name in removed],
                )

    def _sync_folder(
        self, imap: Any, account_id: int, folder: str, initial_limit: int,
        category_override: str | None, *, role: str = "inbox", scope: str = "background",
        force_reconcile: bool = False, claim_null_uid: bool = False,
    ) -> int:
        uidvalidity, uidnext = imap_client.select_folder_ex(imap, folder, readonly=False)
        row = self.db.query_one("SELECT * FROM folders WHERE account_id=? AND name=?", (account_id, folder))
        last_uid = int(row["last_uid"]) if row else 0
        stored_validity = int(row["uidvalidity"] or 0) if row else 0
        now = self.db.now()
        last_reconcile = int(row["last_reconcile_at"] or 0) if row else 0
        if row is not None and stored_validity and uidvalidity and stored_validity != uidvalidity:
            # UIDVALIDITY 变化：该文件夹旧 UID 全部失效
            delete_folder_messages(self.db, self.data_dir, account_id, folder)
            last_uid = 0
            last_reconcile = 0
            self.db.delete_meta(self._backfill_key(account_id, folder))
            self.db.delete_meta(self._backfill_retry_key(account_id, folder))
            self.db.execute(
                "UPDATE folders SET uidvalidity=?, last_uid=0, synced_at=NULL, last_reconcile_at=NULL "
                "WHERE account_id=? AND name=?",
                (uidvalidity, account_id, folder),
            )
        elif row is None:
            self.db.execute(
                "INSERT INTO folders(account_id, name, uidvalidity, last_uid) VALUES(?,?,?,0)",
                (account_id, folder, uidvalidity),
            )
            # 同名文件夹被删除后重建：清掉上一轮遗留的回填游标与重试表
            self.db.delete_meta(self._backfill_key(account_id, folder))
            self.db.delete_meta(self._backfill_retry_key(account_id, folder))
        elif uidvalidity and not stored_validity:
            self.db.execute(
                "UPDATE folders SET uidvalidity=? WHERE account_id=? AND name=?",
                (uidvalidity, account_id, folder),
            )

        interval = max(1, int(getattr(self.config, "sync_reconcile_interval", 900) or 900))
        due = row is None or last_reconcile <= 0 or (now - last_reconcile) >= interval
        do_reconcile = scope == "full" or force_reconcile or due or last_uid <= 0

        remote_set: set[int] | None = None
        if do_reconcile:
            all_uids = imap_client.search_all_uids(imap, strict=True)
            remote_set = set(all_uids)
            if last_uid <= 0:
                to_fetch = all_uids[-initial_limit:] if all_uids else []
                new_last = max(all_uids) if all_uids else 0
            else:
                new_uids = [u for u in all_uids if u > last_uid]
                if len(new_uids) > 500:
                    # 极端积压时分批推进：先取最早的 500 封，避免跳过中间 UID
                    to_fetch = new_uids[:500]
                else:
                    to_fetch = new_uids
                new_last = max(to_fetch) if to_fetch else 0
        else:
            if last_uid > 0 and uidnext > 0 and uidnext <= last_uid + 1:
                to_fetch = []
                new_last = 0
            else:
                new_uids = imap_client.search_uids_since(imap, last_uid, strict=True)
                if last_uid > 0:
                    new_uids = [u for u in new_uids if u > last_uid]
                if len(new_uids) > 500:
                    to_fetch = new_uids[:500]
                else:
                    to_fetch = new_uids
                new_last = max(to_fetch) if to_fetch else 0

        backfill: list[int] = []
        backfill_retry: dict[int, int] = {}
        backfill_cursor_next: int | None = None
        backfill_key = self._backfill_key(account_id, folder)
        retry_key = self._backfill_retry_key(account_id, folder)
        # 失败重试表独立于历史回填门加载：本轮拉新邮件达到 500 封时也要保留/收集失败项。
        try:
            loaded_retry = json.loads(str(self.db.get_meta(retry_key, "{}") or "{}"))
            if not isinstance(loaded_retry, dict):
                loaded_retry = {}
        except Exception:  # noqa: BLE001
            loaded_retry = {}
        persisted: dict[int, int] = {}
        for k, v in loaded_retry.items():
            if str(k).isdigit() and int(k) > 0:
                try:
                    attempts = int(v)
                except Exception:  # noqa: BLE001
                    attempts = 0
                if attempts < BACKFILL_MAX_RETRIES:
                    persisted[int(k)] = attempts
        stale_persisted: set[int] = set()
        if (
            do_reconcile
            and last_uid > 0
            and len(to_fetch) < 500
            and role not in ("junk", "trash")
            and (role == "inbox" or scope == "full")
        ):
            # 首次同步只取最近 initial_limit 封；对账时按单调递减游标把更早的邮件分批补回来。
            # 游标只前进不回退；当轮未入库的旧邮件记入 retry 表，后续对账限次重试。
            raw_cursor = str(self.db.get_meta(backfill_key, "") or "").strip()
            cursor = int(raw_cursor) if raw_cursor.isdigit() else last_uid
            cursor = min(cursor, last_uid)
            retry_candidates = list(persisted.keys())
            local_uids: set[int] = set()
            if cursor > 0 or retry_candidates:
                local_uids = {
                    int(r["uid"])
                    for r in self.db.query(
                        "SELECT uid FROM messages WHERE account_id=? AND folder=? AND uid IS NOT NULL",
                        (account_id, folder),
                    )
                }
            remote_all = set(all_uids)
            if cursor > 0:
                missing = [u for u in all_uids if 0 < u <= cursor and u not in local_uids]
                missing.sort(reverse=True)
                backfill = missing[:BACKFILL_BATCH]
                backfill_cursor_next = (backfill[-1] - 1) if backfill else 0
            backfill_set = set(backfill)
            for u in retry_candidates:
                if u in remote_all and u not in local_uids and u not in backfill_set:
                    backfill_retry[u] = persisted.get(u, 0)
                else:
                    stale_persisted.add(u)

        fetched = 0
        to_fetch_failed: list[int] = []
        to_fetch_done: set[int] = set()
        to_fetch_set = set(to_fetch)
        if to_fetch:
            items = imap_client.fetch_messages(imap, to_fetch)
            account = self.db.query_one("SELECT * FROM accounts WHERE id=?", (account_id,))
            for item in items:
                try:
                    uid = int(item["uid"])
                except Exception:  # noqa: BLE001
                    log.exception("ingest failed for uid %s", item.get("uid"))
                    continue
                if uid not in to_fetch_set or uid in to_fetch_done:
                    log.warning("ignore unexpected uid %s from fetch in %s of account %s", uid, folder, account_id)
                    continue
                try:
                    msg_id = ingest_message(
                        self.db, self.data_dir, account_id, folder, item["raw"],
                        uid=uid, uidvalidity=uidvalidity, flags=item["flags"],
                        category_override=category_override, folder_role=role,
                        internaldate=item.get("internaldate"),
                        claim_null_uid=claim_null_uid,
                    )
                except Exception:  # noqa: BLE001
                    log.exception("ingest failed for uid %s", item.get("uid"))
                    continue
                fetched += 1
                to_fetch_done.add(uid)
                if role == "inbox" and self.rules is not None and account is not None:
                    try:
                        self.rules.apply_on_ingest(imap, account, msg_id, folder)
                    except MailError:
                        raise
                    except Exception:  # noqa: BLE001
                        log.exception("rule apply failed for message %s", msg_id)
            to_fetch_failed = [u for u in to_fetch if u not in to_fetch_done]

        # 本轮失败的新邮件（服务端偶发漏返回或入库失败）与回填旧邮件共用「单封补拉 + 跨轮限次重试」。
        prev_attempts: dict[int, int] = {}
        for u in backfill:
            prev_attempts.setdefault(u, persisted.get(u, 0))
        for u, n in backfill_retry.items():
            prev_attempts.setdefault(u, n)
        for u in to_fetch_failed:
            prev_attempts.setdefault(u, persisted.get(u, 0))

        next_retry_map: dict[str, int] = {}
        bf_done = 0
        bf_gave_up: list[int] = []
        if prev_attempts:
            # 规则应用可能切换过选中文件夹：补拉前显式回到目标文件夹，失败直接中止本轮。
            imap_client.select_folder(imap, folder)
            bf_done_uids: set[int] = set()

            def _try_backfill(uids: list[int], chunk: int, *, single_fallback: bool = True) -> None:
                nonlocal bf_done, fetched
                if not uids:
                    return
                want = set(uids)
                try:
                    items = imap_client.fetch_messages(imap, uids, chunk=chunk)
                except MailError:
                    items = []
                    if single_fallback and len(uids) > 1:
                        for single in uids:
                            try:
                                items.extend(imap_client.fetch_messages(imap, [single], chunk=1))
                            except MailError:
                                continue
                for item in items:
                    try:
                        uid = int(item["uid"])
                        if uid not in want or uid in bf_done_uids:
                            continue
                        ingest_message(
                            self.db, self.data_dir, account_id, folder, item["raw"],
                            uid=uid, uidvalidity=uidvalidity, flags=item["flags"],
                            category_override=category_override, folder_role=role,
                            internaldate=item.get("internaldate"),
                        )
                        fetched += 1
                        bf_done += 1
                        bf_done_uids.add(uid)
                    except Exception:  # noqa: BLE001
                        log.exception("ingest failed for backfill uid %s", item.get("uid"))

            old_targets = sorted(set(backfill) | set(backfill_retry), reverse=True)
            new_targets = sorted(set(to_fetch_failed) - set(old_targets), reverse=True)
            missing_after_batch: list[int] = []
            if old_targets:
                # 第一轮批量拉；对漏掉的（如 139 偶发漏返回、或服务端坏邮件）单封再补一次。
                _try_backfill(old_targets, chunk=8)
                old_missing = [u for u in old_targets if u not in bf_done_uids]
                if len(old_targets) > 1 and old_missing:
                    _try_backfill(old_missing, chunk=1)
                missing_after_batch.extend(u for u in old_targets if u not in bf_done_uids)
            if new_targets:
                # 新邮件失败只做一次批量补拉，避免积压时退化为逐封请求风暴
                _try_backfill(new_targets, chunk=8, single_fallback=False)
                missing_after_batch.extend(u for u in new_targets if u not in bf_done_uids)
            for u in missing_after_batch:
                used = prev_attempts.get(u, 0)
                if used + 1 < BACKFILL_MAX_RETRIES:
                    next_retry_map[str(u)] = used + 1
                else:
                    bf_gave_up.append(u)

        final_retry: dict[str, int] = {}
        for u, n in persisted.items():
            if u in stale_persisted or u in prev_attempts:
                continue
            final_retry[str(u)] = n
        final_retry.update(next_retry_map)

        done_at = self.db.now()
        cursor_next = backfill_cursor_next if backfill_cursor_next is not None else 0
        # 游标、重试表与 last_uid 在同一事务提交，避免中途崩溃导致已跳过区间的失败 UID 丢失。
        with self.db.tx() as conn:
            if backfill_cursor_next is not None:
                conn.execute(
                    "INSERT INTO meta(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (backfill_key, str(backfill_cursor_next)),
                )
            if persisted or prev_attempts:
                if final_retry:
                    conn.execute(
                        "INSERT INTO meta(key, value) VALUES(?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (retry_key, json.dumps(final_retry, separators=(",", ":"))),
                    )
                else:
                    conn.execute("DELETE FROM meta WHERE key=?", (retry_key,))
            if do_reconcile:
                conn.execute(
                    "UPDATE folders SET last_uid=?, uidvalidity=?, synced_at=?, last_reconcile_at=? "
                    "WHERE account_id=? AND name=?",
                    (max(last_uid, new_last), uidvalidity, done_at, done_at, account_id, folder),
                )
            else:
                conn.execute(
                    "UPDATE folders SET last_uid=?, uidvalidity=?, synced_at=? WHERE account_id=? AND name=?",
                    (max(last_uid, new_last), uidvalidity, done_at, account_id, folder),
                )
        if prev_attempts or backfill_cursor_next is not None:
            log.info(
                "backfill account %s folder %s: fetched %s/%s older message(s), retry pending=%s, gave up=%s, next cursor=%s",
                account_id, folder, bf_done, len(prev_attempts), len(final_retry), len(bf_gave_up), cursor_next,
            )
        if do_reconcile:
            if remote_set is not None:
                self._reconcile_deletions(account_id, folder, remote_set)
            self._sync_flags(imap, account_id, folder)
        return fetched

    def run_folder_sync_now(
        self, imap: Any, account_id: int, folder: str, initial_limit: int,
        category_override: str | None, *, role: str = "inbox", scope: str = "background",
        force_reconcile: bool = False, claim_null_uid: bool = False,
    ) -> int:
        """公开同步包装：供动作执行后立即同步单个文件夹，避免跨模块直调私有 _sync_folder。"""
        return self._sync_folder(
            imap, account_id, folder, initial_limit, category_override,
            role=role, scope=scope, force_reconcile=force_reconcile, claim_null_uid=claim_null_uid,
        )

    @staticmethod
    def _backfill_key(account_id: int, folder: str) -> str:
        return f"backfill_cursor.{int(account_id)}.{folder}"

    @staticmethod
    def _backfill_retry_key(account_id: int, folder: str) -> str:
        return f"backfill_retry.{int(account_id)}.{folder}"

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

    def _sync_flags(self, imap: Any, account_id: int, folder: str) -> int:
        """把服务器上最近的已读/星标变化同步回本地。返回更新的行数。"""
        rows = self.db.query(
            "SELECT uid, seen, flagged FROM messages WHERE account_id=? AND folder=? AND uid IS NOT NULL "
            "ORDER BY uid DESC LIMIT 200",
            (account_id, folder),
        )
        if not rows:
            return 0
        # 规则应用可能切换过选中文件夹：取 FLAGS 前显式回到目标文件夹，失败直接中止本轮。
        imap_client.select_folder(imap, folder)
        try:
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
                self._publish(
                    "change", scope="messages", action="sync-flags", account_id=account_id, folder=folder,
                )
            return len(updates)
        except Exception:  # noqa: BLE001
            log.warning("flag sync failed", exc_info=True)
            return 0
