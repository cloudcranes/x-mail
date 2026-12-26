"""邮件翻译（百度翻译 API）测试：分块、签名、缓存、设置与 HTTP 接口（全离线）。"""
from __future__ import annotations

import hashlib
import json
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
import requests

from helpers import add_account, make_config, make_raw
from xmail import store, translate
from xmail.server import create_server
from xmail.service import ApiError, MailService


def _ingest(svc, aid, subject="测试主题", body="正文内容", **kw):
    return store.ingest_message(svc.db, svc.data_dir, aid, "INBOX", make_raw(subject, body, **kw), uid=None)


def _form(body: bytes) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(body.decode("utf-8")).items()}


def _connector_from(forms: list[dict[str, str]]):
    def connector(target, method, headers, body, timeout):
        form = _form(body)
        forms.append(form)
        text = form.get("q", "")
        payload = json.dumps({"trans_result": [{"src": text, "dst": "T:" + text}]}, ensure_ascii=False)
        return (200, payload.encode("utf-8"), {"Content-Type": "application/json"})
    return connector


# ---------------- 分块与客户端 ----------------
def test_chunk_text_respects_limits_and_reconstructs():
    text = "第一行" * 900 + "\n" + "word " * 1200 + "。结束"
    chunks = translate.chunk_text(text, max_chars=120, max_bytes=300)
    assert len(chunks) > 1
    assert "".join(chunk + sep for chunk, sep in chunks) == text
    for chunk, _ in chunks:
        assert len(chunk) <= 120
        assert len(chunk.encode("utf-8")) <= 300


def test_baidu_translator_signs_form_and_parses_response():
    calls = []

    def connector(target, method, headers, body, timeout):
        form = _form(body)
        calls.append((target, method, dict(headers), form, timeout))
        payload = json.dumps({"trans_result": [{"dst": "译文:" + form["q"]}]}, ensure_ascii=False)
        return (200, payload.encode("utf-8"), {})

    tr = translate.BaiduTranslator(
        "app-id", "secret-key", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=connector,
        min_interval=0,
        sleep=lambda seconds: None,
    )
    assert tr.translate(" ") == "" and calls == []
    assert tr.translate("你好") == "译文:你好"
    assert len(calls) == 1
    target, method, headers, form, timeout = calls[0]
    assert target.host == "fanyi-api.baidu.com"
    assert target.ip == "93.184.216.34" and target.port == 443
    assert method == "POST" and timeout <= 20
    assert headers["Content-Type"].startswith("application/x-www-form-urlencoded")
    assert form["q"] == "你好" and form["from"] == "auto" and form["to"] == "en"
    assert form["appid"] == "app-id" and len(form["salt"]) == 16
    expected = hashlib.md5(("app-id" + "你好" + form["salt"] + "secret-key").encode("utf-8")).hexdigest()
    assert form["sign"] == expected
    assert translate.language_label("en") == "英语"
    assert translate.normalize_language("EN") == "en"
    assert translate.normalize_language("bogus") == translate.DEFAULT_LANGUAGE


def test_baidu_error_mapping_and_boundaries():
    def make(resp):
        return translate.BaiduTranslator(
            "app-id", "secret-key", "zh",
            resolver=lambda host, port: ["93.184.216.34"],
            connector=lambda target, method, headers, body, timeout: resp,
            min_interval=0,
            sleep=lambda seconds: None,
        )

    cases = [
        ((200, json.dumps({"error_code": "52003", "error_msg": "invalid"}).encode(), {}), 400, "translation_auth"),
        ((200, json.dumps({"error_code": "54003", "error_msg": "fast"}).encode(), {}), 429, "translation_rate_limit"),
        ((200, json.dumps({"error_code": "54004", "error_msg": "quota"}).encode(), {}), 502, "translation_quota"),
        ((429, b"", {}), 429, "translation_rate_limit"),
        ((302, b"", {"Location": "https://evil.example/"}), 502, "translation_redirect"),
    ]
    for resp, status, code in cases:
        with pytest.raises(translate.TranslateError) as ei:
            make(resp).translate("hello")
        assert ei.value.status == status and ei.value.code == code
    with pytest.raises(translate.TranslateError) as ei:
        make((200, b"not json", {})).translate("hello")
    assert ei.value.code == "translation_response"
    with pytest.raises(translate.TranslateError) as ei:
        make((200, json.dumps({"trans_result": []}).encode(), {})).translate("hello")
    assert ei.value.code == "translation_empty"


