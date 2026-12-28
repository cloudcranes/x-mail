"""看板聚合接口（Service.dashboard）回归。"""
from __future__ import annotations

import pytest

from helpers import add_account, make_raw
from xmail import store
from xmail.service import ApiError

# 2026-12-28 12:00:00 UTC（UTC+8 为 20:00）
NOW = 1_798_459_200


def _ingest(service, account_id, uid, subject, *, folder="INBOX", folder_role=None,
            category=None, seen=0, date_ts=NOW - 60, **raw_kw):
    raw = make_raw(subject, "正文", date_ts=date_ts, **raw_kw)
    return store.ingest_message(
        service.db, service.data_dir, account_id, folder, raw,
        uid=uid, folder_role=folder_role, category_override=category, seen_override=seen,
    )


def test_dashboard_totals_categories_and_attachment_kinds(service):
    service.clock = lambda: NOW
    acc = add_account(service)

    m1 = _ingest(service, acc["id"], 1, "重要", category="important", seen=0,
                 attachments=[("图.png", "image/png", b"png-bytes")])
    m2 = _ingest(service, acc["id"], 2, "推广", category="promo", seen=0)
    m3 = _ingest(service, acc["id"], 3, "账单", category="bill", seen=1, date_ts=NOW - 2 * 86400)
    m4 = _ingest(service, acc["id"], 4, "归档", folder="Archive", folder_role="archive",
                 category="important", seen=1, date_ts=NOW - 3 * 86400,
                 attachments=[("账单.pdf", "application/pdf", b"pdf-bytes"),
                              ("包.zip", "application/zip", b"zip-bytes")])
    _ingest(service, acc["id"], 5, "垃圾", folder="Junk", folder_role="junk",
            category="notice", seen=0, date_ts=NOW - 86400,
            attachments=[("垃圾.txt", "text/plain", b"junk")])
    _ingest(service, acc["id"], 6, "废纸篓", folder="Trash", folder_role="trash",
            category="important", seen=0, date_ts=NOW - 86400)
    _ingest(service, acc["id"], 7, "已发送", folder="Sent", folder_role="sent",
            category="notice", seen=1, date_ts=NOW - 86400)
    m8 = _ingest(service, acc["id"], 8, "稍后提醒", category="important", seen=0)
    service.db.execute("UPDATE messages SET snoozed_until=? WHERE id=?", (NOW + 3600, m8))
    service.db.execute("UPDATE messages SET flagged=1 WHERE id IN (?, ?, ?)", (m1, m2, m4))

    d = service.dashboard({"tz": 480})
    assert d["tz"] == 480 and d["generated_at"] == NOW

    totals = d["totals"]
    assert totals["messages"] == 8
    assert totals["mail"] == 6                      # 去掉 junk / trash
    assert totals["inbox"] == 2                     # m1 + m3；promo 与稍后提醒不计
    assert totals["unread"] == 1                    # 仅 m1
    assert totals["starred"] == 2                   # m1 + m4；promo 的 m2 不计
    assert totals["attachments"] == 3               # m1 图 + m4 文档/压缩包；junk 不计
    assert totals["attachment_size"] == len(b"png-bytes") + len(b"pdf-bytes") + len(b"zip-bytes")
    assert totals["accounts"] == 1
    assert totals["size"] == service.db.scalar("SELECT SUM(size) FROM messages")

    cats = {c["key"]: c for c in d["categories"]}
    assert [c["key"] for c in d["categories"]] == ["important", "code", "bill", "notice", "promo", "social"]
    assert cats["important"]["label"] == "重要" and cats["important"]["count"] == 1
    assert cats["promo"]["count"] == 1
    assert cats["bill"]["count"] == 1
    assert cats["code"]["count"] == 0 and cats["notice"]["count"] == 0 and cats["social"]["count"] == 0

    kinds = {k["kind"]: k for k in d["attachment_kinds"]}
    assert [k["kind"] for k in d["attachment_kinds"]] == ["image", "document", "archive", "media", "other"]
    assert kinds["image"] == {"kind": "image", "count": 1, "size": len(b"png-bytes")}
    assert kinds["document"] == {"kind": "document", "count": 1, "size": len(b"pdf-bytes")}
    assert kinds["archive"] == {"kind": "archive", "count": 1, "size": len(b"zip-bytes")}
    assert kinds["media"]["count"] == 0 and kinds["other"]["count"] == 0

    assert len(d["accounts"]) == 1
    a = d["accounts"][0]
    assert a["id"] == acc["id"] and a["email"] == acc["email"]
    assert a["inbox_total"] == 2 and a["inbox_unread"] == 1
    assert a["messages"] == 8 and a["size"] == totals["size"]


