"""邮件落库：解析、原始邮件保存、去重。"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from .db import Database
from .parser import attachment_kind, parse_raw_message, thread_key_for
from .refs import KIND_MESSAGE_ID, KIND_REFERENCE, own_message_ref, reference_tokens, rows_for_message


def _folder_key(folder: str) -> str:
    return hashlib.sha1(folder.encode("utf-8")).hexdigest()[:10]


def _mid_thread_key(account_id: int, message_id: str) -> str:
    return hashlib.sha1(f"{int(account_id)}\0mid:{(message_id or '').strip().lower()}".encode("utf-8")).hexdigest()[:24]


def _merge_thread_keys(db: Database, account_id: int, canonical: str, keys: set[str]) -> None:
    others = sorted(k for k in keys if k and k != canonical)
    if not others:
        return
    placeholders = ",".join("?" for _ in others)
    for old in others:
        try:
            db.execute(
                "UPDATE OR IGNORE thread_mutes SET thread_key=? WHERE account_id=? AND thread_key=?",
                (canonical, int(account_id), old),
            )
        except Exception:  # noqa: BLE001
            pass
    db.execute(
        f"UPDATE messages SET thread_key=? WHERE account_id=? AND thread_key IN ({placeholders})",
        (canonical, int(account_id), *others),
    )


def resolve_thread_key(
    db: Database,
    account_id: int,
    parsed: dict[str, Any],
    *,
    existing_id: int | None = None,
    existing_key: str = "",
) -> str:
    """F1：优先按 References/In-Reply-To 归并会话；无可用引用时回退主题分组。"""
    ref_ids = reference_tokens(parsed.get("refs", ""), parsed.get("in_reply_to", ""))
    matched: list[tuple[int, str]] = []

    if ref_ids:
        placeholders = ",".join("?" for _ in ref_ids)
        params: list[Any] = [int(account_id), *ref_ids]
        sql = (
            "SELECT m.id, m.thread_key, m.date_ts FROM message_refs r "
            "JOIN messages m ON m.id=r.msg_id "
            f"WHERE r.account_id=? AND r.kind={KIND_MESSAGE_ID} AND r.ref IN ({placeholders})"
        )
        if existing_id is not None:
            sql += " AND r.msg_id<>?"
            params.append(int(existing_id))
        for row in db.query(sql, params):
            if row["thread_key"]:
                matched.append((int(row["date_ts"] or 0), str(row["thread_key"])))

    own_mid = own_message_ref(parsed.get("message_id", ""))
    if own_mid:
        params = [int(account_id), own_mid]
        sql = (
            "SELECT m.id, m.thread_key, m.date_ts FROM message_refs r "
            "JOIN messages m ON m.id=r.msg_id "
            f"WHERE r.account_id=? AND r.kind={KIND_REFERENCE} AND r.ref=?"
        )
        if existing_id is not None:
            sql += " AND r.msg_id<>?"
            params.append(int(existing_id))
        for row in db.query(sql, params):
            if row["thread_key"]:
                matched.append((int(row["date_ts"] or 0), str(row["thread_key"])))

    keys = {k for _, k in matched}
    if existing_key:
        keys.add(existing_key)

    if matched:
        matched.sort()
        canonical = matched[0][1]
    elif existing_key:
        canonical = existing_key
    elif ref_ids:
        canonical = _mid_thread_key(account_id, ref_ids[0])
    else:
        canonical = thread_key_for(
            account_id, parsed.get("subject", ""), parsed.get("message_id", ""),
            parsed.get("date_ts", 0), parsed.get("sender_email", ""),
        )

    if keys:
        _merge_thread_keys(db, account_id, canonical, keys)
    return canonical


def _upsert_message_meta(db: Database, msg_id: int, parsed: dict[str, Any], now: int) -> None:
    db.execute(
        "INSERT INTO message_meta(message_id, reply_to_json, unsubscribe_json, created_at, updated_at) "
        "VALUES(?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET "
        "reply_to_json=excluded.reply_to_json, unsubscribe_json=excluded.unsubscribe_json, "
        "updated_at=excluded.updated_at",
        (
            int(msg_id),
            json.dumps(parsed.get("reply_to") or [], ensure_ascii=False),
            json.dumps(parsed.get("unsubscribe") or {}, ensure_ascii=False),
            now,
            now,
        ),
    )


def raw_abs(data_dir: Path, rel_path: str) -> Path:
    return Path(data_dir) / rel_path


def _write_raw(data_dir: Path, account_id: int, folder: str, raw: bytes, uid: int | None) -> tuple[Path, str]:
    """先写同目录临时文件，返回 (临时绝对路径, 正式相对路径)，由调用方在落库成功后原子替换。"""
    d = Path(data_dir) / "mail" / str(account_id)
    d.mkdir(parents=True, exist_ok=True)
    name = f"{_folder_key(folder)}-{uid}.eml" if uid is not None else f"local-{uuid.uuid4().hex}.eml"
    tmp = d / f".{name}.{uuid.uuid4().hex}.tmp"
    tmp.write_bytes(raw)
    return tmp, f"mail/{account_id}/{name}"


def _remove_raw(data_dir: Path, rel_path: str, db: Database | None = None) -> None:
    if not rel_path:
        return
    try:
        if db is not None and rel_path.startswith("mail/"):
            try:
                ref = db.query_one("SELECT 1 AS hit FROM messages WHERE raw_path=? LIMIT 1", (rel_path,))
            except Exception:  # noqa: BLE001
                ref = None
            if ref is not None:
                return
        p = raw_abs(data_dir, rel_path)
        if p.is_file():
            p.unlink()
    except OSError:
        pass


def delete_folder_messages(db: Database, data_dir: Path, account_id: int, folder: str) -> None:
    rows = db.query("SELECT id, raw_path FROM messages WHERE account_id=? AND folder=?", (account_id, folder))
    if rows:
        with db.tx():
            db.executemany(
                "DELETE FROM jobs WHERE dedupe_key=?",
                [(f"snooze:{int(row['id'])}",) for row in rows],
            )
            db.execute("DELETE FROM messages WHERE account_id=? AND folder=?", (account_id, folder))
    for row in rows:
        _remove_raw(data_dir, row["raw_path"], db)


def delete_message_rows(db: Database, data_dir: Path, rows: list[Any]) -> int:
    if rows:
        with db.tx():
            db.executemany("DELETE FROM jobs WHERE dedupe_key=?", [(f"snooze:{int(r['id'])}",) for r in rows])
            db.executemany("DELETE FROM messages WHERE id=?", [(int(r["id"]),) for r in rows])
    for row in rows:
        _remove_raw(data_dir, row["raw_path"] or "", db)
    return len(rows)


def resolve_folder_role(db: Database, account_id: int, folder: str) -> str:
    row = db.query_one("SELECT role FROM account_folders WHERE account_id=? AND name=?", (int(account_id), folder))
    if row and row["role"]:
        return str(row["role"])
    if (folder or "").strip().upper() == "INBOX":
        return "inbox"
    acc = db.query_one("SELECT sent_folder, trash_folder FROM accounts WHERE id=?", (int(account_id),))
    if acc is not None:
        low = (folder or "").lower()
        if acc["sent_folder"] and str(acc["sent_folder"]).lower() == low:
            return "sent"
        if acc["trash_folder"] and str(acc["trash_folder"]).lower() == low:
            return "trash"
    return "custom"


def _sync_attachment_rows(db: Database, message_id: int, attachments: list[dict[str, Any]]) -> None:
    db.execute("DELETE FROM message_attachments WHERE message_id=?", (int(message_id),))
    rows = []
    for pos, att in enumerate(attachments or []):
        if not isinstance(att, dict):
            continue
        try:
            idx = int(att.get("idx", pos))
            size = int(att.get("size") or 0)
        except (TypeError, ValueError):
            continue
        filename = str(att.get("filename") or "")
        content_type = str(att.get("content_type") or "")
        rows.append((
            int(message_id), idx, filename[:255], content_type[:200], max(0, size),
            1 if att.get("inline") else 0, str(att.get("content_id") or "")[:255],
            attachment_kind(filename, content_type),
        ))
    if rows:
        db.executemany(
            "INSERT OR IGNORE INTO message_attachments("
            "message_id, idx, filename, content_type, size, inline, content_id, kind"
            ") VALUES(?,?,?,?,?,?,?,?)",
            rows,
        )


def ingest_message(
    db: Database,
    data_dir: Path,
    account_id: int,
    folder: str,
    raw: bytes,
    *,
    uid: int | None = None,
    uidvalidity: int = 0,
    flags: set[str] | None = None,
    seen_override: int | None = None,
    category_override: str | None = None,
    folder_role: str | None = None,
    internaldate: Any = None,
    claim_null_uid: bool = False,
) -> int:
    parsed = parse_raw_message(raw, internaldate=internaldate)
    now = int(time.time())
    norm_flags = {f.lower() for f in flags} if flags is not None else None
    seen = (1 if "\\seen" in norm_flags else 0) if norm_flags is not None else (int(seen_override) if seen_override is not None else 0)
    flagged = (1 if "\\flagged" in norm_flags else 0) if norm_flags is not None else 0
    category = category_override or parsed["category"]
    if not folder_role:
        folder_role = resolve_folder_role(db, account_id, folder)
    tmp_file, new_path = _write_raw(data_dir, account_id, folder, raw, uid)
    old_paths: list[str] = []

    try:
        with db.tx() as conn:
            existing = None
            if uid is not None:
                existing = conn.execute(
                    "SELECT id, raw_path, uid, category, thread_key FROM messages "
                    "WHERE account_id=? AND folder=? AND uid=?",
                    (account_id, folder, uid),
                ).fetchone()
                if existing is None and parsed["message_id"]:
                    existing = conn.execute(
                        "SELECT id, raw_path, uid, category, thread_key FROM messages "
                        "WHERE account_id=? AND folder=? AND uid IS NULL AND message_id=?",
                        (account_id, folder, parsed["message_id"]),
                    ).fetchone()
                if existing is None and claim_null_uid and not parsed["message_id"]:
                    existing = conn.execute(
                        "SELECT id, raw_path, uid, category, thread_key FROM messages "
                        "WHERE account_id=? AND folder=? AND uid IS NULL AND COALESCE(message_id,'')='' "
                        "AND subject=? AND sender_email=? AND size=?",
                        (account_id, folder, parsed["subject"], parsed["sender_email"], parsed["size"]),
                    ).fetchone()
            thread_key = resolve_thread_key(
                db,
                account_id,
                parsed,
                existing_id=int(existing["id"]) if existing is not None else None,
                existing_key=str(existing["thread_key"] or "") if existing is not None else "",
            )
            values = {
                "folder": folder,
                "folder_role": folder_role,
                "uid": uid,
                "uidvalidity": uidvalidity,
                "message_id": parsed["message_id"],
                "in_reply_to": parsed["in_reply_to"],
                "refs": parsed["refs"],
                "thread_key": thread_key,
                "subject": parsed["subject"],
                "sender_name": parsed["sender_name"],
                "sender_email": parsed["sender_email"],
                "recipients_to": json.dumps(parsed["recipients_to"], ensure_ascii=False),
                "recipients_cc": json.dumps(parsed["recipients_cc"], ensure_ascii=False),
                "date_ts": parsed["date_ts"],
                "date_raw": parsed["date_raw"],
                "snippet": parsed["snippet"],
                "body_text": parsed["body_text"],
                "body_html": parsed["body_html"],
                "body_html_images": parsed["body_html_images"],
                "has_attachments": 1 if parsed["has_attachments"] else 0,
                "attachments_json": json.dumps(parsed["attachments"], ensure_ascii=False),
                "code_value": parsed["code_value"],
                "category": category,
                "seen": seen,
                "flagged": flagged,
                "size": parsed["size"],
                "updated_at": now,
            }
            if existing is not None and category_override is None and existing["category"]:
                # 移动/规则留下的记录被远端同步接管或刷新时，保留已应用的分类
                category = str(existing["category"])
                values["category"] = category
            if existing is not None:
                old_paths.append(existing["raw_path"])
                cols = ", ".join(f"{k}=?" for k in values)
                db.execute(
                    f"UPDATE messages SET {cols}, raw_path=? WHERE id=?",
                    (*values.values(), new_path, existing["id"]),
                )
                msg_id = int(existing["id"])
            else:
                cols = ["account_id", "raw_path", "created_at", *values.keys()]
                params = [account_id, new_path, now, *values.values()]
                placeholders = ", ".join("?" for _ in cols)
                cur = db.execute(
                    f"INSERT INTO messages({', '.join(cols)}) VALUES({placeholders})", params
                )
                msg_id = int(cur.lastrowid)
            _sync_attachment_rows(db, msg_id, parsed["attachments"])
            db.execute("DELETE FROM message_refs WHERE msg_id=?", (msg_id,))
            ref_rows = rows_for_message(
                account_id, msg_id, parsed.get("message_id", ""),
                parsed.get("refs", ""), parsed.get("in_reply_to", ""),
            )
            if ref_rows:
                db.executemany(
                    "INSERT OR IGNORE INTO message_refs(account_id, kind, ref, msg_id) VALUES(?,?,?,?)",
                    ref_rows,
                )
            _upsert_message_meta(db, msg_id, parsed, now)
            os.replace(tmp_file, raw_abs(data_dir, new_path))
    except Exception:
        try:
            tmp_file.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    for p in old_paths:
        if p and p != new_path:
            _remove_raw(data_dir, p, db)
    return msg_id
