"""测试用的极简 IMAP / SMTP 假服务器（明文，仅本机回环）。"""
from __future__ import annotations

import base64
import re
import socketserver
import threading

from xmail.imap_utf7 import decode_mutf7, encode_mutf7


class _ReuseServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


# ============================================================
# Fake IMAP
# ============================================================
class FakeIMAPState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.folders: dict[str, dict] = {}
        self.commands: list[str] = []
        self.user = "user@example.com"
        self.password = "app-secret"
        self.uidvalidity = 100
        self.list_fail = False
        self.hidden_from_list: set[str] = set()
        # 故障注入（供 P1-2 / P1-3 / P1-4 / P1-5 回归测试使用）
        self.fail_select_at: dict[str, set[int]] = {}   # {folder: {第 N 次 SELECT 失败（1 起）}}
        self.select_counts: dict[str, int] = {}
        self.fail_move_uids: set[int] = set()           # 这些 UID 的 MOVE/COPY 一律 NO
        self.fail_expunge = False                       # UID EXPUNGE 与 EXPUNGE 一律 NO
        self.no_copyuid = False                         # MOVE/COPY 成功但不返回 COPYUID
        self.add_folder("INBOX")
        self.add_folder("已发送", special="\\Sent")
        self.add_folder("垃圾箱", special="\\Trash")

    def add_folder(self, name: str, special: str = "", noselect: bool = False) -> None:
        self.folders[name] = {
            "uidvalidity": self.uidvalidity, "next_uid": 1, "messages": {}, "special": special,
            "noselect": bool(noselect),
        }

    def add_message(self, folder: str, raw: bytes, flags: set[str] | None = None, internaldate: int | None = None) -> int:
        f = self.folders[folder]
        uid = f["next_uid"]
        f["next_uid"] += 1
        f["messages"][uid] = {"raw": raw, "flags": set(flags or set())}
        if internaldate is not None:
            f["messages"][uid]["internaldate"] = int(internaldate)
        return uid

    def count(self, folder: str) -> int:
        return len(self.folders[folder]["messages"])