# ---------------- 服务与缓存 ----------------
def test_translation_settings_cache_invalidation_and_cascade(service):
    svc = service
    svc.translate_interval = 0
    svc.translate_sleep = lambda seconds: None
    forms: list[dict[str, str]] = []
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = _connector_from(forms)

    aid = add_account(svc)["id"]
    mid = _ingest(svc, aid, "测试主题", "正文内容")

    assert svc.translation_status()["configured"] is False
    with pytest.raises(ApiError) as ei:
        svc.translate_message(mid)
    assert ei.value.status == 400 and "配置" in str(ei.value)
    with pytest.raises(ApiError) as ei:
        svc.translate_message(999999)
    assert ei.value.status == 404

    status = svc.save_translation_settings({"app_id": "app-1", "key": "secret-1", "target_lang": "en"})
    assert status["configured"] is True and status["has_key"] is True and not status["from_env"]
    assert status["app_id"] == "app-1" and status["target_lang"] == "en" and status["target_label"] == "英语"
    enc = svc.db.get_meta(svc.TRANSLATE_SECRET_KEY, "")
    assert enc.startswith("v1:") and "secret-1" not in enc
    assert svc.crypto.decrypt(enc) == "secret-1"
    assert svc.db.get_meta(svc.TRANSLATE_APP_KEY, "") == "app-1"
    with pytest.raises(ApiError):
        svc.save_translation_settings({"target_lang": "bogus"})
    with pytest.raises(ApiError):
        svc.save_translation_settings({"clear_key": True, "key": "new-key"})

    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (mid,))
    first = svc.translate_message(mid)
    assert first["ok"] is True and first["cached"] is False
    assert first["target_lang"] == "en" and first["target_label"] == "英语"
    assert first["subject"] == "T:测试主题"
    assert first["body_text"] == "T:" + row["body_text"]
    assert len(forms) == 2
    cached = svc.translate_message(mid)
    assert cached["cached"] is True and len(forms) == 2
    stored = svc.db.query_one(
        "SELECT * FROM message_translations WHERE message_id=? AND provider='baidu' AND target_lang='en'",
        (mid,),
    )
    assert stored["subject"] == first["subject"] and stored["body_text"] == first["body_text"]

    # 目标语言变更使用独立缓存
    status = svc.save_translation_settings({"target_lang": "jp"})
    assert status["has_key"] is True and status["target_lang"] == "jp"
    jp = svc.translate_message(mid)
    assert jp["target_lang"] == "jp" and jp["cached"] is False and len(forms) == 4
    assert svc.translate_message(mid)["cached"] is True and len(forms) == 4

    # 正文变化使源哈希失效
    svc.db.execute("UPDATE messages SET body_text=? WHERE id=?", ("更新后的正文", mid))
    changed = svc.translate_message(mid)
    assert changed["target_lang"] == "jp" and changed["cached"] is False
    assert changed["body_text"] == "T:更新后的正文"
    assert len(forms) == 6

    # 删除邮件时译文随外键级联清理
    store.delete_message_rows(svc.db, svc.data_dir, [svc.db.query_one("SELECT id, raw_path FROM messages WHERE id=?", (mid,))])
    assert svc.db.scalar("SELECT COUNT(*) FROM message_translations WHERE message_id=?", (mid,)) == 0

    cleared = svc.save_translation_settings({"clear_key": True})
    assert cleared["configured"] is False and cleared["has_key"] is False


def test_translation_truncates_long_body(service, monkeypatch):
    svc = service
    svc.translate_interval = 0
    svc.translate_sleep = lambda seconds: None
    forms: list[dict[str, str]] = []
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = _connector_from(forms)
    monkeypatch.setattr(translate, "MAX_BODY_CHARS", 20)

    aid = add_account(svc)["id"]
    mid = _ingest(svc, aid, "长邮件", "0123456789" * 3)
    svc.save_translation_settings({"app_id": "app-1", "key": "secret-1", "target_lang": "zh"})
    res = svc.translate_message(mid)
    assert res["truncated"] is True
    body_forms = [f for f in forms if f["q"] != "长邮件"]
    assert body_forms and all(len(f["q"]) <= 20 for f in body_forms)
    assert body_forms[0]["q"] == ("0123456789" * 3)[:20]
    assert res["body_text"] == "T:" + ("0123456789" * 3)[:20]


