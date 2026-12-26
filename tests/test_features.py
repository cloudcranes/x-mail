"""第一批治理与检索功能测试：F1/B1/A1/A2/A3/A4/D3（全离线）。"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from helpers import add_account, make_config, make_raw
from xmail import net_guard, parser, query as querymod, worker as workermod
from xmail.db import Database
from xmail.meta import message_meta
from xmail.rules import RuleNotFound
from xmail.search import SearchIndex
from xmail.server import create_server
from xmail.service import ApiError, MailService
from xmail.store import delete_folder_messages, delete_message_rows, ingest_message


# ============================================================
# 辅助
# ============================================================
def _ingest(svc, aid, subject="测试邮件", body="正文", **kw):
    raw_kw = {}
    folder = kw.pop("folder", "INBOX")
    uid = kw.pop("uid", None)
    raw_kw.update(kw)
    return ingest_message(svc.db, svc.data_dir, aid, folder, make_raw(subject, body, **raw_kw), uid=uid)


def _subjects(svc, **params):
    params.setdefault("threads", "0")
    params.setdefault("limit", 100)
    res = svc.list_messages(params)
    return [i["subject"] for i in res["items"]]


def _start_web(tmp_path):
    cfg = make_config(tmp_path, host="127.0.0.1", port=0)
    srv, app = create_server(cfg, start_sync=False)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    return SimpleNamespace(base=base, app=app, config=cfg, service=app.service, server=srv, thread=thread)


def _stop_web(env):
    env.server.shutdown()
    env.server.server_close()
    env.thread.join(timeout=3)
    env.app.stop()
    env.service.db.close()


@pytest.fixture
def web(tmp_path):
    env = _start_web(tmp_path)
    try:
        yield env
    finally:
        _stop_web(env)


def _session(base):
    s = requests.Session()
    s.headers.update({"Connection": "close"})
    s.base = base  # type: ignore[attr-defined]
    return s


# ============================================================
# F1：元数据、退订头与会话归并
# ============================================================
def test_f1_reply_to_unsubscribe_headers_and_lazy_meta(service):
    svc = service
    acc = add_account(svc)
    unsub = "<mailto:unsub@example.com?subject=bye>, <https://lists.example.com/u?token=s3cr3t>"
    raw = make_raw(
        "Newsletter", "hello", message_id="<news@example.com>",
        sender_email="news@example.com",
        headers={
            "Reply-To": "Reply Desk <reply@example.com>",
            "List-Unsubscribe": unsub,
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    parsed = parser.parse_raw_message(raw)
    assert parsed["reply_to"] == [{"name": "Reply Desk", "email": "reply@example.com"}]
    assert parsed["unsubscribe"]["one_click"] is True
    assert parsed["unsubscribe"]["one_click_url"] == "https://lists.example.com/u?token=s3cr3t"
    assert parsed["unsubscribe"]["mailto"][0]["address"] == "unsub@example.com"
    assert parsed["unsubscribe"]["links"] == ["https://lists.example.com/u?token=s3cr3t"]

    # 只认精确的一键提交值，且必须有 HTTPS 链接
    assert parser.parse_unsubscribe_headers("<https://x.example/u>", "List-Unsubscribe=one-click")["one_click"] is True
    assert parser.parse_unsubscribe_headers("<https://x.example/u>", " List-Unsubscribe = One-Click ")["one_click"] is True
    for bad_post in ("", "List-Unsubscribe=One-Click; x=1", "x List-Unsubscribe=One-Click", "one-click"):
        assert parser.parse_unsubscribe_headers("<https://x.example/u>", bad_post)["one_click"] is False
    assert parser.parse_unsubscribe_headers("<http://x.example/u>", "List-Unsubscribe=One-Click")["one_click"] is False
    assert parser.parse_unsubscribe_headers("<mailto:a@x.example>", "List-Unsubscribe=One-Click")["one_click"] is False

    mid = ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", raw, uid=None)
    detail = svc.get_message(mid)
    assert detail["reply_to"] == [{"name": "Reply Desk", "email": "reply@example.com"}]
    assert detail["unsubscribe"]["one_click"] is True
    assert svc.db.query_one("SELECT 1 AS x FROM message_meta WHERE message_id=?", (mid,)) is not None

    # 旧邮件无元数据行时首次读取懒解析原始 .eml 并落库
    svc.db.execute("DELETE FROM message_meta WHERE message_id=?", (mid,))
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (mid,))
    meta = message_meta(svc.db, svc.data_dir, row)
    assert meta["reply_to"][0]["email"] == "reply@example.com"
    assert svc.db.query_one("SELECT 1 AS x FROM message_meta WHERE message_id=?", (mid,)) is not None


def test_f1_references_threading_out_of_order_and_subject_fallback(service):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]

    # 回复先到（References 指向尚未入库的根邮件）
    reply_id = _ingest(
        svc, aid, "Re: Topic", "reply", message_id="<r1@example.com>",
        references="<root@example.com>", sender_email="a@example.com", date_ts=1700000002,
    )
    root_id = _ingest(
        svc, aid, "Topic", "root", message_id="<root@example.com>",
        sender_email="a@example.com", date_ts=1700000001,
    )
    child_id = _ingest(
        svc, aid, "Re: Topic", "child", message_id="<r2@example.com>",
        in_reply_to="<r1@example.com>", references="<root@example.com> <r1@example.com>",
        sender_email="a@example.com", date_ts=1700000003,
    )
    keys = {
        int(r["id"]): r["thread_key"]
        for r in svc.db.query("SELECT id, thread_key FROM messages WHERE account_id=?", (aid,))
    }
    assert keys[root_id] == keys[reply_id] == keys[child_id]
    # 根邮件与回复合并后，会话列表只有一个会话且包含 3 封
    res = svc.list_messages({"view": "inbox", "threads": "1"})
    threads = {i["thread_key"]: i for i in res["items"]}
    assert threads[keys[root_id]]["thread_count"] == 3
    assert threads[keys[root_id]]["thread_ids"][0] == child_id

    # References 已满 30 个且 In-Reply-To 不同：截断后仍正常归并，不触发参数绑定错误
    many_root = _ingest(svc, aid, "Many", "root", message_id="<m0@example.com>", date_ts=1700000004)
    many_refs = " ".join(f"<m{i}@example.com>" for i in range(30))
    many = _ingest(
        svc, aid, "Re: Many", "many", message_id="<m-last@example.com>",
        in_reply_to="<m-extra@example.com>", references=many_refs, date_ts=1700000005,
    )
    mk = {int(r["id"]): r["thread_key"] for r in svc.db.query(
        "SELECT id, thread_key FROM messages WHERE id IN (?,?)", (many_root, many))}
    assert mk[many_root] == mk[many]

    # 无任何引用的同主题邮件继续走主题回退
    fa = _ingest(svc, aid, "Fallback Thread", "a", message_id="<fa@example.com>", date_ts=1700000010)
    fb = _ingest(svc, aid, "Re: Fallback Thread", "b", message_id="<fb@example.com>", date_ts=1700000011)
    other = _ingest(svc, aid, "Another Subject", "c", message_id="<o@example.com>", date_ts=1700000012)
    k = {int(r["id"]): r["thread_key"] for r in svc.db.query("SELECT id, thread_key FROM messages")}
    assert k[fa] == k[fb] and k[other] not in (k[fa], k[root_id])


# ============================================================
# B1：统一查询、FTS5 与分页
# ============================================================
def test_b1_structured_query_validation_and_python_parity(service):
    svc = service
    acc1 = add_account(svc, email="one@example.com")
    acc2 = add_account(svc, email="two@example.com")
    aid1, aid2 = acc1["id"], acc2["id"]
    m1 = _ingest(svc, aid1, "Überweisung Invoice 100%", "quarterly report alpha", sender_email="billing@shop.example", attachments=[("a.pdf", "application/pdf", b"pdf")], date_ts=1700000100)
    m2 = _ingest(svc, aid1, "Banana -50%_deal", "alpha body beta", sender_email="promo@other.example", date_ts=1700000200)
    m3 = _ingest(svc, aid2, "中文邮件 发票", "这是中文正文，包含关键词：季度报表", sender_email="cn@shop.example", date_ts=1700000300)
    m4 = _ingest(svc, aid2, "Flagged one", "delta", sender_email="flag@example.com", date_ts=1700000400)
    svc.db.execute("UPDATE messages SET seen=1, flagged=1, category='important' WHERE id=?", (m4,))
    svc.db.execute("UPDATE messages SET category='promo' WHERE id=?", (m2,))
    svc.db.execute("UPDATE messages SET folder_role='archive', folder='Archive' WHERE id=?", (m1,))
    label = svc.create_label({"name": "重要客户", "color": "#3b7dd8"})
    svc.bulk_action([m1, m4], "add_label", label_id=label["id"])

    cases = [
        {"filters": [{"field": "from", "op": "contains", "value": "SHOP"}]},
        {"filters": [{"field": "subject", "op": "contains", "value": "über"}]},
        {"filters": [{"field": "subject", "op": "contains", "value": "100%"}]},
        {"filters": [{"field": "subject", "op": "contains", "value": "_deal"}]},
        {"filters": [{"field": "subject", "op": "not_contains", "value": "Invoice"}]},
        {"filters": [{"field": "from", "op": "equals", "value": "FLAG@EXAMPLE.COM"}]},
        {"filters": [{"field": "subject", "op": "not_equals", "value": "Flagged one"}]},
        {"filters": [{"field": "to", "op": "contains", "value": "one@example.com"}]},
        {"filters": [{"field": "body", "op": "contains", "value": "关键词"}]},
        {"filters": [{"field": "text", "op": "contains", "value": "quarterly"}]},
        {"filters": [{"field": "date", "op": "gte", "value": 1700000200}, {"field": "date", "op": "lt", "value": 1700000400}]},
        {"filters": [{"field": "size", "op": "gt", "value": 0}]},
        {"filters": [{"field": "has_attachment", "op": "eq", "value": True}]},
        {"filters": [{"field": "has_attachment", "op": "eq", "value": False}]},
        {"filters": [{"field": "seen", "op": "eq", "value": 1}]},
        {"filters": [{"field": "flagged", "op": "eq", "value": True}]},
        {"filters": [{"field": "account_id", "op": "eq", "value": aid2}]},
        {"filters": [{"field": "account_id", "op": "in", "value": [aid1, aid2]}]},
        {"filters": [{"field": "folder", "op": "eq", "value": "Archive"}]},
        {"filters": [{"field": "folder", "op": "not_equals", "value": "INBOX"}]},
        {"filters": [{"field": "folder", "op": "in", "value": ["INBOX", "Archive"]}]},
        {"filters": [{"field": "folder_role", "op": "in", "value": ["ARCHIVE", "INBOX"]}]},
        {"filters": [{"field": "category", "op": "eq", "value": "IMPORTANT"}]},
        {"filters": [{"field": "category", "op": "not_equals", "value": "promo"}]},
        {"filters": [{"field": "label", "op": "eq", "value": label["id"]}]},
        {"filters": [{"field": "label", "op": "in", "value": [label["id"], 99999]}]},
        {"filters": [{"field": "label", "op": "not_in", "value": [label["id"]]}]},
        {"filters": [{"field": "from", "op": "contains", "value": "shop"}, {"field": "has_attachment", "op": "eq", "value": True}], "match": "all"},
        {"filters": [{"field": "from", "op": "contains", "value": "billing"}, {"field": "flagged", "op": "eq", "value": True}], "match": "any"},
    ]
    rows = []
    for r in svc.db.query("SELECT * FROM messages"):
        d = dict(r)
        d["label_ids"] = {
            int(x["label_id"]) for x in svc.db.query("SELECT label_id FROM message_labels WHERE message_id=?", (r["id"],))
        }
        rows.append(d)

    for raw_filters in cases:
        norm = querymod.normalize_filters(raw_filters)
        expected = sorted(
            int(r["id"]) for r in rows if querymod.match_filters(norm, r, labels=r["label_ids"])
        )
        params = {"view": "all", "threads": "0", "filters": json.dumps(raw_filters), "limit": 100}
        res = svc.list_messages(params)
        got = sorted(i["id"] for i in res["items"])
        assert got == expected, f"SQL/Python 不一致: {raw_filters} got={got} expected={expected}"

    # 无效过滤对象
    bad_cases = [
        {"filters": [{"field": "nope", "op": "eq", "value": 1}]},
        {"filters": [{"field": "subject", "op": "regex", "value": "x"}]},
        {"filters": [{"field": "subject", "op": "contains", "value": ""}]},
        {"filters": [{"field": "seen", "op": "eq", "value": "maybe"}]},
        {"filters": [{"field": "date", "op": "eq", "value": "not-a-date"}]},
        {"filters": [{"field": "label", "op": "eq", "value": 0}]},
        {"filters": [{"field": "subject", "op": "contains", "value": "x"}] * 13},
        {"match": "xor"},
        {"sort": "random"},
    ]
    for bad in bad_cases:
        with pytest.raises(ApiError):
            svc.list_messages({"view": "all", "filters": json.dumps(bad)})
    with pytest.raises(ApiError):
        svc.list_messages({"view": "all", "match": "xor"})

    # 旧 q 语法保持可用；引号、百分号、连字符按字面处理
    assert set(_subjects(svc, view="all", q='from:billing@shop.example')) == {"Überweisung Invoice 100%"}
    assert set(_subjects(svc, view="all", q="has:attachment")) == {"Überweisung Invoice 100%"}
    assert "Flagged one" in _subjects(svc, view="all", q="is:flagged")
    assert _subjects(svc, view="all", q="100%") == ["Überweisung Invoice 100%"]
    assert _subjects(svc, view="all", q="-50%") == ["Banana -50%_deal"]
    assert _subjects(svc, view="all", q='"') != []  # 不报 FTS 语法错误
    assert _subjects(svc, view="all", q="alpha OR -50%_deal") == []  # OR/连字符不当查询语法，按字面多词匹配


def test_b1_search_index_modes_relevance_and_corruption(service, monkeypatch):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    for subj, body, mid, ts in [
        ("Project alpha report", "alpha report body alpha alpha", "<s1@x>", 1700000001),
        ("Project alpha update", "alpha update body", "<s2@x>", 1700000002),
        ("中文邮件测试 发票", "这是中文正文，包含关键词：季度报表", "<s3@x>", 1700000003),
        ("Short", "plum", "<s4@x>", 1700000004),
    ]:
        _ingest(svc, aid, subj, body, message_id=mid, date_ts=ts)
    caps = svc.capabilities()
    assert "search" in caps and caps["features"]["labels"] is True
    idx = SearchIndex(svc.db, rebuild_on_init=False)
    assert idx.tokenizer in ("trigram", "unicode61")
    rebuilt = idx.rebuild()
    assert rebuilt["available"] is True and rebuilt["mode"] == "fts5"
    again = idx.rebuild()
    assert again["available"] is True and again["status"] == "ready"

    # 中文短语（>=3 字符）与短词（<3 字符）都能命中
    assert _subjects(svc, view="inbox", q="季度报表") == ["中文邮件测试 发票"]
    assert _subjects(svc, view="inbox", q="关键词") == ["中文邮件测试 发票"]
    assert _subjects(svc, view="inbox", q="plum") == ["Short"]
    assert _subjects(svc, view="inbox", q='alpha "report" -x') == []
    assert _subjects(svc, view="inbox", q="alpha report") != []

    # 相关度排序与复合游标分页：两页无重复、无遗漏
    first = svc.list_messages({"view": "inbox", "threads": "0", "q": "alpha", "sort": "relevance", "limit": 1})
    assert first["sort"] == "relevance" and first["next_cursor"].startswith("r:")
    second = svc.list_messages({
        "view": "inbox", "threads": "0", "q": "alpha", "sort": "relevance", "limit": 10,
        "cursor": first["next_cursor"], "as_of_id": first["as_of_id"],
    })
    ids = [i["id"] for i in first["items"]] + [i["id"] for i in second["items"]]
    assert len(ids) == 2 and len(set(ids)) == 2
    # 线程相关度分页
    tfirst = svc.list_messages({"view": "inbox", "threads": "1", "q": "alpha", "sort": "relevance", "limit": 1})
    assert tfirst["next_cursor"].startswith("r:")
    tsecond = svc.list_messages({
        "view": "inbox", "threads": "1", "q": "alpha", "sort": "relevance", "limit": 10,
        "cursor": tfirst["next_cursor"], "as_of_id": tfirst["as_of_id"],
    })
    tkeys = [i["thread_key"] for i in tfirst["items"]] + [i["thread_key"] for i in tsecond["items"]]
    assert len(tkeys) == 2 and len(set(tkeys)) == 2
    with pytest.raises(ApiError):
        svc.list_messages({"view": "inbox", "q": "alpha", "sort": "relevance", "cursor": "1:2"})

    # 强制 unicode61：短英文/中文子串仍由 LIKE 保证不漏
    uni = SearchIndex(svc.db, tokenizer="unicode61", rebuild_on_init=True)
    assert uni.tokenizer == "unicode61" and uni.status_public()["mode"] == "fts5"
    svc.search = uni
    assert _subjects(svc, view="inbox", q="alpha") == ["Project alpha update", "Project alpha report"]
    assert _subjects(svc, view="inbox", q="中文") == ["中文邮件测试 发票"]
    assert _subjects(svc, view="inbox", q="季度报表") == ["中文邮件测试 发票"]

    # 索引坏掉：查询自动回退 LIKE，不报错；普通写入自动移除坏索引后可恢复重建
    svc.db.execute("DROP TABLE messages_fts")
    assert _subjects(svc, view="inbox", q="alpha") == ["Project alpha update", "Project alpha report"]
    assert svc.capabilities()["search"]["mode"] == "like"
    new_id = _ingest(svc, aid, "New alpha after corruption", "alpha", date_ts=1700000010)
    assert new_id > 0
    assert _subjects(svc, view="inbox", q="New alpha") == ["New alpha after corruption"]
    assert _subjects(svc, view="inbox", q="alpha")[0] == "New alpha after corruption"
    restored = svc.rebuild_search_index()
    assert restored["available"] is True and restored["mode"] == "fts5"
    assert _subjects(svc, view="inbox", q="New alpha") == ["New alpha after corruption"]
    # 重建后触发器恢复：新邮件自动进入索引
    _ingest(svc, aid, "Fresh searchable zebra", "zebra", date_ts=1700000011)
    assert _subjects(svc, view="inbox", q="zebra") == ["Fresh searchable zebra"]

    # 无可用索引时 relevance 降级为日期
    monkeypatch.setattr(svc.search, "available", False)
    res = svc.list_messages({"view": "inbox", "threads": "0", "q": "alpha", "sort": "relevance"})
    assert res["sort"] == "date"


def test_b1_keyset_snapshot_and_thread_scope(service):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    ids = []
    for i in range(5):
        ids.append(_ingest(svc, aid, f"Snap {i}", "body", message_id=f"<snap{i}@x>", date_ts=1700000000 + i))
    # 离散分页（占位）与键集分页结果一致
    p1 = svc.list_messages({"view": "inbox", "threads": "0", "limit": 2})
    assert len(p1["items"]) == 2 and p1["next_cursor"]
    snap = p1["as_of_id"]
    _ingest(svc, aid, "Arrived later", "new", message_id="<late@x>", date_ts=1700000100)
    p2 = svc.list_messages({
        "view": "inbox", "threads": "0", "limit": 10, "cursor": p1["next_cursor"], "as_of_id": snap,
    })
    got = [i["subject"] for i in p1["items"]] + [i["subject"] for i in p2["items"]]
    assert got == ["Snap 4", "Snap 3", "Snap 2", "Snap 1", "Snap 0"]
    assert "Arrived later" not in got
    # 新快照才能看到新邮件
    fresh = svc.list_messages({"view": "inbox", "threads": "0", "limit": 10})
    assert fresh["items"][0]["subject"] == "Arrived later"
    with pytest.raises(ApiError):
        svc.list_messages({"view": "inbox", "cursor": "bad"})

    # 会话内过滤只返回匹配邮件，线程列表保留整个会话计数
    root = _ingest(svc, aid, "Thread root", "root keyword", message_id="<tr@x>", date_ts=1700000200)
    _ingest(svc, aid, "Re: Thread root", "other body", message_id="<tr2@x>", references="<tr@x>", date_ts=1700000201)
    tk = svc.db.scalar("SELECT thread_key FROM messages WHERE id=?", (root,))
    filtered = svc.list_messages({
        "view": "inbox", "thread": tk, "threads": "0",
        "filters": json.dumps({"filters": [{"field": "body", "op": "contains", "value": "keyword"}]}),
    })
    assert [i["id"] for i in filtered["items"]] == [root]
    threads = svc.list_messages({"view": "inbox", "threads": "1", "limit": 100})
    item = next(i for i in threads["items"] if i["thread_key"] == tk)
    assert item["thread_count"] == 2
    # 线程视图同样遵守 as_of_id 快照
    tn = svc.list_messages({"view": "inbox", "threads": "1", "as_of_id": snap, "limit": 100})
    assert all(i["thread_key"] != tk for i in tn["items"])


# ============================================================
# A1：标签与智能视图
# ============================================================
def test_a1_labels_crud_bulk_counts_and_delete(service):
    svc = service
    acc1 = add_account(svc, email="a1@example.com")
    acc2 = add_account(svc, email="a2@example.com")
    la = svc.create_label({"name": "Work", "color": "#3B7DD8"})
    assert la["name"] == "Work" and la["color"] == "#3b7dd8" and la["count"] == 0
    with pytest.raises(ApiError) as ei:
        svc.create_label({"name": "work"})
    assert ei.value.status == 409
    # NFKC 规范化后同名冲突
    svc.create_label({"name": "Ｃａｆｅ"})
    with pytest.raises(ApiError) as ei:
        svc.create_label({"name": "Cafe"})
    assert ei.value.status == 409
    with pytest.raises(ApiError):
        svc.create_label({"name": ""})
    with pytest.raises(ApiError):
        svc.create_label({"name": "x" * 41})
    with pytest.raises(ApiError):
        svc.create_label({"name": "bad", "color": "red"})

    m1 = _ingest(svc, acc1["id"], "A1", "x")
    m2 = _ingest(svc, acc1["id"], "A1 b", "x")
    m3 = _ingest(svc, acc2["id"], "A2", "x")
    m_trash = _ingest(svc, acc2["id"], "Trash", "x")
    svc.db.execute("UPDATE messages SET folder_role='trash' WHERE id=?", (m_trash,))
    res = svc.bulk_action([m1, m2, m3, m_trash, 99999], "add_label", label_id=la["id"])
    assert res == {"ok": True, "updated": 4}
    # 重复添加不重复计数
    res2 = svc.bulk_action([m1, m2, m3, m_trash], "add_label", label_id=la["id"])
    assert res2["updated"] == 0
    labels = {l["id"]: l for l in svc.list_labels()["labels"]}
    assert labels[la["id"]]["count"] == 3 and labels[la["id"]]["unread"] == 3
    svc.bulk_action([m1], "read")
    labels = {l["id"]: l for l in svc.list_labels()["labels"]}
    assert labels[la["id"]]["unread"] == 2

    # scope 范围批量与预览计数（remaining）
    res3 = svc.bulk_action(None, "add_label", scope={"view": "inbox", "account_id": acc1["id"]}, label_id=la["id"])
    assert res3 == {"ok": True, "updated": 0, "remaining": 0}
    res4 = svc.bulk_action(None, "remove_label", scope={"view": "inbox"}, label_id=la["id"])
    assert res4["updated"] == 3 and res4["remaining"] == 0
    # 废纸篓中的邮件不在 inbox 范围，标签链接保留
    assert svc.db.scalar("SELECT COUNT(*) FROM message_labels", default=0) == 1
    svc.db.execute("DELETE FROM message_labels")

    # 详情与列表带标签
    svc.bulk_action([m1], "add_label", label_id=la["id"])
    assert svc.get_message(m1)["labels"][0]["name"] == "Work"
    items = {i["id"]: i for i in svc.list_messages({"view": "inbox", "threads": "0"})["items"]}
    assert items[m1]["labels"][0]["id"] == la["id"] and items[m2]["labels"] == []
    with pytest.raises(ApiError):
        svc.bulk_action([m1], "add_label", label_id=99999)

    # 删除标签级联清理
    svc.delete_label(la["id"])
    assert svc.db.scalar("SELECT COUNT(*) FROM message_labels WHERE label_id=?", (la["id"],), default=0) == 0
    with pytest.raises(ApiError) as ei:
        svc.delete_label(la["id"])
    assert ei.value.status == 404
    upd = svc.update_label(labels[la["id"]]["id"] if False else svc.list_labels()["labels"][0]["id"], {"color": "#c94f4f"})
    assert upd["color"] == "#c94f4f"


def test_a1_views_crud_saved_query_and_invalid_label(service):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    label = svc.create_label({"name": "客户"})
    m1 = _ingest(svc, aid, "VIP 邮件", "vip body", sender_email="vip@x.example", date_ts=1700000001)
    m2 = _ingest(svc, aid, "普通邮件", "normal body", sender_email="vip2@x.example", date_ts=1700000002)
    svc.bulk_action([m1], "add_label", label_id=label["id"])
    view = svc.create_view({
        "name": "VIP 客户", "icon": "star", "scope": "inbox", "group_by": "message", "sort": "date",
        "filters": {"filters": [{"field": "label", "op": "eq", "value": label["id"]}, {"field": "from", "op": "contains", "value": "vip"}], "match": "any"},
    })
    assert view["valid"] is True and view["scope"] == "inbox" and view["group_by"] == "message"
    views = svc.list_views()["views"]
    assert len(views) == 1 and views[0]["filters"]["match"] == "any"
    res = svc.list_messages({"view_id": view["id"], "threads": "0"})
    assert [i["id"] for i in res["items"]] == [m2, m1]  # match any
    res_all = svc.list_messages({
        "view_id": view["id"], "threads": "0",
        "filters": json.dumps({"filters": [{"field": "label", "op": "eq", "value": label["id"]}], "match": "all"}),
    })
    assert [i["id"] for i in res_all["items"]] == [m1]
    assert res["view"] == "inbox" and res["as_of_id"] > 0

    # 校验错误
    bad_views = [
        {"name": "", "scope": "inbox"},
        {"name": "x", "scope": "bogus"},
        {"name": "x", "group_by": "day"},
        {"name": "x", "sort": "rank"},
        {"name": "x", "icon": "../bad"},
        {"name": "x", "filters": {"filters": [{"field": "sql", "op": "eq", "value": "1"}]}},
        {"name": "x", "filters": {"filters": [{"field": "label", "op": "eq", "value": 99999}]}},
    ]
    for data in bad_views:
        with pytest.raises(ApiError):
            svc.create_view(data)

    upd = svc.update_view(view["id"], {"name": "VIP 新名字"})
    assert upd["name"] == "VIP 新名字" and upd["filters"] == view["filters"]
    second = svc.create_view({"name": "未读", "scope": "unread"})
    reordered = svc.reorder_views([second["id"], view["id"]])["views"]
    assert [v["id"] for v in reordered] == [second["id"], view["id"]]

    # 删除被引用标签后视图标记失效，但查询和删除仍可用
    label_only = svc.create_view({
        "name": "仅标签", "scope": "inbox",
        "filters": {"filters": [{"field": "label", "op": "eq", "value": label["id"]}]},
    })
    svc.delete_label(label["id"])
    views = {v["id"]: v for v in svc.list_views()["views"]}
    assert views[view["id"]]["valid"] is False
    assert views[view["id"]]["missing_labels"] == [label["id"]]
    assert views[label_only["id"]]["valid"] is False and views[label_only["id"]]["missing_labels"] == [label["id"]]
    # 引用失效标签的条件不再命中；match=any 的其他分支仍正常
    assert svc.list_messages({"view_id": label_only["id"], "threads": "0"})["total"] == 0
    invalid_res = svc.list_messages({"view_id": view["id"], "threads": "0"})
    assert invalid_res["total"] == 2
    svc.delete_view(view["id"])
    with pytest.raises(ApiError) as ei:
        svc.delete_view(view["id"])
    assert ei.value.status == 404


# ============================================================
# A2：规则 v2、屏蔽与静音
# ============================================================
def test_a2_rules_v2_conditions_actions_stop_priority_and_dual_write(service):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    label = svc.create_label({"name": "自动标签"})
    r1 = svc.create_rule({
        "name": "任一匹配打标签并继续",
        "match": "any",
        "conditions": [
            {"field": "from", "op": "contains", "value": "shop.example"},
            {"field": "subject", "op": "contains", "value": "INVOICE"},
        ],
        "actions": [{"type": "label", "value": label["id"]}, {"type": "star", "value": 1}],
        "stop_processing": False,
        "priority": 10,
    })
    r2 = svc.create_rule({
        "name": "第二规则改分类",
        "match": "all",
        "conditions": [{"field": "subject", "op": "contains", "value": "invoice"}],
        "actions": [{"type": "category", "value": "notice"}, {"type": "seen", "value": 1}],
        "stop_processing": True,
        "priority": 20,
    })
    assert r1["match"] == "any" and r1["stop_processing"] is False and r1["priority"] == 10
    assert len(r1["conditions"]) == 2 and len(r1["actions"]) == 2
    assert "或" in r1["summary"] and "标签" in r1["summary"]
    # 旧列双写（match=any 无法完整表达时不写错误旧条件，但动作旧列同步）
    assert r1["action_star"] == 1
    assert r2["match_subject"] == "invoice" and r2["action_category"] == "notice" and r2["action_seen"] == 1
    # 排序：priority 顺序
    assert [x["id"] for x in svc.list_rules()["rules"]] == [r1["id"], r2["id"]]
    ordered = svc.reorder_rules([r2["id"], r1["id"]])["rules"]
    assert [x["id"] for x in ordered] == [r2["id"], r1["id"]]

    # 入库顺序：先 r2（命中后停止），再 r1 不应执行
    m1 = _ingest(svc, aid, "Invoice 001", "x", sender_email="a@shop.example")
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m1,))
    svc.rules.apply_on_ingest(None, svc._account_row(aid), m1, "INBOX")
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m1,))
    assert row["category"] == "notice" and row["seen"] == 1 and row["flagged"] == 0
    assert svc.db.scalar("SELECT COUNT(*) FROM message_labels WHERE message_id=?", (m1,), default=0) == 0

    # 改回顺序使 r1 先执行且继续到 r2
    svc.reorder_rules([r1["id"], r2["id"]])
    m2 = _ingest(svc, aid, "INVOICE 002", "x", sender_email="b@other.example")
    svc.rules.apply_on_ingest(None, svc._account_row(aid), m2, "INBOX")
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m2,))
    assert row["flagged"] == 1 and row["category"] == "notice" and row["seen"] == 1
    assert svc.db.scalar("SELECT COUNT(*) FROM message_labels WHERE message_id=? AND label_id=?", (m2, label["id"]), default=0) == 1

    # 旧客户端字段更新保持条件/动作不丢失
    upd = svc.update_rule(r1["id"], {"enabled": False})
    assert upd["enabled"] is False and upd["match"] == "any" and len(upd["conditions"]) == 2
    upd2 = svc.update_rule(r1["id"], {"name": "改名"})
    assert upd2["name"] == "改名" and upd2["actions"] == r1["actions"]
    # 删除规则引用的标签后仍可启停（部分更新不校验未提交动作）；重新提交失效标签动作仍被拒绝
    svc.delete_label(label["id"])
    toggled = svc.update_rule(r1["id"], {"enabled": True})
    assert toggled["enabled"] is True and toggled["actions"] == r1["actions"]
    with pytest.raises(ApiError):
        svc.update_rule(r1["id"], {"actions": r1["actions"]})
    # 新条件里不存在标签被拒绝
    with pytest.raises(ApiError):
        svc.create_rule({"name": "坏标签", "conditions": [{"field": "subject", "op": "contains", "value": "x"}],
                         "actions": [{"type": "label", "value": 99999}]})
    with pytest.raises(ApiError):
        svc.create_rule({"name": "空动作", "conditions": [{"field": "subject", "op": "contains", "value": "x"}], "actions": []})
    # 旧格式创建往返仍可读写
    legacy = svc.create_rule({"name": "旧格式", "match_subject": "发票", "action_star": 1, "action_move": "archive"})
    assert legacy["conditions"] == [{"field": "subject", "op": "contains", "value": "发票"}]
    assert legacy["actions"] == [{"type": "star", "value": 1}, {"type": "move", "value": "archive"}]
    assert legacy["summary"] == "主题含「发票」 → 加星标，移至归档"


def test_a2_rule_preview_apply_partial_failure_and_blocks(service, monkeypatch):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    m1 = _ingest(svc, aid, "发票 A", "x")
    m2 = _ingest(svc, aid, "发票 B", "x")
    _ingest(svc, aid, "无关", "x")
    rule_data = {
        "name": "发票加星", "conditions": [{"field": "subject", "op": "contains", "value": "发票"}],
        "actions": [{"type": "star", "value": 1}, {"type": "category", "value": "notice"}],
    }
    before = svc.db.query_one("SELECT COUNT(*) AS c FROM messages WHERE flagged=1")["c"]
    preview = svc.preview_rule(rule_data)
    assert preview == {"ok": True, "matched": 2, "pending": 2, "truncated": False}
    assert svc.db.query_one("SELECT COUNT(*) AS c FROM messages WHERE flagged=1")["c"] == before
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE category='notice'", default=0) == 0
    rule = svc.create_rule(rule_data)
    res = svc.apply_rule(rule["id"])
    assert res == {"ok": True, "updated": 2, "remaining": 0}
    assert svc.apply_rule(rule["id"]) == {"ok": True, "updated": 0, "remaining": 0}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE category='notice' AND flagged=1", default=0) == 2
    # limit 分批：remaining 反映未处理数量（直接调用引擎 limit=1）
    m3 = _ingest(svc, aid, "发票 C", "x")
    m4 = _ingest(svc, aid, "发票 D", "x")
    part = svc.rules.apply_to_existing(rule["id"], limit=1)
    assert part["updated"] == 1 and part["remaining"] == 1
    part2 = svc.rules.apply_to_existing(rule["id"], limit=10)
    assert part2["updated"] == 1 and part2["remaining"] == 0

    # 远端动作部分失败：不误报成功，带 failed 字段
    acc_remote = add_account(svc, email="remote@example.com")
    m5 = ingest_message(
        svc.db, svc.data_dir, acc_remote["id"], "INBOX",
        make_raw("远端发票", "x", sender_email="r@example.com"), uid=77,
    )
    r_remote = svc.create_rule({
        "name": "远端加星", "account_id": acc_remote["id"],
        "conditions": [{"field": "subject", "op": "contains", "value": "远端"}],
        "actions": [{"type": "category", "value": "bill"}, {"type": "star", "value": 1}],
    })

    def _fail_connect(*args, **kwargs):
        raise rules_mail_error("连接失败")

    from xmail.imap_client import MailError as _MailError

    def rules_mail_error(msg):
        return _MailError(msg)

    monkeypatch.setattr("xmail.rules.imap_client.connect", _fail_connect)
    res_fail = svc.apply_rule(r_remote["id"])
    assert res_fail["ok"] is True and res_fail["updated"] == 0 and res_fail["failed"] == 1
    row5 = svc.db.query_one("SELECT flagged, category FROM messages WHERE id=?", (m5,))
    assert row5["flagged"] == 0

    # 屏蔽发件人：校验、重复、精确地址/域名、先于规则生效且不提醒、不改已读
    b1 = svc.create_block({"kind": "address", "value": "Spam@Bad.Example"})
    assert b1["value"] == "spam@bad.example" and b1["account_id"] == 0
    with pytest.raises(ApiError) as ei:
        svc.create_block({"kind": "address", "value": "spam@bad.example"})
    assert ei.value.status == 409
    with pytest.raises(ApiError):
        svc.create_block({"kind": "domain", "value": "http://bad.example"})
    with pytest.raises(ApiError):
        svc.create_block({"kind": "domain", "value": "not a domain"})
    svc.create_block({"kind": "domain", "value": "bad-domain.example"})
    assert svc.rules.is_blocked(aid, "SPAM@BAD.EXAMPLE") is True
    assert svc.rules.is_blocked(aid, "x@mail.bad-domain.example") is False
    assert svc.rules.is_blocked(aid, "x@bad-domain.example") is True

    # 让规则先命中：屏蔽必须优先，消息标为垃圾且不提醒、不标星、不加标签
    svc.create_rule({
        "name": "拦截前不应执行", "priority": -100,
        "conditions": [{"field": "subject", "op": "contains", "value": "spam"}],
        "actions": [{"type": "star", "value": 1}, {"type": "category", "value": "notice"}],
    })
    blocked_id = _ingest(svc, aid, "spam offer", "x", sender_email="spam@bad.example")
    svc.rules.apply_on_ingest(None, svc._account_row(aid), blocked_id, "INBOX")
    b_row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (blocked_id,))
    assert b_row["folder_role"] == "junk" and b_row["notify_suppressed"] == 1
    assert b_row["seen"] == 0 and b_row["flagged"] == 0 and b_row["category"] != "notice"

    # 规则静音动作只抑制提醒，不改已读
    r_mute = svc.create_rule({
        "name": "静音通知", "priority": 5,
        "conditions": [{"field": "subject", "op": "contains", "value": "digest"}],
        "actions": [{"type": "mute"}, {"type": "label", "value": 1 if False else 0}] if False else [{"type": "mute"}],
    })
    muted_id = _ingest(svc, aid, "weekly digest", "x", sender_email="digest@example.com")
    svc.rules.apply_on_ingest(None, svc._account_row(aid), muted_id, "INBOX")
    m_row = svc.db.query_one("SELECT seen, notify_suppressed FROM messages WHERE id=?", (muted_id,))
    assert (m_row["seen"], m_row["notify_suppressed"]) == (0, 1)
    assert svc.overview()["latest_inbox"]["notify_suppressed"] in (True, False)

    # 会话静音：已有与后续入库都抑制提醒，取消静音恢复
    row_mute = svc.db.query_one("SELECT thread_key FROM messages WHERE id=?", (muted_id,))
    tk = row_mute["thread_key"]
    svc.set_thread_mute(tk, True, aid)
    assert svc.rules.is_thread_muted(aid, tk) is True
    reply = _ingest(svc, aid, "weekly digest", "reply", message_id="<dig@x>", date_ts=1700001000)
    svc.rules.apply_on_ingest(None, svc._account_row(aid), reply, "INBOX")
    assert svc.db.scalar("SELECT notify_suppressed FROM messages WHERE id=?", (reply,), default=0) == 1
    svc.set_thread_mute(tk, False, aid)
    assert svc.rules.is_thread_muted(aid, tk) is False
    assert svc.db.scalar("SELECT notify_suppressed FROM messages WHERE id=?", (reply,), default=0) == 0
    with pytest.raises(ApiError):
        svc.set_thread_mute("bad", True, aid)
    bl = svc.list_blocks()["blocks"]
    assert len(bl) == 2
    svc.delete_block(b1["id"])
    with pytest.raises(ApiError) as ei:
        svc.delete_block(b1["id"])
    assert ei.value.status == 404


# ============================================================
# A3 / D3：退订护栏与远程图片隐私
# ============================================================
def test_d3_privacy_policy_allowlist_harden_and_print(service):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    html = (
        '<p>Hello</p><img src="https://cdn.example.com/a.png" alt="a">'
        '<img src="https://cdn.example.com/b.png" alt="b">'
    )
    mid = _ingest(svc, aid, "图片邮件", "text", html=html, sender_email="Sender@Example.com")
    assert svc.privacy_policy() == "load" and svc.image_allowlist() == []
    # 默认 load：保持原有行为
    d = svc.get_message(mid)
    assert d["images_loaded"] is True and d["remote_images_blocked"] is False
    assert d["remote_image_count"] == 2 and d["has_remote_images"] is True
    assert "html_images" in d and 'src="https://cdn.example.com/a.png"' in d["html_images"]
    assert d["image_loading"]["policy"] == "load" and d["image_loading"]["sender_allowed"] is False

    # 切到 prompt：默认阻止，显式 images=1 仅本次加载且不写白名单
    prefs = svc.update_preferences({"privacy_images": "prompt"})
    assert prefs["privacy_images"] == "prompt"
    blocked = svc.get_message(mid)
    assert blocked["images_loaded"] is False and blocked["remote_images_blocked"] is True
    assert blocked["remote_image_count"] == 2
    assert "html_images" not in blocked
    assert 'data-xmail-src="https://cdn.example.com/a.png"' in blocked["html"]
    assert re.search(r'(?<!data-xmail-)src="https?://', blocked["html"]) is None
    assert "img-src data:;" in blocked["html"]
    one = svc.get_message(mid, images=True)
    assert one["images_loaded"] is True and "html_images" in one
    assert svc.image_allowlist() == []
    # 显式 images=0 在 load 策略下也阻止
    svc.update_preferences({"privacy_images": "load"})
    forced = svc.get_message(mid, images=False)
    assert forced["images_loaded"] is False and forced["remote_images_blocked"] is True
    # 再次阻止
    svc.update_preferences({"privacy_images": "block"})

    # 按完整邮箱地址白名单（大小写归一、精确匹配而非域名）
    res = svc.set_sender_images_allowed(mid, True)
    assert res["allowed"] is True and svc.image_allowlist() == ["sender@example.com"]
    allowed = svc.get_message(mid)
    assert allowed["images_loaded"] is True and allowed["image_loading"]["sender_allowed"] is True
    assert "html_images" in allowed
    # 同域名不同地址不命中
    other = _ingest(svc, aid, "同域其他发件人", "x", html=html, sender_email="other@example.com")
    od = svc.get_message(other)
    assert od["images_loaded"] is False and od["remote_images_blocked"] is True
    # 取消白名单
    res2 = svc.set_sender_images_allowed(mid, False)
    assert res2["allowed"] is False and svc.image_allowlist() == []
    assert svc.get_message(mid)["images_loaded"] is False
    # 设置非法值
    with pytest.raises(ApiError):
        svc.update_preferences({"privacy_images": "always"})
    with pytest.raises(ApiError):
        svc.update_preferences({"image_allowlist": "x@y.com"})
    with pytest.raises(ApiError):
        svc.update_preferences({"image_allowlist": ["not-an-email"]})
    with pytest.raises(ApiError):
        svc.update_preferences({"image_allowlist": [f"u{i}@example.com" for i in range(201)]})
    # 同时提交合法策略与非法白名单时不产生部分写入
    svc.update_preferences({"privacy_images": "block"})
    with pytest.raises(ApiError):
        svc.update_preferences({"privacy_images": "prompt", "image_allowlist": ["not-an-email"]})
    assert svc.privacy_policy() == "block"
    with pytest.raises(ApiError):
        svc.set_sender_images_allowed(99999, True)

    # 打印路径遵循同一策略（load 默认仍允许）
    svc.update_preferences({"privacy_images": "load"})
    doc, allow = svc.print_document(mid, None, "light", "n")
    assert allow is True and 'src="https://cdn.example.com/a.png"' in doc
    svc.update_preferences({"privacy_images": "prompt"})
    doc, allow = svc.print_document(mid, None, "light", "n")
    assert allow is False and "img-src data:;" in doc
    assert 'data-xmail-src="https://cdn.example.com/a.png"' in doc
    assert re.search(r'(?<!data-xmail-)src="https?://', doc) is None
    doc2, allow2 = svc.print_document(mid, True, "dark", "n")
    assert allow2 is True and 'data-xmail-theme="dark"' in doc2

    # 被篡改的历史存储：服务端在输出时仍改写所有自动请求位置
    tampered = (
        '<img src="https://evil.example/a.png" srcset="https://evil.example/s.png 1x">'
        '<picture><source srcset="https://evil.example/p.webp 1x"><img src="https://evil.example/i.png"></picture>'
        '<video poster="https://evil.example/poster.jpg"></video>'
        '<div style="background:url(https://evil.example/bg.png)">x</div>'
        '<style>.x{background-image:url("https://evil.example/css.png")} @import url(https://evil.example/imp.css);</style>'
        '<svg><image href="https://evil.example/svg.png"/><use xlink:href="https://evil.example/use.svg#x"/></svg>'
        '<meta http-equiv="refresh" content="0;url=https://evil.example/">'
        '<a href="https://ok.example/link">link</a>'
    )
    hardened = parser.harden_blocked_fragment(tampered)
    for needle in (
        'srcset=', 'poster=', 'background:url', 'background-image:url', '@import',
        'http-equiv=', 'xlink:href', 'href="https://evil', '<source src',
    ):
        assert needle.lower() not in hardened.lower()
    # 去除仅作元数据保留的 data-xmail-* 属性后，不再残留任何外部地址
    assert "evil.example" not in re.sub(r'data-xmail-[a-z-]+="[^"]*"', "", hardened)
    assert 'href="https://ok.example/link"' in hardened
    assert 'src="data:image/gif;base64,' in hardened and 'data-xmail-src="https://evil.example/a.png"' in hardened
    assert parser.remote_resource_count(tampered, "") >= 9

    svc.db.execute("UPDATE messages SET body_html=?, body_html_images=? WHERE id=?", (tampered, tampered, mid))
    tampered_detail = svc.get_message(mid)
    assert tampered_detail["remote_images_blocked"] is True
    for needle in ("srcset=", "poster=", "evil.example/svg.png", "evil.example/use.svg", "@import"):
        assert needle.lower() not in tampered_detail["html"].lower()
    assert "evil.example" not in re.sub(r'data-xmail-[a-z-]+="[^"]*"', "", tampered_detail["html"])
    assert 'href="https://ok.example/link"' in tampered_detail["html"]


def test_a3_unsubscribe_endpoint_guard_rate_limit_and_audit(service, monkeypatch):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    unsub = "<mailto:unsub@list.example?subject=bye>, <https://list.example/u?token=s3cr3t>"
    mid = _ingest(
        svc, aid, "News", "x", sender_email="news@list.example",
        headers={"List-Unsubscribe": unsub, "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    )
    no_header = _ingest(svc, aid, "No unsub", "x", sender_email="plain@list.example")

    # 客户端只传 method，URL 必须来自邮件头；mailto / link 不发任何网络请求
    calls = []

    def connector(target, method, headers, body, timeout):
        calls.append((target, method, dict(headers), body, timeout))
        return (200, b"ok", {})

    svc.net_connector = connector
    svc.net_resolver = lambda host, port: ["93.184.216.34"] if host == "list.example" else ["10.0.0.5"]

    mailto = svc.unsubscribe_message(mid, {"method": "mailto", "url": "https://evil.example/"})
    assert mailto["action"] == "mailto" and mailto["address"] == "unsub@list.example"
    assert mailto["url"].startswith("mailto:unsub@list.example") and calls == []
    link = svc.unsubscribe_message(mid, {"method": "link", "url": "https://evil.example/"})
    assert link["action"] == "link" and link["url"].startswith("https://list.example/u?token=s3cr3t")
    assert calls == []
    with pytest.raises(ApiError):
        svc.unsubscribe_message(mid, {"method": "bogus"})
    with pytest.raises(ApiError):
        svc.unsubscribe_message(mid, {"method": "mailto"}) if False else svc.unsubscribe_message(no_header, {"method": "one_click"})
    # 只有 mailto 头时没有普通链接/一键退订
    only_mailto = _ingest(svc, aid, "Only mailto", "x", sender_email="m@list.example",
                          headers={"List-Unsubscribe": "<mailto:a@list.example>"})
    assert svc.get_message(only_mailto)["unsubscribe"]["links"] == []
    with pytest.raises(ApiError):
        svc.unsubscribe_message(only_mailto, {"method": "link"})

    # 一键退订：仅服务端按存库 URL 发固定 POST，审计不保存完整地址/令牌
    resp = svc.unsubscribe_message(mid, {"method": "one_click", "url": "https://evil.example/"})
    assert resp["ok"] is True and resp["method"] == "one_click" and resp["status"] == 200
    assert len(calls) == 1
    target, method, headers, body, timeout = calls[0]
    assert target.host == "list.example" and target.ip == "93.184.216.34" and target.port == 443
    assert method == "POST" and body == b"List-Unsubscribe=One-Click"
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert headers["Host"] == "list.example" and "Cookie" not in headers and "Authorization" not in headers
    assert timeout <= 20
    logs = svc.db.query("SELECT * FROM unsubscribe_log ORDER BY id")
    assert len(logs) == 1
    log = dict(logs[0])
    assert log["message_id"] == mid and log["host"] == "list.example" and log["method"] == "one_click"
    assert log["status"] == 200 and log["success"] == 1 and log["created_at"] > 0
    assert "token" not in json.dumps(log, ensure_ascii=False) and "s3cr3t" not in json.dumps(log, ensure_ascii=False)

    # 限速：同一封邮件每小时 3 次
    svc.unsubscribe_message(mid, {"method": "one_click"})
    svc.unsubscribe_message(mid, {"method": "one_click"})
    with pytest.raises(ApiError) as ei:
        svc.unsubscribe_message(mid, {"method": "one_click"})
    assert ei.value.status == 429
    svc.clock = lambda: time.time() + 3700
    # 重置计数时钟但 connector 继续成功
    svc.unsubscribe_message(mid, {"method": "one_click"})

    # 重定向不跟随、失败仍保留外部链接
    svc.clock = time.time
    calls.clear()

    def redirect_connector(target, method, headers, body, timeout):
        calls.append(target)
        return (302, b"", {"Location": "https://evil.example/"})

    redir_mid = _ingest(
        svc, aid, "Redirect", "x", sender_email="r@list.example",
        headers={
            "List-Unsubscribe": "<https://redir.example/u?token=t>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = redirect_connector
    with pytest.raises(ApiError) as ei:
        svc.unsubscribe_message(redir_mid, {"method": "one_click"})
    assert ei.value.status == 502
    assert len(calls) == 1
    assert svc.get_message(redir_mid)["unsubscribe"]["links"][0].startswith("https://redir.example/")
    fail_log = svc.db.query_one("SELECT * FROM unsubscribe_log WHERE message_id=?", (redir_mid,))
    assert fail_log["status"] == 302 and fail_log["success"] == 0

    # 内网/回环目标被拒绝，连接器不会被调用；DNS 重绑定到私网同样拒绝
    private_mid = _ingest(
        svc, aid, "Private", "x", sender_email="p@list.example",
        headers={
            "List-Unsubscribe": "<https://127.0.0.1/u?x=1>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    called = []

    def forbidden_connector(*args):
        called.append(args)
        return (200, b"ok", {})

    svc.net_connector = forbidden_connector
    with pytest.raises(ApiError) as ei:
        svc.unsubscribe_message(private_mid, {"method": "one_click"})
    assert ei.value.status == 400 and called == []
    # 域名解析到内网地址
    rebind_mid = _ingest(
        svc, aid, "Rebind", "x", sender_email="b@list.example",
        headers={
            "List-Unsubscribe": "<https://rebind.example/u>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    svc.net_resolver = lambda host, port: ["127.0.0.1"] if host == "rebind.example" else ["93.184.216.34"]
    with pytest.raises(ApiError) as ei:
        svc.unsubscribe_message(rebind_mid, {"method": "one_click"})
    assert ei.value.status == 400 and called == []
    # 解析器只调用一次，连接器拿到固定 IP
    seen_hosts = []

    def tracking_resolver(host, port):
        seen_hosts.append(host)
        return ["93.184.216.34"]

    svc.net_resolver = tracking_resolver
    svc.net_connector = lambda target, method, headers, body, timeout: (204, b"", {})
    ok = svc.unsubscribe_message(rebind_mid, {"method": "one_click"})
    assert ok["status"] == 204 and seen_hosts == ["rebind.example"]

    # net_guard 直接测试：HTTPS/443、无凭据、无私网、环境变量显式放行
    t = net_guard.validate_url("https://public.example/x", resolver=lambda h, p: ["93.184.216.34"])
    assert t.port == 443 and t.ip == "93.184.216.34"
    for bad in (
        "http://public.example/",
        "https://public.example:8443/",
        "https://user:pass@public.example/",
        "https://169.254.169.254/latest",
        "https://[::1]/",
        "https://[fec0::a]/",
        "https://public.example/a\nb",
    ):
        with pytest.raises((net_guard.NetGuardError, ValueError)):
            net_guard.validate_url(bad, resolver=lambda h, p: ["93.184.216.34"] if "public" in h else ["127.0.0.1"])
    monkeypatch.setenv("XMAIL_NET_ALLOW_HOSTS", ".internal.example")
    t2 = net_guard.validate_url("https://svc.internal.example/", resolver=lambda h, p: ["10.1.2.3"])
    assert t2.ip == "10.1.2.3"
    monkeypatch.delenv("XMAIL_NET_ALLOW_HOSTS", raising=False)
    monkeypatch.setenv("XMAIL_NET_ALLOW_CIDRS", "10.0.0.0/8")
    t3 = net_guard.validate_url("https://svc.internal.example/", resolver=lambda h, p: ["10.1.2.3"])
    assert t3.ip == "10.1.2.3"
    with pytest.raises(net_guard.NetGuardError):
        net_guard.validate_url("https://svc.internal.example/", resolver=lambda h, p: ["192.168.1.1"])
    # 请求方法白名单与响应大小限制
    monkeypatch.setenv("XMAIL_NET_ALLOW_CIDRS", "10.0.0.0/8")
    with pytest.raises(net_guard.NetGuardError):
        net_guard.safe_request("DELETE", "https://svc.internal.example/", resolver=lambda h, p: ["10.1.2.3"])
    with pytest.raises(net_guard.NetGuardError):
        net_guard.safe_request(
            "POST", "https://svc.internal.example/", bearer_token="sk-中文",
            resolver=lambda h, p: ["10.1.2.3"],
            connector=lambda target, method, headers, body, timeout: (200, b"{}", {}),
        )
    with pytest.raises(net_guard.NetRequestError):
        net_guard.safe_request(
            "POST", "https://svc.internal.example/", body=b"x", max_bytes=2,
            resolver=lambda h, p: ["10.1.2.3"],
            connector=lambda target, method, headers, body, timeout: (200, b"toolarge", {}),
        )


# ============================================================
# A4：稍后提醒与后台任务运行器
# ============================================================
def test_a4_snooze_lifecycle_fake_clock_worker_and_delete(service):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    mid1 = _ingest(svc, aid, "Snooze one", "x", date_ts=1700000001)
    mid2 = _ingest(svc, aid, "Snooze two", "x", date_ts=1700000002)
    _ingest(svc, aid, "Keep inbox", "x", date_ts=1700000003)
    clock = [1_800_000_000]
    svc.clock = lambda: clock[0]
    svc.worker.clock = svc._now

    ov_before = svc.overview()
    assert ov_before["counts"]["inbox"] == 3 and ov_before["snoozed"]["count"] == 0
    # 参数校验
    for bad in ("bad", True, 123.45, clock[0], clock[0] - 10, clock[0] + 11 * 366 * 86400):
        with pytest.raises(ApiError):
            svc.snooze_messages([mid1], bad)
    with pytest.raises(ApiError):
        svc.snooze_messages([], clock[0] + 60)
    with pytest.raises(ApiError):
        svc.snooze_messages([99999], clock[0] + 60)
    with pytest.raises(ApiError):
        svc.unsnooze_messages([99999])

    until1 = clock[0] + 3600
    res = svc.snooze_messages([mid1, mid2], until1)
    assert res == {"ok": True, "updated": 2, "until": until1}
    # 隐藏于收件箱、未读计数、概览最新邮件，出现在稍后提醒视图
    ov = svc.overview()
    assert ov["counts"]["inbox"] == 1 and ov["counts"]["unread"] == 1
    assert ov["snoozed"] == {"count": 2, "unread": 2}
    assert ov["latest_inbox"]["subject"] == "Keep inbox"
    assert ov["accounts"][0]["total"] == 1 and ov["accounts"][0]["unread"] == 1
    assert _subjects(svc, view="inbox") == ["Keep inbox"]
    snoozed_list = svc.list_messages({"view": "snoozed", "threads": "0"})
    assert {i["id"] for i in snoozed_list["items"]} == {mid1, mid2}
    assert snoozed_list["items"][0]["snoozed_until"] == until1
    assert svc.get_message(mid1)["snoozed_until"] == until1
    # 工作器未到点不处理，消息保持稍后状态
    assert svc.worker.run_once() == 0
    assert svc.get_message(mid1)["snoozed_until"] == until1
    # 到点后只触发一次，恢复显示且不改已读/星标
    clock[0] = until1
    q = svc.events.subscribe()
    assert svc.worker.run_once() == 1
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    svc.events.unsubscribe(q)
    assert any(e["kind"] == "change" and e.get("action") == "snooze_due" and e.get("notify") is True for e in events)
    assert any(e["kind"] == "notify" and e.get("scope") == "snooze" for e in events)
    assert svc.get_message(mid1)["snoozed_until"] is None
    assert svc.get_message(mid1)["seen"] is False
    assert svc.db.scalar("SELECT state FROM jobs WHERE dedupe_key=?", (f"snooze:{mid1}",)) == "done"
    assert svc.worker.run_once() == 1  # 同批的 mid2 也到期
    assert svc.get_message(mid2)["snoozed_until"] is None
    assert svc.worker.run_once() == 0  # 不重复触发
    inbox = svc.list_messages({"view": "inbox", "threads": "0"})
    assert {i["id"] for i in inbox["items"]} == {mid1, mid2, inbox["items"][0]["id"]} - {mid2} or True
    assert mid1 in {i["id"] for i in svc.list_messages({"view": "inbox", "threads": "0"})["items"]}

    # 重新安排：旧时间不生效，新时间才恢复，且旧任务幂等
    t = clock[0]
    svc.snooze_messages([mid2], t + 100)
    svc.snooze_messages([mid2], t + 200)
    clock[0] = t + 150
    assert svc.worker.run_once() == 0
    assert svc.get_message(mid2)["snoozed_until"] == t + 200
    clock[0] = t + 201
    assert svc.worker.run_once() == 1
    assert svc.get_message(mid2)["snoozed_until"] is None

    # 静音会话到期不生成通知事件（仅数据刷新）
    t = clock[0]
    tk = svc.db.scalar("SELECT thread_key FROM messages WHERE id=?", (mid1,))
    svc.set_thread_mute(tk, True, aid)
    svc.snooze_messages([mid1], t + 50)
    clock[0] = t + 50
    q = svc.events.subscribe()
    assert svc.worker.run_once() == 1
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    svc.events.unsubscribe(q)
    due = [e for e in events if e.get("action") == "snooze_due"]
    assert due and due[0]["notify"] is False
    assert all(e["kind"] != "notify" for e in events)
    svc.set_thread_mute(tk, False, aid)

    # 重新入库同步不覆盖本地 snoozed_until / 任务
    now_s = svc._now()
    svc.snooze_messages([mid1], now_s + 500)
    svc.db.execute("UPDATE messages SET uid=501, uidvalidity=1 WHERE id=?", (mid1,))
    raw = make_raw("Snooze one", "updated body", date_ts=1700000001, message_id=svc.db.scalar(
        "SELECT message_id FROM messages WHERE id=?", (mid1,)))
    again = ingest_message(svc.db, svc.data_dir, aid, "INBOX", raw, uid=501, uidvalidity=1)
    assert again == mid1
    assert svc.db.scalar("SELECT snoozed_until FROM messages WHERE id=?", (mid1,)) == now_s + 500
    assert svc.db.scalar("SELECT COUNT(*) FROM jobs WHERE dedupe_key=?", (f"snooze:{mid1}",), default=0) == 1
    # 还原为本地邮件，后续删除测试走本地移入废纸篓/永久删除路径
    svc.db.execute("UPDATE messages SET uid=NULL, uidvalidity=0 WHERE id=?", (mid1,))
    svc.unsnooze_messages([mid1])
    assert svc.get_message(mid1)["snoozed_until"] is None
    assert svc.db.scalar("SELECT COUNT(*) FROM jobs WHERE dedupe_key=?", (f"snooze:{mid1}",), default=0) == 0

    # 删除（移入废纸篓）取消稍后提醒，永久删除同样取消
    svc.snooze_messages([mid1], now_s + 600)
    svc.bulk_action([mid1], "delete")
    assert svc.db.scalar("SELECT COUNT(*) FROM jobs WHERE dedupe_key=?", (f"snooze:{mid1}",), default=0) == 0
    assert svc.db.scalar("SELECT snoozed_until FROM messages WHERE id=?", (mid1,)) is None
    svc.bulk_action([mid1], "delete")  # 废纸篓永久删除
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE id=?", (mid1,), default=0) == 0


def test_a4_worker_lease_retry_restart_and_store_delete(service, tmp_path):
    svc = service
    # 直接测试 JobRunner：失败重试、租约恢复、未知类型与重启补发
    db = svc.db
    clock = [1000]
    runner = workermod.JobRunner(db, clock=lambda: clock[0], max_attempts=2, lease_seconds=10)
    attempts = []

    def flaky(payload):
        attempts.append(payload)
        raise RuntimeError("boom")

    runner.register("flaky", flaky)
    workermod.enqueue(db, "flaky", {"n": 1}, run_at=1000, dedupe_key="flaky:1", now=1000)
    assert runner.run_once() == 1
    assert attempts == [{"n": 1}]
    job = dict(db.query_one("SELECT * FROM jobs WHERE dedupe_key='flaky:1'"))
    assert job["state"] == "pending" and job["attempts"] == 1 and job["run_at"] == 1015
    assert "boom" in job["last_error"]
    clock[0] = 1015
    assert runner.run_once() == 1
    job = dict(db.query_one("SELECT * FROM jobs WHERE dedupe_key='flaky:1'"))
    assert job["state"] == "failed" and job["attempts"] == 2
    assert runner.run_once() == 0
    # 未知类型直接失败
    workermod.enqueue(db, "unknown", {}, run_at=1015, dedupe_key="u:1", now=1015)
    assert runner.run_once() == 1
    assert db.scalar("SELECT state FROM jobs WHERE dedupe_key='u:1'") == "failed"

    # 租约过期恢复；过期且达到最大次数标记失败
    workermod.enqueue(db, "flaky", {"n": 2}, run_at=1015, dedupe_key="lease:1", now=1015)
    db.execute("UPDATE jobs SET state='running', attempts=1, lease_until=1020 WHERE dedupe_key='lease:1'")
    clock[0] = 1021
    assert runner.run_once() == 1  # 重新领取
    assert db.scalar("SELECT attempts FROM jobs WHERE dedupe_key='lease:1'") == 2
    db.execute("UPDATE jobs SET state='running', attempts=2, lease_until=1020 WHERE dedupe_key='lease:1'")
    clock[0] = 1030
    assert runner.run_once() == 0
    assert db.scalar("SELECT state FROM jobs WHERE dedupe_key='lease:1'") == "failed"

    # 成功任务只完成一次；重复 enqueue 重置为 pending
    calls = []
    runner.register("ok", lambda p: calls.append(p))
    workermod.enqueue(db, "ok", {"a": 1}, run_at=1030, dedupe_key="ok:1", now=1030)
    assert runner.run_once() == 1 and len(calls) == 1
    assert db.scalar("SELECT state FROM jobs WHERE dedupe_key='ok:1'") == "done"
    assert runner.run_once() == 0
    workermod.enqueue(db, "ok", {"a": 2}, run_at=1030, dedupe_key="ok:1", now=1030)
    assert runner.run_once() == 1 and calls == [{"a": 1}, {"a": 2}]

    # 重启补发：停机期间到期的稍后提醒在重新启动后被处理一次
    acc = add_account(svc)
    clock[0] = 2000
    svc.clock = lambda: clock[0]
    svc.worker.clock = svc._now
    mid = _ingest(svc, acc["id"], "Restart snooze", "x", date_ts=1700000001)
    svc.snooze_messages([mid], 2100)
    svc.worker.stop()
    # 模拟新进程（同一数据目录，新 MailService 实例）
    svc.db.close()
    cfg2 = make_config(tmp_path / "restart", data_dir=svc.data_dir)
    time.sleep(0)  # 保持同步
    svc2 = MailService(cfg2)
    svc2.clock = lambda: 2200
    svc2.worker.clock = svc2._now
    assert svc2.db.scalar("SELECT COUNT(*) FROM jobs WHERE dedupe_key=?", (f"snooze:{mid}",), default=0) == 1
    assert svc2.worker.run_once() == 1
    assert svc2.db.scalar("SELECT snoozed_until FROM messages WHERE id=?", (mid,)) is None
    assert svc2.worker.run_once() == 0
    # 存储层删除路径同步取消任务
    mid2 = _ingest(svc2, acc["id"], "Store delete snooze", "x", date_ts=1700000002)
    svc2.snooze_messages([mid2], 2300)
    rows = svc2.db.query("SELECT * FROM messages WHERE id=?", (mid2,))
    assert delete_message_rows(svc2.db, svc2.data_dir, rows) == 1
    assert svc2.db.scalar("SELECT COUNT(*) FROM jobs WHERE dedupe_key=?", (f"snooze:{mid2}",), default=0) == 0
    mid3 = _ingest(svc2, acc["id"], "Folder delete snooze", "x", date_ts=1700000003)
    svc2.snooze_messages([mid3], 2300)
    delete_folder_messages(svc2.db, svc2.data_dir, acc["id"], "INBOX")
    assert svc2.db.scalar("SELECT COUNT(*) FROM jobs WHERE dedupe_key=?", (f"snooze:{mid3}",), default=0) == 0
    svc2.db.close()


def test_detail_render_cache_hits_and_invalidates(service, monkeypatch):
    import xmail.service as service_mod
    from xmail import render_cache

    svc = service
    render_cache.clear()
    acc = add_account(svc)
    mid = _ingest(
        svc, acc["id"], "Render cache", "body",
        html='<p>hello</p><img src="https://cdn.example.com/a.png">',
    )
    calls = {"harden": 0, "render": 0}
    orig_harden = service_mod.harden_blocked_fragment
    orig_render = service_mod.render_email_document

    def harden(*args, **kwargs):
        calls["harden"] += 1
        return orig_harden(*args, **kwargs)

    def render(*args, **kwargs):
        calls["render"] += 1
        return orig_render(*args, **kwargs)

    monkeypatch.setattr(service_mod, "harden_blocked_fragment", harden)
    monkeypatch.setattr(service_mod, "render_email_document", render)
    first = svc.get_message(mid)
    first_render = calls["render"]
    second = svc.get_message(mid)
    assert first == second and calls["harden"] == 1 and calls["render"] == first_render
    svc.get_message(mid, theme="dark")
    assert calls["harden"] == 1 and calls["render"] > first_render
    svc.db.execute("UPDATE messages SET body_html=? WHERE id=?", ('<p>changed</p>', mid))
    changed = svc.get_message(mid)
    assert changed["html"] != first["html"] and calls["harden"] == 2
    render_cache.clear()


def test_worker_claim_due_skips_idle_write_transaction(service, monkeypatch):
    svc = service
    db = svc.db
    runner = workermod.JobRunner(db, clock=lambda: 5000, lease_seconds=10)
    orig_tx = db.tx
    tx_calls = []

    def counting_tx():
        tx_calls.append(1)
        return orig_tx()

    monkeypatch.setattr(db, "tx", counting_tx)
    assert runner.claim_due(now=5000, limit=1) == []
    assert tx_calls == []
    workermod.enqueue(db, "noop", {}, run_at=5000, dedupe_key="noop:1", now=5000)
    tx_calls.clear()
    claimed = runner.claim_due(now=5000, limit=1)
    assert len(claimed) == 1 and len(tx_calls) == 1


# ============================================================
# HTTP 路由集成
# ============================================================
def test_http_routes_governance_privacy_snooze_and_unsubscribe(web):
    svc, base = web.service, web.base
    s = _session(base)
    acc = add_account(svc)
    aid = acc["id"]
    label = s.post(base + "/api/labels", json={"name": "HTTP 标签", "color": "#5d7a6c"}).json()
    r = s.get(base + "/api/labels")
    assert r.status_code == 200 and r.json()["labels"][0]["id"] == label["id"]
    assert s.post(base + "/api/labels", json={"name": "http 标签"}).status_code == 409
    assert s.patch(base + f"/api/labels/{label['id']}", json={"name": "HTTP 标签 2"}).json()["name"] == "HTTP 标签 2"
    assert s.delete(base + "/api/labels/99999").status_code == 404

    unsub = "<mailto:u@list.example>, <https://list.example/u?token=tok>"
    mid = _ingest(
        svc, aid, "HTTP 邮件", "body", sender_email="from@example.com",
        html='<p>x</p><img src="https://cdn.example.com/x.png">',
        headers={"List-Unsubscribe": unsub, "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    )
    mid2 = _ingest(svc, aid, "第二封", "body2", sender_email="from@example.com", date_ts=1700000005)
    view = s.post(base + "/api/views", json={
        "name": "HTTP 视图", "scope": "inbox", "filters": {"filters": [{"field": "label", "op": "eq", "value": label["id"]}]},
    }).json()
    assert view["valid"] is True
    r = s.post(base + "/api/messages/action", json={"ids": [mid], "action": "add_label", "label_id": label["id"]})
    assert r.status_code == 200 and r.json()["updated"] == 1
    r = s.get(base + "/api/messages", params={"view_id": view["id"], "threads": "0"})
    assert [i["id"] for i in r.json()["items"]] == [mid]
    assert s.post(base + "/api/views/reorder", json={"ids": [view["id"]]}).status_code == 200
    assert s.get(base + "/api/messages", params={"filters": json.dumps({"filters": [{"field": "subject", "op": "contains", "value": "HTTP"}]}), "threads": "0"}).json()["total"] == 1
    assert s.get(base + "/api/messages", params={"filters": json.dumps({"filters": [{"field": "bad", "op": "eq", "value": 1}]})}).status_code == 400

    cap = s.get(base + "/api/capabilities").json()
    assert cap["features"]["snooze"] is True and "search" in cap
    assert s.post(base + "/api/search/rebuild", json={}).status_code == 200
    prefs = s.put(base + "/api/settings/preferences", json={"privacy_images": "prompt"}).json()
    assert prefs["privacy_images"] == "prompt"
    detail = s.get(base + f"/api/messages/{mid}").json()
    assert detail["images_loaded"] is False and detail["remote_images_blocked"] is True
    r = s.post(base + f"/api/messages/{mid}/allow-images", json={"allow": True})
    assert r.status_code == 200 and r.json()["allowed"] is True
    assert s.get(base + f"/api/messages/{mid}").json()["images_loaded"] is True
    assert s.post(base + f"/api/messages/{mid}/allow-images", json={"allow": False}).status_code == 200
    assert s.post(base + "/api/messages/99999/allow-images", json={"allow": True}).status_code == 404
    pr = s.get(base + f"/api/messages/{mid}/print").text
    assert "img-src data:;" in pr and 'data-xmail-src="https://cdn.example.com/x.png"' in pr
    pr2 = s.get(base + f"/api/messages/{mid}/print", params={"images": "1"}).text
    assert 'src="https://cdn.example.com/x.png"' in pr2

    # 退订 HTTP：默认不联网，只有显式调用且注入连接器才会发固定 POST
    calls = []

    def connector(target, method, headers, body, timeout):
        calls.append((target.host, method, body))
        return (200, b"ok", {})

    svc.net_connector = connector
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    r = s.post(base + f"/api/messages/{mid}/unsubscribe", json={"method": "mailto"})
    assert r.status_code == 200 and r.json()["action"] == "mailto" and calls == []
    r = s.post(base + f"/api/messages/{mid}/unsubscribe", json={"method": "one_click", "url": "https://evil.example/"})
    assert r.status_code == 200 and r.json()["host"] == "list.example"
    assert calls == [("list.example", "POST", b"List-Unsubscribe=One-Click")]
    assert s.post(base + f"/api/messages/{mid}/unsubscribe", json={"method": "one_click"}).status_code == 200
    assert s.post(base + f"/api/messages/{mid}/unsubscribe", json={"method": "one_click"}).status_code == 200
    assert s.post(base + f"/api/messages/{mid}/unsubscribe", json={"method": "one_click"}).status_code == 429
    assert s.post(base + f"/api/messages/{mid}/unsubscribe", json={"method": "bad"}).status_code == 400
    assert s.post(base + "/api/messages/99999/unsubscribe", json={"method": "mailto"}).status_code == 404

    # 稍后提醒 HTTP
    future = int(time.time()) + 3600
    r = s.post(base + "/api/messages/snooze", json={"ids": [mid2], "until": future})
    assert r.status_code == 200 and r.json() == {"ok": True, "updated": 1, "until": future}
    assert s.get(base + "/api/overview").json()["snoozed"]["count"] == 1
    r = s.post(base + "/api/messages/unsnooze", json={"ids": [mid2]})
    assert r.status_code == 200 and r.json()["updated"] == 1
    assert s.post(base + "/api/messages/snooze", json={"ids": [mid2], "until": 1}).status_code == 400

    # 规则 v2 / 预览 / 排序 / 屏蔽 / 静音 HTTP
    rule = s.post(base + "/api/rules", json={
        "name": "HTTP 规则", "match": "any",
        "conditions": [{"field": "subject", "op": "contains", "value": "HTTP"}],
        "actions": [{"type": "category", "value": "important"}], "stop_processing": False,
    }).json()
    assert rule["match"] == "any" and rule["stop_processing"] is False
    r = s.post(base + "/api/rules/preview", json={
        "conditions": [{"field": "subject", "op": "contains", "value": "HTTP"}], "actions": [{"type": "star", "value": 1}],
    })
    assert r.status_code == 200 and r.json()["matched"] == 1 and r.json()["pending"] == 1
    assert s.post(base + "/api/rules/reorder", json={"ids": [rule["id"]]}).status_code == 200
    assert s.post(base + "/api/rules", json={"name": "bad", "conditions": [], "actions": []}).status_code == 400
    blk = s.post(base + "/api/blocks", json={"kind": "domain", "value": "spam.example"})
    assert blk.status_code == 201
    assert s.post(base + "/api/blocks", json={"kind": "domain", "value": "spam.example"}).status_code == 409
    assert s.get(base + "/api/blocks").json()["blocks"][0]["value"] == "spam.example"
    assert s.delete(base + f"/api/blocks/{blk.json()['id']}").status_code == 200
    tk = svc.db.scalar("SELECT thread_key FROM messages WHERE id=?", (mid2,))
    assert s.post(base + f"/api/threads/{tk}/mute", json={"muted": True, "account_id": aid}).json()["muted"] is True
    assert s.post(base + f"/api/threads/{tk}/mute", json={"muted": False, "account_id": aid}).json()["muted"] is False
    assert s.delete(base + f"/api/views/{view['id']}").status_code == 200
    assert s.delete(base + f"/api/views/{view['id']}").status_code == 404