class _IMAPHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        state: FakeIMAPState = self.server.state  # type: ignore[attr-defined]
        selected = "INBOX"
        authed = False
        self.wfile.write(b"* OK [CAPABILITY IMAP4rev1 ID MOVE UIDPLUS] Fake IMAP ready\r\n")
        while True:
            line = self.rfile.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if not text:
                continue
            with state.lock:
                state.commands.append(text)
            parts = text.split(" ", 2)
            if len(parts) < 2:
                continue
            tag, cmd = parts[0], parts[1].upper()
            rest = parts[2] if len(parts) > 2 else ""
            try:
                if cmd == "CAPABILITY":
                    self._send("* CAPABILITY IMAP4rev1 ID MOVE UIDPLUS")
                    self._ok(tag, "CAPABILITY completed")
                elif cmd == "ID":
                    self._send("* ID NIL")
                    self._ok(tag, "ID completed")
                elif cmd == "LOGIN":
                    m = re.match(r'^("(?:[^"\\]|\\.)*"|\S+)\s+("(?:[^"\\]|\\.)*"|\S+)$', rest)
                    user = self._unquote(m.group(1)) if m else ""
                    pw = self._unquote(m.group(2)) if m else ""
                    if user in (state.user, "user@example.com") and pw == state.password:
                        authed = True
                        self._ok(tag, "LOGIN completed")
                    else:
                        self._send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials")
                elif not authed:
                    self._send(f"{tag} NO Not authenticated")
                elif cmd == "LIST":
                    if state.list_fail:
                        self._send(f"{tag} NO LIST temporarily unavailable")
                    else:
                        self._list(tag, state, rest)
                elif cmd == "CREATE":
                    name = self._mailbox(rest.strip())
                    if not name or name in state.folders:
                        self._send(f"{tag} NO Mailbox already exists")
                    else:
                        state.add_folder(name)
                        self._ok(tag, "CREATE completed")
                elif cmd in ("SELECT", "EXAMINE"):
                    name = self._mailbox(rest.strip())
                    if name not in state.folders:
                        self._send(f"{tag} NO Mailbox does not exist")
                        continue
                    count = state.select_counts.get(name, 0) + 1
                    state.select_counts[name] = count
                    if count in state.fail_select_at.get(name, set()):
                        self._send(f"{tag} NO SELECT failed (injected)")
                        continue
                    selected = name
                    f = state.folders[name]
                    self._send(f"* {len(f['messages'])} EXISTS")
                    self._send(f"* OK [UIDVALIDITY {f['uidvalidity']}] UIDs valid")
                    self._send(f"* OK [UIDNEXT {f['next_uid']}] Predicted next UID")
                    if cmd == "EXAMINE":
                        self._send(f"{tag} OK [READ-ONLY] EXAMINE completed")
                    else:
                        self._send(f"{tag} OK [READ-WRITE] SELECT completed")
                elif cmd == "NOOP":
                    self._ok(tag, "NOOP completed")
                elif cmd == "UID":
                    self._uid(tag, rest, state, selected)
                elif cmd == "EXPUNGE":
                    if state.fail_expunge:
                        self._send(f"{tag} NO EXPUNGE failed (injected)")
                        continue
                    f = state.folders.get(selected)
                    if f is None:
                        self._send(f"{tag} NO No mailbox selected")
                        continue
                    for uid in list(f["messages"].keys()):
                        if "\\Deleted" in f["messages"][uid]["flags"]:
                            f["messages"].pop(uid, None)
                    self._ok(tag, "EXPUNGE completed")
                elif cmd == "LOGOUT":
                    self._send("* BYE Fake IMAP logging out")
                    self._ok(tag, "LOGOUT completed")
                    break
                else:
                    self._send(f"{tag} BAD Unknown command {cmd}")
            except Exception as exc:  # noqa: BLE001
                self._send(f"{tag} NO Fake error: {exc}")

    def _send(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode("utf-8"))
        self.wfile.flush()

    def _ok(self, tag: str, text: str) -> None:
        self._send(f"{tag} OK {text}")

    @staticmethod
    def _unquote(value: str) -> str:
        value = value.strip()
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        return value

    def _mailbox(self, token: str) -> str:
        token = token.strip()
        # 去掉可能存在的 (CHARSET ...) 等前缀，只取最后一个 token
        if token.startswith("(") and ")" in token:
            token = token.split(")", 1)[1].strip()
        token = token.split(" ", 1)[0] if token else token
        return decode_mutf7(self._unquote(token))

    def _list(self, tag: str, state: FakeIMAPState, rest: str = "") -> None:
        pattern = ""
        parts = rest.strip().split(None, 1)
        if len(parts) > 1:
            pattern = self._unquote(parts[1].strip())
            if pattern and not pattern.endswith("*"):
                pattern = decode_mutf7(pattern)
        wildcard = pattern in ("", "*", "%")
        for name, f in state.folders.items():
            if not wildcard:
                if pattern.endswith("*"):
                    if not name.startswith(pattern[:-1]):
                        continue
                elif name != pattern:
                    continue
            if wildcard and name in state.hidden_from_list:
                continue
            flags = "\\HasNoChildren" + (" " + f["special"] if f["special"] else "")
            if f.get("noselect"):
                flags = "\\Noselect " + flags
            encoded = encode_mutf7(name)
            token = encoded if re.fullmatch(r"[A-Za-z0-9._\-\[\]/]+", encoded) else '"' + encoded + '"'
            self._send(f'* LIST ({flags}) "/" {token}')
        self._ok(tag, "LIST completed")

    def _uid(self, tag: str, rest: str, state: FakeIMAPState, selected: str) -> None:
        sub = rest.split(" ", 1)
        op = sub[0].upper()
        args = sub[1] if len(sub) > 1 else ""
        f = state.folders.get(selected)
        if f is None:
            self._send(f"{tag} NO No mailbox selected")
            return
        msgs = f["messages"]
        if op == "SEARCH":
            uids = sorted(msgs.keys())
            up = args.upper()
            if "UID " in up:
                m = re.search(r"UID\s+(\d+):\*", up)
                if m:
                    low = int(m.group(1))
                    uids = [u for u in uids if u >= low]
            self._send("* SEARCH " + (" ".join(str(u) for u in uids) if uids else ""))
            self._ok(tag, "SEARCH completed")
            return
        if op == "FETCH":
            m = re.match(r"^(\S+)\s+\((.*)\)\s*$", args)
            if not m:
                self._send(f"{tag} BAD FETCH syntax")
                return
            uid_set, items = m.group(1), m.group(2).upper()
            want_body = "BODY.PEEK[]" in items or "BODY[]" in items
            for seq, uid in enumerate(sorted(msgs.keys()), start=1):
                if not self._in_set(uid, uid_set):
                    continue
                msg = msgs[uid]
                flags = " ".join(sorted(msg["flags"]))
                idate_part = ""
                if "INTERNALDATE" in items:
                    import imaplib
                    ts_val = int(msg.get("internaldate") or 1700000000)
                    raw_idate = imaplib.Time2Internaldate(ts_val)
                    idate_str = raw_idate.decode("ascii") if isinstance(raw_idate, bytes) else str(raw_idate)
                    idate_part = f"INTERNALDATE {idate_str} "
                if want_body:
                    raw = msg["raw"]
                    header = f"* {seq} FETCH ({idate_part}UID {uid} FLAGS ({flags}) BODY[] {{{len(raw)}}}\r\n".encode("utf-8")
                    self.wfile.write(header + raw + b")\r\n")
                    self.wfile.flush()
                else:
                    self._send(f"* {seq} FETCH ({idate_part}UID {uid} FLAGS ({flags}))")
            self._ok(tag, "FETCH completed")
            return
        if op == "STORE":
            m = re.match(r"^(\S+)\s+([+-]FLAGS(?:\.SILENT)?)\s+\(([^)]*)\)$", args, re.I)
            if not m:
                self._send(f"{tag} BAD STORE syntax")
                return
            uid_set, mode, flag_text = m.group(1), m.group(2).upper(), m.group(3)
            flags_in = {x for x in flag_text.split() if x}
            for uid in list(msgs.keys()):
                if not self._in_set(uid, uid_set):
                    continue
                if mode.startswith("+"):
                    msgs[uid]["flags"] |= flags_in
                else:
                    msgs[uid]["flags"] -= flags_in
            self._ok(tag, "STORE completed")
            return
        if op in ("MOVE", "COPY"):
            m = re.match(r"^(\S+)\s+(.+)$", args)
            if not m:
                self._send(f"{tag} BAD {op} syntax")
                return
            uid_set, target = m.group(1), self._mailbox(m.group(2))
            if target not in state.folders:
                self._send(f"{tag} NO [TRYCREATE] No such mailbox")
                return
            if any(self._in_set(uid, uid_set) for uid in state.fail_move_uids):
                self._send(f"{tag} NO move failed (injected)")
                return
            moved = []
            for uid in sorted(msgs.keys()):
                if not self._in_set(uid, uid_set):
                    continue
                msg = msgs[uid]
                new_uid = state.add_message(target, msg["raw"], msg["flags"])
                moved.append((uid, new_uid))
            if op == "MOVE":
                for uid, _ in moved:
                    msgs.pop(uid, None)
            if moved and not state.no_copyuid:
                src = ",".join(str(u) for u, _ in moved)
                dst = ",".join(str(n) for _, n in moved)
                self._send(f"* OK [COPYUID {state.folders[target]['uidvalidity']} {src} {dst}] Moved")
            self._ok(tag, f"{op} completed")
            return
        if op == "EXPUNGE":
            if state.fail_expunge:
                self._send(f"{tag} NO EXPUNGE failed (injected)")
                return
            for uid in list(msgs.keys()):
                if "\\Deleted" in msgs[uid]["flags"] and self._in_set(uid, args.strip()):
                    msgs.pop(uid, None)
            self._ok(tag, "EXPUNGE completed")
            return
        self._send(f"{tag} BAD Unknown UID op {op}")

    @staticmethod
    def _in_set(uid: int, uid_set: str) -> bool:
        for part in uid_set.split(","):
            if ":" in part:
                a, b = part.split(":", 1)
                try:
                    lo = int(a)
                    hi = int(b) if b != "*" else 10 ** 9
                except ValueError:
                    continue
                if lo <= uid <= hi:
                    return True
            else:
                try:
                    if int(part) == uid:
                        return True
                except ValueError:
                    continue
        return False


