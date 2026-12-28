"""邮件翻译客户端与文本分块：百度翻译 API 与自选 OpenAI / Anthropic 兼容平台。"""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
import secrets
import time
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import quote, urlencode, urlsplit

from . import net_guard

BAIDU_TRANSLATE_URL = "https://fanyi-api.baidu.com/api/trans/vip/translate"
MAX_CHUNK_CHARS = 2000
MAX_CHUNK_BYTES = 5500
MAX_BODY_CHARS = 20000
DEFAULT_PROVIDER = "baidu"
PROVIDER_LABELS: dict[str, str] = {
    "baidu": "百度翻译",
    "custom": "自选平台",
}
CUSTOM_PROTOCOLS: dict[str, str] = {
    "openai": "OpenAI 兼容",
    "anthropic": "Anthropic 兼容",
}
DEFAULT_CUSTOM_PROTOCOL = "openai"
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_MAX_TOKENS = 8192
_ENDPOINT_SUFFIXES = {
    "openai": "/chat/completions",
    "anthropic": "/messages",
}


def normalize_custom_protocol(value: Any, default: str = DEFAULT_CUSTOM_PROTOCOL) -> str:
    code = str(value or "").strip().lower()
    return code if code in CUSTOM_PROTOCOLS else default


def custom_protocol_label(code: Any) -> str:
    return CUSTOM_PROTOCOLS.get(
        normalize_custom_protocol(code), CUSTOM_PROTOCOLS[DEFAULT_CUSTOM_PROTOCOL]
    )


def custom_protocol_options() -> list[dict[str, str]]:
    return [{"id": key, "label": label} for key, label in CUSTOM_PROTOCOLS.items()]


def normalize_provider(value: Any, default: str = DEFAULT_PROVIDER) -> str:
    code = str(value or "").strip().lower()
    return code if code in PROVIDER_LABELS else default


def provider_label(code: Any) -> str:
    return PROVIDER_LABELS.get(normalize_provider(code), PROVIDER_LABELS[DEFAULT_PROVIDER])


def provider_options() -> list[dict[str, str]]:
    return [{"id": key, "label": label} for key, label in PROVIDER_LABELS.items()]

LANGUAGES: tuple[tuple[str, str], ...] = (
    ("zh", "简体中文"),
    ("cht", "繁体中文"),
    ("en", "英语"),
    ("jp", "日语"),
    ("kor", "韩语"),
    ("fra", "法语"),
    ("de", "德语"),
    ("spa", "西班牙语"),
    ("ru", "俄语"),
)
LANGUAGE_LABELS = dict(LANGUAGES)
DEFAULT_LANGUAGE = "zh"


def language_options() -> list[dict[str, str]]:
    return [{"code": code, "label": label} for code, label in LANGUAGES]


def language_label(code: str) -> str:
    return LANGUAGE_LABELS.get(str(code or "").strip().lower(), "")


def normalize_language(code: Any, default: str = DEFAULT_LANGUAGE) -> str:
    value = str(code or "").strip().lower()
    return value if value in LANGUAGE_LABELS else default


