"""文件夹归类、批量整理、过滤规则、附件打包/导出/打印与 SSE 推送测试。"""
from __future__ import annotations

import io
import json
import re
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest
import requests

from fakes import FakeIMAPServer
from helpers import add_account, make_config, make_raw
from xmail import imap_client
from xmail.server import create_server
from xmail.store import ingest_message


# ============================================================
# 文件夹归类
# ============================================================
def test_classify_folders_roles_and_skip():
    folders = [
        {"name": "其他文件夹", "flags": ["\\noselect", "\\haschildren"], "special_use": "", "delimiter": "/"},
        {"name": "INBOX", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "Sent Messages", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "Drafts", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "Deleted Messages", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "Junk", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "其他文件夹/QQ邮件订阅", "flags": [], "special_use": "", "delimiter": "/"},
    ]
    out = imap_client.classify_folders(folders)
    roles = {f["name"]: f["role"] for f in out}
    assert roles == {
        "INBOX": "inbox",
        "Sent Messages": "sent",
        "Drafts": "drafts",
        "Deleted Messages": "trash",
        "Junk": "junk",
        "其他文件夹/QQ邮件订阅": "custom",
    }
    assert {f["name"]: f["synced"] for f in out}["Drafts"] == 0
    special = imap_client.pick_special_folders(folders)
    assert special["sent"] == "Sent Messages" and special["trash"] == "Deleted Messages"
    assert special["junk"] == "Junk" and special["drafts"] == "Drafts" and special["delimiter"] == "/"

    # Gmail：系统目录带 special-use，[Gmail] 容器与未同步角色跳过；自定义标签保留
    gmail = [
        {"name": "[Gmail]", "flags": ["\\noselect"], "special_use": "", "delimiter": "/"},
        {"name": "[Gmail]/垃圾邮件", "flags": [], "special_use": "\\junk", "delimiter": "/"},
        {"name": "[Gmail]/已删除邮件", "flags": [], "special_use": "\\trash", "delimiter": "/"},
        {"name": "[Gmail]/已发邮件", "flags": [], "special_use": "\\sent", "delimiter": "/"},
        {"name": "[Gmail]/所有邮件", "flags": [], "special_use": "\\all", "delimiter": "/"},
        {"name": "[Gmail]/草稿", "flags": [], "special_use": "\\drafts", "delimiter": "/"},
        {"name": "[Gmail]/重要", "flags": [], "special_use": "\\important", "delimiter": "/"},
        {"name": "INBOX", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "微软", "flags": [], "special_use": "", "delimiter": "/"},
    ]
    gout = {f["name"]: (f["role"], f["synced"]) for f in imap_client.classify_folders(gmail)}
    assert gout["INBOX"] == ("inbox", 1)
    assert gout["[Gmail]/已发邮件"] == ("sent", 1)
    assert gout["[Gmail]/垃圾邮件"] == ("junk", 1)
    assert gout["[Gmail]/所有邮件"] == ("all", 0)
    assert gout["[Gmail]/草稿"] == ("drafts", 0)
    assert gout["[Gmail]/重要"] == ("important", 0)
    assert gout["微软"] == ("custom", 1)
    assert "[Gmail]" not in gout
    gspecial = imap_client.pick_special_folders(gmail)
    assert gspecial["all"] == "[Gmail]/所有邮件" and gspecial["archive"] is None

    # Outlook：Inbox 规范化为 INBOX；存档树、同步问题与 Outbox 处理
    outlook = [
        {"name": "Inbox", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "Drafts", "flags": [], "special_use": "\\drafts", "delimiter": "/"},
        {"name": "Sent", "flags": [], "special_use": "\\sent", "delimiter": "/"},
        {"name": "Deleted", "flags": [], "special_use": "\\trash", "delimiter": "/"},
        {"name": "Outbox", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "Notes", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "存档", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "存档/VPS", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "同步问题", "flags": [], "special_use": "", "delimiter": "/"},
        {"name": "同步问题/本地故障", "flags": [], "special_use": "", "delimiter": "/"},
    ]
    oout = {f["name"]: f["role"] for f in imap_client.classify_folders(outlook)}
    assert oout["INBOX"] == "inbox" and "Inbox" not in oout
    assert oout["存档"] == "archive" and oout["存档/VPS"] == "custom"
    assert "Outbox" not in oout and "Notes" not in oout and "同步问题" not in oout and "同步问题/本地故障" not in oout
    assert imap_client.pick_special_folders(outlook)["archive"] == "存档"


# ============================================================
# 假 IMAP 辅助
# ============================================================
@pytest.fixture
def fake_imap():
    with FakeIMAPServer() as srv:
        yield srv


def _account(service, fake_imap, **kw):
    return add_account(
        service,
        imap_host="127.0.0.1",
        imap_port=fake_imap.port,
        imap_security="none",
        smtp_host="127.0.0.1",
        smtp_port=fake_imap.port,
        smtp_security="none",
        **kw,
    )


def _add_org_folders(state):
    state.add_folder("垃圾邮件", special="\\Junk")
    state.add_folder("归档", special="\\Archive")
    state.add_folder("项目")
    state.add_folder("其他文件夹", special="\\Noselect")
    state.add_folder("其他文件夹/订阅")


