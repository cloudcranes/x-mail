"""HTTP API 集成测试：静态资源、鉴权、账户、邮件、上传、OAuth 配置。"""
from __future__ import annotations

import base64
import io
import json
import threading
import time
import zipfile
from types import SimpleNamespace

import pytest
import requests

from helpers import add_account, make_config, make_raw
from xmail.server import create_server
from xmail.store import ingest_message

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


@pytest.fixture
def secure_web(tmp_path):
    env = _start(tmp_path)
    setattr(env.config, PW_FIELD, "s3cret-pw")
    try:
        yield env
    finally:
        _stop(env)


def _session(base, **headers):
    s = requests.Session()
    s.headers.update({"Connection": "close", **headers})
    s.base = base  # type: ignore[attr-defined]
    return s


def test_static_files_headers_and_health(web):
    s = _session(web.base)
    r = s.get(web.base + "/api/health")
    assert r.status_code == 200 and r.json() == {"ok": True, "name": "x-mail", "version": "1.0.0"}
    # 客户端请求关闭连接时，响应明确回显 Connection: close
    r = requests.get(web.base + "/api/health", headers={"Connection": "close"})
    assert r.status_code == 200 and r.headers.get("Connection", "").lower() == "close"

    r = s.get(web.base + "/")
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("text/html")
    assert "Content-Security-Policy" in r.headers and "default-src 'self'" in r.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert "X-Mail" in r.text and "/static/js/core.js" in r.text

    for path, ctype in (("/static/js/core.js", "text/javascript"), ("/static/styles.css", "text/css"), ("/static/js/app.js", "text/javascript")):
        r = s.get(web.base + path)
        assert r.status_code == 200, path
        assert r.headers["Content-Type"].startswith(ctype)
        assert "Content-Security-Policy" not in r.headers
    assert s.get(web.base + "/favicon.ico").status_code == 204

    # 路径穿越与不存在的路径
    for path in ("/static/..%2f..%2fapp.py", "/static/../app.py", "/static//etc/passwd", "/app.py", "/nope", "/static/js/missing.js"):
        r = s.get(web.base + path)
        assert r.status_code == 404, path
    assert s.get(web.base + "/api/nope").status_code == 404
    assert s.post(web.base + "/api/health", json={}).status_code == 404
    assert s.post(web.base + "/static/index.html").status_code == 404
    assert s.get(web.base + "/api/auth/status").json() == {"required": False, "authenticated": True, "demo": False, "version": "1.0.0"}


def test_static_cache_gzip_etag_304_and_head(web):
    base = web.base
    raw = requests.get(base + "/static/styles.css", headers={"Accept-Encoding": "identity"})
    assert raw.status_code == 200 and "Content-Encoding" not in raw.headers
    assert raw.headers.get("Vary") == "Accept-Encoding"
    plain_etag = raw.headers.get("ETag")
    assert plain_etag and plain_etag.endswith('"')

    gz = requests.get(base + "/static/styles.css", headers={"Accept-Encoding": "gzip"})
    assert gz.status_code == 200
    assert gz.headers.get("Content-Encoding") == "gzip"
    assert gz.headers.get("Vary") == "Accept-Encoding"
    assert "Content-Security-Policy" not in gz.headers
    assert gz.content == raw.content
    gz_etag = gz.headers.get("ETag")
    assert gz_etag and gz_etag != plain_etag and gz_etag.endswith('-gz"')

    again = requests.get(base + "/static/styles.css", headers={"Accept-Encoding": "gzip", "If-None-Match": gz_etag})
    assert again.status_code == 304 and again.content == b""
    assert again.headers.get("ETag") == gz_etag
    weak = requests.get(base + "/static/styles.css", headers={"Accept-Encoding": "gzip", "If-None-Match": "W/" + gz_etag})
    assert weak.status_code == 304
    stale = requests.get(base + "/static/styles.css", headers={"Accept-Encoding": "gzip", "If-None-Match": '"stale"'})
    assert stale.status_code == 200 and stale.headers.get("Content-Encoding") == "gzip"

    head = requests.head(base + "/static/js/core.js", headers={"Accept-Encoding": "gzip"})
    assert head.status_code == 200
    assert head.headers.get("Content-Encoding") == "gzip"
    assert "Content-Security-Policy" not in head.headers
    assert int(head.headers.get("Content-Length") or 0) > 0
    assert head.content == b""

    html = requests.get(base + "/", headers={"Accept-Encoding": "gzip"})
    assert html.status_code == 200 and html.headers.get("Content-Encoding") == "gzip"
    assert "default-src 'self'" in html.headers.get("Content-Security-Policy", "")
    assert "/static/js/core.js" in html.text


def test_json_gzip_vary_and_head(web):
    base = web.base
    svc = web.service
    acc = add_account(svc)
    for i in range(12):
        ingest_message(
            svc.db, svc.data_dir, acc["id"], "INBOX",
            make_raw(f"Gzip message {i}", "正文" * 300, message_id=f"<gzip-{i}@example.com>", date_ts=1700000000 + i),
        )
    url = base + "/api/messages?view=inbox&threads=0&limit=50"
    plain = requests.get(url, headers={"Accept-Encoding": "identity"})
    assert plain.status_code == 200 and "Content-Encoding" not in plain.headers
    assert plain.headers.get("Vary") == "Accept-Encoding"
    gz = requests.get(url, headers={"Accept-Encoding": "gzip"})
    assert gz.status_code == 200
    assert gz.headers.get("Content-Encoding") == "gzip"
    assert gz.headers.get("Vary") == "Accept-Encoding"
    assert gz.json() == plain.json()
    small = requests.get(base + "/api/health", headers={"Accept-Encoding": "gzip"})
    assert small.status_code == 200 and "Content-Encoding" not in small.headers


def test_overview_providers_and_accounts_crud(web):
    s = _session(web.base)
    ov = s.get(web.base + "/api/overview").json()
    assert ov["accounts"] == [] and ov["demo"] is False
    assert ov["counts"] == {
        "inbox": 0, "unread": 0, "starred": 0, "attachments": 0,
        "sent": 0, "archive": 0, "junk": 0, "trash": 0,
    }
    assert ov["folders"] == []
    assert ov["categories"] == {"important": 0, "code": 0, "bill": 0, "notice": 0, "promo": 0, "social": 0}
    assert ov["sync"]["syncing"] == [] and ov["sync"]["pending"] == []
    assert ov["sync"]["errors"] == {} and ov["sync"]["seq"] == 0

    providers = s.get(web.base + "/api/providers").json()["providers"]
    by_key = {p["key"]: p for p in providers}
    assert len(providers) == 13 and {"qq", "163", "139", "gmail", "outlook", "icloud", "custom"} <= set(by_key)
    assert PW_FIELD in by_key["qq"]["auth_modes"]
    assert by_key["outlook"]["auth_modes"] == ["oauth2"] and by_key["outlook"]["oauth_provider"] == "microsoft"
    assert "oauth2" in by_key["gmail"]["auth_modes"]
    assert by_key["gmail"]["oauth_configured"] is False and by_key["outlook"]["oauth_configured"] is False
    p139 = by_key["139"]
    assert p139["label"] == "139 邮箱" and p139["domains"] == ["139.com", "10086.cn"]
    assert p139["imap_port"] == 993 and p139["imap_security"] == "ssl"
    assert p139["smtp_host"] == "smtp.139.com" and p139["smtp_port"] == 465 and p139["smtp_security"] == "ssl"
    assert PW_FIELD in p139["auth_modes"]

    def create(payload):
        return s.post(web.base + "/api/accounts", json=payload)

    base = {
        "email": "123456@qq.com", "secret": "auth-code-1", "provider": "qq", "display_name": "我的 QQ",
        "imap_host": "imap.qq.com", "imap_port": 993, "imap_security": "ssl",
        "smtp_host": "smtp.qq.com", "smtp_port": 465, "smtp_security": "ssl",
    }
    r = create({**base, "email": "bad-email"})
    assert r.status_code == 400 and "请输入有效的邮箱地址" in r.json()["error"]
    r = create({**base, "secret": ""})
    assert r.status_code == 400 and "请填写授权码/密码" in r.json()["error"]
    r = create({**base, "provider": "outlook", "auth_type": PW_FIELD})
    assert r.status_code == 400 and "不支持密码/授权码登录" in r.json()["error"]
    r = create({**base, "provider": "outlook", "auth_type": "oauth2"})
    assert r.status_code == 400 and "授权登录" in r.json()["error"]
    r = create({**base, "imap_host": ""})
    assert r.status_code == 400 and "IMAP 服务器不能为空" in r.json()["error"]
    r = create({**base, "imap_port": 70000})
    assert r.status_code == 400 and "端口范围" in r.json()["error"]
    r = create({**base, "smtp_security": "weird"})
    assert r.status_code == 400 and "加密方式" in r.json()["error"]

    r = create(base)
    assert r.status_code == 201
    acc = r.json()
    assert acc["email"] == "123456@qq.com" and acc["provider"] == "qq" and acc["provider_label"] == "QQ 邮箱"
    assert acc["is_demo"] is False and acc["auth_type"] == PW_FIELD and acc["enabled"] is True
    assert "secret" not in acc and "secret_enc" not in acc
    row = web.service.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    assert web.service.crypto.decrypt(row["secret_enc"]) == "auth-code-1"
    assert "auth-code-1" not in row["secret_enc"]

    r = create(base)
    assert r.status_code == 409 and "已添加" in r.json()["error"]

    # 未指定 provider 时按域名自动识别
    r = create({**base, "email": "someone@gmail.com", "provider": "", "display_name": ""})
    assert r.status_code == 201
    acc2 = r.json()
    assert acc2["provider"] == "gmail" and acc2["display_name"] == "someone" and acc2["color"] != acc["color"]
    assert acc2["username"] == "someone@gmail.com"

    accounts = s.get(web.base + "/api/accounts").json()["accounts"]
    assert len(accounts) == 2 and accounts[0]["unread"] == 0 and accounts[0]["total"] == 0

    r = s.patch(web.base + f"/api/accounts/{acc['id']}", json={"display_name": "新名字", "color": "#112233", "enabled": False})
    assert r.status_code == 200 and r.json()["display_name"] == "新名字" and r.json()["color"] == "#112233" and r.json()["enabled"] is False
    r = s.patch(web.base + f"/api/accounts/{acc['id']}", json={"color": "red"})
    assert r.status_code == 400 and "颜色格式无效" in r.json()["error"]
    r = s.patch(web.base + "/api/accounts/99999", json={"display_name": "x"})
    assert r.status_code == 404
    r = s.patch(web.base + f"/api/accounts/{acc['id']}", json={"enabled": True, "secret": "new-secret"})
    assert r.status_code == 200
    row = web.service.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    assert web.service.crypto.decrypt(row["secret_enc"]) == "new-secret" and row["enabled"] == 1

    assert s.delete(web.base + f"/api/accounts/{acc['id']}").json() == {"ok": True}
    assert s.delete(web.base + f"/api/accounts/{acc['id']}").status_code == 404
    assert len(s.get(web.base + "/api/accounts").json()["accounts"]) == 1


