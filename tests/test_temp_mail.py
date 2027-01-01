"""临时邮箱（Cloudflare temp-mail 代理）测试：配置、令牌、邮箱/邮件/附件与 HTTP 路由（全离线）。"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
import requests

from helpers import make_config
from xmail.errors import ApiError
from xmail.service import MailService
from xmail.server import create_server

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
API_BASE = "https://api.mail.mintmac.com"
JSON_HEADERS = {"Content-Type": "application/json"}


# ---------------- 离线 temp-mail Worker 仿真 ----------------
class FakeWorker:
    """模拟 api.mail.mintmac.com 的 Cloudflare Worker，不联网。"""

    def __init__(self, password: str = "pw-123"):
        self.password = password
        self.logins = 0
        self.calls: list[dict] = []
        self.token_rejects = 0
        self.created_seq = 0
        self.attachment = ("report.pdf", "application/pdf", b"%PDF-1.4 hello")
        self.mailboxes = [
            {
                "mailboxId": "mb1", "id": "mb1", "address": "alpha@mail.test", "localPart": "alpha",
                "label": "测试", "mode": "persistent", "createdAt": 1700000000, "expiresAt": None,
                "lastUsedAt": 1700000100, "messageCount": 2, "unreadCount": 1, "codeCount": 1,
            },
        ]
        self.messages = [
            {
                "id": "m1", "from_addr": "Shop <no-reply@shop.example>", "subject": "您的验证码",
                "received_at": 1700000200, "verification_code": "123456", "read_at": None,
                "has_html": True, "attachment_count": 1,
            },
            {
                "id": "m2", "from_addr": "billing@shop.example", "subject": "账单",
                "received_at": 1700000100, "verification_code": "", "read_at": 1700000150,
                "has_html": False, "attachment_count": 0,
            },
        ]
        self.detail = {
            "id": "m1", "from_addr": "Shop <no-reply@shop.example>", "to_addr": "alpha@mail.test",
            "subject": "您的验证码", "received_at": 1700000200,
            "text_body": "您的验证码是 123456",
            "html_body": '<p>您的验证码是 <b>123456</b></p><img src="https://img.example.com/pixel.png">'
                         '<script>alert(1)</script>',
            "verification_code": "123456", "read_at": None, "raw_size": 1024,
            "attachments": [
                {"id": "a1", "filename": "report.pdf", "mime_type": "application/pdf",
                 "size": len(self.attachment[2])},
            ],
        }

    def connector(self, target, method, headers, body, timeout):
        path = target.path
        route, _, query = path.partition("?")
        auth = headers.get("Authorization", "")
        parsed = json.loads(body.decode("utf-8")) if body else None
        self.calls.append({"method": method, "path": path, "auth": auth, "body": parsed})
        assert target.host == "api.mail.mintmac.com"

        if method == "POST" and route == "/api/session":
            self.logins += 1
            if not isinstance(parsed, dict) or parsed.get("password") != self.password:
                return 401, json.dumps({"error": "invalid password"}).encode(), JSON_HEADERS
            return 200, json.dumps(
                {"token": f"tok-{self.logins}", "expiresAt": 4_000_000_000}
            ).encode(), JSON_HEADERS

        if not auth.startswith("Bearer tok-"):
            return 401, json.dumps({"error": "session expired"}).encode(), JSON_HEADERS
        if self.token_rejects > 0:
            self.token_rejects -= 1
            return 401, json.dumps({"error": "session expired"}).encode(), JSON_HEADERS

        if route in ("/api/bootstrap", "/api/sync") and method == "GET":
            qs = parse_qs(query)
            mb_id = (qs.get("mailboxId") or [""])[0]
            if "before" in qs:
                page = {"messages": [], "total": 2, "unreadCount": 1, "codeCount": 1,
                        "expiresAt": None, "hasMore": False, "nextBefore": None}
            else:
                page = {"messages": self.messages, "total": 2, "unreadCount": 1, "codeCount": 1,
                        "expiresAt": None, "hasMore": True, "nextBefore": 1700000100}
            mailbox = next((mb for mb in self.mailboxes if mb["mailboxId"] == mb_id), None) if mb_id else None
            if route == "/api/bootstrap" and not mb_id and self.mailboxes:
                mailbox = self.mailboxes[0]
            active = {"mailboxId": mailbox["mailboxId"], **page} if mailbox else None
            out = {"mailboxes": self.mailboxes, "active": active}
            if route == "/api/bootstrap":
                out["domains"] = ["mail.test", "mail.test2"]
            return 200, json.dumps(out).encode(), JSON_HEADERS

        if route == "/api/mailboxes" and method == "POST":
            self.created_seq += 1
            mb_id = f"mbc{self.created_seq}"
            local = (parsed or {}).get("localPart") or f"rand{self.created_seq}"
            domain = (parsed or {}).get("domain") or "mail.test"
            mb = {
                "mailboxId": mb_id, "id": mb_id, "address": f"{local}@{domain}", "localPart": local,
                "label": (parsed or {}).get("label") or "", "mode": (parsed or {}).get("mode") or "persistent",
                "createdAt": 1700000300, "expiresAt": None, "lastUsedAt": None,
                "messageCount": 0, "unreadCount": 0, "codeCount": 0,
            }
            self.mailboxes.insert(0, mb)
            return 200, json.dumps(mb).encode(), JSON_HEADERS

        if route.startswith("/api/mailboxes/"):
            rest = route[len("/api/mailboxes/"):]
            parts = rest.split("/")
            if len(parts) == 1 and method == "PATCH":
                return 200, json.dumps(
                    {"ok": True, "id": parts[0], "label": (parsed or {}).get("label") or ""}
                ).encode(), JSON_HEADERS
            if len(parts) == 1 and method == "DELETE":
                return 200, json.dumps({"ok": True, "deletedAt": 1700000400}).encode(), JSON_HEADERS
            if len(parts) == 3 and parts[1] == "messages" and method == "GET":
                return 200, json.dumps(self.detail).encode(), JSON_HEADERS
            if len(parts) == 4 and parts[1] == "messages" and parts[3] == "read" and method == "POST":
                return 200, json.dumps({"ok": True, "readAt": 1700000500}).encode(), JSON_HEADERS
            if len(parts) == 3 and parts[1] == "attachments" and method == "GET":
                name, ctype, data = self.attachment
                return 200, data, {
                    "Content-Type": ctype,
                    "Content-Disposition": f'attachment; filename="{name}"',
                }
        return 404, json.dumps({"error": "not found"}).encode(), JSON_HEADERS


def _install(svc) -> FakeWorker:
    w = FakeWorker()
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = w.connector
    return w


def _err_code(body) -> str:
    if not isinstance(body, dict):
        return ""
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "")
    return str(body.get("code") or "")


# ---------------- 配置与令牌 ----------------
def test_status_defaults_and_settings_roundtrip(service):
    svc = service
    assert svc.tempmail_status() == {
        "api_base": API_BASE,
        "default_api_base": API_BASE,
        "api_base_from_env": False,
        "api_base_error": "",
        "configured": False,
        "has_password": False,
        "password_from_env": False,
    }
    st = svc.tempmail_save_settings({"password": "pw-123"})
    assert st["has_password"] is True and st["configured"] is True
    enc = svc.db.get_meta(svc.TEMPMAIL_PASSWORD_KEY, "")
    assert enc and "pw-123" not in enc
    assert svc._tempmail_password() == "pw-123"

    st = svc.tempmail_save_settings({"password": ""})
    assert st["has_password"] is True, "空密码不覆盖已保存密码"
    st = svc.tempmail_save_settings({"clear_password": True})
    assert st["has_password"] is False and st["configured"] is False
    assert svc.db.get_meta(svc.TEMPMAIL_PASSWORD_KEY, "") == ""


@pytest.mark.parametrize("bad", [
    "http://api.mail.mintmac.com", "https://api.mail.mintmac.com/path",
    "https://api.mail.mintmac.com:8443", "https://user:pw@api.mail.mintmac.com",
    "https://api.mail.mintmac.com?x=1",
])
def test_settings_rejects_bad_api_base(service, bad):
    with pytest.raises(ApiError) as ei:
        service.tempmail_save_settings({"api_base": bad})
    assert ei.value.status == 400 and ei.value.code == "tempmail_bad_base"


def test_settings_api_base_roundtrip_and_reset(service):
    svc = service
    st = svc.tempmail_save_settings({"api_base": "https://temp.example.com/"})
    assert st["api_base"] == "https://temp.example.com"
    assert svc.db.get_meta(svc.TEMPMAIL_API_BASE_KEY) == "https://temp.example.com"
    st = svc.tempmail_save_settings({"api_base": ""})
    assert st["api_base"] == API_BASE
    assert svc.db.get_meta(svc.TEMPMAIL_API_BASE_KEY, "") == ""


def test_env_config_locks_password_and_base(tmp_path):
    cfg = make_config(
        tmp_path, tempmail_password="env-pw", tempmail_api_base="https://api.mail.mintmac.com",
    )
    svc = MailService(cfg)
    try:
        st = svc.tempmail_status()
        assert st["password_from_env"] is True and st["api_base_from_env"] is True
        assert st["configured"] is True
        for payload in ({"password": "other"}, {"clear_password": True},
                        {"api_base": "https://other.example.com"}):
            with pytest.raises(ApiError) as ei:
                svc.tempmail_save_settings(payload)
            assert ei.value.code == "tempmail_env_locked", payload
        # 与 env 相同的地址允许提交（不改变）
        assert svc.tempmail_save_settings({"api_base": API_BASE + "/"})["api_base"] == API_BASE
    finally:
        svc.db.close()


def test_config_env_reads_tempmail(tmp_path, monkeypatch):
    from xmail.config import Config

    monkeypatch.setenv("XMAIL_TEMPMAIL_API_BASE", "https://temp.example.com")
    monkeypatch.setenv("XMAIL_TEMPMAIL_PASSWORD", "env-pw")
    cfg = Config.from_env(tmp_path)
    assert cfg.tempmail_api_base == "https://temp.example.com"
    assert cfg.tempmail_password == "env-pw"


def test_token_cached_refreshed_and_retried_on_401(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})

    mb = svc.tempmail_sync()
    assert [m["id"] for m in mb["mailboxes"]] == ["mb1"]
    assert w.logins == 1
    svc.tempmail_sync()
    assert w.logins == 1, "令牌在有效期内应复用"
    assert w.calls[-1]["auth"] == "Bearer tok-1"

    svc._tempmail_session["expires_at"] = svc._now() + 60  # 距过期 <120s → 重登
    svc.tempmail_sync()
    assert w.logins == 2
    assert w.calls[-1]["auth"] == "Bearer tok-2"

    w.token_rejects = 1  # 上游 401 → 强制重登并重试一次
    svc.tempmail_sync()
    assert w.logins == 3
    assert w.calls[-1]["auth"] == "Bearer tok-3"


def test_token_login_serialized_across_threads(service):
    """并发请求只触发一次上游登录（登录锁 + 令牌缓存二次检查）。"""
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    orig = w.connector

    def slow_connector(target, method, headers, body, timeout):
        if method == "POST" and target.path == "/api/session":
            time.sleep(0.05)
        return orig(target, method, headers, body, timeout)

    svc.net_connector = slow_connector
    results: list[dict] = []
    errors: list[BaseException] = []

    def worker():
        try:
            results.append(svc.tempmail_sync("mb1"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors, errors
    assert len(results) == 8
    assert w.logins == 1, f"并发首登只应登录一次，实际 {w.logins}"
    assert svc._tempmail_session["token"] == "tok-1"
    assert all(r["mailboxes"][0]["id"] == "mb1" for r in results)


def test_token_refresh_after_401_reused_by_stale_callers(service):
    """并发 401 场景：拿到锁后若令牌已被别的线程换新，就不再重复登录。"""
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    assert svc._tempmail_token() == "tok-1"
    assert w.logins == 1
    # 模拟：调用方拿着旧令牌 tok-1 收到 401 来强制刷新；此时缓存里已被别的线程换成新令牌
    svc._tempmail_session.update({"token": "tok-9", "expires_at": svc._now() + 3600})
    assert svc._tempmail_token(force=True, stale="tok-1") == "tok-9"
    assert w.logins == 1, "其它线程已换新令牌时不应重复登录"
    # 缓存仍是自己用过的旧令牌 → 真的重新登录
    assert svc._tempmail_token(force=True, stale="tok-9") == "tok-2"
    assert w.logins == 2


def test_requires_password_first(service):
    with pytest.raises(ApiError) as ei:
        service.tempmail_sync()
    assert ei.value.status == 400 and ei.value.code == "tempmail_not_configured"


def test_wrong_password_and_rate_limit(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "wrong-pw"})
    with pytest.raises(ApiError) as ei:
        svc.tempmail_sync()
    assert ei.value.status == 400 and ei.value.code == "tempmail_invalid_password"
    assert w.logins == 1

    svc.net_connector = lambda target, method, headers, body, timeout: (
        429, json.dumps({"error": "too many", "retryAfter": 42}).encode(), JSON_HEADERS,
    )
    with pytest.raises(ApiError) as ei:
        svc.tempmail_sync()
    assert ei.value.status == 429 and ei.value.code == "tempmail_rate_limited"
    assert "42" in ei.value.message


# ---------------- 邮箱 / 邮件 / 附件 ----------------
def test_mailbox_mutations(service):
    svc = service
    _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})

    created = svc.tempmail_create_mailbox(
        {"local_part": "Beta.One", "domain": "mail.test", "mode": "temp", "label": "备注"}
    )
    assert created["address"] == "beta.one@mail.test"

    upd = svc.tempmail_update_mailbox("mb1", {"label": " 新备注 "})
    assert upd == {"ok": True, "id": "mb1", "label": "新备注"}
    with pytest.raises(ApiError) as ei:
        svc.tempmail_update_mailbox("mb1", {})
    assert ei.value.code == "tempmail_bad_request"
    with pytest.raises(ApiError) as ei:
        svc.tempmail_update_mailbox("bad id!", {"label": "x"})
    assert ei.value.code == "tempmail_bad_id"

    dele = svc.tempmail_delete_mailbox("mb1")
    assert dele == {"ok": True, "deleted_at": 1700000400}


def test_create_mailbox_validation_and_payload(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    svc.tempmail_create_mailbox({"local_part": "Beta.One", "domain": "mail.test", "mode": "temp", "label": "备注"})
    sent = [c for c in w.calls if c["method"] == "POST" and c["path"] == "/api/mailboxes"][-1]["body"]
    assert sent == {"mode": "temp", "localPart": "beta.one", "domain": "mail.test", "label": "备注"}

    for bad, code in [
        ({"mode": "weird"}, "tempmail_bad_mode"),
        ({"local_part": "-bad"}, "tempmail_bad_local_part"),
        ({"local_part": "a" * 33}, "tempmail_bad_local_part"),
        ({"local_part": "a..b"}, "tempmail_bad_local_part"),
        ({"domain": "bad domain"}, "tempmail_bad_domain"),
    ]:
        with pytest.raises(ApiError) as ei:
            svc.tempmail_create_mailbox(bad)
        assert ei.value.code == code, bad


def test_bootstrap_and_sync_aggregate(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})

    boot = svc.tempmail_bootstrap("mb1", limit="10")
    path = w.calls[-1]["path"]
    assert path.startswith("/api/bootstrap?") and "limit=10" in path and "mailboxId=mb1" in path
    assert boot["domains"] == ["mail.test", "mail.test2"]
    assert [m["id"] for m in boot["mailboxes"]] == ["mb1"]
    assert boot["active"]["mailbox_id"] == "mb1"
    assert boot["active"]["messages"][0]["verification_code"] == "123456"
    assert boot["active"]["total"] == 2 and boot["active"]["unread_count"] == 1
    assert boot["active"]["has_more"] is True and boot["active"]["next_before"] == 1700000100

    # 不传 mailbox_id：上游按第一个邮箱返回 active
    boot2 = svc.tempmail_bootstrap()
    assert "mailboxId" not in w.calls[-1]["path"]
    assert boot2["active"]["mailbox_id"] == "mb1"

    # 邮箱不存在 → active 为 None（前端据此收敛到其它邮箱）
    boot3 = svc.tempmail_bootstrap("mb-gone")
    assert boot3["active"] is None and [m["id"] for m in boot3["mailboxes"]] == ["mb1"]

    sync = svc.tempmail_sync("mb1", limit="50")
    assert w.calls[-1]["path"].startswith("/api/sync?") and "mailboxId=mb1" in w.calls[-1]["path"]
    assert sync["mailboxes"][0]["id"] == "mb1"
    assert sync["active"]["mailbox_id"] == "mb1" and sync["active"]["messages"][0]["id"] == "m1"
    assert sync["active"]["total"] == 2 and sync["active"]["unread_count"] == 1
    assert sync["active"]["code_count"] == 1 and sync["active"]["has_more"] is True
    assert sync["active"]["next_before"] == 1700000100
    assert sync["active"]["messages"][0]["verification_code"] == "123456"

    # limit 上限收紧到 200
    svc.tempmail_sync("mb1", limit="9999")
    assert "limit=200" in w.calls[-1]["path"]

    sync2 = svc.tempmail_sync("mb1", before=1700000100)
    assert "before=1700000100" in w.calls[-1]["path"]
    assert sync2["active"]["has_more"] is False

    sync3 = svc.tempmail_sync()
    assert "mailboxId" not in w.calls[-1]["path"]
    assert sync3["active"] is None and sync3["mailboxes"][0]["id"] == "mb1"

    with pytest.raises(ApiError) as ei:
        svc.tempmail_sync("bad id")
    assert ei.value.code == "tempmail_bad_id"
    with pytest.raises(ApiError) as ei:
        svc.tempmail_bootstrap("mb1", before="abc")
    assert ei.value.code == "tempmail_bad_before"


def test_get_message_renders_html_and_image_policy(service):
    svc = service
    _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})

    # 默认策略 load → 直接加载远程图片
    d = svc.tempmail_get_message("mb1", "m1")
    assert d["subject"] == "您的验证码" and d["verification_code"] == "123456"
    assert d["has_remote_images"] is True and d["remote_image_count"] >= 1
    assert d["images_loaded"] is True and d["remote_images_blocked"] is False
    assert "html_images" in d and "img.example.com" in d["html_images"]
    assert "<script" not in d["html"].lower() and "alert(1)" not in d["html"]
    assert d["attachments"] == [{
        "id": "a1", "filename": "report.pdf", "mime_type": "application/pdf",
        "size": len(b"%PDF-1.4 hello"),
    }]

    # block 策略 → 阻止远程图片
    svc.update_preferences({"privacy_images": "block"})
    d2 = svc.tempmail_get_message("mb1", "m1")
    assert d2["images_loaded"] is False and d2["remote_images_blocked"] is True
    assert "html_images" not in d2

    # images=True 强制加载一次；images=False 强制阻止
    d3 = svc.tempmail_get_message("mb1", "m1", images=True)
    assert d3["images_loaded"] is True and d3["remote_images_blocked"] is False
    assert "html_images" in d3
    d4 = svc.tempmail_get_message("mb1", "m1", images=False)
    assert d4["images_loaded"] is False and d4["remote_images_blocked"] is True

    # prompt + 白名单发件人 → 放行
    svc.update_preferences({"privacy_images": "prompt", "image_allowlist": ["no-reply@shop.example"]})
    d5 = svc.tempmail_get_message("mb1", "m1")
    assert d5["image_loading"]["sender_allowed"] is True
    assert d5["images_loaded"] is True

    # dark 主题
    d6 = svc.tempmail_get_message("mb1", "m1", theme="dark")
    assert d6["theme"] == "dark"
    assert 'data-xmail-theme="dark"' in d6["html"]
    with pytest.raises(ApiError) as ei:
        svc.tempmail_get_message("mb1", "m1", theme="blue")
    assert ei.value.status == 400


def test_mark_read_and_attachment(service):
    svc = service
    _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    assert svc.tempmail_mark_read("mb1", "m1") == {"ok": True, "read_at": 1700000500}
    name, ctype, data = svc.tempmail_get_attachment("mb1", "a1")
    assert name == "report.pdf" and ctype == "application/pdf" and data == b"%PDF-1.4 hello"
    assert svc._tempmail_filename_from_disposition(
        "attachment; filename=\"x.txt\"; filename*=UTF-8''%E6%8A%A5%E5%91%8A.txt"
    ) == "报告.txt"


def test_attachment_401_retry(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    w.token_rejects = 1  # 附件下载的 401 也要强制重登并重试一次
    name, ctype, data = svc.tempmail_get_attachment("mb1", "a1")
    assert name == "report.pdf" and ctype == "application/pdf" and data == b"%PDF-1.4 hello"
    assert w.logins == 2


def test_message_plain_text_cap_and_text_only(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})

    w.detail["text_body"] = "验证码" * 15000  # 45000 字符，超过 20000 上限
    d = svc.tempmail_get_message("mb1", "m1")
    assert len(d["plain_text"]) == 20000

    w.detail["html_body"] = ""  # 纯文本邮件
    w.detail["text_body"] = "<b>hi</b> " + "x" * 25000
    d2 = svc.tempmail_get_message("mb1", "m1")
    assert len(d2["plain_text"]) == 20000
    assert "hi" in d2["html"] and "<b>" not in d2["html"]


def test_message_attachments_skip_invalid_ids(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    w.detail["attachments"] = [
        {"id": "a1", "filename": "ok.pdf", "mime_type": "application/pdf", "size": 3},
        {"id": "bad id", "filename": "x.pdf"},
        {"id": "", "filename": "empty.pdf"},
        {"id": "a2", "filename": "two.txt"},
        "not-a-dict",
    ]
    d = svc.tempmail_get_message("mb1", "m1")
    assert [a["id"] for a in d["attachments"]] == ["a1", "a2"]


def test_page_args_limit_validation(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    for bad in ("abc", "-1", "1.5"):
        with pytest.raises(ApiError) as ei:
            svc.tempmail_sync("mb1", limit=bad)
        assert ei.value.status == 400 and ei.value.code == "tempmail_bad_limit", bad
    svc.tempmail_sync("mb1", limit="0")
    assert "limit=1" in w.calls[-1]["path"]
    svc.tempmail_sync("mb1", limit="9999")
    assert "limit=200" in w.calls[-1]["path"]
    svc.tempmail_sync("mb1", limit="50")
    assert "limit=50" in w.calls[-1]["path"]


@pytest.mark.parametrize("status,payload,code,http_status", [
    (401, {"error": "invalid"}, "tempmail_invalid_password", 400),
    (409, {"error": "already exists"}, "tempmail_conflict", 409),
    (410, {"error": "gone"}, "tempmail_gone", 410),
    (404, {"error": "nope"}, "tempmail_not_found", 404),
    (403, {"error": "forbidden"}, "tempmail_forbidden", 502),
    (400, {"error": "Domain is not allowed"}, "tempmail_domain_not_allowed", 400),
    (400, {"error": "bad request detail"}, "tempmail_bad_request", 400),
    (400, {}, "tempmail_bad_request", 400),
    (500, {"error": "boom"}, "tempmail_upstream", 502),
])
def test_upstream_error_mapping(service, status, payload, code, http_status):
    svc = service
    resp = SimpleNamespace(status=status, body=json.dumps(payload).encode(), headers={})
    err = svc._tempmail_upstream_error(resp, payload)
    assert err.status == http_status and err.code == code


def test_upstream_429_carries_retry_after(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    svc.tempmail_sync()
    assert w.logins == 1

    def limited(target, method, headers, body, timeout):
        if method == "POST" and target.path == "/api/session":
            return w.connector(target, method, headers, body, timeout)
        return 429, json.dumps({"error": "too many", "retryAfter": 42}).encode(), JSON_HEADERS

    svc.net_connector = limited
    with pytest.raises(ApiError) as ei:
        svc.tempmail_sync()
    assert ei.value.status == 429 and ei.value.code == "tempmail_rate_limited"
    assert "42" in ei.value.message, "非登录路径的 429 也应带上 retryAfter 秒数"
    assert w.logins == 1, "已有令牌时不应重新登录"

    svc.net_connector = lambda target, method, headers, body, timeout: (
        429, json.dumps({"error": "too many"}).encode(), JSON_HEADERS,
    )
    with pytest.raises(ApiError) as ei:
        svc.tempmail_sync()
    assert ei.value.message == "临时邮箱请求过于频繁，请稍后再试"


def test_http_guard_error_mapping(service):
    svc = service
    _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})

    svc.net_resolver = lambda host, port: ["127.0.0.1"]  # 私网地址被出站护栏拒绝
    with pytest.raises(ApiError) as ei:
        svc.tempmail_sync()
    assert ei.value.status == 400 and ei.value.code == "tempmail_bad_base"

    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = lambda target, method, headers, body, timeout: (
        200, b"x" * 300, JSON_HEADERS,
    )
    with pytest.raises(ApiError) as ei:
        svc._tempmail_http("GET", "/api/sync", max_bytes=100)
    assert ei.value.status == 413 and ei.value.code == "tempmail_too_large"

    def boom(target, method, headers, body, timeout):
        raise OSError("connection refused")

    svc.net_connector = boom
    with pytest.raises(ApiError) as ei:
        svc._tempmail_http("GET", "/api/sync")
    assert ei.value.status == 502 and ei.value.code == "tempmail_unreachable"


def test_api_base_change_forces_relogin(service):
    svc = service
    w = _install(svc)
    svc.tempmail_save_settings({"password": "pw-123"})
    svc.tempmail_sync()
    assert w.logins == 1 and svc._tempmail_session["api_base"] == API_BASE

    svc.tempmail_save_settings({"api_base": "https://alt.mail.test"})
    assert svc._tempmail_session["token"] == "", "改接口地址应清掉旧令牌"

    hosts: list[str] = []

    def alt(target, method, headers, body, timeout):
        hosts.append(target.host)
        if method == "POST" and target.path == "/api/session":
            return 200, json.dumps({"token": "tok-alt", "expiresAt": 4_000_000_000}).encode(), JSON_HEADERS
        return 200, json.dumps({"mailboxes": [], "active": None}).encode(), JSON_HEADERS

    svc.net_connector = alt
    svc.tempmail_sync()
    assert hosts[0] == "alt.mail.test", "换接口地址后应重新登录新上游"
    assert svc._tempmail_session["token"] == "tok-alt"
    assert w.logins == 1, "旧上游不应再收到请求"


# ---------------- HTTP 路由 ----------------
def _start_server(tmp_path):
    cfg = make_config(tmp_path, host="127.0.0.1", port=0)
    srv, app = create_server(cfg, start_sync=False)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    return SimpleNamespace(
        base=f"http://127.0.0.1:{srv.server_address[1]}", app=app, config=cfg,
        service=app.service, server=srv, thread=thread,
    )


@pytest.fixture
def web(tmp_path):
    env = _start_server(tmp_path)
    try:
        yield env
    finally:
        env.server.shutdown()
        env.server.server_close()
        env.thread.join(timeout=3)
        env.app.stop()
        env.service.db.close()


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"Connection": "close"})
    return s


def test_http_routes_end_to_end(web):
    svc = web.service
    _install(svc)
    base = web.base
    s = _session()

    r = s.get(base + "/api/temp-mail/status")
    assert r.status_code == 200
    st = r.json()
    assert st["configured"] is False and st["has_password"] is False
    assert st["api_base"] == API_BASE

    r = s.get(base + "/api/temp-mail/bootstrap")
    assert r.status_code == 400 and _err_code(r.json()) == "tempmail_not_configured"

    r = s.put(base + "/api/temp-mail/settings", json={"password": "pw-123"})
    assert r.status_code == 200 and r.json()["configured"] is True

    r = s.post(base + "/api/temp-mail/test", json={})
    assert r.status_code == 200
    assert r.json()["ok"] is True and r.json()["mailbox_count"] == 1

    # 旧单点接口已删除：域名与邮箱列表都只走 bootstrap / sync
    for path in (
        "/api/temp-mail/domains",
        "/api/temp-mail/mailboxes",
        "/api/temp-mail/mailboxes/mb1/messages?limit=50",
    ):
        r = s.get(base + path)
        assert r.status_code == 404, (path, r.text)

    r = s.get(base + "/api/temp-mail/bootstrap?mailbox_id=mb1&limit=10")
    assert r.status_code == 200
    b = r.json()
    assert b["domains"] == ["mail.test", "mail.test2"]
    assert b["mailboxes"][0]["id"] == "mb1"
    assert b["active"]["mailbox_id"] == "mb1" and b["active"]["messages"][0]["id"] == "m1"

    r = s.get(base + "/api/temp-mail/sync?mailbox_id=mb1")
    assert r.status_code == 200
    y = r.json()
    assert y["mailboxes"][0]["id"] == "mb1" and y["active"]["mailbox_id"] == "mb1"

    r = s.get(base + "/api/temp-mail/bootstrap?mailbox_id=bad%20id")
    assert r.status_code == 400 and _err_code(r.json()) == "tempmail_bad_id"

    r = s.post(base + "/api/temp-mail/mailboxes", json={"local_part": "beta"})
    assert r.status_code == 200 and r.json()["address"] == "beta@mail.test"

    r = s.patch(base + "/api/temp-mail/mailboxes/mb1", json={"label": "改名"})
    assert r.status_code == 200 and r.json()["label"] == "改名"

    r = s.delete(base + "/api/temp-mail/mailboxes/mbc1")
    assert r.status_code == 200 and r.json()["ok"] is True

    r = s.get(base + "/api/temp-mail/mailboxes/mb1/messages/m1?theme=dark&images=1")
    assert r.status_code == 200
    d = r.json()
    assert d["images_loaded"] is True and "html_images" in d
    assert d["theme"] == "dark" and 'data-xmail-theme="dark"' in d["html"]

    r = s.get(base + "/api/temp-mail/mailboxes/mb1/messages/m1?images=0")
    assert r.status_code == 200 and r.json()["images_loaded"] is False

    r = s.post(base + "/api/temp-mail/mailboxes/mb1/messages/m1/read")
    assert r.status_code == 200 and r.json()["ok"] is True

    r = s.get(base + "/api/temp-mail/mailboxes/mb1/attachments/a1")
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("application/pdf")
    assert "report.pdf" in r.headers["Content-Disposition"]
    assert r.content == b"%PDF-1.4 hello"
    assert r.headers["X-Content-Type-Options"].split(",")[0].strip() == "nosniff"


def test_http_temp_mail_feature_flag(web):
    svc = web.service
    _install(svc)
    base = web.base
    s = _session()

    r = s.put(base + "/api/settings/features", json={"temp_mail": False})
    assert r.status_code == 200 and r.json()["features"]["temp_mail"] is False

    for method, path in [
        ("GET", "/api/temp-mail/status"),
        ("PUT", "/api/temp-mail/settings"),
        ("POST", "/api/temp-mail/test"),
        ("GET", "/api/temp-mail/bootstrap"),
        ("GET", "/api/temp-mail/sync"),
        ("POST", "/api/temp-mail/mailboxes"),
        ("PATCH", "/api/temp-mail/mailboxes/mb1"),
        ("DELETE", "/api/temp-mail/mailboxes/mb1"),
        ("POST", "/api/temp-mail/mailboxes/mb1/messages/m1/read"),
        ("GET", "/api/temp-mail/mailboxes/mb1/messages/m1"),
        ("GET", "/api/temp-mail/mailboxes/mb1/attachments/a1"),
    ]:
        resp = s.request(method, base + path, json={})
        assert resp.status_code == 403, (path, resp.text)
        assert _err_code(resp.json()) == "feature_disabled"

    caps = s.get(base + "/api/capabilities").json()
    assert caps["features"]["temp_mail"] is False

    assert s.put(base + "/api/settings/features", json={"temp_mail": True}).status_code == 200
    assert s.get(base + "/api/temp-mail/status").status_code == 200


# ---------------- 前端 vm 回归 ----------------
FRONTEND_SCRIPT = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const root = process.argv[2];
function createEnv() {
  const elements = new Map();
  function makeEl(id) {
    return {
      id, innerHTML: '', textContent: '', title: '', value: '', checked: false, disabled: false,
      hidden: false, style: {}, dataset: {}, listeners: {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute() {}, removeAttribute() {}, getAttribute() { return null; },
      addEventListener(type, fn) { this.listeners[type] = fn; }, removeEventListener() {},
      appendChild() {}, focus() {}, click() {},
      querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; },
    };
  }
  ['temp-mail-center', 'tm-mailbox-list', 'tm-msg-head', 'tm-msg-tools', 'tm-msg-list', 'tm-detail',
   'tm-qr-modal', 'tm-mailbox-search', 'list-title', 'list-subtitle',
   'tm-settings-base', 'tm-settings-password'].forEach((id) => elements.set(id, makeEl(id)));
  const docListeners = {};
  const doc = {
    hidden: false, title: '',
    addEventListener(type, fn) { docListeners[type] = fn; },
    removeEventListener() {},
    getElementById(id) { return elements.get(id) || null; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    createElement() { return makeEl(''); },
    documentElement: makeEl('html'), body: makeEl('body'),
  };
  const urls = [];
  const db = {
    mailboxes: [
      { id: 'mb1', address: 'alpha@mail.test', label: '测试', mode: 'persistent', messageCount: 1, unreadCount: 1 },
      { id: 'mb2', address: 'beta@mail.test', label: '工作', mode: 'persistent', messageCount: 2, unreadCount: 1 },
    ],
    messages: {
      mb1: [{ id: 'm1', from_addr: 'Shop <no-reply@shop.example>', subject: '您的验证码',
        received_at: 1700000200, verification_code: '123456', read_at: null, attachment_count: 1 }],
      mb2: [
        { id: 'm2', from_addr: 'billing@shop.example', subject: '账单', received_at: 1700000100,
          verification_code: '', read_at: 1700000150, attachment_count: 0 },
        { id: 'm3', from_addr: 'Shop <no-reply@shop.example>', subject: '找回密码', received_at: 1700000300,
          verification_code: '654321', read_at: null, attachment_count: 0 },
      ],
    },
  };
  const state = { failSync: 0, activeNullOnce: 0, emptyMailboxesOnce: 0, attachmentGone: 0, detailFail: 0, syncDefer: null };
  const toasts = [];
  const detailCalls = [];
  function activeFor(mb) {
    const msgs = db.messages[mb.id] || [];
    const unread = msgs.filter((m) => !m.read_at).length;
    const codes = msgs.filter((m) => m.verification_code).length;
    return {
      mailbox_id: mb.id, messages: msgs, total: msgs.length, unread_count: unread, code_count: codes,
      has_more: false, next_before: null,
    };
  }
  const sandbox = {
    console, JSON, Math, Date, Set, Map, Promise, Number, String, Array, Object, Boolean, RegExp, Error,
    URLSearchParams, AbortController,
    parseInt, parseFloat, isNaN, encodeURIComponent, decodeURIComponent,
    setTimeout: (fn) => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    requestAnimationFrame: () => 0, cancelAnimationFrame() {},
    fetch: async (url, init) => {
      const u = String(url);
      urls.push(u);
      const method = (init && init.method) || 'GET';
      const reply = (data, status) => ({
        ok: (status || 200) < 400, status: status || 200,
        headers: { get: () => 'application/json' },
        async text() { return JSON.stringify(data); }, async json() { return data; },
      });
      if (u.indexOf('/api/temp-mail/sync') === 0 && state.syncDefer) {
        const d = state.syncDefer;
        state.syncDefer = null;
        await d.promise;
      }
      if (u.indexOf('/api/temp-mail/sync') === 0 && state.failSync > 0) {
        state.failSync -= 1;
        return reply({ error: 'upstream unavailable' }, 502);
      }
      if (u.indexOf('/api/temp-mail/bootstrap') === 0) {
        const qs = new URLSearchParams(u.slice(u.indexOf('?') + 1));
        const wanted = qs.get('mailbox_id') || (db.mailboxes[0] && db.mailboxes[0].id) || '';
        const mb = db.mailboxes.find((x) => x.id === wanted);
        return reply({ domains: ['mail.test'], mailboxes: db.mailboxes, active: mb ? activeFor(mb) : null });
      }
      if (u.indexOf('/api/temp-mail/sync') === 0) {
        if (state.emptyMailboxesOnce > 0) {
          state.emptyMailboxesOnce -= 1;
          return reply({ mailboxes: [], active: null });
        }
        if (state.activeNullOnce > 0) {
          state.activeNullOnce -= 1;
          return reply({ mailboxes: db.mailboxes, active: null });
        }
        const qs = new URLSearchParams(u.slice(u.indexOf('?') + 1));
        const wanted = qs.get('mailbox_id') || '';
        const mb = db.mailboxes.find((x) => x.id === wanted);
        if (qs.get('before')) {
          const page = (db.moreMessages && db.moreMessages[wanted]) || [];
          return reply({ mailboxes: db.mailboxes, active: {
            mailbox_id: wanted, messages: page, total: 3, unread_count: 0, code_count: 0,
            has_more: false, next_before: null,
          } });
        }
        return reply({ mailboxes: db.mailboxes, active: mb ? activeFor(mb) : null });
      }
      if (u.indexOf('/api/temp-mail/status') === 0) {
        return reply({ configured: true, has_password: true, api_base: 'https://api.mail.mintmac.com',
          default_api_base: 'https://api.mail.mintmac.com', api_base_from_env: false,
          password_from_env: false, api_base_error: '' });
      }
      if (u === '/api/temp-mail/mailboxes' && method === 'POST') {
        let body = {};
        try { body = JSON.parse((init && init.body) || '{}'); } catch (e) { body = {}; }
        const id = 'mbc1';
        const addr = String(body.local_part || 'new') + '@mail.test';
        db.mailboxes.push({ id, address: addr, label: body.label || '', mode: body.mode || 'persistent', messageCount: 0, unreadCount: 0 });
        db.messages[id] = [];
        return reply({ id, mailboxId: id, address: addr, mode: body.mode || 'persistent' });
      }
      const del = u.match(/^\/api\/temp-mail\/mailboxes\/([^/?]+)$/);
      if (del && method === 'DELETE') {
        const id = decodeURIComponent(del[1]);
        db.mailboxes = db.mailboxes.filter((x) => x.id !== id);
        return reply({ ok: true, deletedAt: 1700000400 });
      }
      const msgGet = u.match(/^\/api\/temp-mail\/mailboxes\/([^/?]+)\/messages\/([^/?]+)(\?|$)/);
      if (msgGet && method === 'GET') {
        const qs = new URLSearchParams(u.indexOf('?') >= 0 ? u.slice(u.indexOf('?') + 1) : '');
        const images = qs.get('images') === '1';
        const theme = qs.get('theme') || 'light';
        const mid = decodeURIComponent(msgGet[2]);
        detailCalls.push({ mailboxId: msgGet[1], messageId: mid, images, theme });
        if (state.detailFail > 0) {
          state.detailFail -= 1;
          return reply({ error: 'upstream down' }, 502);
        }
        return reply({
          id: mid, subject: '您的验证码', from_addr: 'Shop <no-reply@shop.example>',
          received_at: 1700000200, size: 1024, verification_code: '123456',
          html: '<p>code</p>', html_images: images ? '<img src="http://img.example/a.png">' : '',
          remote_images_blocked: !images, remote_image_count: 1, has_remote_images: true,
          images_loaded: images, theme,
        });
      }
      const att = u.match(/^\/api\/temp-mail\/mailboxes\/([^/?]+)\/attachments\/([^/?]+)$/);
      if (att) {
        if (state.attachmentGone > 0) {
          state.attachmentGone -= 1;
          return reply({ error: '附件已过期或被清理' }, 410);
        }
        return { ok: true, status: 200, headers: { get: () => 'application/octet-stream' }, async blob() { return { size: 13 }; } };
      }
      if (u === '/api/temp-mail/settings' && method === 'PUT') {
        return reply({ configured: true, has_password: true, api_base: 'https://alt.mail.test',
          default_api_base: 'https://api.mail.mintmac.com', api_base_from_env: false,
          password_from_env: false, api_base_error: '' });
      }
      return reply({ error: 'not found' }, 404);
    },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: doc,
    location: { href: 'http://127.0.0.1/', origin: 'http://127.0.0.1', search: '', pathname: '/', hash: '' },
    history: { replaceState() {}, pushState() {} },
    navigator: { userAgent: 'node' },
  };
  sandbox.window = sandbox;
  sandbox.window.addEventListener = () => {};
  sandbox.window.removeEventListener = () => {};
  sandbox.window.matchMedia = () => ({ matches: false, addEventListener() {}, addListener() {} });
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  const iconsSrc = fs.readFileSync(path.join(root, 'xmail/static/icons.js'), 'utf8');
  vm.runInContext(iconsSrc, sandbox);
  vm.runInContext(fs.readFileSync(path.join(root, 'xmail/static/vendor/qrcode.js'), 'utf8'), sandbox);
  vm.runInContext(fs.readFileSync(path.join(root, 'xmail/static/js/core.js'), 'utf8'), sandbox);
  // temp-mail.js 加载时捕获 XM.toast：先换成记录器，便于断言提示文案
  sandbox.XM.toast = (msg, type) => { toasts.push({ msg: String(msg), type: type || '' }); return 0; };
  vm.runInContext(fs.readFileSync(path.join(root, 'xmail/static/js/temp-mail.js'), 'utf8'), sandbox);
  return { sandbox, XM: sandbox.XM, S: sandbox.XM.S, elements, urls, db, state, docListeners, toasts, detailCalls };
}

(async () => {
  const env = createEnv();
  const { XM, S, elements, toasts } = env;

  // 视图 manifest
  const def = XM.views.get('temp-mail');
  assert(def, 'temp-mail 视图应已注册');
  assert.strictEqual(def.feature, 'temp_mail');
  assert.strictEqual(def.order, 55);
  assert.strictEqual(def.sidebar.group, 'main');
  assert.strictEqual(def.caps.listLoad, false);
  assert.strictEqual(def.caps.readerPane, 'hidden');
  assert.strictEqual(def.caps.listChrome, false);
  assert.strictEqual(def.caps.keyboardMail, false);
  assert.strictEqual(def.layout.appClass, 'temp-mail-mode');
  assert.strictEqual(def.layout.containerId, 'temp-mail-center');
  assert.strictEqual(def.hooks.syncLabel(), '刷新临时邮箱');
  assert.strictEqual(typeof def.hooks.onSync, 'function');
  assert(env.sandbox.xmIcon.has('pin') && env.sandbox.xmIcon.has('pin-filled') && env.sandbox.xmIcon.has('qr'),
    '临时邮箱新增图标应已注册');

  // 设置 tab
  const tab = XM.settingsTabs.get('temp-mail');
  assert(tab, 'temp-mail 设置 tab 应已注册');
  assert.strictEqual(tab.order, 45);
  assert.strictEqual(tab.feature, 'temp_mail');

  // 功能开关关闭：视图与设置 tab 都不出现在列表/解析里
  S.capabilities = { features: { temp_mail: false } };
  assert.strictEqual(XM.views.resolve('temp-mail'), null);
  assert(!XM.views.list().some((v) => v.key === 'temp-mail'));
  assert(!XM.settingsTabs.list().some((t) => t.key === 'temp-mail'));
  S.capabilities = { features: { temp_mail: true } };
  assert(XM.views.resolve('temp-mail'));
  assert(XM.settingsTabs.list().some((t) => t.key === 'temp-mail'));

  // URL 参数：tmbox / tmsg（非法值丢弃）
  const tm = XM.TempMail.state();
  def.hooks.readUrl(new URLSearchParams('tmbox=mb1&tmsg=m1'));
  assert.strictEqual(tm.mailboxId, 'mb1');
  assert.strictEqual(tm.messageId, 'm1');
  const out = new URLSearchParams();
  def.hooks.writeUrl(out);
  assert.strictEqual(out.get('tmbox'), 'mb1');
  assert.strictEqual(out.get('tmsg'), 'm1');
  def.hooks.readUrl(new URLSearchParams('tmbox=bad%20id&tmsg=%3Cscript%3E'));
  assert.strictEqual(tm.mailboxId, '');
  assert.strictEqual(tm.messageId, '');

  // 未配置 → 引导页 + 设置入口
  const rootEl = elements.get('temp-mail-center');
  tm.status = { configured: false, has_password: false, api_base: 'https://api.mail.mintmac.com' };
  XM.TempMail.render();
  assert(rootEl.innerHTML.includes('临时邮箱尚未配置'));
  assert(rootEl.innerHTML.includes('data-tm-action="open-settings"'));

  // 已配置 → 三栏骨架 + 各栏渲染
  S.view = 'temp-mail';
  tm.status = null;
  const ok = await XM.TempMail.load({});
  assert.strictEqual(ok, true, 'load 应成功');
  assert.strictEqual(tm.status.configured, true);
  assert.strictEqual(tm.mailboxId, 'mb1', '自动选中第一个邮箱');
  assert.strictEqual(tm.messages.length, 1);
  assert.strictEqual(tm.messages[0].verification_code, '123456');
  assert(env.urls.some((u) => u.indexOf('/api/temp-mail/bootstrap') === 0), '首屏应走 bootstrap');
  assert(!env.urls.some((u) => u.indexOf('/api/temp-mail/mailboxes') === 0), '首屏不应再单独拉邮箱列表');
  assert(!env.urls.some((u) => u.indexOf('/api/temp-mail/domains') === 0), '不应调用已删除的 domains 接口');
  const bootCount = env.urls.filter((u) => u.indexOf('/api/temp-mail/bootstrap') === 0).length;
  await XM.TempMail.load({ silent: true });
  assert.strictEqual(env.urls.filter((u) => u.indexOf('/api/temp-mail/bootstrap') === 0).length, bootCount,
    '静默刷新且缓存新鲜时不应重复 bootstrap');
  const mbHtml = elements.get('tm-mailbox-list').innerHTML;
  assert(mbHtml.includes('alpha@mail.test') && mbHtml.includes('tm-mb active'));
  const headHtml = elements.get('tm-msg-head').innerHTML;
  assert(headHtml.includes('alpha@mail.test') && headHtml.includes('data-tm-action="copy-address"'));
  const msgHtml = elements.get('tm-msg-list').innerHTML;
  assert(msgHtml.includes('123456') && msgHtml.includes('tm-unread-dot'));
  assert(rootEl.innerHTML.includes('tm-view'));

  // 切换邮箱 → 走 /api/temp-mail/sync（不再调用旧的 messages 列表接口）
  env.urls.length = 0;
  XM.TempMail.selectMailbox('mb1', { force: true });
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert(env.urls.some((u) => u.indexOf('/api/temp-mail/sync') === 0 && u.indexOf('mailbox_id=mb1') >= 0),
    '切换邮箱应走 sync 并带 mailbox_id');
  assert(!env.urls.some((u) => u.indexOf('/api/temp-mail/mailboxes/') === 0),
    '切换邮箱不应再调用旧 messages 列表接口');

  // 打开邮件 → 详情 + iframe 骨架
  tm.messageId = 'm1';
  tm.detail = {
    id: 'm1', subject: '您的验证码', from_addr: 'Shop <no-reply@shop.example>',
    received_at: 1700000200, size: 1024, verification_code: '123456',
    html: '<!doctype html><html><body><p>x</p></body></html>',
    remote_images_blocked: true, remote_image_count: 2, has_remote_images: true,
    images_loaded: false, attachments: [{ id: 'a1', filename: 'report.pdf', mime_type: 'application/pdf', size: 13 }],
  };
  XM.TempMail.render();
  const detailHtml = elements.get('tm-detail').innerHTML;
  assert(detailHtml.includes('tm-email-frame'));
  assert(detailHtml.includes('已阻止 2 个远程资源'));
  assert(detailHtml.includes('data-tm-action="show-images"'));
  assert(detailHtml.includes('report.pdf'));
  assert(detailHtml.includes('data-tm-action="copy-code"'));

  // —— 邮箱搜索 / 置顶 / 邮件筛选 / 紧凑列表 / 二维码 ——
  tm.messageId = '';
  tm.detail = null;
  tm.mailboxes = [
    { id: 'mb1', address: 'alpha@mail.test', label: '测试', mode: 'persistent', messageCount: 2, unreadCount: 1 },
    { id: 'mb2', address: 'beta@mail.test', label: '工作', mode: 'persistent', messageCount: 2, unreadCount: 1 },
  ];
  tm.mailboxId = 'mb1';
  tm.messages = [
    { id: 'm1', from_addr: 'Shop <no-reply@shop.example>', subject: '您的验证码', received_at: 1700000200,
      verification_code: '123456', read_at: null, attachment_count: 1 },
    { id: 'm2', from_addr: 'billing@shop.example', subject: '账单', received_at: 1700000100,
      verification_code: '', read_at: 1700000150, attachment_count: 0 },
  ];
  tm.msgQuery = '';
  tm.msgFilter = 'all';
  tm.mailboxQuery = '';
  tm.pins = [];
  tm.density = 'cozy';
  XM.TempMail.render();
  def.hooks.bind();
  const rootListeners = rootEl.listeners || {};
  assert(typeof rootListeners.input === 'function', 'bind 应绑定 input 事件');
  const mbListEl = elements.get('tm-mailbox-list');
  const msgListEl = elements.get('tm-msg-list');
  const toolsEl = elements.get('tm-msg-tools');

  // 邮箱搜索（按地址/备注）
  rootListeners.input({ target: { id: 'tm-mailbox-search', value: 'beta' } });
  assert.strictEqual(tm.mailboxQuery, 'beta');
  assert(mbListEl.innerHTML.includes('beta@mail.test') && !mbListEl.innerHTML.includes('alpha@mail.test'));
  rootListeners.input({ target: { id: 'tm-mailbox-search', value: '不存在的邮箱' } });
  assert(mbListEl.innerHTML.includes('没有匹配的邮箱'));
  XM.TempMail.handleAction('clear-mailbox-search', {});
  assert(mbListEl.innerHTML.includes('alpha@mail.test') && mbListEl.innerHTML.includes('beta@mail.test'));

  // 置顶：排到最前
  XM.TempMail.handleAction('toggle-pin', { dataset: { id: 'mb2' } });
  assert(tm.pins.includes('mb2'));
  assert(mbListEl.innerHTML.indexOf('beta@mail.test') < mbListEl.innerHTML.indexOf('alpha@mail.test'), '置顶邮箱应排最前');
  assert(mbListEl.innerHTML.includes('tm-pin-btn on') && mbListEl.innerHTML.includes('取消置顶'));
  XM.TempMail.handleAction('toggle-pin', { dataset: { id: 'mb2' } });
  assert(!tm.pins.includes('mb2'));

  // 邮件搜索与筛选
  rootListeners.input({ target: { id: 'tm-msg-search', value: '账单' } });
  assert.strictEqual(tm.msgQuery, '账单');
  assert(msgListEl.innerHTML.includes('账单') && !msgListEl.innerHTML.includes('您的验证码'));
  assert(msgListEl.innerHTML.includes('筛选出 1 封'));
  rootListeners.input({ target: { id: 'tm-msg-search', value: 'zzz-no-match' } });
  assert(msgListEl.innerHTML.includes('没有匹配的邮件'));
  XM.TempMail.handleAction('clear-msg-filter', {});
  assert.strictEqual(tm.msgQuery, '');
  assert(msgListEl.innerHTML.includes('您的验证码') && msgListEl.innerHTML.includes('账单'));
  XM.TempMail.handleAction('filter-messages', { dataset: { filter: 'unread' } });
  assert.strictEqual(tm.msgFilter, 'unread');
  assert(msgListEl.innerHTML.includes('您的验证码') && !msgListEl.innerHTML.includes('账单'));
  assert(toolsEl.innerHTML.includes('tm-chip active'), '筛选 chip 应高亮');
  XM.TempMail.handleAction('filter-messages', { dataset: { filter: 'code' } });
  assert(msgListEl.innerHTML.includes('您的验证码') && !msgListEl.innerHTML.includes('账单'));
  XM.TempMail.handleAction('clear-msg-filter', {});

  // 紧凑列表
  XM.TempMail.handleAction('toggle-density', {});
  assert.strictEqual(tm.density, 'compact');
  assert(toolsEl.innerHTML.includes('title="舒适列表"'));
  XM.TempMail.handleAction('toggle-density', {});
  assert.strictEqual(tm.density, 'cozy');

  // 验证码 chip 点击即复制，不打开邮件
  let copied = '';
  XM.copyText = (text) => { copied = String(text); return Promise.resolve(true); };
  rootListeners.click({
    target: {
      closest(sel) {
        if (sel === '[data-tm-copy-code]') return { getAttribute: (n) => (n === 'data-tm-copy-code' ? '123456' : null) };
        return null;
      },
    },
    preventDefault() {}, stopPropagation() {},
  });
  assert.strictEqual(copied, '123456');
  assert.strictEqual(tm.messageId, '', '点验证码不应打开邮件');

  // 二维码弹窗
  XM.TempMail.handleAction('show-qr', {});
  const qrEl = elements.get('tm-qr-modal');
  assert.strictEqual(tm.qrOpen, true);
  assert.strictEqual(qrEl.hidden, false);
  assert(qrEl.innerHTML.includes('tm-qr-svg') && qrEl.innerHTML.includes('alpha@mail.test'), '二维码弹窗应渲染 SVG 与地址');
  assert(typeof env.docListeners.keydown === 'function', 'Esc 关闭弹窗应挂在 document 上（焦点可能在页面别处）');
  env.docListeners.keydown({ key: 'Escape' });
  assert.strictEqual(tm.qrOpen, false, 'Esc 应关闭二维码弹窗');
  assert.strictEqual(qrEl.hidden, true);

  // 轮询失败退避 + 手动刷新重置
  tm.pollBusy = false;
  tm.pollFailures = 0;
  tm.pollBackoffUntil = 0;
  S.view = 'temp-mail';
  env.state.failSync = 1;
  await XM.TempMail.poll({ force: true });
  assert.strictEqual(tm.pollFailures, 1);
  assert.strictEqual(tm.pollBackoffUntil, 0);
  env.state.failSync = 1;
  await XM.TempMail.poll({ force: true });
  assert.strictEqual(tm.pollFailures, 2);
  assert(tm.pollBackoffUntil > Date.now(), '连续失败后应进入退避窗口');
  env.urls.length = 0;
  await XM.TempMail.poll({});
  assert.strictEqual(env.urls.length, 0, '退避窗口内轮询不应发请求');
  await XM.TempMail.refresh();
  assert.strictEqual(tm.pollFailures, 0);
  assert.strictEqual(tm.pollBackoffUntil, 0);
  assert(env.urls.some((u) => u.indexOf('/api/temp-mail/sync') === 0), '手动刷新应直接刷新临时邮箱');

  // 重复 sync 请求合并：并发刷新共用一次请求
  env.urls.length = 0;
  const rp1 = XM.TempMail.refresh();
  const rp2 = XM.TempMail.refresh();
  assert.strictEqual(rp1, rp2, '并发刷新应复用同一个 Promise');
  await rp1;
  assert.strictEqual(env.urls.filter((u) => u.indexOf('/api/temp-mail/sync') === 0).length, 1);
  env.urls.length = 0;
  XM.TempMail.selectMailbox('mb1', { force: true });
  XM.TempMail.selectMailbox('mb1', { force: true });
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert.strictEqual(
    env.urls.filter((u) => u.indexOf('/api/temp-mail/sync') === 0 && u.indexOf('mailbox_id=mb1') >= 0).length, 1,
    '相同参数的并发 sync 应合并为一次'
  );

  // 页面恢复可见时立即刷新
  env.urls.length = 0;
  assert(typeof env.docListeners.visibilitychange === 'function', '应注册 visibilitychange 监听');
  env.docListeners.visibilitychange();
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert(env.urls.some((u) => u.indexOf('/api/temp-mail/sync') === 0), '页面恢复可见应触发刷新');

  // 删除当前邮箱后自动选中下一个
  XM.confirmDialog = async () => true;
  env.db.mailboxes = [
    { id: 'mb1', address: 'alpha@mail.test', label: '测试', mode: 'persistent', messageCount: 2, unreadCount: 1 },
    { id: 'mb2', address: 'beta@mail.test', label: '工作', mode: 'persistent', messageCount: 2, unreadCount: 1 },
  ];
  tm.mailboxes = env.db.mailboxes.slice();
  tm.mailboxId = 'mb1';
  tm.messageId = '';
  tm.detail = null;
  tm.pins = ['mb1'];
  tm.mailboxQuery = '';
  XM.TempMail.render();
  env.urls.length = 0;
  XM.TempMail.handleAction('delete-mailbox', { dataset: {} });
  await new Promise((resolve) => setTimeout(resolve, 40));
  assert(env.urls.some((u) => u === '/api/temp-mail/mailboxes/mb1'), '应调用 DELETE 删除邮箱');
  assert.strictEqual(tm.mailboxId, 'mb2', '删除后应自动选中下一个邮箱');
  assert(!tm.pins.includes('mb1'), '删除的邮箱应同时移出置顶');

  // —— 边界回归：创建表单提交 / 标题守卫 / renaming 清理 / active 缺失补拉 / 退避 / onExit / 键盘复制 ——

  // 创建按钮的 click 不能 preventDefault（否则会取消表单 submit，创建永远不生效）
  let clickPrevented = false;
  const createBtn = {
    dataset: { tmAction: 'create-mailbox' },
    closest(sel) { return sel === '[data-tm-action]' ? createBtn : null; },
  };
  rootListeners.click({ target: createBtn, preventDefault() { clickPrevented = true; }, stopPropagation() {} });
  assert.strictEqual(clickPrevented, false, 'create-mailbox 点击不应 preventDefault');
  env.urls.length = 0;
  rootListeners.submit({ target: { id: 'tm-create-form' }, preventDefault() {} });
  await new Promise((resolve) => setTimeout(resolve, 40));
  assert(env.urls.some((u) => u === '/api/temp-mail/mailboxes'), '提交创建表单应 POST /api/temp-mail/mailboxes');
  assert(env.db.mailboxes.some((m) => m.id === 'mbc1'), '新邮箱应进入邮箱列表');
  assert.strictEqual(tm.mailboxId, 'mbc1', '创建成功后应选中新邮箱');

  // renderHeader 只在 temp-mail 视图生效（迟到的刷新不应覆盖其它视图标题）
  S.view = 'inbox';
  elements.get('list-title').textContent = '收件箱';
  def.hooks.renderHeader();
  assert.strictEqual(elements.get('list-title').textContent, '收件箱', '其它视图下不应改写列表标题');
  S.view = 'temp-mail';

  // 切换邮箱时清掉残留的 renaming（否则 pollTick 会一直跳过轮询）
  env.db.mailboxes = [
    { id: 'mb1', address: 'alpha@mail.test', label: '测试', mode: 'persistent', messageCount: 1, unreadCount: 1 },
    { id: 'mb2', address: 'beta@mail.test', label: '工作', mode: 'persistent', messageCount: 2, unreadCount: 1 },
  ];
  tm.mailboxes = env.db.mailboxes.slice();
  tm.renaming = 'mb2';
  tm.mailboxId = 'mb2';
  tm.messages = [];
  tm.messagesLoaded = false;
  tm.messagesMailbox = '';
  XM.TempMail.selectMailbox('mb1', { force: true });
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert.strictEqual(tm.renaming, '', '切换邮箱应清掉重命名态');
  assert.strictEqual(tm.mailboxId, 'mb1');

  // 当前邮箱已不存在：refresh 应清掉 renaming 并优先选中置顶邮箱
  tm.pins = ['mb2'];
  tm.renaming = 'ghost';
  tm.mailboxId = 'ghost';
  tm.messages = [];
  tm.messagesLoaded = true;
  tm.messagesMailbox = 'ghost';
  await XM.TempMail.refresh();
  assert.strictEqual(tm.renaming, '', '邮箱消失时应清掉重命名态');
  assert.strictEqual(tm.mailboxId, 'mb2', '应优先选中置顶邮箱');
  tm.pins = [];

  // sync 返回 active 为 null 但邮箱仍在：应补拉一次邮件列表
  tm.mailboxId = 'mb1';
  tm.messages = [];
  tm.messagesLoaded = true;
  tm.messagesMailbox = 'mb1';
  env.urls.length = 0;
  env.state.activeNullOnce = 1;
  await XM.TempMail.refresh();
  assert.strictEqual(env.urls.filter((u) => u.indexOf('/api/temp-mail/sync') === 0).length, 2,
    'active 缺失时应补拉一次邮件');
  assert.strictEqual(tm.mailboxId, 'mb1');
  assert.strictEqual(tm.messages.length, 1, '补拉后应拿到当前邮箱邮件');
  assert.strictEqual(tm.messages[0].id, 'm1');

  // 空的邮箱列表是畸形响应，不应被当成"当前邮箱已删除"
  tm.mailboxes = env.db.mailboxes.slice();
  env.state.emptyMailboxesOnce = 1;
  await XM.TempMail.refresh();
  assert.strictEqual(tm.mailboxId, 'mb1', '空邮箱列表不应清空当前邮箱');
  tm.mailboxes = env.db.mailboxes.slice();

  // 仅带 mailboxId 字段的邮箱也要能匹配（findMailbox 用 idOf 兼容）
  const savedMailboxes = tm.mailboxes;
  tm.mailboxes = [{ mailboxId: 'mbx', address: 'x@mail.test', mode: 'persistent' }];
  tm.mailboxId = 'mbx';
  XM.TempMail.render();
  assert(elements.get('tm-msg-head').innerHTML.includes('x@mail.test'), '只带 mailboxId 的邮箱应能渲染头部');
  tm.mailboxes = savedMailboxes;
  tm.mailboxId = 'mb1';
  XM.TempMail.render();

  // 手动刷新失败也要累计退避（成功后才清零）
  tm.pollFailures = 0;
  tm.pollBackoffUntil = 0;
  env.state.failSync = 1;
  await XM.TempMail.refresh();
  assert.strictEqual(tm.pollFailures, 1, '刷新失败应累计失败次数');
  env.state.failSync = 1;
  await XM.TempMail.refresh();
  assert.strictEqual(tm.pollFailures, 2);
  assert(tm.pollBackoffUntil > Date.now(), '连续刷新失败应进入退避窗口');
  await XM.TempMail.refresh();
  assert.strictEqual(tm.pollFailures, 0);
  assert.strictEqual(tm.pollBackoffUntil, 0);

  // 离开临时邮箱视图应关闭二维码弹窗
  tm.qrOpen = true;
  def.hooks.onExit();
  assert.strictEqual(tm.qrOpen, false, 'onExit 应关闭二维码弹窗');

  // 键盘 Enter/Space 操作验证码 chip 等价于点击复制
  copied = '';
  rootListeners.keydown({
    key: 'Enter',
    target: {
      closest(sel) {
        return sel === '[data-tm-copy-code]'
          ? { getAttribute: (n) => (n === 'data-tm-copy-code' ? '654321' : null) }
          : null;
      },
    },
    preventDefault() {}, stopPropagation() {},
  });
  assert.strictEqual(copied, '654321', 'Enter 应复制验证码');

  // —— 本轮新增：统计行 / 到期徽标 / 移动端面板 / 二维码 Esc / 详情保持 / 加载更多 / 附件提示 / 竞态守卫 ——
  const tick = () => new Promise((resolve) => setTimeout(resolve, 25));

  // 统计行：共 N 封 · 未读 N · 含验证码 N
  XM.TempMail.render();
  assert(msgListEl.innerHTML.includes('tm-stats'), '邮件列表顶部应有统计行');
  assert(msgListEl.innerHTML.includes('共 1 封') && msgListEl.innerHTML.includes('未读 1') && msgListEl.innerHTML.includes('含验证码 1'));

  // 到期徽标：已过期 / 剩余 N 分钟 / 剩余 N 小时
  const nowSec = Math.floor(Date.now() / 1000);
  tm.mailboxes = [
    { id: 'mb1', address: 'alpha@mail.test', mode: 'persistent' },
    { id: 'mbx1', address: 'old@mail.test', mode: 'temp', expiresAt: nowSec - 60 },
    { id: 'mbx2', address: 'soon@mail.test', mode: 'temp', expiresAt: nowSec + 1800 },
    { id: 'mbx3', address: 'later@mail.test', mode: 'temp', expiresAt: nowSec + 7200 },
  ];
  XM.TempMail.render();
  assert(mbListEl.innerHTML.includes('已过期') && mbListEl.innerHTML.includes('tm-badge exp expired'), '过期邮箱应显示已过期徽标');
  assert(mbListEl.innerHTML.includes('剩余 30 分钟') && mbListEl.innerHTML.includes('tm-badge exp soon'), '一小时内到期应显示剩余分钟');
  assert(mbListEl.innerHTML.includes('剩余 2 小时'), '一天内到期应显示剩余小时');
  tm.mailboxes = env.db.mailboxes.slice();

  // 移动端：返回邮箱列表后再点当前邮箱应回到邮件面板（不再直接 return）
  tm.mailboxId = 'mb1';
  tm.mobilePane = 'mailboxes';
  XM.TempMail.selectMailbox('mb1');
  assert.strictEqual(tm.mobilePane, 'msgs', '移动端再点当前邮箱应切回邮件面板');
  await tick();

  // 移动端：删掉最后一个邮箱后回到邮箱列表（不留在空邮件面板）
  env.db.mailboxes = [{ id: 'mbz', address: 'z@mail.test', mode: 'persistent' }];
  tm.mailboxes = env.db.mailboxes.slice();
  tm.mailboxId = 'mbz';
  tm.mobilePane = 'msgs';
  XM.TempMail.handleAction('delete-mailbox', { dataset: {} });
  await tick();
  assert.strictEqual(tm.mailboxId, '', '删空后应无选中邮箱');
  assert.strictEqual(tm.mobilePane, 'mailboxes', '删空后应回到邮箱列表面板');
  env.db.mailboxes = [
    { id: 'mb1', address: 'alpha@mail.test', label: '测试', mode: 'persistent', messageCount: 1, unreadCount: 1 },
    { id: 'mb2', address: 'beta@mail.test', label: '工作', mode: 'persistent', messageCount: 2, unreadCount: 1 },
  ];
  tm.mailboxes = env.db.mailboxes.slice();
  tm.mailboxId = 'mb1';
  tm.messageId = '';
  tm.mobilePane = '';
  XM.TempMail.render();

  // 二维码弹窗：不设 S.modalType（否则 #app 会被 inert），Esc 关闭；app.js 的 modalOpen/Escape 应识别 qrOpen
  S.modalType = null;
  XM.TempMail.handleAction('show-qr', {});
  assert.strictEqual(tm.qrOpen, true);
  assert(!S.modalType, '二维码弹窗不应设置 S.modalType');
  const appSrc = fs.readFileSync(path.join(root, 'xmail/static/js/app.js'), 'utf8');
  assert(appSrc.includes('S.tempMail && S.tempMail.qrOpen'), 'app.js 的 modalOpen/Escape 应识别临时邮箱二维码弹窗');
  env.docListeners.keydown({ key: 'Escape', defaultPrevented: true });
  assert.strictEqual(tm.qrOpen, true, '已 preventDefault 的 Esc 不应重复处理');
  env.docListeners.keydown({ key: 'Escape' });
  assert.strictEqual(tm.qrOpen, false, 'Esc 应关闭二维码弹窗');
  // Esc 依次取消重命名 / 收起创建表单
  tm.renaming = 'mb1';
  env.docListeners.keydown({ key: 'Escape' });
  assert.strictEqual(tm.renaming, '', 'Esc 应取消重命名');
  tm.creating = true;
  env.docListeners.keydown({ key: 'Escape' });
  assert.strictEqual(tm.creating, false, 'Esc 应收起创建表单');

  // 详情：show-images 成功记住 imagesFor；主题切换重拉仍带 images=1
  tm.mailboxId = 'mb1';
  tm.messageId = 'm1';
  tm.detail = {
    id: 'm1', subject: '您的验证码', from_addr: 'Shop <no-reply@shop.example>', received_at: 1700000200,
    html: '<p>old</p>', remote_images_blocked: true, remote_image_count: 1, has_remote_images: true,
    images_loaded: false, attachments: [],
  };
  tm.detailLoading = false;
  tm.detailError = '';
  tm.imagesFor = '';
  env.detailCalls.length = 0;
  XM.TempMail.handleAction('show-images', {});
  await tick();
  assert.strictEqual(env.detailCalls.length, 1);
  assert.strictEqual(env.detailCalls[0].images, true, 'show-images 应带 images=1');
  assert.strictEqual(tm.imagesFor, 'm1', '成功后应记住已选图片的邮件');
  assert.strictEqual(tm.detail.images_loaded, true);

  env.detailCalls.length = 0;
  XM.events.emit('theme:changed');
  await tick();
  assert.strictEqual(env.detailCalls.length, 1);
  assert.strictEqual(env.detailCalls[0].images, true, '主题切换重拉应保留 images=1');
  assert.strictEqual(env.detailCalls[0].theme, 'light');

  // show-images 失败：保留原正文，并 toast 提示
  env.state.detailFail = 1;
  toasts.length = 0;
  XM.TempMail.handleAction('show-images', {});
  await tick();
  assert.strictEqual(tm.detail.images_loaded, true, '图片加载失败应保留原正文');
  assert(toasts.some((t) => t.type === 'error'), '图片加载失败应提示错误');

  // 静默刷新失败：保留已显示的正文（不把详情打成错误态）
  env.state.detailFail = 1;
  toasts.length = 0;
  await XM.TempMail.refresh();
  await tick();
  assert(tm.detail && String(tm.detail.id) === 'm1', '静默刷新失败应保留正文');
  assert.strictEqual(tm.detailError, '', '静默刷新失败不应写 detailError');

  // 静默刷新失败且没有正文：写 detailError 并显示重试（不再停在「正在加载邮件…」）
  tm.detail = null;
  tm.detailError = '';
  tm.detailLoading = false;
  env.state.detailFail = 1;
  await XM.TempMail.refresh();
  await tick();
  assert(tm.detailError !== '', '没有正文时静默失败应写入错误');
  assert(elements.get('tm-detail').innerHTML.includes('retry-detail'), '详情应显示重试按钮');
  // 恢复：再刷新一次拿回正文
  await XM.TempMail.refresh();
  await tick();
  assert(tm.detail && String(tm.detail.id) === 'm1', '恢复后应重新拿到正文');
  assert.strictEqual(tm.detailError, '');

  // 加载更多：追加按 id 去重；重渲染保持滚动位置
  tm.messageId = '';
  tm.detail = null;
  tm.messagesMailbox = 'mb1';
  tm.messagesLoaded = true;
  tm.messages = [{ id: 'm1', from_addr: 'a', subject: 's1', received_at: 1700000200, read_at: null, verification_code: '', attachment_count: 0 }];
  tm.hasMore = true;
  tm.nextBefore = 100;
  tm.loadingMore = false;
  XM.TempMail.render();
  const scrollEl = elements.get('tm-msg-list');
  scrollEl.scrollTop = 123;
  env.db.moreMessages = { mb1: [
    { id: 'm1', from_addr: 'a', subject: 's1', received_at: 1700000200, read_at: null, verification_code: '', attachment_count: 0 },
    { id: 'm2', from_addr: 'b', subject: 's2', received_at: 1700000100, read_at: null, verification_code: '', attachment_count: 0 },
  ] };
  XM.TempMail.handleAction('load-more', {});
  await tick();
  assert.strictEqual(tm.messages.length, 2, '加载更多应按 id 去重');
  assert.strictEqual(tm.messages[0].id, 'm1');
  assert.strictEqual(tm.messages[1].id, 'm2');
  assert.strictEqual(scrollEl.scrollTop, 123, '重渲染应保持滚动位置');
  assert.strictEqual(tm.hasMore, false);
  assert.strictEqual(tm.nextBefore, null);
  delete env.db.moreMessages;

  // 已加载超过 200 封：轮询返回的 200 条页不应截断已加载的旧页；新邮件应提示
  const many = [];
  for (let i = 0; i < 250; i += 1) {
    many.push({ id: 'p' + i, from_addr: 'x@mail.test', subject: 's' + i, received_at: 1700000000 - i, read_at: null, verification_code: '', attachment_count: 0 });
  }
  const freshPage = [{ id: 'pnew', from_addr: 'y@mail.test', subject: '新邮件', received_at: 1700000900, read_at: null, verification_code: '', attachment_count: 0 }]
    .concat(many.slice(0, 199));
  const savedMb1Msgs = env.db.messages.mb1;
  env.db.messages.mb1 = freshPage;
  tm.mailboxId = 'mb1';
  tm.messagesMailbox = 'mb1';
  tm.messagesLoaded = true;
  tm.messages = many.slice();
  tm.messageId = '';
  toasts.length = 0;
  await XM.TempMail.refresh();
  assert.strictEqual(tm.messages.length, 251, '已加载 250 封时轮询页应合并而不是截断');
  assert.strictEqual(tm.messages[0].id, 'pnew');
  assert(tm.messages.some((m) => m.id === 'p249'), '旧页尾部的邮件应保留');
  assert(toasts.some((t) => t.msg === '收到 1 封新邮件'), '出现新邮件应 toast 提示');
  env.db.messages.mb1 = savedMb1Msgs;
  tm.messages = savedMb1Msgs.slice();
  tm.total = 1;
  tm.unreadCount = 1;
  tm.codeCount = 1;
  tm.hasMore = false;
  tm.nextBefore = null;
  tm.messagesLoaded = true;
  tm.messagesMailbox = 'mb1';
  XM.TempMail.render();

  // 附件下载：410 时解析 JSON error 走 toast（不把错误 JSON 当附件下载）
  env.state.attachmentGone = 1;
  toasts.length = 0;
  XM.TempMail.handleAction('download-attachment', { dataset: { url: '/api/temp-mail/mailboxes/mb1/attachments/a1', name: 'report.pdf' } });
  await tick();
  assert(toasts.some((t) => t.type === 'error' && t.msg.includes('附件已过期')), '附件 410 应 toast 提示错误');
  // 点击附件链接应拦截默认下载
  let attPrevented = false;
  const attEl = {
    dataset: { tmAction: 'download-attachment', url: '/api/temp-mail/mailboxes/mb1/attachments/a1', name: 'report.pdf' },
    closest(sel) { return sel === '[data-tm-action]' ? attEl : null; },
  };
  rootListeners.click({ target: attEl, preventDefault() { attPrevented = true; }, stopPropagation() {} });
  await tick();
  assert.strictEqual(attPrevented, true, '附件链接点击应 preventDefault 走自研下载');

  // 迟到的 sync 响应不应覆盖较新的邮箱列表（listEpoch 守卫）
  tm.mailboxId = 'mb1';
  tm.mailboxes = env.db.mailboxes.slice();
  let releaseStale;
  env.state.syncDefer = { promise: new Promise((resolve) => { releaseStale = resolve; }) };
  const staleRefresh = XM.TempMail.refresh();
  await tick();
  tm.mailboxes = [{ id: 'mb9', address: 'fresh@mail.test', mode: 'persistent' }];
  tm.listEpoch += 1;
  releaseStale();
  const staleOk = await staleRefresh;
  assert.strictEqual(staleOk, false, '迟到的 sync 应被判为过期');
  assert.strictEqual(tm.mailboxes.length, 1, '迟到的 sync 不应覆盖较新的邮箱列表');
  assert.strictEqual(tm.mailboxes[0].id, 'mb9');
  tm.mailboxes = env.db.mailboxes.slice();

  // 保存设置后应重置临时邮箱状态（含 domains / 图片选择 / 退避等）
  S.view = 'inbox';
  tm.domains = ['mail.test'];
  tm.imagesFor = 'm1';
  tm.qrOpen = true;
  tm.mobilePane = 'msgs';
  tm.codeCount = 3;
  tm.pollFailures = 2;
  tm.pollBackoffUntil = 999;
  tm.loadingMore = true;
  tm.detailLoading = true;
  elements.get('tm-settings-base').value = 'https://alt.mail.test';
  tab.onAction('tm-settings-save', null);
  await tick();
  assert.strictEqual(tm.domains.length, 0, '保存设置后应清掉域名列表');
  assert.strictEqual(tm.imagesFor, '');
  assert.strictEqual(tm.qrOpen, false);
  assert.strictEqual(tm.mobilePane, '');
  assert.strictEqual(tm.codeCount, 0);
  assert.strictEqual(tm.pollFailures, 0);
  assert.strictEqual(tm.pollBackoffUntil, 0);
  assert.strictEqual(tm.loadingMore, false);
  assert.strictEqual(tm.detailLoading, false);
  S.view = 'temp-mail';

  // 设置页（tab.load → tab.render）
  await tab.load();
  const pane = tab.render();
  assert(pane.includes('tm-settings-base') && pane.includes('tm-settings-password'));
  assert(pane.includes('data-settings-action="tm-settings-save"'));
  assert(pane.includes('data-settings-action="tm-settings-test"'));
  assert(pane.includes('已配置'));

  process.stdout.write(JSON.stringify({ ok: true, urls: env.urls.length }));
})().catch((e) => { process.stderr.write(String((e && e.stack) || e)); process.exit(1); });
"""


@pytest.mark.skipif(NODE is None, reason="需要 Node.js 运行前端 vm 测试")
def test_temp_mail_frontend_view_and_settings(tmp_path):
    script = tmp_path / "temp_mail_ui.js"
    script.write_text(FRONTEND_SCRIPT, encoding="utf-8")
    proc = subprocess.run([NODE, str(script), str(ROOT)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert json.loads(proc.stdout.splitlines()[-1])["ok"] is True