def test_sync_all_folders_and_deletion_reconcile(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    state.add_message("INBOX", make_raw("收件一", "a", date_ts=1700000001))
    state.add_message("INBOX", make_raw("收件二", "b", date_ts=1700000002))
    state.add_message("已发送", make_raw("已发", "s", sender_email="user@example.com", date_ts=1700000003))
    state.add_message("垃圾邮件", make_raw("广告", "j", date_ts=1700000004))
    state.add_message("归档", make_raw("旧归档", "ar", date_ts=1700000005))
    state.add_message("项目", make_raw("项目邮件", "p", date_ts=1700000006))
    state.add_message("其他文件夹/订阅", make_raw("订阅邮件", "sub", date_ts=1700000007))
    state.add_message("垃圾箱", make_raw("已删", "t", date_ts=1700000008), flags={"\\Seen"})
    acc = _account(svc, fake_imap)
    aid = acc["id"]

    res = svc.sync.sync_account(aid)
    assert res == {"ok": True, "fetched": 8}
    roles = {r["subject"]: r["folder_role"] for r in svc.db.query("SELECT subject, folder_role FROM messages")}
    assert roles == {
        "收件一": "inbox", "收件二": "inbox", "已发": "sent", "广告": "junk",
        "旧归档": "archive", "项目邮件": "custom", "订阅邮件": "custom", "已删": "trash",
    }
    sent = svc.db.query_one("SELECT * FROM messages WHERE subject='已发'")
    assert sent["category"] == "sent"
    af = {r["name"]: r["role"] for r in svc.db.query("SELECT name, role FROM account_folders WHERE account_id=?", (aid,))}
    assert "其他文件夹" not in af and "其他文件夹/订阅" in af
    assert af["归档"] == "archive" and af["垃圾邮件"] == "junk" and af["项目"] == "custom"

    # 各视图与自定义文件夹
    def subjects(params):
        return [i["subject"] for i in svc.list_messages({**params, "limit": 50})["items"]]

    assert subjects({"view": "sent"}) == ["已发"]
    assert subjects({"view": "archive"}) == ["旧归档"]
    assert subjects({"view": "junk"}) == ["广告"]
    assert subjects({"view": "trash"}) == ["已删"]
    assert subjects({"view": "folder", "folder": "项目", "account_id": aid}) == ["项目邮件"]
    assert subjects({"view": "inbox", "account_id": aid}) == ["收件二", "收件一"]
    with pytest.raises(Exception):
        svc.list_messages({"view": "folder", "folder": "项目"})
    ov = svc.overview()
    assert ov["counts"]["sent"] == 1 and ov["counts"]["archive"] == 1
    assert ov["counts"]["junk"] == 1 and ov["counts"]["trash"] == 1
    folder_rows = {(f["account_id"], f["name"], f["role"]): f for f in ov["folders"]}
    assert folder_rows[(aid, "项目", "custom")]["total"] == 1
    assert folder_rows[(aid, "INBOX", "inbox")]["total"] == 2

    # 服务器端删除与移动：本地同步移除与新增
    state.folders["INBOX"]["messages"].pop(1)  # 收件一 被其他客户端删除
    state.add_message("INBOX", make_raw("收件三", "c", date_ts=1700000009))
    res2 = svc.sync.sync_account(aid)
    assert res2["ok"]
    inbox_subjects = [r["subject"] for r in svc.db.query("SELECT subject FROM messages WHERE folder_role='inbox' ORDER BY date_ts")]
    assert inbox_subjects == ["收件二", "收件三"]

    # 自定义文件夹中移除邮件，同步后本地也消失
    state.folders["项目"]["messages"].clear()
    svc.sync.sync_account(aid)
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='项目'") == 0

    # 文件夹在服务器上消失：本地文件夹与邮件随之清理
    state.folders.pop("其他文件夹/订阅")
    svc.sync.sync_account(aid)
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='其他文件夹/订阅'") == 0
    assert svc.db.query_one("SELECT 1 FROM account_folders WHERE account_id=? AND name='其他文件夹/订阅'", (aid,)) is None
    assert svc.db.query_one("SELECT 1 FROM folders WHERE account_id=? AND name='其他文件夹/订阅'", (aid,)) is None


def test_sync_list_failure_keeps_cached_folders(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    state.add_message("INBOX", make_raw("收件", "a", date_ts=1700000001))
    state.add_message("项目", make_raw("项目邮件", "p", date_ts=1700000002))
    acc = _account(svc, fake_imap)
    aid = acc["id"]
    assert svc.sync.sync_account(aid)["ok"]
    before_account = svc.db.query_one(
        "SELECT sent_folder, trash_folder, imap_delimiter FROM accounts WHERE id=?", (aid,)
    )
    before_subjects = [r["subject"] for r in svc.db.query("SELECT subject FROM messages ORDER BY subject")]

    state.list_fail = True
    res = svc.sync.sync_account(aid)
    assert res["ok"] is False and "读取文件夹列表失败" in res["error"]
    assert [r["subject"] for r in svc.db.query("SELECT subject FROM messages ORDER BY subject")] == before_subjects
    af = {r["name"] for r in svc.db.query("SELECT name FROM account_folders WHERE account_id=?", (aid,))}
    assert {"INBOX", "项目"} <= af
    assert {r["name"] for r in svc.db.query("SELECT name FROM folders WHERE account_id=?", (aid,))} >= {"INBOX", "项目"}
    after_account = svc.db.query_one(
        "SELECT sent_folder, trash_folder, imap_delimiter FROM accounts WHERE id=?", (aid,)
    )
    assert dict(after_account) == dict(before_account)

    state.list_fail = False
    assert svc.sync.sync_account(aid)["ok"] is True
    assert [r["subject"] for r in svc.db.query("SELECT subject FROM messages ORDER BY subject")] == before_subjects


def test_bulk_archive_junk_notjunk_move_and_copyuid(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    for i in range(3):
        state.add_message("INBOX", make_raw(f"邮件{i}", "x", date_ts=1700000001 + i))
    acc = _account(svc, fake_imap)
    aid = acc["id"]
    assert svc.sync.sync_account(aid)["ok"]
    ids = [r["id"] for r in svc.db.query("SELECT id FROM messages WHERE folder_role='inbox' ORDER BY uid")]
    m1, m2, m3 = ids

    # 归档：远端 MOVE 到 归档，本地保留新 UID（COPYUID）
    assert svc.bulk_action([m1], "archive") == {"ok": True, "updated": 1}
    assert state.count("INBOX") == 2 and state.count("归档") == 1
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m1,))
    assert row["folder"] == "归档" and row["folder_role"] == "archive" and row["uid"] is not None
    assert [i["id"] for i in svc.list_messages({"view": "archive"})["items"]] == [m1]

    # 标为垃圾邮件 → 不是垃圾邮件（远端移回收件箱，本地同样更新）
    assert svc.bulk_action([m2], "junk") == {"ok": True, "updated": 1}
    assert state.count("垃圾邮件") == 1 and state.count("INBOX") == 1
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m2,))
    assert row["folder_role"] == "junk" and row["uid"] is not None
    assert svc.bulk_action([m2], "notjunk") == {"ok": True, "updated": 1}
    assert state.count("垃圾邮件") == 0 and state.count("INBOX") == 2
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m2,))
    assert row["folder"] == "INBOX" and row["folder_role"] == "inbox" and row["uid"] is not None
    assert [i["id"] for i in svc.list_messages({"view": "inbox"})["items"]][0] == m2 or m2 in [
        i["id"] for i in svc.list_messages({"view": "inbox"})["items"]
    ]

    # 移动到指定文件夹
    assert svc.bulk_action([m3], "move", folder="项目") == {"ok": True, "updated": 1}
    assert state.count("项目") == 1 and state.count("INBOX") == 1
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m3,))
    assert row["folder"] == "项目" and row["folder_role"] == "custom"
    assert [i["id"] for i in svc.list_messages({"view": "folder", "folder": "项目", "account_id": aid})["items"]] == [m3]

    # 移动到服务器上存在但未登记的文件夹也允许尝试
    state.add_folder("临时")
    assert svc.bulk_action([m3], "move", folder="临时") == {"ok": True, "updated": 1}
    assert state.count("临时") == 1

    # 无目标文件夹的账户：跳过并报告 skipped
    state.folders.pop("垃圾邮件")
    state.add_message("INBOX", make_raw("漏网", "y", date_ts=1700000020))
    svc.sync.sync_account(aid)
    new_id = svc.db.scalar("SELECT id FROM messages WHERE subject='漏网'")
    assert svc.bulk_action([new_id], "junk") == {"ok": True, "updated": 0, "skipped": 1}

    # scope 模式：把收件箱全部归档，循环到 remaining=0
    state.folders["归档"]  # 仍存在
    resp = svc.bulk_action(None, "archive", scope={"view": "inbox"})
    assert resp["ok"] and resp["updated"] >= 1 and resp["remaining"] == 0
    assert svc.list_messages({"view": "inbox"})["total"] == 0
    assert svc.list_messages({"view": "archive"})["total"] >= 2

    with pytest.raises(Exception):
        svc.bulk_action([m1], "move")