def test_messages_list_detail_attachment_and_actions(web):
    svc = web.service
    s = _session(web.base)
    acc = add_account(svc)
    aid = acc["id"]
    raw_attach = make_raw(
        "带附件", "请查收附件", sender_name="同事", sender_email="colleague@example.com", date_ts=1700000400,
        html='<p>请查收附件 <img src="https://cdn.example.com/x.png"></p>',
        attachments=[("说明.txt", "text/plain", b"hello attachment")],
    )
    m_attach = ingest_message(svc.db, svc.data_dir, aid, "INBOX", raw_attach, uid=None, flags={"\\Seen"})
    m_code = ingest_message(
        svc.db, svc.data_dir, aid, "INBOX",
        make_raw("【示例】安全验证", "您的验证码为 650321，请勿泄露。", sender_name="安全中心", sender_email="sec@example.com", date_ts=1700000300),
        uid=None,
    )
    m_bill = ingest_message(
        svc.db, svc.data_dir, aid, "INBOX",
        make_raw("电子发票已开具", "您的发票已开具。", sender_name="财务", sender_email="fin@example.com", date_ts=1700000200),
        uid=None, flags={"\\Seen"},
    )
    m_promo = ingest_message(
        svc.db, svc.data_dir, aid, "INBOX",
        make_raw(
            "周末活动 限时优惠", "全场折扣，优惠券已到账，点击领取。", sender_name="商店", sender_email="shop@example.com", date_ts=1700000100,
            headers={"List-Unsubscribe": "<mailto:unsub@example.com>"},
        ),
        uid=None, flags={"\\Seen", "\\Flagged"},
    )

    data = s.get(web.base + "/api/messages").json()
    assert data["total"] == 3 and data["unread_total"] == 1 and data["view"] == "inbox" and data["offset"] == 0
    items = data["items"]
    assert [i["id"] for i in items] == [m_attach, m_code, m_bill]
    assert [i["category"] for i in items] == ["important", "code", "bill"]
    assert items[1]["code_value"] == "650321" and items[1]["seen"] is False
    assert items[0]["has_attachments"] is True and items[0]["seen"] is True
    assert data["category_counts"] == {"important": 1, "code": 1, "bill": 1, "notice": 0, "promo": 1, "social": 0}
    promo_cat = s.get(web.base + "/api/messages?category=promo").json()
    assert promo_cat["total"] == 1 and [i["id"] for i in promo_cat["items"]] == [m_promo]
    assert promo_cat["items"][0]["flagged"] is True

    un = s.get(web.base + "/api/messages?view=unread").json()
    assert [i["id"] for i in un["items"]] == [m_code] and un["unread_total"] == 1
    starred = s.get(web.base + "/api/messages?view=starred").json()
    assert starred["total"] == 0 and starred["unread_total"] == 0 and starred["items"] == []
    starred_promo = s.get(web.base + "/api/messages?view=starred&category=promo").json()
    assert starred_promo["total"] == 1 and [i["id"] for i in starred_promo["items"]] == [m_promo]
    assert s.get(web.base + "/api/messages?view=attachments").json()["unread_total"] == 0
    assert [i["id"] for i in s.get(web.base + "/api/messages?view=attachments").json()["items"]] == [m_attach]
    cat = s.get(web.base + "/api/messages?category=code").json()
    assert cat["total"] == 1 and cat["unread_total"] == 1 and [i["id"] for i in cat["items"]] == [m_code]
    assert s.get(web.base + "/api/messages?category=bill").json()["unread_total"] == 0
    assert sum(cat["category_counts"].values()) == 4

    assert [i["id"] for i in s.get(web.base + "/api/messages?q=发票").json()["items"]] == [m_bill]
    assert s.get(web.base + "/api/messages?q=发票").json()["unread_total"] == 0
    assert [i["id"] for i in s.get(web.base + "/api/messages?q=发票+已开具").json()["items"]] == [m_bill]
    assert s.get(web.base + "/api/messages?q=example.com").json()["total"] == 3
    assert s.get(web.base + "/api/messages?q=example.com&category=promo").json()["total"] == 1
    assert s.get(web.base + "/api/messages?q=%25").json()["total"] == 0
    assert s.get(web.base + "/api/messages?q=不存在的词").json()["total"] == 0
    assert s.get(web.base + f"/api/messages?account_id={aid}").json()["total"] == 3
    assert s.get(web.base + "/api/messages?account_id=999").json()["total"] == 0

    page = s.get(web.base + "/api/messages?limit=2&offset=1").json()
    assert [i["id"] for i in page["items"]] == [m_code, m_bill] and page["total"] == 3 and page["limit"] == 2 and page["offset"] == 1
    assert s.get(web.base + "/api/messages?limit=1000").json()["limit"] == 100

    assert s.get(web.base + "/api/messages?view=bogus").status_code == 400
    assert s.get(web.base + "/api/messages?category=bogus").status_code == 400
    assert s.get(web.base + "/api/messages?account_id=abc").status_code == 400

    # 详情
    detail = s.get(web.base + f"/api/messages/{m_attach}").json()
    assert detail["subject"] == "带附件" and detail["category_label"] == "重要"
    assert detail["has_remote_images"] is True and detail["has_attachments"] is True
    assert "Content-Security-Policy" in detail["html"] and "default-src 'none'" in detail["html"]
    assert "img-src data: https: http:" in detail["html_images"]
    assert 'data-xmail-src="https://cdn.example.com/x.png"' in detail["html"]
    assert detail["html_images"].count("https://cdn.example.com/x.png") == 1
    assert detail["attachments"] == [{"idx": 0, "filename": "说明.txt", "content_type": "text/plain", "size": 16, "inline": False, "content_id": ""}]
    assert detail["plain_text"] == "请查收附件"
    assert detail["account"]["id"] == aid and detail["seen"] is True
    assert s.get(web.base + "/api/messages/99999").status_code == 404

    # 附件下载
    r = s.get(web.base + f"/api/messages/{m_attach}/attachments/0")
    assert r.status_code == 200 and r.content == b"hello attachment"
    assert r.headers["Content-Type"].startswith("text/plain")
    assert "filename*=UTF-8''%E8%AF%B4%E6%98%8E.txt" in r.headers["Content-Disposition"]
    assert r.headers["Content-Disposition"].startswith("attachment;")
    assert s.get(web.base + f"/api/messages/{m_attach}/attachments/5").status_code == 404
    assert s.get(web.base + f"/api/messages/{m_code}/attachments/0").status_code == 404

    # 操作
    act = lambda ids, action: s.post(web.base + "/api/messages/action", json={"ids": ids, "action": action})
    assert act([m_code], "read").json() == {"ok": True, "updated": 1}
    assert s.get(web.base + f"/api/messages/{m_code}").json()["seen"] is True
    assert s.get(web.base + "/api/messages").json()["unread_total"] == 0
    assert act([m_code], "unread").json()["updated"] == 1
    assert s.get(web.base + f"/api/messages/{m_code}").json()["seen"] is False
    assert s.get(web.base + "/api/messages").json()["unread_total"] == 1
    assert act([m_code], "star").json()["updated"] == 1
    assert s.get(web.base + f"/api/messages/{m_code}").json()["flagged"] is True
    assert act([m_code], "unstar").json()["updated"] == 1
    assert s.get(web.base + f"/api/messages/{m_code}").json()["flagged"] is False
    assert act([m_code, m_bill], "star").json()["updated"] == 2
    assert s.get(web.base + "/api/overview").json()["counts"]["starred"] == 2

    assert act([], "read").status_code == 400
    assert act(["abc"], "read").status_code == 400
    assert act([m_code], "bogus").status_code == 400
    assert act([99999], "read").status_code == 404

    assert act([m_promo], "delete").json() == {"ok": True, "updated": 1}
    assert s.get(web.base + "/api/messages").json()["total"] == 3
    moved = s.get(web.base + f"/api/messages/{m_promo}").json()
    assert moved["folder_role"] == "trash"
    assert s.get(web.base + "/api/messages", params={"view": "trash"}).json()["total"] == 1
    ov = s.get(web.base + "/api/overview").json()
    assert ov["counts"] == {
        "inbox": 3, "unread": 1, "starred": 2, "attachments": 1,
        "sent": 0, "archive": 0, "junk": 0, "trash": 1,
    }
    assert ov["accounts"][0]["total"] == 3 and ov["accounts"][0]["unread"] == 1
    assert ov["categories"]["promo"] == 0
    # 在废纸篓中再删一次 → 永久删除
    assert act([m_promo], "delete").json() == {"ok": True, "updated": 1}
    assert s.get(web.base + f"/api/messages/{m_promo}").status_code == 404
    assert s.get(web.base + "/api/messages", params={"view": "trash"}).json()["total"] == 0


