"""OAuth2 流程测试（网络调用全部打桩）。"""
from __future__ import annotations

import base64
import io
import json
import time
import urllib.error
import urllib.parse

import pytest

import xmail.oauth as oauth_module
from xmail.oauth import OAuthError
from xmail.service import ApiError


def make_jwt(payload: dict) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{header}.{body}.sig"


def test_credentials_storage_and_status(service):
    svc = service
    oauth = svc.oauth
    assert not oauth.configured("google") and not oauth.configured("microsoft")

    oauth.save_credentials("google", " cid-1 ", "csec-1")
    assert oauth.configured("google") and not oauth.configured("microsoft")
    enc = svc.db.get_meta("oauth.google.client_secret_enc")
    assert enc.startswith("v1:") and "csec-1" not in enc
    st = oauth.status("http://127.0.0.1:8790")
    assert st["redirect_uri"] == "http://127.0.0.1:8790/api/oauth/callback"
    g = st["providers"]["google"]
    assert g["configured"] is True and g["client_id"] == "cid-1" and g["has_secret"] is True and g["from_env"] is False
    assert st["providers"]["microsoft"]["configured"] is False

    # 仅改 client_id 时保留密钥
    oauth.save_credentials("google", "cid-2", None)
    assert oauth.credentials("google") == ("cid-2", "csec-1")
    oauth.save_credentials("google", "cid-2", "csec-2")
    assert oauth.credentials("google") == ("cid-2", "csec-2")
    oauth.save_credentials("google", "cid-2", None, clear_secret=True)
    assert oauth.credentials("google") == ("cid-2", "") and not oauth.configured("google")

    oauth.set_public_url("https://mail.example.com/")
    assert oauth.public_url() == "https://mail.example.com"
    assert oauth.redirect_uri("http://127.0.0.1:8790") == "https://mail.example.com/api/oauth/callback"
    oauth.set_public_url("")
    assert oauth.redirect_uri("http://127.0.0.1:8790/") == "http://127.0.0.1:8790/api/oauth/callback"

    with pytest.raises(OAuthError):
        oauth.save_credentials("github", "x", "y")

    # 环境变量优先
    svc.config.google_client_id = "env-id"
    svc.config.google_client_secret = "env-sec"
    try:
        assert oauth.credentials("google") == ("env-id", "env-sec")
        assert oauth.status("http://x")["providers"]["google"]["from_env"] is True
    finally:
        svc.config.google_client_id = ""
        svc.config.google_client_secret = ""


def test_build_auth_url(service):
    oauth = service.oauth
    with pytest.raises(OAuthError):
        oauth.build_auth_url("google", "http://localhost/cb", "st")
    oauth.save_credentials("google", "cid", "csec")
    oauth.save_credentials("microsoft", "ms-cid", "ms-sec")

    url = oauth.build_auth_url("google", "http://localhost/cb", "st-1", "me@gmail.com")
    parts = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(parts.query)
    assert parts.scheme == "https" and parts.netloc == "accounts.google.com" and parts.path == "/o/oauth2/v2/auth"
    assert q["client_id"] == ["cid"]
    assert q["redirect_uri"] == ["http://localhost/cb"]
    assert q["response_type"] == ["code"]
    assert q["state"] == ["st-1"]
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["login_hint"] == ["me@gmail.com"]
    assert "https://mail.google.com/" in q["scope"][0]

    ms = urllib.parse.urlsplit(oauth.build_auth_url("microsoft", "http://localhost/cb", "st-2"))
    mq = urllib.parse.parse_qs(ms.query)
    assert ms.netloc == "login.microsoftonline.com"
    assert "offline_access" in mq["scope"][0] and "IMAP.AccessAsUser.All" in mq["scope"][0] and "SMTP.Send" in mq["scope"][0]
    assert "profile" in mq["scope"][0] and "https://graph.microsoft.com/Mail.Send" in mq["scope"][0]
    assert "https://graph.microsoft.com/Mail.ReadWrite" in mq["scope"][0]
    assert "graph.microsoft.com" not in oauth_module.PROVIDERS["microsoft"]["scope"]  # 换取令牌时只能单一资源
    assert "access_type" not in mq and "login_hint" not in mq

    with pytest.raises(OAuthError):
        oauth.build_auth_url("github", "http://localhost/cb", "st")