class TranslateError(Exception):
    def __init__(self, message: str, status: int = 502, code: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def _api_error(code: str, message: str) -> TranslateError:
    if code in ("52003", "54001", "90107"):
        return TranslateError("百度翻译凭据无效，请检查 APPID 与密钥", 400, "translation_auth")
    if code in ("54003", "54005"):
        return TranslateError("百度翻译访问频率受限，请稍后再试", 429, "translation_rate_limit")
    if code == "54004":
        return TranslateError("百度翻译账户余额不足", 502, "translation_quota")
    if code == "58000":
        return TranslateError("当前服务器 IP 不在百度翻译允许范围内", 400, "translation_ip")
    if code == "58001":
        return TranslateError("当前目标语言不受百度翻译支持", 400, "translation_language")
    if code == "58002":
        return TranslateError("百度翻译服务当前已关闭", 502, "translation_disabled")
    detail = message or code or "未知错误"
    return TranslateError(f"百度翻译失败：{detail}", 502, "translation_error")


def normalize_custom_endpoint(raw: str, protocol: str = DEFAULT_CUSTOM_PROTOCOL) -> str:
    """校验自选平台的兼容接口地址，并按协议补全标准请求路径。

    OpenAI 兼容补全 /v1/chat/completions，Anthropic 兼容补全 /v1/messages；
    若粘贴了另一种协议的完整路径，则替换为当前协议的路径。
    HTTPS 仍只允许默认 443 端口；HTTP 仅用于显式放行列表内的自建/内网网关，
    请求时由出站护栏强制校验，避免默认以明文发送 API Key。
    """
    protocol = str(protocol or DEFAULT_CUSTOM_PROTOCOL).strip().lower()
    if protocol not in CUSTOM_PROTOCOLS:
        raise TranslateError("不支持的接口协议", 400, "translation_config")
    value = str(raw or "").strip()
    if not value:
        raise TranslateError("请填写接口地址", 400, "translation_config")
    if len(value) > 500 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise TranslateError("接口地址无效", 400, "translation_config")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise TranslateError("接口地址无效", 400, "translation_config") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise TranslateError("接口地址必须使用 HTTP 或 HTTPS", 400, "translation_config")
    if parts.username is not None or parts.password is not None:
        raise TranslateError("接口地址不能包含用户名或密码", 400, "translation_config")
    if not parts.hostname:
        raise TranslateError("接口地址缺少主机名", 400, "translation_config")
    if scheme == "https" and port not in (None, 443):
        raise TranslateError("HTTPS 接口地址仅支持 443 端口", 400, "translation_config")
    if scheme == "http" and port is not None and not (1 <= port <= 65535):
        raise TranslateError("接口地址端口无效", 400, "translation_config")
    if parts.query or parts.fragment:
        raise TranslateError("接口地址不能包含查询参数或片段", 400, "translation_config")
    host = parts.hostname.strip().rstrip(".").lower()
    if not host or any(c.isspace() for c in host):
        raise TranslateError("接口地址主机名无效", 400, "translation_config")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise TranslateError("接口地址主机名无效", 400, "translation_config") from None
    path = (parts.path or "").rstrip("/")
    if protocol not in _ENDPOINT_SUFFIXES:
        if not path:
            path = "/"
        path = quote(path, safe="/%:@!$&'()*+,;=-._~")
        host_display = f"[{host}]" if ":" in host else host
        default_port = 443 if scheme == "https" else 80
        actual_port = port or default_port
        authority = host_display if actual_port == default_port else f"{host_display}:{actual_port}"
        return f"{scheme}://{authority}{path}"
    suffix = _ENDPOINT_SUFFIXES[protocol]
    other_suffix = next(
        value for key, value in _ENDPOINT_SUFFIXES.items() if key != protocol
    )
    if not path:
        path = "/v1" + suffix
    elif path.endswith(other_suffix):
        path = path[: -len(other_suffix)] + suffix
        if not path:
            path = "/v1" + suffix
    elif not path.endswith(suffix):
        path += suffix
    path = quote(path, safe="/%:@!$&'()*+,;=-._~")
    host_display = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    actual_port = port or default_port
    authority = host_display if actual_port == default_port else f"{host_display}:{actual_port}"
    return f"{scheme}://{authority}{path}"


def _openai_error(status: int, code: str, message: str) -> TranslateError:
    """自选平台错误映射，OpenAI 与 Anthropic 兼容接口共用。"""
    detail = " ".join(str(message or "").split())[:240]
    low = detail.lower()
    if status in (401, 403):
        return TranslateError("自选翻译平台凭据无效，请检查 API Key", 400, "translation_auth")
    if status == 429:
        return TranslateError("翻译平台访问频率受限或额度不足，请稍后再试", 429, "translation_rate_limit")
    if status == 404:
        return TranslateError("翻译平台接口或模型不存在，请检查接口地址与模型名称", 400, "translation_config")
    if status == 400 and any(word in low for word in ("quota", "balance", "insufficient", "余额", "额度")):
        return TranslateError("自选翻译平台额度不足", 502, "translation_quota")
    if detail:
        return TranslateError(f"自选翻译平台失败：{detail}", 502, "translation_error")
    return TranslateError(f"自选翻译平台返回 HTTP {status}", 502, "translation_http")


def chunk_text(
    text: str,
    max_chars: int = MAX_CHUNK_CHARS,
    max_bytes: int = MAX_CHUNK_BYTES,
) -> list[tuple[str, str]]:
    """把文本切为不超过单次上限的块，返回 (文本, 与下一块的连接符)。

    优先在换行、句末标点或空白处切分，避免在词中间截断；连接符用于还原
    原文的段落与空格结构。UTF-8 字节数也限制在较保守的范围内。
    """
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        return []
    max_chars = max(1, int(max_chars))
    max_bytes = max(4, int(max_bytes))
    chunks: list[tuple[str, str]] = []
    pos = 0
    length = len(text)
    while pos < length:
        end = pos
        chars = 0
        size = 0
        while end < length and chars < max_chars:
            step = len(text[end].encode("utf-8"))
            if size + step > max_bytes:
                break
            size += step
            chars += 1
            end += 1
        if end <= pos:
            end = min(length, pos + 1)
        if end >= length:
            chunks.append((text[pos:end], ""))
            break

        window = pos + max(1, (end - pos) // 2)
        cut = end
        sep = ""
        for idx in range(end, window, -1):
            if text[idx - 1] == "\n":
                cut = idx - 1
                sep = "\n"
                break
        if cut == end and sep == "":
            for idx in range(end, window, -1):
                if text[idx - 1] in "。！？!?；;":
                    cut = idx
                    sep = ""
                    break
        if cut == end and sep == "":
            for idx in range(end, window, -1):
                if text[idx - 1].isspace():
                    cut = idx - 1
                    sep = " "
                    break
        if cut <= pos:
            cut = end
            sep = ""
        chunks.append((text[pos:cut], sep))
        pos = cut + len(sep)
    return chunks


class BaiduTranslator:
    def __init__(
        self,
        app_id: str,
        key: str,
        target_lang: str = DEFAULT_LANGUAGE,
        *,
        resolver: Callable[[str, int], list[str]] | None = None,
        connector: Callable[..., Any] | None = None,
        timeout: float = 15.0,
        min_interval: float = 0.15,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.app_id = str(app_id or "").strip()
        self.key = str(key or "").strip()
        self.target_lang = normalize_language(target_lang)
        self.resolver = resolver
        self.connector = connector
        self.timeout = float(timeout)
        self.min_interval = max(0.0, float(min_interval))
        self.sleep = sleep
        self.monotonic = monotonic
        self._last_call: float | None = None
        self.usage_chars = 0
        self.usage_requests = 0

    def _throttle(self) -> None:
        if self.min_interval > 0 and self._last_call is not None:
            wait = self.min_interval - (float(self.monotonic()) - self._last_call)
            if wait > 0:
                self.sleep(wait)
        self._last_call = float(self.monotonic())

    def _request(self, text: str) -> list[str]:
        salt = secrets.token_hex(8)
        sign = hashlib.md5(
            f"{self.app_id}{text}{salt}{self.key}".encode("utf-8")
        ).hexdigest()
        body = urlencode({
            "q": text,
            "from": "auto",
            "to": self.target_lang,
            "appid": self.app_id,
            "salt": salt,
            "sign": sign,
        }).encode("utf-8")
        try:
            resp = net_guard.safe_request(
                "POST",
                BAIDU_TRANSLATE_URL,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                    "Accept": "application/json",
                },
                body=body,
                timeout=self.timeout,
                max_bytes=131072,
                resolver=self.resolver,
                connector=self.connector,
                require_https=True,
                allowed_ports={443},
                allowed_methods=("POST",),
            )
        except net_guard.NetGuardError as exc:
            raise TranslateError(f"翻译服务请求被拒绝：{exc}", 502, "translation_blocked") from None
        except net_guard.NetRequestError as exc:
            raise TranslateError(f"翻译服务请求失败：{exc}", 502, "translation_network") from None

        status = int(resp.status)
        if status == 429:
            raise TranslateError("百度翻译访问频率受限，请稍后再试", 429, "translation_rate_limit")
        if 300 <= status < 400:
            raise TranslateError("百度翻译返回重定向，未跟随", 502, "translation_redirect")
        if not (200 <= status < 300):
            raise TranslateError(f"百度翻译服务返回 HTTP {status}", 502, "translation_http")
        try:
            data = json.loads(resp.body.decode("utf-8"))
        except Exception:  # noqa: BLE001
            raise TranslateError("百度翻译响应格式错误", 502, "translation_response") from None
        if not isinstance(data, dict):
            raise TranslateError("百度翻译响应格式错误", 502, "translation_response")
        error_code = data.get("error_code")
        if error_code not in (None, "", "52000", 52000):
            raise _api_error(str(error_code), str(data.get("error_msg") or ""))
        results = data.get("trans_result")
        if not isinstance(results, list) or not results:
            raise TranslateError("百度翻译未返回结果", 502, "translation_empty")
        parts: list[str] = []
        for item in results:
            if not isinstance(item, dict):
                continue
            dst = item.get("dst")
            if dst is not None:
                parts.append(str(dst))
        if not parts:
            raise TranslateError("百度翻译未返回结果", 502, "translation_empty")
        self.usage_chars += len(text)
        self.usage_requests += 1
        return parts

    def _call(self, text: str) -> str:
        return "\n".join(self._request(text))

    def translate_lines(self, lines: list[str]) -> list[str]:
        """按行批量翻译：少量请求覆盖多个文本节点，结果与输入等长同序。"""
        values = [str(item or "") for item in lines]
        results = [""] * len(values)
        todo = [i for i, value in enumerate(values) if value.strip()]
        pos = 0
        while pos < len(todo):
            first = todo[pos]
            line = values[first]
            if (
                "\n" in line
                or "\r" in line
                or len(line) > MAX_CHUNK_CHARS
                or len(line.encode("utf-8")) > MAX_CHUNK_BYTES
            ):
                results[first] = self.translate(line)
                pos += 1
                continue
            batch: list[int] = []
            chars = 0
            size = 0
            cursor = pos
            while cursor < len(todo):
                idx = todo[cursor]
                item = values[idx]
                if (
                    "\n" in item
                    or "\r" in item
                    or len(item) > MAX_CHUNK_CHARS
                    or len(item.encode("utf-8")) > MAX_CHUNK_BYTES
                ):
                    break
                extra_chars = len(item) + (1 if batch else 0)
                extra_bytes = len(item.encode("utf-8")) + (1 if batch else 0)
                if batch and (chars + extra_chars > MAX_CHUNK_CHARS or size + extra_bytes > MAX_CHUNK_BYTES):
                    break
                batch.append(idx)
                chars += extra_chars
                size += extra_bytes
                cursor += 1
            if not batch:
                results[first] = self.translate(line)
                pos += 1
                continue
            self._throttle()
            parts = self._request("\n".join(values[idx] for idx in batch))
            if len(parts) == len(batch):
                for idx, dst in zip(batch, parts):
                    results[idx] = dst
            else:
                for idx in batch:
                    results[idx] = self.translate(values[idx])
            pos = cursor
        return results

    def translate(self, text: str) -> str:
        text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip():
            return ""
        output: list[str] = []
        for chunk, sep in chunk_text(text):
            if chunk.strip():
                self._throttle()
                output.append(self._call(chunk))
            else:
                output.append(chunk)
            output.append(sep)
        return "".join(output)


class _CompatibleTranslator:
    """自选兼容翻译平台的公共逻辑，默认实现 OpenAI 兼容请求。"""

    PROTOCOL = DEFAULT_CUSTOM_PROTOCOL

    def __init__(
        self,
        endpoint: str,
        api_key: str,
        model: str,
        target_lang: str = DEFAULT_LANGUAGE,
        *,
        resolver: Callable[[str, int], list[str]] | None = None,
        connector: Callable[..., Any] | None = None,
        timeout: float = 30.0,
        min_interval: float = 0.15,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.protocol = self.PROTOCOL
        self.endpoint = normalize_custom_endpoint(endpoint, self.protocol)
        self.api_key = str(api_key or "").strip()
        self.model = str(model or "").strip()
        if not self.model:
            raise TranslateError("请填写模型名称", 400, "translation_config")
        if len(self.model) > 128:
            raise TranslateError("模型名称过长", 400, "translation_config")
        if len(self.api_key) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in self.api_key):
            raise TranslateError("API Key 无效", 400, "translation_config")
        try:
            self.api_key.encode("latin-1")
        except UnicodeEncodeError:
            raise TranslateError("API Key 包含无效字符", 400, "translation_config") from None
        self.target_lang = normalize_language(target_lang)
        self.resolver = resolver
        self.connector = connector
        self.timeout = float(timeout)
        self.min_interval = max(0.0, float(min_interval))
        self.sleep = sleep
        self.monotonic = monotonic
        self._last_call: float | None = None
        self.usage_chars = 0
        self.usage_requests = 0

    @property
    def cache_identity(self) -> str:
        if self.protocol == DEFAULT_CUSTOM_PROTOCOL:
            return f"{self.endpoint}\0{self.model}"
        return f"{self.protocol}\0{self.endpoint}\0{self.model}"

    def _throttle(self) -> None:
        if self.min_interval > 0 and self._last_call is not None:
            wait = self.min_interval - (float(self.monotonic()) - self._last_call)
            if wait > 0:
                self.sleep(wait)
        self._last_call = float(self.monotonic())

    def _system_prompt(self, *, line_mode: bool) -> str:
        label = language_label(self.target_lang) or self.target_lang
        prompt = (
            f"You are a translation engine. Translate the user's text into {label}. "
            "Preserve line breaks, URLs, email addresses, numbers, and punctuation. "
            "Return only the translation without explanations or quotation marks."
        )
        if line_mode:
            prompt += (
                " The user input contains multiple lines. Translate each line independently, "
                "keep the same number of lines and order, and return only the translated lines."
            )
        return prompt

    @staticmethod
    def _content_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            return "".join(parts)
        return ""

    def _post(
        self,
        headers: dict[str, str],
        payload: dict[str, Any],
        *,
        bearer_token: str | None = None,
    ) -> net_guard.NetResponse:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        endpoint_parts = urlsplit(self.endpoint)
        is_https = endpoint_parts.scheme == "https"
        endpoint_port = endpoint_parts.port or (443 if is_https else 80)
        try:
            return net_guard.safe_request(
                "POST",
                self.endpoint,
                headers=headers,
                body=body,
                timeout=self.timeout,
                max_bytes=262144,
                resolver=self.resolver,
                connector=self.connector,
                require_https=is_https,
                allowed_ports={endpoint_port},
                require_explicit_allow=not is_https,
                allowed_methods=("POST",),
                bearer_token=bearer_token,
            )
        except net_guard.NetGuardError as exc:
            raise TranslateError(f"翻译服务请求被拒绝：{exc}", 502, "translation_blocked") from None
        except net_guard.NetRequestError as exc:
            raise TranslateError(f"翻译服务请求失败：{exc}", 502, "translation_network") from None

    def _read_response(self, resp: net_guard.NetResponse) -> dict[str, Any]:
        status = int(resp.status)
        if status in (401, 403):
            raise _openai_error(status, "", "")
        if status == 429:
            raise _openai_error(status, "", "")
        if 300 <= status < 400:
            raise TranslateError("翻译平台返回重定向，未跟随", 502, "translation_redirect")
        try:
            data = json.loads(resp.body.decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            if status >= 400:
                snippet = resp.body.decode("utf-8", "replace")[:240]
                raise _openai_error(status, "", snippet) from None
            raise TranslateError("自选翻译平台响应格式错误", 502, "translation_response") from None
        if not isinstance(data, dict):
            raise TranslateError("自选翻译平台响应格式错误", 502, "translation_response")
        error = data.get("error")
        if error:
            if isinstance(error, dict):
                err_msg = str(error.get("message") or error.get("code") or "")
                err_code = str(error.get("code") or "")
            else:
                err_msg = str(error)
                err_code = ""
            raise _openai_error(status if status >= 400 else 502, err_code, err_msg)
        if status >= 400:
            raise _openai_error(status, "", str(data.get("message") or ""))
        return data

    def _request(self, text: str, *, line_mode: bool = False) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self._system_prompt(line_mode=line_mode)},
                {"role": "user", "content": text},
            ],
            "stream": False,
        }
        resp = self._post(
            {
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
            },
            payload,
            bearer_token=self.api_key or None,
        )
        data = self._read_response(resp)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise TranslateError("自选翻译平台未返回结果", 502, "translation_empty")
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        output = self._content_text(message.get("content"))
        if not output and isinstance(first.get("text"), str):
            output = first["text"]
        output = output.strip()
        if not output:
            raise TranslateError("自选翻译平台未返回结果", 502, "translation_empty")
        self.usage_chars += len(text)
        self.usage_requests += 1
        return output

    def translate(self, text: str) -> str:
        text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip():
            return ""
        output: list[str] = []
        for chunk, sep in chunk_text(text):
            if chunk.strip():
                self._throttle()
                output.append(self._request(chunk))
            else:
                output.append(chunk)
            output.append(sep)
        return "".join(output)

    def translate_lines(self, lines: list[str]) -> list[str]:
        values = [str(item or "") for item in lines]
        results = [""] * len(values)
        todo = [i for i, value in enumerate(values) if value.strip()]
        pos = 0
        while pos < len(todo):
            first = todo[pos]
            line = values[first]
            if (
                "\n" in line
                or "\r" in line
                or len(line) > MAX_CHUNK_CHARS
                or len(line.encode("utf-8")) > MAX_CHUNK_BYTES
            ):
                results[first] = self.translate(line)
                pos += 1
                continue
            batch: list[int] = []
            chars = 0
            size = 0
            cursor = pos
            while cursor < len(todo):
                idx = todo[cursor]
                item = values[idx]
                if (
                    "\n" in item
                    or "\r" in item
                    or len(item) > MAX_CHUNK_CHARS
                    or len(item.encode("utf-8")) > MAX_CHUNK_BYTES
                ):
                    break
                extra_chars = len(item) + (1 if batch else 0)
                extra_bytes = len(item.encode("utf-8")) + (1 if batch else 0)
                if batch and (chars + extra_chars > MAX_CHUNK_CHARS or size + extra_bytes > MAX_CHUNK_BYTES):
                    break
                batch.append(idx)
                chars += extra_chars
                size += extra_bytes
                cursor += 1
            if not batch:
                results[first] = self.translate(line)
                pos += 1
                continue
            if len(batch) == 1:
                results[batch[0]] = self.translate(values[batch[0]])
                pos = cursor
                continue
            self._throttle()
            translated = self._request("\n".join(values[idx] for idx in batch), line_mode=True)
            parts = [part.strip() for part in translated.split("\n")]
            if len(parts) == len(batch) and all(parts):
                for idx, dst in zip(batch, parts):
                    results[idx] = dst
            else:
                for idx in batch:
                    results[idx] = self.translate(values[idx])
            pos = cursor
        return results


