"""一次性修复历史无 Date 头邮件的错误时间戳（此前回退成了入库时间）。"""
from __future__ import annotations

import email
import email.policy
import email.utils
import logging
import re
from pathlib import Path
from typing import Any, Callable

from . import imap_client
from .db import Database
from .parser import _received_date_ts, parse_internaldate_ts
from .store import raw_abs

log = logging.getLogger("xmail.date_repair")

REPAIR_META_KEY = "repair_missing_dates.v1"
# (account_id, folder, uids) -> {uid: unix_ts}
FetchInternaldates = Callable[[int, str, list[int]], dict[int, int]]


class IMAPInternaldateFetcher:
    """只读拉取指定文件夹部分 UID 的 INTERNALDATE（不下载正文），每个账户最多复用一条连接。"""

    def __init__(self, db: Database, sync_manager: Any) -> None:
        self._db = db
        self._sync = sync_manager
        self._conns: dict[int, Any] = {}
        self._selected: dict[int, str] = {}
        self.last_error = False

    @staticmethod
    def _close_quietly(imap: Any) -> None:
        if imap is None:
            return
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass

    def _drop_conn(self, account_id: int) -> None:
        old = self._conns.pop(int(account_id), None)
        self._selected.pop(int(account_id), None)
        self._close_quietly(old)

    def __call__(self, account_id: int, folder: str, uids: list[int]) -> dict[int, int]:
        self.last_error = False
        out: dict[int, int] = {}
        aid = int(account_id)
        folder = str(folder)
        if not uids:
            return out
        row = self._db.query_one("SELECT * FROM accounts WHERE id=?", (aid,))
        if row is None or row["provider"] == "demo" or not row["enabled"]:
            return out

        imap = self._conns.get(aid)
        try:
            if imap is None:
                imap = self._sync._connect(row)
                self._conns[aid] = imap
                self._selected[aid] = ""
            if self._selected.get(aid) != folder:
                imap_client.select_folder(imap, folder, readonly=True)
                self._selected[aid] = folder
            for i in range(0, len(uids), 100):
                part = uids[i:i + 100]
                typ, data = imap.uid("FETCH", ",".join(str(int(u)) for u in part), "(UID INTERNALDATE)")
                if typ != "OK":
                    continue
                for item in data or []:
                    head = item[0] if isinstance(item, tuple) and item else item
                    if not head:
                        continue
                    s = head.decode("utf-8", "replace") if isinstance(head, bytes) else str(head)
                    um = re.search(r"\bUID\s+(\d+)\b", s)
                    dm = re.search(r'\bINTERNALDATE\s+"([^"]+)"', s)
                    if um and dm:
                        ts = parse_internaldate_ts(dm.group(1))
                        if ts > 0:
                            out[int(um.group(1))] = ts
        except Exception as exc:  # noqa: BLE001
            self.last_error = True
            log.warning("INTERNALDATE fetch failed for account %s folder %s: %s", aid, folder, exc)
            self._drop_conn(aid)
        return out

    def close(self) -> None:
        for aid in list(self._conns.keys()):
            self._drop_conn(aid)


def _ts_label(ts: int) -> str:
    return email.utils.formatdate(ts, usegmt=True)


