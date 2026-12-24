"""SMTP 发信。"""
from __future__ import annotations

import smtplib
import ssl
from typing import Any

from .imap_client import MailError, describe_error, xoauth2_sasl


def connect(
    host: str,
    port: int,
    security: str,
    username: str,
    secret: str = "",
    *,
    auth_type: str = "password",
    oauth_token: str = "",
    timeout: int = 20,
) -> smtplib.SMTP:
    host = (host or "").strip()
    if not host:
        raise MailError("SMTP 服务器地址为空")
    security = (security or "ssl").lower()
    ctx = ssl.create_default_context()
    try:
        if security == "ssl":
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(host, int(port), timeout=timeout, context=ctx)
        else:
            smtp = smtplib.SMTP(host, int(port), timeout=timeout)
            smtp.ehlo()
            if security == "starttls":
                smtp.starttls(context=ctx)
                smtp.ehlo()
    except Exception as exc:  # noqa: BLE001
        raise MailError(describe_error(exc, "连接 SMTP 服务器")) from exc
    try:
        if auth_type == "oauth2":
            if not oauth_token:
                raise MailError("OAuth 访问令牌为空")
            auth_str = xoauth2_sasl(username, oauth_token)
            smtp.auth("XOAUTH2", lambda *args: auth_str)
        else:
            if not secret:
                raise MailError("邮箱授权码/密码为空")
            smtp.login(username, secret)
    except MailError:
        try:
            smtp.quit()
        except Exception:  # noqa: BLE001
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            smtp.quit()
        except Exception:  # noqa: BLE001
            pass
        raise MailError(describe_error(exc, "登录 SMTP")) from exc
    return smtp


def send_raw(
    host: str,
    port: int,
    security: str,
    username: str,
    secret: str,
    from_addr: str,
    recipients: list[str],
    raw_message: bytes,
    *,
    auth_type: str = "password",
    oauth_token: str = "",
) -> None:
    smtp = connect(host, port, security, username, secret, auth_type=auth_type, oauth_token=oauth_token)
    try:
        smtp.sendmail(from_addr, recipients, raw_message)
    except Exception as exc:  # noqa: BLE001
        raise MailError(describe_error(exc, "发送邮件")) from exc
    finally:
        try:
            smtp.quit()
        except Exception:  # noqa: BLE001
            pass


def test_connection(host: str, port: int, security: str, username: str, secret: str, auth_type: str = "password", oauth_token: str = "") -> dict[str, Any]:
    smtp = connect(host, port, security, username, secret, auth_type=auth_type, oauth_token=oauth_token)
    try:
        smtp.noop()
        return {"ok": True}
    finally:
        try:
            smtp.quit()
        except Exception:  # noqa: BLE001
            pass
