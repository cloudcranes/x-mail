"""IMAP 同步与远端操作测试（基于本机假 IMAP 服务器）。"""
from __future__ import annotations

import json
import socket
import threading
import time

import pytest

from fakes import FakeIMAPServer, FakeSMTPServer
from helpers import add_account, make_raw
from xmail import imap_client, sync as sync_module
from xmail.imap_client import MailError
from xmail.imap_utf7 import encode_mutf7
from xmail.service import ApiError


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


def _wait_sync(service, account_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not service.sync.is_syncing(account_id):
            return True
        time.sleep(0.02)
    return False


def test_initial_sync_folders_limit_and_id_command(service, fake_imap):
    svc, state = service, fake_imap.state
    for i in range(5):
        state.add_message("INBOX", make_raw(f"邮件{i}", f"正文{i}", date_ts=1700000000 + i))
    state.add_message("已发送", make_raw("已发1", "x", sender_email="user@example.com", date_ts=1700001000))
    state.add_message("已发送", make_raw("已发2", "y", sender_email="user@example.com", date_ts=1700001001))
    state.add_message("垃圾箱", make_raw("垃圾", "z", date_ts=1700002000))
    acc = _account(svc, fake_imap)
    svc.config.initial_sync = 3

    res = svc.sync.sync_account(acc["id"])
    assert res == {"ok": True, "fetched": 6}

    inbox = svc.db.query("SELECT * FROM messages WHERE folder='INBOX' ORDER BY date_ts")
    assert [r["subject"] for r in inbox] == ["邮件2", "邮件3", "邮件4"]
    assert all(r["uid"] is not None and r["uidvalidity"] == 100 and r["folder_role"] == "inbox" for r in inbox)
    sent = svc.db.query("SELECT * FROM messages WHERE folder='已发送' ORDER BY date_ts")
    assert [r["subject"] for r in sent] == ["已发1", "已发2"]
    assert all(r["category"] == "sent" and r["folder_role"] == "sent" for r in sent)
    trash = svc.db.query("SELECT * FROM messages WHERE folder='垃圾箱'")
    assert [r["subject"] for r in trash] == ["垃圾"] and trash[0]["folder_role"] == "trash"

    row = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    assert row["sent_folder"] == "已发送" and row["trash_folder"] == "垃圾箱" and row["imap_delimiter"] == "/"
    af = {(r["name"], r["role"], r["synced"]) for r in svc.db.query(
        "SELECT name, role, synced FROM account_folders WHERE account_id=?", (acc["id"],))}
    assert af == {("INBOX", "inbox", 1), ("已发送", "sent", 1), ("垃圾箱", "trash", 1)}
    assert row["last_sync_at"] and row["last_error"] is None
    folder = svc.db.query_one("SELECT * FROM folders WHERE account_id=? AND name='INBOX'", (acc["id"],))
    assert folder["last_uid"] == 5 and folder["uidvalidity"] == 100

    # 网易系要求的 ID 命令在 SELECT 之前发送
    cmds = [c.split() for c in state.commands]
    id_idx = next(i for i, c in enumerate(cmds) if len(c) > 1 and c[1].upper() == "ID")
    sel_idx = next(i for i, c in enumerate(cmds) if len(c) > 1 and c[1].upper() == "SELECT")
    assert id_idx < sel_idx
    assert any(len(c) > 1 and c[1].upper() == "LOGIN" for c in cmds)
    # 拉取使用 BODY.PEEK[]，不改变服务器已读状态
    assert any("BODY.PEEK[]" in " ".join(c) for c in cmds)
    assert all(not m["flags"] for m in state.folders["INBOX"]["messages"].values())

    overview = svc.overview()
    assert overview["counts"]["inbox"] == 3 and overview["counts"]["unread"] == 3
    assert overview["accounts"][0]["total"] == 3 and overview["accounts"][0]["unread"] == 3


def test_incremental_sync_and_flag_sync(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("旧1", "a", date_ts=1700000001))
    state.add_message("INBOX", make_raw("旧2", "b", date_ts=1700000002))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"]) == {"ok": True, "fetched": 2}

    state.add_message("INBOX", make_raw("新1", "c", date_ts=1700000003), flags={"\\Seen"})
    state.add_message("INBOX", make_raw("新2", "d", date_ts=1700000004))
    assert svc.sync.sync_account(acc["id"]) == {"ok": True, "fetched": 2}
    rows = svc.db.query("SELECT * FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["subject"] for r in rows] == ["旧1", "旧2", "新1", "新2"]
    assert [r["uid"] for r in rows] == [1, 2, 3, 4]
    assert rows[2]["seen"] == 1 and rows[3]["seen"] == 0
    folder = svc.db.query_one("SELECT * FROM folders WHERE account_id=? AND name='INBOX'", (acc["id"],))
    assert folder["last_uid"] == 4

    # 服务器端已读/星标变化同步回本地（无新邮件时也会执行）
    state.folders["INBOX"]["messages"][1]["flags"] |= {"\\Seen", "\\Flagged"}
    state.folders["INBOX"]["messages"][3]["flags"] = set()
    assert svc.sync.sync_account(acc["id"]) == {"ok": True, "fetched": 0}
    rows = svc.db.query("SELECT uid, seen, flagged FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [(r["uid"], r["seen"], r["flagged"]) for r in rows] == [(1, 1, 1), (2, 0, 0), (3, 0, 0), (4, 0, 0)]


def test_uidvalidity_reset_replaces_folder(service, fake_imap):
    svc, state = service, fake_imap.state
    for i in range(3):
        state.add_message("INBOX", make_raw(f"旧{i}", "x", date_ts=1700000000 + i))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 3
    old_files = {r["raw_path"] for r in svc.db.query("SELECT raw_path FROM messages WHERE folder='INBOX'")}

    # 服务器重置 UIDVALIDITY 并重新编号
    state.uidvalidity = 200
    state.folders["INBOX"] = {"uidvalidity": 200, "next_uid": 1, "messages": {}, "special": ""}
    state.add_message("INBOX", make_raw("重置后", "y", date_ts=1700000500))

    assert svc.sync.sync_account(acc["id"]) == {"ok": True, "fetched": 1}
    rows = svc.db.query("SELECT * FROM messages WHERE folder='INBOX'")
    assert len(rows) == 1 and rows[0]["subject"] == "重置后" and rows[0]["uid"] == 1 and rows[0]["uidvalidity"] == 200
    folder = svc.db.query_one("SELECT * FROM folders WHERE account_id=? AND name='INBOX'", (acc["id"],))
    assert folder["uidvalidity"] == 200 and folder["last_uid"] == 1
    new_path = rows[0]["raw_path"]
    for rel in old_files - {new_path}:
        assert not (svc.data_dir / rel).exists()
    on_disk = {f"mail/{acc['id']}/{p.name}" for p in (svc.data_dir / "mail" / str(acc["id"])).glob("*.eml")}
    assert on_disk == {new_path}


def test_bulk_action_remote_and_local(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("待处理1", "a", date_ts=1700000001))
    state.add_message("INBOX", make_raw("待处理2", "b", date_ts=1700000002))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]
    rows = svc.db.query("SELECT id, uid FROM messages WHERE folder='INBOX' ORDER BY uid")
    m1, m2 = rows[0]["id"], rows[1]["id"]

    # 星标 / 已读 / 取消已读：同时更新服务器 FLAGS
    assert svc.bulk_action([m1], "star") == {"ok": True, "updated": 1}
    assert "\\Flagged" in state.folders["INBOX"]["messages"][1]["flags"]
    assert svc.db.scalar("SELECT flagged FROM messages WHERE id=?", (m1,)) == 1

    assert svc.bulk_action([m1, m2], "read") == {"ok": True, "updated": 2}
    assert all("\\Seen" in state.folders["INBOX"]["messages"][u]["flags"] for u in (1, 2))
    assert svc.db.scalar("SELECT SUM(seen) FROM messages") == 2

    assert svc.bulk_action([m2], "unread") == {"ok": True, "updated": 1}
    assert "\\Seen" not in state.folders["INBOX"]["messages"][2]["flags"]
    assert svc.db.scalar("SELECT seen FROM messages WHERE id=?", (m2,)) == 0

    assert svc.bulk_action([m1], "unstar") == {"ok": True, "updated": 1}
    assert "\\Flagged" not in state.folders["INBOX"]["messages"][1]["flags"]

    # 删除：MOVE 到垃圾箱，本地记录随邮件进入废纸篓（优先使用 COPYUID 的新 UID）
    assert svc.bulk_action([m1], "delete") == {"ok": True, "updated": 1}
    assert state.count("INBOX") == 1 and state.count("垃圾箱") == 1
    moved = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m1,))
    assert moved is not None and moved["folder"] == "垃圾箱" and moved["folder_role"] == "trash"
    assert moved["uid"] is not None
    assert svc.db.query_one("SELECT id FROM messages WHERE id=?", (m2,)) is not None
    assert any("MOVE" in c.upper() for c in state.commands)
    # 在废纸篓里再次删除 → 永久删除
    assert svc.bulk_action([m1], "delete") == {"ok": True, "updated": 1}
    assert state.count("垃圾箱") == 0
    assert svc.db.query_one("SELECT id FROM messages WHERE id=?", (m1,)) is None

    # 本地邮件（uid 为空）只改本地，不连网
    cmd_count = len(state.commands)
    from xmail.store import ingest_message
    local_id = ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("本地", "x", date_ts=1700003000), uid=None)
    assert svc.bulk_action([local_id], "star")["updated"] == 1
    assert svc.db.scalar("SELECT flagged FROM messages WHERE id=?", (local_id,)) == 1
    assert len(state.commands) == cmd_count
    assert svc.bulk_action([local_id], "delete")["updated"] == 1
    assert len(state.commands) == cmd_count
    trashed = svc.db.query_one("SELECT folder, folder_role FROM messages WHERE id=?", (local_id,))
    assert trashed["folder"] == "垃圾箱" and trashed["folder_role"] == "trash"
    assert svc.bulk_action([local_id], "delete")["updated"] == 1
    assert svc.db.query_one("SELECT id FROM messages WHERE id=?", (local_id,)) is None

    with pytest.raises(Exception):
        svc.bulk_action([], "read")
    with pytest.raises(Exception):
        svc.bulk_action([m2], "bogus")


