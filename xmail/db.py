"""SQLite 数据层。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

# 当前程序能理解的最高结构版本。旧版本的 user_version 仅作提示，升级判断以 schema_migrations 为准。
SCHEMA_VERSION = 13
SNAPSHOT_KEEP = 3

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


def _add_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _migration_v4(conn: sqlite3.Connection) -> None:
    """基础设置与邮件头元数据。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS settings ("
        "key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS message_meta ("
        "message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE, "
        "reply_to_json TEXT NOT NULL DEFAULT '[]', "
        "unsubscribe_json TEXT NOT NULL DEFAULT '{}', "
        "created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)"
    )


def _migration_v5(conn: sqlite3.Connection) -> None:
    """标签、智能视图、规则 v2、屏蔽发件人与静音。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS labels ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_folded TEXT NOT NULL UNIQUE, "
        "color TEXT NOT NULL DEFAULT '#5d7a6c', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS message_labels ("
        "message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE, "
        "label_id INTEGER NOT NULL REFERENCES labels(id) ON DELETE CASCADE, "
        "created_at INTEGER NOT NULL, PRIMARY KEY (message_id, label_id))"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_message_labels_label ON message_labels(label_id, message_id)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS views ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, icon TEXT NOT NULL DEFAULT 'filter', "
        "filters_json TEXT NOT NULL DEFAULT '{}', sort TEXT NOT NULL DEFAULT 'date', "
        "group_by TEXT NOT NULL DEFAULT 'thread', position INTEGER NOT NULL DEFAULT 0, "
        "scope TEXT NOT NULL DEFAULT 'inbox', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)"
    )
    _add_column(conn, "rules", "conditions_json", "TEXT NOT NULL DEFAULT ''")
    _add_column(conn, "rules", "actions_json", "TEXT NOT NULL DEFAULT ''")
    _add_column(conn, "rules", "stop_processing", "INTEGER NOT NULL DEFAULT 1")
    _add_column(conn, "rules", "priority", "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS sender_blocks ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL DEFAULT 0, "
        "kind TEXT NOT NULL, value TEXT NOT NULL, created_at INTEGER NOT NULL, "
        "UNIQUE(account_id, kind, value))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS thread_mutes ("
        "account_id INTEGER NOT NULL, thread_key TEXT NOT NULL, created_at INTEGER NOT NULL, "
        "PRIMARY KEY (account_id, thread_key))"
    )
    _add_column(conn, "messages", "notify_suppressed", "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_notify ON messages(folder_role, notify_suppressed, date_ts DESC)"
    )


def _migration_v6(conn: sqlite3.Connection) -> None:
    """后台任务与稍后提醒。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS jobs ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}', "
        "dedupe_key TEXT UNIQUE, state TEXT NOT NULL DEFAULT 'pending', run_at INTEGER NOT NULL, "
        "attempts INTEGER NOT NULL DEFAULT 0, lease_until INTEGER, last_error TEXT NOT NULL DEFAULT '', "
        "created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_state_run ON jobs(state, run_at)")
    _add_column(conn, "messages", "snoozed_until", "INTEGER")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_snoozed_until "
        "ON messages(snoozed_until) WHERE snoozed_until IS NOT NULL"
    )


