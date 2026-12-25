"""发信与附件上传测试（基于本机假 SMTP 服务器）。"""
from __future__ import annotations

import base64
import email
import email.policy
import json

import pytest

import xmail.oauth as oauth_module
from fakes import FakeSMTPServer
from helpers import add_account, make_raw
from xmail.oauth import GraphError
from xmail.service import ApiError
from xmail.store import ingest_message


@pytest.fixture
def fake_smtp():
    with FakeSMTPServer() as srv:
        yield srv


def _account(service, fake_smtp, **kw):
    data = dict(
        email="user@example.com",
        display_name="测试账户",
        imap_host="127.0.0.1",
        imap_port=1,
        imap_security="none",
        smtp_host="127.0.0.1",
        smtp_port=fake_smtp.port,
        smtp_security="none",
        username="user@example.com",
    )
    data.update(kw)
    return add_account(service, **data)


def test_send_with_html_attachment_and_reply_headers(service, fake_smtp):
    svc = service
    acc = _account(svc, fake_smtp)
    up = svc.create_upload("报告.pdf", "application/pdf", b"%PDF-1.4 test")
    assert up["filename"] == "报告.pdf" and up["content_type"] == "application/pdf" and up["size"] == 13
    assert len(up["id"]) == 32
    upload_file = svc.data_dir / "uploads" / f"{up['id']}.bin"
    assert upload_file.is_file()

    orig_id = ingest_message(
        svc.db, svc.data_dir, acc["id"], "INBOX",
        make_raw("原邮件", "正文", message_id="<orig@example.com>", references="<root@example.com>", date_ts=1700000000),
        uid=1,
    )

    res = svc.send_message({
        "account_id": acc["id"],
        "to": "Alice <alice@example.com>, bob@example.com",
        "cc": "cc@example.com",
        "bcc": "bcc@example.com",
        "subject": "Re: 测试\r\n注入",
        "text": "你好",
        "html": '<p>你好 <script>alert(1)</script><b>世界</b></p>',
        "attachments": [up["id"]],
        "reply_to_id": orig_id,
    })
    assert res["ok"] is True and isinstance(res["id"], int)
    assert res["message_id"].startswith("<") and res["message_id"].endswith(">")

    state = fake_smtp.state
    assert len(state.messages) == 1
    sent = state.messages[0]
    assert sent["from"] == "user@example.com"
    assert sent["to"] == ["alice@example.com", "bob@example.com", "cc@example.com", "bcc@example.com"]

    msg = email.message_from_bytes(sent["raw"], policy=email.policy.default)
    assert msg["Subject"] == "Re: 测试 注入"
    assert "alice@example.com" in msg["To"] and "bob@example.com" in msg["To"]
    assert "cc@example.com" in msg["Cc"]
    assert msg["Bcc"] is None
    assert msg["In-Reply-To"] == "<orig@example.com>"
    assert msg["References"] == "<root@example.com> <orig@example.com>"
    assert msg["From"] == "测试账户 <user@example.com>"

    parts = list(msg.walk())
    plain = next(p for p in parts if p.get_content_type() == "text/plain")
    html_part = next(p for p in parts if p.get_content_type() == "text/html")
    att = next(p for p in parts if p.get_content_disposition() == "attachment")
    assert "你好" in plain.get_content()
    html_body = html_part.get_content()
    assert "<b>世界</b>" in html_body and "script" not in html_body and "alert(1)" not in html_body
    assert att.get_filename() == "报告.pdf"
    assert att.get_content() == b"%PDF-1.4 test"

    # 本地已发送副本
    row = svc.db.query_one("SELECT * FROM messages WHERE folder='Sent'")
    assert row is not None and row["subject"] == "Re: 测试 注入"
    assert row["category"] == "sent" and row["seen"] == 1 and row["uid"] is None
    assert row["sender_email"] == "user@example.com"
    assert row["in_reply_to"] == "orig@example.com" and row["refs"] == "root@example.com orig@example.com"
    assert (svc.data_dir / row["raw_path"]).is_file()

    # 附件上传记录与临时文件已清理
    assert svc.db.query_one("SELECT id FROM uploads WHERE id=?", (up["id"],)) is None
    assert not upload_file.exists()