class FakeIMAPServer:
    def __init__(self) -> None:
        self.state = FakeIMAPState()
        self._server = _ReuseServer(("127.0.0.1", 0), _IMAPHandler)
        self._server.state = self.state  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def start(self) -> "FakeIMAPServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)

    def __enter__(self) -> "FakeIMAPServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


# ============================================================
# Fake SMTP
# ============================================================
class FakeSMTPState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.messages: list[dict] = []
        self.mail_from = ""
        self.rcpt_to: list[str] = []
        self.user = "user@example.com"
        self.password = "app-secret"


class _SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        state: FakeSMTPState = self.server.state  # type: ignore[attr-defined]
        authed = False
        self._send("220 fake.local ESMTP FakeSMTP")
        while True:
            raw = self.rfile.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            up = line.upper()
            if up.startswith("EHLO"):
                self._send("250-fake.local")
                self._send("250-AUTH PLAIN LOGIN")
                self._send("250-SIZE 10485760")
                self._send("250 OK")
            elif up.startswith("HELO"):
                self._send("250 fake.local")
            elif up.startswith("AUTH PLAIN"):
                payload = line.split(" ", 2)[2] if len(line.split(" ", 2)) > 2 else ""
                try:
                    decoded = base64.b64decode(payload).decode("utf-8")
                    _, user, pw = decoded.split("\x00", 2)
                except Exception:  # noqa: BLE001
                    user = pw = ""
                if user in (state.user, "user@example.com") and pw == state.password:
                    authed = True
                    self._send("235 2.7.0 Authentication successful")
                else:
                    self._send("535 5.7.8 Authentication credentials invalid")
            elif up.startswith("AUTH LOGIN"):
                self._send("334 VXNlcm5hbWU6")
                user = base64.b64decode(self.rfile.readline().strip()).decode("utf-8", "replace")
                self._send("334 UGFzc3dvcmQ6")
                pw = base64.b64decode(self.rfile.readline().strip()).decode("utf-8", "replace")
                if user in (state.user, "user@example.com") and pw == state.password:
                    authed = True
                    self._send("235 2.7.0 Authentication successful")
                else:
                    self._send("535 5.7.8 Authentication credentials invalid")
            elif up.startswith("MAIL FROM:"):
                if not authed:
                    self._send("530 5.7.0 Authentication required")
                    continue
                with state.lock:
                    state.mail_from = self._addr(line.split(":", 1)[1])
                    state.rcpt_to = []
                self._send("250 2.1.0 OK")
            elif up.startswith("RCPT TO:"):
                with state.lock:
                    state.rcpt_to.append(self._addr(line.split(":", 1)[1]))
                self._send("250 2.1.5 OK")
            elif up == "DATA":
                self._send("354 End data with <CR><LF>.<CR><LF>")
                chunks: list[bytes] = []
                while True:
                    dl = self.rfile.readline()
                    if not dl:
                        break
                    if dl in (b".\r\n", b".\n"):
                        break
                    if dl.startswith(b".."):
                        dl = dl[1:]
                    chunks.append(dl)
                data = b"".join(chunks)
                with state.lock:
                    state.messages.append({"from": state.mail_from, "to": list(state.rcpt_to), "raw": data})
                self._send("250 2.0.0 OK queued")
            elif up in ("RSET", "NOOP"):
                self._send("250 OK")
            elif up == "QUIT":
                self._send("221 Bye")
                break
            else:
                self._send("502 Command not implemented")

    @staticmethod
    def _addr(rest: str) -> str:
        rest = rest.strip()
        m = re.match(r"<([^>]*)>", rest)
        if m:
            return m.group(1)
        return rest.split(" ", 1)[0]

    def _send(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode("utf-8"))
        self.wfile.flush()


class FakeSMTPServer:
    def __init__(self) -> None:
        self.state = FakeSMTPState()
        self._server = _ReuseServer(("127.0.0.1", 0), _SMTPHandler)
        self._server.state = self.state  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def start(self) -> "FakeSMTPServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)

    def __enter__(self) -> "FakeSMTPServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()
