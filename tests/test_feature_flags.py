"""B7 功能启停开关（精简 M3）测试：默认状态、零迁移、403 守卫、原子校验、env 优先与存量任务（全离线）。"""
from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from helpers import add_account, make_config, make_raw
from xmail import db as dbmod
from xmail.errors import ApiError
from xmail.server import create_server
from xmail.store import ingest_message

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")

FEATURE_KEYS = (
    "labels", "views", "rules_v2", "sender_blocks",
    "unsubscribe", "snooze", "privacy_images", "translation", "temp_mail",
)


def _start_server(tmp_path, features_disabled=""):
    cfg = make_config(tmp_path, host="127.0.0.1", port=0, features_disabled=features_disabled)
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


def _session(env):
    s = requests.Session()
    s.headers.update({"Connection": "close"})
    return s


def _seed_message(svc, subject="开关测试邮件"):
    acc = add_account(svc, email=f"ff-{subject[:4]}@example.com")
    mid = ingest_message(
        svc.db, svc.data_dir, int(acc["id"]), "INBOX",
        make_raw(
            subject, "正文内容",
            html='<p>正文</p><img src="https://cdn.example.com/pixel.png">',
            headers={"List-Unsubscribe": "<https://list.example/unsub>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
        ),
        uid=None,
    )
    return int(mid)


def test_default_flags_all_true_and_schema_version_unchanged(web):
    s = _session(web)
    r = s.get(web.base + "/api/settings/features")
    assert r.status_code == 200
    feats = r.json()["features"]
    assert tuple(feats.keys()) == FEATURE_KEYS
    assert all(feats[k] is True for k in FEATURE_KEYS)

    caps = s.get(web.base + "/api/capabilities").json()
    assert caps["features"] == feats
    # preferences 公共返回键不受影响
    prefs = s.get(web.base + "/api/settings/preferences").json()
    assert set(prefs.keys()) == {"privacy_images", "image_allowlist"}

    db = web.service.db
    uv = db.query_one("PRAGMA user_version")[0]
    cnt = db.query_one("SELECT COUNT(*) AS c FROM schema_migrations")["c"]
    assert uv == dbmod.SCHEMA_VERSION == 13
    assert cnt == 13


def test_translation_and_snooze_disabled_return_403_and_reenable(web):
    svc = web.service
    mid = _seed_message(svc)
    s = _session(web)

    r = s.put(web.base + "/api/settings/features", json={"translation": False, "snooze": False})
    assert r.status_code == 200
    body = r.json()["features"]
    assert body["translation"] is False and body["snooze"] is False
    assert body["labels"] is True

    for method, path, payload in [
        ("POST", f"/api/messages/{mid}/translate", {}),
        ("PUT", "/api/settings/translation", {"provider": "baidu"}),
        ("POST", "/api/messages/snooze", {"ids": [mid], "until": svc._now() + 3600}),
        ("POST", "/api/messages/unsnooze", {"ids": [mid]}),
    ]:
        resp = s.request(method, web.base + path, json=payload)
        assert resp.status_code == 403, (method, path, resp.text)
        err = resp.json()
        err_obj = err.get("error") if isinstance(err.get("error"), dict) else err
        code = err_obj.get("code") if isinstance(err_obj, dict) else err.get("code")
        assert code == "feature_disabled", err

    # capabilities 反映关闭，GET 翻译状态仍可读
    caps = s.get(web.base + "/api/capabilities").json()
    assert caps["features"]["translation"] is False and caps["features"]["snooze"] is False
    assert s.get(web.base + "/api/settings/translation").status_code == 200
    assert s.get(web.base + f"/api/messages/{mid}").status_code == 200

    # 重新开启恢复：翻译走 stub 验证进入 handler（不联网），稍后提醒走真实逻辑
    svc.translate_message = lambda mid_, body_: {"ok": True, "id": int(mid_), "stub": True}
    r = s.put(web.base + "/api/settings/features", json={"translation": True, "snooze": True})
    assert r.status_code == 200
    tr = s.post(web.base + f"/api/messages/{mid}/translate", json={})
    assert tr.status_code == 200 and tr.json()["stub"] is True
    future = svc._now() + 3600
    sn = s.post(web.base + "/api/messages/snooze", json={"ids": [mid], "until": future})
    assert sn.status_code == 200 and sn.json() == {"ok": True, "updated": 1, "until": future}
    unsn = s.post(web.base + "/api/messages/unsnooze", json={"ids": [mid]})
    assert unsn.status_code == 200 and unsn.json()["updated"] == 1


def test_other_feature_routes_gated_and_privacy_block_not_relaxed(web):
    svc = web.service
    mid = _seed_message(svc)
    s = _session(web)

    assert s.put(web.base + "/api/settings/preferences", json={"privacy_images": "block"}).status_code == 200
    before = s.get(web.base + f"/api/messages/{mid}").json()
    assert before["remote_images_blocked"] is True

    r = s.put(web.base + "/api/settings/features", json={
        "labels": False, "views": False, "rules_v2": False,
        "sender_blocks": False, "unsubscribe": False, "privacy_images": False,
    })
    assert r.status_code == 200

    checks = [
        ("GET", "/api/labels", None),
        ("GET", "/api/views", None),
        ("GET", "/api/rules", None),
        ("GET", "/api/blocks", None),
        ("POST", f"/api/messages/{mid}/allow-images", {"allow": True}),
        ("POST", f"/api/messages/{mid}/unsubscribe", {"method": "mailto"}),
    ]
    for method, path, payload in checks:
        resp = s.request(method, web.base + path, json=payload)
        assert resp.status_code == 403, (path, resp.text)
        body = resp.json()
        err = body.get("error") if isinstance(body.get("error"), dict) else body
        assert (err.get("code") if isinstance(err, dict) else body.get("code")) == "feature_disabled"

    # 关闭 privacy_images 只关掉白名单管理入口，远程图片拦截本身绝不放开
    detail = s.get(web.base + f"/api/messages/{mid}").json()
    assert detail["remote_images_blocked"] is True and detail["images_loaded"] is False


def test_put_atomic_validation_and_wrapper_body(web):
    s = _session(web)
    ok = s.put(web.base + "/api/settings/features", json={"snooze": False})
    assert ok.status_code == 200

    for bad in [
        {"snooze": True, "unknown_feature": False},
        {"snooze": True, "translation": "yes"},
        {"snooze": 1},
        {"snooze": None},
        ["snooze"],
        123,
    ]:
        resp = s.put(web.base + "/api/settings/features", json=bad)
        assert resp.status_code == 400, (bad, resp.status_code, resp.text)

    after = s.get(web.base + "/api/settings/features").json()["features"]
    assert after["snooze"] is False, "非法请求不得部分覆盖已有开关"
    assert all(v is True for k, v in after.items() if k != "snooze")

    # 兼容 {"features": {...}} 包装体
    wrapped = s.put(web.base + "/api/settings/features", json={"features": {"snooze": True}})
    assert wrapped.status_code == 200 and wrapped.json()["features"]["snooze"] is True


def test_env_features_disabled_overrides_db(tmp_path):
    env = _start_server(tmp_path, features_disabled="snooze, translation")
    try:
        s = _session(env)
        feats = s.get(env.base + "/api/settings/features").json()["features"]
        assert feats["snooze"] is False and feats["translation"] is False
        assert feats["labels"] is True

        # 即便 DB 中显式开启 True，env 仍强制关闭
        r = s.put(env.base + "/api/settings/features", json={"snooze": True, "translation": True})
        assert r.status_code == 200
        assert r.json()["features"]["snooze"] is False
        assert r.json()["features"]["translation"] is False
        assert env.service.feature_enabled("snooze") is False
        assert env.service.feature_enabled("labels") is True
        assert env.service.feature_enabled("brand_new_plugin_flag") is True
    finally:
        _stop_server(env)


def test_queued_snooze_job_survives_feature_disable(web):
    svc = web.service
    mid = _seed_message(svc, subject="存量稍后提醒")
    s = _session(web)

    future = svc._now() + 3600
    r = s.post(web.base + "/api/messages/snooze", json={"ids": [mid], "until": future})
    assert r.status_code == 200

    off = s.put(web.base + "/api/settings/features", json={"snooze": False})
    assert off.status_code == 200

    # 存量任务行与邮件 snoozed_until 均未被删除
    jobs = svc.db.query("SELECT * FROM jobs WHERE kind='snooze'")
    assert len(jobs) == 1
    assert jobs[0]["state"] == "pending"
    row = svc.db.query_one("SELECT snoozed_until FROM messages WHERE id=?", (mid,))
    assert row["snoozed_until"] == future

    # 到期仍照常执行回收到期逻辑
    svc.clock = lambda: future + 10
    ran = svc.worker.run_once(now=future + 10)
    assert ran == 1
    row2 = svc.db.query_one("SELECT snoozed_until FROM messages WHERE id=?", (mid,))
    assert row2["snoozed_until"] is None


def test_service_feature_flags_error_type(tmp_path):
    from xmail.service import MailService

    cfg = make_config(tmp_path)
    svc = MailService(cfg)
    try:
        with pytest.raises(ApiError) as ei:
            svc.set_feature_flags({"nope": True})
        assert ei.value.status == 400
        assert svc.feature_enabled("anything_else") is True
    finally:
        svc.db.close()


FRONTEND_FEATURE_SCRIPT = r"""
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const root = process.argv[2];
function createEnv(files) {
  const elements = new Map();
  function makeEl(id) {
    return {
      id, innerHTML: '', textContent: '', value: '', hidden: false, style: {}, dataset: {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute() {}, removeAttribute() {}, getAttribute() { return null; },
      addEventListener() {}, removeEventListener() {}, appendChild() {}, focus() {}, click() {},
      querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; },
    };
  }
  const modalRoot = makeEl('modal-root');
  elements.set('modal-root', modalRoot);
  const doc = {
    addEventListener() {}, removeEventListener() {},
    getElementById(id) { return elements.get(id) || null; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    createElement() { return makeEl(''); },
    documentElement: makeEl('html'), body: makeEl('body'),
  };
  const fetches = [];
  const sandbox = {
    console, JSON, Math, Date, Set, Map, Promise, Number, String, Array, Object, Boolean, RegExp, Error, URL,
    parseInt, parseFloat, isNaN, encodeURIComponent, decodeURIComponent,
    setTimeout: (fn) => { return 0; }, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    requestAnimationFrame: (fn) => 0, cancelAnimationFrame() {},
    fetch: async (url, opts) => {
      fetches.push(String(url));
      return { ok: true, status: 200, headers: { get: () => 'application/json' }, async json() { return { ok: true }; }, async text() { return '{}'; } };
    },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    document: doc,
    location: { href: 'http://127.0.0.1/', origin: 'http://127.0.0.1', search: '', pathname: '/', hash: '' },
    history: { replaceState() {}, pushState() {} },
    navigator: { userAgent: 'node' },
    Notification: undefined,
    EventSource: undefined,
  };
  sandbox.window = sandbox;
  sandbox.window.addEventListener = () => {};
  sandbox.window.removeEventListener = () => {};
  sandbox.window.matchMedia = () => ({ matches: false, addEventListener() {}, addListener() {} });
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  const iconsSrc = fs.readFileSync(path.join(root, 'xmail/static/icons.js'), 'utf8');
  vm.runInContext(iconsSrc, sandbox);
  for (const f of files) {
    vm.runInContext(fs.readFileSync(path.join(root, 'xmail/static/js', f), 'utf8'), sandbox);
  }
  return { sandbox, XM: sandbox.XM, S: sandbox.XM.S, fetches, elements, doc };
}

(async () => {
  const env = createEnv(['core.js', 'governance.js', 'labels.js', 'mail.js']);
  const { XM, S } = env;

  // snooze 关闭：banner 仅保留提示不提供改时间按钮；openSnoozePicker 不打开弹窗
  S.capabilities = { features: { snooze: false, translation: false, unsubscribe: false, privacy_images: false, labels: false, views: false, rules_v2: false, sender_blocks: false } };
  const banner = XM.snoozeBannerHtml({ snoozed_until: 1893456000 });
  assert(banner.includes('稍后提醒中'));
  assert(!banner.includes('data-reader-action="snooze-one"'));
  assert(!banner.includes('data-reader-action="unsnooze"'));

  const beforeFetches = env.fetches.length;
  XM.openSnoozePicker([1], {});
  assert.strictEqual(env.doc.getElementById('modal-root') && env.doc.getElementById('modal-root').innerHTML || '', '', 'snooze 关闭时不应渲染弹窗');

  const unsub = XM.unsubscribeBarHtml({ unsubscribe: { one_click: true, one_click_url: 'https://list.example/u', links: ['https://list.example/u'] } });
  assert.strictEqual(unsub, '');

  const priv = XM.privacyBannerHtml({
    id: 1, sender_email: 'a@b.com', remote_images_blocked: true, remote_image_count: 2,
    image_loading: { policy: 'block', sender_email: 'a@b.com', sender_allowed: false },
  });
  assert(priv.includes('已阻止 2 个远程资源'));
  assert(priv.includes('show-images-once'), '本次显示按钮保留');
  assert(!priv.includes('allow-sender-images'), 'privacy_images 关闭时隐藏加入白名单按钮');
  assert(priv.includes('open-privacy-settings'));

  // labels / views 关闭：侧栏两段均不渲染
  S.labels = [{ id: 1, name: '重点', color: '#5d7a6c', count: 1 }];
  S.views = [{ id: 2, name: '我的工作', scope: 'inbox', filters: {}, valid: true }];
  const side = XM.labelSidebarHtml();
  assert.strictEqual(side, '', 'labels 与 views 均关闭时侧栏标签/视图区为空');

  // 开启部分 feature 后各自恢复
  S.capabilities.features.labels = true;
  const sideL = XM.labelSidebarHtml();
  assert(sideL.includes('data-side-action="label"'));
  assert(!sideL.includes('data-side-action="saved-view"'));

  S.capabilities.features.snooze = true;
  assert(XM.snoozeBannerHtml({ snoozed_until: 1893456000 }).includes('data-reader-action="snooze-one"'));
  S.capabilities.features.unsubscribe = true;
  assert(XM.unsubscribeBarHtml({ unsubscribe: { one_click: true, one_click_url: 'https://list.example/u', links: [] } }).includes('一键退订'));

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch((e) => { process.stderr.write(String((e && e.stack) || e)); process.exit(1); });
"""


@pytest.mark.skipif(NODE is None, reason="需要 Node.js 运行前端 vm 测试")
def test_feature_flags_frontend_hiding(tmp_path):
    script = tmp_path / "feature_flags_ui.js"
    script.write_text(FRONTEND_FEATURE_SCRIPT, encoding="utf-8")
    proc = subprocess.run([NODE, str(script), str(ROOT)], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr + proc.stdout
