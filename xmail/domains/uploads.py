"""业务域 Mixin：UploadsMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import mimetypes
import os
import re
import uuid

from ..errors import ApiError
from ..limits import MAX_UPLOAD
from ..store import _remove_raw, raw_abs
from ._shared import CTYPE_RE
from typing import Any



class UploadsMixin:
    def cleanup_uploads(self) -> None:
        cutoff = self.db.now() - 24 * 3600
        rows = self.db.query("SELECT id, path FROM uploads WHERE created_at<?", (cutoff,))
        for r in rows:
            try:
                p = raw_abs(self.data_dir, r["path"])
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
            self.db.execute("DELETE FROM uploads WHERE id=?", (r["id"],))

    def create_upload(self, filename: str, content_type: str, data: bytes) -> dict[str, Any]:
        if not data:
            raise ApiError("附件内容为空")
        if len(data) > MAX_UPLOAD:
            raise ApiError("单个附件不能超过 20 MB", 413)
        name = os.path.basename((filename or "").replace("\\", "/")).strip()
        name = re.sub(r"[\x00-\x1f\x7f]", "", name)[:180] or "附件"
        ctype = (content_type or "").strip().lower()
        if not CTYPE_RE.match(ctype):
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        uid = uuid.uuid4().hex
        rel = f"uploads/{uid}.bin"
        raw_abs(self.data_dir, rel).write_bytes(data)
        self.db.execute(
            "INSERT INTO uploads(id, filename, content_type, size, path, created_at) VALUES(?,?,?,?,?,?)",
            (uid, name, ctype, len(data), rel, self.db.now()),
        )
        return {"id": uid, "filename": name, "content_type": ctype, "size": len(data)}

    def delete_upload(self, upload_id: str) -> None:
        row = self.db.query_one("SELECT * FROM uploads WHERE id=?", (upload_id,))
        if row:
            _remove_raw(self.data_dir, row["path"])
            self.db.execute("DELETE FROM uploads WHERE id=?", (upload_id,))
