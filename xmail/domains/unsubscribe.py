"""业务域 Mixin：UnsubscribeMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

from .. import net_guard
from ..errors import ApiError
from ..meta import message_meta
from typing import Any
from urllib.parse import urlsplit



class UnsubscribeMixin:
    def _unsubscribe_host(self, url: str) -> str:
        try:
            return (urlsplit(url).hostname or "").lower()[:255]
        except ValueError:
            return ""

    def _audit_unsubscribe(self, message_id: int, host: str, method: str, status: int, success: bool, error: str = "") -> None:
        try:
            self.db.execute(
                "INSERT INTO unsubscribe_log(message_id, host, method, status, success, error, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (int(message_id), host[:255], method[:20], int(status), 1 if success else 0, error[:200], self._now()),
            )
        except Exception:  # noqa: BLE001
            pass

    def _check_unsubscribe_rate(self, message_id: int) -> None:
        now = float(self.clock())
        cutoff = now - 3600
        with self._unsub_lock:
            msg_key = f"m:{int(message_id)}"
            for key in list(self._unsub_hits.keys()):
                hits = [t for t in self._unsub_hits[key] if t > cutoff]
                if hits:
                    self._unsub_hits[key] = hits
                else:
                    self._unsub_hits.pop(key, None)
            if len(self._unsub_hits.get(msg_key, [])) >= 3 or len(self._unsub_hits.get("all", [])) >= 20:
                raise ApiError("退订请求过于频繁，请稍后再试", 429)
            self._unsub_hits.setdefault(msg_key, []).append(now)
            self._unsub_hits.setdefault("all", []).append(now)

    def unsubscribe_message(self, message_id: int, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        row = self._message_row(message_id)
        method = str(data.get("method") or "").strip().lower()
        if method not in ("mailto", "link", "one_click"):
            raise ApiError("不支持的退订方式")
        meta = message_meta(self.db, self.data_dir, row)
        unsub = meta["unsubscribe"]
        if method == "mailto":
            items = unsub.get("mailto") or []
            if not items:
                raise ApiError("该邮件没有可用的退订邮箱", 400)
            item = items[0]
            url = str(item.get("url") or "")
            address = str(item.get("address") or "")
            if not url.lower().startswith("mailto:") or "@" not in address:
                raise ApiError("该邮件没有可用的退订邮箱", 400)
            host = address.rsplit("@", 1)[1].lower()[:255]
            return {"ok": True, "method": "mailto", "action": "mailto", "url": url, "address": address, "host": host}
        if method == "link":
            links = unsub.get("links") or []
            if not links:
                raise ApiError("该邮件没有可用的退订链接", 400)
            url = ""
            for item in links:
                try:
                    parts = urlsplit(item)
                except ValueError:
                    continue
                if parts.scheme.lower() in ("http", "https") and parts.netloc:
                    url = item
                    break
            if not url:
                raise ApiError("该邮件没有可用的退订链接", 400)
            host = self._unsubscribe_host(url)
            return {"ok": True, "method": "link", "action": "link", "url": url, "host": host}
        # one_click
        if not unsub.get("one_click") or not unsub.get("one_click_url"):
            raise ApiError("该邮件不支持一键退订", 400)
        url = str(unsub["one_click_url"])
        self._check_unsubscribe_rate(int(row["id"]))
        host = self._unsubscribe_host(url)
        body = b"List-Unsubscribe=One-Click"
        try:
            resp = net_guard.safe_request(
                "POST", url,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                body=body, timeout=10.0, max_bytes=16384,
                resolver=self.net_resolver, connector=self.net_connector,
                require_https=True, allowed_ports={443}, allowed_methods=("POST",),
            )
        except net_guard.NetGuardError as exc:
            self._audit_unsubscribe(int(row["id"]), host, "one_click", 0, False, str(exc))
            raise ApiError(str(exc), 400) from None
        except net_guard.NetRequestError as exc:
            self._audit_unsubscribe(int(row["id"]), host, "one_click", 0, False, str(exc))
            raise ApiError(str(exc), 502) from None
        success = 200 <= int(resp.status) < 300
        if not success:
            msg = "退订服务返回重定向，未跟随" if 300 <= int(resp.status) < 400 else f"退订服务返回 HTTP {int(resp.status)}"
            self._audit_unsubscribe(int(row["id"]), resp.host or host, "one_click", int(resp.status), False, msg)
            raise ApiError(msg, 502)
        self._audit_unsubscribe(int(row["id"]), resp.host or host, "one_click", int(resp.status), True)
        return {"ok": True, "method": "one_click", "success": True, "status": int(resp.status), "host": resp.host or host}
