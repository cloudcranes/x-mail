"""IMAP 连接、文件夹发现、拉取与操作。"""
from __future__ import annotations

import imaplib
import re
import select
import socket
import ssl
import threading
import time
from typing import Any

from .imap_utf7 import decode_mutf7, encode_mutf7

imaplib._MAXLINE = 10_000_000  # 部分邮件头/响应行较长


class MailError(Exception):
    """面向用户的可读错误。"""


def xoauth2_sasl(user: str, access_token: str) -> str:
    """XOAUTH2 初始响应原文（imaplib/smtplib 的 authenticate/auth 会自行做 base64）。"""
    return f"user={user}\x01auth=Bearer {access_token}\x01\x01"


def _sasl_once(value: str):
    """IMAP SASL 应答：首次返回初始响应；服务端再发挑战（通常是报错详情）时回 None 中止。"""
    state = {"sent": False}

    def respond(_challenge: Any = None) -> str | None:
        if state["sent"]:
            return None
        state["sent"] = True
        return value

    return respond


def quote_mailbox(name: str) -> str:
    if (name or "").upper() == "INBOX":
        return "INBOX"
    encoded = encode_mutf7(name)
    if re.fullmatch(r"[A-Za-z0-9._\-\[\]/]+", encoded):
        return encoded
    return '"' + encoded.replace("\\", "\\\\").replace('"', '\\"') + '"'


def describe_error(exc: BaseException, stage: str = "") -> str:
    text = str(exc) or exc.__class__.__name__
    low = text.lower()
    prefix = f"{stage}：" if stage else ""
    if isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in low:
        return prefix + "连接超时，请检查网络或服务器地址"
    if isinstance(exc, socket.gaierror) or "getaddrinfo" in low or "name or service not known" in low:
        return prefix + "无法解析服务器地址，请检查主机名"
    if isinstance(exc, ssl.SSLError) or "ssl" in low or "certificate" in low:
        return prefix + "SSL/TLS 握手失败，请检查端口与加密方式"
    if "authenticationfailed" in low or "auth" in low and ("fail" in low or "invalid" in low) or "login failed" in low:
        return prefix + "登录失败：请检查邮箱地址与授权码/密码（多数邮箱需使用授权码）"
    if "unsafe login" in low or "login is not allowed" in low or "please log in via your web browser" in low:
        return prefix + "服务商拒绝登录：请先在邮箱网页端开启 IMAP/SMTP 服务"
    if "application-specific" in low or "app password" in low:
        return prefix + "该邮箱需要使用应用专用密码/授权码，而不是登录密码"
    if isinstance(exc, ConnectionRefusedError) or "refused" in low:
        return prefix + "连接被拒绝，请检查主机与端口"
    if isinstance(exc, imaplib.IMAP4.error):
        return prefix + f"IMAP 错误：{text[:180]}"
    if isinstance(exc, OSError):
        return prefix + f"网络错误：{text[:180]}"
    return prefix + text[:200]


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    return ctx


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
) -> imaplib.IMAP4:
    host = (host or "").strip()
    if not host:
        raise MailError("IMAP 服务器地址为空")
    security = (security or "ssl").lower()
    try:
        if security == "ssl":
            imap: imaplib.IMAP4 = imaplib.IMAP4_SSL(host, int(port), ssl_context=_ssl_context(), timeout=timeout)
        elif security == "starttls":
            imap = imaplib.IMAP4(host, int(port), timeout=timeout)
            imap.starttls(ssl_context=_ssl_context())
        else:
            imap = imaplib.IMAP4(host, int(port), timeout=timeout)
    except MailError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MailError(describe_error(exc, "连接 IMAP 服务器")) from exc
    try:
        if auth_type == "oauth2":
            if not oauth_token:
                raise MailError("OAuth 访问令牌为空")
            imap.authenticate("XOAUTH2", _sasl_once(xoauth2_sasl(username, oauth_token)))
        else:
            if not secret:
                raise MailError("邮箱授权码/密码为空")
            try:
                imap.login(username, secret)
            except UnicodeEncodeError:
                imap.authenticate("PLAIN", _sasl_once(f"\x00{username}\x00{secret}"))
    except MailError:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
        raise MailError(describe_error(exc, "登录 IMAP")) from exc
    # 网易系邮箱要求登录后发送 ID 命令，否则 SELECT 报 Unsafe Login；其他服务商忽略失败
    try:
        imap.xatom("ID", '("name" "x-mail" "version" "1.0" "vendor" "x-mail")')
    except Exception:  # noqa: BLE001
        pass
    return imap