def test_promo_hidden_from_main_views_and_scope_actions(web):
    svc = web.service
    s = _session(web.base)
    acc = add_account(svc)
    aid = acc["id"]
    acc2 = add_account(svc, email="other@example.com", username="other@example.com")
    aid2 = acc2["id"]

    m_keep = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "项目进度", "正常正文", sender_name="A", sender_email="a@example.com", date_ts=1700000700,
    ), uid=None, category_override="important")
    m_promo_unread = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "Re: 项目进度", "项目促销 折扣", sender_name="推广", sender_email="promo@example.com", date_ts=1700000750,
        attachments=[("promo.txt", "text/plain", b"x")],
    ), uid=None, category_override="promo", flags={"\\Flagged"})
    m_promo_seen = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "周末优惠", "优惠券", sender_name="推广", sender_email="promo@example.com", date_ts=1700000500,
    ), uid=None, category_override="promo", flags={"\\Seen"})
    m_keep2 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "另一封", "正常正文二", sender_name="B", sender_email="b@example.com", date_ts=1700000800,
    ), uid=None, category_override="important")
    m_archive_promo = ingest_message(svc.db, svc.data_dir, aid, "Archive", make_raw(
        "归档促销", "折扣", sender_name="推广", sender_email="promo@example.com", date_ts=1700000400,
    ), uid=None, category_override="promo", flags={"\\Seen", "\\Flagged"}, folder_role="archive")
    m_folder_promo = ingest_message(svc.db, svc.data_dir, aid, "项目", make_raw(
        "项目推广", "折扣", sender_name="推广", sender_email="promo@example.com", date_ts=1700000300,
    ), uid=None, category_override="promo", folder_role="custom")
    # 其他账户的新推广邮件时间最晚、ID 最大，但不应影响主视图计数与最新来信
    m_other_promo = ingest_message(svc.db, svc.data_dir, aid2, "INBOX", make_raw(
        "限时优惠", "折扣", sender_name="其他推广", sender_email="otherpromo@example.com", date_ts=1700000850,
    ), uid=None, category_override="promo", flags={"\\Seen"})
    tk = svc.db.query_one("SELECT thread_key FROM messages WHERE id=?", (m_keep,))["thread_key"]
    assert tk and tk == svc.db.query_one("SELECT thread_key FROM messages WHERE id=?", (m_promo_unread,))["thread_key"]

    # 主收件箱视图不显示推广，但分类计数保留推广入口
    main = s.get(web.base + "/api/messages").json()
    assert main["total"] == 2 and main["unread_total"] == 2
    assert [i["id"] for i in main["items"]] == [m_keep2, m_keep]
    assert main["category_counts"] == {
        "important": 2, "code": 0, "bill": 0, "notice": 0, "promo": 3, "social": 0,
    }
    promo = s.get(web.base + "/api/messages", params={"category": "promo"}).json()
    assert promo["total"] == 3 and promo["unread_total"] == 1
    assert [i["id"] for i in promo["items"]] == [m_other_promo, m_promo_unread, m_promo_seen]

    unread = s.get(web.base + "/api/messages", params={"view": "unread"}).json()
    assert [i["id"] for i in unread["items"]] == [m_keep2, m_keep] and unread["unread_total"] == 2
    unread_promo = s.get(web.base + "/api/messages", params={"view": "unread", "category": "promo"}).json()
    assert [i["id"] for i in unread_promo["items"]] == [m_promo_unread] and unread_promo["unread_total"] == 1
    starred = s.get(web.base + "/api/messages", params={"view": "starred"}).json()
    assert starred["total"] == 0 and starred["items"] == [] and starred["unread_total"] == 0
    starred_promo = s.get(web.base + "/api/messages", params={"view": "starred", "category": "promo"}).json()
    assert [i["id"] for i in starred_promo["items"]] == [m_promo_unread, m_archive_promo]
    assert starred_promo["unread_total"] == 1
    attachments = s.get(web.base + "/api/messages", params={"view": "attachments"}).json()
    assert attachments["total"] == 0 and attachments["items"] == []
    attachments_promo = s.get(web.base + "/api/messages", params={"view": "attachments", "category": "promo"}).json()
    assert [i["id"] for i in attachments_promo["items"]] == [m_promo_unread]

    # 会话聚合、展开与分类筛选使用同一推广过滤规则
    threaded = s.get(web.base + "/api/messages", params={"threads": "1"}).json()
    assert threaded["threaded"] is True and threaded["total"] == 2 and threaded["message_total"] == 2
    assert threaded["unread_total"] == 2
    assert [i["id"] for i in threaded["items"]] == [m_keep2, m_keep]
    keep_thread = threaded["items"][1]
    assert keep_thread["thread_key"] == tk and keep_thread["thread_count"] == 1
    assert keep_thread["thread_ids"] == [m_keep] and keep_thread["thread_unread"] == 1
    assert keep_thread["thread_unread_ids"] == [m_keep]
    assert keep_thread["thread_flagged"] is False
    exp = s.get(web.base + "/api/messages", params={"thread": tk}).json()
    assert [i["id"] for i in exp["items"]] == [m_keep] and exp["total"] == 1 and exp["unread_total"] == 1
    assert exp["category_counts"]["promo"] == 0
    exp_promo = s.get(web.base + "/api/messages", params={"thread": tk, "category": "promo"}).json()
    assert [i["id"] for i in exp_promo["items"]] == [m_promo_unread]
    assert exp_promo["total"] == 1 and exp_promo["unread_total"] == 1
    promo_threaded = s.get(web.base + "/api/messages", params={"threads": "1", "category": "promo"}).json()
    assert promo_threaded["total"] == 3 and promo_threaded["message_total"] == 3
    assert promo_threaded["unread_total"] == 1
    assert [i["id"] for i in promo_threaded["items"]] == [m_other_promo, m_promo_unread, m_promo_seen]
    tp = promo_threaded["items"][1]
    assert tp["thread_count"] == 1 and tp["thread_ids"] == [m_promo_unread]
    assert tp["thread_unread_ids"] == [m_promo_unread]
    assert tp["thread_flagged"] is True and tp["thread_unread"] == 1
    unread_threaded = s.get(web.base + "/api/messages", params={"threads": "1", "view": "unread"}).json()
    assert unread_threaded["total"] == 2 and unread_threaded["message_total"] == 2
    assert unread_threaded["unread_total"] == 2
    assert s.get(web.base + "/api/messages", params={"threads": "1", "view": "starred"}).json()["total"] == 0
    assert s.get(web.base + "/api/messages", params={"threads": "1", "view": "attachments"}).json()["total"] == 0

    # 搜索、账户过滤与分类范围同样先排除主视图中的推广
    q = s.get(web.base + "/api/messages", params={"q": "项目"}).json()
    assert [i["id"] for i in q["items"]] == [m_keep] and q["total"] == 1 and q["unread_total"] == 1
    assert q["category_counts"]["important"] == 1 and q["category_counts"]["promo"] == 1
    q_promo = s.get(web.base + "/api/messages", params={"q": "项目", "category": "promo"}).json()
    assert [i["id"] for i in q_promo["items"]] == [m_promo_unread] and q_promo["total"] == 1
    assert s.get(web.base + "/api/messages", params={"q": "优惠"}).json()["total"] == 0
    assert s.get(web.base + "/api/messages", params={"q": "优惠", "category": "promo"}).json()["total"] == 2
    assert s.get(web.base + "/api/messages", params={"q": "is:starred"}).json()["total"] == 0
    assert [i["id"] for i in s.get(web.base + "/api/messages", params={
        "q": "is:starred", "category": "promo",
    }).json()["items"]] == [m_promo_unread]
    assert s.get(web.base + "/api/messages", params={"q": "example.com"}).json()["total"] == 2
    assert s.get(web.base + "/api/messages", params={
        "q": "example.com", "category": "promo",
    }).json()["total"] == 3

    acc_main = s.get(web.base + "/api/messages", params={"account_id": aid}).json()
    assert [i["id"] for i in acc_main["items"]] == [m_keep2, m_keep]
    assert acc_main["category_counts"]["promo"] == 2
    acc_promo = s.get(web.base + "/api/messages", params={
        "account_id": aid, "category": "promo",
    }).json()
    assert [i["id"] for i in acc_promo["items"]] == [m_promo_unread, m_promo_seen]
    assert s.get(web.base + "/api/messages", params={"account_id": aid2}).json()["total"] == 0
    assert [i["id"] for i in s.get(web.base + "/api/messages", params={
        "account_id": aid2, "category": "promo",
    }).json()["items"]] == [m_other_promo]

    # 仅收件箱类主视图隐藏推广；归档与自定义文件夹仍可见
    archive = s.get(web.base + "/api/messages", params={"view": "archive"}).json()
    assert [i["id"] for i in archive["items"]] == [m_archive_promo] and archive["total"] == 1
    folder = s.get(web.base + "/api/messages", params={
        "view": "folder", "account_id": aid, "folder": "项目",
    }).json()
    assert [i["id"] for i in folder["items"]] == [m_folder_promo]
    assert folder["total"] == 1 and folder["unread_total"] == 1

    # 概览、账户与最新来信计数排除推广；分类总数保留
    ov = s.get(web.base + "/api/overview").json()
    assert ov["counts"] == {
        "inbox": 2, "unread": 2, "starred": 0, "attachments": 0,
        "sent": 0, "archive": 1, "junk": 0, "trash": 0,
    }
    assert ov["categories"] == {
        "important": 2, "code": 0, "bill": 0, "notice": 0, "promo": 3, "social": 0,
    }
    assert ov["latest_inbox"]["id"] == m_keep2 and ov["latest_inbox"]["subject"] == "另一封"
    by_id = {a["id"]: a for a in ov["accounts"]}
    assert (by_id[aid]["total"], by_id[aid]["unread"]) == (2, 2)
    assert (by_id[aid2]["total"], by_id[aid2]["unread"]) == (0, 0)
    accounts_api = {a["id"]: (a["total"], a["unread"]) for a in s.get(web.base + "/api/accounts").json()["accounts"]}
    assert accounts_api == {aid: (2, 2), aid2: (0, 0)}

    def scope_action(action, scope):
        r = s.post(web.base + "/api/messages/action", json={"action": action, "scope": scope})
        assert r.status_code == 200
        return r.json()

    def row_state(mid):
        r = svc.db.query_one("SELECT seen, flagged FROM messages WHERE id=?", (mid,))
        return bool(r["seen"]), bool(r["flagged"])

    # 主范围批量操作跳过隐藏的推广邮件，推广分类范围仍可单独处理
    assert scope_action("unstar", {"view": "inbox"}) == {"ok": True, "updated": 0, "remaining": 0}
    assert row_state(m_promo_unread) == (False, True)
    assert scope_action("unstar", {"view": "inbox", "category": "promo"}) == {
        "ok": True, "updated": 1, "remaining": 0,
    }
    assert row_state(m_promo_unread) == (False, False)
    assert row_state(m_archive_promo) == (True, True)

    assert scope_action("read", {"view": "inbox", "q": "项目"}) == {
        "ok": True, "updated": 1, "remaining": 0,
    }
    assert row_state(m_keep)[0] is True and row_state(m_keep2)[0] is False and row_state(m_promo_unread)[0] is False
    svc.db.execute("UPDATE messages SET seen=0 WHERE id=?", (m_keep,))
    assert scope_action("read", {"view": "unread"}) == {"ok": True, "updated": 2, "remaining": 0}
    assert row_state(m_keep)[0] is True and row_state(m_keep2)[0] is True and row_state(m_promo_unread)[0] is False
    assert s.get(web.base + "/api/messages").json()["unread_total"] == 0
    assert s.get(web.base + "/api/messages", params={"category": "promo"}).json()["unread_total"] == 1
    ov_after = s.get(web.base + "/api/overview").json()
    assert ov_after["counts"]["unread"] == 0
    assert {a["id"]: a["unread"] for a in ov_after["accounts"]}[aid] == 0

    assert scope_action("read", {"view": "inbox", "category": "promo"}) == {
        "ok": True, "updated": 1, "remaining": 0,
    }
    assert row_state(m_promo_unread)[0] is True
    assert s.get(web.base + "/api/messages", params={"category": "promo"}).json()["unread_total"] == 0


