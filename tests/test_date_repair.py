"""无 Date 头邮件的日期兜底与存量时间修复测试。"""
from __future__ import annotations

import email.utils
import imaplib
import time

import pytest

from fakes import FakeIMAPServer
from helpers import add_account, make_raw
from xmail import date_repair, imap_client, parser
from datetime import timezone

from xmail.store import ingest_message


def _strip_date(raw: bytes, replacement: bytes = b"") -> bytes:
    out = []
    for line in raw.split(b"\r\n"):
        if line.lower().startswith(b"date:"):
            if replacement:
                out.append(replacement)
            continue
        out.append(line)
    return b"\r\n".join(out)


def _received_line(ts: int) -> str:
    dt_str = email.utils.formatdate(ts, usegmt=True)
    return f"from mail.example.com by mx.example.com with ESMTP id abc; {dt_str}"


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


# ---------------- parser 日期兜底优先级 ----------------


def test_parse_internaldate_ts_formats():
    expected = 1496322348  # 2017-06-01 21:05:48 +0800
    assert parser.parse_internaldate_ts("1-Jun-2017 21:05:48 +0800") == expected
    assert parser.parse_internaldate_ts('INTERNALDATE "01-Jun-2017 21:05:48 +0800"') == expected
    assert parser.parse_internaldate_ts(b'"01-Jun-2017 21:05:48 +0800"') == expected
    assert parser.parse_internaldate_ts(email.utils.parsedate_to_datetime("Thu, 01 Jun 2017 21:05:48 +0800")) == expected
    assert parser.parse_internaldate_ts(None) == 0
    assert parser.parse_internaldate_ts("") == 0
    assert parser.parse_internaldate_ts("not a date") == 0


def test_date_header_wins_over_internaldate_and_received():
    date_ts = 1600000000
    idate_ts = 1500000000
    rcv_ts = 1400000000
    raw = make_raw("有 Date", date_ts=date_ts, headers={"Received": _received_line(rcv_ts)})
    p = parser.parse_raw_message(raw, internaldate=f'"{imaplib.Time2Internaldate(idate_ts).strip(chr(34))}"')
    assert p["date_ts"] == date_ts
    dt = email.utils.parsedate_to_datetime(p["date_raw"])
    assert int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()) == date_ts


@pytest.mark.parametrize("replacement", [b"", b"Date:"])
def test_missing_or_empty_date_prefers_internaldate(replacement):
    idate_ts = 1496322348
    rcv_ts = 1450000000
    raw = _strip_date(
        make_raw("139 新人礼包", date_ts=1496322400, headers={"Received": _received_line(rcv_ts)}),
        replacement,
    )
    p = parser.parse_raw_message(raw, internaldate="01-Jun-2017 21:05:48 +0800")
    assert p["date_ts"] == idate_ts
    assert p["date_raw"]  # 兜底时也补 date_raw 标签
    # INTERNALDATE 支持带引号的 IMAP 原样字符串
    p2 = parser.parse_raw_message(raw, internaldate='"1-Jun-2017 21:05:48 +0800"')
    assert p2["date_ts"] == idate_ts


def test_missing_date_falls_back_to_received_then_now():
    rcv_ts = 1496322348
    raw = _strip_date(make_raw("无 Date", date_ts=1500000000, headers={"Received": _received_line(rcv_ts)}))
    p = parser.parse_raw_message(raw)
    assert p["date_ts"] == rcv_ts

    raw_bad_top = _strip_date(
        make_raw(
            "顶层 Received 无分号日期",
            date_ts=1500000000,
            headers={"Received": _received_line(rcv_ts)},
        )
    )
    # 把第一条 Received 换成无分号，验证会继续看下一条
    raw_bad_top = raw_bad_top.replace(
        f"Received: {_received_line(rcv_ts)}".encode("utf-8"),
        b"Received: from broken.example.com",
        1,
    )
    assert parser.parse_raw_message(raw_bad_top)["date_ts"] == rcv_ts

    bare = _strip_date(make_raw("什么都没有", date_ts=1500000000))
    before = int(time.time())
    ts = parser.parse_raw_message(bare)["date_ts"]
    after = int(time.time())
    assert before <= ts <= after