def _parse_list_line(line: bytes) -> dict[str, Any] | None:
    text = line.decode("utf-8", "replace").strip()
    m = re.match(r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)*"|NIL)\s+(?P<name>.+)$', text, re.I)
    if not m:
        return None
    flags = [f.lower() for f in m.group("flags").split() if f]
    delim_raw = m.group("delim")
    delimiter = "" if delim_raw.upper() == "NIL" else delim_raw[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    name_raw = m.group("name").strip()
    if name_raw.startswith('"') and name_raw.endswith('"') and len(name_raw) >= 2:
        name_raw = name_raw[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    elif name_raw.startswith("{") and name_raw.endswith("}"):
        return None
    name = decode_mutf7(name_raw)
    special = ""
    for f in flags:
        if f in ("\\sent", "\\trash", "\\drafts", "\\junk", "\\archive", "\\all", "\\flagged", "\\important"):
            special = f
            break
    return {"name": name, "flags": flags, "special_use": special, "delimiter": delimiter}


def list_folders(imap: imaplib.IMAP4) -> list[dict[str, Any]]:
    typ, data = imap.list('""', '"*"')
    if typ != "OK":
        return []
    folders: list[dict[str, Any]] = []
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple) and len(item) >= 2:
            header = item[0] if isinstance(item[0], bytes) else str(item[0]).encode("utf-8", "replace")
            literal = item[1] if isinstance(item[1], bytes) else str(item[1]).encode("utf-8", "replace")
            header_text = header.decode("utf-8", "replace").strip()
            m = re.match(r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)*"|NIL)\s+\{', header_text, re.I)
            if not m:
                continue
            flags = [f.lower() for f in m.group("flags").split() if f]
            delim_raw = m.group("delim")
            delimiter = "" if delim_raw.upper() == "NIL" else delim_raw[1:-1]
            name = decode_mutf7(literal.decode("utf-8", "replace"))
            special = ""
            for f in flags:
                if f in ("\\sent", "\\trash", "\\drafts", "\\junk", "\\archive", "\\all", "\\flagged", "\\important"):
                    special = f
                    break
            folders.append({"name": name, "flags": flags, "special_use": special, "delimiter": delimiter})
            continue
        if isinstance(item, bytes):
            parsed = _parse_list_line(item)
            if parsed:
                folders.append(parsed)
    return folders


_SENT_NAMES = {
    "sent", "sent messages", "sent items", "sent mail", "sent items", "[gmail]/sent mail",
    "已发送", "发件箱", "已发送邮件", "sent-mail",
}
_TRASH_NAMES = {
    "trash", "deleted messages", "deleted items", "deleted", "[gmail]/trash",
    "已删除", "垃圾箱", "废纸篓", "已删除邮件",
}


def pick_special_folders(folders: list[dict[str, Any]]) -> dict[str, str | None]:
    sent = None
    trash = None
    for f in folders:
        if sent is None and f.get("special_use") == "\\sent":
            sent = f["name"]
        if trash is None and f.get("special_use") == "\\trash":
            trash = f["name"]
    if sent is None:
        for f in folders:
            if f["name"].lower() in _SENT_NAMES:
                sent = f["name"]
                break
    if trash is None:
        for f in folders:
            if f["name"].lower() in _TRASH_NAMES:
                trash = f["name"]
                break
    delim = ""
    for f in folders:
        if f.get("delimiter"):
            delim = f["delimiter"]
            break
    return {"sent": sent, "trash": trash, "delimiter": delim}


def select_folder(imap: imaplib.IMAP4, name: str, readonly: bool = False) -> int:
    typ, data = imap.select(quote_mailbox(name), readonly=readonly)
    if typ != "OK":
        detail = (data[0] if data else b"").decode("utf-8", "replace") if data else ""
        raise MailError(f"无法打开文件夹「{name}」：{detail[:120]}")
    uidvalidity = 0
    try:
        typ, vdata = imap.response("UIDVALIDITY")
        if typ == "UIDVALIDITY" and vdata and vdata[0]:
            raw = vdata[0]
            if isinstance(raw, bytes):
                raw = raw.decode("ascii", "replace")
            uidvalidity = int(str(raw).strip())
    except Exception:  # noqa: BLE001
        uidvalidity = 0
    return uidvalidity


def idle_wait(imap: imaplib.IMAP4, stop: threading.Event | None = None, max_wait: int = 1680, poll: float = 0.5) -> bool:
    """在已选中的邮箱上进入 IMAP IDLE，等待新邮件推送；返回是否收到 EXISTS/RECENT。

    直接读原始 socket（不经过 imaplib 的缓冲读取器），停止时向服务器发送 DONE，连接由调用方注销。
    """
    sock = imap.socket()
    tag = imap._new_tag()
    imap.send(tag + b" IDLE\r\n")
    deadline = time.monotonic() + max_wait
    buf = b""
    started = False
    try:
        while time.monotonic() < deadline:
            if stop is not None and stop.is_set():
                return False
            pending = getattr(sock, "pending", None)
            if not (pending and pending()):
                try:
                    readable, _, _ = select.select([sock], [], [], poll)
                except (OSError, ValueError) as exc:
                    raise MailError(f"IMAP IDLE 连接异常：{exc}") from exc
                if not readable:
                    continue
            try:
                chunk = sock.recv(4096)
            except (BlockingIOError, socket.timeout):
                continue
            except OSError as exc:
                raise MailError(f"IMAP IDLE 连接异常：{exc}") from exc
            if not chunk:
                raise MailError("IMAP IDLE 连接已断开")
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                upper = line.upper()
                if line.startswith(b"+"):
                    started = True
                    continue
                if b" BYE" in upper:
                    raise MailError("IMAP IDLE 连接已被服务器关闭")
                if line.startswith(tag):
                    detail = line[len(tag):].decode("utf-8", "replace").strip()
                    raise MailError(f"IMAP IDLE 被拒绝：{detail[:120]}")
                if started and (b" EXISTS" in upper or b" RECENT" in upper):
                    return True
        return False
    finally:
        try:
            imap.send(b"DONE\r\n")
        except Exception:  # noqa: BLE001
            pass


def _parse_uids(data: Any) -> list[int]:
    out: list[int] = []
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple):
            item = item[0]
        text = item.decode("utf-8", "replace") if isinstance(item, bytes) else str(item)
        for token in text.split():
            if token.isdigit():
                out.append(int(token))
    return sorted(set(out))