def test_starred_view_aggregates_archive_and_other_folders(web):
    svc = web.service
    s = _session(web.base)
    acc = add_account(svc)
    aid = acc["id"]

    m_inbox = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "收件箱星标", "正文", date_ts=1700000100,
    ), uid=None, flags={"\\Flagged"}, category_override="important")
    m_archive_plain = ingest_message(svc.db, svc.data_dir, aid, "Archive", make_raw(
        "归档未星标", "正文", date_ts=1700000150,
    ), uid=None, flags={"\\Seen"}, category_override="important", folder_role="archive")
    m_archive = ingest_message(svc.db, svc.data_dir, aid, "Archive", make_raw(
        "归档星标", "正文", date_ts=1700000200,
    ), uid=None, flags={"\\Flagged"}, category_override="important", folder_role="archive")
    m_sent = ingest_message(svc.db, svc.data_dir, aid, "Sent", make_raw(
        "已发送星标", "正文", date_ts=1700000300,
    ), uid=None, flags={"\\Flagged"}, category_override="sent", folder_role="sent")
    m_custom = ingest_message(svc.db, svc.data_dir, aid, "项目", make_raw(
        "自定义文件夹星标", "正文", date_ts=1700000400,
    ), uid=None, flags={"\\Flagged"}, category_override="important", folder_role="custom")
    m_archive_promo = ingest_message(svc.db, svc.data_dir, aid, "Archive", make_raw(
        "归档推广星标", "正文", date_ts=1700000500,
    ), uid=None, flags={"\\Flagged"}, category_override="promo", folder_role="archive")
    m_junk = ingest_message(svc.db, svc.data_dir, aid, "Junk", make_raw(
        "垃圾邮件星标", "正文", date_ts=1700000600,
    ), uid=None, flags={"\\Flagged"}, category_override="important", folder_role="junk")
    m_trash = ingest_message(svc.db, svc.data_dir, aid, "Trash", make_raw(
        "废纸篓星标", "正文", date_ts=1700000700,
    ), uid=None, flags={"\\Flagged"}, category_override="important", folder_role="trash")
    m_snoozed = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "稍后提醒星标", "正文", date_ts=1700000800,
    ), uid=None, flags={"\\Flagged"}, category_override="important")
    svc.db.execute(
        "UPDATE messages SET snoozed_until=? WHERE id=?",
        (int(time.time()) + 3600, m_snoozed),
    )

    starred = s.get(web.base + "/api/messages", params={"view": "starred"}).json()
    assert starred["total"] == 4 and starred["unread_total"] == 4
    assert [i["id"] for i in starred["items"]] == [m_custom, m_sent, m_archive, m_inbox]
    assert [i["folder_role"] for i in starred["items"]] == ["custom", "sent", "archive", "inbox"]
    assert starred["category_counts"]["sent"] == 1
    assert s.get(web.base + "/api/overview").json()["counts"]["starred"] == 4

    # 推广仍不在星标主视图，但进入推广分类后同样跨文件夹汇总
    starred_promo = s.get(web.base + "/api/messages", params={
        "view": "starred", "category": "promo",
    }).json()
    assert starred_promo["total"] == 1 and starred_promo["unread_total"] == 1
    assert [i["id"] for i in starred_promo["items"]] == [m_archive_promo]

    threaded = s.get(web.base + "/api/messages", params={"threads": "1", "view": "starred"}).json()
    assert threaded["total"] == 4 and threaded["message_total"] == 4

    # 在归档里加星标后立即出现在星标视图与侧栏计数中
    r = s.post(web.base + "/api/messages/action", json={"ids": [m_archive_plain], "action": "star"})
    assert r.json() == {"ok": True, "updated": 1}
    starred = s.get(web.base + "/api/messages", params={"view": "starred"}).json()
    assert [i["id"] for i in starred["items"]] == [
        m_custom, m_sent, m_archive, m_archive_plain, m_inbox,
    ]
    assert s.get(web.base + "/api/overview").json()["counts"]["starred"] == 5

    # 星标范围批量取消星标覆盖归档，但不触碰垃圾邮件、废纸篓、推广与稍后提醒
    r = s.post(web.base + "/api/messages/action", json={"action": "unstar", "scope": {"view": "starred"}})
    assert r.json() == {"ok": True, "updated": 5, "remaining": 0}
    flagged = lambda mid: bool(svc.db.query_one("SELECT flagged FROM messages WHERE id=?", (mid,))["flagged"])
    for mid in (m_inbox, m_archive, m_sent, m_custom, m_archive_plain):
        assert flagged(mid) is False
    for mid in (m_junk, m_trash, m_archive_promo, m_snoozed):
        assert flagged(mid) is True
    assert s.get(web.base + "/api/messages", params={"view": "starred"}).json()["total"] == 0
    assert s.get(web.base + "/api/overview").json()["counts"]["starred"] == 0


