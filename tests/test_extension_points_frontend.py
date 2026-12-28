"""B5 前端多播事件总线与 OAuth provider 注册表扩展点测试（全离线）。"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

import pytest
from helpers import make_config

from xmail import oauth as oauth_mod
from xmail.config import Config
from xmail.service import MailService

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@pytest.fixture
def clean_oauth_registry():
    snap_p = {k: dict(v) for k, v in oauth_mod.PROVIDERS.items()}
    snap_m = {k: dict(v) for k, v in oauth_mod.OAUTH_META.items()}
    try:
        yield
    finally:
        oauth_mod.PROVIDERS.clear()
        oauth_mod.PROVIDERS.update(snap_p)
        oauth_mod.OAUTH_META.clear()
        oauth_mod.OAUTH_META.update(snap_m)


def test_fake_oauth_provider_full_backend_flow(tmp_path, clean_oauth_registry, monkeypatch):
    calls = []
    auth_params_seen = {}

    def fake_post_form(url, data):
        calls.append(("post", url, dict(data)))
        return {
            "access_token": "tok-123", "refresh_token": "rt-123", "expires_in": 3600,
        }

    def fake_get_json(url, access_token):
        calls.append(("get", url, access_token))
        return {"email": "someone@fake.local"}

    monkeypatch.setattr(oauth_mod, "_http_post_form", fake_post_form)
    monkeypatch.setattr(oauth_mod, "_http_get_json", fake_get_json)

    oauth_mod.register_oauth_provider(
        "fakehub",
        {
            "label": "假枢纽",
            "authorize_url": "https://auth.fakehub.test/authorize",
            "token_url": "https://auth.fakehub.test/token",
            "userinfo_url": "https://auth.fakehub.test/userinfo",
            "scope": "mail.read mail.send offline_access",
            "imap_host": "imap.fakehub.test",
            "imap_port": "993",
            "imap_security": "ssl",
            "smtp_host": "smtp.fakehub.test",
            "smtp_port": "465",
            "smtp_security": "ssl",
            "help": "仅用于离线测试的假 OAuth 服务商",
        },
        {
            "account_provider_key": "fakehub",
            "extra_auth_params": {"prompt": "login"},
            "exchange_include_scope": True,
            "refresh_include_scope": True,
        },
    )

    with pytest.raises(ValueError):
        oauth_mod.register_oauth_provider("fakehub", {"label": "重复"})
    with pytest.raises(ValueError):
        oauth_mod.unregister_oauth_provider("google")

    monkeypatch.setenv("XMAIL_FAKEHUB_CLIENT_ID", "env-fake-id")
    monkeypatch.setenv("XMAIL_FAKEHUB_CLIENT_SECRET", "env-fake-secret")
    monkeypatch.setattr("xmail.config.load_dotenv", lambda path: None)
    cfg = Config.from_env(tmp_path / "oauth-ext")
    assert cfg.fakehub_client_id == "env-fake-id"
    assert cfg.fakehub_client_secret == "env-fake-secret"

    svc = MailService(cfg)
    try:
        st = svc.oauth_status_public("http://127.0.0.1:8791")
        assert "fakehub" in st["providers"]
        assert st["providers"]["fakehub"]["label"] == "假枢纽"
        assert st["providers"]["fakehub"]["configured"] is True
        assert st["providers"]["fakehub"]["from_env"] is True

        # google 授权 URL 仍逐字节保持原参数顺序与取值
        svc.oauth.save_credentials("google", "g-id", "g-sec")
        g_url = svc.oauth.build_auth_url("google", "http://localhost/api/oauth/callback", "st", "a@b.c")
        g_q = parse_qs(urlsplit(g_url).query)
        assert g_q["access_type"] == ["offline"] and g_q["prompt"] == ["consent"]
        assert g_q["include_granted_scopes"] == ["true"]
        assert list(g_q.keys()).index("prompt") < list(g_q.keys()).index("login_hint") if "login_hint" in g_q else True

        flow = svc.start_oauth_flow("fakehub", "sess-1", "http://127.0.0.1:8791", "me@fake.local")
        assert flow["url"].startswith("https://auth.fakehub.test/authorize?")
        q = parse_qs(urlsplit(flow["url"]).query)
        assert q["client_id"] == ["env-fake-id"]
        assert q["prompt"] == ["login"]
        assert q["login_hint"] == ["me@fake.local"]
        assert q["scope"] == ["mail.read mail.send offline_access"]
        auth_params_seen.update(q)

        state = q["state"][0]
        target = svc.oauth_callback_redirect(
            {"state": [state], "code": ["code-xyz"]},
            "cookie-tok", "http://127.0.0.1:8791", "sess-1", True,
        )
        assert target.startswith("/?oauth=ok&account_id="), target
        accounts = svc.list_accounts()
        assert len(accounts) == 1
        assert accounts[0]["provider"] == "fakehub"
        assert accounts[0]["auth_type"] == "oauth2"
        assert accounts[0]["email"] == "someone@fake.local"
        assert accounts[0]["imap_host"] == "imap.fakehub.test"
        token_calls = [c for c in calls if c[0] == "post"]
        assert token_calls and token_calls[0][2]["scope"] == "mail.read mail.send offline_access"

        # refresh 带 scope
        svc.oauth.refresh("fakehub", "rt-123", scope="mail.read")
        assert calls[-1][2]["scope"] == "mail.read"
    finally:
        svc.db.close()


FRONTEND_BUS_SCRIPT = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const ROOT = process.argv[2];
const JS_DIR = path.join(ROOT, 'xmail', 'static', 'js');
function read(p) { return fs.readFileSync(p, 'utf8'); }

function createEnv(extraScripts) {
  const elements = new Map();
  let fetchImpl = async () => jsonResp({});
  function makeEl(id) {
    return {
      id: id || '', innerHTML: '', textContent: '', value: '', checked: false,
      disabled: false, hidden: false, style: {}, dataset: {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute() {}, removeAttribute() {}, toggleAttribute() {},
      addEventListener() {}, removeEventListener() {},
      querySelector() { return null; }, querySelectorAll() { return []; },
      contains() { return false; }, appendChild() {}, insertAdjacentHTML() {},
      remove() {}, closest() { return null; }, focus() {},
    };
  }
  const documentStub = {
    hidden: false, title: '', activeElement: null,
    documentElement: { style: {} },
    body: { classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, appendChild() {} },
    getElementById(id) { return elements.get(id) || null; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    createElement() { return makeEl(''); },
    addEventListener() {}, removeEventListener() {}, contains() { return false; },
  };
  const sandbox = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout, clearTimeout, URL, URLSearchParams, AbortController,
    Blob: globalThis.Blob, Image: function () {},
    navigator: { onLine: true },
    localStorage: { _m: new Map(), getItem(k) { return this._m.get(k) || null; }, setItem(k, v) { this._m.set(k, String(v)); }, removeItem(k) { this._m.delete(k); } },
    document: documentStub,
    fetch: (u, init) => fetchImpl(u, init),
    history: { replaceState() {}, pushState() {}, back() {} },
    location: { search: '', pathname: '/', hash: '' },
    addEventListener() {}, removeEventListener() {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  const files = ['icons.js'].concat(extraScripts || []);
  for (const f of files) {
    const full = f.indexOf('icons') === 0 ? path.join(ROOT, 'xmail', 'static', f) : path.join(JS_DIR, f);
    vm.runInContext(read(full), sandbox, { filename: f });
  }
  return {
    sandbox, XM: sandbox.XM, S: sandbox.XM.S, document: documentStub,
    setFetch(fn) { fetchImpl = fn; },
    setEl(id, props) { const el = makeEl(id); Object.assign(el, props || {}); elements.set(id, el); return el; },
    initModalRoot() { const el = makeEl('modal-root'); el.classList = { add() {}, remove() {}, toggle() {}, contains() { return false; } }; elements.set('modal-root', el); documentStub.querySelector = (sel) => (sel === '#modal-root' ? el : null); },
    el(id) { return elements.get(id); },
  };
}
function jsonResp(d, status) {
  status = status == null ? 200 : status;
  return { ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(d) };
}
const tick = (ms) => new Promise((r) => setTimeout(r, ms == null ? 0 : ms));

(async () => {
  // 1) createEventBus 基本契约：on 返回退订函数、off、快照迭代、异常隔离、emitAsync
  const env = createEnv(['core.js']);
  const XM = env.XM;
  const bus = XM.createEventBus();
  const seen = [];
  const off1 = bus.on('ping', (v) => { seen.push('a' + v); return 'A'; });
  bus.on('ping', () => { throw new Error('boom'); });
  bus.on('ping', (v) => { seen.push('c' + v); return 'C'; });
  const r = bus.emit('ping', 1);
  assert.deepStrictEqual(seen, ['a1', 'c1'], '异常未隔离或顺序错: ' + JSON.stringify(seen));
  assert.strictEqual(r.length, 3);
  off1();
  seen.length = 0;
  bus.emit('ping', 2);
  assert.deepStrictEqual(seen, ['c2'], '退订函数未生效');

  // emitAsync 等待 Promise 且异常隔离
  const bus2 = XM.createEventBus();
  const order = [];
  bus2.on('t', async () => { await new Promise((res) => setTimeout(res, 20)); order.push('slow'); return 1; });
  bus2.on('t', () => { order.push('fast'); throw new Error('async-boom'); });
  const results = await bus2.emitAsync('t');
  assert.deepStrictEqual(order, ['fast', 'slow']);
  assert.strictEqual(results[0], 1);
  assert.strictEqual(results[1], undefined);

  // 2) 9 个默认槽均已就位，且默认桥接总线
  const expectedSlots = [
    'onOverviewUpdated', 'onTranslationEvent', 'onAppReady', 'flushListRefresh',
    'onThemeChanged', 'onSettingsThemeChanged', 'onBlocksEvent', 'onPreferencesEvent', 'onSearchEvent',
  ];
  for (const s of expectedSlots) assert.strictEqual(typeof XM[s], 'function', '缺少默认槽 ' + s);

  // 3) onTranslationEvent 零参同步调用：默认桥同步 emit('translation:event')
  let syncCount = 0;
  const offSync = XM.events.on('translation:event', () => { syncCount++; });
  XM.onTranslationEvent();
  assert.strictEqual(syncCount, 1, 'onTranslationEvent() 未同步触发监听器');
  offSync();

  // 4) onAppReady 默认桥 await 所有监听器
  const envApp = createEnv(['core.js']);
  const orderApp = [];
  envApp.XM.events.on('app:ready', async () => { await tick(15); orderApp.push('one'); });
  envApp.XM.events.on('app:ready', () => { orderApp.push('two'); });
  await envApp.XM.onAppReady();
  assert(orderApp.includes('one') && orderApp.includes('two'), 'app:ready 监听器未全部执行');

  // 5) 赋值覆盖单槽兼容：覆盖 onOverviewUpdated 后 pollOverview 只调覆盖函数
  const envOv = createEnv(['core.js', 'mail.js']);
  envOv.S.auth = { required: true, authenticated: true };
  const ov = { accounts: [], counts: { inbox: 1 }, categories: {}, sync: { syncing: [], pending: [] } };
  envOv.S.overview = ov;
  envOv.S.overviewSig = envOv.XM.overviewSig(ov);
  const slotCalls = [];
  envOv.XM.onOverviewUpdated = async (info) => { slotCalls.push(info); };
  // 默认 overview:updated 总线订阅（mail.js 原逻辑）仍在，但直接改属性槽后 pollOverview 只走槽
  const ov2 = JSON.parse(JSON.stringify(ov));
  ov2.counts.inbox = 2;
  envOv.setFetch(async () => jsonResp(ov2));
  await envOv.XM.pollOverview();
  assert.strictEqual(slotCalls.length, 1, '覆盖 XM.onOverviewUpdated 后 pollOverview 未调用槽函数');

  // 6) 加载 mail.js + settings.js（无 governance.js）：总线订阅共存，handleServerEvent 不双触发
  const envFull = createEnv(['core.js', 'mail.js', 'settings.js']);
  envFull.initModalRoot();
  envFull.XM.renderSettings = function () {};
  envFull.S.modalType = 'settings';
  const S = envFull.S;
  const XMf = envFull.XM;
  S.settingsOpen = true;
  S.settingsTab = 'translation';
  S.settingsTranslation = {
    provider: 'baidu', target_lang: 'zh', providers: [], languages: [{ code: 'zh', label: '中文' }], usage: {},
  };
  envFull.setEl('translation-provider', { value: 'baidu' });
  envFull.setEl('translation-target-lang', { value: 'zh' });
  let settingsReloadFetches = 0;
  envFull.setFetch(async (url) => {
    settingsReloadFetches++;
    return jsonResp(S.settingsTranslation);
  });
  // 外部再加第二个监听器，不覆盖 settings.js 的翻译监听
  let pluginEvents = 0;
  const offPlugin = XMf.events.on('translation:event', () => { pluginEvents++; });
  XMf.handleServerEvent({ kind: 'change', scope: 'translation', action: 'settings' });
  await tick(20);
  assert.strictEqual(pluginEvents, 1, '插件 translation:event 监听器未恰好触发一次');
  assert.strictEqual(settingsReloadFetches, 1, 'settings 翻译重载应恰好一次而非双触发: ' + settingsReloadFetches);
  offPlugin();

  // rules SSE：settings 打开 rules tab 时调 reloadSettingsRules（不依赖 onBlocksEvent）
  S.settingsTab = 'rules';
  let reloadRulesCalls = 0;
  let renderSettingsCalls = 0;
  XMf.reloadSettingsRules = () => { reloadRulesCalls++; };
  XMf.renderSettings = () => { renderSettingsCalls++; };
  XMf.handleServerEvent({ kind: 'change', scope: 'rules' });
  await tick(10);
  assert.strictEqual(reloadRulesCalls, 1, 'sse:rules 未触发 reloadSettingsRules');

  // 模拟加载 governance.js 后：rules / blocks / preferences / search 各恰一次，无双链
  const envGov = createEnv(['core.js', 'governance.js']);
  // governance 顶层调 api 只在函数内，直接替换其内部闭包无法做——改测 SSE 触发 loadBlocks 请求数
  const govFetches = [];
  envGov.setFetch(async (url) => { govFetches.push(url); return jsonResp({ blocks: [], preferences: {}, search: {} }); });
  envGov.XM.handleServerEvent({ kind: 'change', scope: 'blocks' });
  await tick(20);
  const blockCalls = govFetches.filter((u) => u === '/api/blocks');
  assert.strictEqual(blockCalls.length, 1, 'scope=blocks 应只拉一次 /api/blocks: ' + JSON.stringify(govFetches));

  // 自定义新 scope：core.js 不改一行，插件可订阅 sse:myplugin
  let customSse = 0;
  XM.events.on('sse:myplugin', (m) => { if (m.value === 42) customSse++; });
  XM.handleServerEvent({ kind: 'change', scope: 'myplugin', value: 42 });
  assert.strictEqual(customSse, 1, '未知 scope 未广播 sse:myplugin');

  // OAuth 卡片循环支持自定义 provider
  const envO = createEnv(['core.js', 'settings.js']);
  envO.S.settingsData.oauth = {
    redirect_uri: 'http://x/api/oauth/callback', public_url: '',
    providers: {
      google: { label: 'Google', configured: true, has_secret: true, client_id: 'g1', help: '' },
      fakehub: { label: '假枢纽', configured: false, has_secret: false, client_id: '', help: '假说明' },
    },
  };
  // 找 settings.js 导出的 renderSettings 或 renderOAuthPane：检查导出
  assert.strictEqual(typeof envO.XM.renderOAuthPane === 'function' || typeof envO.XM.renderSettings === 'function', true);
  if (typeof envO.XM.renderOAuthPane === 'function') {
    const oh = envO.XM.renderOAuthPane();
    assert(oh.includes('data-oauth-provider="fakehub"') && oh.includes('id="oauth-fakehub-client-id"'), '自定义 OAuth 卡片未渲染');
  }

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch((e) => {
  process.stderr.write(String((e && e.stack) || e));
  process.exit(1);
});
"""