def search_all_uids(imap: imaplib.IMAP4) -> list[int]:
    typ, data = imap.uid("SEARCH", None, "ALL")
    if typ != "OK":
        return []
    return _parse_uids(data)


def search_uids_since(imap: imaplib.IMAP4, last_uid: int) -> list[int]:
    typ, data = imap.uid("SEARCH", None, "UID", f"{last_uid + 1}:*")
    if typ != "OK":
        return []
    return [u for u in _parse_uids(data) if u > last_uid]


def _parse_fetch_header(header: bytes) -> tuple[int | None, set[str]]:
    text = header.decode("utf-8", "replace")
    uid_m = re.search(r"\bUID\s+(\d+)", text)
    uid = int(uid_m.group(1)) if uid_m else None
    flags: set[str] = set()
    fm = re.search(r"\bFLAGS\s+\(([^)]*)\)", text)
    if fm:
        flags = {f.lower() for f in fm.group(1).split() if f}
    return uid, flags


def fetch_messages(imap: imaplib.IMAP4, uids: list[int], chunk: int = 8) -> list[dict[str, Any]]:
    """拉取完整原始邮件（BODY.PEEK[] 不改变已读状态）与 FLAGS。"""
    results: list[dict[str, Any]] = []
    for i in range(0, len(uids), chunk):
        batch = uids[i:i + chunk]
        uid_set = ",".join(str(u) for u in batch)
        typ, data = imap.uid("FETCH", uid_set, "(UID FLAGS BODY.PEEK[])")
        if typ != "OK":
            raise MailError(f"拉取邮件失败：{uid_set}")
        for item in data or []:
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            header = item[0] if isinstance(item[0], bytes) else str(item[0]).encode("utf-8", "replace")
            raw = item[1] if isinstance(item[1], bytes) else b""
            uid, flags = _parse_fetch_header(header)
            if uid is None or not raw:
                continue
            results.append({"uid": uid, "flags": flags, "raw": raw})
    return results