def test_uploads_send_and_demo_block(web):
    svc = web.service
    s = _session(web.base)
    r = s.post(web.base + "/api/uploads?filename=note.txt&type=text/plain", data=b"hello upload")
    assert r.status_code == 201
    up = r.json()
    assert len(up["id"]) == 32 and up["filename"] == "note.txt" and up["content_type"] == "text/plain" and up["size"] == 12
    assert s.delete(web.base + f"/api/uploads/{up['id']}").json() == {"ok": True}
    assert s.post(web.base + "/api/uploads?filename=a.txt", data=b"").status_code == 400
    r = s.post(web.base + "/api/uploads", data=b"raw bytes", headers={"Content-Type": "image/png"})
    assert r.status_code == 201 and r.json()["filename"] == "附件" and r.json()["content_type"] == "image/png"

    cur = svc.db.execute(
        "INSERT INTO accounts(email, display_name, provider, color, auth_type, secret_enc, imap_host, created_at) "
        "VALUES('demo@example.com','演示','demo','#2f6f5e','none','','',?)",
        (svc.db.now(),),
    )
    demo_id = int(cur.lastrowid)
    r = s.post(web.base + "/api/send", json={"account_id": demo_id, "to": "a@example.com", "subject": "s", "text": "t"})
    assert r.status_code == 400 and "演示账户不能发信" in r.json()["error"]
    assert s.post(web.base + "/api/send", json={"to": "a@example.com"}).status_code == 400
    assert s.post(web.base + "/api/send", data=b"not json").status_code == 400
    res = s.post(web.base + "/api/sync", json={}).json()
    assert res["started"] == [] and res["running"] == [] and res["queued"] == [] and res["scope"] == "inbox"
    res = s.post(web.base + "/api/sync", json={"scope": "full"}).json()
    assert res["scope"] == "full" and res["started"] == []
    res = s.post(web.base + f"/api/accounts/{demo_id}/sync", json={}).json()
    assert res["started"] == [] and res["running"] == [] and res["queued"] == []
    res = s.post(web.base + f"/api/accounts/{demo_id}/sync", json={"scope": "full"}).json()
    assert res["scope"] == "full" and res["started"] == []
    assert s.post(web.base + "/api/sync", json={"scope": "bogus"}).status_code == 400
    assert s.post(web.base + f"/api/accounts/{demo_id}/sync", json={"scope": "background"}).status_code == 400
    assert s.post(web.base + "/api/sync/status").status_code in (404, 405)
    st = s.get(web.base + "/api/sync/status").json()
    assert st["pending"] == [] and "syncing" in st and "seq" in st and "last_done_at" in st
    assert s.post(web.base + "/api/accounts/99999/sync", json={}).status_code == 404


def test_manual_sync_endpoint_scopes_to_selected_account(web, monkeypatch):
    s = _session(web.base)
    base = web.base
    svc = web.app.service
    calls = []

    def fake_request_sync(account_id=None, scope="inbox", force=False, force_reconcile=False):
        calls.append((account_id, scope, force, force_reconcile))
        return {"started": [account_id] if account_id is not None else [1, 2], "running": [], "queued": [],
                "scope": scope, "seq": 1}

    monkeypatch.setattr(svc.sync, "request_sync", fake_request_sync)
    cur = svc.db.execute(
        "INSERT INTO accounts(email, display_name, provider, color, auth_type, secret_enc, imap_host, created_at) "
        "VALUES('sync-scope@example.com','同步测试','custom','#2f6f5e','password','','imap.example.com',?)",
        (svc.db.now(),),
    )
    aid = int(cur.lastrowid)

    r = s.post(f"{base}/api/accounts/{aid}/sync", json={"scope": "inbox"})
    assert r.status_code == 200 and r.json()["started"] == [aid]
    assert calls[-1] == (aid, "inbox", False, True)

    r = s.post(f"{base}/api/sync", json={"scope": "inbox"})
    assert r.status_code == 200 and r.json()["started"] == [1, 2]
    assert calls[-1] == (None, "inbox", False, True)



def test_oauth_settings_and_start(web):
    s = _session(web.base)
    base = web.base
    st = s.get(base + "/api/settings/oauth").json()
    assert st["public_url"] == "" and st["redirect_uri"] == base + "/api/oauth/callback"
    assert st["providers"]["google"]["configured"] is False and st["providers"]["microsoft"]["configured"] is False
    assert "Google Cloud Console" in st["providers"]["google"]["help"]

    r = s.put(base + "/api/settings/oauth", json={"google_client_id": "cid-1", "google_client_secret": "csec-1"})
    assert r.status_code == 200
    body = r.json()
    assert body["providers"]["google"]["configured"] is True and body["providers"]["google"]["client_id"] == "cid-1"
    assert "csec-1" not in r.text
    assert s.get(base + "/api/settings/oauth").json()["providers"]["google"]["has_secret"] is True

    r = s.put(base + "/api/settings/oauth", json={"google_client_id": "cid-2"})
    assert r.json()["providers"]["google"]["configured"] is True and r.json()["providers"]["google"]["client_id"] == "cid-2"

    r = s.post(base + "/api/oauth/google/start", json={"login_hint": "me@gmail.com"})
    assert r.status_code == 200
    out = r.json()
    assert out["redirect_uri"] == base + "/api/oauth/callback"
    assert out["url"].startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert "client_id=cid-2" in out["url"] and "login_hint=me%40gmail.com" in out["url"] and "state=" in out["url"]

    r = s.post(base + "/api/oauth/microsoft/start", json={})
    assert r.status_code == 400 and "尚未配置 Microsoft OAuth 应用凭据" in r.json()["error"]

    r = s.put(base + "/api/settings/oauth", json={"public_url": "https://mail.example.com/"})
    assert r.status_code == 200 and r.json()["redirect_uri"] == "https://mail.example.com/api/oauth/callback"
    assert s.post(base + "/api/oauth/google/start", json={}).json()["redirect_uri"] == "https://mail.example.com/api/oauth/callback"
    assert s.put(base + "/api/settings/oauth", json={"public_url": "javascript:alert(1)"}).status_code == 400
    assert s.put(base + "/api/settings/oauth", json={"public_url": ""}).json()["redirect_uri"] == base + "/api/oauth/callback"

    r = s.put(base + "/api/settings/oauth", json={"clear_google_secret": True})
    assert r.json()["providers"]["google"]["configured"] is False
    assert s.post(base + "/api/oauth/google/start", json={}).status_code == 400
    assert s.get(base + "/api/providers").json()["providers"][4]["oauth_configured"] is False


