"""IMAP 修改版 UTF-7（RFC 3501 §5.1.3）编解码。"""
from __future__ import annotations

import base64


def encode_mutf7(text: str) -> str:
    out: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if not buf:
            return
        raw = "".join(buf).encode("utf-16-be")
        b64 = base64.b64encode(raw).decode("ascii").rstrip("=").replace("/", ",")
        out.append("&" + b64 + "-")
        buf.clear()

    for ch in text:
        code = ord(ch)
        if 0x20 <= code <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def decode_mutf7(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch != "&":
            out.append(ch)
            i += 1
            continue
        end = text.find("-", i + 1)
        if end == -1:
            out.append(text[i:])
            break
        chunk = text[i + 1:end]
        if chunk == "":
            out.append("&")
        else:
            b64 = chunk.replace(",", "/")
            pad = "=" * ((4 - len(b64) % 4) % 4)
            try:
                raw = base64.b64decode(b64 + pad)
                out.append(raw.decode("utf-16-be"))
            except Exception:  # noqa: BLE001
                out.append(text[i:end + 1])
        i = end + 1
    return "".join(out)