# ---------------- IMAP fetch_messages 透传 INTERNALDATE ----------------


def test_fetch_messages_parses_internaldate(service, fake_imap):
    state = fake_imap.state
    raw = _strip_date(make_raw("无 Date 头", date_ts=1500000000))
    idate_ts = 1496322348
    uid = state.add_message("INBOX", raw, internaldate=idate_ts)
    acc = _account(service, fake_imap)
    row = service.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    imap = service.sync._connect(row)
    try:
        imap.select("INBOX", readonly=True)
        items = imap_client.fetch_messages(imap, [uid])
    finally:
        imap.logout()
    assert len(items) == 1
    assert items[0]["uid"] == uid
    p = parser.parse_raw_message(items[0]["raw"], internaldate=items[0].get("internaldate"))
    assert p["date_ts"] == idate_ts


def test_sync_ingests_internaldate_for_missing_date(service, fake_imap):
    state = fake_imap.state
    idate_ts = 1496322348
    raw = _strip_date(make_raw("139 会员福利", date_ts=1500000000))
    state.add_message("INBOX", raw, internaldate=idate_ts)
    state.add_message("INBOX", make_raw("正常邮件", date_ts=1700000000))
    acc = _account(service, fake_imap)

    res = service.sync.sync_account(acc["id"])
    assert res["ok"] is True
    row = service.db.query_one("SELECT date_ts, date_raw FROM messages WHERE subject='139 会员福利'")
    assert row is not None
    assert int(row["date_ts"]) == idate_ts
    assert row["date_raw"]


# ---------------- 存量修复 ----------------


def _insert_raw_message(db, data_dir, account_id, raw, folder="INBOX", uid=None, internaldate=None):
    mid = ingest_message(db, data_dir, account_id, folder, raw, uid=uid, internaldate=internaldate)
    # 模拟旧版本：无 Date 头时 date_raw='' 且 date_ts 是入库时刻
    db.execute("UPDATE messages SET date_ts=?, date_raw='' WHERE id=?", (1798388428, mid))
    return mid


def test_repair_missing_dates_local_then_remote_and_idempotent(service, tmp_path):
    db = service.db
    aid = db.execute(
        "INSERT INTO accounts(email,display_name,provider,imap_host,created_at) "
        "VALUES('a@139.com','139','custom','127.0.0.1',1)"
    ).lastrowid

    rcv_ts = 1496322348
    remote_ts = 1627348800
    keep_ts = 1700000000

    m_local = _insert_raw_message(
        db, service.data_dir, int(aid),
        _strip_date(make_raw("本地 Received 可恢复", date_ts=1500000000, headers={"Received": _received_line(rcv_ts)})),
        uid=1,
    )
    m_null_raw = _insert_raw_message(
        db, service.data_dir, int(aid),
        _strip_date(make_raw("无 Received 需远端", date_ts=1500000000)),
        uid=9,
    )
    m_keep = ingest_message(db, service.data_dir, int(aid), "INBOX", make_raw("正常 Date", date_ts=keep_ts), uid=20)
    m_unresolvable = _insert_raw_message(
        db, service.data_dir, int(aid),
        _strip_date(make_raw("无法恢复", date_ts=1500000000)),
        uid=99,
    )

    calls: list[tuple[int, str, list[int]]] = []

    def fetcher(account_id, folder, uids):
        calls.append((account_id, folder, uids))
        return {9: remote_ts} if folder == "INBOX" else {}

    stats = date_repair.repair_missing_dates(db, service.data_dir, fetch_internaldates=fetcher)
    assert stats["skipped"] == 0
    assert stats["scanned"] == 3
    assert stats["repaired_local"] == 1
    assert stats["repaired_remote"] == 1
    assert stats["remaining"] == 1
    # 只有无 Received 的 m_null_raw 走了远端（m_unresolvable 也走了远端，合并为同一批）
    assert calls == [(int(aid), "INBOX", [9, 99])]

    r1 = db.query_one("SELECT date_ts, date_raw FROM messages WHERE id=?", (m_local,))
    assert int(r1["date_ts"]) == rcv_ts and r1["date_raw"]
    r2 = db.query_one("SELECT date_ts, date_raw FROM messages WHERE id=?", (m_null_raw,))
    assert int(r2["date_ts"]) == remote_ts and r2["date_raw"]
    r3 = db.query_one("SELECT date_ts FROM messages WHERE id=?", (m_keep,))
    assert int(r3["date_ts"]) == keep_ts
    r4 = db.query_one("SELECT date_ts FROM messages WHERE id=?", (m_unresolvable,))
    assert int(r4["date_ts"]) == 1798388428

    # 远端查询本身成功（只是个别 UID 在服务端查不到）即视为完成，避免每次启动反复全量重扫；剩余残留可用 force 重跑
    assert db.get_meta(date_repair.REPAIR_META_KEY, "") == "1"

    skipped = date_repair.repair_missing_dates(
        db, service.data_dir, fetch_internaldates=lambda a, f, u: pytest.fail("不应再次拉取远端")
    )
    assert skipped["skipped"] == 1

    forced = date_repair.repair_missing_dates(
        db, service.data_dir, fetch_internaldates=lambda a, f, u: {99: 1496320000}, force=True
    )
    assert forced["skipped"] == 0 and forced["scanned"] == 1 and forced["remaining"] == 0
    assert int(db.query_one("SELECT date_ts FROM messages WHERE id=?", (m_unresolvable,))["date_ts"]) == 1496320000


