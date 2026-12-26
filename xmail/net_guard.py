"""出站网络护栏（退订、推送、AI 共用）：SSRF 防护、固定 IP 连接、禁止代理/重定向。

内网目标默认全部拒绝；运维可通过环境变量显式放行：
- XMAIL_NET_ALLOW_HOSTS: 逗号分隔的精确域名，或以 "." 开头的后缀（如 .lan）
- XMAIL_NET_ALLOW_CIDRS: 逗号分隔的 CIDR 网段
"""
from __future__ import annotations

import http.client
import ipaddress
import os
import re
import socket
import ssl
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

DEFAULT_PORTS = {80, 443}
EXTRA_BLOCKED_V4 = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("255.255.255.255/32"),
)


class NetGuardError(ValueError):
    """目标被护栏拒绝或输入不合法。"""


class NetRequestError(Exception):
    """已通过护栏，但网络请求失败或响应无效。"""


@dataclass
class Target:
    url: str
    scheme: str
    host: str
    port: int
    ip: str
    path: str
    host_header: str


@dataclass
class NetResponse:
    status: int
    body: bytes
    headers: dict[str, str]
    host: str
    url: str


def _env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [item.strip().lower() for item in raw.split(",") if item.strip()]


def _host_explicitly_allowed(host: str) -> bool:
    for item in _env_list("XMAIL_NET_ALLOW_HOSTS"):
        if item.startswith(".") and host.endswith(item):
            return True
        if host == item:
            return True
    return False


def _ip_in_allowed_cidrs(ip: ipaddress._BaseAddress) -> bool:
    for item in _env_list("XMAIL_NET_ALLOW_CIDRS"):
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            continue
        if ip.version == net.version and ip in net:
            return True
    return False


def _ip_disallowed(ip: ipaddress._BaseAddress) -> bool:
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified
    ):
        return True
    if ip.version == 6 and ip.is_site_local:
        return True
    if ip.version == 4 and any(ip in net for net in EXTRA_BLOCKED_V4):
        return True
    return False


def _default_resolver(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise NetRequestError(f"无法解析主机：{exc}") from None
    out: list[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in out:
            out.append(addr)
    return out


def validate_url(
    url: str,
    *,
    require_https: bool = True,
    allowed_ports: set[int] | None = None,
    resolver: Callable[[str, int], list[str]] | None = None,
    require_explicit_allow: bool = False,
) -> Target:
    raw = str(url or "").strip()
    if not raw or any(ord(c) < 32 for c in raw) or len(raw) > 4000:
        raise NetGuardError("目标地址无效")
    try:
        parts = urlsplit(raw)
    except ValueError:
        raise NetGuardError("目标地址无效") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise NetGuardError("仅支持 http(s) 目标")
    if require_https and scheme != "https":
        raise NetGuardError("目标地址必须使用 HTTPS")
    if parts.username is not None or parts.password is not None:
        raise NetGuardError("目标地址不能包含用户名或密码")
    if not parts.hostname:
        raise NetGuardError("目标地址缺少主机名")
    host = parts.hostname.strip().rstrip(".").lower()
    if not host or any(c.isspace() for c in host):
        raise NetGuardError("目标主机名无效")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise NetGuardError("目标主机名无效") from None
    try:
        port = parts.port if parts.port is not None else (443 if scheme == "https" else 80)
    except ValueError:
        raise NetGuardError("目标端口无效") from None
    ports = allowed_ports if allowed_ports is not None else DEFAULT_PORTS
    if port not in ports:
        raise NetGuardError("目标端口不在允许范围内")
    if require_https and port != 443:
        raise NetGuardError("HTTPS 目标仅允许 443 端口")
    resolve = resolver or _default_resolver
    try:
        ipaddress.ip_address(host)
    except ValueError:
        addresses = resolve(host, port)
    else:
        # 字面 IP 直接校验，不交给解析器改写
        addresses = [host]
    if not addresses:
        raise NetRequestError("目标主机没有可用地址")
    host_allowed = _host_explicitly_allowed(host)
    parsed_ips: list[ipaddress._BaseAddress] = []
    for addr in addresses:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            raise NetGuardError("目标地址解析结果无效") from None
        if require_explicit_allow and not (host_allowed or _ip_in_allowed_cidrs(ip)):
            raise NetGuardError("目标地址未在允许列表中显式放行")
        if _ip_disallowed(ip) and not (host_allowed or _ip_in_allowed_cidrs(ip)):
            raise NetGuardError("目标地址不允许访问")
        parsed_ips.append(ip)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    host_display = f"[{host}]" if ":" in host else host
    host_header = host_display if port == (443 if scheme == "https" else 80) else f"{host_display}:{port}"
    return Target(
        url=raw, scheme=scheme, host=host, port=port, ip=str(parsed_ips[0]),
        path=path, host_header=host_header,
    )


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host: str, port: int, ip: str, timeout: float, context: ssl.SSLContext):
        super().__init__(host, port, timeout=timeout, context=context)
        self._pinned_ip = ip

    def connect(self) -> None:
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)