class OpenAICompatibleTranslator(_CompatibleTranslator):
    """通过 OpenAI 兼容的聊天补全接口调用自选翻译平台。"""

    PROTOCOL = "openai"


class AnthropicCompatibleTranslator(_CompatibleTranslator):
    """通过 Anthropic Messages 兼容接口调用自选翻译平台。"""

    PROTOCOL = "anthropic"

    def _request(self, text: str, *, line_mode: bool = False) -> str:
        payload = {
            "model": self.model,
            "max_tokens": ANTHROPIC_MAX_TOKENS,
            "system": self._system_prompt(line_mode=line_mode),
            "messages": [{"role": "user", "content": text}],
        }
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "anthropic-version": ANTHROPIC_VERSION,
        }
        if self.api_key:
            headers["x-api-key"] = self.api_key
        resp = self._post(headers, payload)
        data = self._read_response(resp)
        content = data.get("content")
        output = ""
        if isinstance(content, str):
            output = content.strip()
        elif isinstance(content, list):
            parts: list[str] = []
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and item.get("type") in (None, "text"):
                    value = item.get("text")
                    if isinstance(value, str):
                        parts.append(value)
            output = "".join(parts).strip()
        if not output:
            if str(data.get("stop_reason") or "") == "refusal":
                raise TranslateError("翻译平台拒绝翻译该内容", 502, "translation_refused")
            raise TranslateError("自选翻译平台未返回结果", 502, "translation_empty")
        self.usage_chars += len(text)
        self.usage_requests += 1
        return output