def test_state_lifecycle_and_expiry(service, monkeypatch):
    oauth = service.oauth
    st = oauth.create_state("google", "sess-1")
    assert len(st) >= 24
    rec = oauth.consume_state(st)
    assert rec["provider"] == "google" and rec["session"] == "sess-1"
    assert oauth.consume_state(st) is None  # 一次性
    assert oauth.consume_state("unknown") is None

    real_time = time.time
    base = real_time()
    monkeypatch.setattr(oauth_module.time, "time", lambda: base + 1000)
    old = oauth.create_state("google", "sess-old")
    monkeypatch.setattr(oauth_module.time, "time", lambda: base + 1901)
    oauth.create_state("microsoft", "sess-new")  # 顺带清理过期 state
    assert oauth.consume_state(old) is None
    fresh = oauth.create_state("microsoft", "sess-fresh")
    assert oauth.consume_state(fresh)["provider"] == "microsoft"
    # 未清理但已过期：consume 时判定失效
    stale = oauth.create_state("google", "sess-stale")
    monkeypatch.setattr(oauth_module.time, "time", lambda: base + 2802)
    assert oauth.consume_state(stale) is None
    monkeypatch.setattr(oauth_module.time, "time", real_time)


def test_exchange_refresh_and_resolve_email(service, monkeypatch):
    oauth = service.oauth
    oauth.save_credentials("google", "cid", "csec")
    oauth.save_credentials("microsoft", "ms-cid", "ms-sec")
    calls = []

    def fake_post(url, data):
        calls.append((url, dict(data)))
        return {
            "access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600,
            "id_token": make_jwt({"email": "OAuth.User@gmail.com"}),
        }

    monkeypatch.setattr(oauth_module, "_http_post_form", fake_post)
    tokens = oauth.exchange_code("google", "code-1", "http://localhost/cb")
    assert tokens["access_token"] == "at-1"
    url, data = calls[-1]
    assert url == oauth_module.PROVIDERS["google"]["token_url"]
    assert data == {
        "client_id": "cid", "client_secret": "csec", "code": "code-1",
        "redirect_uri": "http://localhost/cb", "grant_type": "authorization_code",
    }
    oauth.exchange_code("microsoft", "code-2", "http://localhost/cb")
    assert calls[-1][1]["scope"] == oauth_module.PROVIDERS["microsoft"]["scope"]

    oauth.refresh("google", "rt-x")
    assert calls[-1][1]["grant_type"] == "refresh_token" and calls[-1][1]["refresh_token"] == "rt-x"
    oauth.refresh("microsoft", "rt-y")
    assert calls[-1][1]["scope"] == oauth_module.PROVIDERS["microsoft"]["scope"]

    monkeypatch.setattr(oauth_module, "_http_post_form", lambda url, data: {"token_type": "Bearer"})
    with pytest.raises(OAuthError):
        oauth.exchange_code("google", "c", "r")
    with pytest.raises(OAuthError):
        oauth.refresh("google", "rt")

    # id_token 解析
    assert oauth_module.email_from_id_token(make_jwt({"email": "a@b.com"})) == "a@b.com"
    assert oauth_module.email_from_id_token(make_jwt({"preferred_username": "u@outlook.com"})) == "u@outlook.com"
    assert oauth_module.email_from_id_token(make_jwt({"upn": "x@corp.com"})) == "x@corp.com"
    assert oauth_module.email_from_id_token(make_jwt({"email": "no-at"})) == ""
    assert oauth_module.email_from_id_token("garbage") == "" and oauth_module.email_from_id_token("") == ""

    # resolve_email：优先 id_token，不发请求
    def boom(url, tok):
        raise AssertionError("should not call userinfo")

    monkeypatch.setattr(oauth_module, "_http_get_json", boom)
    assert oauth.resolve_email("google", {"id_token": make_jwt({"email": "x@y.com"})}) == "x@y.com"

    seen = {}

    def fake_get(url, tok):
        seen["url"], seen["tok"] = url, tok
        return {"preferred_username": "user@outlook.com"}

    monkeypatch.setattr(oauth_module, "_http_get_json", fake_get)
    assert oauth.resolve_email("microsoft", {"access_token": "at"}) == "user@outlook.com"
    assert seen == {"url": oauth_module.PROVIDERS["microsoft"]["userinfo_url"], "tok": "at"}

    monkeypatch.setattr(oauth_module, "_http_get_json", lambda url, tok: {"name": "no-email"})
    with pytest.raises(OAuthError):
        oauth.resolve_email("google", {"access_token": "at"})