def test_dashboard_daily_monthly_timezone_windows(service):
    service.clock = lambda: NOW
    acc = add_account(service)
    # 12-27 20:00 UTC → UTC+8 12-28 04:00（今天）；UTC 12-27
    t_edge_day = 1_798_401_600
    # 11-30 20:00 UTC → UTC+8 12-01 04:00（12 月）；UTC 11-30
    t_edge_month = 1_796_068_800
    # 12-28 03:00 UTC → UTC-8 12-27 19:00（昨天）；UTC+8 12-28 11:00（今天）
    t_edge_neg = 1_798_426_800
    for i, ts in enumerate((t_edge_day, t_edge_month, t_edge_neg), start=1):
        _ingest(service, acc["id"], i, f"边界{i}", date_ts=ts)

    d8 = service.dashboard({"tz": 480})
    assert len(d8["daily"]) == 30
    assert d8["daily"][0]["date"] == "2026-11-29" and d8["daily"][-1]["date"] == "2026-12-28"
    assert d8["daily"][-1]["count"] == 2 and d8["daily"][-2]["count"] == 0
    assert len(d8["monthly"]) == 12
    assert d8["monthly"][0]["month"] == "2026-01" and d8["monthly"][-1]["month"] == "2026-12"
    assert d8["monthly"][-1]["count"] == 3 and d8["monthly"][-2]["count"] == 0
    assert d8["totals"]["today"] == 2
    assert d8["totals"]["week"] == 2
    assert d8["totals"]["month"] == 3
    assert d8["totals"]["week"] == sum(x["count"] for x in d8["daily"][-7:])
    assert d8["totals"]["month"] == d8["monthly"][-1]["count"]

    d0 = service.dashboard({"tz": 0})
    assert d0["daily"][-1]["count"] == 1 and d0["daily"][-2]["count"] == 1
    assert d0["monthly"][-1]["count"] == 2 and d0["monthly"][-2]["count"] == 1

    dneg = service.dashboard({"tz": -480})
    assert dneg["daily"][-1]["count"] == 0 and dneg["daily"][-2]["count"] == 2
    assert dneg["monthly"][-1]["count"] == 2


def test_dashboard_top_senders_excludes_junk_trash_sent_and_groups_case(service):
    service.clock = lambda: NOW
    acc = add_account(service)
    uid = 0

    def add(sender_name, sender_email, *, folder="INBOX", folder_role=None):
        nonlocal uid
        uid += 1
        return _ingest(service, acc["id"], uid, f"来自{sender_email}",
                       folder=folder, folder_role=folder_role,
                       sender_name=sender_name, sender_email=sender_email)

    add("News One", "News@Example.com")
    add("News One", "News@Example.com")
    add("News Two", "news@example.com")
    add("老板", "boss@example.com")
    add("Spam", "spam@junk.com", folder="Junk", folder_role="junk")
    add("我", "me@example.com", folder="Sent", folder_role="sent")
    add("", "")
    for i in range(11):
        add(f"User{i}", f"user{i}@example.com")

    d = service.dashboard({"tz": 480})
    senders = d["top_senders"]
    assert len(senders) == 10
    assert senders[0]["email"] == "news@example.com" and senders[0]["count"] == 3
    assert senders[0]["name"] == "News Two"
    assert all(s["email"] not in ("spam@junk.com", "me@example.com", "") for s in senders)
    counts = [s["count"] for s in senders]
    assert counts == sorted(counts, reverse=True)
    assert all(s["count"] == 1 for s in senders[1:])


def test_dashboard_tz_validation(service):
    service.clock = lambda: NOW
    assert service.dashboard({})["tz"] == 0
    assert service.dashboard({"tz": ""})["tz"] == 0
    for bad in ("abc", "841", "-841", "1.5"):
        with pytest.raises(ApiError) as exc:
            service.dashboard({"tz": bad})
        assert exc.value.status == 400
        assert "时区参数无效" in exc.value.message


