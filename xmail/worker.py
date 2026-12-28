"""单线程持久后台任务运行器（jobs 表 + 租约）。

任务处理器在数据库事务外执行，网络调用不得包进事务；租约过期后任务可被
重新领取，失败按退避重试，超过最大次数标记为 failed。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Callable

log = logging.getLogger("xmail.worker")

JobHandler = Callable[[dict[str, Any]], Any]


def enqueue(
    db: Any,
    kind: str,
    payload: dict[str, Any],
    *,
    run_at: int,
    dedupe_key: str | None = None,
    now: int | None = None,
    conn: Any = None,
) -> int:
    """写入或重置一个任务；相同 dedupe_key 复用同一行并回到 pending。"""
    stamp = int(now if now is not None else time.time())
    payload_json = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))

    def _run(c: Any) -> int:
        if dedupe_key is not None:
            c.execute(
                "INSERT INTO jobs(kind, payload_json, dedupe_key, state, run_at, attempts, lease_until, "
                "last_error, created_at, updated_at) VALUES(?,?,?,'pending',?,0,NULL,'',?,?) "
                "ON CONFLICT(dedupe_key) DO UPDATE SET kind=excluded.kind, payload_json=excluded.payload_json, "
                "state='pending', run_at=excluded.run_at, attempts=0, lease_until=NULL, last_error='', "
                "updated_at=excluded.updated_at",
                (kind, payload_json, dedupe_key, int(run_at), stamp, stamp),
            )
            row = c.execute("SELECT id FROM jobs WHERE dedupe_key=?", (dedupe_key,)).fetchone()
            return int(row["id"])
        cur = c.execute(
            "INSERT INTO jobs(kind, payload_json, dedupe_key, state, run_at, attempts, lease_until, "
            "last_error, created_at, updated_at) VALUES(?,?,NULL,'pending',?,0,NULL,'',?,?)",
            (kind, payload_json, int(run_at), stamp, stamp),
        )
        return int(cur.lastrowid)

    if conn is not None:
        return _run(conn)
    if dedupe_key is not None:
        with db.tx() as c:
            return _run(c)
    return _run(db.conn())


def enqueue_many(
    db: Any,
    kind: str,
    items: list[tuple[dict[str, Any], str, int]],
    *,
    now: int | None = None,
    conn: Any = None,
) -> int:
    """批量写入带 dedupe_key 的任务；items 为 (payload, dedupe_key, run_at)。"""
    if not items:
        return 0
    stamp = int(now if now is not None else time.time())
    rows = [
        (kind, json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":")), key, int(run_at), stamp, stamp)
        for payload, key, run_at in items
    ]
    sql = (
        "INSERT INTO jobs(kind, payload_json, dedupe_key, state, run_at, attempts, lease_until, "
        "last_error, created_at, updated_at) VALUES(?,?,?,'pending',?,0,NULL,'',?,?) "
        "ON CONFLICT(dedupe_key) DO UPDATE SET kind=excluded.kind, payload_json=excluded.payload_json, "
        "state='pending', run_at=excluded.run_at, attempts=0, lease_until=NULL, last_error='', "
        "updated_at=excluded.updated_at"
    )
    if conn is not None:
        conn.executemany(sql, rows)
        return len(rows)
    with db.tx() as c:
        c.executemany(sql, rows)
    return len(rows)


def cancel_job(db: Any, dedupe_key: str) -> int:
    cur = db.execute("DELETE FROM jobs WHERE dedupe_key=?", (dedupe_key,))
    return int(cur.rowcount or 0)


def cancel_jobs(db: Any, dedupe_keys: list[str]) -> int:
    keys = [k for k in dedupe_keys if k]
    if not keys:
        return 0
    total = 0
    for i in range(0, len(keys), 400):
        chunk = keys[i:i + 400]
        cur = db.execute(
            "DELETE FROM jobs WHERE dedupe_key IN (" + ",".join("?" for _ in chunk) + ")", chunk
        )
        total += int(cur.rowcount or 0)
    return total


class JobRunner:
    def __init__(
        self,
        db: Any,
        *,
        clock: Callable[[], float] | None = None,
        poll_interval: float = 5.0,
        lease_seconds: int = 60,
        max_attempts: int = 5,
        max_per_tick: int = 50,
        handlers: dict[str, JobHandler] | None = None,
    ):
        self.db = db
        self.clock = clock or time.time
        self.poll_interval = max(0.05, float(poll_interval))
        self.lease_seconds = max(5, int(lease_seconds))
        self.max_attempts = max(1, int(max_attempts))
        self.max_per_tick = max(1, int(max_per_tick))
        self._handlers: dict[str, JobHandler] = dict(handlers or {})
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._run_lock = threading.Lock()

    # ---------- 注册与时间 ----------
    def register(self, kind: str, handler: JobHandler, *, replace: bool = False) -> None:
        prev = self._handlers.get(kind)
        if prev is not None and prev is not handler and not replace:
            raise ValueError(f"任务类型已注册: {kind}")
        self._handlers[kind] = handler

    def now(self) -> int:
        try:
            return int(self.clock())
        except Exception:  # noqa: BLE001
            return int(time.time())

    def wake(self) -> None:
        self._wake.set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ---------- 领取与完成 ----------
    def claim_due(self, now: int | None = None, limit: int = 1) -> list[dict[str, Any]]:
        stamp = int(now if now is not None else self.now())
        lease_until = stamp + self.lease_seconds
        # 空闲时先用只读查询挡掉，避免每轮 poll 都开一次写事务
        due = self.db.query_one(
            "SELECT 1 FROM jobs WHERE "
            "(state='running' AND lease_until IS NOT NULL AND lease_until<=?) OR "
            "(state='pending' AND run_at<=? AND attempts<?) LIMIT 1",
            (stamp, stamp, self.max_attempts),
        )
        if due is None:
            return []
        claimed: list[dict[str, Any]] = []
        with self.db.tx() as conn:
            # 租约过期且已达最大次数的任务标记失败
            conn.execute(
                "UPDATE jobs SET state='failed', lease_until=NULL, updated_at=?, "
                "last_error=CASE WHEN last_error='' THEN '任务租约过期' ELSE last_error END "
                "WHERE state='running' AND lease_until IS NOT NULL AND lease_until<=? AND attempts>=?",
                (stamp, stamp, self.max_attempts),
            )
            rows = conn.execute(
                "SELECT * FROM jobs WHERE ((state='pending' AND run_at<=?) OR "
                "(state='running' AND lease_until IS NOT NULL AND lease_until<=?)) "
                "AND attempts<? ORDER BY run_at, id LIMIT ?",
                (stamp, stamp, self.max_attempts, int(limit)),
            ).fetchall()
            for row in rows:
                cur = conn.execute(
                    "UPDATE jobs SET state='running', attempts=attempts+1, lease_until=?, updated_at=? "
                    "WHERE id=? AND ((state='pending' AND run_at<=?) OR "
                    "(state='running' AND lease_until IS NOT NULL AND lease_until<=?))",
                    (lease_until, stamp, int(row["id"]), stamp, stamp),
                )
                if cur.rowcount != 1:
                    continue
                updated = conn.execute("SELECT * FROM jobs WHERE id=?", (int(row["id"]),)).fetchone()
                if updated is not None:
                    claimed.append(dict(updated))
        return claimed

    def _decode_payload(self, job: dict[str, Any]) -> dict[str, Any]:
        raw = job.get("payload_json") or "{}"
        try:
            payload = json.loads(raw)
        except Exception:  # noqa: BLE001
            return {}
        return payload if isinstance(payload, dict) else {}

    def _finish(self, job: dict[str, Any], state: str, *, error: str = "", run_at: int | None = None) -> None:
        now = self.now()
        lease = job.get("lease_until")
        sets = ["state=?", "lease_until=NULL", "last_error=?", "updated_at=?"]
        params: list[Any] = [state, error[:500], now]
        if run_at is not None:
            sets.append("run_at=?")
            params.append(int(run_at))
        params.extend([int(job["id"]), lease])
        # 仅当仍由本次领取持有（state=running 且租约未变）时写入，避免覆盖重新安排的任务
        self.db.execute(
            f"UPDATE jobs SET {', '.join(sets)} WHERE id=? AND state='running' AND lease_until IS ?",
            params,
        )

    def _execute(self, job: dict[str, Any]) -> bool:
        kind = str(job.get("kind") or "")
        handler = self._handlers.get(kind)
        if handler is None:
            self._finish(job, "failed", error=f"未知任务类型: {kind}")
            return False
        payload = self._decode_payload(job)
        try:
            handler(payload)
        except Exception as exc:  # noqa: BLE001
            log.warning("job %s (%s) failed: %s", job.get("id"), kind, exc)
            attempts = int(job.get("attempts") or 1)
            if attempts >= self.max_attempts:
                self._finish(job, "failed", error=str(exc))
            else:
                delay = min(300, 15 * (2 ** max(0, attempts - 1)))
                self._finish(job, "pending", error=str(exc), run_at=self.now() + delay)
            return False
        self._finish(job, "done")
        return True

    def run_once(self, now: int | None = None) -> int:
        """领取并执行一个到期任务，返回处理数量（0 表示无任务）。"""
        with self._run_lock:
            claimed = self.claim_due(now=now, limit=1)
            if not claimed:
                return 0
            job = claimed[0]
            self._execute(job)
            return 1

    def tick(self, limit: int | None = None) -> int:
        """处理当前到期的任务，最多 limit 个（默认 max_per_tick）。"""
        max_jobs = self.max_per_tick if limit is None else max(1, int(limit))
        handled = 0
        while handled < max_jobs and not self._stop.is_set():
            done = self.run_once()
            if not done:
                break
            handled += done
        return handled

    # ---------- 后台线程 ----------
    def _loop(self) -> None:
        try:
            self.db.conn()
        except Exception:  # noqa: BLE001
            pass
        while not self._stop.is_set():
            try:
                self._wake.clear()
                self.tick()
            except Exception as exc:  # noqa: BLE001
                log.warning("worker tick failed: %s", exc)
            if self._stop.is_set():
                break
            self._wake.wait(self.poll_interval)

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="xmail-worker", daemon=True)
        self._thread.start()
        self.wake()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        self._thread = None
