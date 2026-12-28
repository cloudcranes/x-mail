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
    # 139 邮箱 IMAP 依赖 TLS 1.2 静态 RSA 套件（如 AES256-GCM-SHA384）；
    # Python 3.12 默认上下文未包含该套件，改用 OpenSSL 默认列表（安全级别仍为 2）。
    ctx.set_ciphers("DEFAULT")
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
        detail = ""
        if data:
            raw = data[0]
            detail = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        raise MailError(f"读取文件夹列表失败：{detail[:120]}" if detail else "读取文件夹列表失败")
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
    if not any((f.get("name") or "").upper() == "INBOX" for f in folders):
        raise MailError("读取文件夹列表失败：未返回收件箱")
    return folders


def folder_listed(imap: imaplib.IMAP4, name: str) -> bool | None:
    """定向 LIST 单个邮箱名，确认服务器上是否仍存在；无法确认时返回 None（调用方应保守处理）。"""
    try:
        typ, data = imap.list('""', quote_mailbox(name))
    except Exception:  # noqa: BLE001
        return None
    if typ != "OK":
        return None
    for item in data or []:
        if item is None:
            continue
        if isinstance(item, tuple) and len(item) >= 2:
            header = item[0] if isinstance(item[0], bytes) else str(item[0]).encode("utf-8", "replace")
            literal = item[1] if isinstance(item[1], bytes) else str(item[1]).encode("utf-8", "replace")
            header_text = header.decode("utf-8", "replace").strip()
            if not re.match(r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)*"|NIL)\s+\{', header_text, re.I):
                continue
            if normalize_folder_name(decode_mutf7(literal.decode("utf-8", "replace"))) == name:
                return True
            continue
        if isinstance(item, bytes):
            parsed = _parse_list_line(item)
            if parsed and normalize_folder_name(str(parsed.get("name") or "")) == name:
                return True
    return False


_SENT_NAMES = {
    "sent", "sent messages", "sent items", "sent mail", "sent-mail", "[gmail]/sent mail",
    "已发送", "发件箱", "已发送邮件", "[gmail]/已发邮件",
}
_TRASH_NAMES = {
    "trash", "deleted messages", "deleted items", "deleted", "[gmail]/trash",
    "已删除", "废纸篓", "已删除邮件", "[gmail]/已删除邮件",
}
_JUNK_NAMES = {
    "junk", "junk e-mail", "junk email", "junk mail", "spam", "bulk mail", "[gmail]/spam",
    "垃圾邮件", "垃圾箱", "[gmail]/垃圾邮件",
}
_DRAFTS_NAMES = {"drafts", "draft", "草稿", "草稿箱", "[gmail]/drafts", "[gmail]/草稿"}
_ARCHIVE_NAMES = {"archive", "archives", "archived", "归档", "存档"}
_SKIP_NAMES = {
    "outbox", "notes", "journal", "conversation history", "sync issues", "同步问题",
    "病毒文件夹", "virus", "rss", "rss feeds", "其他文件夹",
}
_SKIP_PREFIXES = ("同步问题/", "sync issues/", "[gmail]/")  # [gmail]/ 下的系统目录都带 special-use 标记
SPECIAL_ROLES = {
    "\\sent": "sent", "\\trash": "trash", "\\drafts": "drafts", "\\junk": "junk",
    "\\archive": "archive", "\\all": "all", "\\flagged": "flagged", "\\important": "important",
}
# 不拉取内容、仅作移动目标或忽略的系统目录
UNSYNCED_ROLES = {"drafts", "all", "flagged", "important"}


def normalize_folder_name(name: str) -> str:
    name = (name or "").strip()
    return "INBOX" if name.lower() == "inbox" else name


def _role_from_name(name: str) -> str:
    low = name.strip().lower()
    if low == "inbox":
        return "inbox"
    if low in _SENT_NAMES:
        return "sent"
    if low in _TRASH_NAMES:
        return "trash"
    if low in _JUNK_NAMES:
        return "junk"
    if low in _DRAFTS_NAMES:
        return "drafts"
    if low in _ARCHIVE_NAMES:
        return "archive"
    return "custom"