def fetch_flags(imap: imaplib.IMAP4, uids: list[int], chunk: int = 100) -> dict[int, set[str]]:
    out: dict[int, set[str]] = {}
    for i in range(0, len(uids), chunk):
        batch = uids[i:i + chunk]
        uid_set = ",".join(str(u) for u in batch)
        typ, data = imap.uid("FETCH", uid_set, "(UID FLAGS)")
        if typ != "OK":
            continue
        for item in data or []:
            if item is None:
                continue
            if isinstance(item, tuple):
                item = item[0]
            header = item if isinstance(item, bytes) else str(item).encode("utf-8", "replace")
            uid, flags = _parse_fetch_header(header)
            if uid is not None:
                out[uid] = flags
    return out


def store_flag_selected(imap: imaplib.IMAP4, uid: int, flag: str, add: bool) -> None:
    op = "+FLAGS.SILENT" if add else "-FLAGS.SILENT"
    typ, data = imap.uid("STORE", str(uid), op, f"({flag})")
    if typ != "OK":
        detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else ""
        raise MailError(f"更新邮件标记失败：{detail[:120]}")


def store_flag_many(imap: imaplib.IMAP4, uids: list[int], flag: str, add: bool) -> None:
    op = "+FLAGS.SILENT" if add else "-FLAGS.SILENT"
    clean = [str(int(u)) for u in uids]
    for i in range(0, len(clean), 100):
        uid_set = ",".join(clean[i:i + 100])
        typ, data = imap.uid("STORE", uid_set, op, f"({flag})")
        if typ != "OK":
            detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else ""
            raise MailError(f"更新邮件标记失败：{detail[:120]}")


def set_flag(imap: imaplib.IMAP4, folder: str, uid: int, flag: str, add: bool) -> None:
    select_folder(imap, folder)
    store_flag_selected(imap, uid, flag, add)


def move_to_trash_selected(imap: imaplib.IMAP4, uid: int, trash_folder: str) -> None:
    typ, data = imap.uid("MOVE", str(uid), quote_mailbox(trash_folder))
    if typ == "OK":
        return
    # 回退：COPY 到垃圾箱后标记删除
    typ, data = imap.uid("COPY", str(uid), quote_mailbox(trash_folder))
    if typ != "OK":
        detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else ""
        raise MailError(f"移动到垃圾箱失败：{detail[:120]}")
    typ, data = imap.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Deleted)")
    if typ != "OK":
        raise MailError("已复制到垃圾箱，但标记原邮件删除失败")
    try:
        imap.uid("EXPUNGE", str(uid))
    except Exception:  # noqa: BLE001
        try:
            imap.expunge()
        except Exception:  # noqa: BLE001
            pass


def move_to_trash(imap: imaplib.IMAP4, folder: str, uid: int, trash_folder: str) -> None:
    select_folder(imap, folder)
    move_to_trash_selected(imap, uid, trash_folder)


def test_connection(host: str, port: int, security: str, username: str, secret: str, auth_type: str = "password", oauth_token: str = "") -> dict[str, Any]:
    imap = connect(host, port, security, username, secret, auth_type=auth_type, oauth_token=oauth_token)
    try:
        folders = list_folders(imap)
        special = pick_special_folders(folders)
        select_folder(imap, "INBOX", readonly=True)
        return {"folders": len(folders), "sent_folder": special["sent"], "trash_folder": special["trash"]}
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
