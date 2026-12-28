"""核心模块测试：加密、文件夹编码、分类、清洗、解析、落库。"""
from __future__ import annotations

import base64
import imaplib
import json
import os
import pathlib
import re
import stat
import time

import pytest

from helpers import add_account, make_raw
from xmail import classifier, crypto, imap_utf7, parser, store
from xmail.config import Config


def test_xoauth2_sasl_encoded_once_by_imaplib():
    from xmail.imap_client import _sasl_once, xoauth2_sasl

    raw = xoauth2_sasl("user@gmail.com", "tok-123")
    assert raw == "user=user@gmail.com\x01auth=Bearer tok-123\x01\x01"
    auth = imaplib._Authenticator(_sasl_once(raw))
    sent = auth.process(b"")
    assert base64.b64decode(sent).decode("utf-8") == raw
    # 服务端再次发挑战（通常是错误详情）时以 * 中止
    assert auth.process(base64.b64encode(b'{"status":"400"}')) == b"*"


# ---------------- crypto ----------------
def test_crypto_roundtrip_and_tamper(tmp_path):
    c = crypto.Crypto(tmp_path)
    token = c.encrypt("授权码-123")
    assert token.startswith("v1:")
    assert "授权码" not in token
    assert c.decrypt(token) == "授权码-123"
    assert c.encrypt("") == "" and c.decrypt("") == ""

    # 同一明文两次加密结果不同（随机 nonce）
    assert c.encrypt("same") != c.encrypt("same")

    # 主密钥文件持久化，重开后仍可解密
    assert (tmp_path / "master.key").is_file()
    c2 = crypto.Crypto(tmp_path)
    assert c2.decrypt(token) == "授权码-123"

    # 错误密钥 / 篡改密文
    key = base64.urlsafe_b64encode(b"k" * 32).decode("ascii")
    c3 = crypto.Crypto(tmp_path, master_key=key)
    with pytest.raises(ValueError):
        c3.decrypt(token)
    with pytest.raises(ValueError):
        c3.decrypt("v1:not-valid-base64!!!")
    with pytest.raises(ValueError):
        c3.decrypt("plain-text")


def test_crypto_master_key_validation(tmp_path):
    with pytest.raises(ValueError):
        crypto.Crypto(tmp_path / "a", master_key="short")
    with pytest.raises(ValueError):
        crypto.Crypto(tmp_path / "b", master_key="not base64 ***")
    key = base64.urlsafe_b64encode(b"z" * 32).decode("ascii")
    c = crypto.Crypto(tmp_path / "c", master_key=key)
    assert c.decrypt(c.encrypt("hello")) == "hello"


# ---------------- imap utf-7 ----------------
def test_mutf7_roundtrip():
    assert imap_utf7.encode_mutf7("已发送") == "&XfJT0ZAB-"
    assert imap_utf7.decode_mutf7("&XfJT0ZAB-") == "已发送"
    assert imap_utf7.encode_mutf7("INBOX") == "INBOX"
    assert imap_utf7.encode_mutf7("A&B") == "A&-B"
    assert imap_utf7.decode_mutf7("A&-B") == "A&B"
    for name in ("垃圾箱", "Sent Messages", "[Gmail]/已发邮件", "草稿箱 & 归档", "Mixed 中文/abc"):
        assert imap_utf7.decode_mutf7(imap_utf7.encode_mutf7(name)) == name
    # 非法序列原样保留，不抛异常
    assert imap_utf7.decode_mutf7("&a-") == "&a-"
    assert imap_utf7.decode_mutf7("no-end&") == "no-end&"


# ---------------- classifier ----------------
def test_classifier_and_code_extraction():
    assert classifier.extract_code("验证码", "您的验证码是 482913，5 分钟内有效") == "482913"
    assert classifier.extract_code("登录提醒", "Your verification code: A7B9C2") == "A7B9C2"
    assert classifier.extract_code("普通邮件", "会议纪要 2024") == ""

    cat, code = classifier.classify("【GitHub】验证码", "Your one-time code is 731502. Do not share.", headers={})
    assert cat == "code" and code == "731502"

    assert classifier.classify("电子发票已开具", "您本月的话费发票已开具，请查收。")[0] == "bill"
    assert classifier.classify("系统维护通知", "今晚 23:00 进行系统升级维护。")[0] == "notice"
    assert classifier.classify("张三 评论了你的文章", "张三 评论了你的文章：写得好")[0] == "social"
    assert classifier.classify("限时优惠 立即领取", "全场折扣，优惠券已到账", headers={"list-unsubscribe": "<mailto:u@x>"})[0] == "promo"
    assert classifier.classify("周末读书会", "本周六下午三点，老地方见。")[0] == "important"
    # 推广文案但属于交易类，不判为 promo
    assert classifier.classify("您的订单已发货", "订单 123 已发出，限时优惠券下次可用")[0] == "bill"
    # 社交 + 推广 → 不判 social
    assert classifier.classify("评论了你", "好友评论了你，限时优惠券领取")[0] == "promo"