def test_send_html_only_and_bcc_only(service, fake_smtp):
    svc = service
    acc = _account(svc, fake_smtp)
    res = svc.send_message({
        "account_id": acc["id"],
        "to": [],
        "bcc": "hidden@example.com",
        "subject": "",
        "html": "<div><p>仅 HTML 正文</p></div>",
    })
    assert res["ok"] is True
    msg = email.message_from_bytes(fake_smtp.state.messages[0]["raw"], policy=email.policy.default)
    assert msg["Subject"] == "（无主题）"
    assert msg["To"] is None and msg["Bcc"] is None
    plain = next(p for p in msg.walk() if p.get_content_type() == "text/plain")
    assert "仅 HTML 正文" in plain.get_content()


def test_send_validation_errors(service, fake_smtp):
    svc = service
    acc = _account(svc, fake_smtp)
    base = {"account_id": acc["id"], "to": "a@example.com", "subject": "s", "text": "t"}

    cur = svc.db.execute(
        "INSERT INTO accounts(email, display_name, provider, color, auth_type, secret_enc, imap_host, created_at) "
        "VALUES('demo@example.com','演示','demo','#2f6f5e','none','','',?)",
        (svc.db.now(),),
    )
    demo_id = int(cur.lastrowid)
    with pytest.raises(ApiError) as ei:
        svc.send_message({**base, "account_id": demo_id})
    assert "演示账户不能发信" in ei.value.message

    with pytest.raises(ApiError) as ei:
        svc.send_message({**base, "account_id": "abc"})
    assert "请选择发件邮箱" in ei.value.message
    with pytest.raises(ApiError) as ei:
        svc.send_message({**base, "account_id": 99999})
    assert ei.value.status == 404

    with pytest.raises(ApiError) as ei:
        svc.send_message({**base, "to": "", "cc": "", "bcc": ""})
    assert "至少填写一个收件人" in ei.value.message
    with pytest.raises(ApiError) as ei:
        svc.send_message({**base, "to": "not-an-address"})
    assert "邮箱地址无效" in ei.value.message
    with pytest.raises(ApiError) as ei:
        svc.send_message({**base, "to": "a@example.com\r\nBcc: evil@example.com"})
    assert "不能包含换行" in ei.value.message
    with pytest.raises(ApiError) as ei:
        svc.send_message({**base, "text": "", "html": ""})
    assert "邮件内容不能为空" in ei.value.message
    with pytest.raises(ApiError) as ei:
        svc.send_message({**base, "attachments": ["0" * 32]})
    assert "附件已失效" in ei.value.message
    assert fake_smtp.state.messages == []


def test_send_smtp_failure_keeps_upload_and_no_sent_copy(service, fake_smtp):
    svc = service
    acc = _account(svc, fake_smtp, email="user2@example.com", username="user2@example.com", secret="wrong-secret")
    up = svc.create_upload("a.txt", "text/plain", b"hello")
    with pytest.raises(ApiError) as ei:
        svc.send_message({
            "account_id": acc["id"], "to": "a@example.com", "subject": "s", "text": "t", "attachments": [up["id"]],
        })
    assert ei.value.status == 502
    assert "登录" in ei.value.message
    assert fake_smtp.state.messages == []
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='Sent'") == 0
    assert svc.db.query_one("SELECT id FROM uploads WHERE id=?", (up["id"],)) is not None