def test_oauth_callback_redirects_and_success(web):
    svc = web.service
    s = _session(web.base)

    r = s.get(web.base + "/api/oauth/callback?error=access_denied&error_description=User+denied+consent", allow_redirects=False)
    assert r.status_code == 302
    loc = r.headers["Location"]
    assert loc.startswith("/?oauth=error&message=")
    assert "User%20denied%20consent" in loc

    r = s.get(web.base + "/api/oauth/callback?code=abc&state=bogus", allow_redirects=False)
    assert r.status_code == 302 and "message=" in r.headers["Location"]

    svc.oauth.save_credentials("google", "cid", "csec")
    state = svc.oauth.create_state("google", "local")
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps({"email": "callback.user@gmail.com"}).encode()).decode().rstrip("=")
    id_token = f"{header}.{payload}.sig"
    svc.oauth.exchange_code = lambda provider, code, redirect_uri: {
        "access_token": "at", "refresh_token": "rt-cb", "expires_in": 3600, "id_token": id_token,
    }
    svc.sync.request_sync = lambda account_id=None, **kwargs: {}

    r = s.get(web.base + f"/api/oauth/callback?code=code-1&state={state}", allow_redirects=False)
    assert r.status_code == 302
    row = svc.db.query_one("SELECT * FROM accounts WHERE email='callback.user@gmail.com'")
    assert row is not None and row["provider"] == "gmail" and row["auth_type"] == "oauth2"
    assert r.headers["Location"] == f"/?oauth=ok&account_id={row['id']}"
    assert svc.crypto.decrypt(row["secret_enc"]) == "rt-cb"

    # state 一次性：重放失败
    r = s.get(web.base + f"/api/oauth/callback?code=code-1&state={state}", allow_redirects=False)
    assert r.status_code == 302 and r.headers["Location"].startswith("/?oauth=error&message=")
    assert svc.db.scalar("SELECT COUNT(*) FROM accounts") == 1