def test_access_token_cache_rotation_and_invalidate(service, monkeypatch):
    svc = service
    oauth = svc.oauth
    oauth.save_credentials("google", "cid", "csec")
    refresh_calls = []

    def fake_post(url, data):
        refresh_calls.append(dict(data))
        n = len(refresh_calls)
        out = {"access_token": f"at-{n}", "expires_in": 3600}
        if n == 1:
            out["refresh_token"] = "rt-2"  # 轮换
        return out

    monkeypatch.setattr(oauth_module, "_http_post_form", fake_post)
    acc = svc.create_oauth_account("google", {
        "access_token": "at-0", "refresh_token": "rt-1", "id_token": make_jwt({"email": "OAuth.User@gmail.com"}),
    })
    assert acc["email"] == "oauth.user@gmail.com" and acc["auth_type"] == "oauth2"
    assert acc["provider"] == "gmail" and acc["is_demo"] is False
    row = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    assert svc.crypto.decrypt(row["secret_enc"]) == "rt-1"
    assert "rt-1" not in row["secret_enc"]
    assert row["imap_host"] == "imap.gmail.com" and row["smtp_host"] == "smtp.gmail.com"

    assert oauth.get_access_token(row) == "at-1"
    assert len(refresh_calls) == 1 and refresh_calls[0]["refresh_token"] == "rt-1"
    assert oauth.get_access_token(row) == "at-1"
    assert len(refresh_calls) == 1  # 缓存命中

    # 刷新令牌轮换写回加密存储
    row = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    assert svc.crypto.decrypt(row["secret_enc"]) == "rt-2"
    assert oauth.get_access_token(row, force=True) == "at-2"
    assert refresh_calls[-1]["refresh_token"] == "rt-2"
    oauth.invalidate(acc["id"])
    assert oauth.get_access_token(row) == "at-3" and len(refresh_calls) == 3

    # 有效期过短（<90s 余量）不缓存
    oauth.invalidate(acc["id"])
    short_calls = []
    monkeypatch.setattr(
        oauth_module, "_http_post_form",
        lambda url, data: (short_calls.append(1), {"access_token": f"short-{len(short_calls)}", "expires_in": 30})[1],
    )
    assert oauth.get_access_token(row) == "short-1"
    assert oauth.get_access_token(row) == "short-2"
    assert len(short_calls) == 2

    with pytest.raises(ApiError):
        svc.create_oauth_account("google", {"refresh_token": "rt", "id_token": make_jwt({"email": "oauth.user@gmail.com"})})
    with pytest.raises(ApiError):
        svc.create_oauth_account("google", {"access_token": "at", "id_token": make_jwt({"email": "new@gmail.com"})})
    with pytest.raises(ApiError):
        svc.create_oauth_account("github", {"refresh_token": "rt"})

    # 非 OAuth 账户 / 缺少刷新令牌
    svc.db.execute("UPDATE accounts SET provider='custom', secret_enc='' WHERE id=?", (acc["id"],))
    plain = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    with pytest.raises(OAuthError):
        oauth.get_access_token(plain)
    svc.db.execute("UPDATE accounts SET provider='gmail' WHERE id=?", (acc["id"],))
    plain = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    with pytest.raises(OAuthError):
        oauth.get_access_token(plain, force=True)


def test_http_helpers_error_handling(monkeypatch):
    monkeypatch.setattr(oauth_module.time, "sleep", lambda _s: None)

    class FakeResp:
        def __init__(self, body: bytes):
            self.body = body

        def read(self) -> bytes:
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", lambda req, timeout=20: FakeResp(b'{"access_token":"ok"}'))
    assert oauth_module._http_post_form("https://t", {"a": "b"}) == {"access_token": "ok"}

    monkeypatch.setattr(
        oauth_module.urllib.request, "urlopen",
        lambda req, timeout=20: FakeResp(b'{"error":"invalid_grant","error_description":"Token has been expired or revoked."}'),
    )
    with pytest.raises(OAuthError) as ei:
        oauth_module._http_post_form("https://t", {})
    assert "Token has been expired" in str(ei.value)

    def raise_http(req, timeout=20):
        raise urllib.error.HTTPError("https://t", 400, "Bad Request", {}, io.BytesIO(b'{"error":"invalid_grant","error_description":"Bad code"}'))

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", raise_http)
    with pytest.raises(OAuthError) as ei:
        oauth_module._http_post_form("https://t", {})
    assert "Bad code" in str(ei.value)

    def raise_url(req, timeout=20):
        raise urllib.error.URLError("boom")

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", raise_url)
    with pytest.raises(OAuthError) as ei:
        oauth_module._http_post_form("https://t", {})
    assert "无法连接" in str(ei.value)
    with pytest.raises(OAuthError):
        oauth_module._http_get_json("https://u", "tok")

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", lambda req, timeout=20: FakeResp(b"not json"))
    with pytest.raises(OAuthError):
        oauth_module._http_post_form("https://t", {})

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", lambda req, timeout=20: FakeResp(b'{"email":"z@y.com"}'))
    assert oauth_module._http_get_json("https://u", "tok") == {"email": "z@y.com"}

    # 网络瞬断时重试
    state = {"n": 0}

    def flaky(req, timeout=20):
        state["n"] += 1
        if state["n"] == 1:
            raise urllib.error.URLError("transient")
        return FakeResp(b'{"access_token":"ok"}')

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", flaky)
    assert oauth_module._http_post_form("https://t", {}) == {"access_token": "ok"} and state["n"] == 2