def test_upload_helpers(service):
    svc = service
    with pytest.raises(ApiError):
        svc.create_upload("a.txt", "text/plain", b"")
    up = svc.create_upload("..\\..\\evil.txt", "bogus", b"data")
    assert up["filename"] == "evil.txt"
    assert up["content_type"] == "text/plain"  # 非法类型按扩展名推断
    up2 = svc.create_upload("C:\\temp\\pic.png", "image/png", b"\x89PNG")
    assert up2["filename"] == "pic.png" and up2["content_type"] == "image/png"

    # 过期上传在下次启动/清理时删除
    svc.db.execute("UPDATE uploads SET created_at=? WHERE id=?", (svc.db.now() - 25 * 3600, up["id"]))
    svc.cleanup_uploads()
    assert svc.db.query_one("SELECT id FROM uploads WHERE id=?", (up["id"],)) is None
    assert not (svc.data_dir / "uploads" / f"{up['id']}.bin").exists()
    assert svc.db.query_one("SELECT id FROM uploads WHERE id=?", (up2["id"],)) is not None

    svc.delete_upload(up2["id"])
    assert not (svc.data_dir / "uploads" / f"{up2['id']}.bin").exists()
    svc.delete_upload("0" * 32)  # 不存在也不报错


def _outlook_account(svc) -> dict:
    svc.oauth.save_credentials("microsoft", "ms-cid", "ms-sec")
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"email": "out@outlook.com"}).encode()).decode().rstrip("=")
    return svc.create_oauth_account("microsoft", {
        "access_token": "at-0", "refresh_token": "rt-0", "id_token": f"{header}.{body}.sig",
    })


def test_send_outlook_oauth_via_graph(service, monkeypatch):
    svc = service
    post_calls = []

    def fake_post(url, data):
        post_calls.append(dict(data))
        return {"access_token": "gt-1", "expires_in": 3600}

    monkeypatch.setattr(oauth_module, "_http_post_form", fake_post)
    acc = _outlook_account(svc)
    sent = []

    def fake_graph_send(token, message):
        sent.append((token, message))
        return "<graph-mid@outlook.com>"

    monkeypatch.setattr("xmail.service.graph_send_mail", fake_graph_send)
    up = svc.create_upload("报告.pdf", "application/pdf", b"%PDF-1.4 test")
    orig_id = ingest_message(
        svc.db, svc.data_dir, acc["id"], "INBOX",
        make_raw("原邮件", "正文", message_id="<orig@example.com>", references="<root@example.com>", date_ts=1700000000),
        uid=1,
    )

    res = svc.send_message({
        "account_id": acc["id"],
        "to": "Alice <alice@example.com>",
        "cc": "cc@example.com",
        "bcc": "bcc@example.com",
        "subject": "Re: 测试",
        "text": "你好",
        "html": '<p>你好 <script>alert(1)</script><b>世界</b></p>',
        "attachments": [up["id"]],
        "reply_to_id": orig_id,
    })
    assert res["ok"] is True and res["message_id"] == "<graph-mid@outlook.com>"
    # 用同一刷新令牌换取 Graph 令牌（单资源 scope）
    assert post_calls[-1]["scope"] == oauth_module.PROVIDERS["microsoft"]["graph_scope"]
    assert post_calls[-1]["refresh_token"] == "rt-0"
    assert len(sent) == 1 and sent[0][0] == "gt-1"
    message = sent[0][1]
    assert message["subject"] == "Re: 测试"
    assert message["body"]["contentType"] == "HTML"
    assert "<b>世界</b>" in message["body"]["content"] and "script" not in message["body"]["content"]
    assert message["toRecipients"] == [{"emailAddress": {"address": "alice@example.com", "name": "Alice"}}]
    assert message["ccRecipients"] == [{"emailAddress": {"address": "cc@example.com"}}]
    assert message["bccRecipients"] == [{"emailAddress": {"address": "bcc@example.com"}}]
    assert message["internetMessageHeaders"] == [
        {"name": "In-Reply-To", "value": "<orig@example.com>"},
        {"name": "References", "value": "<root@example.com> <orig@example.com>"},
    ]
    att = message["attachments"][0]
    assert att["@odata.type"] == "#microsoft.graph.fileAttachment" and att["name"] == "报告.pdf"
    assert att["contentType"] == "application/pdf"
    assert base64.b64decode(att["contentBytes"]) == b"%PDF-1.4 test"

    # 本地已发送副本使用 Graph 分配的 Message-ID，后续同步 Sent 时可按 message_id 去重
    row = svc.db.query_one("SELECT * FROM messages WHERE folder='Sent' AND uid IS NULL")
    assert row is not None and row["message_id"] == "graph-mid@outlook.com" and row["category"] == "sent"
    raw = (svc.data_dir / row["raw_path"]).read_bytes()
    assert b"Message-ID: <graph-mid@outlook.com>" in raw
    assert svc.db.query_one("SELECT id FROM uploads WHERE id=?", (up["id"],)) is None


