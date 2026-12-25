"""统一查询条件：白名单过滤对象的校验、SQL 编译与 Python 匹配器。

过滤对象（保存于视图/请求）：
    {"filters": [{"field": "...", "op": "...", "value": ...}], "match": "all"|"any",
     "sort": "date"|"relevance", "as_of_id": 123}

不保存也不执行客户端 SQL；所有值均参数化。规则评估器使用同一组字段语义的 Python 匹配器，
但不会复用这里的 SQL 片段。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any

from .classifier import CATEGORIES as _CLASSIFIER_CATEGORIES

MAX_FILTERS = 12
MAX_TEXT = 200
MAX_LIST = 50

TEXT_OPS = {"contains", "equals", "not_contains", "not_equals"}
RANGE_OPS = {"eq", "gte", "lte", "gt", "lt"}

FIELD_OPS: dict[str, set[str]] = {
    "from": TEXT_OPS,
    "to": TEXT_OPS,
    "subject": TEXT_OPS,
    "body": TEXT_OPS,
    "text": {"contains", "not_contains"},
    "date": RANGE_OPS,
    "size": RANGE_OPS,
    "has_attachment": {"eq"},
    "seen": {"eq"},
    "flagged": {"eq"},
    "account_id": {"eq", "in"},
    "folder": {"eq", "in", "not_equals"},
    "folder_role": {"eq", "in", "not_equals"},
    "category": {"eq", "in", "not_equals"},
    "label": {"eq", "in", "not_in"},
}
TEXT_FIELDS = {"from", "to", "subject", "body", "text"}
BOOL_FIELDS = {"has_attachment", "seen", "flagged"}
FOLDER_ROLES = {"inbox", "sent", "archive", "junk", "trash", "custom"}
CATEGORIES = set(_CLASSIFIER_CATEGORIES) | {"sent"}
SORTS = {"date", "relevance"}
MATCHES = {"all", "any"}


class QueryError(ValueError):
    pass


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    raise QueryError("布尔条件值无效")


def _parse_date(value: Any) -> int:
    if isinstance(value, bool):
        raise QueryError("日期条件值无效")
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    if not text:
        raise QueryError("日期条件值无效")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    try:
        iso = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
    except ValueError:
        try:
            dt = datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            raise QueryError("日期条件值无效") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _parse_int(value: Any, label: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool):
        raise QueryError(f"{label}无效")
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise QueryError(f"{label}无效") from None
    if num < minimum:
        raise QueryError(f"{label}无效")
    return num


def _int_list(value: Any, label: str, *, minimum: int = 1) -> list[int]:
    if not isinstance(value, list):
        raise QueryError(f"{label}无效")
    if not value or len(value) > MAX_LIST:
        raise QueryError(f"{label}无效")
    out: list[int] = []
    for item in value:
        num = _parse_int(item, label, minimum=minimum)
        if num not in out:
            out.append(num)
    return out


def _str_list(value: Any, label: str, *, limit: int = MAX_TEXT) -> list[str]:
    if not isinstance(value, list):
        raise QueryError(f"{label}无效")
    if not value or len(value) > MAX_LIST:
        raise QueryError(f"{label}无效")
    out: list[str] = []
    for item in value:
        text = str(item if item is not None else "").strip()[:limit]
        if not text:
            raise QueryError(f"{label}无效")
        if text not in out:
            out.append(text)
    return out


def normalize_filter(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise QueryError("筛选条件格式错误")
    field = str(raw.get("field") or "").strip().lower()
    if field not in FIELD_OPS:
        raise QueryError("不支持的筛选字段")
    op = str(raw.get("op") or "").strip().lower()
    if not op:
        op = "contains" if field in TEXT_FIELDS else "eq"
    if op not in FIELD_OPS[field]:
        raise QueryError("不支持的筛选操作")
    value = raw.get("value")
    if field in TEXT_FIELDS:
        if op in ("contains", "equals", "not_contains", "not_equals"):
            text = str(value if value is not None else "").strip()
            if not text:
                raise QueryError("筛选条件值不能为空")
            if len(text) > MAX_TEXT:
                raise QueryError("筛选条件值过长")
            value = text
        else:  # pragma: no cover - whitelist guard
            raise QueryError("不支持的筛选操作")
    elif field in BOOL_FIELDS:
        value = _truthy(value)
    elif field == "date":
        value = _parse_date(value)
    elif field == "size":
        value = _parse_int(value, "大小条件")
    elif field == "account_id":
        if op == "in":
            value = _int_list(value, "账户条件")
        else:
            value = _parse_int(value, "账户条件", minimum=1)
    elif field == "label":
        if op in ("in", "not_in"):
            value = _int_list(value, "标签条件")
        else:
            value = _parse_int(value, "标签条件", minimum=1)
    elif field == "folder":
        if op == "in":
            value = _str_list(value, "文件夹条件", limit=255)
        else:
            text = str(value if value is not None else "").strip()[:255]
            if not text:
                raise QueryError("文件夹条件不能为空")
            value = text
    elif field == "folder_role":
        if op == "in":
            value = [v.lower() for v in _str_list(value, "文件夹角色条件", limit=32)]
        else:
            value = str(value or "").strip().lower()
        for item in (value if isinstance(value, list) else [value]):
            if item not in FOLDER_ROLES:
                raise QueryError("无效的文件夹角色")
    elif field == "category":
        if op == "in":
            value = [v.lower() for v in _str_list(value, "分类条件", limit=32)]
        else:
            value = str(value or "").strip().lower()
        for item in (value if isinstance(value, list) else [value]):
            if item not in CATEGORIES:
                raise QueryError("无效的分类")
    return {"field": field, "op": op, "value": value}


def normalize_filters(raw: Any) -> dict[str, Any]:
    """校验并规范化过滤对象；接受对象或条件数组。"""
    if raw is None or raw == "":
        return {"filters": [], "match": "all", "sort": "date"}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw[:8000])
        except (ValueError, TypeError):
            raise QueryError("筛选条件格式错误") from None
    if isinstance(raw, list):
        raw = {"filters": raw}
    if not isinstance(raw, dict):
        raise QueryError("筛选条件格式错误")
    items = raw.get("filters")
    if items is None:
        items = []
    if not isinstance(items, list):
        raise QueryError("筛选条件格式错误")
    if len(items) > MAX_FILTERS:
        raise QueryError("筛选条件过多")
    match = str(raw.get("match") or "all").strip().lower()
    if match not in MATCHES:
        raise QueryError("无效的匹配方式")
    sort = str(raw.get("sort") or "date").strip().lower()
    if sort not in SORTS:
        raise QueryError("无效的排序方式")
    filters = [normalize_filter(item) for item in items]
    return {"filters": filters, "match": match, "sort": sort}


def normalize_view_filters(raw: Any, sort: str = "date") -> dict[str, Any]:
    obj = normalize_filters(raw)
    if sort in SORTS:
        obj["sort"] = sort
    return obj


def _like(token: str) -> str:
    folded = str(token).casefold()
    return "%" + folded.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _text_columns(field: str, alias: str) -> list[str]:
    a = alias
    if field == "from":
        return [f"{a}.sender_name", f"{a}.sender_email"]
    if field == "to":
        return [f"{a}.recipients_to", f"{a}.recipients_cc"]
    if field == "subject":
        return [f"{a}.subject"]
    if field == "body":
        return [f"{a}.body_text", f"{a}.snippet"]
    return [f"{a}.subject", f"{a}.sender_name", f"{a}.sender_email", f"{a}.snippet", f"{a}.body_text", f"{a}.code_value"]


def _compile_one(item: dict[str, Any], alias: str) -> tuple[str, list[Any]]:
    field = item["field"]
    op = item["op"]
    value = item["value"]
    a = alias
    if field in TEXT_FIELDS:
        cols = _text_columns(field, alias)
        escaped = _like(value)
        if op in ("contains", "not_contains"):
            clause = "(" + " OR ".join(f"xm_casefold(COALESCE({c},'')) LIKE ? ESCAPE '\\'" for c in cols) + ")"
            params: list[Any] = [escaped] * len(cols)
            if op == "not_contains":
                clause = f"NOT {clause}"
            return clause, params
        # equals / not_equals（Unicode casefold 语义与 Python 匹配器一致）
        clause = "(" + " OR ".join(f"xm_casefold(COALESCE({c},'')) = ?" for c in cols) + ")"
        params = [value.casefold()] * len(cols)
        if op == "not_equals":
            clause = f"NOT {clause}"
        return clause, params
    if field == "date":
        col = f"{a}.date_ts"
    elif field == "size":
        col = f"{a}.size"
    elif field == "has_attachment":
        col = f"{a}.has_attachments"
    elif field == "seen":
        col = f"{a}.seen"
    elif field == "flagged":
        col = f"{a}.flagged"
    elif field == "account_id":
        if op == "in":
            return f"{a}.account_id IN ({','.join('?' for _ in value)})", list(value)
        return f"{a}.account_id=?", [value]
    elif field == "folder":
        if op == "in":
            return f"{a}.folder IN ({','.join('?' for _ in value)})", list(value)
        if op == "not_equals":
            return f"{a}.folder<>?", [value]
        return f"{a}.folder=?", [value]
    elif field == "folder_role":
        if op == "in":
            return f"{a}.folder_role IN ({','.join('?' for _ in value)})", list(value)
        if op == "not_equals":
            return f"{a}.folder_role<>?", [value]
        return f"{a}.folder_role=?", [value]
    elif field == "category":
        if op == "in":
            return f"{a}.category IN ({','.join('?' for _ in value)})", list(value)
        if op == "not_equals":
            return f"{a}.category<>?", [value]
        return f"{a}.category=?", [value]
    elif field == "label":
        if op in ("in", "not_in"):
            marks = ",".join("?" for _ in value)
            exists = (
                f"EXISTS (SELECT 1 FROM message_labels ml WHERE ml.message_id={a}.id "
                f"AND ml.label_id IN ({marks}))"
            )
            return (f"NOT {exists}" if op == "not_in" else exists), list(value)
        exists = f"EXISTS (SELECT 1 FROM message_labels ml WHERE ml.message_id={a}.id AND ml.label_id=?)"
        return exists, [value]
    else:  # pragma: no cover - guarded by normalize_filter
        raise QueryError("不支持的筛选字段")
    if op == "eq":
        return f"{col}=?", [value]
    if op == "gte":
        return f"{col}>=?", [value]
    if op == "lte":
        return f"{col}<=?", [value]
    if op == "gt":
        return f"{col}>?", [value]
    if op == "lt":
        return f"{col}<?", [value]
    raise QueryError("不支持的筛选操作")  # pragma: no cover


def compile_filters(obj: dict[str, Any], alias: str = "m") -> tuple[list[str], list[Any]]:
    """返回 (SQL 子句列表, 参数)；全部条件按 match 合成为一个子句。"""
    filters = obj.get("filters") or []
    if not filters:
        return [], []
    parts: list[str] = []
    params: list[Any] = []
    for item in filters:
        clause, args = _compile_one(item, alias)
        parts.append(f"({clause})")
        params.extend(args)
    if len(parts) == 1:
        return [parts[0]], params
    joiner = " OR " if obj.get("match") == "any" else " AND "
    return ["(" + joiner.join(parts) + ")"], params


def fts_terms(obj: dict[str, Any]) -> list[tuple[str, str]]:
    """提取可供 FTS 预筛选的文本条件（仅 match=all；其余仍由 LIKE 兜底）。"""
    if obj.get("match") == "any":
        return []
    out: list[tuple[str, str]] = []
    for item in obj.get("filters") or []:
        if item["field"] in TEXT_FIELDS and item["op"] in ("contains", "equals"):
            out.append((item["field"], str(item["value"])))
    return out


def _row_get(row: Any, key: str, default: Any = "") -> Any:
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


def _row_labels(row: Any, labels: set[int] | None) -> set[int]:
    if labels is not None:
        return labels
    try:
        raw = row["label_ids"]
    except (KeyError, IndexError, TypeError):
        return set()
    if isinstance(raw, (list, tuple, set)):
        return {int(v) for v in raw}
    if isinstance(raw, str):
        return {int(v) for v in raw.split(",") if v.strip().isdigit()}
    return set()


def match_filters(obj: dict[str, Any], row: Any, *, labels: set[int] | None = None) -> bool:
    """Python 匹配器（与编译后的 SQL 语义一致，供规则/测试使用）。"""
    filters = obj.get("filters") or []
    if not filters:
        return True
    results = [_match_one(item, row, labels) for item in filters]
    return any(results) if obj.get("match") == "any" else all(results)


def _match_one(item: dict[str, Any], row: Any, labels: set[int] | None) -> bool:
    field = item["field"]
    op = item["op"]
    value = item["value"]
    if field in TEXT_FIELDS:
        cols = {
            "from": ("sender_name", "sender_email"),
            "to": ("recipients_to", "recipients_cc"),
            "subject": ("subject",),
            "body": ("body_text", "snippet"),
            "text": ("subject", "sender_name", "sender_email", "snippet", "body_text", "code_value"),
        }[field]
        texts = [str(_row_get(row, c, "")).casefold() for c in cols]
        needle = str(value).casefold()
        if op in ("contains", "not_contains"):
            found = any(needle in text for text in texts)
            return found if op == "contains" else not found
        found = any(needle == text for text in texts)
        return found if op == "equals" else not found
    if field == "label":
        own = _row_labels(row, labels)
        if op in ("in", "not_in"):
            found = bool(own.intersection(int(v) for v in value))
            return found if op == "in" else not found
        return int(value) in own
    if field == "account_id":
        actual = int(_row_get(row, "account_id", 0))
        if op == "in":
            return actual in {int(v) for v in value}
        return actual == int(value)
    if field == "folder":
        actual = str(_row_get(row, "folder", "")).casefold()
        if op == "in":
            return actual in {str(v).casefold() for v in value}
        if op == "not_equals":
            return actual != str(value).casefold()
        return actual == str(value).casefold()
    if field == "folder_role":
        actual = str(_row_get(row, "folder_role", "")).casefold()
        if op == "in":
            return actual in {str(v).casefold() for v in value}
        if op == "not_equals":
            return actual != str(value).casefold()
        return actual == str(value).casefold()
    if field == "category":
        actual = str(_row_get(row, "category", "")).casefold()
        if op == "in":
            return actual in {str(v).casefold() for v in value}
        if op == "not_equals":
            return actual != str(value).casefold()
        return actual == str(value).casefold()
    col_map = {
        "date": "date_ts", "size": "size", "has_attachment": "has_attachments",
        "seen": "seen", "flagged": "flagged",
    }
    raw = _row_get(row, col_map[field], 0)
    actual_num = int(bool(raw)) if field in BOOL_FIELDS else int(raw or 0)
    expected = int(bool(value)) if field in BOOL_FIELDS else int(value)
    if op == "eq":
        return actual_num == expected
    if op == "gte":
        return actual_num >= expected
    if op == "lte":
        return actual_num <= expected
    if op == "gt":
        return actual_num > expected
    if op == "lt":
        return actual_num < expected
    return False  # pragma: no cover
