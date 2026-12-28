"""邮件解析、HTML 清洗、正文文档渲染。"""
from __future__ import annotations

import base64
import email
import email.policy
import email.utils
import hashlib
import html as html_lib
import re
import time
import unicodedata
from datetime import timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlsplit

from .classifier import classify

TRANSPARENT_GIF = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"

ATTACHMENT_KINDS = ("image", "document", "archive", "media", "other")
THUMBNAIL_MAX_BYTES = 10 * 1024 * 1024
_IMAGE_EXTS = {
    "jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "ico", "tif", "tiff",
    "heic", "heif", "avif",
}
_DOCUMENT_EXTS = {
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv", "tsv",
    "md", "markdown", "rtf", "odt", "ods", "odp", "json", "xml", "log",
}
_ARCHIVE_EXTS = {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz", "zst"}
_MEDIA_EXTS = {
    "mp3", "wav", "flac", "aac", "ogg", "m4a", "opus", "wma",
    "mp4", "mov", "avi", "mkv", "webm", "m4v", "3gp",
}
_DOCUMENT_MIMES = {
    "application/pdf", "application/msword", "application/rtf",
    "application/json", "application/xml", "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.spreadsheet", "application/vnd.oasis.opendocument.presentation",
}
_ARCHIVE_MIMES = {
    "application/zip", "application/x-zip-compressed", "application/x-rar-compressed",
    "application/vnd.rar", "application/x-7z-compressed", "application/x-tar",
    "application/gzip", "application/x-gzip", "application/x-bzip2", "application/x-xz",
    "application/x-compressed",
}
_SAFE_THUMB_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_SAFE_THUMB_EXTS = {"png", "jpg", "jpeg", "gif", "webp"}

ALLOWED_TAGS = {
    "a", "abbr", "address", "article", "aside", "b", "bdi", "bdo", "big", "blockquote", "br",
    "caption", "center", "cite", "code", "col", "colgroup", "dd", "del", "details", "dfn", "div",
    "dl", "dt", "em", "figcaption", "figure", "font", "footer", "h1", "h2", "h3", "h4", "h5", "h6",
    "header", "hr", "i", "img", "ins", "kbd", "li", "main", "mark", "nav", "ol", "p", "pre", "q",
    "s", "samp", "section", "small", "span", "strike", "strong", "sub", "summary", "sup", "table",
    "tbody", "td", "tfoot", "th", "thead", "time", "tr", "tt", "u", "ul", "var", "wbr",
}
VOID_TAGS = {"br", "col", "hr", "img", "wbr"}
HTML_VOID_TAGS = VOID_TAGS | {"meta", "link", "base", "input", "area", "param", "source", "track", "embed"}
TRANSPARENT_TAGS = {"html", "body", "head"}
SKIP_CONTENT = {
    "script", "iframe", "frame", "frameset", "object", "embed", "applet", "svg", "math",
    "template", "noscript", "title", "meta", "link", "base", "form", "input", "button", "select",
    "textarea", "option", "optgroup", "video", "audio", "source", "track", "canvas", "map", "area",
    "param", "dialog", "slot",
}
GLOBAL_ATTRS = {"style", "class", "dir", "lang", "title", "align"}
TAG_ATTRS: dict[str, set[str]] = {
    "a": {"href", "name", "rel", "target"},
    "img": {"src", "alt", "width", "height", "border"},
    "table": {"width", "height", "border", "cellpadding", "cellspacing", "bgcolor", "summary"},
    "td": {"width", "height", "colspan", "rowspan", "valign", "bgcolor", "nowrap"},
    "th": {"width", "height", "colspan", "rowspan", "valign", "bgcolor", "nowrap", "scope"},
    "tr": {"valign", "bgcolor", "height"},
    "font": {"color", "face", "size"},
    "ol": {"start", "type", "reversed"},
    "li": {"value"},
    "time": {"datetime"},
    "details": {"open"},
    "col": {"span", "width"},
    "colgroup": {"span", "width"},
    "blockquote": {"cite"},
    "q": {"cite"},
}
MAX_HTML = 1_500_000
MAX_INLINE_IMAGE = 1_500_000
MAX_BODY_TEXT = 300_000


_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def _clean_text(value: str) -> str:
    """替换非 UTF-8 原始头字节解码产生的代理字符，避免 SQLite 写入失败。"""
    return _SURROGATE_RE.sub("�", value or "")


def collapse(text: str) -> str:
    return re.sub(r"\s+", " ", _clean_text(text)).strip()


def normalize_mid(value: str) -> str:
    value = (value or "").strip()
    value = re.sub(r"[\r\n]+", " ", value)
    if value.startswith("<") and value.endswith(">"):
        value = value[1:-1].strip()
    return value[:500]


_SUBJECT_PREFIX_RE = re.compile(
    r"^\s*(?:(?:re|fw|fwd)\s*(?:\[\d+\])?|(?:回复|答复|转发)\s*(?:\[\d+\])?)\s*[:：]\s*",
    re.IGNORECASE,
)
_EMPTY_SUBJECTS = {"", "无主题", "(no subject)", "no subject", "(无主题)"}


def normalize_subject(subject: str) -> str:
    """规范化主题用于会话聚合：剥离开头的 Re:/Fwd:/回复：等前缀并统一大小写空白。"""
    text = unicodedata.normalize("NFKC", subject or "")
    while True:
        stripped = _SUBJECT_PREFIX_RE.sub("", text, count=1)
        if stripped == text:
            break
        text = stripped
    return collapse(text).casefold()


def thread_key_for(
    account_id: int,
    subject: str,
    message_id: str = "",
    date_ts: int = 0,
    sender_email: str = "",
) -> str:
    norm = normalize_subject(subject)
    if norm and norm not in _EMPTY_SUBJECTS:
        basis = "subj:" + norm
    elif message_id:
        basis = "mid:" + message_id.strip().lower()
    else:
        basis = f"meta:{(sender_email or '').strip().lower()}|{int(date_ts or 0)}|{(subject or '').strip()}"
    return hashlib.sha1(f"{int(account_id)}\0{basis}".encode("utf-8")).hexdigest()[:24]


def parse_msg_ids(value: str) -> str:
    ids = re.findall(r"<([^<>]+)>", value or "")
    if not ids:
        ids = [t for t in re.split(r"[\s,]+", (value or "").strip()) if "@" in t]
    cleaned = [normalize_mid(x) for x in ids if normalize_mid(x)]
    return " ".join(cleaned[:30])


def parse_unsubscribe_headers(list_unsubscribe: str, list_unsubscribe_post: str = "") -> dict[str, Any]:
    """解析 List-Unsubscribe / List-Unsubscribe-Post。

    只解析并保存；任何网络请求都必须由用户显式触发。
    """
    header = _clean_text(list_unsubscribe or "")[:4000]
    raw_urls: list[str] = []
    for item in re.findall(r"<([^<>]+)>", header):
        item = item.strip()
        if item:
            raw_urls.append(item)
    if not raw_urls:
        for part in re.split(r"\s*,\s*", header):
            part = part.strip().strip("<>")
            if part.lower().startswith(("http://", "https://", "mailto:")):
                raw_urls.append(part)
    mailto: list[dict[str, str]] = []
    links: list[str] = []
    seen: set[str] = set()
    for raw in raw_urls[:20]:
        if raw in seen:
            continue
        seen.add(raw)
        low = raw.lower()
        if low.startswith("mailto:"):
            try:
                parts = urlsplit(raw)
                addr = unquote(parts.path or "").strip().split("?")[0]
            except ValueError:
                addr = ""
            if addr and "@" in addr:
                mailto.append({"url": raw[:2000], "address": addr[:320]})
            continue
        try:
            parts = urlsplit(raw)
        except ValueError:
            continue
        if parts.scheme.lower() in ("http", "https") and parts.netloc:
            links.append(raw[:2000])
    post = _clean_text(list_unsubscribe_post or "")
    one_click = bool(re.fullmatch(r"list-unsubscribe\s*=\s*one-click", collapse(post), re.I))
    https_links = [u for u in links if u.lower().startswith("https://")]
    return {
        "mailto": mailto,
        "links": links[:10],
        "one_click": bool(one_click and https_links),
        "one_click_url": https_links[0] if (one_click and https_links) else "",
    }


def sanitize_css(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css or "", flags=re.S)
    css = css.replace("\\", "")
    css = re.sub(r"(?is)@import\b[^;]*;?", "", css)
    css = re.sub(r"(?is)@font-face\s*\{[^}]*\}", "", css)
    css = re.sub(r"(?is)@charset\b[^;]*;?", "", css)
    css = re.sub(r"(?is)url\s*\([^)]*\)", "none", css)
    css = re.sub(r"(?is)(?:-webkit-)?image-set\s*\([^)]*\)", "none", css)
    css = re.sub(r"(?is)expression\s*\([^)]*\)", "none", css)
    css = re.sub(r"(?i)javascript\s*:", "", css)
    css = re.sub(r"(?i)behavior\s*:[^;}]*;?", "", css)
    css = re.sub(r"(?i)-moz-binding\s*:[^;}]*;?", "", css)
    return css.strip()


def _safe_style(value: str) -> str:
    if not value:
        return ""
    if "\\" in value:
        return ""
    cleaned = sanitize_css(value)
    low = cleaned.lower()
    for bad in ("url(", "image-set(", "expression", "javascript:", "@import", "behavior", "-moz-binding"):
        if bad in low:
            return ""
    return cleaned


def _safe_href(value: str) -> str:
    value = (value or "").strip()
    if not value or any(ord(c) < 32 for c in value):
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme in ("http", "https"):
        return value if parts.netloc else ""
    if scheme in ("mailto", "tel"):
        return value
    return ""


def _safe_img_src(value: str, inline_images: dict[str, str]) -> tuple[str, str]:
    """返回 (类型, 值)：类型为 data / remote / cid / ''。"""
    value = (value or "").strip()
    if not value:
        return "", ""
    low = value.lower()
    if low.startswith("cid:"):
        key = unquote(value[4:]).strip().strip("<>").lower()
        data = inline_images.get(key, "")
        return ("data", data) if data else ("", "")
    if low.startswith("data:"):
        m = re.match(r"^data:image/(png|jpe?g|gif|webp);base64,([A-Za-z0-9+/=\s]+)$", value, re.I)
        if m and len(value) <= MAX_INLINE_IMAGE * 1.4:
            return "data", re.sub(r"\s+", "", value)
        return "", ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return "", ""
    if parts.scheme.lower() in ("http", "https") and parts.netloc:
        return "remote", value
    return "", ""


class _Sanitizer(HTMLParser):
    def __init__(self, inline_images: dict[str, str]):
        super().__init__(convert_charrefs=True)
        self.inline_images = inline_images
        self.blocked: list[str] = []
        self.allowed: list[str] = []
        self.skip_tag: str | None = None
        self.skip_depth = 0
        self.in_style = 0
        self.style_buf: list[str] = []

    def _emit(self, text: str) -> None:
        self.blocked.append(text)
        self.allowed.append(text)

    def _attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        allowed = GLOBAL_ATTRS | TAG_ATTRS.get(tag, set())
        out: dict[str, str] = {}
        for name, value in attrs:
            name = (name or "").lower()
            if name not in allowed or value is None:
                continue
            if name == "style":
                cleaned = _safe_style(value)
                if cleaned:
                    out["style"] = cleaned
            elif name in ("width", "height", "border", "cellpadding", "cellspacing", "colspan", "rowspan", "span", "start", "value", "size"):
                v = value.strip()
                if re.fullmatch(r"-?\d{1,5}(?:%|px)?", v):
                    out[name] = v
            elif name in ("target", "rel"):
                continue
            else:
                out[name] = value.strip()[:2000]

        return out

    def _serialize(self, tag: str, attrs: dict[str, str], self_close: bool = False) -> str:
        parts = [tag]
        for k, v in attrs.items():
            parts.append(f'{k}="{html_lib.escape(v, quote=True)}"')
        return "<" + " ".join(parts) + (" />" if self_close else ">")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self.skip_tag:
            if tag == self.skip_tag and tag not in HTML_VOID_TAGS:
                self.skip_depth += 1
            return
        if tag in SKIP_CONTENT:
            if tag not in HTML_VOID_TAGS:
                self.skip_tag = tag
                self.skip_depth = 1
            return
        if tag in TRANSPARENT_TAGS:
            return
        if tag == "style":
            self.in_style += 1
            return
        if tag not in ALLOWED_TAGS:
            return
        clean = self._attrs(tag, attrs)
        if tag == "a":
            href = _safe_href(clean.pop("href", ""))
            if href:
                clean["href"] = href
                clean["target"] = "_blank"
                clean["rel"] = "noopener noreferrer nofollow"
            self._emit(self._serialize("a", clean))
            return
        if tag == "img":
            kind, src = _safe_img_src(clean.pop("src", ""), self.inline_images)
            if not src:
                return
            clean["referrerpolicy"] = "no-referrer"
            if kind == "remote":
                blocked = dict(clean)
                blocked["src"] = TRANSPARENT_GIF
                blocked["data-xmail-src"] = src
                blocked["data-xmail-blocked"] = "1"
                self.blocked.append(self._serialize("img", blocked, True))
                allowed = dict(clean)
                allowed["src"] = src
                self.allowed.append(self._serialize("img", allowed, True))
            else:
                clean["src"] = src
                self._emit(self._serialize("img", clean, True))
            return
        self._emit(self._serialize(tag, clean))
        if tag in VOID_TAGS:
            pass

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.skip_tag:
            if tag == self.skip_tag:
                self.skip_depth -= 1
                if self.skip_depth <= 0:
                    self.skip_tag = None
                    self.skip_depth = 0
            return
        if tag == "style" and self.in_style:
            self.in_style -= 1
            if self.in_style == 0:
                css = sanitize_css("".join(self.style_buf))
                self.style_buf.clear()
                if css:
                    self._emit("<style>" + css + "</style>")
            return
        if tag in ALLOWED_TAGS and tag not in VOID_TAGS and tag not in TRANSPARENT_TAGS:
            self._emit(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self.skip_tag:
            return
        if self.in_style:
            self.style_buf.append(data)
            return
        self._emit(html_lib.escape(data, quote=False))

    def handle_comment(self, data: str) -> None:
        return

    def handle_decl(self, decl: str) -> None:
        return

    def handle_pi(self, data: str) -> None:
        return

    def unknown_decl(self, data: str) -> None:
        return


def sanitize_email_html(html_text: str, inline_images: dict[str, str] | None = None) -> tuple[str, str]:
    """返回 (拦截远程图片版, 允许远程图片版) 两个安全的 HTML 片段。"""
    parser = _Sanitizer(inline_images or {})
    try:
        parser.feed(html_text[:MAX_HTML])
        parser.close()
        if parser.in_style and parser.style_buf:
            css = sanitize_css("".join(parser.style_buf))
            if css:
                parser._emit("<style>" + css + "</style>")
    except Exception:  # noqa: BLE001
        pass
    return "".join(parser.blocked), "".join(parser.allowed)


def strip_html(html_text: str) -> str:
    class _Text(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.parts: list[str] = []
            self.skip = 0

        def handle_starttag(self, tag: str, attrs: Any) -> None:
            if tag.lower() in ("script", "style", "head"):
                self.skip += 1
            elif tag.lower() in ("br", "p", "div", "tr", "li"):
                self.parts.append("\n")

        def handle_endtag(self, tag: str) -> None:
            if tag.lower() in ("script", "style", "head") and self.skip:
                self.skip -= 1
            elif tag.lower() in ("p", "div", "tr", "li"):
                self.parts.append("\n")

        def handle_data(self, data: str) -> None:
            if not self.skip:
                self.parts.append(data)

    p = _Text()
    try:
        p.feed(html_text or "")
        p.close()
    except Exception:  # noqa: BLE001
        return collapse(re.sub(r"<[^>]+>", " ", html_text or ""))
    text = "".join(p.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def text_to_html(text: str) -> str:
    text = text or ""
    url_re = re.compile(r"(https?://[^\s<]+)")
    parts: list[str] = []
    pos = 0
    for m in url_re.finditer(text):
        parts.append(html_lib.escape(text[pos:m.start()], quote=False))
        raw_url = m.group(1)
        url = raw_url.rstrip(".,;:!?)」』】")
        tail = raw_url[len(url):]
        parts.append(
            f'<a href="{html_lib.escape(url, quote=True)}" target="_blank" '
            f'rel="noopener noreferrer nofollow">{html_lib.escape(url, quote=False)}</a>'
        )
        parts.append(html_lib.escape(tail, quote=False))
        pos = m.end()
    parts.append(html_lib.escape(text[pos:], quote=False))
    return '<div class="xmail-plain">' + "".join(parts).replace("\n", "<br>") + "</div>"


EMAIL_DOC_CSS = """
html,body{margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
font-size:15px;line-height:1.72;color:#20241f;background:#ffffff;padding:22px 26px 34px;overflow-wrap:break-word;}
body *{max-width:100%;box-sizing:border-box}
img{max-width:100%;height:auto}
img[data-xmail-blocked]{outline:1px dashed #d8d4c8;outline-offset:-1px;min-width:8px;min-height:8px;background:#f6f4ee}
table{border-collapse:collapse}
th,td{word-break:normal;overflow-wrap:break-word}
a{color:#1f6b58}
blockquote{margin:10px 0;padding:2px 0 2px 14px;border-left:3px solid #d9d4c7;color:#5a625c}
pre{white-space:pre-wrap;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:13px}
.xmail-plain{white-space:pre-wrap;font-family:inherit}
h1,h2,h3,h4{line-height:1.35}
"""
EMAIL_DOC_DARK_CSS = """
html{color-scheme:dark}
body{color:#e6e2d6;background:#161b18}
img[data-xmail-blocked]{outline-color:#3a4640;background:#1e2622}
a{color:#7fc7ae}
blockquote{border-left-color:#3a4640;color:#b6bdb3}
pre{background:#1e2622;color:#e6e2d6}
"""

_TAG_ATTR_RE = re.compile(r"(?is)<[a-z][a-z0-9]*\b([^>]*)>")
_ATTR_PAIR_RE = re.compile(r'([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*"([^"]*)"')
_STYLE_COLOR_RE = re.compile(r"(?i)(?:^|[;\s])(?:color|background(?:-color|-image)?)\s*:")
_IMG_TAG_RE = re.compile(r"(?is)<img\b[^>]*>")
_IMG_REFERRER_RE = re.compile(r'(?i)\sreferrerpolicy="[^"]*"')


def force_img_no_referrer(fragment: str) -> str:
    """Overwrite any stored/sender-supplied referrerpolicy on images."""
    def fix(match: re.Match[str]) -> str:
        tag = _IMG_REFERRER_RE.sub("", match.group(0))
        return re.sub(r"(?i)\A<img\b", '<img referrerpolicy="no-referrer"', tag, count=1)
    return _IMG_TAG_RE.sub(fix, fragment or "")


_TAG_STRIP_ATTR_RE = re.compile(
    r'''(?is)\s(?:srcset|imagesrcset|poster|background|xlink:href)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)'''
)
_REMOTE_URL_RE = re.compile(r'''(?i)^\s*(?:https?:)?//''')
_TAG_SRC_RE = re.compile(
    r'''(?is)\s(src|data)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))'''
)


_ATTR_REMOTE_HREF_RE = re.compile(
    r'''(?is)\s(?:href|xlink:href)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)'''
)
_SVG_REF_TAGS = {"image", "use"}


def harden_blocked_fragment(fragment: str) -> str:
    """阻止状态的双重保障：清除响应式图片、视频封面、样式背景及外链 SVG 等自动请求位置。

    保留 data-xmail-src 仅作占位元数据（img 的 src 为透明占位，CSP 仅允许 data:）。
    """
    out = _TAG_STRIP_ATTR_RE.sub("", fragment or "")
    out = re.sub(r"(?is)<(?:meta|base|link)\b[^>]*>", "", out)
    out = re.sub(r"(?is)@import\b[^;]*;?", "", out)
    out = re.sub(r"(?is)@font-face\s*\{[^}]*\}", "", out)
    out = re.sub(r"(?is)(?:-webkit-)?image-set\s*\([^)]*\)", "none", out)

    def fix_tag(match: re.Match[str]) -> str:
        tag = match.group(0)
        m = re.match(r"(?is)<([a-z0-9:-]+)", tag)
        name = m.group(1).lower() if m else ""
        if name == "img":
            def fix_img_src(sm: re.Match[str]) -> str:
                val = sm.group(2) if sm.group(2) is not None else (sm.group(3) if sm.group(3) is not None else sm.group(4))
                if val and _REMOTE_URL_RE.match(html_lib.unescape(val or "")):
                    src = html_lib.escape(html_lib.unescape(val), quote=True)
                    extra = ""
                    if "data-xmail-src=" not in tag:
                        extra += f' data-xmail-src="{src}"'
                    if "data-xmail-blocked=" not in tag:
                        extra += ' data-xmail-blocked="1"'
                    return f' src="{TRANSPARENT_GIF}"{extra}'
                return sm.group(0)
            return _TAG_SRC_RE.sub(fix_img_src, tag)
        if name in ("source", "video", "audio", "iframe", "embed", "object", "input", "track", "param"):
            return _TAG_SRC_RE.sub("", tag)
        if name in _SVG_REF_TAGS:
            tag = _ATTR_REMOTE_HREF_RE.sub("", tag)
            return _TAG_SRC_RE.sub("", tag)
        return tag

    out = re.sub(r"(?is)<[a-z][a-z0-9:-]*\b[^>]*>", fix_tag, out)
    out = re.sub(r"(?i)url\s*\([^)]*\)", "none", out)
    return out


def _count_remote_resources(fragment: str) -> int:
    if not fragment:
        return 0
    text = fragment
    remote = r'''(?:https?:)?//[^\s"'<>)]+'''
    count = 0
    count += len(re.findall(r'(?i)data-xmail-src="[^"]+"', text))
    count += len(re.findall(rf'''(?i)(?<!data-xmail-)\bsrc\s*=\s*(?:"{remote}"|'{remote}'|{remote})''', text))
    for sm in re.finditer(r'''(?is)\bsrcset\s*=\s*(?:"([^"]*)"|'([^']*)')''', text):
        value = sm.group(1) if sm.group(1) is not None else (sm.group(2) or "")
        count += len(re.findall(r'(?:https?:)?//[^\s,]+', value))
    count += len(re.findall(rf'''(?i)\b(?:poster|background|data-background)\s*=\s*(?:"{remote}"|'{remote}')''', text))
    for sm in re.finditer(r"(?is)<([a-z][a-z0-9:-]*)\b([^>]*)>", text):
        if sm.group(1).lower() in _SVG_REF_TAGS:
            count += len(re.findall(
                rf'''(?i)\s(?:href|xlink:href)\s*=\s*(?:"{remote}"|'{remote}'|{remote})''',
                sm.group(2) or "",
            ))
    for sm in re.finditer(r'''(?is)url\s*\(\s*["']?([^"')]+)["']?\s*\)''', text):
        if re.match(r'(?i)^\s*(?:https?:)?//', sm.group(1) or ""):
            count += 1
    for sm in re.finditer(r'''(?is)image-set\s*\(([^)]*)\)''', text):
        count += len(re.findall(r'(?:https?:)?//[^\s,"\')]+', sm.group(1) or ""))
    return count


def remote_resource_count(blocked_fragment: str, allowed_fragment: str = "") -> int:
    return max(_count_remote_resources(blocked_fragment), _count_remote_resources(allowed_fragment))


def html_uses_colors(fragment: str) -> bool:
    """正文自带颜色或背景（常见于 HTML 邮件）：深色主题下保持原设计，避免深底深字。"""
    if not fragment:
        return False
    if "<style" in fragment.lower():
        return True
    for tag in _TAG_ATTR_RE.finditer(fragment):
        for name, value in _ATTR_PAIR_RE.findall(tag.group(1)):
            low = name.lower()
            if low in ("bgcolor", "color"):
                return True
            if low == "style" and _STYLE_COLOR_RE.search(value):
                return True
    return False


def print_document_csp(allow: bool, nonce: str) -> str:
    """打印页 CSP：内嵌 <meta> 与 HTTP 响应头共用同一模板。"""
    img_src = "data: https: http:" if allow else "data:"
    return (
        f"default-src 'none'; img-src {img_src}; style-src 'unsafe-inline'; "
        f"script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


def render_email_document(fragment: str, allow_remote: bool = False, theme: str = "light") -> str:
    fragment = force_img_no_referrer(fragment)
    img_src = "data: https: http:" if allow_remote else "data:"
    csp = (
        "default-src 'none'; "
        f"img-src {img_src}; "
        "style-src 'unsafe-inline'; font-src data:; media-src 'none'; "
        "form-action 'none'; base-uri 'none'"
    )
    styled = html_uses_colors(fragment)
    dark = theme == "dark" and not styled
    css = EMAIL_DOC_CSS + (EMAIL_DOC_DARK_CSS if dark else "")
    if dark:
        theme_attr = ' data-xmail-theme="dark"'
    elif styled:
        theme_attr = ' data-xmail-colored="1"'
    else:
        theme_attr = ""
    return (
        f"<!doctype html><html{theme_attr}><head><meta charset=\"utf-8\">"
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
        f"<style>{css}</style></head><body>{fragment or ''}</body></html>"
    )


# ---------- 解析原始邮件 ----------

def _hdr(msg: Any, name: str) -> str:
    try:
        value = msg.get(name)
    except Exception:  # noqa: BLE001
        return ""
    if value is None:
        return ""
    try:
        return collapse(str(value))
    except Exception:  # noqa: BLE001
        return ""


def _addresses(msg: Any, name: str) -> list[dict[str, str]]:
    try:
        header = msg.get(name)
    except Exception:  # noqa: BLE001
        return []
    if header is None:
        return []
    out: list[dict[str, str]] = []
    addrs = getattr(header, "addresses", None)
    if addrs is not None:
        for a in addrs:
            email_addr = _clean_text(getattr(a, "addr_spec", "") or "").strip()
            if email_addr:
                out.append({"name": collapse(getattr(a, "display_name", "") or ""), "email": email_addr})
        if out:
            return out
    try:
        pairs = email.utils.getaddresses([str(header)])
    except Exception:  # noqa: BLE001
        pairs = []
    for n, e in pairs:
        if e:
            out.append({"name": collapse(n), "email": _clean_text(e).strip()})
    return out


def _payload_bytes(part: Any) -> bytes:
    try:
        data = part.get_payload(decode=True)
    except Exception:  # noqa: BLE001
        data = None
    if data is None:
        try:
            raw = part.get_payload()
            data = raw.encode("utf-8", "replace") if isinstance(raw, str) else b""
        except Exception:  # noqa: BLE001
            data = b""
    return data if isinstance(data, bytes) else b""


def _decode_text_part(part: Any) -> str:
    data = _payload_bytes(part)
    if not data:
        return ""
    charsets: list[str] = []
    try:
        cs = part.get_content_charset()
        if cs:
            charsets.append(cs)
    except Exception:  # noqa: BLE001
        pass
    charsets += ["utf-8", "gb18030", "latin-1"]
    for cs in charsets:
        try:
            return data.decode(cs, "replace").replace("\x00", "")
        except (LookupError, UnicodeError):
            continue
    return data.decode("utf-8", "replace").replace("\x00", "")


def _analyze(msg: Any) -> dict[str, Any]:
    plain = ""
    html_body = ""
    attachments: list[dict[str, Any]] = []
    inline_images: dict[str, str] = {}
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = (part.get_content_type() or "application/octet-stream").lower()
        try:
            disp = (part.get_content_disposition() or "").lower()
        except Exception:  # noqa: BLE001
            disp = ""
        cid = _hdr(part, "Content-ID").strip().strip("<>")
        try:
            filename = part.get_filename()
        except Exception:  # noqa: BLE001
            filename = None
        if filename:
            filename = collapse(str(filename))[:255]
        is_text = ctype in ("text/plain", "text/html")
        if disp == "attachment" or (filename and disp != "inline" and not is_text) or (filename and is_text and disp == "attachment"):
            data = _payload_bytes(part)
            attachments.append({
                "filename": filename or f"附件{len(attachments) + 1}",
                "content_type": ctype,
                "data": data,
                "inline": False,
                "content_id": cid,
            })
            continue
        if cid and ctype.startswith("image/"):
            data = _payload_bytes(part)
            if len(data) <= MAX_INLINE_IMAGE and ctype in ("image/png", "image/jpeg", "image/gif", "image/webp"):
                b64 = base64.b64encode(data).decode("ascii")
                inline_images[cid.lower()] = f"data:{ctype};base64,{b64}"
                attachments.append({
                    "filename": filename or "内嵌图片",
                    "content_type": ctype,
                    "data": data,
                    "inline": True,
                    "content_id": cid,
                })
            else:
                attachments.append({
                    "filename": filename or f"图片{len(attachments) + 1}",
                    "content_type": ctype,
                    "data": data,
                    "inline": False,
                    "content_id": cid,
                })
            continue
        if ctype == "text/plain" and not plain:
            plain = _decode_text_part(part).rstrip("\r\n")
        elif ctype == "text/html" and not html_body:
            html_body = _decode_text_part(part)
        elif filename:
            attachments.append({
                "filename": filename,
                "content_type": ctype,
                "data": _payload_bytes(part),
                "inline": False,
                "content_id": cid,
            })
    return {"plain": plain, "html": html_body, "attachments": attachments, "inline_images": inline_images}


def _received_date_ts(msg: Any) -> int:
    """从 Received 头分号后的时间兜底（优先最顶层的投递记录）。"""
    try:
        received = msg.get_all("Received") or []
    except Exception:  # noqa: BLE001
        return 0
    for h in received[:2]:
        s = collapse(str(h))
        if ";" not in s:
            continue
        part = s.rsplit(";", 1)[-1].strip()
        try:
            dt = email.utils.parsedate_to_datetime(part)
            if dt is not None:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = int(dt.timestamp())
                if ts > 0:
                    return ts
        except Exception:  # noqa: BLE001
            continue
    return 0


def parse_internaldate_ts(value: Any) -> int:
    """解析 IMAP INTERNALDATE（datetime / struct_time 或 'dd-Mon-yyyy HH:MM:SS +ZZZZ' 字符串）为时间戳。"""
    if value is None:
        return 0
    try:
        if hasattr(value, "tm_year"):
            return int(time.mktime(value))
        if hasattr(value, "timestamp"):
            dt_v = value
            if getattr(dt_v, "tzinfo", None) is None:
                dt_v = dt_v.replace(tzinfo=timezone.utc)
            return int(dt_v.timestamp())
        raw = value.decode("ascii", "replace") if isinstance(value, bytes) else str(value)
        m = re.search(r'(\d{1,2}-[A-Za-z]{3}-\d{4}\s+\d{2}:\d{2}:\d{2}\s+[+-]\d{4})', raw)
        if not m:
            return 0
        dt = email.utils.parsedate_to_datetime(m.group(1))
        if dt is None:
            return 0
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:  # noqa: BLE001
        return 0


def parse_raw_message(raw: bytes, internaldate: Any = None) -> dict[str, Any]:
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception:  # noqa: BLE001
        msg = email.message_from_bytes(raw, policy=email.policy.compat32)
    subject = _hdr(msg, "Subject")[:1000]
    from_list = _addresses(msg, "From")
    if from_list:
        sender_name = from_list[0]["name"]
        sender_email = from_list[0]["email"]
    else:
        sender_name, sender_email = "", ""
    if not sender_name:
        sender_name = sender_email.split("@")[0] if sender_email else "未知发件人"
    to_list = _addresses(msg, "To")
    cc_list = _addresses(msg, "Cc")
    reply_to_list = _addresses(msg, "Reply-To")
    message_id = normalize_mid(_hdr(msg, "Message-ID"))
    in_reply_to = parse_msg_ids(_hdr(msg, "In-Reply-To"))
    refs = parse_msg_ids(_hdr(msg, "References"))
    try:
        raw_unsub = str(msg.get("List-Unsubscribe") or "")
    except Exception:  # noqa: BLE001
        raw_unsub = ""
    try:
        raw_unsub_post = str(msg.get("List-Unsubscribe-Post") or "")
    except Exception:  # noqa: BLE001
        raw_unsub_post = ""
    unsubscribe = parse_unsubscribe_headers(raw_unsub, raw_unsub_post)
    raw_date = _hdr(msg, "Date")[:200]
    date_ts = 0
    if raw_date:
        try:
            dt = email.utils.parsedate_to_datetime(raw_date)
            if dt is not None:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                date_ts = int(dt.timestamp())
        except Exception:  # noqa: BLE001
            date_ts = 0
    if date_ts <= 0:
        # 139/QQ 的部分系统通知邮件 Date 头缺失或为空：优先用 IMAP INTERNALDATE（服务器收件时间），其次 Received 头。
        fallback_ts = parse_internaldate_ts(internaldate) or _received_date_ts(msg)
        if fallback_ts > 0:
            date_ts = fallback_ts
            if not raw_date:
                raw_date = email.utils.formatdate(date_ts, usegmt=True)
        else:
            # 都没有：先用当前时间排序，但保持 date_raw 为空，后续 date_repair 拉到 INTERNALDATE 后还能回填。
            date_ts = int(time.time())
    headers = {
        "list-unsubscribe": _hdr(msg, "List-Unsubscribe")[:500],
        "list-id": _hdr(msg, "List-ID")[:300],
        "precedence": _hdr(msg, "Precedence")[:50],
        "auto-submitted": _hdr(msg, "Auto-Submitted")[:50],
    }
    parts = _analyze(msg)
    plain_text = parts["plain"][:MAX_BODY_TEXT]
    html_raw = parts["html"]
    if html_raw:
        html_blocked, html_allowed = sanitize_email_html(html_raw, parts["inline_images"])
    else:
        fallback = text_to_html(plain_text)
        html_blocked = html_allowed = fallback
    derived_text = plain_text.strip() or strip_html(html_raw)
    attachments_meta = []
    for idx, a in enumerate(parts["attachments"]):
        attachments_meta.append({
            "idx": idx,
            "filename": a["filename"],
            "content_type": a["content_type"],
            "size": len(a["data"]),
            "inline": bool(a["inline"]),
            "content_id": a["content_id"],
        })
    has_attachments = any(not a["inline"] for a in parts["attachments"])
    snippet_source = re.sub(r"\s+", " ", derived_text).strip()
    snippet = snippet_source[:160]
    category, code = classify(subject, derived_text, sender_email, sender_name, headers)
    return {
        "subject": subject,
        "sender_name": sender_name[:200],
        "sender_email": sender_email[:320],
        "recipients_to": to_list,
        "recipients_cc": cc_list,
        "reply_to": reply_to_list,
        "unsubscribe": unsubscribe,
        "message_id": message_id,
        "in_reply_to": in_reply_to,
        "refs": refs,
        "date_ts": date_ts,
        "date_raw": raw_date,
        "snippet": snippet,
        "body_text": plain_text,
        "body_html": html_blocked,
        "body_html_images": html_allowed,
        "has_attachments": has_attachments,
        "attachments": attachments_meta,
        "code_value": code,
        "category": category,
        "size": len(raw),
    }


def _attachment_ext(filename: str) -> str:
    name = (filename or "").strip().lower()
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1]


def attachment_kind(filename: str, content_type: str) -> str:
    """按 MIME 与扩展名把附件归到附件中心的筛选类型。"""
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype.startswith("image/"):
        return "image"
    if ctype.startswith(("audio/", "video/")) or ctype in ("application/ogg",):
        return "media"
    if (
        ctype in _DOCUMENT_MIMES
        or ctype.startswith("text/")
        or ctype.startswith("application/vnd.openxmlformats-officedocument.")
        or ctype.startswith("application/vnd.ms-")
    ):
        return "document"
    if ctype in _ARCHIVE_MIMES:
        return "archive"
    ext = _attachment_ext(filename)
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _DOCUMENT_EXTS:
        return "document"
    if ext in _ARCHIVE_EXTS:
        return "archive"
    if ext in _MEDIA_EXTS:
        return "media"
    return "other"


def sniff_inline_image(data: bytes) -> str:
    """只按 magic bytes 识别可安全内联的光栅图片格式。"""
    if not data:
        return ""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def can_thumbnail(filename: str, content_type: str, size: int) -> bool:
    """列表阶段判断是否值得尝试内联缩略图（服务端仍会做 magic 校验）。"""
    try:
        n = int(size or 0)
    except (TypeError, ValueError):
        return False
    if n <= 0 or n > THUMBNAIL_MAX_BYTES:
        return False
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    ext = _attachment_ext(filename)
    if ctype == "image/svg+xml" or ext == "svg":
        return False
    return ctype in _SAFE_THUMB_TYPES or ext in _SAFE_THUMB_EXTS


def extract_attachments(raw: bytes) -> list[dict[str, Any]]:
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception:  # noqa: BLE001
        msg = email.message_from_bytes(raw, policy=email.policy.compat32)
    return _analyze(msg)["attachments"]


def extract_attachment(raw: bytes, idx: int) -> tuple[str, str, bytes] | None:
    atts = extract_attachments(raw)
    if 0 <= idx < len(atts):
        a = atts[idx]
        return a["filename"], a["content_type"], a["data"]
    return None