def _migration_v7(conn: sqlite3.Connection) -> None:
    """退订请求审计（不记录完整目标地址，避免泄露令牌）。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS unsubscribe_log ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER NOT NULL, host TEXT NOT NULL, "
        "method TEXT NOT NULL, status INTEGER NOT NULL DEFAULT 0, success INTEGER NOT NULL DEFAULT 0, "
        "error TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_unsubscribe_log_message ON unsubscribe_log(message_id, created_at)")


def _migration_v8(conn: sqlite3.Connection) -> None:
    """线程引用归一化表、定向索引与文件夹对账时间。"""
    from .refs import rows_for_message

    conn.execute(
        "CREATE TABLE IF NOT EXISTS message_refs ("
        "account_id INTEGER NOT NULL, kind INTEGER NOT NULL, ref TEXT NOT NULL, "
        "msg_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE, "
        "PRIMARY KEY(account_id, kind, ref, msg_id)) WITHOUT ROWID"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_message_refs_msg ON message_refs(msg_id)")

    # 按 id 分批回填已有消息的 Message-ID 与引用 token。
    last_id = 0
    while True:
        rows = conn.execute(
            "SELECT id, account_id, message_id, refs, in_reply_to FROM messages "
            "WHERE id>? ORDER BY id LIMIT 1000",
            (last_id,),
        ).fetchall()
        if not rows:
            break
        batch: list[tuple[int, int, str, int]] = []
        for row in rows:
            batch.extend(rows_for_message(
                int(row["account_id"]), int(row["id"]), row["message_id"] or "",
                row["refs"] or "", row["in_reply_to"] or "",
            ))
        if batch:
            conn.executemany(
                "INSERT OR IGNORE INTO message_refs(account_id, kind, ref, msg_id) VALUES(?,?,?,?)",
                batch,
            )
        last_id = int(rows[-1]["id"])

    _add_column(conn, "folders", "last_reconcile_at", "INTEGER")

    # 现有索引追加 id DESC，配合游标与稳定排序。
    for name in (
        "idx_messages_role_date", "idx_messages_role_seen", "idx_messages_role_cat",
        "idx_messages_acct_role", "idx_messages_account_folder_date",
    ):
        conn.execute(f"DROP INDEX IF EXISTS {name}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_role_date "
        "ON messages(folder_role, date_ts DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_role_seen "
        "ON messages(folder_role, seen, date_ts DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_role_cat "
        "ON messages(folder_role, category, date_ts DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_acct_role "
        "ON messages(account_id, folder_role, date_ts DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_account_folder_date "
        "ON messages(account_id, folder, date_ts DESC, id DESC)"
    )

    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_role_id ON messages(folder_role, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_date_id ON messages(date_ts DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_role_thread_date "
        "ON messages(folder_role, thread_key, date_ts DESC, id DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_acct_thread ON messages(account_id, thread_key)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_role_flagged_date "
        "ON messages(folder_role, date_ts DESC, id DESC) WHERE flagged=1"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_role_attach_date "
        "ON messages(folder_role, date_ts DESC, id DESC) WHERE has_attachments=1"
    )
    conn.execute("ANALYZE")


def _migration_v9(conn: sqlite3.Connection) -> None:
    """邮件译文缓存（按邮件、翻译服务与目标语言保存，随邮件删除级联清理）。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS message_translations ("
        "message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE, "
        "provider TEXT NOT NULL DEFAULT 'baidu', target_lang TEXT NOT NULL, "
        "source_hash TEXT NOT NULL DEFAULT '', subject TEXT NOT NULL DEFAULT '', "
        "body_text TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, "
        "PRIMARY KEY(message_id, provider, target_lang))"
    )