def repair_missing_dates(
    db: Database,
    data_dir: Path | str,
    *,
    sync_manager: Any = None,
    fetch_internaldates: FetchInternaldates | None = None,
    force: bool = False,
) -> dict[str, int]:
    """把 date_raw 为空的邮件时间恢复为服务器收件时间，并写入 date_raw 标签。

    优先读本地 .eml 的 Received 头；读不到的按账户拉取 IMAP INTERNALDATE（只读，不改正文/已读状态）。
    """
    if not force and str(db.get_meta(REPAIR_META_KEY, "") or "") == "1":
        return {"skipped": 1, "scanned": 0, "repaired_local": 0, "repaired_remote": 0, "remaining": 0}

    rows = db.query(
        "SELECT id, account_id, folder, uid, raw_path FROM messages "
        "WHERE date_raw IS NULL OR date_raw='' ORDER BY account_id, folder, uid, id"
    )
    scanned = len(rows)
    local_fixes: dict[int, int] = {}
    unresolved: list[Any] = []
    base = Path(data_dir)

    for r in rows:
        ts = 0
        rel = str(r["raw_path"] or "")
        if rel:
            p = raw_abs(base, rel)
            if p.is_file():
                try:
                    msg = email.message_from_bytes(p.read_bytes(), policy=email.policy.default)
                    ts = _received_date_ts(msg)
                except Exception:  # noqa: BLE001
                    ts = 0
        if ts > 0:
            local_fixes[int(r["id"])] = ts
        else:
            unresolved.append(r)

    local_applied = 0
    with db.tx() as conn:
        for mid, ts in local_fixes.items():
            cur = conn.execute(
                "UPDATE messages SET date_ts=?, date_raw=? "
                "WHERE id=? AND (date_raw IS NULL OR date_raw='')",
                (ts, _ts_label(ts), mid),
            )
            if cur.rowcount:
                local_applied += 1

    groups: dict[tuple[int, str], dict[int, list[int]]] = {}
    for r in unresolved:
        if r["uid"] is None:
            continue
        groups.setdefault((int(r["account_id"]), str(r["folder"])), {}).setdefault(int(r["uid"]), []).append(int(r["id"]))

    fetcher = fetch_internaldates
    own_fetcher = False
    if fetcher is None and groups and sync_manager is not None:
        fetcher = IMAPInternaldateFetcher(db, sync_manager)
        own_fetcher = True
    remote_fixes = 0
    lookup_failed = False
    if fetcher is not None and groups:
        try:
            for (aid, folder), uid_map in groups.items():
                try:
                    result = fetcher(aid, folder, sorted(uid_map.keys()))
                    if getattr(fetcher, "last_error", False):
                        lookup_failed = True
                except Exception as exc:  # noqa: BLE001
                    lookup_failed = True
                    log.warning("date repair INTERNALDATE lookup failed for %s/%s: %s", aid, folder, exc)
                    continue
                with db.tx() as conn:
                    for k, v in (result or {}).items():
                        uid = int(k)
                        if isinstance(v, str):
                            ts = int(v) if v.strip().isdigit() else parse_internaldate_ts(v)
                        else:
                            ts = int(v)
                        if uid not in uid_map or ts <= 0:
                            continue
                        for mid in uid_map[uid]:
                            cur = conn.execute(
                                "UPDATE messages SET date_ts=?, date_raw=? "
                                "WHERE id=? AND (date_raw IS NULL OR date_raw='')",
                                (ts, _ts_label(ts), mid),
                            )
                            if cur.rowcount:
                                remote_fixes += 1
        finally:
            if own_fetcher and fetcher is not None and hasattr(fetcher, "close"):
                try:
                    fetcher.close()  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    pass
    elif groups and fetcher is None:
        lookup_failed = True

    left = int(db.scalar("SELECT COUNT(*) FROM messages WHERE date_raw IS NULL OR date_raw=''", default=0) or 0)
    # 远端查询未发生临时故障即视为本轮完成（剩余极少数无法恢复的行不阻塞后续启动）；force=True 可重跑
    retryable = 1 if (lookup_failed and not force) else 0
    if not lookup_failed:
        db.set_meta(REPAIR_META_KEY, "1")
    stats = {
        "skipped": 0,
        "scanned": scanned,
        "repaired_local": local_applied,
        "repaired_remote": remote_fixes,
        "remaining": left,
        "retryable": retryable,
    }
    log.info(
        "date repair: scanned=%s local=%s remote=%s remaining=%s",
        stats["scanned"], stats["repaired_local"], stats["repaired_remote"], stats["remaining"],
    )
    return stats