def test_demo_account_is_skipped_and_actions_local(service, fake_imap):
    svc = service
    cur = svc.db.execute(
        "INSERT INTO accounts(email, display_name, provider, color, auth_type, secret_enc, imap_host, created_at) "
        "VALUES('demo@example.com','演示','demo','#2f6f5e','none','','',?)",
        (svc.db.now(),),
    )
    demo_id = int(cur.lastrowid)
    from xmail.store import ingest_message
    mid = ingest_message(svc.db, svc.data_dir, demo_id, "INBOX", make_raw("演示邮件", "x", date_ts=1700000000), uid=1)

    assert svc.sync.request_sync(demo_id)["started"] == []
    assert svc.sync.request_sync(None)["started"] == []
    assert svc.sync.sync_account(demo_id) == {"ok": True, "skipped": True, "demo": True}
    assert svc.list_accounts()[0]["is_demo"] is True

    # 即使有 uid，演示账户的操作也仅作用于本地
    assert svc.bulk_action([mid], "star") == {"ok": True, "updated": 1}
    assert svc.db.scalar("SELECT flagged FROM messages WHERE id=?", (mid,)) == 1
    assert svc.bulk_action([mid], "delete") == {"ok": True, "updated": 1}
    moved = svc.db.query_one("SELECT folder, folder_role FROM messages WHERE id=?", (mid,))
    assert moved["folder_role"] == "trash"
    assert svc.bulk_action([mid], "delete") == {"ok": True, "updated": 1}
    assert svc.db.query_one("SELECT id FROM messages WHERE id=?", (mid,)) is None
    assert fake_imap.state.commands == []


