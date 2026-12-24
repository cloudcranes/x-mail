"""测试夹具与辅助函数。"""
from __future__ import annotations

import time
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path

from xmail.config import Config
from xmail.service import MailService


def make_config(tmp_path: Path, **overrides) -> Config:
    data_dir = Path(overrides.pop("data_dir", tmp_path / "data"))
    cfg = Config(data_dir=data_dir)
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def make_raw(
    subject: str = "测试邮件",
    body: str = "这是正文。",
    *,
    sender_name: str = "发件人",
    sender_email: str = "sender@example.com",
    to: str = "user@example.com",
    cc: str = "",
    html: str | None = None,
    date_ts: int | None = None,
    message_id: str | None = None,
    in_reply_to: str = "",
    references: str = "",
    attachments: list[tuple[str, str, bytes]] | None = None,
    inline_images: list[tuple[str, str, bytes]] | None = None,
    headers: dict[str, str] | None = None,
) -> bytes:
    msg = EmailMessage(policy=SMTP)
    msg["From"] = formataddr((sender_name, sender_email))
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg["Date"] = formatdate(date_ts if date_ts is not None else int(time.time()), localtime=False)
    msg["Message-ID"] = message_id or make_msgid(domain="example.com")
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    for k, v in (headers or {}).items():
        msg[k] = v
    msg.set_content(body)
    if html is not None:
        msg.add_alternative(html, subtype="html")
        if inline_images:
            html_part = msg.get_payload()[1]
            for cid, ctype, data in inline_images:
                maintype, subtype = ctype.split("/", 1)
                html_part.add_related(data, maintype=maintype, subtype=subtype, cid=f"<{cid}>")
    for filename, ctype, data in attachments or []:
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg.as_bytes(policy=SMTP)


def add_account(service: MailService, **overrides) -> dict:
    data = {
        "provider": "custom",
        "email": "user@example.com",
        "display_name": "测试账户",
        "secret": "app-secret",
        "username": "user@example.com",
        "imap_host": "127.0.0.1",
        "imap_port": 993,
        "imap_security": "ssl",
        "smtp_host": "127.0.0.1",
        "smtp_port": 465,
        "smtp_security": "ssl",
    }
    data.update(overrides)
    return service.create_account(data)