def test_classifier_promo_requires_marketing_signals():
    # 群发头、退订文案、泛化的“活动”不再单独判为推广
    assert classifier.classify(
        "系统维护通知", "今晚维护，退订请访问 unsubscribe。",
        headers={"list-unsubscribe": "<mailto:u@x>"},
    )[0] == "notice"
    assert classifier.classify(
        "安全提醒", "请查看近期安全活动，管理账号活动记录。",
        sender_email="no-reply@accounts.google.com",
        headers={"list-unsubscribe": "<mailto:u@x>"},
    )[0] == "notice"
    assert classifier.classify(
        "您与“GitHub”共享了一些 Google 账号数据", "查看账号数据共享情况。",
        sender_email="noreply-accounts@google.com",
        headers={"list-unsubscribe": "<mailto:u@x>", "list-id": "<x@google.com>"},
    )[0] == "notice"
    assert classifier.classify(
        "[cloudcranes/x-drive] Run failed: docker - main", "workflow failed",
        sender_email="notifications@github.com",
        headers={"list-id": "<x-drive.cloudcranes.github.com>", "precedence": "list"},
    )[0] != "promo"

    # 明确营销文案仍然判为推广
    assert classifier.classify("双十一大促，仅剩3天！", "立即抢购")[0] == "promo"
    assert classifier.classify("$1 OFF Every Domain", "Limited time")[0] == "promo"
    assert classifier.classify(
        "Up to 50% OFF | Black Friday Starts Now", "Renew now",
    )[0] == "promo"
    assert classifier.classify("购买套餐，即享免费 Emby 会员", "优惠来袭")[0] == "promo"
    # 避免中文子串误命中（马上新 / 无限时），弱主题词无群发信号不判推广
    assert classifier.classify(
        "服务更新", "马上新版本发布，请及时更新。",
        headers={"list-unsubscribe": "<mailto:u@x>"},
    )[0] == "notice"
    assert classifier.classify(
        "套餐说明", "无限时间使用",
        headers={"list-unsubscribe": "<mailto:u@x>"},
    )[0] != "promo"
    assert classifier.classify(
        "线上新闻", "以上新增内容",
        headers={"list-unsubscribe": "<mailto:u@x>"},
    )[0] != "promo"
    assert classifier.classify("Weekend gift guide", "Ideas for birthday")[0] == "important"

    # 群发营销发件人（产品通讯/欢迎邮件）识别为推广；纯 noreply 服务地址不误判
    assert classifier.classify(
        "Meet the new desktop app", "A faster way to work. Unsubscribe anytime.",
        sender_email="no-reply@email.claude.com",
        headers={"list-unsubscribe": "<https://example.com/unsub>"},
    )[0] == "promo"
    assert classifier.classify(
        "存储空间提示", "查看详情",
        sender_email="googleone-updates-noreply@google.com",
        headers={"list-unsubscribe": "<https://example.com/unsub>"},
    )[0] != "promo"


# ---------------- sanitizer / render ----------------
def test_sanitizer_blocks_dangerous_content():
    evil = (
        '<script>alert("x")</script>'
        '<img src="https://track.example.com/p.gif" onerror="alert(1)">'
        '<a href="javascript:alert(1)">bad</a>'
        '<a href="https://example.com/a?b=1&c=2" onclick="evil()">good</a>'
        '<iframe src="https://evil.example"></iframe>'
        '<svg onload="alert(1)"><script>alert(2)</script></svg>'
        '<form action="https://evil.example"><input name="pw"></form>'
        '<div style="background:url(https://evil.example/x.png);color:red" onmouseover="x()">text</div>'
        '<p>safe tail</p>'
    )
    blocked, allowed = parser.sanitize_email_html(evil)
    for out in (blocked, allowed):
        low = out.lower()
        assert "<script" not in low and "alert(" not in low
        assert "onerror" not in low and "onclick" not in low and "onmouseover" not in low
        assert "javascript:" not in low
        assert "<iframe" not in low and "<svg" not in low and "<form" not in low and "<input" not in low
        assert "safe tail" in out
    assert 'href="https://example.com/a?b=1&amp;c=2"' in blocked
    assert 'target="_blank"' in blocked and 'rel="noopener noreferrer nofollow"' in blocked
    assert "color:red" in blocked and "url(" not in blocked


def test_sanitizer_self_closing_skip_tags_do_not_stick():
    html = '<script src="x.js" /><p>visible after script</p><iframe src="y"/><p>after iframe</p>'
    blocked, _ = parser.sanitize_email_html(html)
    assert "visible after script" in blocked
    assert "after iframe" in blocked
    assert "<script" not in blocked and "<iframe" not in blocked


def test_sanitizer_styles_and_remote_images():
    html = (
        "<style>@import url(https://evil.example/a.css); body{background:url(javascript:alert(1));color:#123}</style>"
        '<img src="https://cdn.example.com/a.png" alt="pic" referrerpolicy="unsafe-url">'
        '<img src="https://cdn.example.com/b.png" alt="track" referrerpolicy="origin">'
        '<img src="data:image/svg+xml;base64,PHN2Zz4=">'
        '<img src="data:image/png;base64,AAAA">'
    )
    blocked, allowed = parser.sanitize_email_html(html)
    assert "@import" not in blocked and "url(" not in blocked
    assert "color:#123" in blocked
    assert 'data-xmail-src="https://cdn.example.com/a.png"' in blocked
    assert "data-xmail-blocked" in blocked
    assert 'src="data:image/gif;base64,' in blocked
    assert "https://cdn.example.com/a.png" not in blocked.split("data-xmail-src=")[0]
    assert 'src="https://cdn.example.com/a.png"' in allowed
    assert "data-xmail-src" not in allowed
    # 发件人提供的 referrerpolicy 一律覆盖为 no-referrer
    assert "unsafe-url" not in blocked and "unsafe-url" not in allowed
    assert 'referrerpolicy="origin"' not in blocked and 'referrerpolicy="origin"' not in allowed
    assert blocked.count('referrerpolicy="no-referrer"') == 3
    assert allowed.count('referrerpolicy="no-referrer"') == 3
    # svg data URI 被拒绝，png data URI 保留
    assert "svg+xml" not in allowed
    assert 'src="data:image/png;base64,AAAA"' in allowed


def test_sanitizer_cid_inline_image():
    inline = {"logo1": "data:image/png;base64,QUJD"}
    blocked, allowed = parser.sanitize_email_html('<p><img src="cid:logo1"></p><img src="cid:missing">', inline)
    assert 'src="data:image/png;base64,QUJD"' in blocked
    assert 'src="data:image/png;base64,QUJD"' in allowed
    assert "cid:missing" not in allowed and allowed.count("<img") == 1