def classify_folders(folders: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 IMAP LIST 结果归类为可见/可同步的文件夹及用途（跳过 \\Noselect 与系统目录）。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    used_roles: set[str] = set()
    for f in folders:
        raw_name = str(f.get("name") or "")
        name = normalize_folder_name(raw_name)
        if not name:
            continue
        flags = {str(fl).lower() for fl in (f.get("flags") or [])}
        if "\\noselect" in flags or "\\nonexistent" in flags:
            continue
        low = raw_name.strip().lower()
        special = SPECIAL_ROLES.get(str(f.get("special_use") or "").lower())
        if special is None:
            if low in _SKIP_NAMES or any(low.startswith(p) for p in _SKIP_PREFIXES):
                continue
            role = _role_from_name(raw_name)
        else:
            role = special
        if name in seen:
            continue
        if role != "custom":
            if role in used_roles:
                role = "custom"
            else:
                used_roles.add(role)
        seen.add(name)
        out.append({
            "name": name,
            "role": role,
            "delimiter": f.get("delimiter") or "",
            "synced": role not in UNSYNCED_ROLES,
        })
    return out


def pick_special_folders(folders: list[dict[str, Any]]) -> dict[str, str | None]:
    roles = {f["role"]: f["name"] for f in classify_folders(folders) if f["role"] != "custom"}
    delim = ""
    for f in folders:
        if f.get("delimiter"):
            delim = f["delimiter"]
            break
    return {
        "sent": roles.get("sent"),
        "trash": roles.get("trash"),
        "junk": roles.get("junk"),
        "archive": roles.get("archive"),
        "all": roles.get("all"),
        "drafts": roles.get("drafts"),
        "delimiter": delim,
    }


def _response_int(imap: imaplib.IMAP4, key: str) -> int:
    try:
        typ, vdata = imap.response(key)
        if typ != key or not vdata or not vdata[0]:
            return 0
        raw = vdata[0]
        if isinstance(raw, bytes):
            raw = raw.decode("ascii", "replace")
        token = str(raw).strip().split()[0]
        return int(token)
    except Exception:  # noqa: BLE001
        return 0


def select_folder_ex(imap: imaplib.IMAP4, name: str, readonly: bool = False) -> tuple[int, int]:
    typ, data = imap.select(quote_mailbox(name), readonly=readonly)
    if typ != "OK":
        detail = (data[0] if data else b"").decode("utf-8", "replace") if data else ""
        raise MailError(f"无法打开文件夹「{name}」：{detail[:120]}")
    return _response_int(imap, "UIDVALIDITY"), _response_int(imap, "UIDNEXT")


def select_folder(imap: imaplib.IMAP4, name: str, readonly: bool = False) -> int:
    return select_folder_ex(imap, name, readonly=readonly)[0]


def idle_wait(imap: imaplib.IMAP4, stop: threading.Event | None = None, max_wait: int = 1680, poll: float = 0.5) -> bool:
    """在已选中的邮箱上进入 IMAP IDLE，等待新邮件推送；返回是否收到 EXISTS/RECENT。

    直接读原始 socket（不经过 imaplib 的缓冲读取器），停止时向服务器发送 DONE，连接由调用方注销。
    """
    sock = imap.socket()
    tag = imap._new_tag()
    imap.send(tag + b" IDLE\r\n")
    deadline = time.monotonic() + max_wait
    buf = b""
    saw_push = False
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
                    continue
                if b" BYE" in upper:
                    raise MailError("IMAP IDLE 连接已被服务器关闭")
                if line.startswith(tag):
                    detail = line[len(tag):].decode("utf-8", "replace").strip()
                    verdict = detail.split(None, 1)[0].upper() if detail else ""
                    if verdict == "OK":
                        # 服务器正常结束 IDLE：不当作错误，返回本轮是否收到过推送。
                        return saw_push
                    raise MailError(f"IMAP IDLE 被拒绝：{detail[:120]}")
                if line.startswith(b"* ") and (b" EXISTS" in upper or b" RECENT" in upper):
                    # 有些服务器会在发出 "+ idling" 之前就推送 EXISTS：不能要求 started 才认。
                    saw_push = True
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


def search_all_uids(imap: imaplib.IMAP4, *, strict: bool = False) -> list[int]:
    typ, data = imap.uid("SEARCH", None, "ALL")
    if typ != "OK":
        if strict:
            detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else ""
            raise MailError(f"列出邮件失败：{detail[:120]}")
        return []
    return _parse_uids(data)


def search_uids_since(imap: imaplib.IMAP4, last_uid: int, *, strict: bool = False) -> list[int]:
    typ, data = imap.uid("SEARCH", None, "UID", f"{last_uid + 1}:*")
    if typ != "OK":
        if strict:
            detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else ""
            raise MailError(f"增量列出邮件失败：{detail[:120]}")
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


_FETCH_RESPONSE_START = re.compile(rb"^\d+\s+\(")


def fetch_messages(imap: imaplib.IMAP4, uids: list[int], chunk: int = 8) -> list[dict[str, Any]]:
    """拉取完整原始邮件（BODY.PEEK[] 不改变已读状态）与 FLAGS。"""
    results: list[dict[str, Any]] = []
    for i in range(0, len(uids), chunk):
        batch = uids[i:i + chunk]
        uid_set = ",".join(str(u) for u in batch)
        typ, data = imap.uid("FETCH", uid_set, "(INTERNALDATE UID FLAGS BODY.PEEK[])")
        if typ != "OK":
            raise MailError(f"拉取邮件失败：{uid_set}")
        # imaplib 把 literal 之后的剩余响应（UID/FLAGS/INTERNALDATE 与右括号）作为独立的 bytes
        # 元素追加在 tuple 之后；必须归到所属邮件，否则会丢失 UID/INTERNALDATE/FLAGS。
        groups: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for item in data or []:
            if isinstance(item, tuple) and len(item) >= 2:
                header = item[0] if isinstance(item[0], bytes) else str(item[0]).encode("utf-8", "replace")
                raw = item[1] if isinstance(item[1], bytes) else b""
                current = {"head": header, "raw": raw, "trailers": []}
                groups.append(current)
                continue
            if item is None:
                continue
            tail = item if isinstance(item, bytes) else str(item).encode("utf-8", "replace")
            if _FETCH_RESPONSE_START.match(tail.lstrip()):
                # 没有 literal 的独立 FETCH 响应（如仅 UID/FLAGS）：另起一组，raw 为空会被丢弃。
                current = {"head": tail, "raw": b"", "trailers": []}
                groups.append(current)
            elif current is not None:
                current["trailers"].append(tail)
        for group in groups:
            head = group["head"]
            tail = b"\r\n".join(group["trailers"])
            uid, flags = _parse_fetch_header(head)
            if tail:
                tail_uid, tail_flags = _parse_fetch_header(tail)
                if uid is None:
                    uid = tail_uid
                if not flags:
                    flags = tail_flags
            if uid is None:
                continue
            im = re.search(rb'\bINTERNALDATE\s+"([^"]+)"', head)
            if im is None and tail:
                im = re.search(rb'\bINTERNALDATE\s+"([^"]+)"', tail)
            if not group["raw"]:
                continue
            results.append({
                "uid": uid,
                "flags": flags,
                "raw": group["raw"],
                "internaldate": im.group(1).decode("ascii", "replace") if im else "",
            })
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


def _parse_uid_set(text: str) -> list[int]:
    out: list[int] = []
    for part in str(text or "").strip().split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            lo_s, hi_s = part.split(":", 1)
            try:
                lo = int(lo_s)
                hi = int(hi_s) if hi_s != "*" else lo
            except ValueError:
                continue
            if lo <= hi and hi - lo <= 100000:
                out.extend(range(lo, hi + 1))
        else:
            try:
                out.append(int(part))
            except ValueError:
                continue
    return out


def _read_copyuid_many(imap: imaplib.IMAP4) -> dict[int, tuple[int, int]]:
    """读取 UIDPLUS 的 COPYUID 响应码，返回 {源 UID: (uidvalidity, 新 UID)}。"""
    try:
        typ, data = imap.response("COPYUID")
    except Exception:  # noqa: BLE001
        return {}
    if typ != "COPYUID" or not data:
        return {}
    raw = data[0]
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "replace")
    parts = str(raw).strip().split()
    if len(parts) != 3:
        return {}
    try:
        validity = int(parts[0])
        srcs = _parse_uid_set(parts[1])
        dsts = _parse_uid_set(parts[2])
        if validity <= 0 or not srcs or len(srcs) != len(dsts):
            return {}
        return {src: (validity, dst) for src, dst in zip(srcs, dsts)}
    except (TypeError, ValueError):
        return {}


