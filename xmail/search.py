"""可降级的全文搜索索引：SQLite FTS5 外部内容表 + 触发器。

- 派生数据，不在结构迁移中创建；可随时重建。
- 优先 trigram（中文/子串）；不可用时退到 unicode61（只用于英文词排序，匹配仍由 LIKE 保证）。
- FTS 不可用/损坏/重建中：搜索自动回退参数化 LIKE，不影响收信和其他功能。
"""
from __future__ import annotations

import logging
import re
import sqlite3
import time
from typing import Any, Callable

from .db import Database

log = logging.getLogger("xmail.search")

FTS_COLUMNS = (
    "subject", "sender_name", "sender_email", "recipients_to", "recipients_cc",
    "body_text", "snippet", "code_value",
)
FIELD_COLUMNS = {
    "from": "{sender_name sender_email}",
    "to": "{recipients_to recipients_cc}",
    "subject": "subject",
    "body": "{body_text snippet}",
    "text": "",
}
_ASCII_WORD_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


def _phrase(term: str) -> str:
    return '"' + (term or "").replace('"', '""') + '"'


class SearchIndex:
    def __init__(self, db: Database, *, tokenizer: str | None = None, rebuild_on_init: bool = True, clock: Callable[[], float] | None = None):
        self.db = db
        self.clock = clock or time.time
        self.status = "unavailable"
        self.tokenizer = ""
        self.error = ""
        self.available = False
        self.db.set_fts_repair(self._on_broken_write)
        self._probe(tokenizer)
        if self.tokenizer and rebuild_on_init:
            try:
                self._ensure()
            except Exception as exc:  # noqa: BLE001
                self._disable(f"初始化失败：{exc}")
                log.warning("fts init failed: %s", exc)

    # ---------- 初始化与状态 ----------
    def _probe(self, forced: str | None) -> None:
        conn = self.db.conn()
        candidates = [forced] if forced in ("trigram", "unicode61") else ["trigram", "unicode61"]
        for name in candidates:
            if name not in ("trigram", "unicode61"):
                continue
            try:
                conn.execute("DROP TABLE IF EXISTS temp._xmail_fts_probe")
                conn.execute(f"CREATE VIRTUAL TABLE temp._xmail_fts_probe USING fts5(x, tokenize='{name}')")
                conn.execute("DROP TABLE temp._xmail_fts_probe")
                self.tokenizer = name
                self.status = "building"
                return
            except sqlite3.Error:
                continue
        self.tokenizer = ""
        self.status = "unavailable"
        self.available = False

    def _disable(self, message: str = "") -> None:
        self.available = False
        self.status = "error" if self.tokenizer else "unavailable"
        self.error = message[:500]

    def mark_error(self) -> None:
        self._disable("搜索索引查询失败，已回退旧搜索")

    def _on_broken_write(self, _conn: Any = None) -> None:
        self._disable("搜索索引已损坏并移除，重新构建后恢复")

    def _ensure(self) -> None:
        conn = self.db.conn()
        triggers = {
            "messages_fts_ai", "messages_fts_ad", "messages_fts_au",
        }
        existing_triggers = {
            r["name"] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='messages'"
            ).fetchall()
        }
        table_ok = False
        try:
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='messages_fts'"
            ).fetchone()
            table_ok = bool(row and "fts5" in str(row["sql"]).lower())
        except sqlite3.Error:
            table_ok = False
        stored_tok = self.db.get_meta("fts_tokenizer", "")
        built_tok = self.db.get_meta("fts_built", "")
        ready = self.db.get_meta("fts_ready", "") == "1"
        if table_ok and stored_tok == self.tokenizer and triggers <= existing_triggers and built_tok == "1" and ready:
            self.available = True
            self.status = "ready"
            self.error = ""
            return
        # 需要创建/重建：清理旧触发器和旧虚表
        for name in triggers:
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        if table_ok and stored_tok != self.tokenizer:
            conn.execute("DROP TABLE IF EXISTS messages_fts")
            table_ok = False
        self._create_table_and_triggers()
        try:
            self._rebuild_rows()
        except sqlite3.Error:
            # 索引损坏：删除后重建一次
            self._drop_index()
            self._create_table_and_triggers()
            self._rebuild_rows()
        self.db.set_meta("fts_tokenizer", self.tokenizer)
        self.db.set_meta("fts_built", "1")
        self.db.set_meta("fts_ready", "1")
        self.available = True
        self.status = "ready"
        self.error = ""

    def _create_table_and_triggers(self) -> None:
        conn = self.db.conn()
        cols = ", ".join(FTS_COLUMNS)
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5("
            f"{cols}, content='messages', content_rowid='id', tokenize='{self.tokenizer}')"
        )
        new_cols = ", ".join(["rowid", *FTS_COLUMNS])
        new_vals = ", ".join(["new.id", *[f"new.{c}" for c in FTS_COLUMNS]])
        old_cols = ", ".join(["rowid", *FTS_COLUMNS])
        old_vals = ", ".join(["old.id", *[f"old.{c}" for c in FTS_COLUMNS]])
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS messages_fts_ai AFTER INSERT ON messages BEGIN "
            f"INSERT INTO messages_fts({new_cols}) VALUES ({new_vals}); END"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS messages_fts_ad AFTER DELETE ON messages BEGIN "
            f"INSERT INTO messages_fts(messages_fts, {old_cols}) VALUES ('delete', {old_vals}); END"
        )
        update_cols = ", ".join(FTS_COLUMNS)
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS messages_fts_au AFTER UPDATE OF {update_cols} ON messages BEGIN "
            f"INSERT INTO messages_fts(messages_fts, {old_cols}) VALUES ('delete', {old_vals}); "
            f"INSERT INTO messages_fts({new_cols}) VALUES ({new_vals}); END"
        )

    def _drop_index(self) -> None:
        conn = self.db.conn()
        for name in ("messages_fts_ai", "messages_fts_ad", "messages_fts_au"):
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        conn.execute("DROP TABLE IF EXISTS messages_fts")

    def _rebuild_rows(self) -> None:
        self.db.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")

    def rebuild(self) -> dict[str, Any]:
        """后台/手动重建索引，幂等。"""
        self.error = ""
        if not self.tokenizer:
            self._probe(None)
            if not self.tokenizer:
                self._disable("当前 SQLite 不支持 FTS5")
                return self.status_public()
        try:
            self._drop_index()
            self._create_table_and_triggers()
            self._rebuild_rows()
            self.db.set_meta("fts_tokenizer", self.tokenizer)
            self.db.set_meta("fts_built", "1")
            self.db.set_meta("fts_ready", "1")
            self.db.set_meta("fts_rebuilt_at", str(int(self.clock())))
            self.available = True
            self.status = "ready"
        except Exception as exc:  # noqa: BLE001
            self._disable(f"重建失败：{exc}")
            log.warning("fts rebuild failed: %s", exc)
        return self.status_public()

    def status_public(self) -> dict[str, Any]:
        return {
            "available": bool(self.available and self.status == "ready"),
            "mode": "fts5" if self.available else "like",
            "tokenizer": self.tokenizer,
            "status": self.status,
            "error": self.error,
        }

    # ---------- 查询辅助 ----------
    @property
    def active(self) -> bool:
        return bool(self.available and self.status == "ready" and self.tokenizer)

    def can_fts(self, term: str) -> bool:
        term = (term or "").strip()
        if not term or not self.active:
            return False
        if self.tokenizer == "trigram":
            return len(term) >= 3
        if self.tokenizer == "unicode61":
            return bool(_ASCII_WORD_RE.match(term)) and len(term) >= 2
        return False

    def match_expr(self, terms: list[tuple[str, str]]) -> str:
        parts: list[str] = []
        for field, term in terms:
            if not self.can_fts(term):
                continue
            prefix = FIELD_COLUMNS.get(field, "")
            phrase = _phrase(term.strip())
            parts.append(f"{prefix} : {phrase}" if prefix else phrase)
        return " AND ".join(parts)

    def healthy_match(self, expr: str) -> bool:
        if not self.active or not expr:
            return False
        try:
            self.db.query("SELECT rowid FROM messages_fts WHERE messages_fts MATCH ? LIMIT 1", (expr,))
            return True
        except sqlite3.Error:
            self.mark_error()
            return False

    def prefilter(self, terms: list[tuple[str, str]], *, alias: str = "m") -> dict[str, Any]:
        """为查询生成可选的 FTS 约束与相关度排序表达式。

        trigram：对 >=3 字符的词追加 FTS 预筛选（与 LIKE 同时满足，LIKE 保证语义一致）。
        unicode61：不追加约束（避免英文子串漏报），只提供 bm25 排序表达式。
        索引异常时返回空结果，由调用方按 LIKE 继续。
        """
        out: dict[str, Any] = {"clauses": [], "params": [], "rank_expr": "", "rank_params": [], "used": False}
        if not terms or not self.active:
            return out
        expr = self.match_expr(terms)
        if not expr:
            return out
        if not self.healthy_match(expr):
            return out
        out["rank_expr"] = (
            "COALESCE((SELECT bm25(messages_fts) FROM messages_fts "
            f"WHERE messages_fts.rowid={alias}.id AND messages_fts MATCH ?), 1e9)"
        )
        out["rank_params"] = [expr]
        if self.tokenizer == "trigram":
            out["clauses"].append(
                f"{alias}.id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?)"
            )
            out["params"].append(expr)
            out["used"] = True
        return out

    def search_tokens(self, q: str, split_fn: Callable[[str], list[str]]) -> list[tuple[str, str]]:
        """把旧 q 语法转成 (字段, 词) 列表，供 FTS 使用；语义仍由 LIKE 保证。"""
        terms: list[tuple[str, str]] = []
        for token in split_fn(q)[:8]:
            key, sep, value = token.partition(":")
            op = key.lower() if sep else ""
            if op and value.strip():
                if op in FIELD_COLUMNS:
                    terms.append((op, value.strip()))
                    continue
                if op in ("has", "is"):
                    continue
            terms.append(("text", token))
        return terms