def _pinned_request(target: Target, method: str, headers: dict[str, str], body: bytes | None, timeout: float, max_bytes: int) -> NetResponse:
    conn: http.client.HTTPConnection
    if target.scheme == "https":
        context = ssl.create_default_context()
        conn = _PinnedHTTPS(target.host, target.port, target.ip, timeout, context)
    else:
        conn = _PinnedHTTP(target.host, target.port, target.ip, timeout)
    try:
        conn.request(method, target.path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise NetRequestError("响应内容过大")
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return NetResponse(
            status=int(resp.status), body=data, headers=resp_headers, host=target.host, url=target.url,
        )
    except (OSError, ssl.SSLError, http.client.HTTPException, UnicodeError) as exc:
        raise NetRequestError(f"网络请求失败：{exc}") from None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


_BLOCKED_HEADERS = {
    "host", "cookie", "authorization", "proxy-authorization", "content-length",
    "connection", "proxy-connection", "transfer-encoding", "te", "trailer", "upgrade",
}
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9a-zA-Z]+$")


def safe_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 10.0,
    max_bytes: int = 65536,
    resolver: Callable[[str, int], list[str]] | None = None,
    connector: Callable[[Target, str, dict[str, str], bytes | None, float], Any] | None = None,
    require_https: bool = True,
    allowed_ports: set[int] | None = None,
    require_explicit_allow: bool = False,
    allowed_methods: tuple[str, ...] = ("GET", "POST"),
    bearer_token: str | None = None,
) -> NetResponse:
    method = method.upper()
    if method not in allowed_methods:
        raise NetGuardError("不允许的请求方法")
    if body is not None and len(body) > max_bytes:
        raise NetGuardError("请求内容过大")
    token = ""
    if bearer_token is not None:
        token = str(bearer_token)
        if len(token) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in token):
            raise NetGuardError("认证令牌无效")
        try:
            token.encode("latin-1")
        except UnicodeEncodeError:
            raise NetGuardError("认证令牌只能包含 ASCII 字符") from None
    target = validate_url(
        url,
        require_https=require_https,
        allowed_ports=allowed_ports,
        resolver=resolver,
        require_explicit_allow=require_explicit_allow,
    )
    hdrs: dict[str, str] = {
        "User-Agent": "X-Mail/1.0",
        "Accept": "*/*",
        "Connection": "close",
        "Host": target.host_header,
    }
    for key, value in (headers or {}).items():
        name = str(key).strip()
        low = name.lower()
        if not low or low in _BLOCKED_HEADERS or not _HEADER_NAME_RE.match(name):
            continue
        hdrs[name] = " ".join(str(value).splitlines())[:2000]
    if token:
        hdrs["Authorization"] = "Bearer " + token
    if method in ("POST", "PUT", "PATCH"):
        hdrs["Content-Length"] = str(len(body or b""))
    if connector is not None:
        try:
            result = connector(target, method, hdrs, body, timeout)
        except (NetGuardError, NetRequestError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise NetRequestError(f"网络请求失败：{exc}") from None
        if isinstance(result, NetResponse):
            return result
        status, resp_body, resp_headers = result
        data = resp_body if isinstance(resp_body, bytes) else str(resp_body).encode("utf-8")
        if len(data) > max_bytes:
            raise NetRequestError("响应内容过大")
        return NetResponse(
            status=int(status), body=data,
            headers={str(k).lower(): str(v) for k, v in (resp_headers or {}).items()},
            host=target.host, url=target.url,
        )
    return _pinned_request(target, method, hdrs, body, timeout, max_bytes)