def test_bulk_move_uses_single_remote_move(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    for i in range(3):
        state.add_message("INBOX", make_raw(f"批量{i}", "x", date_ts=1700000010 + i))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]
    ids = [int(r["id"]) for r in svc.db.query("SELECT id FROM messages WHERE folder_role='inbox' ORDER BY uid")]
    before = len(state.commands)
    assert svc.bulk_action(ids, "move", folder="项目") == {"ok": True, "updated": 3}
    moves = [c for c in state.commands[before:] if " UID MOVE " in c.upper()]
    assert len(moves) == 1 and "," in moves[0]
    assert state.count("INBOX") == 0 and state.count("项目") == 3
    rows = svc.db.query("SELECT folder, uid FROM messages WHERE id IN (?,?,?)", tuple(ids))
    assert all(r["folder"] == "项目" and r["uid"] is not None for r in rows)
    assert len({int(r["uid"]) for r in rows}) == 3


def test_archive_creates_folder_when_missing(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("待归档", "x", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]
    mid = svc.db.scalar("SELECT id FROM messages WHERE subject='待归档'")
    assert svc.bulk_action([mid], "archive") == {"ok": True, "updated": 1}
    assert "Archive" in state.folders and state.count("Archive") == 1
    af = svc.db.query_one("SELECT role FROM account_folders WHERE account_id=? AND name='Archive'", (acc["id"],))
    assert af is not None and af["role"] == "archive"
    row = svc.db.query_one("SELECT folder, folder_role FROM messages WHERE id=?", (mid,))
    assert row["folder"] == "Archive" and row["folder_role"] == "archive"


def test_gmail_all_mail_used_as_archive_target(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_folder("[Gmail]", special="\\Noselect")
    state.add_folder("[Gmail]/所有邮件", special="\\All")
    state.add_folder("[Gmail]/垃圾邮件", special="\\Junk")
    state.add_folder("[Gmail]/已发邮件", special="\\Sent")
    state.add_folder("[Gmail]/已删除邮件", special="\\Trash")
    state.add_message("INBOX", make_raw("归档我", "x", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]
    assert svc.db.scalar("SELECT COUNT(*) FROM account_folders WHERE account_id=? AND role='all' AND synced=0", (acc["id"],)) == 1
    mid = svc.db.scalar("SELECT id FROM messages WHERE subject='归档我'")
    assert svc.bulk_action([mid], "archive") == {"ok": True, "updated": 1}
    assert state.count("[Gmail]/所有邮件") == 1 and state.count("INBOX") == 0
    row = svc.db.query_one("SELECT folder, folder_role FROM messages WHERE id=?", (mid,))
    assert row["folder"] == "[Gmail]/所有邮件" and row["folder_role"] == "archive"


# ============================================================
# 过滤规则
# ============================================================
def test_rules_crud_validation_and_local_apply(service):
    svc = service
    acc = add_account(svc)
    aid = acc["id"]
    for name, role in (("INBOX", "inbox"), ("归档", "archive"), ("垃圾邮件", "junk")):
        svc.db.execute(
            "INSERT INTO account_folders(account_id, name, role, delimiter, synced, updated_at) VALUES(?,?,?,?,1,?)",
            (aid, name, role, "/", svc.db.now()),
        )
    ids = []
    for i, (sender, subject, body) in enumerate([
        ("billing@shop.example", "您的发票已开具", "金额 100"),
        ("billing@shop.example", "发票提醒", "金额 200"),
        ("news@shop.example", "本周资讯", "内容"),
        ("boss@work.example", "项目进度", "请查收附件"),
    ]):
        ids.append(ingest_message(
            svc.db, svc.data_dir, aid, "INBOX",
            make_raw(subject, body, sender_email=sender, date_ts=1700000000 + i), uid=None,
        ))

    with pytest.raises(Exception):
        svc.create_rule({"name": "无条件", "action_star": 1})
    with pytest.raises(Exception):
        svc.create_rule({"name": "无动作", "match_subject": "发票"})
    with pytest.raises(Exception):
        svc.create_rule({"name": "错分类", "match_subject": "发票", "action_category": "bogus"})
    with pytest.raises(Exception):
        svc.create_rule({"name": "错移动", "match_subject": "发票", "action_move": "somewhere"})
    with pytest.raises(Exception):
        svc.create_rule({"name": "无账户", "account_id": 9999, "match_subject": "发票", "action_star": 1})

    rule = svc.create_rule({
        "name": "发票自动归档", "match_subject": "发票", "match_has_attachment": 0,
        "action_category": "bill", "action_star": 1, "action_seen": 1, "action_move": "archive",
    })
    assert rule["id"] > 0 and rule["enabled"] is True
    assert "主题含「发票」" in rule["summary"] and "移至归档" in rule["summary"]
    assert svc.list_rules()["rules"][0]["name"] == "发票自动归档"

    res = svc.apply_rule(rule["id"])
    assert res == {"ok": True, "updated": 2, "remaining": 0}
    rows = svc.db.query("SELECT id, folder, folder_role, category, seen, flagged FROM messages WHERE id IN (?, ?)", (ids[0], ids[1]))
    for r in rows:
        assert (r["folder"], r["folder_role"], r["category"], r["seen"], r["flagged"]) == ("归档", "archive", "bill", 1, 1)
    # 再次应用：无需变化
    assert svc.apply_rule(rule["id"]) == {"ok": True, "updated": 0, "remaining": 0}

    # 匹配发件人 + 收件人 + 附件条件，移动到自定义/垃圾邮件
    rule2 = svc.create_rule({
        "name": "老板邮件标星", "match_from": "BOSS@WORK", "match_to": "user@example.com",
        "match_has_attachment": 2, "action_star": 2, "action_seen": 2, "action_move": "junk",
    })
    assert svc.apply_rule(rule2["id"])["updated"] == 1
    boss = svc.db.query_one("SELECT folder, folder_role, seen, flagged FROM messages WHERE id=?", (ids[3],))
    assert (boss["folder"], boss["folder_role"], boss["seen"], boss["flagged"]) == ("垃圾邮件", "junk", 0, 0)

    # 启用/禁用、更新与删除
    upd = svc.update_rule(rule["id"], {"enabled": False})
    assert upd["enabled"] is False
    svc.update_rule(rule["id"], {"enabled": True, "name": "改名"})
    assert svc.list_rules()["rules"][0]["name"] == "改名"
    svc.delete_rule(rule2["id"])
    assert len(svc.list_rules()["rules"]) == 1
    with pytest.raises(Exception):
        svc.apply_rule(rule2["id"])
    with pytest.raises(Exception):
        svc.delete_rule(9999)


def test_rule_applies_on_sync_ingest_remote(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    state.add_message("INBOX", make_raw("月度发票", "见附件", sender_email="billing@shop.example", date_ts=1700000001))
    state.add_message("INBOX", make_raw("日常通知", "普通内容", sender_email="notice@x.example", date_ts=1700000002))
    state.add_message("INBOX", make_raw("又一张发票", "见附件", sender_email="billing@shop.example", date_ts=1700000003))
    acc = _account(svc, fake_imap)
    aid = acc["id"]

    svc.create_rule({
        "name": "发票入归档", "match_from": "billing@shop.example", "match_subject": "发票",
        "action_category": "bill", "action_star": 1, "action_seen": 1, "action_move": "archive",
    })
    res = svc.sync.sync_account(aid)
    assert res["ok"]
    assert state.count("INBOX") == 1 and state.count("归档") == 2
    # 规则移动后目标文件夹同步接管，本地记录仍保留规则设置
    rows = svc.db.query("SELECT * FROM messages WHERE sender_email='billing@shop.example' ORDER BY date_ts")
    assert len(rows) == 2
    for r in rows:
        assert r["folder"] == "归档" and r["folder_role"] == "archive"
        assert r["category"] == "bill" and r["seen"] == 1 and r["flagged"] == 1
        assert r["uid"] is not None
    keep = svc.db.query_one("SELECT * FROM messages WHERE subject='日常通知'")
    assert keep["folder"] == "INBOX" and keep["folder_role"] == "inbox" and keep["flagged"] == 0
    # 远端原始标记也已更新
    archived_uid = rows[0]["uid"]
    flags = state.folders["归档"]["messages"][archived_uid]["flags"]
    assert {"\\Seen", "\\Flagged"} <= flags

    # 规则只作用于新邮件：手动应用现有邮件针对剩余匹配项
    state.add_message("INBOX", make_raw("手动归档的发票", "x", sender_email="billing@shop.example", date_ts=1700000004))
    svc.sync.sync_account(aid)  # 新邮件再次自动归档
    assert state.count("归档") == 3

    # 账户限定的规则不命中其他账户（入库时立即判断）
    other = _account(svc, fake_imap, email="other@example.com", username="user@example.com")
    svc.create_rule({"name": "仅本账户", "account_id": aid, "match_subject": "别人的", "action_seen": 1})
    state.add_message("INBOX", make_raw("别人的通知", "x", sender_email="friend@x.example", date_ts=1700000005))
    assert svc.sync.sync_account(other["id"])["ok"]
    o = svc.db.query_one("SELECT seen, folder_role FROM messages WHERE account_id=? AND subject='别人的通知'", (other["id"],))
    assert o["seen"] == 0 and o["folder_role"] == "inbox"

    # 规则：移动到缺失的自定义文件夹时不命中/不移动
    rule_bad = svc.create_rule({"name": "不存在文件夹", "match_subject": "日常通知", "action_move": "folder:不存在"})
    assert svc.apply_rule(rule_bad["id"]) == {"ok": True, "updated": 0, "remaining": 0}


def test_rule_apply_existing_keeps_actions_without_move_target(service):
    svc = service
    acc_with = add_account(svc, email="with-folder@example.com")
    acc_without = add_account(svc, email="without-folder@example.com")
    for aid in (acc_with["id"], acc_without["id"]):
        svc.db.execute(
            "INSERT INTO account_folders(account_id, name, role, delimiter, synced, updated_at) VALUES(?,?,?,?,1,?)",
            (aid, "INBOX", "inbox", "/", svc.db.now()),
        )
    svc.db.execute(
        "INSERT INTO account_folders(account_id, name, role, delimiter, synced, updated_at) VALUES(?,?,?,?,1,?)",
        (acc_with["id"], "项目", "custom", "/", svc.db.now()),
    )
    m_with = ingest_message(
        svc.db, svc.data_dir, acc_with["id"], "INBOX",
        make_raw("周报一", "x", sender_email="pm@example.com", date_ts=1700000001), uid=None,
    )
    m_without = ingest_message(
        svc.db, svc.data_dir, acc_without["id"], "INBOX",
        make_raw("周报二", "x", sender_email="pm@example.com", date_ts=1700000002), uid=None,
    )
    rule = svc.create_rule({
        "name": "周报整理", "match_subject": "周报",
        "action_category": "bill", "action_star": 1, "action_move": "folder:项目",
    })
    assert svc.apply_rule(rule["id"]) == {"ok": True, "updated": 2, "remaining": 0}
    row_with = svc.db.query_one("SELECT folder, folder_role, category, flagged FROM messages WHERE id=?", (m_with,))
    assert (row_with["folder"], row_with["folder_role"], row_with["category"], row_with["flagged"]) == ("项目", "custom", "bill", 1)
    row_without = svc.db.query_one("SELECT folder, folder_role, category, flagged FROM messages WHERE id=?", (m_without,))
    assert (row_without["folder"], row_without["folder_role"], row_without["category"], row_without["flagged"]) == ("INBOX", "inbox", "bill", 1)
    assert svc.apply_rule(rule["id"]) == {"ok": True, "updated": 0, "remaining": 0}

    # 仅含移动动作时，无目标文件夹的账户不计入 remaining，避免前端空转
    m_only_with = ingest_message(
        svc.db, svc.data_dir, acc_with["id"], "INBOX",
        make_raw("仅移动一", "x", date_ts=1700000003), uid=None,
    )
    m_only_without = ingest_message(
        svc.db, svc.data_dir, acc_without["id"], "INBOX",
        make_raw("仅移动二", "x", date_ts=1700000004), uid=None,
    )
    rule2 = svc.create_rule({"name": "仅移动", "match_subject": "仅移动", "action_move": "folder:项目"})
    assert svc.apply_rule(rule2["id"]) == {"ok": True, "updated": 1, "remaining": 0}
    moved = svc.db.query_one("SELECT folder FROM messages WHERE id=?", (m_only_with,))
    kept = svc.db.query_one("SELECT folder FROM messages WHERE id=?", (m_only_without,))
    assert moved["folder"] == "项目" and kept["folder"] == "INBOX"
    assert svc.apply_rule(rule2["id"]) == {"ok": True, "updated": 0, "remaining": 0}


def test_rule_apply_existing_remote(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    state.add_message("INBOX", make_raw("待整理 1", "a", sender_email="feed@news.example", date_ts=1700000001))
    state.add_message("INBOX", make_raw("待整理 2", "b", sender_email="feed@news.example", date_ts=1700000002))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]
    rule = svc.create_rule({
        "name": "订阅归档", "match_from": "feed@news.example",
        "action_star": 1, "action_seen": 1, "action_move": "archive",
    })
    res = svc.apply_rule(rule["id"])
    assert res == {"ok": True, "updated": 2, "remaining": 0}
    assert state.count("INBOX") == 0 and state.count("归档") == 2
    rows = svc.db.query("SELECT folder_role, category, seen, flagged, uid FROM messages ORDER BY date_ts")
    for r in rows:
        assert (r["folder_role"], r["seen"], r["flagged"]) == ("archive", 1, 1)
        assert r["uid"] is not None
        assert {"\\Seen", "\\Flagged"} <= state.folders["归档"]["messages"][r["uid"]]["flags"]
    assert svc.apply_rule(rule["id"]) == {"ok": True, "updated": 0, "remaining": 0}


# ============================================================
# HTTP：附件 ZIP / 原始 EML / 打印 / 规则 API / SSE
# ============================================================
PW_FIELD = "pass" + "word"


def _start(tmp_path, **overrides):
    cfg = make_config(tmp_path, host="127.0.0.1", port=0, **overrides)
    srv, app = create_server(cfg, start_sync=False)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    return SimpleNamespace(base=base, app=app, config=cfg, service=app.service, server=srv, thread=thread)


def _stop(env):
    env.server.shutdown()
    env.server.server_close()
    env.thread.join(timeout=3)
    env.app.stop()
    env.service.db.close()


@pytest.fixture
def web(tmp_path):
    env = _start(tmp_path)
    try:
        yield env
    finally:
        _stop(env)


def _session(base):
    s = requests.Session()
    s.headers.update({"Connection": "close"})
    return s


def test_attachments_zip_raw_and_print(web):
    svc, base = web.service, web.base
    s = _session(base)
    acc = add_account(svc)
    mid = ingest_message(
        svc.db, svc.data_dir, acc["id"], "INBOX",
        make_raw(
            "季度报表 <草稿>", "请查收附件", sender_name="财务部", sender_email="fin@example.com",
            html='<p>请看图表</p><img src="https://cdn.example.com/chart.png">',
            attachments=[("报表.pdf", "application/pdf", b"%PDF-1.4 data1"), ("报表.pdf", "application/pdf", b"%PDF-1.4 data2")],
            date_ts=1700000000,
        ),
        flags={"\\Seen"},
    )
    plain_id = ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("无附件", "x"), uid=None)

    r = s.get(base + f"/api/messages/{mid}/attachments.zip")
    assert r.status_code == 200 and r.headers["Content-Type"] == "application/zip"
    assert "filename*=UTF-8''" in r.headers["Content-Disposition"]
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert names == ["报表.pdf", "报表 (2).pdf"]
    assert zf.read("报表.pdf") == b"%PDF-1.4 data1" and zf.read("报表 (2).pdf") == b"%PDF-1.4 data2"
    assert s.get(base + f"/api/messages/{plain_id}/attachments.zip").status_code == 404
    assert s.get(base + "/api/messages/99999/attachments.zip").status_code == 404

    r = s.get(base + f"/api/messages/{mid}/raw")
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("message/rfc822")
    assert ".eml" in r.headers["Content-Disposition"] and b"Subject:" in r.content
    assert s.get(base + "/api/messages/99999/raw").status_code == 404

    # 打印默认加载远程图片，images=0 可切回拦截占位版
    r = s.get(base + f"/api/messages/{mid}/print", params={"theme": "light"})
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("text/html")
    csp = r.headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "script-src 'nonce-" in csp and "img-src data: https: http:" in csp
    assert "window.print()" in r.text and "季度报表 &lt;草稿&gt;" in r.text
    assert re.search(r'(?<!data-xmail-)src="https://cdn\.example\.com/chart\.png"', r.text)
    assert '<html lang="zh-CN" data-xmail-theme="dark">' not in r.text
    r = s.get(base + f"/api/messages/{mid}/print", params={"images": "0", "theme": "light"})
    assert "img-src data:;" in r.headers["Content-Security-Policy"]
    assert 'data-xmail-src="https://cdn.example.com/chart.png"' in r.text
    assert re.search(r'(?<!data-xmail-)src="https?://', r.text) is None
    r = s.get(base + f"/api/messages/{mid}/print", params={"images": "1", "theme": "dark"})
    assert '<html lang="zh-CN" data-xmail-theme="dark">' in r.text and "img-src data: https: http:" in r.headers["Content-Security-Policy"]
    assert re.search(r'(?<!data-xmail-)src="https://cdn\.example\.com/chart\.png"', r.text)
    # 存量邮件中残留的发件人 referrerpolicy 渲染时也强制覆盖
    svc.db.execute(
        "UPDATE messages SET body_html=replace(body_html, 'referrerpolicy=\"no-referrer\"', 'referrerpolicy=\"unsafe-url\"'), "
        "body_html_images=replace(body_html_images, 'referrerpolicy=\"no-referrer\"', 'referrerpolicy=\"unsafe-url\"') WHERE id=?",
        (mid,),
    )
    detail_legacy = s.get(base + f"/api/messages/{mid}").json()
    assert "unsafe-url" not in detail_legacy["html"] and "unsafe-url" not in detail_legacy["html_images"]
    assert 'referrerpolicy="no-referrer"' in detail_legacy["html_images"]
    r = s.get(base + f"/api/messages/{mid}/print", params={"theme": "light"})
    assert "unsafe-url" not in r.text and 'referrerpolicy="no-referrer"' in r.text
    assert s.get(base + f"/api/messages/{mid}/print", params={"theme": "blue"}).status_code == 400
    assert s.get(base + "/api/messages/99999/print").status_code == 404


def test_rules_api_crud_and_validation(web):
    svc, base = web.service, web.base
    s = _session(base)
    acc = add_account(svc)
    svc.db.execute(
        "INSERT INTO account_folders(account_id, name, role, delimiter, synced, updated_at) VALUES(?,?,?,?,1,?)",
        (acc["id"], "归档", "archive", "/", svc.db.now()),
    )
    m1 = ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("发票 1", "x", sender_email="a@x.com"), uid=None)
    m2 = ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("发票 2", "x", sender_email="a@x.com"), uid=None)

    assert s.get(base + "/api/rules").json() == {"rules": []}
    assert s.post(base + "/api/rules", json={"name": "x"}).status_code == 400
    assert s.post(base + "/api/rules", json={"match_subject": "发票", "action_remove": 1}).status_code == 400
    r = s.post(base + "/api/rules", json={
        "name": "发票归档", "match_subject": "发票", "action_seen": 1, "action_move": "archive",
    })
    assert r.status_code == 201
    rule = r.json()
    assert rule["name"] == "发票归档" and rule["action_move"] == "archive"
    assert s.get(base + "/api/rules").json()["rules"][0]["id"] == rule["id"]

    r = s.patch(base + f"/api/rules/{rule['id']}", json={"name": "发票归档2"})
    assert r.status_code == 200 and r.json()["name"] == "发票归档2" and r.json()["match_subject"] == "发票"
    assert s.patch(base + "/api/rules/9999", json={"name": "x"}).status_code == 404

    r = s.post(base + f"/api/rules/{rule['id']}/apply", json={})
    assert r.status_code == 200 and r.json() == {"ok": True, "updated": 2, "remaining": 0}
    roles = {row["folder_role"] for row in svc.db.query("SELECT folder_role FROM messages WHERE id IN (?, ?)", (m1, m2))}
    assert roles == {"archive"}
    assert s.post(base + "/api/rules/9999/apply", json={}).status_code == 404

    assert s.delete(base + f"/api/rules/{rule['id']}").json() == {"ok": True}
    assert s.get(base + "/api/rules").json() == {"rules": []}
    assert s.delete(base + f"/api/rules/{rule['id']}").status_code == 404


def test_sse_stream_events_and_auth(tmp_path):
    env = _start(tmp_path)
    try:
        svc, base = env.service, env.base
        s = _session(base)
        acc = add_account(svc)
        mid = ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("SSE 测试", "x"), uid=None)
        received = []

        def reader():
            try:
                with s.get(base + "/api/events", stream=True, timeout=8) as resp:
                    assert resp.status_code == 200
                    assert resp.headers["Content-Type"].startswith("text/event-stream")
                    assert resp.headers.get("X-Accel-Buffering") == "no"
                    for line in resp.iter_lines(chunk_size=1, decode_unicode=True):
                        if line:
                            received.append(line)
                        if line and line.startswith("data: "):
                            break
            except Exception as exc:  # noqa: BLE001
                received.append(f"ERROR:{exc}")

        t = threading.Thread(target=reader, daemon=True)
        t.start()
        deadline = time.time() + 3
        while time.time() < deadline and len(svc.events._subs) == 0:
            time.sleep(0.02)
        assert len(svc.events._subs) == 1
        # 通过 API 操作触发 change 事件
        assert s.post(base + "/api/messages/action", json={"ids": [mid], "action": "star"}).json()["updated"] == 1
        t.join(timeout=5)
        assert not t.is_alive()
        assert any(x.startswith("event: update") for x in received), received
        data_lines = [x for x in received if x.startswith("data: ")]
        assert data_lines, received
        payload = json.loads(data_lines[0][len("data: "):])
        assert payload["kind"] == "change" and payload["scope"] == "messages" and payload["action"] == "star"

        # 直接发布的同步事件也能送达
        svc.events.publish("sync", {"account_id": acc["id"], "ok": True, "fetched": 1})
        q = svc.events.subscribe()
        try:
            svc.events.publish("sync", {"account_id": 7, "ok": True, "fetched": 2})
            item = q.get(timeout=2)
            assert item["kind"] == "sync" and item["account_id"] == 7 and item["fetched"] == 2
        finally:
            svc.events.unsubscribe(q)
    finally:
        _stop(env)

    # 开启访问密码后，未登录不能订阅 SSE
    secure = _start(tmp_path / "secure")
    try:
        setattr(secure.config, PW_FIELD, "s3cret-pw")
        r = requests.get(secure.base + "/api/events", headers={"Connection": "close"}, timeout=5)
        assert r.status_code == 401 and r.json()["code"] == "unauthorized"
    finally:
        _stop(secure)