def _read_copyuid(imap: imaplib.IMAP4, src_uid: int) -> tuple[int, int] | None:
    """读取 UIDPLUS 的 COPYUID 响应码，返回 (uidvalidity, 新 UID)。"""
    return _read_copyuid_many(imap).get(int(src_uid))


def move_selected(imap: imaplib.IMAP4, uid: int, dest_folder: str) -> tuple[int, int] | None:
    """把当前选中文件夹里的一封邮件移动到目标文件夹（MOVE，失败则 COPY+删除原邮件）。

    服务器支持 UIDPLUS 时返回新位置的 (uidvalidity, uid)，否则返回 None。
    """
    typ, data = imap.uid("MOVE", str(uid), quote_mailbox(dest_folder))
    if typ == "OK":
        return _read_copyuid(imap, int(uid))
    # 回退：COPY 到目标文件夹后标记删除
    typ, data = imap.uid("COPY", str(uid), quote_mailbox(dest_folder))
    if typ != "OK":
        detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else ""
        raise MailError(f"移动邮件失败：{detail[:120]}")
    located = _read_copyuid(imap, int(uid))
    typ, data = imap.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Deleted)")
    if typ != "OK":
        raise MailError("已复制到目标文件夹，但标记原邮件删除失败")
    # UID EXPUNGE 在部分服务器返回 NO（不抛异常）：此时退回全量 EXPUNGE（只会清掉已标记 \Deleted 的邮件）。
    # 原邮件删除失败不影响「已复制成功」的事实，仍返回 located。
    try:
        typ, _ = imap.uid("EXPUNGE", str(uid))
    except Exception:  # noqa: BLE001
        typ = "BAD"
    if typ != "OK":
        try:
            imap.expunge()
        except Exception:  # noqa: BLE001
            pass
    return located


