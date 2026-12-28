"""邮件翻译（百度翻译 API）测试：分块、签名、缓存、设置与 HTTP 接口（全离线）。"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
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


def _connector_lines_from(forms: list[dict[str, str]]):
    def connector(target, method, headers, body, timeout):
        form = _form(body)
        forms.append(form)
        text = form.get("q", "")
        payload = json.dumps(
            {"trans_result": [{"src": line, "dst": "T:" + line} for line in text.split("\n")]},
            ensure_ascii=False,
        )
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


def test_baidu_translator_usage_counts_only_successful_requests():
    forms: list[dict[str, str]] = []
    tr = translate.BaiduTranslator(
        "app-id", "secret-key", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_connector_lines_from(forms),
        min_interval=0,
        sleep=lambda seconds: None,
    )
    assert tr.usage_chars == 0 and tr.usage_requests == 0
    assert tr.translate("   ") == "" and forms == []
    assert tr.translate("你好") == "T:你好"
    assert (tr.usage_chars, tr.usage_requests) == (2, 1)
    assert tr.translate_lines(["ab", "cd"]) == ["T:ab", "T:cd"]
    assert forms[-1]["q"] == "ab\ncd"
    assert (tr.usage_chars, tr.usage_requests) == (7, 2)

    bad = translate.BaiduTranslator(
        "app-id", "secret-key", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=lambda target, method, headers, body, timeout: (
            200, json.dumps({"error_code": "54004", "error_msg": "quota"}).encode(), {}
        ),
        min_interval=0,
        sleep=lambda seconds: None,
    )
    with pytest.raises(translate.TranslateError):
        bad.translate("hello")
    assert (bad.usage_chars, bad.usage_requests) == (0, 0)


def test_translation_usage_persists_by_beijing_day_and_month(service):
    svc = service
    svc.translate_interval = 0
    svc.translate_sleep = lambda seconds: None
    forms: list[dict[str, str]] = []
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = _connector_from(forms)
    svc.save_translation_settings({"app_id": "app-1", "key": "secret-1", "target_lang": "en"})
    aid = add_account(svc)["id"]
    mid1 = _ingest(svc, aid, "一月邮件", "一月正文")
    mid2 = _ingest(svc, aid, "二月邮件", "二月正文")

    jan_ts = int(datetime(2025, 1, 31, 15, 59, tzinfo=timezone.utc).timestamp())  # 北京时间 2025-01-31 23:59
    feb_ts = int(datetime(2025, 1, 31, 16, 1, tzinfo=timezone.utc).timestamp())   # 北京时间 2025-02-01 00:01

    svc.clock = lambda: jan_ts
    svc.translate_message(mid1)
    expected1 = sum(len(f["q"]) for f in forms)
    assert len(forms) == 2
    usage = svc.translation_status()["usage"]
    assert usage["month"] == "2025-01" and usage["timezone"] == "UTC+8"
    assert usage["month_quota"] == 50000
    assert usage["today_chars"] == expected1 and usage["month_chars"] == expected1
    assert usage["total_chars"] == expected1 and usage["today_requests"] == 2
    assert usage["month_requests"] == 2 and usage["total_requests"] == 2
    assert usage["last_used_at"] == jan_ts

    cached = svc.translate_message(mid1)
    assert cached["cached"] is True and len(forms) == 2
    assert svc.translation_status()["usage"] == usage

    svc.clock = lambda: feb_ts
    svc.translate_message(mid2)
    expected2 = sum(len(f["q"]) for f in forms[2:])
    usage2 = svc.translation_status()["usage"]
    assert usage2["month"] == "2025-02"
    assert usage2["today_chars"] == expected2 and usage2["month_chars"] == expected2
    assert usage2["total_chars"] == expected1 + expected2
    assert usage2["today_requests"] == 2 and usage2["month_requests"] == 2
    assert usage2["total_requests"] == 4 and usage2["last_used_at"] == feb_ts

    # 失败响应不增加本地用量。
    mid3 = _ingest(svc, aid, "失败邮件", "失败正文")
    svc.net_connector = lambda target, method, headers, body, timeout: (
        200, json.dumps({"error_code": "54004", "error_msg": "quota"}).encode(), {}
    )
    with pytest.raises(ApiError) as ei:
        svc.translate_message(mid3)
    assert ei.value.status == 502 and "余额" in str(ei.value)
    assert svc.translation_status()["usage"] == usage2
    svc.config.baidu_monthly_quota = 120000
    assert svc.translation_status()["usage"]["month_quota"] == 120000
    svc.config.baidu_monthly_quota = 0
    assert svc.translation_status()["usage"]["month_quota"] == 1
    svc.config.baidu_monthly_quota = "invalid"
    assert svc.translation_status()["usage"]["month_quota"] == 50000


def test_baidu_monthly_quota_env_parsing(tmp_path, monkeypatch):
    from xmail.config import Config

    monkeypatch.delenv("XMAIL_BAIDU_MONTHLY_QUOTA", raising=False)
    assert Config.from_env(tmp_path).baidu_monthly_quota == 50000
    monkeypatch.setenv("XMAIL_BAIDU_MONTHLY_QUOTA", "1000000")
    assert Config.from_env(tmp_path).baidu_monthly_quota == 1000000
    monkeypatch.setenv("XMAIL_BAIDU_MONTHLY_QUOTA", "bogus")
    assert Config.from_env(tmp_path).baidu_monthly_quota == 50000
    monkeypatch.setenv("XMAIL_BAIDU_MONTHLY_QUOTA", "0")
    cfg = Config.from_env(tmp_path)
    assert cfg.baidu_monthly_quota == 1 and cfg.translation_monthly_quota() == 1
    monkeypatch.setenv("XMAIL_BAIDU_MONTHLY_QUOTA", "-5")
    assert Config.from_env(tmp_path).translation_monthly_quota() == 1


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
    new_html = '<div class="xmail-plain">更新后的正文</div>'
    svc.db.execute(
        "UPDATE messages SET body_text=?, body_html=?, body_html_images=? WHERE id=?",
        ("更新后的正文", new_html, new_html, mid),
    )
    changed = svc.translate_message(mid)
    assert changed["target_lang"] == "jp" and changed["cached"] is False
    assert changed["body_text"] == "T:更新后的正文"
    assert len(forms) == 6

    # 删除邮件时译文随外键级联清理
    store.delete_message_rows(svc.db, svc.data_dir, [svc.db.query_one("SELECT id, raw_path FROM messages WHERE id=?", (mid,))])
    assert svc.db.scalar("SELECT COUNT(*) FROM message_translations WHERE message_id=?", (mid,)) == 0

    cleared = svc.save_translation_settings({"clear_key": True})
    assert cleared["configured"] is False and cleared["has_key"] is False


def test_legacy_baidu_cache_hash_still_hits(service):
    svc = service
    svc.translate_interval = 0
    svc.save_translation_settings({"app_id": "app-1", "key": "secret-1", "target_lang": "en"})
    aid = add_account(svc)["id"]
    mid = _ingest(svc, aid, "旧缓存主题", "旧缓存正文")
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (mid,))
    subject = str(row["subject"] or "")
    raw_plain = row["body_text"] or translate.strip_html(row["body_html"] or "")
    body_source = raw_plain[:translate.MAX_BODY_CHARS]
    html_source = str(row["body_html_images"] or row["body_html"] or "").strip()
    legacy_hash = hashlib.sha1(
        b"\0".join(part.encode("utf-8", "replace") for part in (subject, body_source, html_source))
    ).hexdigest()
    now = svc._now()
    svc.db.execute(
        "INSERT INTO message_translations(message_id, provider, target_lang, source_hash, subject, body_text, "
        "body_html, truncated, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (mid, "baidu", "en", legacy_hash, "旧译文主题", "旧译文正文",
         '<div class="xmail-plain">旧译文正文</div>' if html_source else "", 0, now, now),
    )

    def fail(*args, **kwargs):
        raise AssertionError("旧缓存命中时不应调用翻译接口")

    svc.net_connector = fail
    res = svc.translate_message(mid)
    assert res["cached"] is True and res["provider"] == "baidu"
    assert res["subject"] == "旧译文主题" and res["body_text"] == "旧译文正文"
    assert svc.translation_usage(provider="baidu")["total_requests"] == 0


def test_translation_truncates_long_body(service, monkeypatch):
    svc = service
    svc.translate_interval = 0
    svc.translate_sleep = lambda seconds: None
    forms: list[dict[str, str]] = []
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = _connector_from(forms)
    monkeypatch.setattr(translate, "MAX_BODY_CHARS", 20)

    aid = add_account(svc)["id"]
    mid = _ingest(svc, aid, "长邮件", "abcdefghij" * 3)
    svc.save_translation_settings({"app_id": "app-1", "key": "secret-1", "target_lang": "zh"})
    res = svc.translate_message(mid)
    assert res["truncated"] is True
    body_forms = [f for f in forms if f["q"] != "长邮件"]
    assert body_forms and all(len(f["q"]) <= 20 for f in body_forms)
    assert body_forms[0]["q"] == ("abcdefghij" * 3)[:20]
    # 超出预算的后半段保留原文，仅前部翻译
    assert res["body_text"] == "T:" + ("abcdefghij" * 3)


def test_translate_empty_html_only_message_rejected_without_calls(service):
    svc = service
    svc.translate_interval = 0
    svc.translate_sleep = lambda seconds: None
    forms: list[dict[str, str]] = []
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = _connector_from(forms)
    aid = add_account(svc)["id"]
    mid = _ingest(svc, aid, " ", "", html='<img src="https://example.com/a.png" alt="a">')
    svc.save_translation_settings({"app_id": "app-1", "key": "secret-1", "target_lang": "zh"})
    with pytest.raises(ApiError) as ei:
        svc.translate_message(mid)
    assert ei.value.status == 400 and "没有可翻译" in str(ei.value) and forms == []


def test_translation_returns_translated_html_docs(service):
    svc = service
    svc.translate_interval = 0
    svc.translate_sleep = lambda seconds: None
    forms: list[dict[str, str]] = []
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = _connector_lines_from(forms)

    aid = add_account(svc)["id"]
    mid = _ingest(
        svc, aid, "图片邮件", "Hello there",
        html='<p>Hello <b>there</b></p><img src="https://example.com/a.png" alt="A" width="100" />',
    )
    svc.save_translation_settings({"app_id": "app-1", "key": "secret-1", "target_lang": "zh"})
    res = svc.translate_message(mid)
    assert res["ok"] is True and res["truncated"] is False
    assert "T:Hello" in res["html"] and "T:there" in res["html"]
    assert 'src="data:image/gif;base64' in res["html"]
    assert 'data-xmail-src="https://example.com/a.png"' in res["html"]
    assert "img-src data:;" in res["html"]
    assert 'src="https://example.com/a.png"' in res["html_images"]
    assert "img-src data: https: http:;" in res["html_images"]

    cached = svc.translate_message(mid)
    assert cached["cached"] is True and cached["html"] == res["html"]
    dark = svc.translate_message(mid, {"theme": "dark"})
    assert dark["cached"] is True and dark["theme"] == "dark"
    assert 'data-xmail-theme="dark"' in dark["html"]
    assert "html_images" in dark and 'data-xmail-theme="dark"' in dark["html_images"]

    svc.update_preferences({"privacy_images": "prompt"})
    blocked = svc.translate_message(mid)
    assert blocked["cached"] is True
    assert "html_images" not in blocked
    assert 'data-xmail-src="https://example.com/a.png"' in blocked["html"]
    assert "img-src data:;" in blocked["html"]
    one = svc.translate_message(mid, {"images": True})
    assert 'src="https://example.com/a.png"' in one["html_images"]
    assert "img-src data: https: http:;" in one["html_images"]
    svc.update_preferences({"privacy_images": "load"})
    loaded = svc.translate_message(mid)
    assert "html_images" in loaded
    storage = svc.db.query_one("SELECT * FROM message_translations WHERE message_id=?", (mid,))
    assert "there" in storage["body_html"] and storage["truncated"] == 0
    with pytest.raises(ApiError) as ei:
        svc.translate_message(mid, {"theme": "bogus"})
    assert ei.value.status == 400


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


def test_translate_html_preserves_structure_images_and_skips_code():
    forms: list[dict[str, str]] = []
    tr = translate.BaiduTranslator(
        "app-id", "secret-key", "zh",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_connector_lines_from(forms),
        min_interval=0,
        sleep=lambda seconds: None,
    )
    html = (
        '<style>.x{color:red}</style>'
        '<table><tr><td><h1>Hello world</h1></td></tr></table>'
        '<p>Read <a href="https://example.com/x">the story</a> &amp; more.</p>'
        '<img src="https://example.com/a.png" alt="A" width="100" />'
        '<pre>def f():\n  return 1</pre>'
    )
    out, truncated = translate.translate_html(tr, html)
    assert truncated is False
    assert '<style>.x{color:red}</style>' in out
    assert '<a href="https://example.com/x"' in out
    assert '<img src="https://example.com/a.png" alt="A" width="100" />' in out
    assert '<pre>def f():\n  return 1</pre>' in out
    assert "T:Hello world" in out and "T:the story" in out and "T:&amp; more." in out
    assert "T:" + "<h1" not in out
    # 标签与样式内容不发送给翻译接口，文本节点批量成行
    assert len(forms) == 1
    sent = forms[0]["q"]
    assert "color:red" not in sent and "def f()" not in sent and "<h1>" not in sent
    assert sent.split("\n") == ["Hello world", "Read", "the story", "& more."]


def test_translate_html_translates_text_around_email_address():
    calls: list[str] = []

    class Fake:
        def translate_lines(self, lines):
            calls.extend(lines)
            return [f"T:{line}" for line in lines]

    out, truncated = translate.translate_html(
        Fake(), '<p>你好，2761673190@qq.com:</p><p>contact me@example.com</p>'
    )
    assert truncated is False
    assert calls == ["你好，2761673190@qq.com:", "contact me@example.com"]
    assert "T:你好，2761673190@qq.com:" in out
    assert "T:contact me@example.com" in out

    plain, _ = translate.translate_html(Fake(), '<a href="mailto:a@b.com">a@b.com</a>')
    assert "T:a@b.com" not in plain and ">a@b.com<" in plain


def test_translate_html_skip_code_handles_nested_or_misplaced_end_tags():
    calls: list[str] = []

    class Fake:
        def translate_lines(self, lines):
            calls.extend(lines)
            return [f"T:{line}" for line in lines]

    out, truncated = translate.translate_html(
        Fake(), '<pre>a</br>b</wrong>c</pre><p>after</p>'
    )
    assert truncated is False
    assert calls == ["after"]
    assert "<pre>a</br>b</wrong>c</pre>" in out
    assert "T:after" in out

    out2, _ = translate.translate_html(Fake(), '<p>one</p><code>x</b>y</code><p>two</p>')
    assert "T:one" in out2 and "T:two" in out2
    assert calls[-2:] == ["one", "two"]


def test_translate_html_budget_truncates_without_losing_tail():
    forms: list[dict[str, str]] = []
    tr = translate.BaiduTranslator(
        "app-id", "secret-key", "zh",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_connector_lines_from(forms),
        min_interval=0,
        sleep=lambda seconds: None,
    )
    out, truncated = translate.translate_html(tr, "<p>abcdefghij</p><p>klmnopqrst</p>", max_chars=10)
    assert truncated is True
    assert "T:abcdefghij" in out and "<p>klmnopqrst</p>" in out
    assert forms and forms[0]["q"] == "abcdefghij"


def test_translate_html_keeps_same_text_once_and_escapes_translation():
    calls: list[str] = []

    class Fake:
        def translate_lines(self, lines):
            calls.extend(lines)
            return [f"T:{line}" for line in lines]

    out, truncated = translate.translate_html(Fake(), '<p>Hello</p><p>Hello</p><p>&lt;ok&gt; world</p>')
    assert truncated is False
    assert out.count("T:Hello") == 2
    assert len(calls) == 2
    assert "<ok> world" in calls
    assert "&lt;ok&gt; world" in out and "T:<ok> world" not in out


def test_translate_html_preserves_whitespace_in_preformatted_nodes():
    calls: list[str] = []
    forms: list[dict[str, str]] = []

    class Fake:
        def translate_lines(self, lines):
            calls.extend(lines)
            return [f"T:{line}" for line in lines]

    html = '<div style="white-space: pre-wrap">Hello    world\nline2</div><p>tail</p>'
    out, truncated = translate.translate_html(Fake(), html)
    assert truncated is False
    assert calls == ["Hello    world\nline2", "tail"]
    assert "T:Hello    world\nline2" in out

    tr = translate.BaiduTranslator(
        "app-id", "secret-key", "zh",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_connector_lines_from(forms),
        min_interval=0,
        sleep=lambda seconds: None,
    )
    results = tr.translate_lines(["Hello world", "line1\nline2", "tail"])
    assert results == ["T:Hello world", "T:line1\nT:line2", "T:tail"]
    assert [f["q"] for f in forms] == ["Hello world", "line1\nline2", "tail"]


def test_translate_html_escapes_entities_in_noscript_and_textarea():
    calls: list[str] = []

    class Fake:
        def translate_lines(self, lines):
            calls.extend(lines)
            return [f"T:{line}" for line in lines]

    html = (
        '<noscript>&lt;b&gt;x&lt;/b&gt;</noscript>'
        '<textarea>&lt;i&gt;y&lt;/i&gt;</textarea>'
        '<p>after</p>'
    )
    out, truncated = translate.translate_html(Fake(), html)
    assert truncated is False
    assert calls == ["after"]
    assert out == '<noscript>&lt;b&gt;x&lt;/b&gt;</noscript><textarea>&lt;i&gt;y&lt;/i&gt;</textarea><p>T:after</p>'


def test_translate_html_translates_text_appended_to_url():
    calls: list[str] = []

    class Fake:
        def translate_lines(self, lines):
            calls.extend(lines)
            return [f"T:{line}" for line in lines]

    html = (
        '<p>https://example.com，请点击查看</p>'
        '<a href="https://example.com/path?q=1">https://example.com/path?q=1</a>'
    )
    out, truncated = translate.translate_html(Fake(), html)
    assert truncated is False
    assert calls == ["https://example.com，请点击查看"]
    assert "T:https://example.com，请点击查看" in out
    assert ">https://example.com/path?q=1</a>" in out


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
        assert data["usage"]["month_chars"] == 0 and data["usage"]["total_requests"] == 0
        assert data["usage"]["month_quota"] == 50000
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
        assert "T:HTTP 正文" in first["html"] and "img-src data:" in first["html"]
        assert len(forms) == 2
        usage = s.get(base + "/api/settings/translation").json()["usage"]
        assert usage["total_chars"] == sum(len(f["q"]) for f in forms)
        assert usage["total_requests"] == len(forms) == usage["month_requests"]
        second = s.post(base + f"/api/messages/{mid}/translate", json={}).json()
        assert second["cached"] is True and len(forms) == 2
        assert s.get(base + "/api/settings/translation").json()["usage"] == usage

        override = s.post(base + f"/api/messages/{mid}/translate", json={"target_lang": "jp"}).json()
        assert override["target_lang"] == "jp" and override["cached"] is False and len(forms) == 4
        usage2 = s.get(base + "/api/settings/translation").json()["usage"]
        assert usage2["total_chars"] == sum(len(f["q"]) for f in forms)
        assert usage2["total_requests"] == len(forms)
        assert s.post(base + f"/api/messages/{mid}/translate", json={"target_lang": "bogus"}).status_code == 400
        assert s.post(base + "/api/messages/999999/translate", json={}).status_code == 404

        cleared = s.put(base + "/api/settings/translation", json={"app_id": "app-1", "clear_key": True})
        assert cleared.status_code == 200 and cleared.json()["configured"] is False
        r = s.post(base + f"/api/messages/{mid}/translate", json={"target_lang": "en"})
        assert r.status_code == 400 and "配置" in r.json()["error"]
    finally:
        _stop_web(env)


# ---------------- 自选平台（OpenAI / Anthropic 兼容） ----------------
def _openai_connector(calls: list, responder=None):
    def connector(target, method, headers, body, timeout):
        payload = json.loads(body.decode("utf-8"))
        calls.append((target, method, dict(headers), payload, timeout))
        text = payload["messages"][-1]["content"]
        if responder:
            content = responder(text)
        else:
            content = "\n".join("T:" + line for line in text.split("\n"))
        if content is None:
            return (200, b"{}", {"Content-Type": "application/json"})
        if not isinstance(content, str):
            return (content[0], content[1], {"Content-Type": "application/json"})
        data = {"choices": [{"message": {"content": content}}]}
        return (200, json.dumps(data, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"})
    return connector


def _anthropic_connector(calls: list, responder=None):
    def connector(target, method, headers, body, timeout):
        payload = json.loads(body.decode("utf-8"))
        calls.append((target, method, dict(headers), payload, timeout))
        text = payload["messages"][-1]["content"]
        if responder:
            content = responder(text)
        else:
            content = "\n".join("T:" + line for line in text.split("\n"))
        if content is None:
            return (200, b"{}", {"Content-Type": "application/json"})
        if isinstance(content, tuple):
            return (content[0], content[1], {"Content-Type": "application/json"})
        data = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": content}],
        }
        return (200, json.dumps(data, ensure_ascii=False).encode("utf-8"), {"Content-Type": "application/json"})
    return connector


def test_openai_compatible_endpoint_and_request():
    assert translate.normalize_provider("CUSTOM") == "custom"
    assert translate.normalize_provider("bogus") == "baidu"
    assert translate.provider_label("custom") == "自选平台"
    assert translate.normalize_custom_endpoint("https://api.deepseek.com") == "https://api.deepseek.com/v1/chat/completions"
    assert translate.normalize_custom_endpoint("https://api.deepseek.com/v1/") == "https://api.deepseek.com/v1/chat/completions"
    assert translate.normalize_custom_endpoint("https://api.openai.com/v1/chat/completions") == "https://api.openai.com/v1/chat/completions"
    assert translate.normalize_custom_endpoint("https://gw.example/compatible-mode/v1") == "https://gw.example/compatible-mode/v1/chat/completions"
    assert translate.normalize_custom_endpoint("https://api.example.com/v1/中文") == "https://api.example.com/v1/%E4%B8%AD%E6%96%87/chat/completions"
    assert translate.normalize_custom_endpoint("http://192.168.1.170:3425") == "http://192.168.1.170:3425/v1/chat/completions"
    assert translate.normalize_custom_endpoint("http://192.168.1.170:3425/v1/") == "http://192.168.1.170:3425/v1/chat/completions"
    assert translate.normalize_custom_endpoint("http://gw.example:8080/chat/completions") == "http://gw.example:8080/chat/completions"
    with pytest.raises(translate.TranslateError) as ei:
        translate.OpenAICompatibleTranslator(
            "https://api.example.com/v1", "sk-中文", "m1", "en",
        )
    assert ei.value.status == 400 and ei.value.code == "translation_config"
    for raw in (
        "", "ftp://api.example.com/v1", "https://api.example.com:8443/v1",
        "http://api.example.com:70000/v1",
        "https://user:pass@api.example.com/v1", "https://api.example.com/v1?x=1",
        "https://api.example.com/v1#frag",
    ):
        with pytest.raises(translate.TranslateError) as ei:
            translate.normalize_custom_endpoint(raw)
        assert ei.value.status == 400 and ei.value.code == "translation_config"

    calls: list = []
    tr = translate.OpenAICompatibleTranslator(
        "https://api.deepseek.com/v1/", "sk-test", "deepseek-chat", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_openai_connector(calls),
        min_interval=0,
        sleep=lambda seconds: None,
    )
    assert tr.translate(" ") == "" and calls == []
    assert tr.translate("你好") == "T:你好"
    assert len(calls) == 1
    target, method, headers, payload, timeout = calls[0]
    assert target.host == "api.deepseek.com" and target.path == "/v1/chat/completions" and target.port == 443
    assert method == "POST" and headers["Authorization"] == "Bearer sk-test"
    assert headers["Content-Type"].startswith("application/json")
    assert payload["model"] == "deepseek-chat" and payload["stream"] is False
    system = payload["messages"][0]["content"]
    assert "英语" in system and "multiple lines" not in system
    assert payload["messages"][-1]["content"] == "你好"
    assert (tr.usage_chars, tr.usage_requests) == (2, 1)


def test_openai_compatible_http_requires_explicit_allowlist(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            seen["host"] = self.headers.get("Host", "")
            seen["auth"] = self.headers.get("Authorization", "")
            seen["path"] = self.path
            text = payload["messages"][-1]["content"]
            body = json.dumps(
                {"choices": [{"message": {"content": "T:" + text}}]}, ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        monkeypatch.setenv("XMAIL_NET_ALLOW_HOSTS", "127.0.0.1")
        tr = translate.OpenAICompatibleTranslator(
            f"http://127.0.0.1:{port}", "sk-local", "group/deepseek", "en",
            min_interval=0, sleep=lambda seconds: None,
        )
        assert tr.translate("你好") == "T:你好"
        assert seen == {
            "host": f"127.0.0.1:{port}", "auth": "Bearer sk-local", "path": "/v1/chat/completions",
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    calls: list = []
    monkeypatch.setenv("XMAIL_NET_ALLOW_HOSTS", "gw.internal")
    default_port = translate.OpenAICompatibleTranslator(
        "http://gw.internal", "k", "m", "en",
        resolver=lambda host, port: ["127.0.0.1"],
        connector=_openai_connector(calls), min_interval=0, sleep=lambda seconds: None,
    )
    assert default_port.translate("a") == "T:a"
    target, _method, headers, _payload, _timeout = calls[0]
    assert target.scheme == "http" and target.port == 80 and target.host_header == "gw.internal"
    assert headers["Host"] == "gw.internal"


def test_openai_compatible_http_endpoint_requires_explicit_allowlist(monkeypatch):
    monkeypatch.delenv("XMAIL_NET_ALLOW_HOSTS", raising=False)
    monkeypatch.delenv("XMAIL_NET_ALLOW_CIDRS", raising=False)
    calls: list = []
    tr = translate.OpenAICompatibleTranslator(
        "http://192.168.1.170:3425", "sk-local", "group/deepseek", "en",
        resolver=lambda host, port: ["192.168.1.170"],
        connector=_openai_connector(calls), min_interval=0, sleep=lambda seconds: None,
    )
    with pytest.raises(translate.TranslateError) as ei:
        tr.translate("你好")
    assert ei.value.status == 502 and ei.value.code == "translation_blocked"
    assert "显式放行" in str(ei.value) and calls == []
    assert (tr.usage_chars, tr.usage_requests) == (0, 0)

    monkeypatch.setenv("XMAIL_NET_ALLOW_HOSTS", "192.168.1.170")
    assert tr.translate("你好") == "T:你好"
    assert len(calls) == 1
    target, method, headers, payload, timeout = calls[0]
    assert target.scheme == "http" and target.host == "192.168.1.170"
    assert target.port == 3425 and target.path == "/v1/chat/completions"
    assert target.host_header == "192.168.1.170:3425"
    assert headers["Authorization"] == "Bearer sk-local"

    monkeypatch.delenv("XMAIL_NET_ALLOW_HOSTS")
    monkeypatch.setenv("XMAIL_NET_ALLOW_CIDRS", "192.168.1.0/24")
    calls.clear()
    assert tr.translate("世界") == "T:世界"
    assert len(calls) == 1

    monkeypatch.delenv("XMAIL_NET_ALLOW_CIDRS")
    public_calls: list = []
    public_http = translate.OpenAICompatibleTranslator(
        "http://api.example.com/v1", "sk-x", "m1", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_openai_connector(public_calls), min_interval=0, sleep=lambda seconds: None,
    )
    with pytest.raises(translate.TranslateError) as ei:
        public_http.translate("hello")
    assert ei.value.code == "translation_blocked" and public_calls == []


def test_openai_compatible_parsing_errors_and_usage():
    def content_list(target, method, headers, body, timeout):
        return (200, json.dumps({"choices": [{"message": {"content": [
            {"type": "text", "text": "A"}, {"type": "text", "text": "B"},
        ]}}]}).encode(), {})

    tr = translate.OpenAICompatibleTranslator(
        "https://api.example.com/v1", "", "m1", "zh",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=content_list, min_interval=0, sleep=lambda seconds: None,
    )
    assert tr.translate("hi") == "AB"
    assert (tr.usage_chars, tr.usage_requests) == (2, 1)

    def make(status, body: bytes):
        return translate.OpenAICompatibleTranslator(
            "https://api.example.com/v1", "sk-x", "m1", "zh",
            resolver=lambda host, port: ["93.184.216.34"],
            connector=lambda target, method, headers, body_, timeout: (status, body, {}),
            min_interval=0, sleep=lambda seconds: None,
        )

    cases = [
        ((401, b'{"error":{"message":"bad key"}}'), 400, "translation_auth"),
        ((403, b'{"error":{"message":"forbidden"}}'), 400, "translation_auth"),
        ((429, b'{"error":{"message":"rate"}}'), 429, "translation_rate_limit"),
        ((404, b'{"error":{"message":"model not found"}}'), 400, "translation_config"),
        ((400, b'{"error":{"message":"insufficient quota"}}'), 502, "translation_quota"),
        ((302, b""), 502, "translation_redirect"),
        ((500, b"gateway oops"), 502, "translation_error"),
        ((200, b"not json"), 502, "translation_response"),
        ((200, json.dumps({"choices": []}).encode()), 502, "translation_empty"),
        ((200, json.dumps({"error": {"message": "bad model"}}).encode()), 502, "translation_error"),
    ]
    for resp, status, code in cases:
        bad = make(*resp)
        with pytest.raises(translate.TranslateError) as ei:
            bad.translate("hello")
        assert ei.value.status == status and ei.value.code == code
        assert (bad.usage_chars, bad.usage_requests) == (0, 0)


def test_openai_compatible_batch_lines_fallback_and_no_auth_header():
    calls: list = []
    tr = translate.OpenAICompatibleTranslator(
        "https://api.example.com/v1", "", "m1", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_openai_connector(calls), min_interval=0, sleep=lambda seconds: None,
    )
    assert tr.translate_lines(["你好", "世界"]) == ["T:你好", "T:世界"]
    assert len(calls) == 1
    target, method, headers, payload, timeout = calls[0]
    assert payload["messages"][-1]["content"] == "你好\n世界"
    assert "multiple lines" in payload["messages"][0]["content"]
    assert "Authorization" not in headers
    assert (tr.usage_chars, tr.usage_requests) == (5, 1)

    def mismatch(text: str):
        return "only one" if "\n" in text else ("T:" + text)

    calls2: list = []
    tr2 = translate.OpenAICompatibleTranslator(
        "https://api.example.com/v1", "sk-x", "m1", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_openai_connector(calls2, responder=mismatch),
        min_interval=0, sleep=lambda seconds: None,
    )
    assert tr2.translate_lines(["a", "b"]) == ["T:a", "T:b"]
    assert len(calls2) == 3  # 批量行数不匹配后逐行回退
    assert (tr2.usage_chars, tr2.usage_requests) == (5, 3)


def test_anthropic_endpoint_and_request():
    assert translate.normalize_custom_protocol("ANTHROPIC") == "anthropic"
    assert translate.normalize_custom_protocol("bogus") == "openai"
    assert translate.custom_protocol_label("anthropic") == "Anthropic 兼容"
    assert translate.custom_protocol_options() == [
        {"id": "openai", "label": "OpenAI 兼容"},
        {"id": "anthropic", "label": "Anthropic 兼容"},
    ]
    assert translate.normalize_custom_endpoint("https://api.anthropic.com", "anthropic") == "https://api.anthropic.com/v1/messages"
    assert translate.normalize_custom_endpoint("https://api.anthropic.com/v1/", "anthropic") == "https://api.anthropic.com/v1/messages"
    assert translate.normalize_custom_endpoint("https://api.anthropic.com/v1/messages", "anthropic") == "https://api.anthropic.com/v1/messages"
    assert translate.normalize_custom_endpoint("http://192.168.1.170:3425", "anthropic") == "http://192.168.1.170:3425/v1/messages"
    assert translate.normalize_custom_endpoint("http://gw.example:8080/v1/chat/completions", "anthropic") == "http://gw.example:8080/v1/messages"
    assert translate.normalize_custom_endpoint("https://api.example.com/v1/messages", "openai") == "https://api.example.com/v1/chat/completions"
    with pytest.raises(translate.TranslateError) as ei:
        translate.normalize_custom_endpoint("https://api.example.com", "bogus")
    assert ei.value.status == 400 and ei.value.code == "translation_config"

    calls: list = []
    tr = translate.AnthropicCompatibleTranslator(
        "https://api.anthropic.com", "sk-ant-test", "claude-opus-5-5", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_anthropic_connector(calls),
        min_interval=0,
        sleep=lambda seconds: None,
    )
    assert tr.translate(" ") == "" and calls == []
    assert tr.translate("你好") == "T:你好"
    assert len(calls) == 1
    target, method, headers, payload, timeout = calls[0]
    assert target.host == "api.anthropic.com" and target.path == "/v1/messages" and target.port == 443
    assert method == "POST"
    assert headers["x-api-key"] == "sk-ant-test"
    assert headers["anthropic-version"] == translate.ANTHROPIC_VERSION
    assert headers["Content-Type"].startswith("application/json")
    assert "Authorization" not in headers
    assert payload["model"] == "claude-opus-5-5"
    assert payload["max_tokens"] == translate.ANTHROPIC_MAX_TOKENS
    assert payload["messages"] == [{"role": "user", "content": "你好"}]
    assert "英语" in payload["system"] and "multiple lines" not in payload["system"]
    assert (tr.usage_chars, tr.usage_requests) == (2, 1)
    assert tr.cache_identity.startswith("anthropic\0https://api.anthropic.com/v1/messages\0")


def test_anthropic_parsing_errors_and_usage():
    def blocks(target, method, headers, body, timeout):
        return (200, json.dumps({"content": [
            {"type": "thinking", "thinking": "隐藏思考"},
            {"type": "text", "text": "A"},
            {"type": "text", "text": "B"},
        ]}).encode(), {})

    tr = translate.AnthropicCompatibleTranslator(
        "https://api.anthropic.com", "k", "m", "zh",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=blocks, min_interval=0, sleep=lambda seconds: None,
    )
    assert tr.translate("hi") == "AB"
    assert (tr.usage_chars, tr.usage_requests) == (2, 1)

    def make(status, body: bytes):
        return translate.AnthropicCompatibleTranslator(
            "https://api.anthropic.com", "sk-ant", "m", "zh",
            resolver=lambda host, port: ["93.184.216.34"],
            connector=lambda target, method, headers, body_, timeout: (status, body, {}),
            min_interval=0, sleep=lambda seconds: None,
        )

    cases = [
        ((401, b'{"type":"error","error":{"type":"authentication_error","message":"invalid x-api-key"}}'), 400, "translation_auth"),
        ((403, b'{"type":"error","error":{"type":"permission_error","message":"forbidden"}}'), 400, "translation_auth"),
        ((429, b'{"type":"error","error":{"type":"rate_limit_error","message":"rate"}}'), 429, "translation_rate_limit"),
        ((404, b'{"type":"error","error":{"type":"not_found_error","message":"model not found"}}'), 400, "translation_config"),
        ((400, b'{"type":"error","error":{"type":"invalid_request_error","message":"credit balance is too low"}}'), 502, "translation_quota"),
        ((302, b""), 502, "translation_redirect"),
        ((500, b"gateway oops"), 502, "translation_error"),
        ((200, b"not json"), 502, "translation_response"),
        ((200, json.dumps({"content": []}).encode()), 502, "translation_empty"),
        ((200, json.dumps({"type": "error", "error": {"type": "api_error", "message": "bad model"}}).encode()), 502, "translation_error"),
        ((200, json.dumps({"content": [], "stop_reason": "refusal"}).encode()), 502, "translation_refused"),
    ]
    for resp, status, code in cases:
        bad = make(*resp)
        with pytest.raises(translate.TranslateError) as ei:
            bad.translate("hello")
        assert ei.value.status == status and ei.value.code == code
        assert (bad.usage_chars, bad.usage_requests) == (0, 0)


def test_anthropic_batch_lines_and_no_auth_header():
    calls: list = []
    tr = translate.AnthropicCompatibleTranslator(
        "https://api.anthropic.com", "", "m", "en",
        resolver=lambda host, port: ["93.184.216.34"],
        connector=_anthropic_connector(calls), min_interval=0, sleep=lambda seconds: None,
    )
    assert tr.translate_lines(["你好", "世界"]) == ["T:你好", "T:世界"]
    assert len(calls) == 1
    target, method, headers, payload, timeout = calls[0]
    assert payload["messages"][-1]["content"] == "你好\n世界"
    assert "multiple lines" in payload["system"]
    assert "x-api-key" not in headers
    assert (tr.usage_chars, tr.usage_requests) == (5, 1)


def test_anthropic_http_requires_explicit_allowlist(monkeypatch):
    monkeypatch.delenv("XMAIL_NET_ALLOW_HOSTS", raising=False)
    monkeypatch.delenv("XMAIL_NET_ALLOW_CIDRS", raising=False)
    calls: list = []
    tr = translate.AnthropicCompatibleTranslator(
        "http://192.168.1.170:3425", "sk-local", "group/deepseek", "en",
        resolver=lambda host, port: ["192.168.1.170"],
        connector=_anthropic_connector(calls), min_interval=0, sleep=lambda seconds: None,
    )
    with pytest.raises(translate.TranslateError) as ei:
        tr.translate("你好")
    assert ei.value.status == 502 and ei.value.code == "translation_blocked"
    assert "显式放行" in str(ei.value) and calls == []
    assert (tr.usage_chars, tr.usage_requests) == (0, 0)

    monkeypatch.setenv("XMAIL_NET_ALLOW_HOSTS", "192.168.1.170")
    assert tr.translate("你好") == "T:你好"
    assert len(calls) == 1
    target, method, headers, payload, timeout = calls[0]
    assert target.scheme == "http" and target.host == "192.168.1.170"
    assert target.port == 3425 and target.path == "/v1/messages"
    assert target.host_header == "192.168.1.170:3425"
    assert headers["x-api-key"] == "sk-local"
    assert headers["anthropic-version"] == translate.ANTHROPIC_VERSION


def test_custom_provider_settings_translation_and_usage_isolation(service):
    svc = service
    svc.translate_interval = 0
    svc.translate_sleep = lambda seconds: None
    calls: list = []
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = _openai_connector(calls)
    status = svc.translation_status()
    assert [p["id"] for p in status["providers"]] == ["baidu", "custom"]
    assert status["provider"] == "baidu" and status["configured"] is False

    saved = svc.save_translation_settings({
        "provider": "custom",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "key": "sk-secret",
        "target_lang": "en",
    })
    assert saved["provider"] == "custom" and saved["provider_label"] == "自选平台"
    assert saved["configured"] is True and saved["has_key"] is True and saved["from_env"] is False
    assert saved["base_url"] == "https://api.deepseek.com/v1/chat/completions"
    assert saved["model"] == "deepseek-chat"
    assert "sk-secret" not in json.dumps(saved, ensure_ascii=False)
    custom = next(p for p in saved["providers"] if p["id"] == "custom")
    assert custom["configured"] is True and custom["has_key"] is True
    assert custom["base_url"].endswith("/v1/chat/completions") and custom["model"] == "deepseek-chat"
    enc = svc.db.get_meta(svc.TRANSLATE_CUSTOM_SECRET_KEY, "")
    assert enc.startswith("v1:") and "sk-secret" not in enc and svc.crypto.decrypt(enc) == "sk-secret"
    assert saved["usage"]["provider"] == "custom" and saved["usage"]["month_quota"] == 0

    aid = add_account(svc)["id"]
    mid = _ingest(svc, aid, "自定义测试", "自定义正文")
    res = svc.translate_message(mid)
    assert res["ok"] is True and res["provider"] == "custom"
    assert res["provider_label"] == "自选平台"
    assert res["subject"] == "T:自定义测试" and res["body_text"] == "T:自定义正文"
    assert len(calls) == 2 and calls[0][2]["Authorization"] == "Bearer sk-secret"
    assert calls[0][0].host == "api.deepseek.com" and calls[0][0].path == "/v1/chat/completions"
    cached = svc.translate_message(mid)
    assert cached["cached"] is True and len(calls) == 2
    row = svc.db.query_one(
        "SELECT * FROM message_translations WHERE message_id=? AND provider='custom' AND target_lang='en'",
        (mid,),
    )
    assert row is not None and row["subject"] == "T:自定义测试"
    usage = svc.translation_status()["usage"]
    assert usage["month_chars"] == sum(len(c[3]["messages"][-1]["content"]) for c in calls)
    assert usage["month_requests"] == 2 and usage["total_requests"] == 2

    # 切换回百度：使用独立缓存与独立用量，缺凭据时不会复用自选平台结果。
    back = svc.save_translation_settings({"provider": "baidu"})
    assert back["provider"] == "baidu" and back["configured"] is False
    assert back["usage"]["month_chars"] == 0 and back["usage"]["total_requests"] == 0
    with pytest.raises(ApiError):
        svc.translate_message(mid)

    svc.save_translation_settings({"provider": "custom"})
    again = svc.translate_message(mid)
    assert again["cached"] is True and again["provider"] == "custom" and len(calls) == 2

    # 清理自定义密钥后仍保留接口配置，但状态为未配置密钥（连接可无鉴权）。
    cleared = svc.save_translation_settings({"provider": "custom", "clear_key": True})
    assert cleared["configured"] is True and cleared["has_key"] is False
    assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_SECRET_KEY, "") == ""
    svc.config.translate_monthly_quota = 120000
    assert svc.translation_status()["usage"]["month_quota"] == 120000



def test_custom_provider_anthropic_protocol_translation_and_switch(service):
    svc = service
    svc.translate_interval = 0
    svc.translate_sleep = lambda seconds: None
    calls: list = []
    svc.net_resolver = lambda host, port: ["93.184.216.34"]
    svc.net_connector = _anthropic_connector(calls)

    saved = svc.save_translation_settings({
        "provider": "custom",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "model": "claude-opus-5-5",
        "key": "sk-ant-secret",
        "target_lang": "en",
    })
    assert saved["provider"] == "custom" and saved["protocol"] == "anthropic"
    assert saved["protocol_label"] == "Anthropic 兼容"
    assert saved["base_url"] == "https://api.anthropic.com/v1/messages"
    assert saved["protocols"] == translate.custom_protocol_options()
    assert saved["protocol_from_env"] is False
    custom = next(p for p in saved["providers"] if p["id"] == "custom")
    assert custom["protocol"] == "anthropic" and custom["base_url"].endswith("/v1/messages")

    client = svc._make_translation_client("custom", "en")
    assert isinstance(client, translate.AnthropicCompatibleTranslator)

    aid = add_account(svc)["id"]
    mid = _ingest(svc, aid, "Anthropic 测试", "Anthropic 正文")
    res = svc.translate_message(mid)
    assert res["ok"] is True and res["provider"] == "custom"
    assert res["subject"] == "T:Anthropic 测试" and res["body_text"] == "T:Anthropic 正文"
    assert len(calls) == 2
    target, _method, headers, payload, _timeout = calls[0]
    assert target.host == "api.anthropic.com" and target.path == "/v1/messages"
    assert headers["x-api-key"] == "sk-ant-secret"
    assert headers["anthropic-version"] == translate.ANTHROPIC_VERSION
    assert "Authorization" not in headers
    assert payload["max_tokens"] == translate.ANTHROPIC_MAX_TOKENS
    assert payload["messages"][-1]["content"] == "Anthropic 测试"
    cached = svc.translate_message(mid)
    assert cached["cached"] is True and len(calls) == 2
    row = svc.db.query_one(
        "SELECT * FROM message_translations WHERE message_id=? AND provider='custom' AND target_lang='en'",
        (mid,),
    )
    assert row is not None and row["subject"] == "T:Anthropic 测试"

    # 仅切换协议：已保存 URL 自动从 /v1/messages 改写为 /v1/chat/completions
    back = svc.save_translation_settings({"provider": "custom", "protocol": "openai"})
    assert back["protocol"] == "openai" and back["base_url"] == "https://api.anthropic.com/v1/chat/completions"
    assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_URL_KEY, "") == "https://api.anthropic.com/v1/chat/completions"
    assert isinstance(svc._make_translation_client("custom", "en"), translate.OpenAICompatibleTranslator)
    # 旧 Anthropic 缓存按协议标识隔离，不会误用为 OpenAI 译文
    svc.net_connector = _openai_connector(calls)
    switched = svc.translate_message(mid)
    assert switched["cached"] is False and len(calls) == 4
    assert calls[-1][0].path == "/v1/chat/completions"

    with pytest.raises(ApiError) as ei:
        svc.save_translation_settings({"provider": "custom", "protocol": "bogus"})
    assert "协议" in str(ei.value)


def test_custom_provider_protocol_env_lock_and_env_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("XMAIL_NET_ALLOW_HOSTS", raising=False)
    monkeypatch.delenv("XMAIL_NET_ALLOW_CIDRS", raising=False)

    # XMAIL_TRANSLATE_PROTOCOL 锁定协议
    svc = MailService(make_config(
        tmp_path / "locked",
        translate_provider="custom",
        translate_protocol="anthropic",
        translate_api_url="https://api.example.com/v1",
        translate_model="claude-x",
        translate_api_key="env-key",
    ))
    try:
        st = svc.translation_status()
        assert st["protocol"] == "anthropic" and st["protocol_from_env"] is True
        assert st["base_url"] == "https://api.example.com/v1/messages"
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"protocol": "openai"})
        assert "XMAIL_TRANSLATE_PROTOCOL" in str(ei.value)
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"base_url": "https://other.example"})
        assert "环境变量" in str(ei.value)
        # 同值提交与其它设置仍可保存
        assert svc.save_translation_settings({"protocol": "anthropic", "target_lang": "jp"})["target_lang"] == "jp"
        client = svc._make_translation_client("custom", "en")
        assert isinstance(client, translate.AnthropicCompatibleTranslator)
    finally:
        svc.db.close()

    # 仅平台被 env 锁定、凭据来自 env、协议未锁定时：可在 UI 切换协议
    svc2 = MailService(make_config(
        tmp_path / "unlocked",
        translate_provider="custom",
        translate_api_url="http://192.168.1.170:3425",
        translate_model="group/deepseek",
        translate_api_key="sk-magpie-key-8fdfa532ca66b98bc0dc5d5e021b5f30baa8cf7e52bcf7af",
    ))
    try:
        st = svc2.translation_status()
        assert st["protocol"] == "openai" and st["protocol_from_env"] is False
        assert st["base_url"] == "http://192.168.1.170:3425/v1/chat/completions"
        switched = svc2.save_translation_settings({"provider": "custom", "protocol": "anthropic"})
        assert switched["protocol"] == "anthropic" and switched["from_env"] is True
        assert switched["base_url"] == "http://192.168.1.170:3425/v1/messages"
        # 凭据仍来自 env，未被写入数据库
        assert svc2.db.get_meta(svc2.TRANSLATE_CUSTOM_URL_KEY, "") == ""
        assert svc2.db.get_meta(svc2.TRANSLATE_CUSTOM_SECRET_KEY, "") == ""
        assert isinstance(svc2._make_translation_client("custom", "en"), translate.AnthropicCompatibleTranslator)
        again = svc2.save_translation_settings({"provider": "custom", "protocol": "openai"})
        assert again["base_url"] == "http://192.168.1.170:3425/v1/chat/completions"
    finally:
        svc2.db.close()


def test_custom_provider_validation_and_env_override(tmp_path):
    svc = MailService(make_config(tmp_path))
    try:
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"provider": "custom", "base_url": "ftp://bad.example", "model": "m"})
        assert ei.value.status == 400 and "HTTP 或 HTTPS" in str(ei.value)
        with pytest.raises(ApiError):
            svc.save_translation_settings({"provider": "custom", "base_url": "https://api.example.com/v1"})
        with pytest.raises(ApiError):
            svc.save_translation_settings({"provider": "bogus"})
        with pytest.raises(ApiError):
            svc.save_translation_settings({"provider": "custom", "base_url": "https://a.example/v1", "model": "m", "key": "k", "clear_key": True})
        saved = svc.save_translation_settings({"provider": "custom", "base_url": "https://a.example/v1", "model": "m"})
        assert saved["configured"] is True and saved["has_key"] is False
        saved_http = svc.save_translation_settings({
            "provider": "custom", "base_url": "http://192.168.1.170:3425",
        })
        assert saved_http["base_url"] == "http://192.168.1.170:3425/v1/chat/completions"
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"provider": "custom", "base_url": "https://a.example/v1", "model": None})
        assert "模型" in str(ei.value)
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({
                "provider": "custom", "base_url": "https://a.example/v1", "model": "m", "key": "sk-中文",
            })
        assert "API Key" in str(ei.value)
    finally:
        svc.db.close()

    svc2 = MailService(make_config(
        tmp_path / "env",
        translate_provider="custom",
        translate_api_url="https://api.example.com/v1",
        translate_model="env-model",
        translate_api_key="env-key",
        translate_monthly_quota=90000,
    ))
    try:
        st = svc2.translation_status()
        assert st["provider"] == "custom" and st["provider_from_env"] is True
        assert st["configured"] is True and st["from_env"] is True
        assert st["base_url"] == "https://api.example.com/v1/chat/completions"
        assert st["model"] == "env-model" and st["usage"]["month_quota"] == 90000
        with pytest.raises(ApiError) as ei:
            svc2.save_translation_settings({
                "provider": "custom", "base_url": "https://other.example/v1", "model": "other",
            })
        assert "环境变量" in str(ei.value)
        # XMAIL_TRANSLATE_PROVIDER 仅作初始默认，不锁定切换；DB 保存的选择优先于 env
        assert svc2.save_translation_settings({"provider": "baidu"})["provider"] == "baidu"
        assert svc2.save_translation_settings({"target_lang": "jp"})["target_lang"] == "jp"
    finally:
        svc2.db.close()

    # 同一数据库重建实例（模拟重启）：DB 里已保存 baidu，env 仍为 custom，应优先 DB
    svc3 = MailService(make_config(
        tmp_path / "env",
        translate_provider="custom",
        translate_api_url="https://api.example.com/v1",
        translate_model="env-model",
    ))
    try:
        assert svc3.translation_status()["provider"] == "baidu"
        assert svc3.translation_status()["configured"] is False  # 百度凭据未配，按当前平台状态如实返回
    finally:
        svc3.db.close()


def test_translation_provider_env_is_default_only_and_hot_switch(tmp_path, monkeypatch):
    """XMAIL_TRANSLATE_PROVIDER 只决定初始默认；前端可热切换并持久化，重启后仍是 DB 选择。"""
    from xmail.config import Config

    for name in ("XMAIL_TRANSLATE_PROVIDER",):
        monkeypatch.delenv(name, raising=False)
    db_root = tmp_path / "hot"
    monkeypatch.setenv("XMAIL_TRANSLATE_PROVIDER", "custom")
    monkeypatch.setenv("XMAIL_TRANSLATE_API_URL", "http://192.168.1.170:3425")
    monkeypatch.setenv("XMAIL_TRANSLATE_MODEL", "group/deepseek")
    monkeypatch.setenv("XMAIL_TRANSLATE_API_KEY", "env-key")
    monkeypatch.setenv("XMAIL_NET_ALLOW_HOSTS", "192.168.1.170")
    monkeypatch.setattr("xmail.config.load_dotenv", lambda path: None)

    svc = MailService(Config.from_env(db_root))
    try:
        # 1) DB 无记录 → 用 env 默认 custom
        st = svc.translation_status()
        assert st["provider"] == "custom" and st["configured"] is True
        assert st["base_url"] == "http://192.168.1.170:3425/v1/chat/completions"

        # 2) 前端下拉只提交 {provider: "baidu"} 也能热切换成功（不校验百度表单字段）
        switched = svc.save_translation_settings({"provider": "baidu"})
        assert switched["provider"] == "baidu"
        assert svc._make_translation_client.__name__ == "_make_translation_client"
        assert svc._translation_provider() == "baidu"
        assert svc.translation_usage()["provider"] == "baidu"

        # 3) 前端下拉切回 custom 同样即时生效，且 env 凭据不被改动/写入 DB
        back = svc.save_translation_settings({"provider": "custom"})
        assert back["provider"] == "custom" and back["configured"] is True
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_URL_KEY, "") == ""
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_SECRET_KEY, "") == ""
    finally:
        svc.db.close()

    # 4) 未设 env 时默认 baidu；DB 保存 custom 后 env 改 baidu 也不覆盖 DB
    for name in (
        "XMAIL_TRANSLATE_PROVIDER", "XMAIL_TRANSLATE_API_URL",
        "XMAIL_TRANSLATE_MODEL", "XMAIL_TRANSLATE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    plain = MailService(Config.from_env(tmp_path / "plain"))
    try:
        assert plain.translation_status()["provider"] == "baidu"
        assert plain._translation_provider_from_env() is False
        assert plain.save_translation_settings({
            "provider": "custom", "base_url": "https://a.example/v1", "model": "m",
        })["provider"] == "custom"
    finally:
        plain.db.close()

    monkeypatch.setenv("XMAIL_TRANSLATE_PROVIDER", "baidu")
    again = MailService(Config.from_env(db_root))
    try:
        assert again.translation_status()["provider"] == "custom"
    finally:
        again.db.close()


def test_translate_env_config_parsing(tmp_path, monkeypatch):
    from xmail.config import Config

    for name in (
        "XMAIL_TRANSLATE_PROVIDER", "XMAIL_TRANSLATE_PROTOCOL", "XMAIL_TRANSLATE_API_URL",
        "XMAIL_TRANSLATE_MODEL", "XMAIL_TRANSLATE_API_KEY", "XMAIL_TRANSLATE_MONTHLY_QUOTA",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg = Config.from_env(tmp_path)
    assert cfg.translate_provider == "" and cfg.translate_protocol == ""
    assert cfg.translate_api_url == "" and cfg.translate_model == ""
    assert cfg.translate_api_key == "" and cfg.translate_monthly_quota == 0
    assert cfg.translation_monthly_quota("custom") == 0

    monkeypatch.setenv("XMAIL_TRANSLATE_PROVIDER", "CUSTOM")
    monkeypatch.setenv("XMAIL_TRANSLATE_PROTOCOL", " Anthropic ")
    monkeypatch.setenv("XMAIL_TRANSLATE_API_URL", " https://api.example.com/v1 ")
    monkeypatch.setenv("XMAIL_TRANSLATE_MODEL", "m1")
    monkeypatch.setenv("XMAIL_TRANSLATE_API_KEY", "k1")
    monkeypatch.setenv("XMAIL_TRANSLATE_MONTHLY_QUOTA", "120000")
    cfg = Config.from_env(tmp_path)
    assert cfg.translate_provider == "custom" and cfg.translate_protocol == "anthropic"
    assert cfg.translate_api_url == "https://api.example.com/v1"
    assert cfg.translate_model == "m1" and cfg.translate_api_key == "k1"
    assert cfg.translate_monthly_quota == 120000 and cfg.translation_monthly_quota("custom") == 120000
    monkeypatch.setenv("XMAIL_TRANSLATE_MONTHLY_QUOTA", "bogus")
    assert Config.from_env(tmp_path).translate_monthly_quota == 0
    monkeypatch.setenv("XMAIL_TRANSLATE_MONTHLY_QUOTA", "-5")
    assert Config.from_env(tmp_path).translation_monthly_quota("custom") == 0


def test_translation_http_custom_provider(tmp_path):
    env = _start_web(tmp_path)
    try:
        svc = env.service
        svc.translate_interval = 0
        svc.translate_sleep = lambda seconds: None
        calls: list = []
        svc.net_resolver = lambda host, port: ["93.184.216.34"]
        svc.net_connector = _openai_connector(calls)
        aid = add_account(svc)["id"]
        mid = _ingest(svc, aid, "HTTP 自选", "HTTP 自选正文")
        base = env.base
        s = requests.Session()
        s.headers.update({"Connection": "close"})

        data = s.get(base + "/api/settings/translation").json()
        assert [p["id"] for p in data["providers"]] == ["baidu", "custom"]
        assert data["provider"] == "baidu"

        r = s.put(base + "/api/settings/translation", json={
            "provider": "custom",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "key": "sk-http",
            "target_lang": "en",
        })
        assert r.status_code == 200
        saved = r.json()
        assert saved["provider"] == "custom" and saved["configured"] is True
        assert "sk-http" not in r.text
        assert s.get(base + "/api/settings/translation").json()["base_url"].endswith("/v1/chat/completions")

        first = s.post(base + f"/api/messages/{mid}/translate", json={})
        assert first.status_code == 200
        body = first.json()
        assert body["ok"] is True and body["provider"] == "custom" and body["cached"] is False
        assert body["provider_label"] == "自选平台"
        assert body["subject"] == "T:HTTP 自选" and "T:HTTP 自选正文" in body["body_text"]
        assert len(calls) == 2 and calls[0][2]["Authorization"] == "Bearer sk-http"
        second = s.post(base + f"/api/messages/{mid}/translate", json={}).json()
        assert second["cached"] is True and len(calls) == 2
        usage = s.get(base + "/api/settings/translation").json()["usage"]
        assert usage["provider"] == "custom" and usage["month_requests"] == 2
    finally:
        _stop_web(env)


# ---------------- P1-1 / P2-9：环境变量逐字段来源，不与数据库凭据混装 ----------------


def test_custom_env_url_does_not_fall_back_to_db_key(tmp_path):
    svc = MailService(make_config(tmp_path))
    try:
        saved = svc.save_translation_settings({
            "provider": "custom", "base_url": "https://db.example.com/v1",
            "model": "db-model", "key": "db-secret",
        })
        assert saved["has_key"] is True
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_SECRET_KEY, "") != ""
    finally:
        svc.db.close()

    # 同一份数据库：env 指定了接口地址但未设置 XMAIL_TRANSLATE_API_KEY → 不得回落到数据库密钥
    svc2 = MailService(make_config(tmp_path, translate_api_url="https://env.example.com/v1"))
    try:
        url, model, key, from_env = svc2._custom_translation_credentials()
        assert url == "https://env.example.com/v1" and model == "db-model"
        assert key == "" and from_env is True
        st = svc2.translation_status()
        custom = next(p for p in st["providers"] if p["id"] == "custom")
        assert custom["has_key"] is False
        assert custom["base_url_from_env"] is True and custom["model_from_env"] is False
        assert custom["key_from_env"] is False

        # env URL 且无 env key：本地密钥不会被使用，写密钥被拒
        with pytest.raises(ApiError) as ei:
            svc2.save_translation_settings({"provider": "custom", "key": "new-secret"})
        assert "环境变量" in str(ei.value)
        # 未锁定的模型仍可保存
        assert svc2.save_translation_settings({"provider": "custom", "model": "new-model"})["model"] == "new-model"
        assert svc2.db.get_meta(svc2.TRANSLATE_CUSTOM_MODEL_KEY, "") == "new-model"
        # env URL 同值提交不报错，也不会改写数据库里的旧地址
        before_url = svc2.db.get_meta(svc2.TRANSLATE_CUSTOM_URL_KEY, "")
        ok = svc2.save_translation_settings({
            "provider": "custom", "base_url": "https://env.example.com/v1/chat/completions",
        })
        assert ok["base_url"] == "https://env.example.com/v1/chat/completions"
        assert svc2.db.get_meta(svc2.TRANSLATE_CUSTOM_URL_KEY, "") == before_url
    finally:
        svc2.db.close()


def test_custom_env_url_and_key_override_db(tmp_path):
    svc = MailService(make_config(
        tmp_path, translate_api_url="https://env.example.com/v1",
        translate_model="env-model", translate_api_key="env-secret",
    ))
    try:
        url, model, key, from_env = svc._custom_translation_credentials()
        assert (url, model, key) == ("https://env.example.com/v1", "env-model", "env-secret")
        assert from_env is True
        st = svc.translation_status()
        custom = next(p for p in st["providers"] if p["id"] == "custom")
        assert custom["base_url_from_env"] is True
        assert custom["model_from_env"] is True
        assert custom["key_from_env"] is True

        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"provider": "custom", "key": "x"})
        assert "环境变量" in str(ei.value)
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"provider": "custom", "clear_key": True})
        assert "环境变量" in str(ei.value)
        # 同值提交仍可保存（且不写库）
        st2 = svc.save_translation_settings({
            "provider": "custom", "base_url": "https://env.example.com/v1/chat/completions",
            "model": "env-model", "target_lang": "jp",
        })
        assert st2["target_lang"] == "jp"
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_URL_KEY, "") == ""
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_MODEL_KEY, "") == ""
    finally:
        svc.db.close()


def test_custom_env_key_only_allows_editing_url_and_model(tmp_path):
    svc = MailService(make_config(tmp_path, translate_api_key="env-secret"))
    try:
        st = svc.translation_status()
        custom = next(p for p in st["providers"] if p["id"] == "custom")
        assert custom["key_from_env"] is True
        assert custom["base_url_from_env"] is False and custom["model_from_env"] is False
        assert custom["has_key"] is True and custom["from_env"] is True

        saved = svc.save_translation_settings({
            "provider": "custom", "base_url": "https://api.example.com/v1", "model": "m1",
        })
        assert saved["base_url"] == "https://api.example.com/v1/chat/completions"
        assert saved["model"] == "m1" and saved["configured"] is True
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_URL_KEY, "").endswith("/v1/chat/completions")
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_MODEL_KEY, "") == "m1"
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_SECRET_KEY, "") == ""
        # 密钥由 env 提供：改 key / clear_key 都拒
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"provider": "custom", "key": "new-key"})
        assert "环境变量" in str(ei.value)
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"provider": "custom", "clear_key": True})
        assert "环境变量" in str(ei.value)
        url, model, key, _ = svc._custom_translation_credentials()
        assert url.endswith("/v1/chat/completions") and model == "m1" and key == "env-secret"

        # URL 未被 env 锁定：切换协议仍会改写数据库里的接口地址
        switched = svc.save_translation_settings({"provider": "custom", "protocol": "anthropic"})
        assert switched["protocol"] == "anthropic" and switched["base_url"].endswith("/v1/messages")
        assert svc.db.get_meta(svc.TRANSLATE_CUSTOM_URL_KEY, "").endswith("/v1/messages")
    finally:
        svc.db.close()


def test_baidu_env_app_id_only_allows_key_change(tmp_path):
    svc = MailService(make_config(tmp_path, baidu_app_id="env-app"))
    try:
        st = svc.translation_status()
        baidu = next(p for p in st["providers"] if p["id"] == "baidu")
        assert baidu["app_id_from_env"] is True and baidu["key_from_env"] is False
        assert baidu["from_env"] is True and baidu["has_key"] is False
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"app_id": "other"})
        assert "环境变量" in str(ei.value)

        saved = svc.save_translation_settings({"app_id": "env-app", "key": "db-key"})
        assert saved["configured"] is True and saved["has_key"] is True
        assert svc.db.get_meta(svc.TRANSLATE_SECRET_KEY, "") != ""
        assert svc.db.get_meta(svc.TRANSLATE_APP_KEY, "") == ""
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"app_id": "changed", "key": "db-key2"})
        assert "环境变量" in str(ei.value)
    finally:
        svc.db.close()


def test_baidu_env_key_only_allows_editing_app_id(tmp_path):
    svc = MailService(make_config(tmp_path, baidu_key="env-key"))
    try:
        st = svc.translation_status()
        baidu = next(p for p in st["providers"] if p["id"] == "baidu")
        assert baidu["key_from_env"] is True and baidu["app_id_from_env"] is False
        saved = svc.save_translation_settings({"app_id": "db-app"})
        assert saved["app_id"] == "db-app" and saved["configured"] is True
        assert svc.db.get_meta(svc.TRANSLATE_APP_KEY, "") == "db-app"
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"key": "x"})
        assert "环境变量" in str(ei.value)
        with pytest.raises(ApiError) as ei:
            svc.save_translation_settings({"clear_key": True})
        assert "环境变量" in str(ei.value)
    finally:
        svc.db.close()


def test_translation_status_exposes_per_field_env_flags(tmp_path):
    svc = MailService(make_config(
        tmp_path, translate_api_url="https://env.example.com/v1", translate_api_key="k",
    ))
    try:
        svc.save_translation_settings({"provider": "custom"})
        st = svc.translation_status()
        custom = next(p for p in st["providers"] if p["id"] == "custom")
        assert custom["base_url_from_env"] is True
        assert custom["model_from_env"] is False
        assert custom["key_from_env"] is True
        assert custom["from_env"] is True and st["from_env"] is True

        cap = svc.capabilities()["translation"]
        cap_custom = next(p for p in cap["providers"] if p["id"] == "custom")
        assert cap_custom["base_url_from_env"] is True and cap_custom["key_from_env"] is True
        assert "base_url" not in cap_custom
        cap_baidu = next(p for p in cap["providers"] if p["id"] == "baidu")
        assert cap_baidu["app_id_from_env"] is False and cap_baidu["key_from_env"] is False
    finally:
        svc.db.close()
