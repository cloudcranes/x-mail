"""邮件元数据（Reply-To / 退订头）读取与旧邮件懒解析。"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .db import Database
from .parser import parse_raw_message


def empty_unsubscribe() -> dict[str, Any]:
    return {"mailto": [], "links": [], "one_click": False, "one_click_url": ""}


def normalize_unsubscribe(raw: Any) -> dict[str, Any]:
    out = empty_unsubscribe()
    if not isinstance(raw, dict):
        return out
    mailto = raw.get("mailto")
    if isinstance(mailto, list):
        for item in mailto[:20]:
            if isinstance(item, dict) and item.get("address"):
                out["mailto"].append({"url": str(item.get("url") or "")[:2000], "address": str(item["address"])[:320]})
    links = raw.get("links")
    if isinstance(links, list):
        for item in links[:10]:
            if isinstance(item, str) and item.lower().startswith(("http://", "https://")):
                out["links"].append(item[:2000])
    out["one_click"] = bool(raw.get("one_click")) and bool(raw.get("one_click_url"))
    out["one_click_url"] = str(raw.get("one_click_url") or "")[:2000] if out["one_click"] else ""
    return out


def _upsert_meta(db: Database, message_id: int, reply_to: list[Any], unsubscribe: dict[str, Any], now: int) -> None:
    db.execute(
        "INSERT INTO message_meta(message_id, reply_to_json, unsubscribe_json, created_at, updated_at) "
        "VALUES(?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET "
        "reply_to_json=excluded.reply_to_json, unsubscribe_json=excluded.unsubscribe_json, "
        "updated_at=excluded.updated_at",
        (
            int(message_id),
            json.dumps(reply_to or [], ensure_ascii=False),
            json.dumps(unsubscribe or {}, ensure_ascii=False),
            now,
            now,
        ),
    )


def message_meta(db: Database, data_dir: Path, row: Any) -> dict[str, Any]:
    """返回 {reply_to, unsubscribe}；旧邮件首次访问时从原始 .eml 解析并落库。"""
    message_id = int(row["id"])
    meta = db.query_one("SELECT * FROM message_meta WHERE message_id=?", (message_id,))
    if meta is not None:
        try:
            reply_to = json.loads(meta["reply_to_json"] or "[]")
        except Exception:  # noqa: BLE001
            reply_to = []
        try:
            unsubscribe = json.loads(meta["unsubscribe_json"] or "{}")
        except Exception:  # noqa: BLE001
            unsubscribe = {}
        return {
            "reply_to": reply_to if isinstance(reply_to, list) else [],
            "unsubscribe": normalize_unsubscribe(unsubscribe),
        }
    reply_to: list[Any] = []
    unsubscribe = empty_unsubscribe()
    raw_path = str(row["raw_path"] or "") if "raw_path" in row.keys() else ""
    if raw_path:
        path = Path(data_dir) / raw_path
        if path.is_file():
            try:
                parsed = parse_raw_message(path.read_bytes())
                reply_to = parsed.get("reply_to") or []
                unsubscribe = normalize_unsubscribe(parsed.get("unsubscribe") or {})
            except Exception:  # noqa: BLE001
                pass
    try:
        _upsert_meta(db, message_id, reply_to, unsubscribe, int(time.time()))
    except Exception:  # noqa: BLE001
        pass
    return {"reply_to": reply_to, "unsubscribe": unsubscribe}