def test_render_email_document_csp():
    doc = parser.render_email_document("<p>hi</p>", allow_remote=False)
    assert 'http-equiv="Content-Security-Policy"' in doc
    assert "default-src 'none'" in doc
    assert "img-src data:;" in doc
    assert "<p>hi</p>" in doc
    doc2 = parser.render_email_document("<p>hi</p>", allow_remote=True)
    assert "img-src data: https: http:;" in doc2
    assert "<script" not in doc
    legacy = parser.render_email_document(
        '<img src="https://cdn.example.com/x.png" referrerpolicy="unsafe-url">', allow_remote=True
    )
    assert "unsafe-url" not in legacy and 'referrerpolicy="no-referrer"' in legacy


def test_email_document_keeps_table_columns_from_collapsing():
    # GitHub 通知等邮件用 width:24px + padding 的表格头；全局 anywhere/break-word
    # 会把单元格最小内容宽度压成一个字符，导致 Status 竖排、图标被缩成一点。
    table = (
        '<table width="100%" style="border-collapse:collapse;width:100% !important">'
        '<thead><tr>'
        '<th scope="col" style="width:24px;box-sizing:border-box;padding:16px 0 16px 16px;">Status</th>'
        '<th scope="col" style="width:100%;box-sizing:border-box;padding:16px;">Job</th>'
        '<th scope="col" style="white-space:nowrap;box-sizing:border-box;padding:16px 16px 16px 0;">Annotations</th>'
        '</tr></thead>'
        '<tbody><tr><td style="padding:16px 0 16px 16px">'
        '<img alt="test" width="24" height="24" src="https://example.com/status.png">'
        '</td><td style="padding:16px">docker / test</td><td style="white-space:nowrap">2</td></tr></tbody></table>'
    )
    _, allowed = parser.sanitize_email_html(table)
    doc = parser.render_email_document(allowed, allow_remote=True)
    assert "overflow-wrap:anywhere" not in doc
    assert "word-break:break-word" not in doc
    assert "th,td{word-break:normal;overflow-wrap:break-word}" in doc
    assert "width:24px" in doc and "white-space:nowrap" in doc
    assert 'padding:16px 0 16px 16px' in doc
    assert 'width="24"' in doc and 'height="24"' in doc


def test_dark_email_document_only_for_unstyled_bodies():
    plain = parser.render_email_document(parser.text_to_html("hello https://example.com/?color=red"), theme="dark")
    assert 'data-xmail-theme="dark"' in plain and "color-scheme:dark" in plain
    bare = parser.render_email_document('<p style="font-weight:bold">hi</p>', theme="dark")
    assert 'data-xmail-theme="dark"' in bare
    link = parser.render_email_document('<a href="https://example.com/?color=red">x</a>', theme="dark")
    assert 'data-xmail-theme="dark"' in link
    # 自带颜色/背景的 HTML 邮件保持原设计，避免深底深字或浅字浅底
    styled = [
        "<style>body{background:#fff}</style><p>hi</p>",
        '<p style="color:#333">hi</p>',
        '<div style="background-color:#f4f1e9">hi</div>',
        '<table bgcolor="#ffffff"><tr><td>hi</td></tr></table>',
        '<font color="#000000">hi</font>',
    ]
    for frag in styled:
        doc = parser.render_email_document(frag, theme="dark")
        assert "data-xmail-theme" not in doc and "color-scheme:dark" not in doc
        assert 'data-xmail-colored="1"' in doc
        assert "background:#ffffff" in doc
    assert "data-xmail-theme" not in parser.render_email_document("<p>hi</p>", theme="light")
    assert "data-xmail-colored" not in parser.render_email_document("<p>hi</p>", theme="light")
    assert 'data-xmail-colored="1"' in parser.render_email_document(
        '<p style="color:#333">hi</p>', theme="light")
    assert 'data-xmail-colored="1"' in parser.render_email_document(
        '<p style="color:#333">hi</p>', theme="dark")


def test_theme_ids_align_across_theme_init_core_and_css():
    """首屏 theme-init、主题注册表与 CSS 变体块必须维护同一份主题列表。"""
    static = pathlib.Path(__file__).resolve().parents[1] / "xmail" / "static"
    boot = (static / "theme-init.js").read_text(encoding="utf-8")
    core = (static / "js" / "core.js").read_text(encoding="utf-8")
    css = (static / "styles.css").read_text(encoding="utf-8")
    cat_part = boot.split("var categories =", 1)[1].split(";", 1)[0]
    color_part = boot.split("var colors =", 1)[1].split(";", 1)[0]
    boot_cats = dict(re.findall(r"(\w+): '(light|dark)'", cat_part))
    boot_colors = dict(re.findall(r"(\w+): '(#[0-9a-fA-F]{6})'", color_part))
    list_part = core.split("const THEME_LIST = [", 1)[1].split("];", 1)[0]
    core_ids = re.findall(r"id: '([a-z]+)'", list_part)
    assert core_ids and len(set(core_ids)) == len(core_ids)
    assert set(boot_cats) == set(core_ids) - {"auto"}
    assert set(boot_colors) == set(core_ids) - {"auto"}
    for vid in core_ids:
        if vid in ("auto", "light"):  # light 继承 :root，不单独建变体块
            continue
        if vid == "dark":
            assert 'html[data-theme="dark"]' in css
            continue
        assert f'html[data-theme-variant="{vid}"]' in css


