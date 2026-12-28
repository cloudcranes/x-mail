"""业务域 Mixin：LabelsViewsMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import json
import re
import unicodedata

from .. import query as querymod
from ..errors import ApiError
from ._shared import COLOR_RE
from typing import Any



class LabelsViewsMixin:
    LABEL_COLORS = ("#5d7a6c", "#3b7dd8", "#d98b2b", "#c94f4f", "#8a63d2", "#2f9e8f", "#6c7a89", "#b85c9e")
    MAX_LABELS = 100
    VIEW_SCOPES = {"inbox", "unread", "starred", "attachments", "sent", "archive", "junk", "trash", "snoozed", "all"}
    MAX_VIEWS = 50
    _ICON_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
    PROMO_HIDDEN_VIEWS = {"inbox", "unread", "starred", "attachments"}

    @staticmethod
    def _label_fold(name: str) -> str:
        return unicodedata.normalize("NFKC", name or "").casefold()

    def _label_row(self, label_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM labels WHERE id=?", (int(label_id),))
        if row is None:
            raise ApiError("标签不存在", 404)
        return row

    def _label_public(self, row: Any) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "color": row["color"],
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def list_labels(self) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT l.*, COALESCE(agg.total, 0) AS total, COALESCE(agg.unread, 0) AS unread "
            "FROM labels l LEFT JOIN ("
            "SELECT ml.label_id AS label_id, COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN m.seen=0 THEN 1 ELSE 0 END), 0) AS unread "
            "FROM message_labels ml JOIN messages m ON m.id=ml.message_id "
            "WHERE m.folder_role<>'trash' GROUP BY ml.label_id"
            ") agg ON agg.label_id=l.id ORDER BY lower(l.name), l.id"
        )
        out = []
        for r in rows:
            item = self._label_public(r)
            item["count"] = int(r["total"] or 0)
            item["unread"] = int(r["unread"] or 0)
            out.append(item)
        return {"labels": out}

    def _validate_label_fields(self, data: dict[str, Any], existing: Any = None) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        name = existing["name"] if existing is not None else ""
        if "name" in data or existing is None:
            raw = data.get("name")
            name = unicodedata.normalize("NFC", str(raw or "").strip())
            if not name or len(name) > 40:
                raise ApiError("标签名称需为 1–40 个字符")
            if any(ord(c) < 32 or ord(c) == 127 for c in name):
                raise ApiError("标签名称包含无效字符")
        color = existing["color"] if existing is not None else self.LABEL_COLORS[0]
        if "color" in data or existing is None:
            raw_color = str(data.get("color") or color).strip()
            if not COLOR_RE.match(raw_color):
                if existing is None and "color" not in data:
                    color = self.LABEL_COLORS[0]
                else:
                    raise ApiError("标签颜色格式无效")
            else:
                color = raw_color.lower()
        folded = self._label_fold(name)
        dup = self.db.query_one("SELECT id FROM labels WHERE name_folded=?", (folded,))
        if dup is not None and (existing is None or int(dup["id"]) != int(existing["id"])):
            raise ApiError("标签已存在", 409)
        return {"name": name, "name_folded": folded, "color": color}

    def create_label(self, data: dict[str, Any]) -> dict[str, Any]:
        if int(self.db.scalar("SELECT COUNT(*) FROM labels", default=0)) >= self.MAX_LABELS:
            raise ApiError("标签数量已达上限")
        vals = self._validate_label_fields(data)
        now = self._now()
        cur = self.db.execute(
            "INSERT INTO labels(name, name_folded, color, created_at, updated_at) VALUES(?,?,?,?,?)",
            (vals["name"], vals["name_folded"], vals["color"], now, now),
        )
        item = self._label_public(self._label_row(int(cur.lastrowid)))
        item["count"] = 0
        item["unread"] = 0
        self.events.publish("change", {"scope": "labels"})
        return item

    def update_label(self, label_id: int, data: dict[str, Any]) -> dict[str, Any]:
        row = self._label_row(label_id)
        vals = self._validate_label_fields(data, row)
        self.db.execute(
            "UPDATE labels SET name=?, name_folded=?, color=?, updated_at=? WHERE id=?",
            (vals["name"], vals["name_folded"], vals["color"], self._now(), int(label_id)),
        )
        self.events.publish("change", {"scope": "labels"})
        return self._label_public(self._label_row(label_id))

    def delete_label(self, label_id: int) -> None:
        self._label_row(label_id)
        self.db.execute("DELETE FROM labels WHERE id=?", (int(label_id),))
        self.events.publish("change", {"scope": "labels"})

    def _view_public(self, row: Any, known_label_ids: set[int] | None = None) -> dict[str, Any]:
        try:
            raw = json.loads(row["filters_json"] or "{}")
            norm = querymod.normalize_filters(raw)
            valid_filters = True
        except Exception:  # noqa: BLE001
            norm = {"filters": [], "match": "all", "sort": "date"}
            valid_filters = False
        label_ids: list[int] = []
        for item in norm["filters"]:
            if item["field"] == "label":
                vals = item["value"] if isinstance(item["value"], list) else [item["value"]]
                for v in vals:
                    if int(v) not in label_ids:
                        label_ids.append(int(v))
        missing: list[int] = []
        if label_ids:
            if known_label_ids is None:
                marks = ",".join("?" for _ in label_ids)
                known_label_ids = {
                    int(r["id"]) for r in self.db.query(f"SELECT id FROM labels WHERE id IN ({marks})", label_ids)
                }
            missing = [i for i in label_ids if i not in known_label_ids]
        scope = str(row["scope"] or "inbox")
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "icon": row["icon"],
            "scope": scope,
            "filters": {"filters": norm["filters"], "match": norm["match"]},
            "sort": row["sort"],
            "group_by": row["group_by"],
            "position": int(row["position"] or 0),
            "valid": bool(valid_filters and not missing),
            "missing_labels": missing,
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def list_views(self) -> dict[str, Any]:
        rows = self.db.query("SELECT * FROM views ORDER BY position, id")
        known_labels = {int(r["id"]) for r in self.db.query("SELECT id FROM labels")}
        return {"views": [self._view_public(r, known_labels) for r in rows]}

    def _view_row(self, view_id: int) -> Any:
        row = self.db.query_one("SELECT * FROM views WHERE id=?", (int(view_id),))
        if row is None:
            raise ApiError("视图不存在", 404)
        return row

    def _validate_view_fields(self, data: dict[str, Any], existing: Any = None) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        base = dict(existing) if existing is not None else {}
        name = str(data.get("name", base.get("name", "")) or "").strip()
        if not name or len(name) > 60 or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise ApiError("视图名称需为 1–60 个字符")
        icon = str(data.get("icon", base.get("icon", "filter")) or "filter").strip()
        if not self._ICON_RE.match(icon):
            raise ApiError("视图图标无效")
        scope = str(data.get("scope", base.get("scope", "inbox")) or "inbox").strip().lower()
        if scope not in self.VIEW_SCOPES:
            raise ApiError("无效的视图范围")
        group_by = str(data.get("group_by", base.get("group_by", "thread")) or "thread").strip().lower()
        if group_by not in ("thread", "message"):
            raise ApiError("无效的分组方式")
        raw_filters = data.get("filters", base.get("filters_json", "{}"))
        try:
            if isinstance(raw_filters, str):
                saved = json.loads(raw_filters or "{}")
            else:
                saved = raw_filters
            norm = querymod.normalize_filters(saved)
        except (ValueError, TypeError) as exc:
            raise ApiError(str(exc) or "筛选条件格式错误") from None
        sort = str(data.get("sort", base.get("sort", norm.get("sort") or "date")) or "date").strip().lower()
        if sort not in ("date", "relevance"):
            raise ApiError("无效的排序方式")
        label_ids: list[int] = []
        for item in norm["filters"]:
            if item["field"] == "label":
                vals = item["value"] if isinstance(item["value"], list) else [item["value"]]
                for v in vals:
                    if int(v) not in label_ids:
                        label_ids.append(int(v))
        if label_ids:
            marks = ",".join("?" for _ in label_ids)
            found = {int(r["id"]) for r in self.db.query(f"SELECT id FROM labels WHERE id IN ({marks})", label_ids)}
            missing = [i for i in label_ids if i not in found]
            if missing:
                raise ApiError("标签不存在", 404)
        position = data.get("position", base.get("position", 0))
        try:
            position = int(position or 0)
        except (TypeError, ValueError):
            raise ApiError("视图排序值无效") from None
        stored = {"filters": norm["filters"], "match": norm["match"]}
        return {
            "name": name, "icon": icon, "scope": scope, "group_by": group_by, "sort": sort,
            "filters_json": json.dumps(stored, ensure_ascii=False), "position": position,
        }

    def create_view(self, data: dict[str, Any]) -> dict[str, Any]:
        if int(self.db.scalar("SELECT COUNT(*) FROM views", default=0)) >= self.MAX_VIEWS:
            raise ApiError("视图数量已达上限")
        vals = self._validate_view_fields(data)
        if "position" not in data or data.get("position") is None:
            vals["position"] = int(self.db.scalar("SELECT COALESCE(MAX(position), -1)+1 FROM views", default=0))
        now = self._now()
        cur = self.db.execute(
            "INSERT INTO views(name, icon, filters_json, sort, group_by, position, scope, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (vals["name"], vals["icon"], vals["filters_json"], vals["sort"], vals["group_by"],
             vals["position"], vals["scope"], now, now),
        )
        self.events.publish("change", {"scope": "views"})
        return self._view_public(self._view_row(int(cur.lastrowid)))

    def update_view(self, view_id: int, data: dict[str, Any]) -> dict[str, Any]:
        row = self._view_row(view_id)
        vals = self._validate_view_fields(data, row)
        self.db.execute(
            "UPDATE views SET name=?, icon=?, filters_json=?, sort=?, group_by=?, position=?, scope=?, updated_at=? "
            "WHERE id=?",
            (vals["name"], vals["icon"], vals["filters_json"], vals["sort"], vals["group_by"],
             vals["position"], vals["scope"], self._now(), int(view_id)),
        )
        self.events.publish("change", {"scope": "views"})
        return self._view_public(self._view_row(view_id))

    def delete_view(self, view_id: int) -> None:
        self._view_row(view_id)
        self.db.execute("DELETE FROM views WHERE id=?", (int(view_id),))
        self.events.publish("change", {"scope": "views"})

    def reorder_views(self, ids: Any) -> dict[str, Any]:
        if not isinstance(ids, list):
            raise ApiError("排序参数无效")
        clean: list[int] = []
        for raw in ids:
            try:
                vid = int(raw)
            except (TypeError, ValueError):
                raise ApiError("排序参数无效") from None
            if vid not in clean:
                clean.append(vid)
        if len(clean) > self.MAX_VIEWS:
            raise ApiError("排序参数无效")
        with self.db.tx():
            for pos, vid in enumerate(clean):
                self.db.execute(
                    "UPDATE views SET position=?, updated_at=? WHERE id=? AND EXISTS (SELECT 1 FROM views WHERE id=?)",
                    (pos, self._now(), vid, vid),
                )
        self.events.publish("change", {"scope": "views"})
        return self.list_views()

    def _promo_hidden(self, view: str, category: str) -> bool:
        return not category and view in self.PROMO_HIDDEN_VIEWS
