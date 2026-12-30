"""邮件阅读器 iframe 的 sandbox 必须允许下载。

回归：阿里发票平台邮件正文的「点击下载电子发票」是外链，响应 Content-Disposition: attachment。
阅读器 iframe 的 sandbox 若缺少 allow-downloads，Chromium 点击后虽打开新标签却静默丢弃下载
（无 download 事件），表现为「附件下载失败」。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIL_JS = ROOT / "xmail" / "static" / "js" / "mail.js"


def test_reader_email_iframes_allow_downloads():
    src = MAIL_JS.read_text(encoding="utf-8")
    frames = re.findall(r'<iframe\b[^>]*class="email-frame[^"]*"[^>]*>', src)
    assert len(frames) == 2, f"应有正文与译文两个 email-frame iframe，实际 {len(frames)}"
    assert any("translation-frame" in tag for tag in frames), "缺少译文 iframe"
    for tag in frames:
        m = re.search(r'sandbox="([^"]*)"', tag)
        assert m, f"email-frame 缺少 sandbox: {tag}"
        tokens = set(m.group(1).split())
        assert "allow-downloads" in tokens, f"email-frame sandbox 缺 allow-downloads: {tag}"
        assert {"allow-popups", "allow-popups-to-escape-sandbox"} <= tokens, tag
        assert not (tokens & {"allow-scripts", "allow-same-origin"}), f"不得放宽脚本/同源: {tag}"