def test_request_sync_background_and_errors(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("后台同步", "x", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    started = svc.sync.request_sync(acc["id"])
    assert started["started"] == [acc["id"]] and started["scope"] == "inbox"
    assert _wait_sync(svc, acc["id"])
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 1
    assert svc.sync.status()["errors"] == {}

    # 登录失败：记录 last_error，不抛异常
    bad = _account(svc, fake_imap, email="bad@example.com", username="bad@example.com", secret="wrong-secret")
    res = svc.sync.sync_account(bad["id"])
    assert res["ok"] is False and "登录失败" in res["error"]
    row = svc.db.query_one("SELECT last_error FROM accounts WHERE id=?", (bad["id"],))
    assert row["last_error"] and "登录失败" in row["last_error"]
    assert str(bad["id"]) in svc.sync.status()["errors"]

    # 账户不存在
    assert svc.sync.sync_account(99999) == {"ok": False, "error": "账户不存在"}
    with pytest.raises(Exception):
        svc.sync.request_sync(99999)

    # 已暂停的账户默认跳过，force=True 仍可同步
    svc.update_account(bad["id"], {"enabled": False})
    assert svc.sync.sync_account(bad["id"])["skipped"] is True
    assert svc.sync.sync_account(bad["id"], force=True)["ok"] is False


def test_list_folders_non_ok_raises():
    class Stub:
        def list(self, *args):
            return "NO", [b"LIST temporarily unavailable"]

    with pytest.raises(MailError, match="读取文件夹列表失败"):
        imap_client.list_folders(Stub())

    class MissingInbox:
        def list(self, *args):
            return "OK", [b'(\\HasNoChildren) "/" "Other"']

    with pytest.raises(MailError, match="未返回收件箱"):
        imap_client.list_folders(MissingInbox())


def test_service_test_account_with_fake_servers(service, fake_imap):
    with FakeSMTPServer() as fake_smtp:
        base = {
            "email": "user@example.com",
            "username": "user@example.com",
            "secret": "app-secret",
            "imap_host": "127.0.0.1",
            "imap_port": fake_imap.port,
            "imap_security": "none",
            "smtp_host": "127.0.0.1",
            "smtp_port": fake_smtp.port,
            "smtp_security": "none",
        }
        res = service.test_account(base)
        assert res["ok"] is True and res["imap_ok"] is True and res["smtp_ok"] is True
        assert res["folders"] == 3 and res["sent_folder"] == "已发送" and res["trash_folder"] == "垃圾箱"

        bad = service.test_account({**base, "secret": "wrong-secret"})
        assert bad["ok"] is False and bad["imap_ok"] is False
        assert "登录失败" in bad["imap_error"]
        assert bad["smtp_ok"] is False and bad["smtp_error"] == ""

        with pytest.raises(Exception):
            service.test_account({**base, "email": "not-an-email"})
        with pytest.raises(Exception):
            service.test_account({**base, "secret": ""})
        with pytest.raises(Exception):
            service.test_account({**base, "imap_port": 70000})


def test_idle_wait_returns_on_push_and_stop():
    client_sock, server_sock = socket.socketpair()
    sent = []

    class FakeImap:
        def socket(self):
            return client_sock

        def _new_tag(self):
            return b"T1"

        def send(self, data):
            sent.append(data)
            if b"IDLE" in data:
                server_sock.sendall(b"+ idling\r\n")

    def push_later():
        time.sleep(0.05)
        server_sock.sendall(b"* 42 EXISTS\r\n")

    threading.Thread(target=push_later, daemon=True).start()
    try:
        assert imap_client.idle_wait(FakeImap(), None, max_wait=2, poll=0.05) is True
        assert sent[0] == b"T1 IDLE\r\n"
        assert any(b"DONE" in s for s in sent)
    finally:
        client_sock.close()
        server_sock.close()

    client_sock, server_sock = socket.socketpair()
    sent = []

    class FakeImap2(FakeImap):
        def socket(self):
            return client_sock

        def send(self, data):
            sent.append(data)
            if b"IDLE" in data:
                server_sock.sendall(b"+ idling\r\n")

    stop = threading.Event()
    threading.Timer(0.05, stop.set).start()
    try:
        assert imap_client.idle_wait(FakeImap2(), stop, max_wait=5, poll=0.02) is False
        assert any(b"DONE" in s for s in sent)
    finally:
        client_sock.close()
        server_sock.close()

    client_sock, server_sock = socket.socketpair()

    class FakeImap3(FakeImap):
        def socket(self):
            return client_sock

        def send(self, data):
            sent.append(data)
            if b"IDLE" in data:
                server_sock.sendall(b"T1 BAD IDLE not supported\r\n")

    try:
        with pytest.raises(MailError) as ei:
            imap_client.idle_wait(FakeImap3(), None, max_wait=2, poll=0.05)
        assert "IDLE" in str(ei.value)
    finally:
        client_sock.close()
        server_sock.close()


def test_idle_wait_accepts_exists_pushed_before_continuation():
    client_sock, server_sock = socket.socketpair()
    sent = []

    class FakeImap:
        def socket(self):
            return client_sock

        def _new_tag(self):
            return b"T1"

        def send(self, data):
            sent.append(data)
            if b"IDLE" in data:
                # 先推 EXISTS 再回 "+ idling"，不能因为还没 started 就丢掉推送
                server_sock.sendall(b"* 5 EXISTS\r\n+ idling\r\n")

    try:
        assert imap_client.idle_wait(FakeImap(), None, max_wait=2, poll=0.05) is True
        assert any(b"DONE" in s for s in sent)
    finally:
        client_sock.close()
        server_sock.close()


def test_idle_wait_ok_termination_returns_false_without_raising():
    client_sock, server_sock = socket.socketpair()
    sent = []

    class FakeImap:
        def socket(self):
            return client_sock

        def _new_tag(self):
            return b"T1"

        def send(self, data):
            sent.append(data)
            if b"IDLE" in data:
                server_sock.sendall(b"+ idling\r\nT1 OK IDLE terminated\r\n")

    try:
        assert imap_client.idle_wait(FakeImap(), None, max_wait=2, poll=0.05) is False
        assert any(b"DONE" in s for s in sent)
    finally:
        client_sock.close()
        server_sock.close()


def test_idle_watcher_triggers_sync_on_push(service, fake_imap, monkeypatch):
    acc = _account(service, fake_imap)
    events = []
    calls = {"idle": 0}

    class FakeIdleImap:
        capabilities = ("IMAP4REV1", "IDLE")

        def logout(self):
            events.append("logout")

    monkeypatch.setattr(service.sync, "_connect", lambda account: FakeIdleImap())
    monkeypatch.setattr(imap_client, "select_folder", lambda imap, name, readonly=False: events.append(("select", name, readonly)) or 1)

    stop_ev = threading.Event()

    def fake_idle(imap, stop=None, max_wait=0):
        calls["idle"] += 1
        if calls["idle"] == 1:
            return True
        stop_ev.set()
        return False

    monkeypatch.setattr(imap_client, "idle_wait", fake_idle)
    monkeypatch.setattr(
        service.sync, "request_sync",
        lambda aid, **kw: events.append(("sync", aid, kw.get("scope"))) or {"started": [aid]},
    )
    service.sync._idle_account(int(acc["id"]), stop_ev)
    assert ("select", "INBOX", True) in events
    assert ("sync", int(acc["id"]), "inbox") in events
    assert calls["idle"] == 2


def test_idle_watcher_resyncs_after_timeout_without_push(service, fake_imap, monkeypatch):
    acc = _account(service, fake_imap)
    events = []
    calls = {"idle": 0}

    class FakeIdleImap:
        capabilities = ("IMAP4REV1", "IDLE")

        def logout(self):
            events.append("logout")

    monkeypatch.setattr(service.sync, "_connect", lambda account: FakeIdleImap())
    monkeypatch.setattr(imap_client, "select_folder", lambda imap, name, readonly=False: events.append(("select", name, readonly)) or 1)

    stop_ev = threading.Event()

    def fake_idle(imap, stop=None, max_wait=0):
        calls["idle"] += 1
        if calls["idle"] == 1:
            return False  # IDLE 超时/服务器正常结束，没有收到推送
        stop_ev.set()
        return False

    monkeypatch.setattr(imap_client, "idle_wait", fake_idle)
    # 跳过 tight-loop 保护里的 1s 等待
    monkeypatch.setattr(stop_ev, "wait", lambda timeout=None: False)
    monkeypatch.setattr(
        service.sync, "request_sync",
        lambda aid, **kw: events.append(("sync", aid, kw.get("scope"))) or {"started": [aid]},
    )
    service.sync._idle_account(int(acc["id"]), stop_ev)
    assert ("sync", int(acc["id"]), "inbox") in events
    assert calls["idle"] == 2


def test_idle_watcher_skips_when_not_supported(service, fake_imap, monkeypatch):
    acc = _account(service, fake_imap)

    class NoIdleImap:
        capabilities = ("IMAP4REV1",)

        def logout(self):
            pass

    monkeypatch.setattr(service.sync, "_connect", lambda account: NoIdleImap())
    service.sync._idle_account(int(acc["id"]), threading.Event())
    assert int(acc["id"]) in service.sync._idle_skip


def test_request_sync_pending_while_already_syncing(service, fake_imap):
    acc = _account(service, fake_imap)
    aid = int(acc["id"])
    with service.sync._lock:
        service.sync._syncing.add(aid)
    try:
        res = service.sync.request_sync(aid)
        assert res["started"] == []
        assert res["running"] == [aid]
        assert aid in service.sync._pending
        assert service.sync.status()["pending"] == [aid]
    finally:
        with service.sync._lock:
            service.sync._syncing.discard(aid)
            service.sync._pending.discard(aid)


def test_sync_account_runs_pending_followup(service, fake_imap, monkeypatch):
    acc = _account(service, fake_imap)
    calls = []
    orig = service.sync.sync_account

    def counting(account_id, force=False, **kwargs):
        calls.append(account_id)
        return orig(account_id, force, **kwargs)

    monkeypatch.setattr(service.sync, "sync_account", counting)
    with service.sync._lock:
        service.sync._pending.add(int(acc["id"]))
    counting(int(acc["id"]))
    deadline = time.time() + 3
    while time.time() < deadline and len(calls) < 2:
        time.sleep(0.02)
    assert len(calls) >= 2
    while time.time() < deadline and service.sync.is_syncing(int(acc["id"])):
        time.sleep(0.02)


def test_inbox_quick_sync_only_touches_inbox(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("旧收件", "a", date_ts=1700000001))
    state.add_message("已发送", make_raw("旧已发", "s", sender_email="user@example.com", date_ts=1700000002))
    acc = _account(svc, fake_imap)

    assert svc.sync.sync_account(acc["id"])["ok"]
    state.commands.clear()
    state.add_message("INBOX", make_raw("新收件", "b", date_ts=1700000003))
    state.add_message("已发送", make_raw("新已发", "t", sender_email="user@example.com", date_ts=1700000004))

    res = svc.sync.sync_account(acc["id"], scope="inbox")
    assert res == {"ok": True, "fetched": 1}
    inbox = [r["subject"] for r in svc.db.query("SELECT subject FROM messages WHERE folder='INBOX' ORDER BY uid")]
    sent = [r["subject"] for r in svc.db.query("SELECT subject FROM messages WHERE folder='已发送' ORDER BY uid")]
    assert inbox == ["旧收件", "新收件"]
    assert sent == ["旧已发"]

    cmds = [c.split() for c in state.commands if c.strip()]
    assert not any(len(c) > 1 and c[1].upper() == "LIST" for c in cmds)
    selects = [c for c in cmds if len(c) > 1 and c[1].upper() == "SELECT"]
    assert len(selects) == 1 and "INBOX" in selects[0]
    search = [c for c in state.commands if "UID SEARCH" in c.upper()]
    assert search and all(" ALL" not in c.upper() for c in search)
    assert any("BODY.PEEK[]" in c.upper() for c in state.commands)


def test_inbox_quick_sync_uses_uidnext_shortcut(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("已有", "a", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]

    state.commands.clear()
    res = svc.sync.sync_account(acc["id"], scope="inbox")
    assert res == {"ok": True, "fetched": 0}
    assert any("SELECT" in c.upper() and "INBOX" in c for c in state.commands)
    assert not any("UID SEARCH" in c.upper() for c in state.commands)
    assert not any("FETCH" in c.upper() for c in state.commands)


def test_inbox_quick_sync_defers_reconcile_until_due(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("保留", "a", date_ts=1700000001))
    state.add_message("INBOX", make_raw("将删除", "b", date_ts=1700000002))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    assert svc.sync.sync_account(aid)["ok"]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 2

    state.folders["INBOX"]["messages"].pop(1)
    state.commands.clear()
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 0}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 2
    assert not any("UID SEARCH ALL" in c.upper() for c in state.commands)

    svc.db.execute("UPDATE folders SET last_reconcile_at=0 WHERE account_id=? AND name='INBOX'", (aid,))
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 0}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 1
    folder = svc.db.query_one("SELECT * FROM folders WHERE account_id=? AND name='INBOX'", (aid,))
    assert folder["last_reconcile_at"] and folder["last_reconcile_at"] > 0
    assert any("UID SEARCH ALL" in c.upper() for c in state.commands)


def test_inbox_quick_sync_backlog_advances_without_skipping(service, fake_imap, monkeypatch):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("起点", "a", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    assert svc.sync.sync_account(aid)["ok"]
    for i in range(505):
        state.add_message("INBOX", make_raw(f"积压{i}", "x", date_ts=1700000002 + i))

    seen: list[list[int]] = []
    monkeypatch.setattr(
        imap_client, "fetch_messages",
        lambda imap, uids, chunk=8: seen.append(list(uids)) or [],
    )
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 0}
    assert seen[0] == list(range(2, 502))
    folder = svc.db.query_one("SELECT last_uid FROM folders WHERE account_id=? AND name='INBOX'", (aid,))
    assert folder["last_uid"] == 501
    # 500 封整批拉取失败也要进入重试表（旧实现因 len(to_fetch)==500 不收集失败项）
    assert svc.db.get_meta(svc.sync._backfill_retry_key(aid, "INBOX"), "") != ""

    base = len(seen)
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 0}
    assert seen[base] == list(range(502, 507))
    folder = svc.db.query_one("SELECT last_uid FROM folders WHERE account_id=? AND name='INBOX'", (aid,))
    assert folder["last_uid"] == 506