def test_illustration_palette_uses_theme_tokens():
    """空状态 / 阅读器插画走 --art-* 变量，每套主题都要给出完整配色，不再写死颜色。"""
    static = pathlib.Path(__file__).resolve().parents[1] / "xmail" / "static"
    css = (static / "styles.css").read_text(encoding="utf-8")
    mail = (static / "js" / "mail.js").read_text(encoding="utf-8")
    tokens = (
        "--art-bg", "--art-bg-2", "--art-leaf", "--art-leaf-2",
        "--art-envelope", "--art-envelope-soft", "--art-paper", "--art-paper-line",
        "--art-line", "--art-accent", "--art-on-accent", "--art-flap",
    )

    def block(selector: str) -> str:
        start = css.index(selector + " {")
        return css[start:css.index("}", start)]

    blocks = {
        "light": block(":root"),
        "sepia": block('html[data-theme-variant="sepia"]'),
        "mist": block('html[data-theme-variant="mist"]'),
        "dark": block('html[data-theme="dark"]'),
        "midnight": block('html[data-theme-variant="midnight"]'),
    }
    palettes = {}
    for name, text in blocks.items():
        for token in tokens:
            assert re.search(re.escape(token) + r"\s*:", text), f"{name} 缺少 {token}"
        palettes[name] = {
            token: re.search(re.escape(token) + r"\s*:\s*(#[0-9a-fA-F]{6})", text).group(1)
            for token in tokens
        }

    art = mail.split("/* ---------- 插画 ---------- */", 1)[1].split("/* ---------- 会话偏好 ---------- */", 1)[0]
    used = set(re.findall(r"var\((--art-[a-z0-9-]+)\)", art))
    assert used, "插画应当使用 --art-* 变量"
    assert used <= set(tokens), f"插画引用了未定义的变量：{sorted(used - set(tokens))}"
    for value in re.findall(r'(?:fill|stroke)="([^"]+)"', art):
        assert value == "none" or re.fullmatch(r"var\(--art-[a-z0-9-]+\)", value), f"插画颜色应走主题变量：{value}"

    def luminance(hex_color: str) -> float:
        def channel(pair: str) -> float:
            v = int(pair, 16) / 255
            return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

        return (
            0.2126 * channel(hex_color[1:3])
            + 0.7152 * channel(hex_color[3:5])
            + 0.0722 * channel(hex_color[5:7])
        )

    # 深色主题的插画底色必须真的变暗，不能照抄浅色值
    for name in ("light", "sepia", "mist"):
        assert luminance(palettes[name]["--art-bg"]) > 0.5, f"{name} 的 --art-bg 不是浅色"
    for name in ("dark", "midnight"):
        assert luminance(palettes[name]["--art-bg"]) < 0.2, f"{name} 的 --art-bg 不是深色"
        assert palettes[name]["--art-bg"] != palettes["light"]["--art-bg"]

    # 不再对深色主题插画统一压暗（改由配色本身适配）
    assert not re.search(
        r'html\[data-theme="dark"\][^{}]*\.(?:empty-art|reader-empty-art)[^{}]*\{[^{}]*filter\s*:',
        css,
    )


def test_strip_html_and_text_to_html():
    text = parser.strip_html("<style>x{}</style><p>Hello <b>world</b></p><script>bad()</script><p>line2</p>")
    assert "Hello world" in text and "line2" in text
    assert "bad()" not in text and "x{}" not in text
    html = parser.text_to_html("see https://example.com/a?b=1&c=2.\n<script>x</script>")
    assert "&lt;script&gt;" in html
    assert 'href="https://example.com/a?b=1&amp;c=2"' in html
    assert "<br>" in html


# ---------------- parse_raw_message ----------------
def test_parse_html_with_inline_image_and_attachment():
    raw = make_raw(
        "季度报告",
        "纯文本正文",
        sender_name="周岚",
        sender_email="zhoulan@example.com",
        to="林间 <linjian@example.com>",
        cc="抄送人 <cc@example.com>",
        html='<p>你好 <img src="cid:logo1"> <img src="https://cdn.example.com/x.png"></p><script>alert(1)</script>',
        date_ts=1700000000,
        message_id="<report-1@example.com>",
        in_reply_to="<orig-1@example.com>",
        references="<root@example.com> <orig-1@example.com>",
        inline_images=[("logo1", "image/png", b"\x89PNG\r\n\x1a\nDATA")],
        attachments=[("季度报告.pdf", "application/pdf", b"%PDF-1.4 hello")],
    )
    p = parser.parse_raw_message(raw)
    assert p["subject"] == "季度报告"
    assert p["sender_name"] == "周岚" and p["sender_email"] == "zhoulan@example.com"
    assert p["recipients_to"] == [{"name": "林间", "email": "linjian@example.com"}]
    assert p["recipients_cc"] == [{"name": "抄送人", "email": "cc@example.com"}]
    assert p["message_id"] == "report-1@example.com"
    assert p["in_reply_to"] == "orig-1@example.com"
    assert p["refs"] == "root@example.com orig-1@example.com"
    assert p["date_ts"] == 1700000000
    assert p["body_text"] == "纯文本正文"
    assert "data:image/png;base64," in p["body_html"]
    assert 'data-xmail-src="https://cdn.example.com/x.png"' in p["body_html"]
    assert "alert(1)" not in p["body_html"]
    assert "data:image/png;base64," in p["body_html_images"]
    assert 'src="https://cdn.example.com/x.png"' in p["body_html_images"]
    assert p["has_attachments"] is True
    atts = p["attachments"]
    assert len(atts) == 2
    inline = [a for a in atts if a["inline"]]
    real = [a for a in atts if not a["inline"]]
    assert len(inline) == 1 and inline[0]["content_id"] == "logo1"
    assert real[0]["filename"] == "季度报告.pdf" and real[0]["content_type"] == "application/pdf" and real[0]["size"] == len(b"%PDF-1.4 hello")
    found = parser.extract_attachment(raw, real[0]["idx"])
    assert found == ("季度报告.pdf", "application/pdf", b"%PDF-1.4 hello")
    assert parser.extract_attachment(raw, 99) is None


def test_parse_plain_text_only_and_inline_only():
    raw = make_raw("纯文本", "访问 https://example.com 查看详情\n第二行")
    p = parser.parse_raw_message(raw)
    assert p["has_attachments"] is False
    assert p["attachments"] == []
    assert 'href="https://example.com"' in p["body_html"]
    assert p["snippet"].startswith("访问 https://example.com")
    assert p["category"] == "important"
    assert p["sender_name"] == "发件人" and p["sender_email"] == "sender@example.com"

    raw2 = make_raw("内嵌图", "hi", html='<p><img src="cid:c1"></p>', inline_images=[("c1", "image/gif", b"GIF89a")])
    p2 = parser.parse_raw_message(raw2)
    assert p2["has_attachments"] is False
    assert p2["attachments"][0]["inline"] is True
    assert "data:image/gif;base64," in p2["body_html"]