def test_repair_does_not_clobber_concurrent_ingest_and_retries_transient_errors(service):
    db = service.db
    aid = db.execute(
        "INSERT INTO accounts(email,display_name,provider,imap_host,created_at) "
        "VALUES('b@139.com','139b','custom','127.0.0.1',1)"
    ).lastrowid
    mid = _insert_raw_message(
        db, service.data_dir, int(aid), _strip_date(make_raw("远端查询期间被重新同步", date_ts=1500000000)), uid=7
    )

    # 模拟远端查询期间，主同步线程已把这封重新入库写入真实日期
    def fetcher_but_row_already_fixed(account_id, folder, uids):
        db.execute("UPDATE messages SET date_ts=?, date_raw=? WHERE id=?", (1600000123, "Sat, 13 Sep 2020 09:07:03 -0000", mid))
        return {7: 1496322348}

    stats = date_repair.repair_missing_dates(db, service.data_dir, fetch_internaldates=fetcher_but_row_already_fixed)
    assert stats["repaired_remote"] == 0
    row = db.query_one("SELECT date_ts, date_raw FROM messages WHERE id=?", (mid,))
    assert int(row["date_ts"]) == 1600000123 and row["date_raw"] == "Sat, 13 Sep 2020 09:07:03 -0000"
    assert db.get_meta(date_repair.REPAIR_META_KEY, "") == "1"

    # 远端连接异常（last_error=True）→ 不写完成标记，retryable=1 供后台有限重试
    db.set_meta(date_repair.REPAIR_META_KEY, "")
    db.execute("UPDATE messages SET date_ts=?, date_raw='' WHERE id=?", (1798388428, mid))

    def failing(account_id, folder, uids):
        failing.last_error = True  # type: ignore[attr-defined]
        return {}

    failing.last_error = False  # type: ignore[attr-defined]
    stats2 = date_repair.repair_missing_dates(db, service.data_dir, fetch_internaldates=failing)
    assert stats2["retryable"] == 1
    assert db.get_meta(date_repair.REPAIR_META_KEY, "") != "1"

    # 非 force 重跑（模拟后台下一轮）：成功后写完成标记并补齐
    stats3 = date_repair.repair_missing_dates(db, service.data_dir, fetch_internaldates=lambda a, f, u: {7: 1496322348})
    assert stats3["repaired_remote"] == 1 and stats3["retryable"] == 0
    assert db.get_meta(date_repair.REPAIR_META_KEY, "") == "1"


