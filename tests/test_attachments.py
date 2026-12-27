"""附件中心：分类、索引、筛选分页、跨邮件 ZIP 与内联预览。"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import zipfile

import pytest

from helpers import add_account, make_raw
from xmail import db as dbmod
from xmail import parser, store
from xmail.service import ApiError, MailService  # noqa: F401

BASE_TS = 1_700_000_000
PNG = b"\x89PNG\r\n\x1a\n" + b"demo-png"
PDF = b"%PDF-1.4 demo"
ZIP = b"PK\x03\x04demo-zip"
MP4 = b"\x00\x00\x00\x18ftypmp42"
BIN = b"misc-binary"


def test_attachment_helpers_classify_and_sniff():
    assert parser.attachment_kind("photo.PNG", "application/octet-stream") == "image"
    assert parser.attachment_kind("报告.pdf", "application/pdf") == "document"
    assert parser.attachment_kind("notes.txt", "text/plain") == "document"
    assert parser.attachment_kind("archive.zip", "application/zip") == "archive"
    assert parser.attachment_kind("clip.mp4", "video/mp4") == "media"
    assert parser.attachment_kind("misc.bin", "application/octet-stream") == "other"
    assert parser.attachment_kind("表.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet") == "document"

    assert parser.sniff_inline_image(PNG) == "image/png"
    assert parser.sniff_inline_image(b"\xff\xd8\xff\xe0jpeg") == "image/jpeg"
    assert parser.sniff_inline_image(b"GIF89a") == "image/gif"
    assert parser.sniff_inline_image(b"RIFF\x00\x00\x00\x00WEBP") == "image/webp"
    assert parser.sniff_inline_image(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>") == ""
    assert parser.sniff_inline_image(b"") == ""

    assert parser.can_thumbnail("photo.png", "image/png", len(PNG)) is True
    assert parser.can_thumbnail("photo.jpg", "application/octet-stream", 10) is True
    assert parser.can_thumbnail("vector.svg", "image/svg+xml", 10) is False
    assert parser.can_thumbnail("photo.png", "image/png", 0) is False
    assert parser.can_thumbnail("photo.png", "image/png", parser.THUMBNAIL_MAX_BYTES + 1) is False
    assert parser.can_thumbnail("report.pdf", "application/pdf", 10) is False


def test_migration_v13_backfills_attachment_index(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "backfill.db"))
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, attachments_json TEXT NOT NULL DEFAULT '[]')")
    payload = json.dumps([
        {"idx": 0, "filename": "report.pdf", "content_type": "application/pdf", "size": 12, "inline": False, "content_id": ""},
        {"idx": 1, "filename": "logo.png", "content_type": "image/png", "size": 8, "inline": True, "content_id": "logo"},
    ])
    conn.execute("INSERT INTO messages(id, attachments_json) VALUES(1, ?)", (payload,))
    conn.execute("INSERT INTO messages(id, attachments_json) VALUES(2, 'not json')")
    conn.execute("INSERT INTO messages(id, attachments_json) VALUES(3, '{}')")
    conn.commit()

    dbmod._migration_v13(conn)
    rows = conn.execute(
        "SELECT message_id, idx, filename, inline, kind FROM message_attachments ORDER BY message_id, idx"
    ).fetchall()
    assert rows == [
        (1, 0, "report.pdf", 0, "document"),
        (1, 1, "logo.png", 1, "image"),
    ]
    conn.close()


def test_ingest_syncs_attachment_index_and_cascades(service):
    acc = add_account(service)
    raw = make_raw(
        "带附件", "正文",
        html='<p><img src="cid:c1"></p>',
        inline_images=[("c1", "image/png", PNG)],
        attachments=[("报告.pdf", "application/pdf", PDF), ("图.png", "image/png", PNG)],
    )
    mid = store.ingest_message(service.db, service.data_dir, acc["id"], "INBOX", raw, uid=7)
    rows = service.db.query(
        "SELECT idx, filename, inline, kind FROM message_attachments WHERE message_id=? ORDER BY idx", (mid,)
    )
    assert len(rows) == 3
    by_name = {r["filename"]: r for r in rows}
    assert by_name["报告.pdf"]["kind"] == "document" and by_name["报告.pdf"]["inline"] == 0
    assert by_name["图.png"]["kind"] == "image" and by_name["图.png"]["inline"] == 0
    assert any(r["inline"] == 1 for r in rows)

    raw2 = make_raw(
        "带附件", "正文更新",
        attachments=[("新文件.txt", "text/plain", b"new")],
    )
    mid2 = store.ingest_message(service.db, service.data_dir, acc["id"], "INBOX", raw2, uid=7)
    assert mid2 == mid
    rows = service.db.query(
        "SELECT filename, inline, kind FROM message_attachments WHERE message_id=? ORDER BY idx", (mid,)
    )
    assert [(r["filename"], r["inline"], r["kind"]) for r in rows] == [("新文件.txt", 0, "document")]

    row = service.db.query_one("SELECT * FROM messages WHERE id=?", (mid,))
    store.delete_message_rows(service.db, service.data_dir, [row])
    assert service.db.scalar("SELECT COUNT(*) FROM message_attachments WHERE message_id=?", (mid,)) == 0


def _seed_list_messages(service):
    acc1 = add_account(service, email="one@example.com", display_name="账户一")
    acc2 = add_account(service, email="two@example.com", display_name="账户二")
    m1 = store.ingest_message(
        service.db, service.data_dir, acc1["id"], "INBOX",
        make_raw(
            "带附件邮件", "正文", date_ts=BASE_TS + 100,
            html='<p><img src="cid:c1"></p>',
            inline_images=[("c1", "image/png", PNG)],
            attachments=[("报告.pdf", "application/pdf", PDF), ("照片.PNG", "image/png", PNG)],
        ),
        uid=1,
    )
    m2 = store.ingest_message(
        service.db, service.data_dir, acc1["id"], "Archive",
        make_raw(
            "归档附件", "正文", date_ts=BASE_TS + 200,
            attachments=[
                ("归档.zip", "application/zip", ZIP),
                ("片段.mp4", "video/mp4", MP4),
                ("杂项.bin", "application/octet-stream", BIN),
            ],
        ),
        uid=2, folder_role="archive",
    )
    m3 = store.ingest_message(
        service.db, service.data_dir, acc1["id"], "Junk",
        make_raw("垃圾附件", "正文", date_ts=BASE_TS + 300, attachments=[("垃圾.txt", "text/plain", b"junk")]),
        uid=3, folder_role="junk",
    )
    m4 = store.ingest_message(
        service.db, service.data_dir, acc1["id"], "Trash",
        make_raw("已删附件", "正文", date_ts=BASE_TS + 400, attachments=[("已删.txt", "text/plain", b"trash")]),
        uid=4, folder_role="trash",
    )
    m5 = store.ingest_message(
        service.db, service.data_dir, acc2["id"], "INBOX",
        make_raw("第二账户", "正文", date_ts=BASE_TS + 150, attachments=[("第二个.txt", "text/plain", b"second")]),
        uid=1,
    )
    m6 = store.ingest_message(
        service.db, service.data_dir, acc1["id"], "INBOX",
        make_raw("旧邮件", "正文", date_ts=BASE_TS - 100, attachments=[("旧文件.txt", "text/plain", b"old")]),
        uid=5,
    )
    return acc1, acc2, (m1, m2, m3, m4, m5, m6)


def test_list_attachments_filters_pagination_and_snapshot(service):
    acc1, acc2, (m1, m2, m3, m4, m5, m6) = _seed_list_messages(service)
    res = service.list_attachments({})
    assert res["total"] == 7
    assert len(res["items"]) == 7
    assert res["total_size"] == sum(it["size"] for it in res["items"])
    assert res["as_of_id"] > 0
    names = [it["filename"] for it in res["items"]]
    assert names[:3] == ["归档.zip", "片段.mp4", "杂项.bin"]
    assert names[3] == "第二个.txt"
    assert set(names[4:6]) == {"报告.pdf", "照片.PNG"}
    assert names[6] == "旧文件.txt"
    photo = next(it for it in res["items"] if it["filename"] == "照片.PNG")
    assert photo["kind"] == "image" and photo["thumbnail"] is True
    assert photo["message_id"] == m1 and photo["account_id"] == acc1["id"]
    assert photo["subject"] == "带附件邮件" and photo["sender_email"] == "sender@example.com"
    assert all(it["filename"] not in ("垃圾.txt", "已删.txt") for it in res["items"])
    assert service.overview()["attachment_total"] == 7

    assert service.list_attachments({"q": "报告"})["total"] == 1
    assert service.list_attachments({"q": ".png"})["items"][0]["filename"] == "照片.PNG"
    assert service.list_attachments({"q": "%"})["total"] == 0
    assert service.list_attachments({"kind": "image"})["total"] == 1
    assert service.list_attachments({"kind": "document"})["total"] == 3
    assert service.list_attachments({"kind": "archive"})["total"] == 1
    assert service.list_attachments({"kind": "media"})["total"] == 1
    assert service.list_attachments({"kind": "other"})["total"] == 1
    assert service.list_attachments({"account_id": acc2["id"]})["total"] == 1
    assert service.list_attachments({"date_from": BASE_TS + 150, "date_to": BASE_TS + 150})["total"] == 1
    assert service.list_attachments({"date_from": BASE_TS + 100, "date_to": BASE_TS + 150})["total"] == 3
    assert service.list_attachments({"date_from": BASE_TS + 201})["total"] == 0

    p1 = service.list_attachments({"limit": 2})
    assert len(p1["items"]) == 2 and p1["next_cursor"] and p1["total"] == 7
    new_mid = store.ingest_message(
        service.db, service.data_dir, acc1["id"], "INBOX",
        make_raw("新邮件", "正文", date_ts=BASE_TS + 500, attachments=[("新邮件.txt", "text/plain", b"new")]),
        uid=99,
    )
    p2 = service.list_attachments({"limit": 10, "cursor": p1["next_cursor"], "as_of_id": p1["as_of_id"]})
    combined = p1["items"] + p2["items"]
    assert len(combined) == 7
    assert all(it["message_id"] != new_mid for it in combined)
    assert len({(it["message_id"], it["idx"]) for it in combined}) == 7
    assert p2["total"] == 7
    fresh = service.list_attachments({"limit": 10})
    assert fresh["total"] == 8 and fresh["items"][0]["filename"] == "新邮件.txt"
    assert service.overview()["attachment_total"] == 8

    for params in (
        {"kind": "bogus"}, {"date_from": "x"}, {"date_to": "-1"},
        {"account_id": "abc"}, {"cursor": "1:2"}, {"cursor": "a:b:c"},
        {"as_of_id": "-1"},
    ):
        with pytest.raises(ApiError) as exc:
            service.list_attachments(params)
        assert exc.value.status == 400
    with pytest.raises(ApiError) as exc:
        service.list_attachments({"date_from": 200, "date_to": 100})
    assert exc.value.status == 400


def test_get_attachments_zip_many_cross_message_dedupe_and_errors(service):
    acc = add_account(service)
    m1 = store.ingest_message(
        service.db, service.data_dir, acc["id"], "INBOX",
        make_raw(
            "第一封", "正文", date_ts=BASE_TS + 10,
            attachments=[("报告.pdf", "application/pdf", b"first"), ("同名.txt", "text/plain", b"one")],
        ),
        uid=1,
    )
    m2 = store.ingest_message(
        service.db, service.data_dir, acc["id"], "INBOX",
        make_raw(
            "第二封", "正文", date_ts=BASE_TS + 20,
            attachments=[("报告.pdf", "application/pdf", b"second"), ("同名.txt", "text/plain", b"two")],
        ),
        uid=2,
    )
    items = service.list_attachments({})["items"]
    selected = [{"message_id": it["message_id"], "idx": it["idx"]} for it in items]
    name, data = service.get_attachments_zip_many(selected + [{"message_id": 99999, "idx": 0}])
    assert re.fullmatch(r"附件-\d{8}-\d{4}\.zip", name)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        assert {"报告.pdf", "报告 (2).pdf", "同名.txt", "同名 (2).txt"} <= names
        assert {zf.read("报告.pdf"), zf.read("报告 (2).pdf")} == {b"first", b"second"}
        assert {zf.read("同名.txt"), zf.read("同名 (2).txt")} == {b"one", b"two"}

    with pytest.raises(ApiError) as exc:
        service.get_attachments_zip_many([{"message_id": 99999, "idx": 0}])
    assert exc.value.status == 404
    with pytest.raises(ApiError) as exc:
        service.get_attachments_zip_many([])
    assert exc.value.status == 400
    with pytest.raises(ApiError) as exc:
        service.get_attachments_zip_many([{"message_id": m1, "idx": 0}] * 201)
    assert exc.value.status == 400
    with pytest.raises(ApiError) as exc:
        service.get_attachments_zip_many([{"message_id": "bad", "idx": 0}])
    assert exc.value.status == 400
    assert m1 != m2


def test_get_attachment_inline_sniffs_and_enforces_limits(service, monkeypatch):
    import xmail.service as service_mod

    acc = add_account(service)
    mid = store.ingest_message(
        service.db, service.data_dir, acc["id"], "INBOX",
        make_raw(
            "图片与文档", "正文", date_ts=BASE_TS,
            attachments=[("pic.png", "application/octet-stream", PNG), ("doc.pdf", "application/pdf", PDF)],
        ),
        uid=1,
    )
    items = service.list_attachments({})["items"]
    by_name = {it["filename"]: it for it in items}
    assert by_name["pic.png"]["thumbnail"] is True
    fname, ctype, data = service.get_attachment_inline(
        by_name["pic.png"]["message_id"], by_name["pic.png"]["idx"]
    )
    assert (fname, ctype, data) == ("pic.png", "image/png", PNG)

    with pytest.raises(ApiError) as exc:
        service.get_attachment_inline(by_name["doc.pdf"]["message_id"], by_name["doc.pdf"]["idx"])
    assert exc.value.status == 415

    monkeypatch.setattr(service_mod, "THUMBNAIL_MAX_BYTES", 4)
    with pytest.raises(ApiError) as exc:
        service.get_attachment_inline(by_name["pic.png"]["message_id"], by_name["pic.png"]["idx"])
    assert exc.value.status == 413
    assert mid