def test_auth_required_flow(secure_web):
    env = secure_web
    base = env.base
    s = _session(base)

    st = s.get(base + "/api/auth/status").json()
    assert st["required"] is True and st["authenticated"] is False
    assert s.get(base + "/api/overview").status_code == 401
    assert s.get(base + "/api/overview").json()["code"] == "unauthorized"
    assert s.get(base + "/api/dashboard").status_code == 401
    assert s.get(base + "/api/messages").status_code == 401
    assert s.get(base + "/").status_code == 200
    assert s.get(base + "/api/health").status_code == 200

    r = s.post(base + "/api/auth/login", json={PW_FIELD: "wrong"})
    assert r.status_code == 401 and "访问密码不正确" in r.json()["error"]
    r = s.post(base + "/api/auth/login", json={PW_FIELD: "s3cret-pw"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403 and "跨站请求被拒绝" in r.json()["error"]
    r = s.post(base + "/api/auth/login", json={PW_FIELD: "s3cret-pw"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    r = s.post(base + "/api/auth/login", json={PW_FIELD: "s3cret-pw"}, headers={"Origin": "null"})
    assert r.status_code == 403

    r = s.post(base + "/api/auth/login", json={PW_FIELD: "s3cret-pw"}, headers={"Origin": base})
    assert r.status_code == 200 and r.json() == {"ok": True}
    cookie_header = r.headers["Set-Cookie"]
    assert "xmail_session=" in cookie_header and "HttpOnly" in cookie_header and "SameSite=Lax" in cookie_header
    assert "Path=/" in cookie_header and "Max-Age=2592000" in cookie_header and "Secure" not in cookie_header
    token = r.cookies["xmail_session"]
    assert len(token) >= 32
    # 服务端只保存令牌哈希
    assert env.service.db.query_one("SELECT * FROM sessions WHERE token_hash=?", (token,)) is None
    assert env.service.db.scalar("SELECT COUNT(*) FROM sessions") == 1

    # 未带 cookie 仍被拒绝；篡改 cookie 被拒绝
    assert requests.get(base + "/api/overview").status_code == 401
    assert requests.get(base + "/api/overview", cookies={"xmail_session": token + "x"}).status_code == 401
    assert s.get(base + "/api/auth/status").json()["authenticated"] is True

    s.cookies.set("xmail_session", token)
    assert s.get(base + "/api/overview").status_code == 200
    assert s.get(base + "/api/dashboard").status_code == 200
    assert s.get(base + "/api/providers").status_code == 200
    assert s.post(base + "/api/sync", json={}).json()["started"] == []
    # 已登录的写请求也校验来源
    r = s.post(base + "/api/messages/action", json={"ids": [1], "action": "read"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    r = s.post(base + "/api/messages/action", json={"ids": [1], "action": "read"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403

    # OAuth 回调未登录时重定向回首页并提示
    r = s.get(base + "/api/oauth/callback?code=x&state=y", allow_redirects=False, cookies={})
    assert r.status_code == 302 and r.headers["Location"].startswith("/?oauth=error&message=")

    # 登出后旧 cookie 失效
    r = s.post(base + "/api/auth/logout", headers={"Origin": base})
    assert r.status_code == 200 and "Max-Age=0" in r.headers["Set-Cookie"]
    assert env.service.db.scalar("SELECT COUNT(*) FROM sessions") == 0
    assert requests.get(base + "/api/overview", cookies={"xmail_session": token}).status_code == 401

    # 反向代理 https：Cookie 带 Secure
    r = requests.post(base + "/api/auth/login", json={PW_FIELD: "s3cret-pw"}, headers={"X-Forwarded-Proto": "https"})
    assert r.status_code == 200 and "Secure" in r.headers["Set-Cookie"]


def test_login_behind_host_rewriting_proxy(secure_web):
    base = secure_web.base
    setattr(secure_web.config, "public_url", "https://mail.example.com")
    # CDN/反代回源改写了 Host：Origin 为对外地址时仍放行
    r = requests.post(
        base + "/api/auth/login",
        json={PW_FIELD: "s3cret-pw"},
        headers={"Origin": "https://mail.example.com", "X-Forwarded-Proto": "https"},
    )
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert "Secure" in r.headers["Set-Cookie"]
    token = r.cookies["xmail_session"]
    r = requests.post(base + "/api/auth/login", json={PW_FIELD: "s3cret-pw"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    s = _session(base)
    s.cookies.set("xmail_session", token)
    st = s.get(base + "/api/settings/oauth").json()
    assert st["public_url"] == "https://mail.example.com"
    assert st["redirect_uri"] == "https://mail.example.com/api/oauth/callback"
    assert s.post(base + "/api/sync", json={}, headers={"Origin": "https://mail.example.com"}).json()["started"] == []
    assert s.post(base + "/api/sync", json={}, headers={"Origin": "https://evil.example"}).status_code == 403


def test_login_rate_limit(secure_web):
    base = secure_web.base
    for _ in range(8):
        r = requests.post(base + "/api/auth/login", json={PW_FIELD: "nope"})
        assert r.status_code == 401
    r = requests.post(base + "/api/auth/login", json={PW_FIELD: "s3cret-pw"})
    assert r.status_code == 429 and "尝试次数过多" in r.json()["error"]
    assert secure_web.service.db.scalar("SELECT COUNT(*) FROM sessions") == 0


def test_search_operators_scope_actions_and_contacts(web):
    svc = web.service
    s = _session(web.base)
    acc = add_account(svc)
    aid = acc["id"]
    m1 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "季度 报告", "请查看附件", sender_name="Alice", sender_email="alice@corp.com", date_ts=1700000500,
        attachments=[("a.txt", "text/plain", b"x")],
    ), uid=None)
    m2 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "Re: 季度 报告", "补充说明", sender_name="Bob", sender_email="bob@corp.com", date_ts=1700000400,
        cc="user@example.com",
    ), uid=None, flags={"\\Seen"})
    m3 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "发票", "本月账单", sender_name="财务", sender_email="fin@example.com", date_ts=1700000300,
    ), uid=None, flags={"\\Flagged"})
    m4 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(
        "问候", "你好", sender_name="Alice", sender_email="alice@corp.com", date_ts=1700000200,
    ), uid=None, flags={"\\Seen"})

    def ids(q):
        return [i["id"] for i in s.get(web.base + "/api/messages", params={"q": q}).json()["items"]]

    assert ids("from:alice") == [m1, m4]
    assert ids('subject:"季度 报告"') == [m1, m2]
    assert ids("has:attachment") == [m1]
    assert ids("is:unread") == [m1, m3]
    assert ids("is:starred") == [m3]
    assert ids("to:user@example.com") == [m1, m2, m3, m4]
    assert ids("from:alice is:unread") == [m1]
    assert ids("from:bob subject:报告") == [m2]
    assert ids("has:bogus") == [] and ids("foo:bar") == []
    assert ids("from:") == []

    # scope 批量：只处理仍需变化的行，支持排除
    r = s.post(web.base + "/api/messages/action", json={"action": "read", "scope": {"view": "inbox", "q": "from:alice"}})
    assert r.json() == {"ok": True, "updated": 1, "remaining": 0}
    assert s.get(web.base + f"/api/messages/{m1}").json()["seen"] is True
    r = s.post(web.base + "/api/messages/action", json={
        "action": "unread", "scope": {"view": "inbox", "q": "from:alice", "exclude_ids": [m4]},
    })
    assert r.json() == {"ok": True, "updated": 1, "remaining": 0}
    assert s.get(web.base + f"/api/messages/{m4}").json()["seen"] is True
    assert s.post(web.base + "/api/messages/action", json={"action": "read", "scope": "bad"}).status_code == 400
    # 分类也是范围过滤条件，只处理该分类内的邮件
    r = s.post(web.base + "/api/messages/action", json={"action": "read", "scope": {"view": "inbox", "category": "bill"}})
    assert r.json() == {"ok": True, "updated": 1, "remaining": 0}
    assert s.get(web.base + f"/api/messages/{m3}").json()["seen"] is True
    assert s.get(web.base + f"/api/messages/{m1}").json()["seen"] is False

    # 200 上限与 remaining
    now = svc.db.now()
    for i in range(205):
        svc.db.execute(
            "INSERT INTO messages(account_id, folder, subject, sender_email, date_ts, category, seen, created_at, updated_at, thread_key) "
            "VALUES(?, 'INBOX', ?, 'bulk@example.com', ?, 'important', 0, ?, ?, ?)",
            (aid, f"批量 {i}", 1699000000 + i, now, now, f"k{i}"),
        )
    scope = {"view": "inbox", "q": "subject:批量"}
    first = s.post(web.base + "/api/messages/action", json={"action": "read", "scope": scope}).json()
    assert first == {"ok": True, "updated": 200, "remaining": 5}
    second = s.post(web.base + "/api/messages/action", json={"action": "read", "scope": scope}).json()
    assert second == {"ok": True, "updated": 5, "remaining": 0}
    bulk_list = s.get(web.base + "/api/messages", params={"q": "subject:批量"}).json()
    assert bulk_list["total"] == 205 and bulk_list["unread_total"] == 0

    # 直选 ID 不再截断到前 200 封，去重后全部处理
    bulk_ids = [int(r["id"]) for r in svc.db.query("SELECT id FROM messages WHERE sender_email='bulk@example.com' ORDER BY id")]
    assert len(bulk_ids) == 205
    r = s.post(web.base + "/api/messages/action", json={"action": "unread", "ids": bulk_ids})
    assert r.json() == {"ok": True, "updated": 205}
    assert s.get(web.base + "/api/messages", params={"q": "subject:批量"}).json()["unread_total"] == 205
    r = s.post(web.base + "/api/messages/action", json={"action": "read", "ids": bulk_ids + bulk_ids[:5]})
    assert r.json() == {"ok": True, "updated": 205}
    assert s.get(web.base + "/api/messages", params={"q": "subject:批量"}).json()["unread_total"] == 0
    assert s.post(web.base + "/api/messages/action", json={"action": "read", "ids": list(range(1, 5002))}).status_code == 400

    # exclude_ids 超过 500 个也不会被截断；超过上限显式报错
    svc.db.execute("UPDATE messages SET seen=0 WHERE id IN (?, ?)", (m1, m4))
    exclude_many = list(range(900000, 900550)) + [m4]
    r = s.post(web.base + "/api/messages/action", json={
        "action": "read", "scope": {"view": "inbox", "q": "from:alice", "exclude_ids": exclude_many},
    })
    assert r.json() == {"ok": True, "updated": 1, "remaining": 0}
    assert s.get(web.base + f"/api/messages/{m1}").json()["seen"] is True
    assert s.get(web.base + f"/api/messages/{m4}").json()["seen"] is False
    too_many = s.post(web.base + "/api/messages/action", json={
        "action": "read", "scope": {"view": "inbox", "q": "from:alice", "exclude_ids": list(range(1, 5002))},
    })
    assert too_many.status_code == 400 and "过多" in too_many.json()["error"]

    # 联系人补全：去重、排除自有账户、容错坏 JSON
    svc.db.execute("UPDATE messages SET recipients_to='not-json' WHERE id=?", (m3,))
    svc._contacts_cache = None
    res = s.get(web.base + "/api/contacts", params={"q": "ali"}).json()["items"]
    assert res[0] == {"name": "Alice", "email": "alice@corp.com"}
    all_items = s.get(web.base + "/api/contacts", params={"limit": 50}).json()["items"]
    emails = [c["email"] for c in all_items]
    assert "alice@corp.com" in emails and "bob@corp.com" in emails and "user@example.com" not in emails
    assert len(emails) == len(set(emails))
    assert len(s.get(web.base + "/api/contacts", params={"limit": 1}).json()["items"]) == 1
    assert s.get(web.base + "/api/contacts", params={"q": "nobody"}).json()["items"] == []


def test_threads_lazy_themed_detail_and_latest_inbox(web):
    svc = web.service
    s = _session(web.base)
    acc = add_account(svc)
    aid = acc["id"]
    assert s.get(web.base + "/api/overview").json()["latest_inbox"] is None

    t1 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw("Re: 项目进度", "第一条", sender_name="A", sender_email="a@x.com", date_ts=1700000300), uid=None)
    t2 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw("项目进度", "第二条", sender_name="B", sender_email="b@x.com", date_ts=1700000200), uid=None, flags={"\\Seen"})
    t3 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw("回复：项目进度", "第三条", sender_name="C", sender_email="c@x.com", date_ts=1700000100), uid=None)
    t4 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw("发票", "账单", sender_name="财务", sender_email="fin@x.com", date_ts=1700000250), uid=None)
    acc2 = add_account(svc, email="other@example.com", username="other@example.com")
    t5 = ingest_message(svc.db, svc.data_dir, acc2["id"], "INBOX", make_raw("项目进度", "别账户", sender_name="D", sender_email="d@x.com", date_ts=1700000240), uid=None)
    n1 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw("", "无主题一", sender_name="N", sender_email="n@x.com", date_ts=1700000050, message_id="<n1@x>"), uid=None)
    n2 = ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw("（无主题）", "无主题二", sender_name="N", sender_email="n@x.com", date_ts=1700000040, message_id="<n2@x>"), uid=None)

    plain = s.get(web.base + "/api/messages").json()
    assert "threaded" not in plain and "message_total" not in plain and plain["total"] == 7
    assert plain["unread_total"] == 6

    th = s.get(web.base + "/api/messages", params={"threads": "1"}).json()
    assert th["threaded"] is True and th["total"] == 5 and th["message_total"] == 7 and th["unread_total"] == 6
    assert [i["id"] for i in th["items"]] == [t1, t4, t5, n1, n2]
    first = th["items"][0]
    assert first["thread_key"] and len(first["thread_key"]) == 24
    assert first["thread_count"] == 3 and first["thread_unread"] == 2 and first["thread_flagged"] is False
    assert first["thread_ids"] == [t1, t2, t3]
    assert first["thread_unread_ids"] == [t1, t3]
    assert th["items"][1]["thread_unread_ids"] == [t4]
    assert th["items"][3]["thread_count"] == 1 and th["items"][3]["thread_ids"] == [n1]
    assert th["items"][3]["thread_unread_ids"] == [n1]
    assert th["items"][2]["thread_count"] == 1  # 跨账户同主题不合并
    assert th["items"][2]["thread_unread_ids"] == [t5]

    exp = s.get(web.base + "/api/messages", params={"thread": first["thread_key"]}).json()
    assert [i["id"] for i in exp["items"]] == [t1, t2, t3] and exp["total"] == 3 and exp["unread_total"] == 2
    assert s.get(web.base + "/api/messages", params={"thread": "bogus"}).status_code == 400

    un = s.get(web.base + "/api/messages", params={"threads": "1", "view": "unread"}).json()
    un_first = next(i for i in un["items"] if i["thread_key"] == first["thread_key"])
    assert un_first["thread_count"] == 2 and un_first["thread_ids"] == [t1, t3] and un_first["thread_unread"] == 2
    assert un_first["thread_unread_ids"] == [t1, t3]
    assert un["total"] == 5 and un["message_total"] == 6 and un["unread_total"] == 6
    assert s.get(web.base + "/api/messages", params={"threads": "1", "view": "unread", "category": "bill"}).json()["unread_total"] == 1
    # 展开会话与列表保持同一分类范围，避免分类内一键已读后残留其他分类的未读子项
    svc.db.execute("UPDATE messages SET category='bill' WHERE id=?", (t2,))
    th_cat = s.get(web.base + "/api/messages", params={"threads": "1", "category": "important"}).json()
    cat_first = next(i for i in th_cat["items"] if i["thread_key"] == first["thread_key"])
    assert cat_first["thread_ids"] == [t1, t3] and cat_first["thread_count"] == 2 and cat_first["thread_unread"] == 2
    assert th_cat["total"] == 4 and th_cat["message_total"] == 5 and th_cat["unread_total"] == 5
    exp_cat = s.get(web.base + "/api/messages", params={"thread": first["thread_key"], "category": "important"}).json()
    assert [i["id"] for i in exp_cat["items"]] == [t1, t3] and exp_cat["unread_total"] == 2

    # 详情按需返回图片版本与主题
    d0 = s.get(web.base + f"/api/messages/{t1}").json()
    assert "html_images" in d0 and "data-xmail-theme" not in d0["html"]
    d1 = s.get(web.base + f"/api/messages/{t1}", params={"images": "0"}).json()
    assert "html_images" not in d1 and d1["html"].startswith("<!doctype html>")
    d2 = s.get(web.base + f"/api/messages/{t1}", params={"images": "0", "theme": "dark"}).json()
    assert 'data-xmail-theme="dark"' in d2["html"] and "color-scheme:dark" in d2["html"]
    assert "html_images" not in d2
    dc = s.get(web.base + f"/api/messages/{t1}", params={"images": "1", "theme": "dark", "compact": "1"}).json()
    assert "html_images" in dc and 'data-xmail-theme="dark"' in dc["html_images"]
    assert "html" not in dc and "body_text" not in dc and dc["plain_text"]
    assert s.get(web.base + f"/api/messages/{t1}", params={"theme": "blue"}).status_code == 400

    ov = s.get(web.base + "/api/overview").json()
    assert ov["latest_inbox"]["id"] == n2 and ov["latest_inbox"]["subject"] == "（无主题）"
    assert ov["counts"] == {
        "inbox": 7, "unread": 6, "starred": 0, "attachments": 0,
        "sent": 0, "archive": 0, "junk": 0, "trash": 0,
    }

    # 打开会话摘要时按 thread_unread_ids 整体标为已读：即使最新一封已读，其余未读也能清除
    act = lambda ids, action: s.post(web.base + "/api/messages/action", json={"ids": ids, "action": action})
    assert act([t1], "read").json() == {"ok": True, "updated": 1}
    th_latest_read = s.get(web.base + "/api/messages", params={"threads": "1"}).json()["items"][0]
    assert th_latest_read["id"] == t1 and th_latest_read["seen"] is True
    assert th_latest_read["thread_unread"] == 1 and th_latest_read["thread_unread_ids"] == [t3]
    assert act(th_latest_read["thread_unread_ids"], "read").json() == {"ok": True, "updated": 1}
    th_done = s.get(web.base + "/api/messages", params={"threads": "1"}).json()["items"][0]
    assert th_done["thread_unread"] == 0 and th_done["thread_unread_ids"] == []
    assert s.get(web.base + "/api/overview").json()["counts"]["unread"] == 4


