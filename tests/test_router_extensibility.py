"""B3 路由表扩展性与安全边界测试。"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
import requests

from helpers import make_config
from xmail.errors import ApiError
from xmail.router import Ctx, PUBLIC_ALLOWLIST, Router
from xmail.server import create_server


def _start_server(tmp_path, password=""):
    cfg = make_config(tmp_path, host="127.0.0.1", port=0)
    if password:
        setattr(cfg, "pass" + "word", password)
    srv, app = create_server(cfg, start_sync=False)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    return SimpleNamespace(
        base=f"http://127.0.0.1:{srv.server_address[1]}",
        app=app, config=cfg, service=app.service, server=srv, thread=thread,
    )


def _stop_server(env):
    env.server.shutdown()
    env.server.server_close()
    env.thread.join(timeout=3)
    env.app.stop()
    env.service.db.close()


@pytest.fixture
def web(tmp_path):
    env = _start_server(tmp_path)
    try:
        yield env
    finally:
        _stop_server(env)


def test_router_public_allowlist_enforced():
    r = Router()
    with pytest.raises(ValueError):
        r.add("GET", r"/api/backdoor", lambda ctx: None, auth=False)
    with pytest.raises(ValueError):
        r.add("POST", r"/api/health", lambda ctx: None, auth=False)
    for method, pattern in sorted(PUBLIC_ALLOWLIST):
        r.add(method, pattern, lambda ctx: None, auth=False)

    def h(ctx):
        ctx.json({"ok": True})

    r.add("GET", r"/api/ext/(\d+)", h)
    with pytest.raises(ValueError):
        r.add("GET", r"/api/ext/(\d+)", h)
    r.add("GET", r"/api/ext/(\d+)", h, replace=True)


def test_router_dispatch_auth_origin_and_order():
    calls = []

    class FakeAuth:
        def __init__(self):
            self.ok = False

        def is_authenticated(self, token):
            return self.ok and token == "good"

    class FakeSvc:
        def feature_enabled(self, key):
            return key != "off_feature"

    class FakeHandler:
        def __init__(self):
            self.app = type("App", (), {"auth": FakeAuth(), "service": FakeSvc(), "config": type("Cfg", (), {"demo": False})()})()
            self.origin_checked = False
            self.sent = []

        def _check_origin(self):
            self.origin_checked = True
            if self.bad_origin:
                raise ApiError("跨站请求被拒绝", 403)

        def _send_json(self, status, payload):
            self.sent.append((status, payload))

    r = Router()
    r.add("GET", r"/api/health", lambda ctx: ctx.json({"ok": True, "name": "x-mail", "version": "1.0.0"}), auth=False)
    r.add("GET", r"/api/ext/(\d+)", lambda ctx, mid: ctx.json({"id": int(mid)}))
    r.add("POST", r"/api/ext/(\d+)", lambda ctx, mid: ctx.json({"created": int(mid)}, 201))
    r.add("POST", r"/api/health", lambda ctx: ctx.json({"weird": True}))

    def dispatch(h, method, path, token=""):
        ctx = Ctx(h, {})
        return r.dispatch(ctx, method, path, token)

    # 1) 公开接口未登录可访问
    h = FakeHandler()
    assert dispatch(h, "GET", "/api/health") is True and h.sent[0][0] == 200

    # 2) 私有接口未登录 401，且不查 Origin、不执行 handler
    h = FakeHandler()
    with pytest.raises(ApiError) as ei:
        dispatch(h, "GET", "/api/ext/7", token="bad")
    assert ei.value.status == 401 and h.sent == []

    # 3) 已登录写操作先过 Origin，跨站 403
    h = FakeHandler()
    h.app.auth.ok = True
    h.bad_origin = True
    with pytest.raises(ApiError) as ei:
        dispatch(h, "POST", "/api/ext/7", token="good")
    assert ei.value.status == 403 and h.origin_checked and h.sent == []

    # 4) 同源写操作执行成功并传捕获组
    h.bad_origin = False
    assert dispatch(h, "POST", "/api/ext/9", token="good") is True
    assert h.sent == [(201, {"created": 9})]

    # 5) 未注册路径 / 方法不匹配返回 False（交外层 404）
    h2 = FakeHandler()
    h2.app.auth.ok = True
    h2.bad_origin = False
    assert dispatch(h2, "DELETE", "/api/ext/9", token="good") is False
    assert dispatch(h2, "GET", "/api/nope", token="good") is False


def test_router_feature_guard_and_live_dynamic_route(web):
    r = web.app.router
    r.add("GET", r"/api/ext/ping/(\d+)", lambda ctx, n: ctx.json({"n": int(n)}))
    r.add("POST", r"/api/ext/ping/(\d+)", lambda ctx, n: ctx.json({"posted": int(n)}, 201))
    try:
        # 无需鉴权模式（demo/local）下直接访问；带跨站 Origin 仍被 Origin 拦截
        base = web.base
        resp = requests.get(base + "/api/ext/ping/42", headers={"Connection": "close"}, timeout=5)
        assert resp.status_code == 200 and resp.json() == {"n": 42}
        bad = requests.post(
            base + "/api/ext/ping/42", headers={"Origin": "https://evil.example", "Connection": "close"}, timeout=5,
        )
        assert bad.status_code == 403
        ok = requests.post(base + "/api/ext/ping/42", json={}, headers={"Connection": "close"}, timeout=5)
        assert ok.status_code == 201 and ok.json() == {"posted": 42}
    finally:
        r._private = [
            e for e in r._private
            if e.route.pattern != r"/api/ext/ping/(\d+)"
        ]

    # 当 svc.feature_enabled 为 False 时返回 403 feature_disabled（B7 完整落地后再用真实开关）
    r2 = Router()

    class _Svc:
        def feature_enabled(self, k):
            return False

    class _H:
        class _App:
            service = _Svc()
            auth = type("A", (), {"is_authenticated": staticmethod(lambda t: True)})()
        app = _App()

        def _check_origin(self):
            pass

    r2.add("GET", r"/api/gated", lambda ctx: ctx.json({}), feature="demo_flag")
    with pytest.raises(ApiError) as ei:
        r2.dispatch(Ctx(_H(), {}), "GET", "/api/gated", "tok")
    assert ei.value.status == 403 and ei.value.code == "feature_disabled"


def test_live_dynamic_route_auth_and_origin_enforced(tmp_path):
    env = _start_server(tmp_path, password="s3cret-pw")
    env.app.router.add("GET", r"/api/custom/(\d+)", lambda ctx, n: ctx.json({"n": int(n)}))
    env.app.router.add("POST", r"/api/custom/(\d+)", lambda ctx, n: ctx.json({"n": int(n)}, 201))
    try:
        s = requests.Session()
        s.headers.update({"Connection": "close"})
        # 未登录 GET → 401
        r1 = s.get(env.base + "/api/custom/5", timeout=5)
        assert r1.status_code == 401 and r1.json()["code"] == "unauthorized"
        # 未登录 POST 跨站 → 仍先 401
        r2 = s.post(env.base + "/api/custom/5", headers={"Origin": "https://evil.example"}, timeout=5)
        assert r2.status_code == 401
        # 登录后同源 POST → 201
        lr = s.post(env.base + "/api/auth/login", json={"password": "s3cret-pw"}, timeout=5)
        assert lr.status_code == 200
        ok = s.post(env.base + "/api/custom/5", json={}, timeout=5)
        assert ok.status_code == 201 and ok.json() == {"n": 5}
        # 登录后跨站 POST → 403
        bad = s.post(env.base + "/api/custom/5", headers={"Origin": "https://evil.example"}, timeout=5)
        assert bad.status_code == 403
        # 登录后 GET → 200
        g = s.get(env.base + "/api/custom/8", timeout=5)
        assert g.status_code == 200 and g.json() == {"n": 8}
    finally:
        _stop_server(env)