def move_many_selected(
    imap: imaplib.IMAP4, uids: list[int], dest_folder: str, *, moved_uids: set[int] | None = None,
) -> dict[int, tuple[int, int]]:
    """批量移动当前文件夹中的多封邮件；返回 {源 UID: (uidvalidity, 新 UID)}。

    moved_uids（可选）收集「服务器已确认移动」的源 UID：含无 COPYUID 响应的情况，
    供调用方区分「已移动但无新 UID」与「移动失败」。
    """
    clean = sorted({int(u) for u in uids})
    if not clean:
        return {}
    uid_set = ",".join(str(u) for u in clean)
    typ, _data = imap.uid("MOVE", uid_set, quote_mailbox(dest_folder))
    if typ == "OK":
        if moved_uids is not None:
            moved_uids.update(clean)
        return _read_copyuid_many(imap)
    # 服务器不支持批量 MOVE 或拒绝命令：回退到逐封 MOVE/COPY 路径（单封失败不拖累其余邮件）。
    located: dict[int, tuple[int, int]] = {}
    for uid in clean:
        try:
            item = move_selected(imap, uid, dest_folder)
        except MailError:
            continue
        except Exception:  # noqa: BLE001
            break
        if moved_uids is not None:
            moved_uids.add(uid)
        if item is not None:
            located[uid] = item
    return located


def move_to_trash_selected(imap: imaplib.IMAP4, uid: int, trash_folder: str) -> None:
    move_selected(imap, uid, trash_folder)


def move_to_trash(imap: imaplib.IMAP4, folder: str, uid: int, trash_folder: str) -> None:
    select_folder(imap, folder)
    move_to_trash_selected(imap, uid, trash_folder)


def delete_permanently_selected(imap: imaplib.IMAP4, uids: list[int]) -> None:
    """永久删除当前选中文件夹里的邮件：标记 \\Deleted 后 EXPUNGE。"""
    if not uids:
        return
    store_flag_many(imap, uids, "\\Deleted", True)
    uid_set = ",".join(str(int(u)) for u in uids)
    try:
        typ, _ = imap.uid("EXPUNGE", uid_set)
        if typ == "OK":
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        typ, data = imap.expunge()
    except Exception as exc:  # noqa: BLE001
        raise MailError(f"永久删除邮件失败：{exc}") from exc
    if typ != "OK":
        detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else ""
        raise MailError(f"永久删除邮件失败：{detail[:120]}" if detail else "永久删除邮件失败")


def create_folder(imap: imaplib.IMAP4, name: str) -> None:
    try:
        typ, data = imap.create(quote_mailbox(name))
    except Exception as exc:  # noqa: BLE001
        raise MailError(f"创建文件夹「{name}」失败：{exc}") from exc
    if typ != "OK":
        detail = data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else ""
        raise MailError(f"创建文件夹「{name}」失败：{detail[:120]}")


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
