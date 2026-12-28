"""HTTP/1.1 keep-alive 下早退（401/403/404）不得遗留未读请求体污染下一请求。

回归场景：早退响应若不读也不排走 socket 中的请求体，客户端复用同一连接发下一个请求时，
服务端会把残留 JSON body 拼进下一行请求行，报 501 Unsupported method ('{...}POST')。
"""
from __future__ import annotations

import http.client
import json
import threading

from helpers import make_config
from xmail.server import create_server


def _start_server(tmp_path, features_disabled: str = ""):
    cfg = make_config(tmp_path, host="127.0.0.1", port=0, features_disabled=features_disabled)
    httpd, app = create_server(cfg, start_sync=False)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, app, thread


def _stop_server(httpd, app, thread) -> None:
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)
    app.stop()
    app.service.db.close()


def test_keepalive_post_403_then_get_and_post_on_same_socket(tmp_path):
    httpd, app, thread = _start_server(tmp_path, features_disabled="snooze, translation")
    host, port = httpd.server_address[:2]
    try:
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            # 连续在同一连接上发带 body 且被拒（403 feature_disabled）的 POST
            for i in range(5):
                payload = json.dumps({"ids": [1], "until": 1999999999 + i})
                conn.request("POST", "/api/messages/snooze", body=payload, headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                body = resp.read()
                assert resp.status == 403, (resp.status, body)
                assert json.loads(body)["code"] == "feature_disabled"

                # 紧接同一 socket 发 GET /api/health，必须 200 而非 501
                conn.request("GET", "/api/health")
                r2 = conn.getresponse()
                b2 = r2.read()
                assert r2.status == 200, (i, r2.status, b2)
                assert json.loads(b2) == {"ok": True, "name": "x-mail", "version": "1.0.0"}

            # 同一连接再发一个正常的公开 POST /api/auth/login（带 body）
            conn.request(
                "POST",
                "/api/auth/login",
                body=json.dumps({"password": ""}),
                headers={"Content-Type": "application/json"},
            )
            r3 = conn.getresponse()
            b3 = r3.read()
            assert r3.status in (200, 400, 401), (r3.status, b3)
            assert b"Unsupported method" not in b3
        finally:
            conn.close()
    finally:
        _stop_server(httpd, app, thread)


def test_keepalive_oversized_unread_body_closes_connection_cleanly(tmp_path):
    httpd, app, thread = _start_server(tmp_path)
    host, port = httpd.server_address[:2]
    try:
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            # 不存在的私有路由 404 早退 + 超过 64KB 的未读 body：应主动关闭连接而非粘连
            big = "x" * 80000
            conn.request("POST", "/api/no-such-endpoint-xyz", body=big, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 404
            assert resp.will_close is True
        finally:
            conn.close()
    finally:
        _stop_server(httpd, app, thread)