def test_parse_code_and_promo_detection():
    raw = make_raw("【示例】安全验证", "您的验证码为 650321，请勿泄露。")
    p = parser.parse_raw_message(raw)
    assert p["category"] == "code" and p["code_value"] == "650321"

    promo_raw = make_raw(
        "秋季上新 限时优惠",
        "全场折扣，领取优惠券",
        headers={"List-Unsubscribe": "<mailto:unsub@example.com>", "Precedence": "bulk"},
    )
    assert parser.parse_raw_message(promo_raw)["category"] == "promo"

    alert_raw = make_raw(
        "安全提醒",
        "请查看近期安全活动，管理活动记录。",
        sender_email="no-reply@accounts.google.com",
        headers={"List-Unsubscribe": "<mailto:unsub@example.com>"},
    )
    assert parser.parse_raw_message(alert_raw)["category"] == "notice"

    ci_raw = make_raw(
        "[cloudcranes/x-drive] Run failed: docker - main",
        "workflow failed",
        sender_email="notifications@github.com",
        headers={"List-ID": "<x-drive.cloudcranes.github.com>", "Precedence": "list"},
    )
    assert parser.parse_raw_message(ci_raw)["category"] != "promo"


def test_parse_gbk_encoded_body():
    subject = base64.b64encode("中文主题".encode("gbk")).decode("ascii")
    raw = (
        "From: a@example.com\r\nTo: b@example.com\r\n"
        f"Subject: =?gbk?B?{subject}?=\r\n"
        "MIME-Version: 1.0\r\nContent-Type: text/plain; charset=gbk\r\n"
        "Content-Transfer-Encoding: 8bit\r\n\r\n"
    ).encode("ascii") + "中文正文内容".encode("gbk")
    p = parser.parse_raw_message(raw)
    assert "中文" in p["subject"]
    assert "中文正文内容" in p["body_text"]


def test_parse_raw_8bit_headers_replace_surrogates():
    raw = (
        b"From: \xff\xfe <sender@example.com>\r\n"
        b"To: \xff <to@example.com>\r\n"
        b"Subject: \xfe\xff raw\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: multipart/mixed; boundary=\"bb\"\r\n\r\n"
        b"--bb\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nhello\r\n"
        b"--bb\r\nContent-Disposition: attachment; filename=\"\xff\xfe.txt\"\r\n"
        b"Content-Type: text/plain\r\nContent-Transfer-Encoding: base64\r\n\r\naGk=\r\n"
        b"--bb--\r\n"
    )
    p = parser.parse_raw_message(raw)
    values = [
        p["subject"], p["sender_name"], p["sender_email"], p["snippet"],
        p["body_text"], p["body_html"], p["message_id"], p["date_raw"],
        *(a["filename"] for a in p["attachments"]),
        *(f[k] for f in (p["recipients_to"] + p["recipients_cc"]) for k in ("name", "email")),
    ]
    for v in values:
        v.encode("utf-8")
    assert "�" in p["sender_name"] and "raw" in p["subject"]
    assert p["attachments"][0]["filename"].endswith(".txt")


# ---------------- store ----------------
def test_store_ingest_dedupe_flags_and_raw_files(service):
    svc = service
    acc = add_account(svc)
    raw1 = make_raw("第一封", "正文一", date_ts=1700000100)
    mid1 = store.ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", raw1, uid=1, uidvalidity=100, flags={"\\Seen", "\\Flagged"})
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (mid1,))
    assert row["seen"] == 1 and row["flagged"] == 1
    assert row["folder"] == "INBOX" and row["uid"] == 1 and row["uidvalidity"] == 100
    raw_path = svc.data_dir / row["raw_path"]
    assert raw_path.is_file()

    # 相同 UID 再次落库：更新而非重复
    raw1b = make_raw("第一封（更新）", "正文一改", date_ts=1700000100)
    mid1b = store.ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", raw1b, uid=1, uidvalidity=100, flags={"\\Seen"})
    assert mid1b == mid1
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (mid1,))
    assert row["subject"] == "第一封（更新）" and row["flagged"] == 0
    assert svc.db.scalar("SELECT COUNT(*) FROM messages") == 1
    # 旧原始文件被清理
    emls = list((svc.data_dir / "mail" / str(acc["id"])).glob("*.eml"))
    assert len(emls) == 1 and emls[0].name == raw_path.name

    # 本地已发送副本被远端同 Message-ID 邮件合并
    sent_raw = make_raw("已发送邮件", "内容", sender_email="user@example.com", message_id="<sent-1@example.com>", date_ts=1700000200)
    local_id = store.ingest_message(
        svc.db, svc.data_dir, acc["id"], "Sent", sent_raw, uid=None, flags=None, seen_override=1, category_override="sent",
    )
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (local_id,))
    assert row["uid"] is None and row["seen"] == 1 and row["category"] == "sent"
    remote_id = store.ingest_message(
        svc.db, svc.data_dir, acc["id"], "Sent", sent_raw, uid=9, uidvalidity=100, flags={"\\Seen"},
        category_override="sent",
    )
    assert remote_id == local_id
    row = svc.db.query_one("SELECT * FROM messages WHERE id=?", (local_id,))
    assert row["uid"] == 9 and row["category"] == "sent" and row["seen"] == 1
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='Sent'") == 1
    # 本地副本文件被清理，只剩远端那份
    emls = list((svc.data_dir / "mail" / str(acc["id"])).glob("*.eml"))
    assert len(emls) == 2

    # 删除文件夹邮件同时清理原始文件
    store.delete_folder_messages(svc.db, svc.data_dir, acc["id"], "Sent")
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE folder='Sent'") == 0
    emls = list((svc.data_dir / "mail" / str(acc["id"])).glob("*.eml"))
    assert len(emls) == 1


def test_store_no_message_id_dedupe_ignored(service):
    svc = service
    acc = add_account(svc)
    raw = make_raw("无 ID", "正文")
    raw = raw.replace(b"Message-ID:", b"X-Removed-Message-ID:")
    a = store.ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", raw, uid=None)
    b = store.ingest_message(svc.db, svc.data_dir, acc["id"], "INBOX", raw, uid=None)
    assert a != b
    assert svc.db.scalar("SELECT COUNT(*) FROM messages") == 2