def test_dark_theme_detail_keeps_styled_html(web):
    svc = web.service
    s = _session(web.base)
    acc = add_account(svc)
    styled = ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("配色邮件", "纯文本", html='<p style="color:#222">正文</p>', date_ts=1700000400), uid=None)
    bare = ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("无配色邮件", "纯文本", html="<p>正文</p>", date_ts=1700000401), uid=None)
    d1 = s.get(web.base + f"/api/messages/{styled}", params={"images": "0", "theme": "dark"}).json()
    assert "data-xmail-theme" not in d1["html"] and "color-scheme:dark" not in d1["html"]
    d2 = s.get(web.base + f"/api/messages/{bare}", params={"images": "0", "theme": "dark"}).json()
    assert 'data-xmail-theme="dark"' in d2["html"] and "color-scheme:dark" in d2["html"]
    d3 = s.get(web.base + f"/api/messages/{bare}", params={"images": "0", "theme": "light"}).json()
    assert "data-xmail-theme" not in d3["html"]


def test_attachment_center_api_filters_zip_and_inline(web):
    svc = web.service
    s = _session(web.base)
    acc = add_account(svc, email="one@example.com", display_name="账户一")
    acc2 = add_account(svc, email="two@example.com", display_name="账户二")
    png = b"\x89PNG\r\n\x1a\n" + b"api-png"
    m1 = ingest_message(
        svc.db, svc.data_dir, acc["id"], "INBOX",
        make_raw(
            "带图邮件", "正文", date_ts=1700000100,
            html='<p><img src="cid:c1"></p>',
            inline_images=[("c1", "image/png", png)],
            attachments=[("图片.png", "image/png", png), ("说明.txt", "text/plain", b"hello")],
        ),
        uid=1,
    )
    m2 = ingest_message(
        svc.db, svc.data_dir, acc2["id"], "INBOX",
        make_raw("第二账户", "正文", date_ts=1700000200, attachments=[("图片.png", "image/png", png)]),
        uid=1,
    )
    ingest_message(
        svc.db, svc.data_dir, acc["id"], "Junk",
        make_raw("垃圾邮件", "正文", date_ts=1700000300, attachments=[("垃圾.txt", "text/plain", b"junk")]),
        uid=2, folder_role="junk",
    )

    r = s.get(web.base + "/api/attachments")
    assert r.status_code == 200
    data = r.json()
    assert data["total"] == 3 and len(data["items"]) == 3
    assert [it["message_id"] for it in data["items"][:2]] == [m2, m1]
    assert all(it["filename"] != "垃圾.txt" for it in data["items"])
    img = next(it for it in data["items"] if it["filename"] == "图片.png" and it["message_id"] == m1)
    assert img["kind"] == "image" and img["thumbnail"] is True
    assert s.get(web.base + "/api/overview").json()["attachment_total"] == 3

    assert s.get(web.base + "/api/attachments", params={"kind": "image"}).json()["total"] == 2
    assert s.get(web.base + "/api/attachments", params={"q": "说明"}).json()["total"] == 1
    assert s.get(web.base + "/api/attachments", params={"account_id": acc["id"]}).json()["total"] == 2
    assert s.get(web.base + "/api/attachments", params={"date_from": 1700000200}).json()["total"] == 1
    assert s.get(web.base + "/api/attachments", params={"kind": "bogus"}).status_code == 400
    assert s.get(web.base + "/api/attachments", params={"date_from": "x"}).status_code == 400

    tree = s.get(web.base + "/api/attachments/tree", params={"tz": 480}).json()
    assert tree["total"] == 3
    assert tree["years"][0]["year"] == 2023 and tree["years"][0]["months"][0]["month"] == 11
    assert tree["years"][0]["months"][0]["count"] == 3
    assert [a["account_id"] for a in tree["years"][0]["months"][0]["accounts"]] == [acc["id"], acc2["id"]]
    assert s.get(web.base + "/api/attachments/tree", params={"tz": "abc"}).status_code == 400

    p1 = s.get(web.base + "/api/attachments", params={"limit": 1}).json()
    assert len(p1["items"]) == 1 and p1["next_cursor"]
    p2 = s.get(web.base + "/api/attachments", params={"limit": 10, "cursor": p1["next_cursor"], "as_of_id": p1["as_of_id"]}).json()
    assert len(p1["items"] + p2["items"]) == 3

    r = s.post(web.base + "/api/attachments/zip", json={
        "items": [{"message_id": it["message_id"], "idx": it["idx"]} for it in data["items"]],
    })
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("application/zip")
    assert "filename*=UTF-8''" in r.headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        names = set(zf.namelist())
        assert {"图片.png", "图片 (2).png", "说明.txt"} <= names
    assert s.post(web.base + "/api/attachments/zip", json={"items": []}).status_code == 400

    r = s.get(web.base + f"/api/messages/{m1}/attachments/{img['idx']}", params={"inline": "1"})
    assert r.status_code == 200 and r.content == png
    assert r.headers["Content-Type"] == "image/png"
    assert r.headers["Content-Disposition"].startswith("inline;")
    assert r.headers["Cache-Control"] == "private, max-age=600"
    assert r.headers["Vary"] == "Cookie"
    assert r.headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert r.headers["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert r.headers["X-Content-Type-Options"] == "nosniff"

    txt = next(it for it in data["items"] if it["filename"] == "说明.txt")
    r = s.get(web.base + f"/api/messages/{m1}/attachments/{txt['idx']}", params={"inline": "1"})
    assert r.status_code == 415
    r = s.get(web.base + f"/api/messages/{m1}/attachments/{txt['idx']}")
    assert r.status_code == 200 and r.content == b"hello"
    assert r.headers["Content-Disposition"].startswith("attachment;")
    assert r.headers["Cache-Control"] == "private, no-store"
    assert "Content-Security-Policy" not in r.headers


def test_dashboard_api_and_validation(web):
    svc = web.service
    s = _session(web.base)
    acc = add_account(svc)
    ingest_message(
        svc.db, svc.data_dir, acc["id"], "INBOX",
        make_raw("看板", "正文", date_ts=1700000100,
                 attachments=[("图.png", "image/png", b"\x89PNG\r\n\x1a\nx")]),
        uid=1,
    )
    r = s.get(web.base + "/api/dashboard", params={"tz": 480})
    assert r.status_code == 200
    d = r.json()
    assert d["tz"] == 480
    assert d["totals"]["messages"] == 1 and d["totals"]["inbox"] == 1
    assert d["totals"]["attachments"] == 1
    assert len(d["daily"]) == 30 and len(d["monthly"]) == 12
    assert d["attachment_kinds"][0]["kind"] == "image" and d["attachment_kinds"][0]["count"] == 1
    assert d["accounts"][0]["id"] == acc["id"]
    assert d["top_senders"][0]["email"] == "sender@example.com"
    assert s.get(web.base + "/api/dashboard", params={"tz": "abc"}).status_code == 400
    assert s.get(web.base + "/api/dashboard", params={"tz": "9999"}).status_code == 400