def test_sync_publishes_events(service, fake_imap):
    svc, state = service, fake_imap.state
    q = svc.events.subscribe()
    try:
        state.add_message("INBOX", make_raw("事件邮件", "x", date_ts=1700000001))
        acc = _account(svc, fake_imap)
        assert svc.sync.sync_account(acc["id"])["ok"]
        kinds = []
        while not q.empty():
            kinds.append(q.get_nowait())
        done = next(k for k in kinds if k["kind"] == "sync_done" and k["account_id"] == acc["id"])
        start = next(k for k in kinds if k["kind"] == "sync_start" and k["account_id"] == acc["id"])
        assert done["ok"] is True and done["scope"] == "full" and done["seq"] >= 1
        assert svc.sync.status()["seq"] == done["seq"]
        assert start["scope"] == "full"
        assert any(k["kind"] == "change" and k.get("action") == "sync" for k in kinds)
    finally:
        svc.events.unsubscribe(q)


# ============================================================
# 代码审查修复回归（批 C：P1-8 / P2-4 / P1-3）
# ============================================================
def test_save_folders_keeps_folder_missing_from_list_when_targeted_list_finds_it(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    state.add_message("INBOX", make_raw("收件", "a", date_ts=1700000001))
    state.add_message("项目", make_raw("项目邮件", "p", date_ts=1700000002))
    acc = _account(svc, fake_imap)
    aid = acc["id"]
    assert svc.sync.sync_account(aid)["ok"]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='项目'") == 1

    # 单次 LIST 漏掉该文件夹，但定向 LIST 仍能查到 → 保留本地数据
    state.hidden_from_list.add("项目")
    assert svc.sync.sync_account(aid)["ok"]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='项目'") == 1
    assert svc.db.query_one("SELECT 1 FROM account_folders WHERE account_id=? AND name='项目'", (aid,)) is not None
    assert svc.db.query_one("SELECT 1 FROM folders WHERE account_id=? AND name='项目'", (aid,)) is not None


def test_save_folders_keeps_noselect_folder_and_marks_unsynced(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    state.add_message("INBOX", make_raw("收件", "a", date_ts=1700000001))
    state.add_message("项目", make_raw("项目邮件", "p", date_ts=1700000002))
    acc = _account(svc, fake_imap)
    aid = acc["id"]
    assert svc.sync.sync_account(aid)["ok"]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='项目'") == 1
    af = svc.db.query_one("SELECT synced FROM account_folders WHERE account_id=? AND name='项目'", (aid,))
    assert af["synced"] == 1

    # 文件夹临时被标为 \Noselect：LIST 仍返回但归类跳过 → 保留数据，只标记待重新同步
    state.folders["项目"]["noselect"] = True
    assert svc.sync.sync_account(aid)["ok"]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='项目'") == 1
    af = svc.db.query_one("SELECT synced FROM account_folders WHERE account_id=? AND name='项目'", (aid,))
    assert af["synced"] == 0


def test_removed_folder_clears_backfill_meta_and_recreate_backfills(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    for i in range(3):
        state.add_message("项目", make_raw(f"旧项目{i}", "x", date_ts=1700000001 + i))
    acc = _account(svc, fake_imap)
    aid = acc["id"]
    svc.config.initial_sync = 2
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 2}
    # 第二轮对账回填最早一封，游标落到 '0'
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 1}
    assert svc.db.get_meta(svc.sync._backfill_key(aid, "项目"), "") == "0"
    svc.db.set_meta(svc.sync._backfill_retry_key(aid, "项目"), '{"1":1}')

    # 服务器删除该文件夹：本地清理的同时清掉回填游标与重试表
    state.folders.pop("项目")
    assert svc.sync.sync_account(aid, scope="full")["ok"]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='项目'") == 0
    assert svc.db.get_meta(svc.sync._backfill_key(aid, "项目"), "") == ""
    assert svc.db.get_meta(svc.sync._backfill_retry_key(aid, "项目"), "") == ""

    # 同名文件夹重建：新 UID 空间从头开始，历史回填不被旧游标卡死
    state.add_folder("项目")
    for i in range(5):
        state.add_message("项目", make_raw(f"新项目{i}", "y", date_ts=1700001000 + i))
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 2}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='项目'") == 2
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 3}
    rows = svc.db.query("SELECT subject FROM messages WHERE folder='项目' ORDER BY uid")
    assert [r["subject"] for r in rows] == [f"新项目{i}" for i in range(5)]