def test_translation_env_credentials_override(tmp_path):
    svc = MailService(make_config(tmp_path, baidu_app_id="env-app", baidu_key="env-key"))
    try:
        svc.translate_interval = 0
        svc.translate_sleep = lambda seconds: None
        forms: list[dict[str, str]] = []
        svc.net_resolver = lambda host, port: ["93.184.216.34"]
        svc.net_connector = _connector_from(forms)
        aid = add_account(svc)["id"]
        mid = _ingest(svc, aid, "Env", "Body")

        st = svc.translation_status()
        assert st["from_env"] is True and st["configured"] is True and st["app_id"] == "env-app"
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"app_id": "other"})
        assert ei.value.status == 400 and "环境变量" in str(ei.value)
        st2 = svc.save_translation_settings({"target_lang": "jp"})
        assert st2["target_lang"] == "jp" and st2["from_env"] is True

        res = svc.translate_message(mid)
        assert res["target_lang"] == "jp" and res["subject"] == "T:Env"
        form = forms[0]
        assert form["appid"] == "env-app" and form["to"] == "jp"
        expected = hashlib.md5(("env-app" + form["q"] + form["salt"] + "env-key").encode("utf-8")).hexdigest()
        assert form["sign"] == expected
    finally:
        svc.db.close()


# ---------------- HTTP ----------------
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


def test_translation_http_settings_and_endpoint(tmp_path):
    env = _start_web(tmp_path)
    try:
        svc = env.service
        svc.translate_interval = 0
        svc.translate_sleep = lambda seconds: None
        forms: list[dict[str, str]] = []
        svc.net_resolver = lambda host, port: ["93.184.216.34"]
        svc.net_connector = _connector_from(forms)
        aid = add_account(svc)["id"]
        mid = _ingest(svc, aid, "HTTP 主题", "HTTP 正文")
        base = env.base
        s = requests.Session()
        s.headers.update({"Connection": "close"})

        cap = s.get(base + "/api/capabilities").json()
        assert cap["features"]["translation"] is True and cap["translation"]["configured"] is False

        r = s.get(base + "/api/settings/translation")
        assert r.status_code == 200
        data = r.json()
        assert data["provider"] == "baidu" and data["configured"] is False
        assert data["target_lang"] == "zh" and data["target_label"] == "简体中文"
        assert any(l["code"] == "en" for l in data["languages"])

        r = s.put(base + "/api/settings/translation", json={"target_lang": "en"}, headers={"Origin": "http://evil.example"})
        assert r.status_code == 403
        r = s.post(base + f"/api/messages/{mid}/translate", json={}, headers={"Origin": "http://evil.example"})
        assert r.status_code == 403

        r = s.put(base + "/api/settings/translation", json={"app_id": "app-1", "key": "secret-1", "target_lang": "en"})
        assert r.status_code == 200
        saved = r.json()
        assert saved["configured"] is True and saved["has_key"] is True and saved["app_id"] == "app-1"
        assert "secret-1" not in r.text
        assert "secret-1" not in s.get(base + "/api/settings/translation").text

        r = s.post(base + f"/api/messages/{mid}/translate", json={})
        assert r.status_code == 200
        first = r.json()
        assert first["ok"] is True and first["cached"] is False and first["target_lang"] == "en"
        assert first["subject"] == "T:HTTP 主题" and "HTTP 正文" in first["body_text"]
        assert len(forms) == 2
        second = s.post(base + f"/api/messages/{mid}/translate", json={}).json()
        assert second["cached"] is True and len(forms) == 2

        override = s.post(base + f"/api/messages/{mid}/translate", json={"target_lang": "jp"}).json()
        assert override["target_lang"] == "jp" and override["cached"] is False and len(forms) == 4
        assert s.post(base + f"/api/messages/{mid}/translate", json={"target_lang": "bogus"}).status_code == 400
        assert s.post(base + "/api/messages/999999/translate", json={}).status_code == 404

        cleared = s.put(base + "/api/settings/translation", json={"app_id": "app-1", "clear_key": True})
        assert cleared.status_code == 200 and cleared.json()["configured"] is False
        r = s.post(base + f"/api/messages/{mid}/translate", json={"target_lang": "en"})
        assert r.status_code == 400 and "配置" in r.json()["error"]
    finally:
        _stop_web(env)
