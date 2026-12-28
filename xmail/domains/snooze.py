"""业务域 Mixin：SnoozeMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import re

from ..errors import ApiError
from ..worker import cancel_jobs, enqueue_many as enqueue_jobs
from typing import Any



class SnoozeMixin:
    def _normalize_selected_ids(self, ids: Any) -> list[int]:
        if not isinstance(ids, list) or not ids:
            raise ApiError("请选择邮件")
        clean: list[int] = []
        seen: set[int] = set()
        for v in ids:
            try:
                nid = int(v)
            except (TypeError, ValueError):
                continue
            if nid in seen:
                continue
            seen.add(nid)
            clean.append(nid)
            if len(clean) > 5000:
                raise ApiError("一次最多操作 5000 封邮件")
        if not clean:
            raise ApiError("请选择邮件")
        return clean

    def _rows_for_ids(self, clean_ids: list[int]) -> list[Any]:
        rows: list[Any] = []
        for i in range(0, len(clean_ids), 200):
            chunk = clean_ids[i:i + 200]
            placeholders = ",".join("?" for _ in chunk)
            rows.extend(self.db.query(f"SELECT id FROM messages WHERE id IN ({placeholders})", chunk))
        if not rows:
            raise ApiError("邮件不存在", 404)
        return rows

    def _parse_snooze_until(self, value: Any) -> int:
        if isinstance(value, bool):
            raise ApiError("无效的稍后提醒时间")
        if isinstance(value, float):
            if not value.is_integer():
                raise ApiError("无效的稍后提醒时间")
            until = int(value)
        elif isinstance(value, int):
            until = value
        elif isinstance(value, str) and re.fullmatch(r"-?\d{1,15}", value.strip()):
            until = int(value.strip())
        else:
            raise ApiError("无效的稍后提醒时间")
        now = self._now()
        if until <= now:
            raise ApiError("稍后提醒时间必须晚于当前时间")
        if until > now + 10 * 366 * 86400:
            raise ApiError("稍后提醒时间过于遥远")
        return until

    def snooze_messages(self, ids: Any, until: Any) -> dict[str, Any]:
        until_ts = self._parse_snooze_until(until)
        rows = self._rows_for_ids(self._normalize_selected_ids(ids))
        now = self._now()
        row_ids = sorted({int(r["id"]) for r in rows})
        with self.db.tx() as conn:
            conn.executemany(
                "UPDATE messages SET snoozed_until=?, updated_at=? WHERE id=?",
                [(until_ts, now, mid) for mid in row_ids],
            )
            enqueue_jobs(
                self.db, "snooze",
                [({"message_id": mid, "until": until_ts}, f"snooze:{mid}", until_ts) for mid in row_ids],
                now=now, conn=conn,
            )
        self.events.publish("change", {"scope": "messages", "action": "snooze", "ids": row_ids, "until": until_ts})
        self.worker.wake()
        return {"ok": True, "updated": len(row_ids), "until": until_ts}

    def unsnooze_messages(self, ids: Any) -> dict[str, Any]:
        rows = self._rows_for_ids(self._normalize_selected_ids(ids))
        now = self._now()
        row_ids = sorted({int(r["id"]) for r in rows})
        with self.db.tx() as conn:
            conn.executemany(
                "UPDATE messages SET snoozed_until=NULL, updated_at=? WHERE id=?",
                [(now, mid) for mid in row_ids],
            )
            self._cancel_snooze_for_ids(row_ids)
        self.events.publish("change", {"scope": "messages", "action": "unsnooze", "ids": row_ids})
        return {"ok": True, "updated": len(row_ids)}

    def _handle_snooze_due(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            mid = int(payload.get("message_id"))
            until = int(payload.get("until"))
        except (TypeError, ValueError):
            return {"skipped": True}
        now = self._now()
        if until > now:
            raise RuntimeError("尚未到稍后提醒时间")
        with self.db.tx() as conn:
            row = conn.execute(
                "SELECT id, snoozed_until, folder_role, notify_suppressed FROM messages WHERE id=?", (mid,)
            ).fetchone()
            if row is None or row["snoozed_until"] is None or int(row["snoozed_until"]) != until:
                return {"skipped": True}
            cur = conn.execute(
                "UPDATE messages SET snoozed_until=NULL, updated_at=? WHERE id=? AND snoozed_until=?",
                (now, mid, until),
            )
            if cur.rowcount != 1:
                return {"skipped": True}
        notify = not bool(row["notify_suppressed"])
        self.events.publish(
            "change", {"scope": "messages", "action": "snooze_due", "ids": [mid], "notify": notify}
        )
        if notify:
            self.events.publish("notify", {"scope": "snooze", "message_id": mid, "ids": [mid]})
        return {"ok": True}

    @staticmethod
    def _snooze_dedupe_key(message_id: int) -> str:
        return f"snooze:{int(message_id)}"

    def _cancel_snooze_for_ids(self, ids: list[int]) -> int:
        return cancel_jobs(self.db, [self._snooze_dedupe_key(mid) for mid in ids])