def test_imap_internaldate_fetcher_readonly_and_close(service, fake_imap):
    state = fake_imap.state
    state.add_folder("其他文件夹/QQ邮件订阅")
    idate_ts = 1496322348
    uid1 = state.add_message("INBOX", _strip_date(make_raw("m1", date_ts=1500000000)), internaldate=idate_ts)
    uid2 = state.add_message("INBOX", _strip_date(make_raw("m2", date_ts=1500000000)), internaldate=idate_ts + 60)
    uid3 = state.add_message(
        "其他文件夹/QQ邮件订阅", _strip_date(make_raw("m3", date_ts=1500000000)), internaldate=idate_ts + 120
    )
    acc = _account(service, fake_imap)

    connect_calls = []
    orig_connect = service.sync._connect

    def counting_connect(row):
        imap = orig_connect(row)
        connect_calls.append(imap)
        return imap

    service.sync._connect = counting_connect  # type: ignore[method-assign]
    fetcher = date_repair.IMAPInternaldateFetcher(service.db, service.sync)
    try:
        assert fetcher(acc["id"], "INBOX", [uid1, uid2]) == {uid1: idate_ts, uid2: idate_ts + 60}
        # 同账户不同文件夹复用同一条 IMAP 连接（只 select 新文件夹，不重复登录）
        assert fetcher(acc["id"], "其他文件夹/QQ邮件订阅", [uid3]) == {uid3: idate_ts + 120}
        assert fetcher(acc["id"], "INBOX", [uid1]) == {uid1: idate_ts}
        assert len(connect_calls) == 1

        # 切换到不存在的文件夹抛异常时关闭并移除缓存连接，不泄漏会话
        assert fetcher(acc["id"], "不存在的文件夹", [999]) == {}
        assert fetcher.last_error is True
        assert fetcher._conns == {}
        assert connect_calls[0].state == "LOGOUT"
        # 已读状态未被改变（只读 SELECT + 非 BODY 拉取）
        assert r"\Seen" not in state.folders["INBOX"]["messages"][uid1]["flags"]
        assert r"\Seen" not in state.folders["INBOX"]["messages"][uid2]["flags"]
    finally:
        fetcher.close()


def test_background_date_repair_once_publishes_change_and_retries(service, monkeypatch):
    events: list[tuple] = []
    monkeypatch.setattr(service.sync, "_publish", lambda kind, **data: events.append((kind, data)))
    outcomes = iter([
        {"repaired_local": 2, "repaired_remote": 0, "remaining": 2, "retryable": 1},
        {"repaired_local": 0, "repaired_remote": 2, "remaining": 0, "retryable": 0},
    ])
    monkeypatch.setattr(
        date_repair, "repair_missing_dates",
        lambda db, data_dir, sync_manager=None: next(outcomes),
    )
    service.sync._date_repair_stop.clear()
    # 跳过 3s / 60s 等待
    monkeypatch.setattr(service.sync._date_repair_stop, "wait", lambda timeout=None: False)
    service.sync._date_repair_once()
    assert events == [
        ("change", {"scope": "messages", "action": "date-repair"}),
        ("change", {"scope": "messages", "action": "date-repair"}),
    ]


def test_ingest_rollback_keeps_existing_raw_file(service, monkeypatch):
    from xmail import store as store_mod

    db = service.db
    aid = db.execute(
        "INSERT INTO accounts(email,display_name,provider,imap_host,created_at) "
        "VALUES('c@example.com','c','custom','127.0.0.1',1)"
    ).lastrowid
    raw = make_raw("固定文件名", date_ts=1600000000)
    mid = ingest_message(db, service.data_dir, int(aid), "INBOX", raw, uid=5)
    before_path = db.query_one("SELECT raw_path FROM messages WHERE id=?", (mid,))["raw_path"]
    before_bytes = store_mod.raw_abs(service.data_dir, before_path).read_bytes()

    # 用更直接的方式：monkeypatch _sync_attachment_rows 抛错触发真实 db.tx 回滚
    def boom(*args, **kwargs):
        raise RuntimeError("boom after raw write")

    monkeypatch.setattr(store_mod, "_sync_attachment_rows", boom)
    with pytest.raises(RuntimeError):
        ingest_message(db, service.data_dir, int(aid), "INBOX", raw + b"\nX-New: 1\n", uid=5)
    assert store_mod.raw_abs(service.data_dir, before_path).is_file()
    assert store_mod.raw_abs(service.data_dir, before_path).read_bytes() == before_bytes