# ---------- HTML 文本节点翻译（保留排版、链接与图片） ----------
_HTML_SKIP_TAGS = {"style", "script", "noscript", "title", "pre", "code", "svg", "textarea", "template"}
_HTML_RAW_SKIP_TAGS = {"style", "script"}
_HTML_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param",
    "source", "track", "wbr",
}
_URL_ONLY_RE = re.compile(r"(?i)^(?:https?://|www\.)[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$")
_EMAIL_ONLY_RE = re.compile(
    r"(?i)^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"
)


class _HTMLSegmenter(HTMLParser):
    """把 HTML 拆成原样标签/跳过内容与待翻译文本节点。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tokens: list[tuple[str, Any]] = []
        self._skip_root = ""
        self._skip_depth = 0

    def _raw(self, text: str) -> None:
        if text:
            self.tokens.append(("raw", text))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = (tag or "").lower()
        raw = self.get_starttag_text() or f"<{name}>"
        self._raw(raw)
        void = name in _HTML_VOID_TAGS or raw.rstrip().endswith("/>")
        if self._skip_depth:
            if name == self._skip_root and not void:
                self._skip_depth += 1
            return
        if name in _HTML_SKIP_TAGS and not void:
            self._skip_root = name
            self._skip_depth = 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = (tag or "").lower()
        raw = self.get_starttag_text() or f"<{name} />"
        self._raw(raw)

    def handle_endtag(self, tag: str) -> None:
        name = (tag or "").lower()
        self._raw(f"</{name}>")
        if self._skip_depth and name == self._skip_root:
            self._skip_depth -= 1
            if self._skip_depth == 0:
                self._skip_root = ""

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._skip_depth:
            if self._skip_root in _HTML_RAW_SKIP_TAGS:
                self._raw(data)
            else:
                self._raw(html_lib.escape(data, quote=False))
            return
        self.tokens.append(("text", data))

    def handle_entityref(self, name: str) -> None:
        if self._skip_depth:
            self._raw("&" + name + ";")
        else:
            self.tokens.append(("text", "&" + name + ";"))

    def handle_charref(self, name: str) -> None:
        if self._skip_depth:
            self._raw("&#" + name + ";")
        else:
            self.tokens.append(("text", "&#" + name + ";"))

    def handle_comment(self, data: str) -> None:
        self._raw("<!--" + data + "-->")

    def handle_decl(self, decl: str) -> None:
        self._raw("<!" + decl + ">")

    def handle_pi(self, data: str) -> None:
        self._raw("<?" + data + ">")


def _should_translate(core: str) -> bool:
    if not core or not any(ch.isalpha() for ch in core):
        return False
    if _URL_ONLY_RE.match(core) or _EMAIL_ONLY_RE.match(core):
        return False
    return True


def translate_html(
    translator: BaiduTranslator | OpenAICompatibleTranslator | AnthropicCompatibleTranslator,
    html_text: str,
    max_chars: int | None = None,
) -> tuple[str, bool]:
    """翻译 HTML 文本节点并保留标签、样式、链接与图片。

    返回 (译后 HTML, 是否因正文上限截断)。相同文本节点只发送一次；批量按行请求。
    """
    source = str(html_text or "")
    if not source.strip():
        return source, False
    budget = MAX_BODY_CHARS if max_chars is None else max(0, int(max_chars))
    segmenter = _HTMLSegmenter()
    try:
        segmenter.feed(source)
        segmenter.close()
    except Exception:  # noqa: BLE001
        return source, False

    tokens: list[tuple[Any, ...]] = []
    keys: list[str] = []
    key_to_index: dict[str, int] = {}
    remaining = budget
    truncated = False

    for kind, payload in segmenter.tokens:
        if kind == "raw":
            tokens.append(("raw", payload))
            continue
        data = str(payload or "")
        stripped = data.strip()
        if not stripped:
            tokens.append(("raw", html_lib.escape(data, quote=False)))
            continue
        left = data.lstrip()
        lead_len = len(data) - len(left)
        lead = data[:lead_len]
        trimmed_right = left.rstrip()
        trail = left[len(trimmed_right):]
        core = trimmed_right.replace("\r\n", "\n").replace("\r", "\n")
        if not _should_translate(core):
            tokens.append(("raw", html_lib.escape(data, quote=False)))
            continue
        existing = key_to_index.get(core)
        if existing is not None:
            tokens.append(("tr", lead, existing, trail))
            continue
        if remaining <= 0:
            truncated = True
            tokens.append(("raw", html_lib.escape(data, quote=False)))
            continue
        if len(core) > remaining:
            prefix = core[:remaining]
            suffix = core[len(prefix):]
            idx = len(keys)
            keys.append(prefix)
            tokens.append(("partial", lead, idx, suffix, trail))
            remaining = 0
            truncated = True
            continue
        idx = len(keys)
        keys.append(core)
        key_to_index[core] = idx
        remaining -= len(core)
        tokens.append(("tr", lead, idx, trail))

    translations = translator.translate_lines(keys) if keys else []
    if len(translations) != len(keys):
        translations = list(translations) + [""] * (len(keys) - len(translations))

    out: list[str] = []
    for token in tokens:
        if token[0] == "raw":
            out.append(str(token[1]))
        elif token[0] == "tr":
            _, lead, idx, trail = token
            dst = translations[idx].strip() or keys[idx]
            out.append(str(lead) + html_lib.escape(dst, quote=False) + str(trail))
        else:
            _, lead, idx, suffix, trail = token
            dst = translations[idx].strip() or keys[idx]
            out.append(
                str(lead) + html_lib.escape(dst, quote=False)
                + html_lib.escape(str(suffix), quote=False) + str(trail)
            )
    return "".join(out), truncated

def register_builtin_translation_providers() -> None:
    """注册内置翻译协议（openai/anthropic）与平台（baidu/custom）。

    重复调用幂等（已注册同名项时覆盖回内置定义），保证字典顺序与历史完全一致。
    """
    from . import translate_registry as reg

    def _openai_client(svc, url, key, model, target_lang, protocol):
        return OpenAICompatibleTranslator(
            url, key, model, target_lang,
            resolver=svc.net_resolver, connector=svc.net_connector, timeout=30.0,
            min_interval=svc.translate_interval, sleep=svc.translate_sleep,
        )

    def _anthropic_client(svc, url, key, model, target_lang, protocol):
        return AnthropicCompatibleTranslator(
            url, key, model, target_lang,
            resolver=svc.net_resolver, connector=svc.net_connector, timeout=30.0,
            min_interval=svc.translate_interval, sleep=svc.translate_sleep,
        )

    # 顺序必须保持 openai 在前、anthropic 在后（CUSTOM_PROTOCOLS 顺序被测试精确断言）。
    reg.register_protocol(
        reg.ProtocolSpec("openai", "OpenAI 兼容", _openai_client, "/chat/completions"), replace=True
    )
    reg.register_protocol(
        reg.ProtocolSpec("anthropic", "Anthropic 兼容", _anthropic_client, "/messages"), replace=True
    )

    from .domains.translation import (
        _builtin_baidu_client,
        _builtin_custom_client,
        _builtin_entry_builder,
        _builtin_saver,
        _builtin_top_status,
    )

    baidu_fields = (
        reg.FieldSpec(
            name="app_id", label="APPID", input_type="text", dom_id="translation-app-id",
            placeholder="例如 2026122600...", env_flag="app_id_from_env", env_var="XMAIL_BAIDU_APP_ID",
        ),
        reg.FieldSpec(
            name="key", label="密钥", input_type="password", dom_id="translation-key",
            clear_dom_id="translation-clear-key", placeholder="填写百度翻译密钥",
            env_flag="key_from_env", env_var="XMAIL_BAIDU_KEY",
        ),
    )
    custom_fields = (
        reg.FieldSpec(
            name="base_url", label="接口地址", input_type="text", dom_id="translation-base-url",
            placeholder="https://api.deepseek.com/v1 或 https://api.anthropic.com",
            env_flag="base_url_from_env", env_var="XMAIL_TRANSLATE_API_URL",
        ),
        reg.FieldSpec(
            name="model", label="模型", input_type="text", dom_id="translation-model",
            placeholder="deepseek-chat / claude-opus-5-5",
            env_flag="model_from_env", env_var="XMAIL_TRANSLATE_MODEL",
        ),
        reg.FieldSpec(
            name="key", label="API Key", input_type="password", dom_id="translation-custom-key",
            clear_dom_id="translation-clear-key-custom", placeholder="可选 · 填写 API Key",
            env_flag="key_from_env", env_var="XMAIL_TRANSLATE_API_KEY",
            dead_env_flag="base_url_from_env",
        ),
    )
    # 顺序必须保持 baidu 在前、custom 在后（PROVIDER_LABELS 顺序被测试精确断言）。
    reg.register_provider(
        reg.ProviderSpec(
            id="baidu",
            label="百度翻译",
            help="在百度翻译开放平台创建「通用文本翻译」应用后，填写 APPID 与密钥。密钥加密保存，保存后不再回显。",
            section_title="百度翻译",
            fields=baidu_fields,
            cache_hash_extra=False,
            entry_builder=_builtin_entry_builder("baidu"),
            saver=_builtin_saver("baidu"),
            client_factory=_builtin_baidu_client,
            quota_fn=None,
        ),
        replace=True,
    )
    reg.register_provider(
        reg.ProviderSpec(
            id="custom",
            label="自选平台",
            help=(
                "填写任意 OpenAI 或 Anthropic 兼容翻译接口，例如 DeepSeek、通义千问兼容模式、硅基流动、"
                "Anthropic 官方 API 或自建网关。OpenAI 兼容自动补全 /v1/chat/completions 并使用 Bearer 鉴权；"
                "Anthropic 兼容自动补全 /v1/messages 并使用 x-api-key 与 anthropic-version 请求头。"
                "公网接口建议使用 HTTPS 443；使用 HTTP 接口需由运维通过 XMAIL_NET_ALLOW_HOSTS / "
                "XMAIL_NET_ALLOW_CIDRS 显式放行并填写端口（API Key 将明文传输，仅建议可信内网）。"
                "密钥可留空用于无鉴权网关，加密保存且不再回显。"
            ),
            section_title="自选平台（OpenAI / Anthropic 兼容）",
            fields=custom_fields,
            has_protocol_select=True,
            cache_hash_extra=True,
            entry_builder=_builtin_entry_builder("custom"),
            saver=_builtin_saver("custom"),
            client_factory=_builtin_custom_client,
            quota_fn=None,
            top_status=_builtin_top_status,
        ),
        replace=True,
    )


register_builtin_translation_providers()