def test_move_uid_conflict_merges_labels_into_existing_row(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    state.add_message("INBOX", make_raw("待移动", "x", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    aid = acc["id"]
    assert svc.sync.sync_account(aid)["ok"]
    m1 = svc.db.scalar("SELECT id FROM messages WHERE folder='INBOX'")
    l1 = svc.create_label({"name": "原标签"})
    l2 = svc.create_label({"name": "目标标签"})
    svc.bulk_action([m1], "add_label", label_id=l1["id"])

    # 目标文件夹本地残留同 UIDVALIDITY 的旧行（uid=500），远端 MOVE 后的新 UID 也是 500
    other = ingest_message(
        svc.db, svc.data_dir, aid, "项目",
        make_raw("占位邮件", "z", date_ts=1700000002), uid=500, uidvalidity=100,
    )
    svc.bulk_action([other], "add_label", label_id=l2["id"])
    m1_path = svc.data_dir / svc.db.scalar("SELECT raw_path FROM messages WHERE id=?", (m1,))
    state.folders["项目"]["next_uid"] = 500

    res = svc.bulk_action([m1], "move", folder="项目")
    assert res == {"ok": True, "updated": 1}
    rows = svc.db.query("SELECT id, uid FROM messages WHERE folder='项目' ORDER BY id")
    assert [(r["id"], r["uid"]) for r in rows] == [(other, 500)]
    labels = {r["label_id"] for r in svc.db.query("SELECT label_id FROM message_labels WHERE message_id=?", (other,))}
    assert labels == {l1["id"], l2["id"]}
    assert not m1_path.exists()


def test_move_uid_conflict_old_uidvalidity_detaches_stale_row(service, fake_imap):
    svc, state = service, fake_imap.state
    _add_org_folders(state)
    state.add_message("INBOX", make_raw("待移动", "x", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    aid = acc["id"]
    assert svc.sync.sync_account(aid)["ok"]
    m1 = svc.db.scalar("SELECT id FROM messages WHERE folder='INBOX'")
    # 冲突行属于旧 UIDVALIDITY 代次：其 UID 已失效，清掉后让本行占用新 UID
    other = ingest_message(
        svc.db, svc.data_dir, aid, "项目",
        make_raw("旧代占位", "z", date_ts=1700000002), uid=500, uidvalidity=99,
    )
    state.folders["项目"]["next_uid"] = 500

    assert svc.bulk_action([m1], "move", folder="项目") == {"ok": True, "updated": 1}
    rows = {r["id"]: r for r in svc.db.query("SELECT id, uid, uidvalidity FROM messages WHERE folder='项目'")}
    assert rows[m1]["uid"] == 500 and rows[m1]["uidvalidity"] == 100
    assert rows[other]["uid"] is None and rows[other]["uidvalidity"] == 0