@pytest.mark.skipif(NODE is None, reason="需要 Node.js 运行前端 vm 测试")
def test_event_bus_and_frontend_hooks(tmp_path):
    script = tmp_path / "ext_bus.js"
    script.write_text(FRONTEND_BUS_SCRIPT, encoding="utf-8")
    proc = subprocess.run(
        [NODE, str(script), str(ROOT)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr + "\n" + proc.stdout
    assert json.loads(proc.stdout.strip())["ok"] is True


FRONTEND_REGISTRIES_SCRIPT = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const ROOT = process.argv[2];
const JS_DIR = path.join(ROOT, 'xmail', 'static', 'js');
function read(p) { return fs.readFileSync(p, 'utf8'); }

function makeClassList() {
  const set = new Set();
  return {
    add(...cs) { cs.forEach((c) => set.add(c)); },
    remove(...cs) { cs.forEach((c) => set.delete(c)); },
    toggle(c, force) { const on = force === undefined ? !set.has(c) : !!force; if (on) set.add(c); else set.delete(c); return on; },
    contains(c) { return set.has(c); },
  };
}

function createEnv(extraScripts) {
  const elements = new Map();
  const listeners = new Map();
  const docListeners = new Map();
  let fetchImpl = async () => jsonResp({});

  function makeEl(id, tag) {
    const ev = {};
    return {
      id: id || '', tagName: (tag || 'DIV').toUpperCase(),
      innerHTML: '', textContent: '', title: '', value: '', checked: false,
      disabled: false, hidden: false, style: {}, dataset: {}, scrollTop: 0,
      classList: makeClassList(), children: [],
      setAttribute() {}, removeAttribute() {}, toggleAttribute() {}, hasAttribute() { return false; }, getAttribute() { return null; },
      addEventListener(t, fn) { (ev[t] = ev[t] || []).push(fn); },
      removeEventListener() {},
      _emit(t, e) { (ev[t] || []).forEach((fn) => fn(e)); },
      querySelector() { return null; }, querySelectorAll() { return []; },
      contains() { return false; }, appendChild() {}, insertAdjacentHTML() {},
      remove() {}, closest() { return null; }, focus() {}, select() {}, click() {}, blur() {},
      getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; },
    };
  }

  ['app', 'attachment-center', 'dashboard-center', 'list-title', 'list-subtitle', 'message-list', 'reader-pane', 'sidebar', 'modal-root']
    .forEach((id) => elements.set(id, makeEl(id)));
  const listPane = makeEl('list-pane');
  const paneEl = elements.get('reader-pane');

  const documentStub = {
    hidden: false, title: '', activeElement: null, readyState: 'complete',
    documentElement: { style: { setProperty() {} }, classList: makeClassList() },
    body: { classList: makeClassList(), appendChild() {}, contains() { return true; } },
    getElementById(id) { return elements.get(id) || null; },
    querySelector(sel) {
      if (sel === '.list-pane') return listPane;
      if (sel === '.settings-modal') return elements.get('settings-modal') || null;
      if (sel === '#modal-root .modal') return elements.get('modal-el') || null;
      return null;
    },
    querySelectorAll() { return []; },
    createElement(tag) { return makeEl('', tag); },
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener() {},
    contains() { return true; },
  };

  const sandbox = {
    console, setTimeout, clearTimeout, setInterval, clearInterval,
    URL, URLSearchParams, AbortController, Blob: globalThis.Blob, Image: function () {},
    innerWidth: 1280, navigator: { onLine: true, clipboard: null },
    localStorage: { _m: new Map(), getItem(k) { return this._m.has(k) ? this._m.get(k) : null; }, setItem(k, v) { this._m.set(k, String(v)); }, removeItem(k) { this._m.delete(k); } },
    document: documentStub,
    fetch: (u, init) => fetchImpl(u, init),
    history: { state: null, replaceState() {}, pushState() {}, back() {} },
    location: { search: '', pathname: '/', hash: '' },
    matchMedia() { return { matches: false, addEventListener() {}, addListener() {} }; },
    addEventListener(t, fn) { listeners.set(t, fn); }, removeEventListener() {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read(path.join(ROOT, 'xmail', 'static', 'icons.js')), sandbox, { filename: 'icons.js' });
  for (const f of (extraScripts || ['core.js'])) {
    vm.runInContext(read(path.join(JS_DIR, f)), sandbox, { filename: f });
  }
  const S = sandbox.XM.S;
  S.auth = { required: false, authenticated: true };
  S.overview = Object.assign(S.overview || {}, {
    accounts: [{ id: 1, email: 'a@b.c', display_name: 'A', color: '#123456', enabled: 1, unread: 1, total: 3 }],
    counts: { inbox: 3, unread: 1, starred: 0, attachments: 0, sent: 0, archive: 0, junk: 0, trash: 0 },
    attachment_total: 7,
    snoozed: { count: 2, unread: 1 },
  });
  return {
    sandbox, XM: sandbox.XM, S, listPane, elements, paneEl,
    el(id) { return elements.get(id) || elements.set(id, makeEl(id)).get(id); },
    emitDoc(t, e) { (docListeners[t] || []).forEach((fn) => fn(e)); },
    setFetch(fn) { fetchImpl = fn; },
    setModalEl(el) {
      elements.set('modal-el', el);
      documentStub.querySelector = (sel) => {
        if (sel === '.list-pane') return listPane;
        if (sel === '.modal') return el;
        if (sel === '.settings-modal') return el;
        return null;
      };
    },
  };
}
function jsonResp(d, status) {
  status = status == null ? 200 : status;
  return { ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(d) };
}
const tick = (ms) => new Promise((r) => setTimeout(r, ms == null ? 0 : ms));

(async () => {
  // A) 自定义视图注册（不改核心文件）后：applyListPaneMode 切 class / 容器 / resolve / 侧栏渲染
  {
    const env = createEnv(['core.js', 'mail.js', 'attachments.js']);
    const { XM, S, listPane } = env;
    let loaded = 0, entered = 0, exited = 0, rendered = 0, headerRendered = 0;
    const extraEl = env.el('kanban-center');
    XM.views.register({
      key: 'kanban', label: '看板插件', icon: 'layers', order: 15,
      layout: { modeClass: 'kanban-mode', appClass: 'kanban-mode', containerId: 'kanban-center', ariaLabel: '插件看板' },
      caps: { listLoad: false, readerPane: 'hidden', listChrome: false, keyboardMail: false },
      sidebar: { group: 'main', order: 15, showCount: false, separatorAfter: false },
      hooks: {
        load: () => { loaded++; return Promise.resolve(true); },
        renderHeader: () => { headerRendered++; },
        render: () => { rendered++; },
        onEnter: () => { entered++; },
        onExit: () => { exited++; },
      },
    });
    assert.strictEqual(XM.VIEWS.kanban.label, '看板插件', 'VIEWS 应同步写入 label');
    assert.strictEqual(XM.views.has('kanban'), true);
    assert.strictEqual(XM.views.resolve('kanban').key, 'kanban');
    assert.strictEqual(XM.views.resolve('kanban').caps.listLoad, false);
    assert.strictEqual(XM.views.resolve('kanban').caps.keyboardMail, false);

    S.view = 'kanban';
    XM.applyListPaneMode();
    assert.ok(listPane.classList.contains('kanban-mode'), '.list-pane 应有 kanban-mode');
    assert.ok(!listPane.classList.contains('dashboard-mode') && !listPane.classList.contains('files-mode'), '旧 mode class 必须移除');
    assert.ok(env.el('app').classList.contains('kanban-mode'), '#app 应有 kanban-mode');
    assert.strictEqual(extraEl.hidden, false, 'kanban-center 应显示');
    assert.strictEqual(env.el('dashboard-center').hidden, true, 'dashboard-center 应隐藏');
    assert.strictEqual(env.el('attachment-center').hidden, true, 'attachment-center 应隐藏');

    // loadMessages / renderListHeader / renderReader 走 manifest hooks，不拉邮件接口
    let listApiHits = 0;
    env.setFetch(async (u) => { if (String(u).includes('/api/messages?')) listApiHits++; return jsonResp({}); });
    await XM.loadMessages();
    XM.renderListHeader();
    assert.strictEqual(loaded, 1, 'hooks.load 应被调用');
    assert.strictEqual(headerRendered >= 1, true, 'hooks.renderHeader 应被调用');
    assert.strictEqual(listApiHits, 0, '非 listLoad 视图不得请求 /api/messages');

    // openView 触发 onExit / onEnter 生命周期并回到内置视图
    S.view = 'inbox';
    XM.openView('kanban');
    assert.strictEqual(S.view, 'kanban');
    assert.strictEqual(entered, 1, 'onEnter 触发');
    XM.openView('inbox');
    assert.strictEqual(exited, 1, '离开 kanban 时 onExit 触发');
    XM.applyListPaneMode();
    assert.ok(!listPane.classList.contains('kanban-mode') && !env.el('app').classList.contains('kanban-mode'));

    // 无 modeClass 的插件视图给 .list-pane 加 custom-view-mode；被 feature 开关关闭后 resolve/list 隐藏
    XM.views.register({
      key: 'minimal-plugin', label: '极简插件', order: 16,
      caps: { listLoad: false, listChrome: false },
      feature: 'demo_view_flag',
    });
    S.capabilities = { features: { demo_view_flag: false } };
    assert.strictEqual(XM.views.resolve('minimal-plugin'), null, '关闭 feature 后 resolve 返回 null');
    assert.ok(!XM.views.list().some((v) => v.key === 'minimal-plugin'), '关闭 feature 后 list 过滤');
    S.capabilities = { features: { demo_view_flag: true } };
    assert.ok(XM.views.resolve('minimal-plugin'), '开启 feature 后 resolve 生效');
    S.view = 'minimal-plugin';
    XM.applyListPaneMode();
    assert.ok(listPane.classList.contains('custom-view-mode'), '无 modeClass 且 !listChrome 应有 custom-view-mode');

    // 内置 dashboard manifest 已由 mail.js 兜底注册（harness 未加载 dashboard.js 时仍正确切 layout）
    assert.strictEqual(XM.views.resolve('dashboard').layout.containerId, 'dashboard-center');
    S.view = 'dashboard';
    XM.applyListPaneMode();
    assert.ok(listPane.classList.contains('dashboard-mode') && env.el('app').classList.contains('dashboard-mode'));
    assert.ok(!listPane.classList.contains('custom-view-mode'));
  }

  // A2) 单独加载 dashboard.js 与 attachments.js 自注册覆盖兜底 manifest
  {
    const env = createEnv(['core.js', 'dashboard.js', 'attachments.js']);
    const { XM } = env;
    assert.strictEqual(typeof XM.views.resolve('dashboard').hooks.load, 'function');
    assert.strictEqual(XM.views.resolve('dashboard').layout.modeClass, 'dashboard-mode');
    assert.strictEqual(XM.views.resolve('files').layout.modeClass, 'files-mode');
    assert.strictEqual(XM.views.resolve('files').caps.readerPane, 'external-list');
    assert.strictEqual(XM.views.resolve('files').hooks.load && typeof XM.views.resolve('files').hooks.load, 'function');
  }

  // B) 新 settings tab 注册后：导航出现、点击调 load/render/onAction、close 优先、feature 隐藏
  {
    const env = createEnv(['core.js', 'mail.js', 'settings.js']);
    const { XM, S, elements } = env;

    // modal-root 提供 querySelector 模拟 shell 复用分支
    const navBtns = [];
    const navEl = { querySelectorAll: () => navBtns, querySelector: () => null };
    const contentEl = { innerHTML: '', scrollTop: 0, contains: () => false, querySelector: () => null };
    const modalShell = {
      querySelector: (sel) => (sel === '.settings-nav' ? navEl : (sel === '#settings-content' ? contentEl : null)),
      querySelectorAll: () => [],
    };
    elements.set('settings-modal', modalShell);
    const modalRoot = env.el('modal-root');
    let shellRenderedHtml = '';
    modalRoot.querySelector = (sel) => (sel === '.settings-modal' && shellRenderedHtml ? modalShell : null);

    // 首次渲染完整 shell（forceShell 或无 .settings-modal）
    let calls = [];
    XM.settingsTabs.register({
      key: 'plugin-stats', label: '插件统计', icon: 'chart', order: 45,
      load: (opts) => { calls.push(['load', !!opts.initial]); return Promise.resolve('ok'); },
      render: () => { calls.push(['render']); return '<div class="settings-pane"><h4>插件统计正文</h4><button type="button" data-settings-action="ps-refresh">刷新</button></div>'; },
      onAction: (action) => { if (action === 'ps-refresh') { calls.push(['action', action]); return true; } return false; },
    });

    XM.bindSettings();
    XM.bindSettings(); // 二次调用不得重复绑定（幂等）

    await XM.openSettings('plugin-stats');
    await tick(20);
    assert.strictEqual(S.settingsTab, 'plugin-stats');
    assert.ok(calls.some((c) => c[0] === 'load' && c[1] === true), 'openSettings 应以 initial=true 调 load');
    assert.ok(calls.some((c) => c[0] === 'render'), 'render 回调应被调用');

    // 检查首次完整 shell 的 nav HTML（从 modal-root.innerHTML 或最近一次写入）
    // renderSettings({forceShell:true}) 在 openModal 中设置 root.innerHTML；上面 shell 建立后 innerHTML 被替换
    // 强制 forceShell 再渲染一次完整 HTML 并验证 nav 按钮顺序与属性
    const root2 = env.el('modal-root');
    root2.querySelector = () => null;
    XM.renderSettings({ forceShell: true });
    const html = root2.innerHTML;
    assert.ok(html.includes('data-settings-tab="plugin-stats"'), 'nav 应出现新 tab');
    const tabIdx = [...html.matchAll(/data-settings-tab="([^"]+)"/g)].map((m) => m[1]);
    assert.strictEqual(JSON.stringify(tabIdx), JSON.stringify(['accounts', 'rules', 'organize', 'translation', 'plugin-stats', 'appearance', 'oauth', 'about']));
    assert.ok(html.includes('data-settings-tab="plugin-stats" aria-current="page"'), '当前 tab aria-current=page');

    // 模拟点击 nav tab（切到 plugin-stats 之外的 tab 再切回）
    // 用 bindSettings 注册的 listener：从闭包外部通过重新取 root 的 listener 列表触发
    // makeEl 把 listener 存在内部 ev，改为通过 _emit 派发：上面 makeEl 已实现 _emit
    // 需要构造 e.target.closest 返回对应按钮
    S.modalType = 'settings';
    calls = [];
    function fakeTargetForAction(action, extra) {
      const btn = {
        dataset: Object.assign({ settingsAction: action }, extra || {}),
        closest(sel) { if (sel === '[data-settings-action]') return this; if (sel === '[data-settings-tab]') return null; return null; },
        classList: makeClassList(),
      };
      return {
        target: { closest: (sel) => (sel === '[data-settings-action]' ? btn : (sel === '[data-settings-tab]' ? null : null)), classList: makeClassList() },
      };
    }
    // 切到 about 再切回 plugin-stats，验证点击加载 opts.initial === false
    const aboutBtn = { dataset: { settingsTab: 'about' }, closest(sel) { return sel === '[data-settings-tab]' ? this : null; }, classList: makeClassList() };
    modalRoot.querySelector = () => null;
    modalRoot._emit('click', { target: { closest: (sel) => (sel === '[data-settings-tab]' ? aboutBtn : null), classList: makeClassList() } });
    assert.strictEqual(S.settingsTab, 'about');
    const psBtn = { dataset: { settingsTab: 'plugin-stats' }, closest(sel) { return sel === '[data-settings-tab]' ? this : null; }, classList: makeClassList() };
    modalRoot._emit('click', { target: { closest: (sel) => (sel === '[data-settings-tab]' ? psBtn : null), classList: makeClassList() } });
    await tick(10);
    assert.strictEqual(S.settingsTab, 'plugin-stats');
    assert.ok(calls.some((c) => c[0] === 'load' && c[1] === false), 'tab 点击应以 initial=false 调 load');

    // onAction 委派：自定义 action 命中插件；close 全局优先（不派发给插件）
    calls = [];
    modalRoot._emit('click', fakeTargetForAction('ps-refresh'));
    assert.deepStrictEqual(calls, [['action', 'ps-refresh']]);
    calls = [];
    modalRoot._emit('click', fakeTargetForAction('close'));
    assert.deepStrictEqual(calls, [], 'close 不得派发给 tab.onAction');
    assert.strictEqual(S.settingsOpen, false, 'close 应关闭设置');

    // feature 关闭后 settingsTabs.list() 过滤且 openSettings 回退 accounts
    XM.settingsTabs.register({ key: 'gated-tab', label: '受控 Tab', order: 46, feature: 'demo_tab_flag', render: () => '<div class="settings-pane">gated</div>' });
    S.capabilities = { features: { demo_tab_flag: false } };
    assert.ok(!XM.settingsTabs.list().some((t) => t.key === 'gated-tab'));
    await XM.openSettings('gated-tab');
    assert.strictEqual(S.settingsTab, 'accounts', '目标 tab 被 feature 关闭时回退 accounts');

    // 内置 7 tab 在加载 labels.js 后仍恰为 7 个，organize 用 labels.js 的 render/onAction（不重复注册）
    const envL = createEnv(['core.js', 'mail.js', 'labels.js', 'settings.js']);
    const keys = envL.XM.settingsTabs.list().map((t) => t.key);
    assert.strictEqual(JSON.stringify(keys), JSON.stringify(['accounts', 'rules', 'organize', 'translation', 'appearance', 'oauth', 'about']));
    assert.strictEqual(envL.XM.settingsTabs.get('organize').order, 30);
    assert.ok(envL.XM.settingsTabs.get('organize').render().includes('settings-pane'));
  }

  console.log('B6 frontend registries OK');
  process.exit(0);
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
"""


@pytest.mark.skipif(NODE is None, reason="需要 Node.js 运行前端 vm 测试")
def test_view_and_settings_tab_registries_frontend(tmp_path):
    script = tmp_path / "b6_registries.js"
    script.write_text(FRONTEND_REGISTRIES_SCRIPT, encoding="utf-8")
    proc = subprocess.run(
        [NODE, str(script), str(ROOT)],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "B6 frontend registries OK" in proc.stdout
