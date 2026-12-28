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
from .api import build_router
from .imap_client import MailError
from .oauth import OAuthError
from .router import Ctx
from .service import ApiError, MailService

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
        self.router = build_router()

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
        self._drain_unread_body()
        # 客户端要求关闭连接时明确回应，避免连接池复用已被服务端关闭的套接字
        if getattr(self, "close_connection", False) and not getattr(self, "_has_connection_header", False):
            self.send_header("Connection", "close")
        self._has_connection_header = False
        super().end_headers()

    # ---------- HTTP 方法 ----------
    def handle_one_request(self) -> None:
        self._body_bytes_read = 0
        self._body_drained = False
        super().handle_one_request()

    def _drain_unread_body(self) -> None:
        # 早退响应（401/403/404 或解析异常）可能未读请求体：残留字节会被 HTTP/1.1 keep-alive
        # 当成下一个请求的请求行（报 501 Unsupported method ('{...}POST')）。
        if getattr(self, "_body_drained", True):
            return
        self._body_drained = True
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        raw_len = self.headers.get("Content-Length")
        if te and te != "identity":
            self.close_connection = True
            return
        if raw_len is None:
            return
        try:
            length = int(raw_len)
        except ValueError:
            self.close_connection = True
            return
        if length < 0:
            self.close_connection = True
            return
        remaining = length - int(getattr(self, "_body_bytes_read", 0))
        if remaining <= 0:
            return
        if remaining > 65536:
            self.close_connection = True
            return
        # 小请求体：限时读取排空以保留 keep-alive；超时或 EOF 未读满则关闭连接
        sock = getattr(self, "connection", None)
        old_timeout = sock.gettimeout() if sock is not None else None
        if sock is not None:
            try:
                sock.settimeout(1.0)
            except OSError:
                pass
        try:
            left = remaining
            while left > 0:
                chunk = self.rfile.read(min(65536, left))
                if not chunk:
                    self.close_connection = True
                    break
                left -= len(chunk)
        except (OSError, ValueError):
            self.close_connection = True
        finally:
            if sock is not None:
                try:
                    sock.settimeout(old_timeout)
                except OSError:
                    pass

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
        self._body_bytes_read = int(getattr(self, "_body_bytes_read", 0)) + len(raw)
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
        self._body_bytes_read = int(getattr(self, "_body_bytes_read", 0)) + len(data)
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
        ctx = Ctx(self, qs)
        if not self.app.router.dispatch(ctx, method, path, self._cookie_token()):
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

def create_server(config: Config, *, start_sync: bool = True) -> tuple[XMailHTTPServer, XMailApp]:
    app = XMailApp(config)
    server = XMailHTTPServer((config.host, int(config.port)), app)
    if start_sync:
        app.start_sync()
    return server, app