# ---------------- P2-1 暂停账户 / FETCH NO 不能当完成 ----------------


def test_repair_records_disabled_accounts_and_rechecks_after_enable(service):
    db = service.db
    aid = int(
        db.execute(
            "INSERT INTO accounts(email,display_name,provider,imap_host,created_at,enabled) "
            "VALUES('paused@139.com','paused','custom','127.0.0.1',1,0)"
        ).lastrowid
    )
    mid = _insert_raw_message(
        db, service.data_dir, aid,
        _strip_date(make_raw("暂停账户邮件", date_ts=1500000000)), uid=5,
    )
    calls: list[tuple[int, str, list[int]]] = []

    def fetcher(a, f, u):
        calls.append((a, f, u))
        return {5: 1496322348}

    stats = date_repair.repair_missing_dates(db, service.data_dir, fetch_internaldates=fetcher)
    assert calls == []  # 暂停账户不发起查询
    assert stats["remaining"] == 1
    assert db.get_meta(date_repair.REPAIR_META_KEY, "") == "1"
    assert db.get_meta(date_repair.UNCHECKED_META_KEY, None) == f"[{aid}]"

    # 仍暂停：每轮都会重新看一眼，但依旧不能查，也不当作完成
    stats2 = date_repair.repair_missing_dates(db, service.data_dir, fetch_internaldates=fetcher)
    assert calls == [] and stats2["skipped"] == 0
    assert db.get_meta(date_repair.UNCHECKED_META_KEY, None) == f"[{aid}]"

    # 启用后自动补查（无需 force）
    db.execute("UPDATE accounts SET enabled=1 WHERE id=?", (aid,))
    stats3 = date_repair.repair_missing_dates(db, service.data_dir, fetch_internaldates=fetcher)
    assert calls == [(aid, "INBOX", [5])]
    assert stats3["repaired_remote"] == 1 and stats3["remaining"] == 0
    assert db.get_meta(date_repair.UNCHECKED_META_KEY, None) == "[]"
    assert int(db.query_one("SELECT date_ts FROM messages WHERE id=?", (mid,))["date_ts"]) == 1496322348

    # 待查列表清空后才真正跳过
    stats4 = date_repair.repair_missing_dates(
        db, service.data_dir, fetch_internaldates=lambda a, f, u: pytest.fail("不应再次拉取远端")
    )
    assert stats4["skipped"] == 1


def test_repair_legacy_completion_marker_without_unchecked_key_reruns_once(service):
    db = service.db
    aid = int(
        db.execute(
            "INSERT INTO accounts(email,display_name,provider,imap_host,created_at) "
            "VALUES('legacy@139.com','legacy','custom','127.0.0.1',1)"
        ).lastrowid
    )
    mid = _insert_raw_message(
        db, service.data_dir, aid,
        _strip_date(make_raw("旧版本完成标记", date_ts=1500000000)), uid=8,
    )
    # 旧版本只写完成标记，没有 UNCHECKED 键 → 自动重扫一次并补写待查列表
    db.set_meta(date_repair.REPAIR_META_KEY, "1")
    db.delete_meta(date_repair.UNCHECKED_META_KEY)
    calls: list[list[int]] = []
    stats = date_repair.repair_missing_dates(
        db, service.data_dir,
        fetch_internaldates=lambda a, f, u: calls.append(u) or {8: 1496322348},
    )
    assert stats["skipped"] == 0 and stats["repaired_remote"] == 1
    assert calls == [[8]]
    assert db.get_meta(date_repair.UNCHECKED_META_KEY, None) == "[]"
    assert int(db.query_one("SELECT date_ts FROM messages WHERE id=?", (mid,))["date_ts"]) == 1496322348