def test_send_outlook_graph_retries_on_401(service, monkeypatch):
    svc = service
    tokens = []

    def fake_post(url, data):
        tokens.append(dict(data))
        return {"access_token": f"gt-{len(tokens)}", "expires_in": 3600}

    monkeypatch.setattr(oauth_module, "_http_post_form", fake_post)
    acc = _outlook_account(svc)
    attempts = []

    def fake_graph_send(token, message):
        attempts.append(token)
        if len(attempts) == 1:
            raise GraphError("Microsoft Graph 返回错误（401）：Access token has expired.", 401)
        return ""

    monkeypatch.setattr("xmail.service.graph_send_mail", fake_graph_send)
    res = svc.send_message({"account_id": acc["id"], "to": "a@example.com", "subject": "s", "text": "t"})
    assert res["ok"] is True
    assert attempts == ["gt-1", "gt-2"] and len(tokens) == 2

    # 非 401 的 Graph 错误直接以 502 抛出，不重试
    attempts.clear()

    def failing(token, message):
        attempts.append(token)
        raise GraphError("Microsoft Graph 返回错误（403）：Access denied", 403)

    monkeypatch.setattr("xmail.service.graph_send_mail", failing)
    with pytest.raises(ApiError) as ei:
        svc.send_message({"account_id": acc["id"], "to": "a@example.com", "subject": "s", "text": "t"})
    assert ei.value.status == 502 and len(attempts) == 1
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='Sent'") == 1


def test_send_forward_of_id_attaches_original_attachments(service, fake_smtp):
    svc = service
    acc = _account(svc, fake_smtp)
    orig_id = ingest_message(
        svc.db, svc.data_dir, acc["id"], "INBOX",
        make_raw("带附件", "正文", date_ts=1700000000,
                 html='<p>正文<img src="cid:logo@x"></p>', inline_images=[("logo@x", "image/png", b"pngdata")],
                 attachments=[("原文件.txt", "text/plain", b"orig-attach")]),
        uid=None,
    )
    up = svc.create_upload("新增.txt", "text/plain", b"new-attach")
    res = svc.send_message({
        "account_id": acc["id"], "to": "bob@example.com", "subject": "Fwd: 带附件",
        "text": "见附件", "attachments": [up["id"]], "forward_of_id": orig_id,
    })
    assert res["ok"] is True
    msg = email.message_from_bytes(fake_smtp.state.messages[0]["raw"], policy=email.policy.default)
    atts = [(p.get_filename(), p.get_payload(decode=True)) for p in msg.walk() if p.get_content_disposition() == "attachment"]
    assert ("原文件.txt", b"orig-attach") in atts and ("新增.txt", b"new-attach") in atts
    assert not any(b"pngdata" in (data or b"") for _, data in atts)
    assert svc.db.query_one("SELECT id FROM uploads WHERE id=?", (up["id"],)) is None
    assert svc.db.query_one("SELECT id FROM messages WHERE id=?", (orig_id,)) is not None
    with pytest.raises(ApiError):
        svc.send_message({"account_id": acc["id"], "to": "bob@example.com", "text": "x", "forward_of_id": 99999})
