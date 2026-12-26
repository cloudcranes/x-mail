"""百度通用文本翻译 API 客户端与文本分块（供邮件翻译使用）。"""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
import secrets
import time
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import urlencode

from . import net_guard

BAIDU_TRANSLATE_URL = "https://fanyi-api.baidu.com/api/trans/vip/translate"
MAX_CHUNK_CHARS = 2000
MAX_CHUNK_BYTES = 5500
MAX_BODY_CHARS = 20000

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


def chunk_text(
    text: str,
    max_chars: int = MAX_CHUNK_CHARS,
    max_bytes: int = MAX_CHUNK_BYTES,
) -> list[tuple[str, str]]:
    """把文本切为不超过百度翻译单次上限的块，返回 (文本, 与下一块的连接符)。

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


def translate_html(translator: BaiduTranslator, html_text: str, max_chars: int | None = None) -> tuple[str, bool]:
    """翻译 HTML 文本节点并保留标签、样式、链接与图片。

    返回 (译后 HTML, 是否因正文上限截断)。相同文本节点只发送一次；批量按行请求百度。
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