def test_normalize_subject_and_thread_key():
    assert parser.normalize_subject("  Re: Fwd: 季度  报告 ") == "季度 报告"
    assert parser.normalize_subject("回复[2]：Hello") == "hello"
    assert parser.normalize_subject("转发: RE: Hi") == "hi"
    assert parser.normalize_subject("Re:") == ""
    k1 = parser.thread_key_for(1, "Re: 项目进度", "<a@b>", 100, "a@x.com")
    k2 = parser.thread_key_for(1, "项目进度", "<c@d>", 200, "b@y.com")
    assert k1 == k2 and len(k1) == 24
    assert parser.thread_key_for(2, "项目进度", "<c@d>", 200, "b@y.com") != k1
    assert parser.thread_key_for(1, "", "<m1@x>", 1, "a@x.com") != parser.thread_key_for(1, "（无主题）", "<m2@x>", 1, "a@x.com")
    assert parser.thread_key_for(1, "", "<m1@x>", 1, "a@x.com") == parser.thread_key_for(1, "", "<m1@x>", 2, "a@x.com")


def test_db_migrates_old_messages_table(tmp_path):
    import sqlite3

    import xmail.db as dbmod
    from xmail.db import Database

    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        "CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL, "
        "sent_folder TEXT, trash_folder TEXT, imap_delimiter TEXT);"
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL, "
        "folder TEXT NOT NULL DEFAULT 'INBOX', uid INTEGER, uidvalidity INTEGER, "
        "message_id TEXT NOT NULL DEFAULT '', in_reply_to TEXT NOT NULL DEFAULT '', refs TEXT NOT NULL DEFAULT '', "
        "subject TEXT NOT NULL DEFAULT '', sender_name TEXT NOT NULL DEFAULT '', sender_email TEXT NOT NULL DEFAULT '', "
        "recipients_to TEXT NOT NULL DEFAULT '[]', recipients_cc TEXT NOT NULL DEFAULT '[]', "
        "date_ts INTEGER NOT NULL DEFAULT 0, date_raw TEXT NOT NULL DEFAULT '', snippet TEXT NOT NULL DEFAULT '', "
        "body_text TEXT NOT NULL DEFAULT '', body_html TEXT NOT NULL DEFAULT '', body_html_images TEXT NOT NULL DEFAULT '', "
        "has_attachments INTEGER NOT NULL DEFAULT 0, attachments_json TEXT NOT NULL DEFAULT '[]', "
        "code_value TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT 'important', "
        "seen INTEGER NOT NULL DEFAULT 0, flagged INTEGER NOT NULL DEFAULT 0, size INTEGER NOT NULL DEFAULT 0, "
        "raw_path TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);"
        "INSERT INTO accounts(id, email, sent_folder, trash_folder, imap_delimiter) VALUES(1,'u@x.com','Sent','Trash','/');"
    )
    conn.execute(
        "INSERT INTO messages(account_id, folder, subject, message_id, date_ts, sender_email, created_at, updated_at) "
        "VALUES(1,'INBOX','Re: Hello','<a@b>',100,'a@x.com',1,1)"
    )
    conn.execute(
        "INSERT INTO messages(account_id, folder, category, created_at, updated_at) VALUES(1,'Sent','sent',1,1)"
    )
    conn.execute(
        "INSERT INTO messages(account_id, folder, created_at, updated_at) VALUES(1,'Trash',1,1)"
    )
    conn.execute(
        "INSERT INTO messages(account_id, folder, created_at, updated_at) VALUES(1,'自定义',1,1)"
    )
    conn.commit()
    conn.close()

    db = Database(path)
    row = db.query_one("SELECT thread_key FROM messages WHERE folder='INBOX'")
    assert row["thread_key"] == parser.thread_key_for(1, "Re: Hello", "<a@b>", 100, "a@x.com")
    roles = {r["folder"]: r["folder_role"] for r in db.query("SELECT folder, folder_role FROM messages")}
    assert roles == {"INBOX": "inbox", "Sent": "sent", "Trash": "trash", "自定义": "custom"}
    folders = {(r["name"], r["role"]) for r in db.query("SELECT name, role FROM account_folders")}
    assert {("INBOX", "inbox"), ("Sent", "sent"), ("Trash", "trash")} <= folders
    assert db.scalar("SELECT COUNT(*) FROM rules") == 0
    idx = {r["name"] for r in db.query("PRAGMA index_list(messages)")}
    assert {
        "idx_messages_folder_thread", "idx_messages_acct_folder_thread", "idx_messages_folder_seen",
        "idx_messages_role_date", "idx_messages_role_seen", "idx_messages_role_cat", "idx_messages_acct_role",
        "idx_messages_role_id", "idx_messages_date_id", "idx_messages_role_thread_date",
        "idx_messages_acct_thread", "idx_messages_role_flagged_date", "idx_messages_role_attach_date",
    } <= idx
    assert db.scalar("SELECT COUNT(*) FROM message_refs WHERE account_id=1 AND kind=0 AND ref='<a@b>' AND msg_id=1") == 1
    assert "last_reconcile_at" in {r["name"] for r in db.query("PRAGMA table_info(folders)")}
    assert db.scalar("PRAGMA user_version") == dbmod.SCHEMA_VERSION
    versions = [r["version"] for r in db.query("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]
    db.close()
    db2 = Database(path)
    assert db2.query_one("SELECT thread_key FROM messages WHERE folder='INBOX'")["thread_key"] == row["thread_key"]
    assert db2.scalar("SELECT COUNT(*) FROM account_folders") == 3
    assert db2.scalar("PRAGMA user_version") == dbmod.SCHEMA_VERSION
    db2.close()


def test_v8_backfills_refs_and_runtime_uses_them(tmp_path):
    import sqlite3

    from xmail.db import Database

    path = tmp_path / "refs.db"
    db = Database(path)
    db.execute("INSERT INTO accounts(email, created_at) VALUES('u@example.com', 1)")
    root_key = parser.thread_key_for(1, "Root", "<root@example>", 100, "a@example.com")
    db.execute(
        "INSERT INTO messages(account_id, folder, thread_key, message_id, subject, date_ts, created_at, updated_at) "
        "VALUES(1, 'INBOX', ?, 'Root@Example', 'Root', 100, 1, 1)",
        (root_key,),
    )
    db.execute(
        "INSERT INTO messages(account_id, folder, thread_key, message_id, refs, in_reply_to, subject, date_ts, "
        "created_at, updated_at) VALUES(1, 'INBOX', 'other', 'Child@Example', "
        "'root@example root@example', 'root@example missing@example', 'Re: Root', 101, 1, 1)"
    )
    db.execute(
        "INSERT INTO messages(account_id, folder, message_id, subject, date_ts, created_at, updated_at) "
        "VALUES(1, 'INBOX', '', 'No id', 102, 1, 1)"
    )
    db.close()

    # 模拟 v7 库重新升级，验证 v8 回填（含去重与缺失 Message-ID）。
    conn = sqlite3.connect(str(path))
    conn.execute("DELETE FROM schema_migrations WHERE version=8")
    conn.execute("DROP TABLE message_refs")
    conn.execute("PRAGMA user_version=7")
    conn.commit()
    conn.close()

    db = Database(path)
    rows = db.query("SELECT msg_id, kind, ref FROM message_refs ORDER BY msg_id, kind, ref")
    assert [(int(r["msg_id"]), int(r["kind"]), r["ref"]) for r in rows] == [
        (1, 0, "root@example"),
        (2, 0, "child@example"),
        (2, 1, "missing@example"),
        (2, 1, "root@example"),
    ]

    child_id = store.ingest_message(
        db, tmp_path / "data", 1, "INBOX",
        make_raw("Re: Root", "body", message_id="<child2@example>", references="<root@example>", date_ts=103),
    )
    assert db.query_one("SELECT thread_key FROM messages WHERE id=?", (child_id,))["thread_key"] == root_key
    assert db.scalar(
        "SELECT COUNT(*) FROM message_refs WHERE msg_id=? AND kind=1 AND ref='root@example'", (child_id,)
    ) == 1

    # 删除消息时引用随外键级联清理。
    db.execute("DELETE FROM messages WHERE id=1")
    assert db.scalar("SELECT COUNT(*) FROM message_refs WHERE msg_id=1") == 0
    assert db.scalar("SELECT COUNT(*) FROM message_refs WHERE msg_id=? AND ref='root@example'", (child_id,)) == 1
    db.close()


def test_v10_upgrades_existing_translation_cache(tmp_path):
    import sqlite3

    from xmail.db import Database

    path = tmp_path / "app.db"
    db = Database(path)
    db.close()
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE message_translations")
    conn.execute(
        "CREATE TABLE message_translations ("
        "message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE, "
        "provider TEXT NOT NULL DEFAULT 'baidu', target_lang TEXT NOT NULL, "
        "source_hash TEXT NOT NULL DEFAULT '', subject TEXT NOT NULL DEFAULT '', "
        "body_text TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, "
        "PRIMARY KEY(message_id, provider, target_lang))"
    )
    conn.execute(
        "INSERT INTO message_translations(message_id, provider, target_lang, source_hash, subject, body_text, "
        "created_at, updated_at) VALUES(1, 'baidu', 'zh', 'old', '旧主题', '旧正文', 1, 2)"
    )
    conn.execute("DELETE FROM schema_migrations WHERE version=10")
    conn.commit()
    conn.close()

    db = Database(path)
    columns = {r["name"] for r in db.query("PRAGMA table_info(message_translations)")}
    assert {"body_html", "truncated"} <= columns
    row = db.query_one("SELECT * FROM message_translations WHERE message_id=1")
    assert row["subject"] == "旧主题" and row["body_text"] == "旧正文"
    assert row["body_html"] == "" and row["truncated"] == 0
    assert db.scalar("SELECT COUNT(*) FROM schema_migrations WHERE version>=9") == 5
    db.close()


def test_v11_upgrades_missing_translation_usage_table(tmp_path):
    import sqlite3

    import xmail.db as dbmod
    from xmail.db import Database

    path = tmp_path / "app.db"
    db = Database(path)
    db.close()
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE translation_usage")
    conn.execute("DELETE FROM schema_migrations WHERE version>=11")
    conn.commit()
    conn.close()

    db = Database(path)
    columns = {r["name"] for r in db.query("PRAGMA table_info(translation_usage)")}
    assert {"provider", "day", "chars", "requests", "updated_at"} <= columns
    assert db.scalar("SELECT COUNT(*) FROM schema_migrations WHERE version>=9") == 5
    assert db.scalar("PRAGMA user_version") == dbmod.SCHEMA_VERSION
    db.close()


def test_v12_moves_translation_usage_to_provider_key(tmp_path):
    import sqlite3

    from xmail.db import Database

    path = tmp_path / "app.db"
    db = Database(path)
    db.close()
    conn = sqlite3.connect(str(path))
    conn.execute("DROP TABLE translation_usage")
    conn.execute(
        "CREATE TABLE translation_usage ("
        "day TEXT PRIMARY KEY, chars INTEGER NOT NULL DEFAULT 0, "
        "requests INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL)"
    )
    conn.execute("INSERT INTO translation_usage(day, chars, requests, updated_at) VALUES('2026-12-26', 123, 4, 99)")
    conn.execute("DELETE FROM schema_migrations WHERE version>=12")
    conn.commit()
    conn.close()

    db = Database(path)
    columns = {r["name"] for r in db.query("PRAGMA table_info(translation_usage)")}
    assert {"provider", "day", "chars", "requests", "updated_at"} <= columns
    row = db.query_one("SELECT * FROM translation_usage WHERE provider='baidu' AND day='2026-12-26'")
    assert (int(row["chars"]), int(row["requests"]), int(row["updated_at"])) == (123, 4, 99)
    db.execute(
        "INSERT INTO translation_usage(provider, day, chars, requests, updated_at) VALUES('custom','2026-12-26',7,1,100)"
    )
    assert db.scalar("SELECT COUNT(*) FROM translation_usage WHERE day='2026-12-26'") == 2
    db.close()


def test_migration_framework_snapshots_interrupt_and_rollback(tmp_path, monkeypatch):
    import sqlite3

    import xmail.db as dbmod
    from xmail.db import Database

    path = tmp_path / "app.db"
    db = Database(path)
    assert [r["version"] for r in db.query("SELECT version FROM schema_migrations ORDER BY version")] == [
        1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13
    ]
    for table in ("settings", "message_meta", "labels", "message_labels", "views", "sender_blocks",
                  "thread_mutes", "jobs", "unsubscribe_log", "message_translations", "translation_usage"):
        assert db.scalar("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?", (table,)) == 1
    db.close()

    # 旧镜像把 user_version 写回 3：schema_migrations 仍是唯一依据，不重复迁移
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA user_version=3")
    conn.commit()
    conn.close()
    db = Database(path)
    assert db.scalar("PRAGMA user_version") == dbmod.SCHEMA_VERSION
    assert db.scalar("SELECT COUNT(*) FROM schema_migrations") == 13
    db.close()

    # 较新版本数据库拒绝启动
    conn = sqlite3.connect(str(path))
    conn.execute("INSERT INTO schema_migrations(version, name, applied_at) VALUES(99,'future',1)")
    conn.commit()
    conn.close()
    try:
        Database(path)
        assert False, "expected future schema rejection"
    except RuntimeError as exc:
        assert "99" in str(exc)

    # 迁移中途失败回滚，已成功的保留；修复后重启可继续
    conn = sqlite3.connect(str(path))
    conn.execute("DELETE FROM schema_migrations WHERE version>=5")
    conn.execute("DROP TABLE labels")
    conn.execute("DROP TABLE jobs")
    conn.commit()
    conn.close()
    original = list(dbmod.MIGRATIONS)

    def broken_v5(conn_):
        conn_.execute("CREATE TABLE labels (id INTEGER PRIMARY KEY)")
        raise RuntimeError("boom")

    monkeypatch.setattr(dbmod, "MIGRATIONS", [
        (v, name, broken_v5 if v == 5 else fn) for v, name, fn in original
    ])
    try:
        Database(path)
        assert False, "expected interrupted migration"
    except RuntimeError as exc:
        assert "boom" in str(exc)
    check = sqlite3.connect(str(path))
    check.row_factory = sqlite3.Row
    applied = [r["version"] for r in check.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert applied == [1, 2, 3, 4]
    assert check.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='labels'").fetchone()[0] == 0
    check.close()
    monkeypatch.setattr(dbmod, "MIGRATIONS", original)
    db = Database(path)
    assert [r["version"] for r in db.query("SELECT version FROM schema_migrations ORDER BY version")] == [
        1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13
    ]
    assert db.scalar("SELECT COUNT(*) FROM sqlite_master WHERE name='labels'") == 1
    db.close()

    backups = sorted((path.parent / "backups").glob("pre-migration-v*.db"))
    assert 1 <= len(backups) <= dbmod.SNAPSHOT_KEEP
    assert dbmod.SNAPSHOT_KEEP == 3
    # 快照为 DELETE 日志模式的单文件，且权限仅属主可用
    assert backups[-1].read_bytes()[18:20] == b"\x01\x01"
    if os.name == "posix":
        assert stat.S_IMODE(backups[-1].stat().st_mode) == 0o600
        assert stat.S_IMODE((path.parent / "backups").stat().st_mode) == 0o700


def test_provider_presets_include_139_mail():
    from xmail.providers import detect_provider, provider_public

    assert detect_provider("13800138000@139.com") == "139"
    assert detect_provider("13800138000@10086.cn") == "139"
    assert detect_provider("user@example.com") == "custom"
    p = provider_public("139")
    assert p["key"] == "139" and p["label"] == "139 邮箱"
    assert p["domains"] == ["139.com", "10086.cn"]
    assert p["imap_host"].startswith("imap.") and p["imap_host"].endswith("139.com")
    assert p["imap_port"] == 993 and p["imap_security"] == "ssl"
    assert p["smtp_host"] == "smtp.139.com"
    assert p["smtp_port"] == 465 and p["smtp_security"] == "ssl"
    assert "password" in p["auth_modes"]


def test_imap_ssl_context_supports_139_static_rsa_cipher():
    from xmail.imap_client import _ssl_context

    names = {c["name"] for c in _ssl_context().get_ciphers()}
    assert "AES256-GCM-SHA384" in names


def test_delete_message_rows_keeps_shared_raw_file(service):
    svc = service
    acc = add_account(svc)
    m1 = store.ingest_message(
        svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("共享一", "x", date_ts=1700000001), uid=1, uidvalidity=100,
    )
    m2 = store.ingest_message(
        svc.db, svc.data_dir, acc["id"], "INBOX", make_raw("共享二", "y", date_ts=1700000002), uid=2, uidvalidity=100,
    )
    p1 = svc.db.query_one("SELECT raw_path FROM messages WHERE id=?", (m1,))["raw_path"]
    # 两行共用同一份 .eml（移动认领/去重合并后的形态）
    svc.db.execute("UPDATE messages SET raw_path=? WHERE id=?", (p1, m2))
    path = svc.data_dir / p1
    assert path.is_file()

    row1 = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m1,))
    store.delete_message_rows(svc.db, svc.data_dir, [row1])
    assert path.is_file()  # 另一行仍引用，不删文件
    assert svc.db.scalar("SELECT COUNT(*) FROM messages WHERE id=?", (m2,)) == 1

    row2 = svc.db.query_one("SELECT * FROM messages WHERE id=?", (m2,))
    store.delete_message_rows(svc.db, svc.data_dir, [row2])
    assert not path.exists()
