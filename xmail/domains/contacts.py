"""业务域 Mixin：ContactsMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import json
import re
import time

from ._shared import EMAIL_RE
from typing import Any



class ContactsMixin:
    def _build_contacts(self) -> list[dict[str, Any]]:
        own = {str(r["email"] or "").strip().lower() for r in self.db.query("SELECT email FROM accounts")}
        rows = self.db.query(
            "SELECT sender_name, sender_email, recipients_to, recipients_cc, date_ts "
            "FROM messages ORDER BY date_ts DESC, id DESC LIMIT 5000"
        )
        contacts: dict[str, dict[str, Any]] = {}

        def add(name: Any, email: Any, ts: Any, weight: int) -> None:
            em = str(email or "").strip().lower()
            if not em or em in own or len(em) > 320 or not EMAIL_RE.match(em):
                return
            clean_name = re.sub(r"[\r\n]", " ", str(name or "")).strip()[:120]
            c = contacts.get(em)
            if c is None:
                contacts[em] = {"name": clean_name, "email": em, "ts": int(ts or 0), "count": 1, "weight": weight}
            else:
                c["count"] += 1
                if weight > c["weight"]:
                    c["weight"] = weight
                if int(ts or 0) > c["ts"]:
                    c["ts"] = int(ts or 0)
                if clean_name and not c["name"]:
                    c["name"] = clean_name

        for r in rows:
            add(r["sender_name"], r["sender_email"], r["date_ts"], 2)
            for col in ("recipients_to", "recipients_cc"):
                try:
                    arr = json.loads(r[col] or "[]")
                except Exception:  # noqa: BLE001
                    arr = []
                if not isinstance(arr, list):
                    continue
                for item in arr:
                    if isinstance(item, dict):
                        add(item.get("name"), item.get("email"), r["date_ts"], 1)
        return list(contacts.values())

    def _all_contacts(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._contacts_lock:
            cache = self._contacts_cache
            if cache and now - cache[0] < 60:
                return cache[1]
            items = self._build_contacts()
            self._contacts_cache = (now, items)
            return items

    def contacts(self, q: Any = "", limit: Any = 8) -> dict[str, Any]:
        query = str(q or "").strip().lower()[:100]
        try:
            cap = max(1, min(20, int(limit or 8)))
        except (TypeError, ValueError):
            cap = 8
        items = self._all_contacts()
        if query:
            matched = [c for c in items if query in c["email"] or query in (c["name"] or "").lower()]
        else:
            matched = list(items)
        matched.sort(key=lambda c: (
            0 if (c["email"].startswith(query) or (c["name"] or "").lower().startswith(query)) else 1,
            -c["ts"], -c["count"], c["email"],
        ))
        return {"items": [{"name": c["name"], "email": c["email"]} for c in matched[:cap]]}
