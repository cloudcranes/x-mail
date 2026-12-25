#!/usr/bin/env python3
"""离线后端基准：生成临时数据库，测 overview/list/search/detail/contacts/bulk。

用法:
  python scripts/bench_backend.py --messages 10000 --accounts 9
  python scripts/bench_backend.py --messages 10000 --out bench-results/baseline-10k.json

不写 pytest 计时断言；结果只用于优化前后对比。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from xmail.config import Config  # noqa: E402
from xmail.db import Database  # noqa: E402
from xmail.service import MailService  # noqa: E402


def _thread_key(i: int) -> str:
    return hashlib.sha1(f"bench-thread-{i // 3}".encode()).hexdigest()[:24]


def _seed(db: Database, accounts: int, messages: int) -> dict[str, Any]:
    now = int(time.time())
    base_ts = now - 1000
    large_every = 20
    large_size = 100_000

    with db.tx() as conn:
        account_ids: list[int] = []
        for a in range(accounts):
            cur = conn.execute(
                "INSERT INTO accounts(email, display_name, provider, color, auth_type, secret_enc, "
                "imap_host, imap_port, imap_security, smtp_host, smtp_port, smtp_security, username, enabled, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f"bench{a}@example.com", f"Bench {a}", "custom", "#3d6b5c", "password", "",
                    "imap.example.com", 993, "ssl", "smtp.example.com", 465, "ssl", f"bench{a}@example.com", 1, now,
                ),
            )
            aid = int(cur.lastrowid)
            account_ids.append(aid)
            for name, role in (("INBOX", "inbox"), ("Sent", "sent"), ("Archive", "archive"), ("Trash", "trash")):
                conn.execute(
                    "INSERT INTO account_folders(account_id, name, role, delimiter, synced, updated_at) VALUES(?,?,?,?,?,?)",
                    (aid, name, role, "/", 1, now),
                )

        rows: list[tuple[Any, ...]] = []
        labels: list[tuple[int, int, int]] = []
        for i in range(messages):
            aid = account_ids[i % accounts]
            large = (i % large_every == 0)
            body_len = large_size if large else 1200
            filler = ("性能优化测试正文 alpha " * (body_len // 24))[:body_len]
            subject = f"Bench message {i}"
            sender = f"sender{i % 500}@example.com"
            recipients = json.dumps([{"name": "Bench", "email": f"to{i % 300}@example.com"}], ensure_ascii=False)
            rows.append((
                aid, "INBOX", "inbox", i + 1, 100, f"<bench-{i}@example.com>", "", "", _thread_key(i),
                subject, "Bench Sender", sender, recipients, "[]", base_ts - i,
                "Wed, 01 Jan 2025 00:00:00 +0000", filler[:120], filler, filler if large else "",
                "", (1 if i % 11 == 0 else 0), "[]", "", ("important" if i % 7 else "promo"),
                (1 if i % 5 else 0), (1 if i % 13 == 0 else 0),
                len(filler), "", now, now,
            ))
            if i % 10 == 0:
                labels.append((i + 1, (i % 10) + 1, now))

        conn.executemany(
            "INSERT INTO messages(account_id, folder, folder_role, uid, uidvalidity, message_id, in_reply_to, refs, "
            "thread_key, subject, sender_name, sender_email, recipients_to, recipients_cc, date_ts, date_raw, snippet, "
            "body_text, body_html, body_html_images, has_attachments, attachments_json, code_value, category, seen, "
            "flagged, size, raw_path, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )

        for lid in range(1, 21):
            conn.execute(
                "INSERT INTO labels(name, name_folded, color, created_at, updated_at) VALUES(?,?,?,?,?)",
                (f"Bench label {lid}", f"bench label {lid}", "#5d7a6c", now, now),
            )
        conn.executemany(
            "INSERT OR IGNORE INTO message_labels(message_id, label_id, created_at) VALUES(?,?,?)",
            labels,
        )
        for vid in range(1, 21):
            conn.execute(
                "INSERT INTO views(name, icon, filters_json, sort, group_by, position, scope, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    f"Bench view {vid}", "filter",
                    json.dumps({"filters": [{"field": "label", "op": "eq", "value": (vid % 20) + 1}], "match": "all"}),
                    "date", "thread", vid, "inbox", now, now,
                ),
            )
    return {"accounts": account_ids, "messages": messages, "large_ids": list(range(1, messages + 1, large_every))}


def _measure(fn: Callable[[], Any], *, iterations: int = 3) -> dict[str, Any]:
    fn()  # warmup
    times: list[float] = []
    last: Any = None
    for _ in range(iterations):
        start = time.perf_counter()
        last = fn()
        times.append((time.perf_counter() - start) * 1000.0)
    times.sort()
    p95 = times[min(len(times) - 1, int(round(0.95 * (len(times) - 1))))]
    return {
        "p50_ms": round(statistics.median(times), 3),
        "p95_ms": round(p95, 3),
        "min_ms": round(times[0], 3),
        "max_ms": round(times[-1], 3),
        "iterations": iterations,
        "result_bytes": len(json.dumps(last, ensure_ascii=False, default=str).encode("utf-8")) if last is not None else 0,
    }


def _measure_with_sql(svc: MailService, fn: Callable[[], Any], *, iterations: int = 3) -> dict[str, Any]:
    statements: list[str] = []
    conn = svc.db.conn()

    def trace(sql: str) -> None:
        statements.append(sql)

    conn.set_trace_callback(trace)
    try:
        out = _measure(fn, iterations=iterations)
    finally:
        conn.set_trace_callback(None)
    out["sql_statements"] = len(statements)
    out["sql_unique"] = len(set(statements))
    return out


def run(messages: int, accounts: int, iterations: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="xmail-bench-") as tmp:
        data_dir = Path(tmp) / "data"
        db = Database(data_dir / "xmail.db")
        info = _seed(db, accounts, messages)
        db.execute("ANALYZE")
        db.close()

        cfg = Config(
            data_dir=data_dir,
            demo=False,
            sync_on_start=False,
            idle_enabled=False,
            root=ROOT,
        )
        t0 = time.perf_counter()
        svc = MailService(cfg)
        init_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        svc.clock = lambda: int(time.time())

        results: dict[str, Any] = {
            "messages": messages,
            "accounts": accounts,
            "db_bytes": (data_dir / "xmail.db").stat().st_size,
            "init_ms": init_ms,
            "search": svc.search.status_public(),
        }

        results["overview"] = _measure_with_sql(svc, lambda: svc.overview(), iterations=iterations)
        results["list_threaded"] = _measure_with_sql(
            svc, lambda: svc.list_messages({"view": "inbox", "limit": "50", "threads": "1"}), iterations=iterations,
        )
        results["list_unthreaded"] = _measure_with_sql(
            svc, lambda: svc.list_messages({"view": "inbox", "limit": "50", "threads": "0"}), iterations=iterations,
        )
        results["search"] = _measure_with_sql(
            svc, lambda: svc.list_messages({"view": "inbox", "q": "alpha", "limit": "50", "threads": "0"}), iterations=iterations,
        )

        large_id = info["large_ids"][0] if info["large_ids"] else 1
        clear_cache = getattr(svc, "clear_render_cache", None)
        if callable(clear_cache):
            clear_cache()
        cold = _measure_with_sql(svc, lambda: svc.get_message(large_id, compact=True), iterations=1)
        warm = _measure_with_sql(svc, lambda: svc.get_message(large_id, compact=True), iterations=iterations)
        results["detail_cold"] = cold
        results["detail_warm"] = warm

        svc._contacts_cache = None
        results["contacts"] = _measure_with_sql(svc, lambda: svc.contacts("a", 8), iterations=iterations)

        # 取 200 封本地邮件测批量动作（避免触发 IMAP）。
        local_ids = [int(r["id"]) for r in svc.db.query("SELECT id FROM messages ORDER BY id LIMIT 200")]
        if local_ids:
            svc.db.executemany("UPDATE messages SET uid=NULL WHERE id=?", [(i,) for i in local_ids])
            results["bulk_local"] = _measure_with_sql(
                svc, lambda: svc.bulk_action(local_ids, "star"), iterations=1,
            )
        svc.db.close()
        return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--messages", type=int, default=10_000)
    parser.add_argument("--accounts", type=int, default=9)
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    result = run(max(1, args.messages), max(1, args.accounts), max(1, args.iterations))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"saved {out}")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
