"""邮件落库：解析、原始邮件保存、去重。"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any

from .db import Database
from .parser import parse_raw_message, thread_key_for


def _folder_key(folder: str) -> str:
    return hashlib.sha1(folder.encode("utf-8")).hexdigest()[:10]


def raw_abs(data_dir: Path, rel_path: str) -> Path:
    return Path(data_dir) / rel_path


def _write_raw(data_dir: Path, account_id: int, folder: str, raw: bytes, uid: int | None) -> str:
    d = Path(data_dir) / "mail" / str(account_id)
    d.mkdir(parents=True, exist_ok=True)
    name = f"{_folder_key(folder)}-{uid}.eml" if uid is not None else f"local-{uuid.uuid4().hex}.eml"
    path = d / name
    path.write_bytes(raw)
    return f"mail/{account_id}/{name}"


def _remove_raw(data_dir: Path, rel_path: str) -> None:
    if not rel_path:
        return
    try:
        p = raw_abs(data_dir, rel_path)
        if p.is_file():
            p.unlink()
    except OSError:
        pass


def delete_folder_messages(db: Database, data_dir: Path, account_id: int, folder: str) -> None:
    rows = db.query("SELECT id, raw_path FROM messages WHERE account_id=? AND folder=?", (account_id, folder))
    for row in rows:
        _remove_raw(data_dir, row["raw_path"])
    db.execute("DELETE FROM messages WHERE account_id=? AND folder=?", (account_id, folder))


def delete_message_rows(db: Database, data_dir: Path, rows: list[Any]) -> int:
    for row in rows:
        _remove_raw(data_dir, row["raw_path"] or "")
    if rows:
        db.executemany("DELETE FROM messages WHERE id=?", [(int(r["id"]),) for r in rows])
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
) -> int:
    parsed = parse_raw_message(raw)
    now = int(time.time())
    norm_flags = {f.lower() for f in flags} if flags is not None else None
    seen = (1 if "\\seen" in norm_flags else 0) if norm_flags is not None else (int(seen_override) if seen_override is not None else 0)
    flagged = (1 if "\\flagged" in norm_flags else 0) if norm_flags is not None else 0
    category = category_override or parsed["category"]
    if not folder_role:
        folder_role = resolve_folder_role(db, account_id, folder)
    values = {
        "folder": folder,
        "folder_role": folder_role,
        "uid": uid,
        "uidvalidity": uidvalidity,
        "message_id": parsed["message_id"],
        "in_reply_to": parsed["in_reply_to"],
        "refs": parsed["refs"],
        "thread_key": thread_key_for(
            account_id, parsed["subject"], parsed["message_id"], parsed["date_ts"], parsed["sender_email"]
        ),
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
    new_path = _write_raw(data_dir, account_id, folder, raw, uid)
    old_paths: list[str] = []

    existing = None
    if uid is not None:
        existing = db.query_one(
            "SELECT id, raw_path, uid, category FROM messages WHERE account_id=? AND folder=? AND uid=?",
            (account_id, folder, uid),
        )
        if existing is None and parsed["message_id"]:
            existing = db.query_one(
                "SELECT id, raw_path, uid, category FROM messages WHERE account_id=? AND folder=? AND uid IS NULL AND message_id=?",
                (account_id, folder, parsed["message_id"]),
            )
    if existing is not None and category_override is None and existing["category"]:
        # 移动/规则留下的记录被远端同步接管或刷新时，保留已应用的分类
        category = str(existing["category"])
        values["category"] = category
    try:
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
            cur = db.execute(f"INSERT INTO messages({', '.join(cols)}) VALUES({placeholders})", params)
            msg_id = int(cur.lastrowid)
    except Exception:
        _remove_raw(data_dir, new_path)
        raise
    for p in old_paths:
        if p and p != new_path:
            _remove_raw(data_dir, p)
    return msg_id
