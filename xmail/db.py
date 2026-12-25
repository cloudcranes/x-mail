"""SQLite 数据层。"""
from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT 'custom',
    color TEXT NOT NULL DEFAULT '#3d6b5c',
    auth_type TEXT NOT NULL DEFAULT 'password',
    secret_enc TEXT NOT NULL DEFAULT '',
    imap_host TEXT NOT NULL DEFAULT '',
    imap_port INTEGER NOT NULL DEFAULT 993,
    imap_security TEXT NOT NULL DEFAULT 'ssl',
    smtp_host TEXT NOT NULL DEFAULT '',
    smtp_port INTEGER NOT NULL DEFAULT 465,
    smtp_security TEXT NOT NULL DEFAULT 'ssl',
    username TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    sent_folder TEXT,
    trash_folder TEXT,
    imap_delimiter TEXT,
    created_at INTEGER NOT NULL,
    last_sync_at INTEGER,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS folders (
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    uidvalidity INTEGER,
    last_uid INTEGER NOT NULL DEFAULT 0,
    synced_at INTEGER,
    PRIMARY KEY (account_id, name)
);
CREATE TABLE IF NOT EXISTS account_folders (
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'custom',
    delimiter TEXT NOT NULL DEFAULT '',
    synced INTEGER NOT NULL DEFAULT 1,
    updated_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, name)
);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    account_id INTEGER NOT NULL DEFAULT 0,
    match_from TEXT NOT NULL DEFAULT '',
    match_subject TEXT NOT NULL DEFAULT '',
    match_to TEXT NOT NULL DEFAULT '',
    match_has_attachment INTEGER NOT NULL DEFAULT 0,
    match_category TEXT NOT NULL DEFAULT '',
    action_category TEXT NOT NULL DEFAULT '',
    action_star INTEGER NOT NULL DEFAULT 0,
    action_seen INTEGER NOT NULL DEFAULT 0,
    action_move TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    folder TEXT NOT NULL DEFAULT 'INBOX',
    folder_role TEXT NOT NULL DEFAULT 'inbox',
    uid INTEGER,
    uidvalidity INTEGER,
    message_id TEXT NOT NULL DEFAULT '',
    in_reply_to TEXT NOT NULL DEFAULT '',
    refs TEXT NOT NULL DEFAULT '',
    thread_key TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    sender_email TEXT NOT NULL DEFAULT '',
    recipients_to TEXT NOT NULL DEFAULT '[]',
    recipients_cc TEXT NOT NULL DEFAULT '[]',
    date_ts INTEGER NOT NULL DEFAULT 0,
    date_raw TEXT NOT NULL DEFAULT '',
    snippet TEXT NOT NULL DEFAULT '',
    body_text TEXT NOT NULL DEFAULT '',
    body_html TEXT NOT NULL DEFAULT '',
    body_html_images TEXT NOT NULL DEFAULT '',
    has_attachments INTEGER NOT NULL DEFAULT 0,
    attachments_json TEXT NOT NULL DEFAULT '[]',
    code_value TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'important',
    seen INTEGER NOT NULL DEFAULT 0,
    flagged INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0,
    raw_path TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_uid
    ON messages(account_id, folder, uid) WHERE uid IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_messages_account_folder_date
    ON messages(account_id, folder, date_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_folder_date
    ON messages(folder, date_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_mid
    ON messages(account_id, folder, message_id);
CREATE INDEX IF NOT EXISTS idx_messages_folder_seen
    ON messages(folder, seen, date_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_folder_flagged
    ON messages(folder, flagged, date_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_folder_attach
    ON messages(folder, has_attachments, date_ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_folder_cat
    ON messages(folder, category, date_ts DESC);
CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size INTEGER NOT NULL,
    path TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._initialized = False
        self.init()

    def init(self) -> None:
        with self._init_lock:
            if self._initialized:
                return
            conn = self.conn()
            conn.executescript(SCHEMA)
            self._migrate(conn)
            self._initialized = True

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """兼容旧库的轻量迁移：补列、回填 thread_key / folder_role、创建依赖新列的索引。幂等。"""
        from .parser import thread_key_for

        cols = {r["name"] for r in conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "thread_key" not in cols:
            conn.execute("ALTER TABLE messages ADD COLUMN thread_key TEXT NOT NULL DEFAULT ''")
        if "folder_role" not in cols:
            conn.execute("ALTER TABLE messages ADD COLUMN folder_role TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE messages SET folder_role='inbox' WHERE upper(folder)='INBOX'")
            conn.execute(
                "UPDATE messages SET folder_role='sent' WHERE folder_role='' AND (category='sent' OR EXISTS ("
                "SELECT 1 FROM accounts a WHERE a.id=messages.account_id AND a.sent_folder IS NOT NULL "
                "AND a.sent_folder<>'' AND lower(a.sent_folder)=lower(messages.folder)))"
            )
            conn.execute(
                "UPDATE messages SET folder_role='trash' WHERE folder_role='' AND EXISTS ("
                "SELECT 1 FROM accounts a WHERE a.id=messages.account_id AND a.trash_folder IS NOT NULL "
                "AND a.trash_folder<>'' AND lower(a.trash_folder)=lower(messages.folder))"
            )
            conn.execute("UPDATE messages SET folder_role='custom' WHERE folder_role=''")
        now = int(time.time())
        conn.execute(
            "INSERT OR IGNORE INTO account_folders(account_id, name, role, delimiter, synced, updated_at) "
            "SELECT id, 'INBOX', 'inbox', COALESCE(imap_delimiter, ''), 1, ? FROM accounts",
            (now,),
        )
        conn.execute(
            "INSERT OR IGNORE INTO account_folders(account_id, name, role, delimiter, synced, updated_at) "
            "SELECT id, sent_folder, 'sent', COALESCE(imap_delimiter, ''), 1, ? FROM accounts "
            "WHERE sent_folder IS NOT NULL AND sent_folder<>'' AND upper(sent_folder)<>'INBOX'",
            (now,),
        )
        conn.execute(
            "INSERT OR IGNORE INTO account_folders(account_id, name, role, delimiter, synced, updated_at) "
            "SELECT id, trash_folder, 'trash', COALESCE(imap_delimiter, ''), 1, ? FROM accounts "
            "WHERE trash_folder IS NOT NULL AND trash_folder<>''",
            (now,),
        )
        conn.execute(
            "INSERT OR IGNORE INTO account_folders(account_id, name, role, delimiter, synced, updated_at) "
            "SELECT f.account_id, f.name, 'custom', COALESCE(a.imap_delimiter, ''), 1, ? FROM folders f "
            "JOIN accounts a ON a.id=f.account_id",
            (now,),
        )
        while True:
            rows = conn.execute(
                "SELECT id, account_id, subject, message_id, date_ts, sender_email "
                "FROM messages WHERE thread_key='' LIMIT 500"
            ).fetchall()
            if not rows:
                break
            updates = [
                (thread_key_for(r["account_id"], r["subject"], r["message_id"], r["date_ts"], r["sender_email"]), r["id"])
                for r in rows
            ]
            conn.execute("BEGIN")
            try:
                conn.executemany("UPDATE messages SET thread_key=? WHERE id=?", updates)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_folder_thread ON messages(folder, thread_key, date_ts DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_acct_folder_thread ON messages(account_id, folder, thread_key)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_role_date ON messages(folder_role, date_ts DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_role_seen ON messages(folder_role, seen, date_ts DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_role_cat ON messages(folder_role, category, date_ts DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_acct_role ON messages(account_id, folder_role, date_ts DESC)"
        )
        conn.execute("PRAGMA user_version=3")

    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=20, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=20000")
            self._local.conn = conn
        return conn

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> sqlite3.Cursor:
        return self.conn().execute(sql, params)

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> sqlite3.Cursor:
        return self.conn().executemany(sql, seq)

    def query(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> list[sqlite3.Row]:
        return self.conn().execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> sqlite3.Row | None:
        return self.conn().execute(sql, params).fetchone()

    def scalar(self, sql: str, params: tuple[Any, ...] | list[Any] = (), default: Any = None) -> Any:
        row = self.query_one(sql, params)
        if row is None:
            return default
        value = row[0]
        return default if value is None else value

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self.conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    # ---- meta ----
    def get_meta(self, key: str, default: str = "") -> str:
        row = self.query_one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def delete_meta(self, key: str) -> None:
        self.execute("DELETE FROM meta WHERE key=?", (key,))

    # ---- sessions ----
    def create_session(self, token_hash: str, now: int, expires_at: int) -> None:
        self.execute(
            "INSERT INTO sessions(token_hash, created_at, expires_at, last_seen) VALUES(?,?,?,?)",
            (token_hash, now, expires_at, now),
        )

    def get_session(self, token_hash: str, now: int) -> sqlite3.Row | None:
        row = self.query_one("SELECT * FROM sessions WHERE token_hash=?", (token_hash,))
        if row is None:
            return None
        if row["expires_at"] <= now:
            self.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
            return None
        return row

    def touch_session(self, token_hash: str, now: int, expires_at: int) -> None:
        self.execute(
            "UPDATE sessions SET last_seen=?, expires_at=? WHERE token_hash=?",
            (now, expires_at, token_hash),
        )

    def delete_session(self, token_hash: str) -> None:
        self.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def purge_sessions(self, now: int) -> None:
        self.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))

    def now(self) -> int:
        return int(time.time())

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._local.conn = None