def _migration_v10(conn: sqlite3.Connection) -> None:
    """译文缓存保留 HTML 版译文与截断标记。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(message_translations)")}
    if "body_html" not in columns:
        conn.execute("ALTER TABLE message_translations ADD COLUMN body_html TEXT NOT NULL DEFAULT ''")
    if "truncated" not in columns:
        conn.execute("ALTER TABLE message_translations ADD COLUMN truncated INTEGER NOT NULL DEFAULT 0")


def _migration_v11(conn: sqlite3.Connection) -> None:
    """本地翻译字符用量（按北京时间自然日累计，成功请求才计数）。"""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS translation_usage ("
        "day TEXT PRIMARY KEY, chars INTEGER NOT NULL DEFAULT 0, "
        "requests INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL)"
    )


def _migration_v12(conn: sqlite3.Connection) -> None:
    """本地翻译字符用量按翻译平台分开累计。"""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='translation_usage'"
    ).fetchone()
    if exists is None:
        conn.execute(
            "CREATE TABLE translation_usage ("
            "provider TEXT NOT NULL DEFAULT 'baidu', day TEXT NOT NULL, "
            "chars INTEGER NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0, "
            "updated_at INTEGER NOT NULL, PRIMARY KEY(provider, day))"
        )
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(translation_usage)")}
    if "provider" in columns:
        return
    conn.execute("ALTER TABLE translation_usage RENAME TO translation_usage_v11")
    conn.execute(
        "CREATE TABLE translation_usage ("
        "provider TEXT NOT NULL DEFAULT 'baidu', day TEXT NOT NULL, "
        "chars INTEGER NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0, "
        "updated_at INTEGER NOT NULL, PRIMARY KEY(provider, day))"
    )
    conn.execute(
        "INSERT INTO translation_usage(provider, day, chars, requests, updated_at) "
        "SELECT 'baidu', day, chars, requests, updated_at FROM translation_usage_v11"
    )
    conn.execute("DROP TABLE translation_usage_v11")


def _migration_v13(conn: sqlite3.Connection) -> None:
    """跨邮件附件索引：从 messages.attachments_json 回填，后续由入库同步。"""
    from .parser import attachment_kind

    conn.execute(
        "CREATE TABLE IF NOT EXISTS message_attachments ("
        "message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE, "
        "idx INTEGER NOT NULL, filename TEXT NOT NULL DEFAULT '', "
        "content_type TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, "
        "inline INTEGER NOT NULL DEFAULT 0, content_id TEXT NOT NULL DEFAULT '', "
        "kind TEXT NOT NULL DEFAULT 'other', PRIMARY KEY(message_id, idx))"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_message_attachments_kind "
        "ON message_attachments(inline, kind)"
    )
    rows = conn.execute(
        "SELECT id, attachments_json FROM messages "
        "WHERE attachments_json IS NOT NULL AND attachments_json NOT IN ('', '[]')"
    ).fetchall()
    for row in rows:
        try:
            atts = json.loads(row[1])
        except (TypeError, ValueError):
            continue
        if not isinstance(atts, list):
            continue
        message_id = int(row[0])
        for pos, att in enumerate(atts):
            if not isinstance(att, dict):
                continue
            try:
                idx = int(att.get("idx", pos))
                size = int(att.get("size") or 0)
            except (TypeError, ValueError):
                continue
            filename = str(att.get("filename") or "")
            content_type = str(att.get("content_type") or "")
            conn.execute(
                "INSERT OR IGNORE INTO message_attachments("
                "message_id, idx, filename, content_type, size, inline, content_id, kind"
                ") VALUES(?,?,?,?,?,?,?,?)",
                (
                    message_id, idx, filename[:255], content_type[:200], max(0, size),
                    1 if att.get("inline") else 0, str(att.get("content_id") or "")[:255],
                    attachment_kind(filename, content_type),
                ),
            )


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (4, "foundation_settings_meta", _migration_v4),
    (5, "governance_labels_rules", _migration_v5),
    (6, "jobs_and_snooze", _migration_v6),
    (7, "unsubscribe_audit", _migration_v7),
    (8, "thread_refs_and_indexes", _migration_v8),
    (9, "message_translations", _migration_v9),
    (10, "translation_html", _migration_v10),
    (11, "translation_usage", _migration_v11),
    (12, "translation_usage_provider", _migration_v12),
    (13, "attachment_index", _migration_v13),
]


def _sql_casefold(value: Any) -> str:
    return "" if value is None else str(value).casefold()


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self._initialized = False
        self._fts_repair: Callable[[sqlite3.Connection], None] | None = None
        self.init()

    def init(self) -> None:
        with self._init_lock:
            if self._initialized:
                return
            conn = self.conn()
            conn.executescript(SCHEMA)
            self._migrate_framework(conn)
            try:
                conn.execute("PRAGMA optimize")
            except sqlite3.Error:
                pass
            self._initialized = True

    def _migrate_framework(self, conn: sqlite3.Connection) -> None:
        """以 schema_migrations 为唯一升级依据，并在结构迁移前生成数据库快照。"""
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at INTEGER NOT NULL)"
        )
        rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
        applied = {int(r["version"]) for r in rows}
        newest = max(applied) if applied else 0
        if newest > SCHEMA_VERSION:
            raise RuntimeError(
                f"数据库结构版本 {newest} 高于当前程序支持的 {SCHEMA_VERSION}，请升级程序后再启动"
            )
        # 首次接入迁移框架：先做旧版幂等基线，再登记 1-3。
        if newest < 3:
            self._migrate_v3_baseline(conn)
            now = int(time.time())
            with self.tx():
                conn.executemany(
                    "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at) VALUES(?,?,?)",
                    [
                        (1, "baseline_schema", now),
                        (2, "thread_columns", now),
                        (3, "folders_and_roles", now),
                    ],
                )
            applied = {1, 2, 3}
        pending = [(v, name, fn) for v, name, fn in MIGRATIONS if v not in applied]
        if not pending:
            # 用户版本仅作提示；不覆盖已登记的更高版本。
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            return
        self._snapshot_before_migrations(min(v for v, _, _ in pending))
        for version, name, fn in pending:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # 重新检查，避免多进程同时迁移时重复执行。
                exists = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version=?", (version,)
                ).fetchone()
                if exists is None:
                    fn(conn)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, name, applied_at) VALUES(?,?,?)",
                        (version, name, int(time.time())),
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _snapshot_before_migrations(self, target_version: int) -> None:
        if not self.path.is_file() or self.path.stat().st_size == 0:
            return
        backup_dir = self.path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(backup_dir, 0o700)
        except OSError:
            pass
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        dest_path = backup_dir / f"pre-migration-v{target_version}-{stamp}.db"
        dest = sqlite3.connect(str(dest_path))
        try:
            self.conn().backup(dest)
            # 快照转回 DELETE 日志模式，成为可独立还原的单文件，避免附带 -wal/-shm。
            dest.execute("PRAGMA journal_mode=DELETE")
        finally:
            dest.close()
        try:
            os.chmod(dest_path, 0o600)
        except OSError:
            pass
        snapshots = sorted(backup_dir.glob("pre-migration-v*.db"), key=lambda p: (p.stat().st_mtime_ns, p.name))
        for old in snapshots[:-SNAPSHOT_KEEP]:
            try:
                old.unlink()
            except OSError:
                pass

    def _migrate_v3_baseline(self, conn: sqlite3.Connection) -> None:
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
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=20, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            sync_mode = (os.environ.get("XMAIL_SQLITE_SYNCHRONOUS") or "NORMAL").strip().upper()
            if sync_mode not in ("OFF", "NORMAL", "FULL", "EXTRA"):
                sync_mode = "NORMAL"
            conn.execute(f"PRAGMA synchronous={sync_mode}")
            conn.execute("PRAGMA temp_store=MEMORY")
            conn.execute("PRAGMA cache_size=-8000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=20000")
            conn.create_function("xm_casefold", 1, _sql_casefold)
            self._local.conn = conn
        return conn

    def set_fts_repair(self, repair: Callable[[sqlite3.Connection], None] | None) -> None:
        self._fts_repair = repair

    def _repair_broken_fts(self, conn: sqlite3.Connection, exc: BaseException) -> bool:
        """FTS 索引损坏/缺失时移除触发器与坏索引，保证普通读写不受影响。"""
        msg = str(exc).lower()
        if "fts" not in msg or self._fts_repair is None:
            return False
        for name in ("messages_fts_ai", "messages_fts_ad", "messages_fts_au"):
            try:
                conn.execute(f"DROP TRIGGER IF EXISTS {name}")
            except sqlite3.Error:
                pass
        try:
            conn.execute("DROP TABLE IF EXISTS messages_fts")
        except sqlite3.Error:
            pass
        try:
            self._fts_repair(conn)
        except Exception:  # noqa: BLE001
            pass
        return True

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> sqlite3.Cursor:
        conn = self.conn()
        try:
            return conn.execute(sql, params)
        except sqlite3.DatabaseError as exc:
            if not self._repair_broken_fts(conn, exc):
                raise
            return conn.execute(sql, params)

    def executemany(self, sql: str, seq: list[tuple[Any, ...]]) -> sqlite3.Cursor:
        conn = self.conn()
        try:
            return conn.executemany(sql, seq)
        except sqlite3.DatabaseError as exc:
            if not self._repair_broken_fts(conn, exc):
                raise
            return conn.executemany(sql, seq)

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
                conn.execute("PRAGMA optimize")
            except Exception:  # noqa: BLE001
                pass
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._local.conn = None