def test_dashboard_empty_database(service):
    service.clock = lambda: NOW
    d = service.dashboard({"tz": 480})
    totals = d["totals"]
    assert totals == {
        "messages": 0, "mail": 0, "inbox": 0, "unread": 0, "starred": 0,
        "attachments": 0, "attachment_size": 0, "accounts": 0, "size": 0,
        "today": 0, "week": 0, "month": 0,
    }
    assert len(d["daily"]) == 30 and all(x["count"] == 0 for x in d["daily"])
    assert len(d["monthly"]) == 12 and all(x["count"] == 0 for x in d["monthly"])
    assert d["accounts"] == [] and d["top_senders"] == []
    assert [k["kind"] for k in d["attachment_kinds"]] == ["image", "document", "archive", "media", "other"]
    assert all(k["count"] == 0 and k["size"] == 0 for k in d["attachment_kinds"])
    assert [c["key"] for c in d["categories"]] == ["important", "code", "bill", "notice", "promo", "social"]
    assert all(c["count"] == 0 for c in d["categories"])



def test_dashboard_top_senders_matches_inbox_drilldown(service):
    """Top 发件人统计范围与点击下钻（收件箱内按地址精确匹配）结果一致。"""
    import json

    service.clock = lambda: NOW
    acc = add_account(service)
    uid = 0

    def add(sender_name, sender_email, *, folder="INBOX", folder_role=None,
            category=None, snoozed_until=None):
        nonlocal uid
        uid += 1
        mid = _ingest(service, acc["id"], uid, f"{sender_name}-{sender_email}-{uid}",
                      folder=folder, folder_role=folder_role,
                      category=category, sender_name=sender_name, sender_email=sender_email)
        if snoozed_until is not None:
            service.db.execute("UPDATE messages SET snoozed_until=? WHERE id=?", (snoozed_until, mid))
        return mid

    # promo@shop.com：3 封推广（其中 1 封在归档）——均不应进入 Top
    add("Shop", "promo@shop.com", category="promo")
    add("Shop", "promo@shop.com", category="promo")
    add("Shop", "promo@shop.com", folder="Archive", folder_role="archive", category="promo")
    # archiver：仅归档 4 封、自定义文件夹 1 封
    for i in range(4):
        add("Arch", "archiver@example.com", folder="Archive", folder_role="archive", category="important")
    add("Cust", "custom@example.com", folder="Projects", folder_role="custom", category="notice")
    # snooze@example.com：2 封稍后提醒（未到期不计，已到期计入）+ 1 封正常
    add("Sno", "snooze@example.com", category="important", snoozed_until=NOW + 3600)
    add("Sno", "snooze@example.com", category="important", snoozed_until=NOW + 7200)
    add("Sno", "snooze@example.com", category="important", snoozed_until=NOW - 10)
    # quoted local-part：含双引号与空格
    add("John", '"john doe"@example.com', category="important")
    add("John", '"john doe"@example.com', category="notice")
    # 普通发件人大小写合并：Alice 3 封
    add("Alice", "Alice@Example.com", category="important")
    add("Alice", "alice@example.com", category="bill")
    add("Alice", "ALICE@example.com", category="social")

    d = service.dashboard({"tz": 480})
    by_email = {s["email"]: s["count"] for s in d["top_senders"]}
    assert "promo@shop.com" not in by_email
    assert "archiver@example.com" not in by_email
    assert "custom@example.com" not in by_email
    assert by_email["snooze@example.com"] == 1
    assert by_email['"john doe"@example.com'] == 2
    assert by_email["alice@example.com"] == 3

    # 按下钻条件（view='inbox' + filters）核对每个 Top 发件人的列表 total 与统计完全一致
    for s in d["top_senders"]:
        filters = json.dumps({
            "filters": [{"field": "from", "op": "equals", "value": s["email"]}],
            "match": "all", "sort": "date",
        })
        res = service.list_messages({"view": "inbox", "filters": filters, "limit": 100})
        assert res["total"] == s["count"], (s, res["total"])
        assert all(item["sender_email"].casefold() == s["email"].casefold() for item in res["items"])
