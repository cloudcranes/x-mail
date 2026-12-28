"""HTTP 服务：静态页面 + JSON API。"""
from __future__ import annotations

import gzip
import json
import logging
import mimetypes
import queue
import re
import secrets
import threading
import traceback
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__
from .auth import SESSION_COOKIE, SESSION_DAYS, AuthManager
from .config import Config
from .events import CLOSE
from .imap_client import MailError
from .oauth import PROVIDERS as OAUTH_PROVIDERS, OAuthError
from .service import MAX_UPLOAD, ApiError, MailService

log = logging.getLogger("xmail.http")
STATIC_DIR = Path(__file__).resolve().parent / "static"

PAGE_CSP = (
    "default-src 'self'; img-src 'self' data: blob: https: http:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; frame-src 'self' about: data: blob:; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
}
COMPRESSIBLE = {".html", ".css", ".js", ".svg", ".json"}
STATIC_CACHE_LIMIT = 64
_STATIC_CACHE: dict[tuple[str, int, int, str], bytes] = {}
_STATIC_LOCK = threading.Lock()


def _accepts_gzip(header: str) -> bool:
    for part in (header or "").split(","):
        bits = [b.strip() for b in part.split(";")]
        token = bits[0].lower()
        if token not in ("gzip", "x-gzip", "*"):
            continue
        q = 1.0
        for param in bits[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:])
                except ValueError:
                    q = 0.0
        if q > 0:
            return True
    return False


def _etag_match(header: str, etag: str) -> bool:
    value = etag.strip()
    for candidate in (header or "").split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == value:
            return True
    return False


def _static_body(target: Path, mtime_ns: int, size: int, use_gzip: bool) -> bytes:
    enc = "gz" if use_gzip else "id"
    key = (str(target), mtime_ns, size, enc)
    with _STATIC_LOCK:
        cached = _STATIC_CACHE.get(key)
    if cached is not None:
        return cached
    raw = target.read_bytes()
    data = gzip.compress(raw, 6, mtime=0) if use_gzip else raw
    with _STATIC_LOCK:
        if len(_STATIC_CACHE) >= STATIC_CACHE_LIMIT:
            _STATIC_CACHE.clear()
        _STATIC_CACHE[key] = data
    return data


class XMailApp:
    def __init__(self, config: Config):
        self.config = config
        self.service = MailService(config)
        self.auth = AuthManager(self.service.db, config)

    def start_sync(self) -> None:
        self.service.sync.start()
        self.service.worker.start()

    def stop(self) -> None:
        self.service.worker.stop()
        self.service.sync.stop()
        self.service.events.close()


class XMailHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], app: XMailApp):
        self.app = app
        super().__init__(addr, Handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "XMail"
    sys_version = ""

    @property
    def app(self) -> XMailApp:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        log.info("%s %s", self.address_string(), fmt % args)

    def send_header(self, keyword: str, value: str) -> None:
        if keyword.lower() == "connection":
            self._has_connection_header = True
        super().send_header(keyword, value)

    def end_headers(self) -> None:
        # 客户端要求关闭连接时明确回应，避免连接池复用已被服务端关闭的套接字
        if getattr(self, "close_connection", False) and not getattr(self, "_has_connection_header", False):
            self.send_header("Connection", "close")
        self._has_connection_header = False
        super().end_headers()

    # ---------- HTTP 方法 ----------
    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    # ---------- 基础工具 ----------
    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def _json_body(self, payload: Any) -> tuple[bytes, bool]:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(body) > 1024 and _accepts_gzip(self.headers.get("Accept-Encoding") or ""):
            return gzip.compress(body, 6, mtime=0), True
        return body, False

    def _send_json(self, status: int, payload: Any) -> None:
        body, compressed = self._json_body(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Accept-Encoding")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_bytes(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None, csp: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        if csp:
            self.send_header("Content-Security-Policy", csp)
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    @staticmethod
    def _content_disposition(filename: str, fallback: str = "download", disposition: str = "attachment") -> str:
        safe = filename.replace("\r", "").replace("\n", "").replace('"', "").replace("\\", "")
        ascii_name = safe.encode("ascii", "ignore").decode("ascii").strip() or fallback
        return f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(safe, safe='')}"

    def _sse(self) -> None:
        events = self.app.service.events
        q = events.subscribe()
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self._security_headers()
            self.end_headers()
            try:
                self.wfile.write(b"retry: 3000\n\n")
                self.wfile.flush()
            except OSError:
                return
            while True:
                try:
                    item = q.get(timeout=15)
                except queue.Empty:
                    try:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                    except OSError:
                        break
                    continue
                if item is CLOSE:
                    break
                payload = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                try:
                    self.wfile.write(f"event: update\ndata: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except OSError:
                    break
        finally:
            events.unsubscribe(q)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()

    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
            morsel = jar.get(SESSION_COOKIE)
            return morsel.value if morsel else ""
        except Exception:  # noqa: BLE001
            return ""

    def _is_https(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        return proto == "https"

    def _public_origin(self) -> str:
        url = self.app.service.oauth.public_url()
        if not url:
            return ""
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            return ""
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return ""
        return f"{parts.scheme}://{parts.netloc}".lower()

    def _origin(self) -> str:
        public = self._public_origin()
        if public:
            return public
        proto = "https" if self._is_https() else "http"
        host = (self.headers.get("Host") or f"{self.app.config.host}:{self.app.config.port}").strip()
        return f"{proto}://{host}"

    def _set_session_cookie(self, token: str) -> None:
        parts = [f"{SESSION_COOKIE}={token}", "Path=/", "HttpOnly", "SameSite=Lax", f"Max-Age={SESSION_DAYS * 86400}"]
        if self._is_https():
            parts.append("Secure")
        self.send_header("Set-Cookie", "; ".join(parts))

    def _clear_session_cookie(self) -> None:
        self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")

    def _content_length(self, limit: int) -> int:
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        try:
            length = int(raw)
        except ValueError:
            raise ApiError("Content-Length 无效") from None
        if length < 0:
            raise ApiError("Content-Length 无效")
        if length > limit:
            self.close_connection = True
            raise ApiError("请求内容过大", 413)
        return length

    def _read_json(self, limit: int = 1_000_000) -> dict[str, Any]:
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            raise ApiError("不支持分块传输")
        length = self._content_length(limit)
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            raise ApiError("请求数据格式错误") from None
        if not isinstance(data, dict):
            raise ApiError("请求数据格式错误")
        return data

    def _read_raw(self, limit: int) -> bytes:
        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
            raise ApiError("不支持分块传输")
        length = self._content_length(limit)
        if length <= 0:
            raise ApiError("请求内容为空")
        data = self.rfile.read(length)
        if len(data) != length:
            raise ApiError("上传中断，请重试")
        return data

    def _check_origin(self) -> None:
        origin = self.headers.get("Origin")
        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if sec_fetch_site == "cross-site":
            raise ApiError("跨站请求被拒绝", 403)
        if origin:
            if origin == "null":
                raise ApiError("跨站请求被拒绝", 403)
            try:
                o = urllib.parse.urlsplit(origin)
            except ValueError:
                raise ApiError("跨站请求被拒绝", 403) from None
            host = (self.headers.get("Host") or "").strip().lower()
            # 反向代理（如 CDN 回源）可能改写 Host：额外接受已配置的对外地址
            public_host = urllib.parse.urlsplit(self._public_origin()).netloc
            netloc = o.netloc.lower()
            if not netloc or (netloc != host and netloc != public_host):
                raise ApiError("跨站请求被拒绝", 403)

    # ---------- 分发 ----------
    def _dispatch(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        try:
            if not path.startswith("/api/"):
                if method in ("GET", "HEAD"):
                    self._serve_static(path)
                else:
                    self._send_json(404, {"error": "接口不存在"})
                return
            self._api(method, path, qs)
        except ApiError as exc:
            self._send_json(exc.status, {"error": exc.message, "code": exc.code})
        except MailError as exc:
            self._send_json(502, {"error": str(exc)})
        except OAuthError as exc:
            self._send_json(400, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception:  # noqa: BLE001
            log.error("unhandled error: %s", traceback.format_exc())
            try:
                self._send_json(500, {"error": "服务器内部错误"})
            except Exception:  # noqa: BLE001
                pass

    def _serve_static(self, path: str) -> None:
        if path in ("/", "/index.html"):
            rel = "index.html"
        elif path == "/favicon.ico":
            self._send_bytes(204, b"", "image/x-icon")
            return
        elif path.startswith("/static/"):
            rel = path[len("/static/"):]
        else:
            self._send_json(404, {"error": "页面不存在"})
            return
        if not rel or ".." in Path(rel).parts or rel.startswith("/"):
            self._send_json(404, {"error": "页面不存在"})
            return
        target = (STATIC_DIR / rel).resolve()
        try:
            target.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self._send_json(404, {"error": "页面不存在"})
            return
        if not target.is_file():
            self._send_json(404, {"error": "页面不存在"})
            return
        suffix = target.suffix.lower()
        ctype = MIME.get(suffix) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        csp = PAGE_CSP if suffix == ".html" else ""
        try:
            st = target.stat()
        except OSError:
            self._send_json(404, {"error": "页面不存在"})
            return
        use_gzip = (
            suffix in COMPRESSIBLE
            and st.st_size > 1024
            and _accepts_gzip(self.headers.get("Accept-Encoding") or "")
        )
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}' + ('-gz"' if use_gzip else '"')
        headers = {"Cache-Control": "no-cache", "ETag": etag, "Vary": "Accept-Encoding"}
        if _etag_match(self.headers.get("If-None-Match") or "", etag):
            self.send_response(304)
            for k, v in headers.items():
                self.send_header(k, v)
            if csp:
                self.send_header("Content-Security-Policy", csp)
            self._security_headers()
            self.end_headers()
            return
        data = _static_body(target, st.st_mtime_ns, st.st_size, use_gzip)
        if use_gzip:
            headers["Content-Encoding"] = "gzip"
        self._send_bytes(200, data, ctype, headers, csp=csp)

    def _api(self, method: str, path: str, qs: dict[str, list[str]]) -> None:
        token = self._cookie_token()
        auth = self.app.auth
        svc = self.app.service

        # 公开接口
        if method == "GET" and path == "/api/health":
            self._send_json(200, {"ok": True, "name": "x-mail", "version": __version__})
            return
        if method == "GET" and path == "/api/auth/status":
            self._send_json(200, {
                "required": auth.required,
                "authenticated": auth.is_authenticated(token),
                "demo": self.app.config.demo,
                "version": __version__,
            })
            return
        if method == "POST" and path == "/api/auth/login":
            self._check_origin()
            body = self._read_json()
            try:
                new_token = auth.login(str(body.get("password") or ""), self.client_address[0])
            except PermissionError as exc:
                status = 429 if "过多" in str(exc) else 401
                raise ApiError(str(exc), status) from None
            payload: dict[str, Any] = {"ok": True}
            if new_token:
                self._pending_cookie = new_token  # 延迟到发送头时写入
            self._send_json_with_cookie(200, payload, new_token)
            return

        # OAuth 回调（浏览器顶层跳转，失败时重定向回首页）
        if method == "GET" and path == "/api/oauth/callback":
            self._oauth_callback(qs, token)
            return

        if not auth.is_authenticated(token):
            raise ApiError("请先登录", 401, "unauthorized")

        if method in ("POST", "PATCH", "PUT", "DELETE"):
            self._check_origin()

        # ---- 实时事件（SSE） ----
        if method == "GET" and path == "/api/events":
            self._sse()
            return

        # ---- 过滤规则 ----
        if path == "/api/rules":
            if method == "GET":
                self._send_json(200, svc.list_rules())
                return
            if method == "POST":
                self._send_json(201, svc.create_rule(self._read_json()))
                return
        m = re.fullmatch(r"/api/rules/(\d+)", path)
        if m:
            rule_id = int(m.group(1))
            if method in ("PATCH", "PUT"):
                self._send_json(200, svc.update_rule(rule_id, self._read_json()))
                return
            if method == "DELETE":
                svc.delete_rule(rule_id)
                self._send_json(200, {"ok": True})
                return
        m = re.fullmatch(r"/api/rules/(\d+)/apply", path)
        if m and method == "POST":
            self._read_json()
            self._send_json(200, svc.apply_rule(int(m.group(1))))
            return
        if path == "/api/rules/preview" and method == "POST":
            self._send_json(200, svc.preview_rule(self._read_json()))
            return
        if path == "/api/rules/reorder" and method == "POST":
            body = self._read_json()
            self._send_json(200, svc.reorder_rules(body.get("ids")))
            return

        # ---- 屏蔽发件人与会话静音 ----
        if path == "/api/blocks":
            if method == "GET":
                self._send_json(200, svc.list_blocks())
                return
            if method == "POST":
                self._send_json(201, svc.create_block(self._read_json()))
                return
        m = re.fullmatch(r"/api/blocks/(\d+)", path)
        if m and method == "DELETE":
            svc.delete_block(int(m.group(1)))
            self._send_json(200, {"ok": True})
            return
        m = re.fullmatch(r"/api/threads/([0-9a-f]{24})/mute", path)
        if m and method == "POST":
            body = self._read_json()
            self._send_json(200, svc.set_thread_mute(m.group(1), bool(body.get("muted", True)), body.get("account_id")))
            return

        # ---- 标签与智能视图 ----
        if path == "/api/labels":
            if method == "GET":
                self._send_json(200, svc.list_labels())
                return
            if method == "POST":
                self._send_json(201, svc.create_label(self._read_json()))
                return
        m = re.fullmatch(r"/api/labels/(\d+)", path)
        if m:
            label_id = int(m.group(1))
            if method in ("PATCH", "PUT"):
                self._send_json(200, svc.update_label(label_id, self._read_json()))
                return
            if method == "DELETE":
                svc.delete_label(label_id)
                self._send_json(200, {"ok": True})
                return
        if path == "/api/views":
            if method == "GET":
                self._send_json(200, svc.list_views())
                return
            if method == "POST":
                self._send_json(201, svc.create_view(self._read_json()))
                return
        if path == "/api/views/reorder" and method == "POST":
            body = self._read_json()
            self._send_json(200, svc.reorder_views(body.get("ids")))
            return
        m = re.fullmatch(r"/api/views/(\d+)", path)
        if m:
            view_id = int(m.group(1))
            if method in ("PATCH", "PUT"):
                self._send_json(200, svc.update_view(view_id, self._read_json()))
                return
            if method == "DELETE":
                svc.delete_view(view_id)
                self._send_json(200, {"ok": True})
                return

        # ---- 登出 ----
        if method == "POST" and path == "/api/auth/logout":
            auth.logout(token)
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._clear_session_cookie()
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)
            return

        # ---- 概览 ----
        if method == "GET" and path == "/api/overview":
            self._send_json(200, svc.overview())
            return
        if method == "GET" and path == "/api/dashboard":
            params = {k: v[0] for k, v in qs.items() if v}
            self._send_json(200, svc.dashboard(params))
            return
        if method == "GET" and path == "/api/capabilities":
            self._send_json(200, svc.capabilities())
            return
        if method == "POST" and path == "/api/search/rebuild":
            self._read_json()
            self._send_json(200, svc.rebuild_search_index())
            return

        # ---- 服务商与账户 ----
        if method == "GET" and path == "/api/providers":
            self._send_json(200, {"providers": svc.providers_public()})
            return
        if method == "GET" and path == "/api/contacts":
            self._send_json(200, svc.contacts((qs.get("q") or [""])[0], (qs.get("limit") or ["8"])[0]))
            return
        if method == "GET" and path == "/api/accounts":
            self._send_json(200, {"accounts": svc.list_accounts()})
            return
        if method == "POST" and path == "/api/accounts/test":
            self._send_json(200, svc.test_account(self._read_json()))
            return
        if method == "POST" and path == "/api/accounts":
            self._send_json(201, svc.create_account(self._read_json()))
            return
        if method == "POST" and path == "/api/sync":
            body = self._read_json()
            scope = str(body.get("scope") or "inbox").strip().lower()
            if scope not in ("inbox", "full"):
                raise ApiError("同步范围只能是 inbox 或 full", 400)
            result = svc.sync.request_sync(None, scope=scope, force_reconcile=True)
            self._send_json(200, result)
            return
        if method == "GET" and path == "/api/sync/status":
            self._send_json(200, svc.sync.status())
            return
        m = re.fullmatch(r"/api/accounts/(\d+)", path)
        if m:
            account_id = int(m.group(1))
            if method == "PATCH":
                self._send_json(200, svc.update_account(account_id, self._read_json()))
                return
            if method == "DELETE":
                svc.delete_account(account_id)
                self._send_json(200, {"ok": True})
                return
        m = re.fullmatch(r"/api/accounts/(\d+)/sync", path)
        if m and method == "POST":
            body = self._read_json()
            scope = str(body.get("scope") or "inbox").strip().lower()
            if scope not in ("inbox", "full"):
                raise ApiError("同步范围只能是 inbox 或 full", 400)
            account_id = int(m.group(1))
            svc._account_row(account_id)
            result = svc.sync.request_sync(account_id, scope=scope, force_reconcile=True)
            self._send_json(200, result)
            return

        # ---- 邮件 ----
        if method == "GET" and path == "/api/attachments":
            params = {k: v[0] for k, v in qs.items() if v}
            self._send_json(200, svc.list_attachments(params))
            return
        if method == "GET" and path == "/api/attachments/tree":
            params = {k: v[0] for k, v in qs.items() if v}
            self._send_json(200, svc.attachment_tree(params))
            return
        if method == "POST" and path == "/api/attachments/zip":
            body = self._read_json()
            name, data = svc.get_attachments_zip_many(body.get("items"))
            self._send_bytes(200, data, "application/zip", {
                "Content-Disposition": self._content_disposition(name, "attachments.zip"),
                "Cache-Control": "private, no-store",
            })
            return
        if method == "GET" and path == "/api/messages":
            params = {k: v[0] for k, v in qs.items() if v}
            self._send_json(200, svc.list_messages(params))
            return
        if method == "POST" and path == "/api/messages/action":
            body = self._read_json()
            self._send_json(200, svc.bulk_action(
                body.get("ids"), str(body.get("action") or ""), scope=body.get("scope"),
                folder=body.get("folder"), label_id=body.get("label_id"),
            ))
            return
        if method == "POST" and path == "/api/messages/snooze":
            body = self._read_json()
            self._send_json(200, svc.snooze_messages(body.get("ids"), body.get("until")))
            return
        if method == "POST" and path == "/api/messages/unsnooze":
            body = self._read_json()
            self._send_json(200, svc.unsnooze_messages(body.get("ids")))
            return
        m = re.fullmatch(r"/api/messages/(\d+)", path)
        if m and method == "GET":
            raw_images = (qs.get("images") or [None])[0]
            images = None if raw_images is None else raw_images.lower() not in ("0", "false", "no")
            theme = (qs.get("theme") or ["light"])[0]
            compact = (qs.get("compact") or ["0"])[0].lower() in ("1", "true", "yes")
            self._send_json(200, svc.get_message(int(m.group(1)), images=images, theme=theme, compact=compact))
            return
        m = re.fullmatch(r"/api/messages/(\d+)/allow-images", path)
        if m and method == "POST":
            body = self._read_json()
            self._send_json(200, svc.set_sender_images_allowed(int(m.group(1)), body.get("allow", True)))
            return
        m = re.fullmatch(r"/api/messages/(\d+)/unsubscribe", path)
        if m and method == "POST":
            self._send_json(200, svc.unsubscribe_message(int(m.group(1)), self._read_json()))
            return
        m = re.fullmatch(r"/api/messages/(\d+)/translate", path)
        if m and method == "POST":
            self._send_json(200, svc.translate_message(int(m.group(1)), self._read_json()))
            return
        m = re.fullmatch(r"/api/messages/(\d+)/attachments/(\d+)", path)
        if m and method == "GET":
            message_id, idx = int(m.group(1)), int(m.group(2))
            inline = (qs.get("inline") or [""])[0].lower() in ("1", "true", "yes")
            if inline:
                filename, ctype, data = svc.get_attachment_inline(message_id, idx)
                self._send_bytes(200, data, ctype, {
                    "Content-Disposition": self._content_disposition(filename, "attachment", disposition="inline"),
                    "Cache-Control": "private, max-age=600",
                    "Vary": "Cookie",
                    "Cross-Origin-Resource-Policy": "same-origin",
                }, csp="default-src 'none'; sandbox")
                return
            filename, ctype, data = svc.get_attachment(message_id, idx)
            self._send_bytes(200, data, ctype, {
                "Content-Disposition": self._content_disposition(filename, "attachment"),
                "Cache-Control": "private, no-store",
            })
            return
        m = re.fullmatch(r"/api/messages/(\d+)/attachments\.zip", path)
        if m and method == "GET":
            name, data = svc.get_attachments_zip(int(m.group(1)))
            self._send_bytes(200, data, "application/zip", {
                "Content-Disposition": self._content_disposition(name, "attachments.zip"),
                "Cache-Control": "private, no-store",
            })
            return
        m = re.fullmatch(r"/api/messages/(\d+)/raw", path)
        if m and method == "GET":
            name, data = svc.get_raw_message(int(m.group(1)))
            self._send_bytes(200, data, "message/rfc822", {
                "Content-Disposition": self._content_disposition(name, "message.eml"),
                "Cache-Control": "private, no-store",
            })
            return
        m = re.fullmatch(r"/api/messages/(\d+)/print", path)
        if m and method == "GET":
            raw_images = (qs.get("images") or [None])[0]
            images = None if raw_images is None else raw_images.lower() not in ("0", "false", "no")
            theme = (qs.get("theme") or ["light"])[0]
            nonce = secrets.token_urlsafe(16)
            doc, allow = svc.print_document(int(m.group(1)), images, theme, nonce)
            img_src = "data: https: http:" if allow else "data:"
            csp = (
                f"default-src 'none'; img-src {img_src}; style-src 'unsafe-inline'; "
                f"script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            )
            self._send_bytes(200, doc.encode("utf-8"), "text/html; charset=utf-8", {
                "Cache-Control": "private, no-store",
            }, csp=csp)
            return

        # ---- 上传与发信 ----
        if method == "POST" and path == "/api/uploads":
            filename = (qs.get("filename") or [""])[0]
            ctype = (qs.get("type") or [""])[0]
            if not ctype:
                header_ct = (self.headers.get("Content-Type") or "").split(";")[0].strip()
                if header_ct and header_ct != "application/octet-stream":
                    ctype = header_ct
            data = self._read_raw(MAX_UPLOAD)
            self._send_json(201, svc.create_upload(filename, ctype, data))
            return
        m = re.fullmatch(r"/api/uploads/([a-f0-9]{32})", path)
        if m and method == "DELETE":
            svc.delete_upload(m.group(1))
            self._send_json(200, {"ok": True})
            return
        if method == "POST" and path == "/api/send":
            self._send_json(200, svc.send_message(self._read_json(limit=2_000_000)))
            return

        # ---- 偏好设置 ----
        if path == "/api/settings/preferences":
            if method == "GET":
                self._send_json(200, svc.preferences_public())
                return
            if method == "PUT":
                self._send_json(200, svc.update_preferences(self._read_json()))
                return
        if path == "/api/settings/translation":
            if method == "GET":
                self._send_json(200, svc.translation_status())
                return
            if method == "PUT":
                self._send_json(200, svc.save_translation_settings(self._read_json()))
                return

        # ---- OAuth 配置与发起 ----
        if path == "/api/settings/oauth":
            if method == "GET":
                self._send_json(200, svc.oauth.status(self._origin()))
                return
            if method == "PUT":
                body = self._read_json()
                for prov in ("google", "microsoft"):
                    keys = (f"{prov}_client_id", f"{prov}_client_secret", f"clear_{prov}_secret")
                    if any(k in body for k in keys):
                        cid = str(body.get(f"{prov}_client_id", svc.oauth.credentials(prov)[0]) or "").strip()
                        secret = body.get(f"{prov}_client_secret")
                        svc.oauth.save_credentials(
                            prov, cid, str(secret) if secret else None, bool(body.get(f"clear_{prov}_secret")),
                        )
                if "public_url" in body:
                    url = str(body.get("public_url") or "").strip().rstrip("/")
                    if url and not re.match(r"^https?://[^\s/]+(/[^\s]*)?$", url):
                        raise ApiError("回调基地址必须是 http(s) URL")
                    svc.oauth.set_public_url(url)
                self._send_json(200, svc.oauth.status(self._origin()))
                return
        m = re.fullmatch(r"/api/oauth/(google|microsoft)/start", path)
        if m and method == "POST":
            provider = m.group(1)
            body = self._read_json()
            if not svc.oauth.configured(provider):
                raise ApiError(f"尚未配置 {OAUTH_PROVIDERS[provider]['label']} OAuth 应用凭据，请先到设置中填写")
            redirect_uri = svc.oauth.redirect_uri(self._origin())
            state = svc.oauth.create_state(provider, auth.session_key(token))
            url = svc.oauth.build_auth_url(provider, redirect_uri, state, str(body.get("login_hint") or ""))
            self._send_json(200, {"url": url, "redirect_uri": redirect_uri})
            return

        raise ApiError("接口不存在", 404)

    def _send_json_with_cookie(self, status: int, payload: Any, token: str) -> None:
        body, compressed = self._json_body(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Accept-Encoding")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        if token:
            self._set_session_cookie(token)
        self._security_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _oauth_callback(self, qs: dict[str, list[str]], token: str) -> None:
        svc = self.app.service
        auth = self.app.auth

        def fail(message: str) -> None:
            self._redirect("/?oauth=error&message=" + urllib.parse.quote(message[:300]))

        if not auth.is_authenticated(token):
            fail("登录状态已失效，请重新登录后再授权")
            return
        if qs.get("error"):
            fail((qs.get("error_description") or qs.get("error") or ["授权被取消"])[0])
            return
        state = (qs.get("state") or [""])[0]
        code = (qs.get("code") or [""])[0]
        rec = svc.oauth.consume_state(state)
        if not rec or rec.get("session") != auth.session_key(token):
            fail("授权状态已失效，请返回设置重试")
            return
        provider = rec["provider"]
        redirect_uri = svc.oauth.redirect_uri(self._origin())
        try:
            tokens = svc.oauth.exchange_code(provider, code, redirect_uri)
            account = svc.create_oauth_account(provider, tokens)
            try:
                svc.sync.request_sync(int(account["id"]))
            except Exception:  # noqa: BLE001
                pass
            self._redirect("/?oauth=ok&account_id=" + str(account["id"]))
        except (OAuthError, ApiError, Exception) as exc:  # noqa: BLE001
            log.warning("oauth callback failed: %s", exc)
            fail(str(exc))


def create_server(config: Config, *, start_sync: bool = True) -> tuple[XMailHTTPServer, XMailApp]:
    app = XMailApp(config)
    server = XMailHTTPServer((config.host, int(config.port)), app)
    if start_sync:
        app.start_sync()
    return server, app
