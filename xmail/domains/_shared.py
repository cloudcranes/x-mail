"""各业务域 Mixin 共用的模块级常量、正则与小工具。

日志器名称保持 xmail.service，与原 service.py 一致。
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from ..errors import ApiError

EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+$|^[^@\s<>]+@[^@\s<>]+$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
CTYPE_RE = re.compile(r"^[A-Za-z0-9][\w.+-]*/[\w.+-]+$")
TRANSLATION_UTC_OFFSET = 8 * 3600

log = logging.getLogger("xmail.service")


def _translation_day(ts: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(int(ts) + TRANSLATION_UTC_OFFSET))


def _parse_tz(params: dict[str, Any]) -> int:
    """解析前端传入的时区（分钟，东八区为 +480）；缺省 0，非法值一律 400。"""
    raw_tz = params.get("tz")
    if raw_tz in (None, ""):
        return 0
    try:
        tz = int(raw_tz)
    except (TypeError, ValueError):
        raise ApiError("时区参数无效", 400) from None
    if tz < -840 or tz > 840:
        raise ApiError("时区参数无效", 400)
    return tz