def test_full_sync_backfills_older_messages(service, fake_imap):
    svc, state = service, fake_imap.state
    for i in range(5):
        state.add_message("INBOX", make_raw(f"旧邮件{i}", f"正文{i}", date_ts=1700000000 + i))
    acc = _account(svc, fake_imap)
    svc.config.initial_sync = 3

    assert svc.sync.sync_account(acc["id"]) == {"ok": True, "fetched": 3}
    rows = svc.db.query("SELECT uid, subject FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["uid"] for r in rows] == [3, 4, 5]

    assert svc.sync.sync_account(acc["id"], scope="full") == {"ok": True, "fetched": 2}
    rows = svc.db.query("SELECT uid, subject FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["uid"] for r in rows] == [1, 2, 3, 4, 5]
    assert [r["subject"] for r in rows] == [f"旧邮件{i}" for i in range(5)]


def test_background_sync_backfills_inbox_but_not_sent(service, fake_imap):
    svc, state = service, fake_imap.state
    for i in range(5):
        state.add_message("INBOX", make_raw(f"收件{i}", "x", date_ts=1700000000 + i))
        state.add_message("已发送", make_raw(f"已发{i}", "y", sender_email="user@example.com", date_ts=1700001000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 3

    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 6}
    svc.db.execute("UPDATE folders SET last_reconcile_at=0 WHERE account_id=?", (aid,))
    assert svc.sync.sync_account(aid, scope="background") == {"ok": True, "fetched": 2}
    inbox = svc.db.query("SELECT uid FROM messages WHERE folder='INBOX' ORDER BY uid")
    sent = svc.db.query("SELECT uid FROM messages WHERE folder='已发送' ORDER BY uid")
    assert [r["uid"] for r in inbox] == [1, 2, 3, 4, 5]
    assert [r["uid"] for r in sent] == [3, 4, 5]

    # 手动 full 同步才补齐已发送等非收件箱文件夹
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 2}
    sent = svc.db.query("SELECT uid FROM messages WHERE folder='已发送' ORDER BY uid")
    assert [r["uid"] for r in sent] == [1, 2, 3, 4, 5]


def test_backfill_respects_batch_limit(service, fake_imap, monkeypatch):
    svc, state = service, fake_imap.state
    monkeypatch.setattr(sync_module, "BACKFILL_BATCH", 2)
    for i in range(5):
        state.add_message("INBOX", make_raw(f"批次{i}", "x", date_ts=1700000000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 1

    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 1}
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 2}
    rows = svc.db.query("SELECT uid FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["uid"] for r in rows] == [3, 4, 5]
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 2}
    rows = svc.db.query("SELECT uid FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["uid"] for r in rows] == [1, 2, 3, 4, 5]


def test_backfill_gives_up_after_bounded_retries_on_unfetchable_uid(service, fake_imap, monkeypatch):
    svc, state = service, fake_imap.state
    for i in range(5):
        state.add_message("INBOX", make_raw(f"容错{i}", "x", date_ts=1700000000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 3
    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 3}

    orig = imap_client.fetch_messages
    attempted: list[int] = []

    def unfetchable(imap, uids, chunk=8):
        attempted.extend(uids)
        return [it for it in orig(imap, uids, chunk) if int(it["uid"]) != 2]

    monkeypatch.setattr(imap_client, "fetch_messages", unfetchable)
    # 第 1 轮：批量拉 + 单封补拉均拿不到 uid=2，记入 retry 表但不影响 uid=1 入库
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 1}
    rows = svc.db.query("SELECT uid FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["uid"] for r in rows] == [1, 3, 4, 5]
    assert attempted == [2, 1, 2]
    assert svc.db.get_meta(svc.sync._backfill_retry_key(aid, "INBOX"), "") != ""

    # 继续重试到上限（BACKFILL_MAX_RETRIES=3）后放弃，之后每轮对账不再碰坏 UID
    attempted.clear()
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 0}
    assert attempted == [2]
    attempted.clear()
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 0}
    assert attempted == [2]
    assert svc.db.get_meta(svc.sync._backfill_retry_key(aid, "INBOX"), "") == ""
    attempted.clear()
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 0}
    assert attempted == []


def test_backfill_recovers_flaky_server_fetch(service, fake_imap, monkeypatch):
    # 模拟 139 偶发在批量响应里漏掉正常邮件：第一次批量漏掉 uid=2，单封补拉即可恢复
    svc, state = service, fake_imap.state
    for i in range(5):
        state.add_message("INBOX", make_raw(f"偶发{i}", "x", date_ts=1700000000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 3
    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 3}

    orig = imap_client.fetch_messages

    def flaky_batch(imap, uids, chunk=8):
        items = orig(imap, uids, chunk)
        if len(uids) > 1:
            return [it for it in items if int(it["uid"]) != 2]
        return items

    monkeypatch.setattr(imap_client, "fetch_messages", flaky_batch)
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 2}
    rows = svc.db.query("SELECT uid FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["uid"] for r in rows] == [1, 2, 3, 4, 5]
    assert svc.db.get_meta(svc.sync._backfill_retry_key(aid, "INBOX"), "") == ""


def test_backfill_retries_transient_ingest_failure(service, fake_imap, monkeypatch):
    svc, state = service, fake_imap.state
    for i in range(4):
        state.add_message("INBOX", make_raw(f"瞬断{i}", "x", date_ts=1700000000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 2
    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 2}

    import xmail.sync as sync_mod
    orig_ingest = sync_mod.ingest_message
    fails_left = {"n": 2}

    def flaky_ingest(*args, **kwargs):
        if kwargs.get("uid") == 1 and fails_left["n"] > 0:
            fails_left["n"] -= 1
            raise RuntimeError("simulated transient disk error")
        return orig_ingest(*args, **kwargs)

    monkeypatch.setattr(sync_mod, "ingest_message", flaky_ingest)
    # 批量失败 + 当轮单封补拉失败（共失败 2 次），记入跨轮重试
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 1}
    rows = svc.db.query("SELECT uid FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["uid"] for r in rows] == [2, 3, 4]

    # 下一轮重试表里只剩 uid=1，不重复拉已入库的 uid=2
    monkeypatch.setattr(sync_mod, "ingest_message", orig_ingest)
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 1}
    rows = svc.db.query("SELECT uid FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [r["uid"] for r in rows] == [1, 2, 3, 4]
    assert svc.db.get_meta(svc.sync._backfill_retry_key(aid, "INBOX"), "") == ""


def test_backfill_skips_rules_on_historical_messages(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_folder("垃圾邮件", special="\\Junk")
    for i in range(5):
        subject = f"订阅归档{i}" if i < 3 else f"日常邮件{i}"
        raw = (
            f"From: News <news@news.example>\r\nTo: user@example.com\r\n"
            f"Subject: {subject}\r\nDate: Mon, 13 Nov 2023 00:00:0{i} +0000\r\n\r\n正文{i}\r\n"
        ).encode("utf-8")
        state.add_message("INBOX", raw)
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.create_rule({
        "name": "订阅归档入垃圾箱", "account_id": aid,
        "match_subject": "订阅归档", "action_move": "junk",
    })
    svc.config.initial_sync = 2

    # 首同步拉到最新 2 封（不匹配规则），留在 INBOX
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 2}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 2

    # 回填的旧邮件不触发「新邮件规则」，避免把历史归档重新搬运
    assert svc.sync.sync_account(aid, scope="inbox", _force_reconcile=True) == {"ok": True, "fetched": 3}
    inbox = svc.db.query("SELECT subject FROM messages WHERE folder='INBOX' ORDER BY date_ts")
    assert [r["subject"] for r in inbox] == ["订阅归档0", "订阅归档1", "订阅归档2", "日常邮件3", "日常邮件4"]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='垃圾邮件'") == 0

    # 游标已归零后，即便有旧邮件后来被移出 INBOX，也不会被当缺失邮件拉回
    svc.db.execute("UPDATE messages SET folder='归档', folder_role='archive' WHERE subject='订阅归档0'")
    assert svc.sync.sync_account(aid, scope="inbox", _force_reconcile=True) == {"ok": True, "fetched": 0}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 4


def test_manual_inbox_sync_force_reconciles_without_touching_other_folders(service, fake_imap):
    svc, state = service, fake_imap.state
    for i in range(5):
        state.add_message("INBOX", make_raw(f"收件{i}", "x", date_ts=1700000000 + i))
        state.add_message("已发送", make_raw(f"已发{i}", "y", sender_email="user@example.com", date_ts=1700001000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 2
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 4}
    # full 已把已发送游标推满但本地仍只有最近 2 封；INBOX 同样只有最近 2 封
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 2
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='已发送'") == 2
    # last_reconcile_at 刚更新，普通快路径不会对账
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 0}

    # 手动点击同步：强制对账 INBOX 并立即补齐旧邮件，但不拉取其他文件夹
    assert svc.sync.sync_account(aid, scope="inbox", _force_reconcile=True) == {"ok": True, "fetched": 3}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 5
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='已发送'") == 2


def test_uidvalidity_reset_clears_backfill_cursor(service, fake_imap):
    svc, state = service, fake_imap.state
    for i in range(5):
        state.add_message("INBOX", make_raw(f"旧{i}", "x", date_ts=1700000000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 2
    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 2}

    state.uidvalidity = 500
    state.folders["INBOX"] = {"uidvalidity": 500, "next_uid": 1, "messages": {}, "special": ""}
    for i in range(5):
        state.add_message("INBOX", make_raw(f"新{i}", "y", date_ts=1700001000 + i))
    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 2}
    assert svc.db.get_meta(svc.sync._backfill_key(aid, "INBOX"), "") == ""
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 3}
    rows = svc.db.query("SELECT uidvalidity, subject FROM messages WHERE folder='INBOX' ORDER BY uid")
    assert [(r["uidvalidity"], r["subject"]) for r in rows] == [(500, f"新{i}") for i in range(5)]


def test_sync_all_uses_bounded_concurrency(service, fake_imap, monkeypatch):
    for i in range(4):
        add_account(
            service, email=f"user{i}@example.com", username="user@example.com",
            imap_host="127.0.0.1", imap_port=fake_imap.port, imap_security="none",
            smtp_host="127.0.0.1", smtp_port=fake_imap.port, smtp_security="none",
        )
    state = {"active": 0, "max": 0, "calls": [], "queue": []}
    lock = threading.Lock()

    def fake_sync(account_id, force=False, scope="full", **kwargs):
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
            state["calls"].append((int(account_id), scope))
            state["queue"].append(bool(kwargs.get("_queue_if_busy")))
        time.sleep(0.15)
        with lock:
            state["active"] -= 1
        return {"ok": True}

    monkeypatch.setattr(service.sync, "sync_account", fake_sync)
    service.config.sync_workers = 2
    start = time.monotonic()
    service.sync.sync_all()
    elapsed = time.monotonic() - start
    assert len(state["calls"]) == 4
    assert all(scope == "background" for _, scope in state["calls"])
    assert all(state["queue"])
    assert state["max"] == 2
    assert elapsed < 0.55


def test_background_sync_queues_when_account_busy(service, fake_imap):
    svc = service
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    with svc.sync._lock:
        svc.sync._syncing.add(aid)
    try:
        res = svc.sync.sync_account(aid, scope="background", _queue_if_busy=True)
        assert res["skipped"] is True
        with svc.sync._lock:
            assert aid in svc.sync._pending
            assert svc.sync._pending_scope[aid] == "background"
    finally:
        with svc.sync._lock:
            svc.sync._syncing.discard(aid)
            svc.sync._pending.discard(aid)
            svc.sync._pending_scope.pop(aid, None)
            svc.sync._pending_force.discard(aid)


def test_pending_followup_cleared_when_stopping(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("停止前收件", "x", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    with svc.sync._lock:
        svc.sync._pending.add(aid)
        svc.sync._pending_scope[aid] = "inbox"
    svc.sync._stop.set()
    assert svc.sync.sync_account(aid, scope="inbox")["ok"]
    st = svc.sync.status()
    assert st["syncing"] == [] and st["pending"] == []


# ============================================================
# 代码审查修复回归（批 C：P1-2 / P1-3 / P1-4 / P1-5 / P1-6 / P1-7 / P2-10）
# ============================================================
def test_rule_restore_folder_failure_aborts_sync_round(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_folder("归档", special="\\Archive")
    state.add_message("INBOX", make_raw("第一封", "a", date_ts=1700000001))
    state.add_message("INBOX", make_raw("第二封", "b", date_ts=1700000002))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    # 同一封邮件连续命中两条规则：规则 1 移出 INBOX，规则 2 需要远端标星 → 选中归档夹后恢复 INBOX 失败
    svc.create_rule({
        "name": "先归档", "priority": 1, "match_subject": "第一封",
        "action_move": "archive", "stop_processing": 0,
    })
    svc.create_rule({
        "name": "再标星", "priority": 2, "match_subject": "第一封",
        "action_star": 1,
    })
    state.fail_select_at["INBOX"] = {2}  # 第 2 次 SELECT INBOX（规则 finally 恢复选中夹）注入失败

    res = svc.sync.sync_account(aid, scope="inbox")
    assert res["ok"] is False and "restore folder" in res["error"]
    # 恢复选中夹失败即中止本轮：第二封不入库（不会在错误选中的文件夹上按 INBOX UID 执行 STORE/MOVE）
    rows = svc.db.query("SELECT subject, folder, folder_role FROM messages ORDER BY id")
    assert [(r["subject"], r["folder"], r["folder_role"]) for r in rows] == [("第一封", "归档", "archive")]
    assert state.select_counts["INBOX"] == 2
    assert state.select_counts["归档"] == 1
    assert not any("UID STORE" in c.upper() and " 2 " in c for c in state.commands)


def test_fetch_ignores_unexpected_uids_in_main_and_backfill(service, fake_imap, monkeypatch):
    svc, state = service, fake_imap.state
    for i in range(3):
        state.add_message("INBOX", make_raw(f"旧{i}", "x", date_ts=1700000000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 1
    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 1}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 1

    # 回填：请求的是旧 UID（1、2），服务端却返回 uid 999 → 白名单丢弃，不入库
    calls: list[list[int]] = []

    def stray(imap, uids, chunk=8):
        calls.append(list(uids))
        return [{"uid": 999, "flags": set(), "raw": make_raw("错夹报文", "y", date_ts=1700000005), "internaldate": ""}]

    monkeypatch.setattr(imap_client, "fetch_messages", stray)
    assert svc.sync.sync_account(aid, scope="inbox", _force_reconcile=True) == {"ok": True, "fetched": 0}
    assert calls and 1 in calls[0] and 2 in calls[0]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE uid=999") == 0
    assert svc.db.scalar("SELECT COUNT(*) FROM messages") == 1

    # 主拉：新增 uid 4，服务端只返回 uid 999 → 同样不入库，uid 4 进入重试表
    state.add_message("INBOX", make_raw("新邮件", "z", date_ts=1700000006))
    calls.clear()
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 0}
    assert calls and 4 in calls[0]
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE uid=999") == 0
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE uid=4") == 0
    retry = json.loads(svc.db.get_meta(svc.sync._backfill_retry_key(aid, "INBOX"), "{}"))
    assert retry.get("4") == 1


def test_bulk_move_partial_success_keeps_failed_row_state(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_folder("归档", special="\\Archive")
    for i in range(3):
        state.add_message("INBOX", make_raw(f"移动{i}", "x", date_ts=1700000001 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    assert svc.sync.sync_account(aid)["ok"]
    m1, m2, m3 = [r["id"] for r in svc.db.query("SELECT id FROM messages WHERE folder='INBOX' ORDER BY uid")]
    label = svc.create_label({"name": "保留标签"})
    assert svc.bulk_action([m1, m2, m3], "add_label", label_id=label["id"])["updated"] == 3
    until = svc._now() + 3600
    assert svc.snooze_messages([m2], until)["updated"] == 1

    state.fail_move_uids.add(2)  # uid=2 的 MOVE 与回退 COPY 都被拒
    res = svc.bulk_action([m1, m2, m3], "archive")
    assert res == {"ok": True, "updated": 2, "skipped": 1}
    rows = {r["id"]: r for r in svc.db.query("SELECT * FROM messages WHERE id IN (?,?,?)", (m1, m2, m3))}
    assert rows[m1]["folder"] == "归档" and rows[m1]["folder_role"] == "archive" and rows[m1]["uid"] is not None
    assert rows[m3]["folder"] == "归档" and rows[m3]["uid"] is not None
    # 失败的那封保持原文件夹 / 标签 / 稍后提醒
    assert rows[m2]["folder"] == "INBOX" and rows[m2]["uid"] == 2
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM message_labels WHERE message_id=? AND label_id=?", (m2, label["id"])
    ) == 1
    assert rows[m2]["snoozed_until"] == until
    assert svc.db.scalar("SELECT COUNT(*) FROM jobs WHERE dedupe_key=?", (f"snooze:{m2}",)) == 1
    assert state.count("INBOX") == 1 and state.count("归档") == 2

    # 强制对账不会把失败的 INBOX 行当「远端已删」清理
    svc.db.execute("UPDATE folders SET last_reconcile_at=0 WHERE account_id=? AND name='INBOX'", (aid,))
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 0}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE id=?", (m2,)) == 1
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM message_labels WHERE message_id=? AND label_id=?", (m2, label["id"])
    ) == 1
    assert svc.db.scalar("SELECT snoozed_until FROM messages WHERE id=?", (m2,)) == until


def test_permanent_delete_expunge_failure_returns_502_and_keeps_local(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("垃圾箱", make_raw("废纸篓邮件", "x", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]
    mid = svc.db.scalar("SELECT id FROM messages WHERE folder='垃圾箱'")
    assert svc.db.scalar("SELECT folder_role FROM messages WHERE id=?", (mid,)) == "trash"

    state.fail_expunge = True  # UID EXPUNGE 与普通 EXPUNGE 都返回 NO
    with pytest.raises(ApiError) as excinfo:
        svc.bulk_action([mid], "delete")
    assert excinfo.value.status == 502 and "永久删除邮件失败" in str(excinfo.value)
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE id=?", (mid,)) == 1
    assert state.count("垃圾箱") == 1

    state.fail_expunge = False
    assert svc.bulk_action([mid], "delete") == {"ok": True, "updated": 1}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE id=?", (mid,)) == 0
    assert state.count("垃圾箱") == 0


def test_move_without_copyuid_claims_uid_inline(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_folder("归档", special="\\Archive")
    state.add_folder("所有邮件", special="\\All")
    state.add_message("INBOX", make_raw("归档邮件", "a", date_ts=1700000001))
    noid = make_raw("无ID邮件", "b", date_ts=1700000002).replace(b"Message-ID:", b"X-Removed-Message-ID:")
    state.add_message("INBOX", noid)
    acc = _account(svc, fake_imap)
    assert svc.sync.sync_account(acc["id"])["ok"]
    rows = {r["subject"]: r["id"] for r in svc.db.query("SELECT id, subject FROM messages WHERE folder='INBOX'")}
    label = svc.create_label({"name": "保留标签"})
    svc.bulk_action(list(rows.values()), "add_label", label_id=label["id"])

    state.no_copyuid = True  # MOVE 成功但不返回 COPYUID
    # 普通归档：本地 uid=NULL 后当场内联同步目标文件夹，认领新 UID
    assert svc.bulk_action([rows["归档邮件"]], "archive") == {"ok": True, "updated": 1}
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (rows["归档邮件"],))
    assert row["folder"] == "归档" and row["folder_role"] == "archive" and row["uid"] is not None
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM message_labels WHERE message_id=? AND label_id=?", (row["id"], label["id"])
    ) == 1
    assert state.count("归档") == 1

    # 移到 role='all' 的文件夹：无 Message-ID 邮件走 claim_null_uid 认领，不产生重复行
    assert svc.bulk_action([rows["无ID邮件"]], "move", folder="所有邮件") == {"ok": True, "updated": 1}
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (rows["无ID邮件"],))
    assert row["folder"] == "所有邮件" and row["folder_role"] == "all" and row["uid"] is not None
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='所有邮件'") == 1
    assert svc.db.scalar(
        "SELECT COUNT(*) FROM message_labels WHERE message_id=? AND label_id=?", (row["id"], label["id"])
    ) == 1
    assert state.count("所有邮件") == 1


def test_to_fetch_500_partial_failure_collects_retry_without_overwriting_old(service, fake_imap, monkeypatch):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("起点", "a", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 1
    assert svc.sync.sync_account(aid) == {"ok": True, "fetched": 1}
    # 预置一条旧重试记录：uid=2 已失败 1 次
    svc.db.set_meta(svc.sync._backfill_retry_key(aid, "INBOX"), json.dumps({"2": 1}))
    for i in range(500):
        state.add_message("INBOX", make_raw(f"积压{i}", "x", date_ts=1700000002 + i))

    orig = imap_client.fetch_messages

    def drop_two(imap, uids, chunk=8):
        return [it for it in orig(imap, uids, chunk) if int(it["uid"]) not in (2, 3)]

    monkeypatch.setattr(imap_client, "fetch_messages", drop_two)
    assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 498}
    retry = json.loads(svc.db.get_meta(svc.sync._backfill_retry_key(aid, "INBOX"), "{}"))
    # 整批 500 封时失败项照常进入重试表；旧条目次数累加而不是被清零/丢弃
    assert retry == {"2": 2, "3": 1}
    folder = svc.db.query_one("SELECT last_uid FROM folders WHERE account_id=? AND name='INBOX'", (aid,))
    assert folder["last_uid"] == 501


def test_background_sync_force_reconcile_only_touches_inbox(service, fake_imap):
    svc, state = service, fake_imap.state
    for i in range(3):
        state.add_message("INBOX", make_raw(f"收件{i}", "x", date_ts=1700000000 + i))
        state.add_message("已发送", make_raw(f"已发{i}", "y", sender_email="user@example.com", date_ts=1700001000 + i))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    svc.config.initial_sync = 1
    assert svc.sync.sync_account(aid, scope="full") == {"ok": True, "fetched": 2}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 1
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='已发送'") == 1
    sent_before = svc.db.query_one(
        "SELECT last_reconcile_at FROM folders WHERE account_id=? AND name='已发送'", (aid,)
    )["last_reconcile_at"]
    state.commands.clear()

    # 排队合并为 background 后仍保留 force_reconcile：INBOX 强制对账并回填历史，已发送不强制对账
    assert svc.sync.sync_account(aid, scope="background", _force_reconcile=True) == {"ok": True, "fetched": 2}
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='INBOX'") == 3
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='已发送'") == 1
    sent_after = svc.db.query_one(
        "SELECT last_reconcile_at FROM folders WHERE account_id=? AND name='已发送'", (aid,)
    )["last_reconcile_at"]
    assert sent_after == sent_before
    # 强制对账只发生在 INBOX；已发送（以及空的垃圾箱等）没有 UID SEARCH ALL
    selected = ""
    search_folders: list[str] = []
    for cmd in state.commands:
        parts = cmd.split(" ", 2)
        op = parts[1].upper() if len(parts) > 1 else ""
        if op in ("SELECT", "EXAMINE"):
            selected = parts[2] if len(parts) > 2 else ""
        elif "UID SEARCH ALL" in cmd.upper():
            search_folders.append(selected)
    assert search_folders and "INBOX" in search_folders[0]
    sent_encoded = encode_mutf7("已发送")
    assert all("已发送" not in f and sent_encoded not in f for f in search_folders)


def test_sync_flags_publishes_change_event(service, fake_imap):
    svc, state = service, fake_imap.state
    state.add_message("INBOX", make_raw("标记邮件", "x", date_ts=1700000001))
    acc = _account(svc, fake_imap)
    aid = int(acc["id"])
    assert svc.sync.sync_account(aid)["ok"]
    state.folders["INBOX"]["messages"][1]["flags"] |= {"\\Seen", "\\Flagged"}
    svc.db.execute("UPDATE folders SET last_reconcile_at=0 WHERE account_id=? AND name='INBOX'", (aid,))
    q = svc.events.subscribe()
    try:
        assert svc.sync.sync_account(aid, scope="inbox") == {"ok": True, "fetched": 0}
        events = []
        while not q.empty():
            events.append(q.get_nowait())
    finally:
        svc.events.unsubscribe(q)
    row = svc.db.query_one("SELECT seen, flagged FROM messages WHERE folder='INBOX'")
    assert (row["seen"], row["flagged"]) == (1, 1)
    assert any(
        e["kind"] == "change" and e.get("scope") == "messages" and e.get("action") == "sync-flags"
        and e.get("folder") == "INBOX"
        for e in events
    )