class _NoFetchImap:
    """select/response 正常、但 UID FETCH 一律 NO 的假连接。"""

    def __init__(self) -> None:
        self.logged_out = False
        self.selects: list[str] = []

    def select(self, mailbox: str, readonly: bool = False):
        self.selects.append(str(mailbox))
        return "OK", [b"1"]

    def response(self, key: str):
        return key, [b"1"]

    def uid(self, command: str, *args: object):
        if command == "FETCH":
            return "NO", [b"temporary failure"]
        return "OK", [b""]

    def logout(self) -> None:
        self.logged_out = True


def test_imap_internaldate_fetcher_fetch_no_keeps_connection_and_retries(service, monkeypatch):
    db = service.db
    aid = int(
        db.execute(
            "INSERT INTO accounts(email,display_name,provider,imap_host,created_at) "
            "VALUES('nofetch@139.com','nofetch','custom','127.0.0.1',1)"
        ).lastrowid
    )
    _insert_raw_message(
        db, service.data_dir, aid,
        _strip_date(make_raw("FETCH NO", date_ts=1500000000)), uid=11,
    )
    fake = _NoFetchImap()
    monkeypatch.setattr(service.sync, "_connect", lambda account: fake)
    fetcher = date_repair.IMAPInternaldateFetcher(db, service.sync)
    try:
        assert fetcher(aid, "INBOX", [11]) == {}
        assert fetcher.last_error is True
        assert fake.logged_out is False  # FETCH NO 不丢弃连接
        assert aid in fetcher._conns
    finally:
        fetcher.close()
    assert fake.logged_out is True

    fake2 = _NoFetchImap()
    monkeypatch.setattr(service.sync, "_connect", lambda account: fake2)
    stats = date_repair.repair_missing_dates(db, service.data_dir, sync_manager=service.sync)
    assert stats["retryable"] == 1
    assert db.get_meta(date_repair.REPAIR_META_KEY, "") != "1"


# ---------------- P2-2 literal 之后的 trailer 解析 ----------------


def test_fetch_messages_reads_uid_flags_internaldate_from_literal_trailer():
    raw = b"Subject: trailer\r\n\r\nbody\r\n"

    class TrailerImap:
        def uid(self, command: str, *args: object):
            assert command == "FETCH"
            return "OK", [
                (b"* 1 FETCH (BODY[] {%d}\r\n" % len(raw), raw),
                b' UID 42 FLAGS (\\Seen \\Flagged) INTERNALDATE "01-Jun-2017 21:05:48 +0800")\r\n',
            ]

    items = imap_client.fetch_messages(TrailerImap(), [42])
    assert len(items) == 1
    assert items[0]["uid"] == 42
    assert items[0]["raw"] == raw
    assert items[0]["flags"] == {"\\seen", "\\flagged"}
    assert items[0]["internaldate"] == "01-Jun-2017 21:05:48 +0800"


def test_bare_message_without_date_keeps_date_raw_empty_for_later_repair(service):
    raw = _strip_date(make_raw("无任何日期头", date_ts=1500000000))
    p = parser.parse_raw_message(raw)
    assert p["date_raw"] == ""
    before = int(time.time())
    assert before - 5 <= p["date_ts"] <= int(time.time()) + 5

    aid = int(
        service.db.execute(
            "INSERT INTO accounts(email,display_name,provider,imap_host,created_at) "
            "VALUES('bare@139.com','bare','custom','127.0.0.1',1)"
        ).lastrowid
    )
    mid = ingest_message(service.db, service.data_dir, aid, "INBOX", raw, uid=3)
    row = service.db.query_one("SELECT date_raw FROM messages WHERE id=?", (mid,))
    assert row["date_raw"] == ""
    stats = date_repair.repair_missing_dates(
        service.db, service.data_dir,
        fetch_internaldates=lambda a, f, u: {3: 1496322348},
    )
    assert stats["repaired_remote"] == 1
    row2 = service.db.query_one("SELECT date_ts, date_raw FROM messages WHERE id=?", (mid,))
    assert int(row2["date_ts"]) == 1496322348 and row2["date_raw"]
