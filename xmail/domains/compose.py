"""业务域 Mixin：ComposeMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import base64
import email
import json
import re

from .. import smtp_client
from ..errors import ApiError
from ..imap_client import MailError
from ..limits import MAX_ATTACHMENTS, MAX_TOTAL_ATTACHMENTS
from ..oauth import GraphError, OAuthError, oauth_meta_for_account_provider
from ..parser import extract_attachments, sanitize_email_html, strip_html
from ..patch_compat import svc_global
from ..store import ingest_message, raw_abs
from ._shared import EMAIL_RE
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid
from typing import Any

from ..oauth import graph_send_mail as _DEFAULT_graph_send_mail


class ComposeMixin:
    def _parse_recipients(self, value: Any, label: str) -> list[tuple[str, str]]:
        if value is None:
            return []
        if isinstance(value, list):
            raw = ", ".join(str(v) for v in value)
        else:
            raw = str(value)
        if "\r" in raw or "\n" in raw:
            raise ApiError(f"{label} 地址中不能包含换行")
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for name, addr in getaddresses([raw]):
            addr = (addr or "").strip()
            if not addr:
                continue
            if not EMAIL_RE.match(addr) or any(ord(c) < 32 for c in addr):
                raise ApiError(f"{label} 中的邮箱地址无效：{addr[:80]}")
            low = addr.lower()
            if low in seen:
                continue
            seen.add(low)
            out.append((re.sub(r"[\r\n]", " ", name or "").strip()[:120], addr))
        return out

    def _send_outlook_graph(
        self, account: Any, account_id: int, to: list[tuple[str, str]], cc: list[tuple[str, str]], bcc: list[tuple[str, str]],
        subject: str, text: str, html_clean: str, attachments: list[dict[str, Any]], reply_mid: str, reply_refs: str,
    ) -> str:
        graph_send_mail = svc_global("graph_send_mail", _DEFAULT_graph_send_mail)
        def recipients_json(items: list[tuple[str, str]]) -> list[dict[str, Any]]:
            out = []
            for name, addr in items:
                email_address: dict[str, str] = {"address": addr}
                if name:
                    email_address["name"] = name
                out.append({"emailAddress": email_address})
            return out

        message: dict[str, Any] = {
            "subject": subject,
            "body": {"contentType": "HTML" if html_clean else "Text", "content": html_clean or text},
        }
        if to:
            message["toRecipients"] = recipients_json(to)
        if cc:
            message["ccRecipients"] = recipients_json(cc)
        if bcc:
            message["bccRecipients"] = recipients_json(bcc)
        headers = []
        if reply_mid:
            headers.append({"name": "In-Reply-To", "value": f"<{reply_mid}>"})
        if reply_refs:
            headers.append({"name": "References", "value": " ".join(f"<{r}>" for r in reply_refs.split())})
        if headers:
            message["internetMessageHeaders"] = headers
        if attachments:
            file_attachments = []
            for att in attachments:
                ctype = att["content_type"] or "application/octet-stream"
                if "/" not in ctype:
                    ctype = "application/octet-stream"
                file_attachments.append({
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": att["filename"],
                    "contentType": ctype,
                    "contentBytes": base64.b64encode(att["data"]).decode("ascii"),
                })
            message["attachments"] = file_attachments
        if len(json.dumps(message).encode("utf-8")) > 4_000_000:
            raise ApiError("Outlook 通过 Microsoft Graph 发信时，附件编码后的邮件整体不能超过约 4 MB", 413)
        token = self.oauth.get_graph_token(account)
        try:
            return graph_send_mail(token, message)
        except GraphError as exc:
            if exc.status != 401:
                raise
            self.oauth.invalidate(account_id)
            return graph_send_mail(self.oauth.get_graph_token(account, force=True), message)

    def _smtp_auth(self, account: Any) -> tuple[str, str]:
        if account["auth_type"] == "oauth2":
            return "", self.oauth.get_access_token(account)
        secret = self.crypto.decrypt(account["secret_enc"] or "")
        if not secret:
            raise MailError("邮箱凭据为空")
        return secret, ""

    def send_message(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApiError("请求内容格式错误")
        try:
            account_id = int(payload.get("account_id"))
        except (TypeError, ValueError):
            raise ApiError("请选择发件邮箱") from None
        account = self._account_row(account_id)
        if account["provider"] == "demo" or not account["imap_host"]:
            raise ApiError("演示账户不能发信，请先添加真实邮箱")
        to = self._parse_recipients(payload.get("to"), "收件人")
        cc = self._parse_recipients(payload.get("cc"), "抄送")
        bcc = self._parse_recipients(payload.get("bcc"), "密送")
        if not (to or cc or bcc):
            raise ApiError("请至少填写一个收件人")
        if len(to) + len(cc) + len(bcc) > 50:
            raise ApiError("收件人总数不能超过 50 个")
        subject = re.sub(r"[\r\n]+", " ", str(payload.get("subject") or "")).strip()[:500] or "（无主题）"
        text = str(payload.get("text") or "")[:300_000]
        html_raw = str(payload.get("html") or "")[:500_000]
        html_clean = ""
        if html_raw.strip():
            _, html_clean = sanitize_email_html(html_raw, {})
            if not html_clean.strip():
                html_clean = ""
        if not text.strip() and html_clean:
            text = strip_html(html_clean)
        if not (text.strip() or html_clean.strip()):
            if not payload.get("attachments"):
                raise ApiError("邮件内容不能为空")
            text = "（见附件）"

        upload_ids = payload.get("attachments") or []
        if not isinstance(upload_ids, list) or len(upload_ids) > MAX_ATTACHMENTS:
            raise ApiError(f"附件数量不能超过 {MAX_ATTACHMENTS} 个")
        attachments: list[dict[str, Any]] = []
        total_size = 0
        for uid in upload_ids:
            row = self.db.query_one("SELECT * FROM uploads WHERE id=?", (str(uid),))
            if row is None:
                raise ApiError("附件已失效，请重新上传")
            p = raw_abs(self.data_dir, row["path"])
            if not p.is_file():
                raise ApiError("附件文件已丢失，请重新上传")
            data = p.read_bytes()
            total_size += len(data)
            attachments.append({"id": row["id"], "path": row["path"], "filename": row["filename"], "content_type": row["content_type"], "data": data})
        forward_of = payload.get("forward_of_id")
        if forward_of not in (None, "", 0, "0"):
            try:
                forward_id = int(forward_of)
            except (TypeError, ValueError):
                raise ApiError("原邮件无效") from None
            orig = self.db.query_one("SELECT raw_path FROM messages WHERE id=?", (forward_id,))
            if orig is None:
                raise ApiError("原邮件不存在", 404)
            orig_path = raw_abs(self.data_dir, orig["raw_path"] or "")
            if not orig_path.is_file():
                raise ApiError("原始邮件文件已丢失，无法附带原附件", 404)
            for a in extract_attachments(orig_path.read_bytes()):
                if a.get("inline"):
                    continue
                data = a["data"]
                total_size += len(data)
                attachments.append({
                    "id": None, "path": "", "filename": a["filename"], "content_type": a["content_type"], "data": data,
                })
            if len(attachments) > MAX_ATTACHMENTS:
                raise ApiError(f"附件数量不能超过 {MAX_ATTACHMENTS} 个")
        if total_size > MAX_TOTAL_ATTACHMENTS:
            raise ApiError("附件总大小不能超过 25 MB", 413)

        reply_mid = ""
        reply_refs = ""
        reply_to_id = payload.get("reply_to_id")
        if reply_to_id not in (None, "", 0, "0"):
            try:
                orig = self.db.query_one("SELECT message_id, refs FROM messages WHERE id=?", (int(reply_to_id),))
            except (TypeError, ValueError):
                orig = None
            if orig and orig["message_id"]:
                reply_mid = orig["message_id"]
                refs = (orig["refs"] or "").split()
                if reply_mid not in refs:
                    refs.append(reply_mid)
                reply_refs = " ".join(refs[:30])

        domain = account["email"].split("@")[-1] or "x-mail.local"
        msg = EmailMessage(policy=email.policy.SMTP)
        msg["From"] = formataddr((account["display_name"] or "", account["email"]))
        if to:
            msg["To"] = ", ".join(formataddr((n, a)) for n, a in to)
        if cc:
            msg["Cc"] = ", ".join(formataddr((n, a)) for n, a in cc)
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=domain)
        if reply_mid:
            msg["In-Reply-To"] = f"<{reply_mid}>"
        if reply_refs:
            msg["References"] = " ".join(f"<{r}>" for r in reply_refs.split())
        msg.set_content(text)
        if html_clean:
            msg.add_alternative(html_clean, subtype="html")
        for att in attachments:
            ctype = att["content_type"] or "application/octet-stream"
            if "/" not in ctype:
                ctype = "application/octet-stream"
            maintype, subtype = ctype.split("/", 1)
            try:
                msg.add_attachment(att["data"], maintype=maintype, subtype=subtype, filename=att["filename"])
            except Exception as exc:  # noqa: BLE001
                raise ApiError(f"附件「{att['filename']}」无法添加：{exc}") from exc
        raw = msg.as_bytes(policy=email.policy.SMTP)
        recipients = [a for _, a in to] + [a for _, a in cc] + [a for _, a in bcc]
        if account["auth_type"] == "oauth2" and oauth_meta_for_account_provider(account["provider"]).get("send_via_graph", False):
            # Outlook OAuth 账户走 Microsoft Graph 发信：不依赖 SMTP 端口，并可避免已发送副本 message-id 不一致
            try:
                graph_mid = self._send_outlook_graph(
                    account, account_id, to, cc, bcc, subject, text, html_clean, attachments, reply_mid, reply_refs,
                )
            except (OAuthError, MailError, ValueError) as exc:
                raise ApiError(str(exc), 502) from exc
            if graph_mid:
                msg.replace_header("Message-ID", graph_mid)
                raw = msg.as_bytes(policy=email.policy.SMTP)
        else:
            username = account["username"] or account["email"]
            secret, token = self._smtp_auth(account)
            try:
                try:
                    smtp_client.send_raw(
                        account["smtp_host"], int(account["smtp_port"]), account["smtp_security"],
                        username, secret, account["email"], recipients, raw,
                        auth_type=account["auth_type"], oauth_token=token,
                    )
                except MailError as exc:
                    if account["auth_type"] == "oauth2" and ("登录" in str(exc) or "auth" in str(exc).lower()):
                        self.oauth.invalidate(account_id)
                        secret, token = self._smtp_auth(account)
                        smtp_client.send_raw(
                            account["smtp_host"], int(account["smtp_port"]), account["smtp_security"],
                            username, secret, account["email"], recipients, raw,
                            auth_type=account["auth_type"], oauth_token=token,
                        )
                    else:
                        raise
            except (MailError, OAuthError, ValueError) as exc:
                raise ApiError(str(exc), 502) from exc

        # 本地保存一份已发送副本；后续同步已发送文件夹时按 Message-ID 去重合并
        folder = account["sent_folder"] or "Sent"
        sent_id = ingest_message(
            self.db, self.data_dir, account_id, folder, raw,
            uid=None, flags=None, seen_override=1, category_override="sent",
        )
        for att in attachments:
            if att.get("id"):
                self.delete_upload(att["id"])
        self._contacts_cache = None
        return {"ok": True, "id": sent_id, "message_id": msg["Message-ID"]}
