"""登录会话与基础限速。"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from typing import Any

from .config import Config
from .db import Database

SESSION_DAYS = 30
SESSION_COOKIE = "xmail_session"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthManager:
    def __init__(self, db: Database, config: Config):
        self.db = db
        self.config = config
        self._fail_lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}

    @property
    def required(self) -> bool:
        return self.config.auth_required

    def is_authenticated(self, token: str | None) -> bool:
        if not self.required:
            return True
        if not token:
            return False
        h = token_hash(token)
        now = self.db.now()
        row = self.db.get_session(h, now)
        if row is None:
            return False
        if now - int(row["last_seen"]) > 3600:
            self.db.touch_session(h, now, now + SESSION_DAYS * 86400)
        return True

    def session_key(self, token: str | None) -> str:
        if not self.required:
            return "local"
        return token_hash(token or "")

    def _blocked(self, ip: str) -> bool:
        now = time.time()
        with self._fail_lock:
            arr = [t for t in self._fails.get(ip, []) if now - t < 300]
            self._fails[ip] = arr
            return len(arr) >= 8

    def login(self, password: str, ip: str) -> str:
        if not self.required:
            return ""
        if self._blocked(ip):
            raise PermissionError("尝试次数过多，请 5 分钟后再试")
        expected = self.config.password.encode("utf-8")
        given = (password or "").encode("utf-8")
        if not hmac.compare_digest(expected, given):
            now = time.time()
            with self._fail_lock:
                self._fails.setdefault(ip, []).append(now)
            raise PermissionError("访问密码不正确")
        with self._fail_lock:
            self._fails.pop(ip, None)
        token = secrets.token_urlsafe(32)
        now_i = self.db.now()
        self.db.purge_sessions(now_i)
        self.db.create_session(token_hash(token), now_i, now_i + SESSION_DAYS * 86400)
        return token

    def logout(self, token: str | None) -> None:
        if token:
            self.db.delete_session(token_hash(token))