def test_microsoft_graph_token_and_send(service, monkeypatch):
    svc = service
    oauth = svc.oauth
    oauth.save_credentials("microsoft", "ms-cid", "ms-sec")
    calls = []

    def fake_post(url, data):
        calls.append(dict(data))
        return {"access_token": f"at-{len(calls)}", "refresh_token": f"rt-{len(calls)}", "expires_in": 3600}

    monkeypatch.setattr(oauth_module, "_http_post_form", fake_post)
    acc = svc.create_oauth_account("microsoft", {
        "access_token": "at-0", "refresh_token": "rt-0", "id_token": make_jwt({"email": "User@Outlook.com"}),
    })
    assert acc["email"] == "user@outlook.com" and acc["provider"] == "outlook" and acc["auth_type"] == "oauth2"
    row = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))

    assert oauth.get_graph_token(row) == "at-1"
    assert calls[-1]["scope"] == oauth_module.PROVIDERS["microsoft"]["graph_scope"]
    assert calls[-1]["grant_type"] == "refresh_token" and calls[-1]["refresh_token"] == "rt-0"
    # 刷新令牌轮换写回，且缓存命中不重复刷新
    row = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    assert svc.crypto.decrypt(row["secret_enc"]) == "rt-1"
    assert oauth.get_graph_token(row) == "at-1" and len(calls) == 1
    oauth.invalidate(acc["id"])
    row = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (acc["id"],))
    assert oauth.get_graph_token(row) == "at-2" and calls[-1]["refresh_token"] == "rt-1"

    # 普通访问令牌与 Graph 令牌缓存互相独立
    assert oauth.get_access_token(row) == "at-3"
    assert calls[-1]["scope"] == oauth_module.PROVIDERS["microsoft"]["scope"]
    oauth.invalidate(acc["id"])

    google = svc.create_oauth_account("google", {
        "access_token": "g-at", "refresh_token": "g-rt", "id_token": make_jwt({"email": "g@gmail.com"}),
    })
    grow = svc.db.query_one("SELECT * FROM accounts WHERE id=?", (google["id"],))
    with pytest.raises(OAuthError):
        oauth.get_graph_token(grow)


def test_graph_send_mail(monkeypatch):
    seen = []

    class FakeResp:
        def __init__(self, body: bytes):
            self.body = body

        def read(self) -> bytes:
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=30):
        seen.append({
            "url": req.full_url, "method": req.get_method(), "auth": req.headers.get("Authorization"),
            "body": json.loads(req.data) if req.data else None,
        })
        if req.full_url == "https://graph.microsoft.com/v1.0/me/messages":
            return FakeResp(json.dumps({"id": "draft-1", "internetMessageId": "<graph-mid@example.com>"}).encode())
        if req.full_url == "https://graph.microsoft.com/v1.0/me/messages/draft-1/send":
            return FakeResp(b"")
        raise AssertionError(req.full_url)

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", fake_urlopen)
    mid = oauth_module.graph_send_mail("gt-1", {"subject": "hi"})
    assert mid == "<graph-mid@example.com>"
    assert len(seen) == 2
    assert seen[0]["method"] == "POST" and seen[0]["auth"] == "Bearer gt-1" and seen[0]["body"] == {"subject": "hi"}
    assert seen[1]["url"] == "https://graph.microsoft.com/v1.0/me/messages/draft-1/send"

    def unauthorized(req, timeout=30):
        raise urllib.error.HTTPError(
            req.full_url, 401, "Unauthorized", {},
            io.BytesIO(b'{"error":{"code":"InvalidAuthenticationToken","message":"Access token has expired."}}'),
        )

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", unauthorized)
    with pytest.raises(oauth_module.GraphError) as ei:
        oauth_module.graph_send_mail("bad", {"subject": "x"})
    assert ei.value.status == 401 and "Access token has expired" in str(ei.value)


def test_graph_request_retries_network_error(monkeypatch):
    monkeypatch.setattr(oauth_module.time, "sleep", lambda _s: None)
    state = {"n": 0}

    class FakeResp:
        def read(self) -> bytes:
            return b'{"id":"ok"}'

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def flaky(req, timeout=30):
        state["n"] += 1
        if state["n"] == 1:
            raise urllib.error.URLError("ssl eof")
        return FakeResp()

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", flaky)
    assert oauth_module._graph_request("GET", "https://graph.microsoft.com/v1.0/me", "tok") == {"id": "ok"}
    assert state["n"] == 2

    def always_fail(req, timeout=30):
        raise urllib.error.URLError("ssl eof")

    monkeypatch.setattr(oauth_module.urllib.request, "urlopen", always_fail)
    with pytest.raises(oauth_module.GraphError) as ei:
        oauth_module._graph_request("GET", "https://graph.microsoft.com/v1.0/me", "tok")
    assert ei.value.status == 0 and "无法连接" in str(ei.value)
