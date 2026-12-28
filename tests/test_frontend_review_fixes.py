"""前端 P2 修复的离线回归（Node vm 加载真实 core.js / mail.js / settings.js）。

覆盖：
- P2-5 会话子邮件分页（append / offset / as_of_id / minLoaded / 加载更多按钮）
- P2-6 附件图片预览 seq 跨「关闭重开」单调递增，旧 probe 不覆盖新预览且释放 blob URL
- P2-7 翻译表单脏数据时 SSE 事件不重建表单、在途 GET 不覆盖输入
- P2-8 翻译保存 PUT 与在途 GET 竞态：晚到 GET 不覆盖刚保存结果
- P2-10 sync-flags SSE 强制刷新列表（overview 签名不变时也刷新）；listSignature 含 latest_inbox.seen
- P2-11 pollOverview / refreshOverviewOnly 序号保护与排队补跑
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="需要 Node.js 运行前端 vm 回归")

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const ROOT = process.argv[2];
const JS_DIR = path.join(ROOT, 'xmail', 'static', 'js');
const ICONS = path.join(ROOT, 'xmail', 'static', 'icons.js');

function read(p) { return fs.readFileSync(p, 'utf8'); }
const tick = (ms) => new Promise((r) => setTimeout(r, ms == null ? 0 : ms));
let urlCounter = 0;

function createEnv() {
  const elements = new Map();
  const images = [];
  const revoked = [];
  let openModalCalls = 0;
  let fetchImpl = async () => { throw new Error('no fetch handler'); };

  function makeEl(id) {
    return {
      id: id || '',
      innerHTML: '',
      textContent: '',
      value: '',
      checked: false,
      disabled: false,
      hidden: false,
      style: {},
      dataset: {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute() {},
      removeAttribute() {},
      toggleAttribute() {},
      addEventListener() {},
      removeEventListener() {},
      querySelector() { return null; },
      querySelectorAll() { return []; },
      contains() { return false; },
      appendChild() {},
      insertAdjacentHTML() {},
      remove() {},
      closest() { return null; },
      focus() {},
    };
  }

  const documentStub = {
    hidden: false,
    title: '',
    activeElement: null,
    documentElement: { style: {} },
    body: { classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, appendChild() {} },
    getElementById(id) { return elements.get(id) || null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    createElement() { return makeEl(''); },
    addEventListener() {},
    removeEventListener() {},
    contains() { return false; },
    execCommand() { return false; },
  };

  const localStorageStub = {
    _m: new Map(),
    getItem(k) { return this._m.has(k) ? this._m.get(k) : null; },
    setItem(k, v) { this._m.set(k, String(v)); },
    removeItem(k) { this._m.delete(k); },
  };

  const URLStub = {
    createObjectURL() { const u = 'blob:fake/' + (++urlCounter); return u; },
    revokeObjectURL(u) { revoked.push(u); },
  };

  class FakeImage {
    constructor() {
      this.onload = null;
      this.onerror = null;
      this.naturalWidth = 10;
      this.naturalHeight = 20;
      this._src = '';
      images.push(this);
    }
    set src(v) { this._src = v; }
    get src() { return this._src; }
  }

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    URL: URLStub,
    URLSearchParams,
    AbortController,
    Blob: globalThis.Blob,
    Image: FakeImage,
    navigator: { onLine: true, clipboard: null },
    localStorage: localStorageStub,
    document: documentStub,
    fetch: (url, init) => fetchImpl(url, init),
    history: { replaceState() {}, pushState() {}, back() {} },
    location: { search: '', pathname: '/', hash: '' },
    addEventListener() {},
    removeEventListener() {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(read(ICONS), sandbox, { filename: 'icons.js' });
  vm.runInContext(read(path.join(JS_DIR, 'core.js')), sandbox, { filename: 'core.js' });
  const XM = sandbox.XM;
  XM.openModal = function () { openModalCalls += 1; };
  vm.runInContext(read(path.join(JS_DIR, 'mail.js')), sandbox, { filename: 'mail.js' });
  vm.runInContext(read(path.join(JS_DIR, 'settings.js')), sandbox, { filename: 'settings.js' });

  return {
    sandbox,
    XM,
    S: XM.S,
    elements,
    images,
    revoked,
    document: documentStub,
    setFetch(fn) { fetchImpl = fn; },
    setEl(id, props) { const el = makeEl(id); Object.assign(el, props || {}); elements.set(id, el); return el; },
    el(id) { return elements.get(id); },
    openModalCalls() { return openModalCalls; },
  };
}

function jsonResp(data, status) {
  status = status == null ? 200 : status;
  return { ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(data) };
}

function mkMsg(id, key) {
  return {
    id, thread_key: key, subject: 's' + id, sender_name: 'A', sender_email: 'a@b.c',
    date_ts: 1700000000 - id, seen: 1, flagged: 0, category: 'notice',
  };
}

function mkOverview(tag, unread) {
  return {
    accounts: [],
    counts: { inbox: 10, unread, starred: 0, attachments: 0, sent: 0, archive: 0, junk: 0, trash: 0 },
    categories: {},
    attachment_total: 0,
    folders: [],
    labels: [],
    views: [],
    snoozed: { count: 0, unread: 0 },
    sync: { syncing: [], pending: [], seq: 1, last_done_at: 0 },
    latest_inbox: null,
    server_time: 1,
    demo: false,
  };
}

function setupThreadState(env) {
  const S = env.S;
  const key = 'a'.repeat(24);
  S.view = 'inbox';
  S.folder = '';
  S.category = '';
  S.accountId = null;
  S.q = '';
  S.filters = [];
  S.filterMatch = 'all';
  S.filterSort = 'date';
  S.asOfId = 777;
  S.threaded = true;
  S.expandedThreads = new Set([key]);
  S.threadChildren = {};
  S.threadLoading = {};
  S.threadErrors = {};
  S.threadTotals = {};
  S.threadMoreLoading = {};
  S.items = [];
  S.detail = null;
  S.total = 1;
  S.messageTotal = 120;
  env.XM.decorateFilterParams = function (params, opts) {
    if (opts && opts.asOfId) params.set('as_of_id', String(opts.asOfId));
    return params;
  };
  return key;
}

function installThreadFetch(env, calls, total) {
  env.setFetch(async (url) => {
    const u = new URL(url, 'http://x');
    const offset = Number(u.searchParams.get('offset') || 0);
    const limit = Number(u.searchParams.get('limit') || 100);
    calls.push({
      url,
      offset: u.searchParams.get('offset'),
      limit: u.searchParams.get('limit'),
      thread: u.searchParams.get('thread'),
      as_of: u.searchParams.get('as_of_id'),
    });
    const items = [];
    for (let i = offset; i < Math.min(total, offset + limit); i++) items.push(mkMsg(1000 + i, u.searchParams.get('thread')));
    return jsonResp({ items, total, offset, limit });
  });
}

const TRANSLATION_DATA = {
  provider: 'baidu',
  provider_label: '百度翻译',
  provider_from_env: false,
  protocol: 'openai',
  protocol_label: 'OpenAI 兼容',
  protocols: [{ id: 'openai', label: 'OpenAI 兼容' }],
  protocol_from_env: false,
  target_lang: 'zh',
  languages: [{ code: 'zh', label: '中文' }],
  usage: {},
  providers: [
    {
      id: 'baidu', label: '百度翻译', configured: true, has_key: true, from_env: false,
      app_id_from_env: false, key_from_env: false, app_id: 'APP123',
    },
    {
      id: 'custom', label: '自选平台', configured: false, has_key: false, from_env: false,
      base_url_from_env: false, model_from_env: false, key_from_env: false,
      base_url: 'https://api.example.com', model: 'm1',
    },
  ],
};

function setupTranslationEnv(env) {
  const S = env.S;
  S.settingsOpen = true;
  S.settingsTab = 'translation';
  S.settingsTranslation = JSON.parse(JSON.stringify(TRANSLATION_DATA));
  env.setEl('translation-provider', { value: 'baidu' });
  env.setEl('translation-target-lang', { value: 'zh' });
  env.setEl('translation-protocol', { value: 'openai' });
  env.setEl('translation-app-id', { value: 'APP123' });
  env.setEl('translation-base-url', { value: 'https://api.example.com' });
  env.setEl('translation-model', { value: 'm1' });
  env.setEl('translation-key', { value: '' });
  env.setEl('translation-custom-key', { value: '' });
  env.setEl('translation-clear-key', { checked: false });
  env.setEl('translation-clear-key-custom', { checked: false });
  return S.settingsTranslation;
}

const results = [];
async function test(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
  } catch (e) {
    results.push({ name, ok: false, error: String((e && e.stack) || e) });
  }
}

(async () => {
  await test('P2-5 loadThreadChildren 首屏 100 条，append 用 offset=100 且带 as_of_id', async () => {
    const env = createEnv();
    const key = setupThreadState(env);
    const calls = [];
    installThreadFetch(env, calls, 120);
    await env.XM.loadThreadChildren(key);
    assert.strictEqual(env.S.threadChildren[key].length, 100);
    assert.strictEqual(env.S.threadTotals[key], 120);
    assert.strictEqual(calls.length, 1);
    assert.strictEqual(calls[0].offset, null);
    assert.strictEqual(calls[0].limit, '100');
    assert.strictEqual(calls[0].thread, key);
    assert.strictEqual(calls[0].as_of, '777');
    await env.XM.loadThreadChildren(key, { append: true });
    assert.strictEqual(env.S.threadChildren[key].length, 120);
    assert.strictEqual(new Set(env.S.threadChildren[key].map((x) => x.id)).size, 120);
    assert.strictEqual(calls.length, 2);
    assert.strictEqual(calls[1].offset, '100');
    assert.strictEqual(calls[1].as_of, '777');
  });

  await test('P2-5 minLoaded 循环 append 补齐到原条数', async () => {
    const env = createEnv();
    const key = setupThreadState(env);
    const calls = [];
    installThreadFetch(env, calls, 120);
    await env.XM.loadThreadChildren(key, { minLoaded: 120 });
    assert.strictEqual(env.S.threadChildren[key].length, 120);
    assert.strictEqual(calls.length, 2);
    assert.strictEqual(calls[1].offset, '100');
  });

  await test('P2-5 会话子邮件渲染「加载更多」按钮（data-thread-for + data-thread-more）', async () => {
    const env = createEnv();
    const key = setupThreadState(env);
    const S = env.S;
    S.overview = {
      accounts: [{ id: 1, email: 'a@b.c', color: '#123456', display_name: 'A' }],
      counts: {}, categories: {}, sync: { syncing: [], pending: [], seq: 0, last_done_at: 0 },
    };
    S.items = [{
      id: 1000, thread_key: key, thread_count: 120, thread_unread: 0, thread_flagged: 0,
      subject: 'x', sender_name: 'A', sender_email: 'a@b.c', date_ts: 1700000000,
      seen: 1, flagged: 0, category: 'notice', account_id: 1,
    }];
    S.threadChildren[key] = [mkMsg(1000, key)];
    for (let i = 1; i < 100; i++) S.threadChildren[key].push(mkMsg(1000 + i, key));
    S.threadTotals[key] = 120;
    const listEl = env.setEl('message-list');
    env.XM.renderList();
    assert.ok(listEl.innerHTML.indexOf('data-thread-more="' + key + '"') >= 0, '缺少加载更多按钮');
    assert.ok(listEl.innerHTML.indexOf('data-thread-for="' + key + '"') >= 0, '按钮外层缺少 data-thread-for');
    assert.ok(listEl.innerHTML.indexOf('加载更多（还有 20 封）') >= 0, '剩余数量文案不对');
  });

  await test('P2-6 关闭后重开：旧图片 probe.onload 不覆盖新预览并释放旧 blob URL', async () => {
    const env = createEnv();
    const S = env.S;
    env.setFetch(async () => ({ ok: true, status: 200, blob: async () => ({ size: 100 }) }));
    const attA = { idx: 0, filename: 'a.png', content_type: 'image/png' };
    const attB = { idx: 1, filename: 'b.png', content_type: 'image/png' };
    await env.XM.openAttachmentPreviewFor(1, attA, { source: 'reader' });
    const imgA = env.images[env.images.length - 1];
    assert.ok(imgA);
    const urlA = imgA.src;
    env.XM.closeAttachmentPreview({ skipHistory: true, skipRender: true });
    assert.strictEqual(S.attachViewer, null);
    await env.XM.openAttachmentPreviewFor(2, attB, { source: 'reader' });
    const imgB = env.images[env.images.length - 1];
    const vB = S.attachViewer;
    assert.ok(vB && vB.messageId === 2);
    const seqB = vB.seq;
    imgA.onload();
    assert.strictEqual(S.attachViewer, vB);
    assert.strictEqual(S.attachViewer.seq, seqB);
    assert.strictEqual(S.attachViewer.url, '');
    assert.ok(env.revoked.indexOf(urlA) >= 0, '旧 blob URL 未释放');
    imgB.onload();
    assert.strictEqual(S.attachViewer.url, imgB.src);
    assert.strictEqual(S.attachViewer.loading, false);
  });

  await test('P2-6 切换预览时释放上一个未完成的 probe URL 且旧 onload 失效', async () => {
    const env = createEnv();
    const S = env.S;
    env.setFetch(async () => ({ ok: true, status: 200, blob: async () => ({ size: 100 }) }));
    const attA = { idx: 0, filename: 'a.png', content_type: 'image/png' };
    const attB = { idx: 1, filename: 'b.png', content_type: 'image/png' };
    await env.XM.openAttachmentPreviewFor(1, attA, { source: 'reader' });
    const imgA = env.images[env.images.length - 1];
    await env.XM.openAttachmentPreviewFor(1, attB, { source: 'reader' });
    const imgB = env.images[env.images.length - 1];
    assert.ok(env.revoked.indexOf(imgA.src) >= 0, '切换预览未释放旧 probe URL');
    imgA.onload();
    assert.strictEqual(S.attachViewer.url, '');
    imgB.onload();
    assert.strictEqual(S.attachViewer.url, imgB.src);
  });

  await test('P2-7 翻译表单有未保存输入时 SSE 事件不触发重载', async () => {
    const env = createEnv();
    setupTranslationEnv(env);
    env.el('translation-key').value = 'sk-user-typing';
    let fetches = 0;
    env.setFetch(async () => { fetches++; return jsonResp(TRANSLATION_DATA); });
    env.XM.onTranslationEvent();
    await tick(5);
    assert.strictEqual(fetches, 0);
    assert.strictEqual(env.el('translation-key').value, 'sk-user-typing');
    assert.strictEqual(env.S.settingsTranslation.provider, 'baidu');
  });

  await test('P2-7 在途 loadTranslation 返回时不覆盖脏表单也不重绘', async () => {
    const env = createEnv();
    setupTranslationEnv(env);
    env.el('translation-key').value = 'sk-user-typing';
    const before = env.openModalCalls();
    const newData = JSON.parse(JSON.stringify(TRANSLATION_DATA));
    newData.target_lang = 'en';
    env.setFetch(async () => jsonResp(newData));
    await env.XM.loadTranslation(true);
    assert.strictEqual(env.S.settingsTranslation.target_lang, 'zh');
    assert.strictEqual(env.openModalCalls(), before);
    assert.strictEqual(env.S.settingsTranslationLoading, false);
  });

  await test('P2-7 重试按钮 discardDirty 可强制刷新并重绘', async () => {
    const env = createEnv();
    setupTranslationEnv(env);
    env.el('translation-key').value = 'sk-user-typing';
    const before = env.openModalCalls();
    const newData = JSON.parse(JSON.stringify(TRANSLATION_DATA));
    newData.target_lang = 'en';
    env.setFetch(async () => jsonResp(newData));
    await env.XM.loadTranslation(true, { discardDirty: true });
    assert.strictEqual(env.S.settingsTranslation.target_lang, 'en');
    assert.ok(env.openModalCalls() > before);
  });

  await test('P2-7 表单未修改时 SSE 事件仍会触发重载', async () => {
    const env = createEnv();
    setupTranslationEnv(env);
    let fetches = 0;
    env.setFetch(async () => { fetches++; return jsonResp(TRANSLATION_DATA); });
    env.XM.onTranslationEvent();
    await tick(10);
    assert.strictEqual(fetches, 1);
  });

  await test('P2-8 保存 PUT 成功后，晚到的旧 GET 不覆盖已保存配置且 loading 不卡住', async () => {
    const env = createEnv();
    const data = setupTranslationEnv(env);
    const S = env.S;
    const saved = JSON.parse(JSON.stringify(data));
    saved.target_lang = 'en';
    let resolveGet = null;
    let getStarted = false;
    env.setFetch((url, init) => {
      const method = (init && init.method) || 'GET';
      if (url === '/api/settings/translation' && method === 'GET') {
        getStarted = true;
        return new Promise((res) => { resolveGet = res; });
      }
      if (url === '/api/settings/translation' && method === 'PUT') {
        return Promise.resolve(jsonResp(saved));
      }
      throw new Error('unexpected fetch ' + method + ' ' + url);
    });
    const pLoad = env.XM.loadTranslation(true);
    assert.ok(getStarted);
    assert.strictEqual(S.settingsTranslationLoading, true);
    const btn = { disabled: false };
    await env.XM.saveTranslationSettings(btn);
    assert.strictEqual(btn.disabled, true);
    assert.strictEqual(S.settingsTranslation.target_lang, 'en');
    assert.strictEqual(S.settingsTranslationLoading, false);
    resolveGet(jsonResp(data));
    await pLoad;
    assert.strictEqual(S.settingsTranslation.target_lang, 'en');
    assert.strictEqual(S.settingsTranslationLoading, false);
  });

  await test('P2-10 listSignature 区分 latest_inbox 的 seen 明细', async () => {
    const env = createEnv();
    const a = { counts: {}, categories: {}, accounts: [], folders: [], labels: [], views: [], latest_inbox: { id: 5, seen: true } };
    const b = JSON.parse(JSON.stringify(a));
    b.latest_inbox.seen = false;
    assert.notStrictEqual(env.XM.listSignature(a), env.XM.listSignature(b));
  });

  await test('P2-10 sync-flags SSE 在 overview 签名不变时也强制刷新列表一次', async () => {
    const env = createEnv();
    const S = env.S;
    S.auth = { required: true, authenticated: true };
    const ov = mkOverview('same', 1);
    S.overview = ov;
    S.overviewSig = env.XM.overviewSig(ov);
    S.localChangeAt = 0;
    const updates = [];
    env.XM.onOverviewUpdated = async (info) => { updates.push(info); };
    env.setFetch(async () => jsonResp(ov));
    env.XM.handleServerEvent({ kind: 'change', scope: 'messages', action: 'sync-flags', folder: 'INBOX' });
    if (S.eventRefreshTimer) { clearTimeout(S.eventRefreshTimer); S.eventRefreshTimer = null; }
    await env.XM.pollOverview();
    assert.strictEqual(updates.length, 1);
    assert.strictEqual(updates[0].listChanged, true);
    await env.XM.pollOverview();
    assert.strictEqual(updates.length, 1);
  });

  await test('P2-11 旧 poll 响应不覆盖更新的 overview', async () => {
    const env = createEnv();
    const S = env.S;
    S.auth = { required: true, authenticated: true };
    S.overview = mkOverview('init', 3);
    S.overviewSig = env.XM.overviewSig(S.overview);
    S.pollInFlight = false;
    S.overviewRefreshInFlight = null;
    S.pollQueued = false;
    env.XM.onOverviewUpdated = async () => {};
    const pending = [];
    env.setFetch(() => new Promise((res) => pending.push(res)));
    const pPoll = env.XM.pollOverview();
    const pRef = env.XM.refreshOverviewOnly();
    assert.strictEqual(pending.length, 2);
    const ovNew = mkOverview('new', 1);
    pending[1](jsonResp(ovNew));
    await pRef;
    assert.strictEqual(JSON.stringify(S.overview), JSON.stringify(ovNew));
    const ovOld = mkOverview('old', 9);
    pending[0](jsonResp(ovOld));
    await pPoll;
    assert.strictEqual(JSON.stringify(S.overview), JSON.stringify(ovNew));
  });

  await test('P2-11 refresh 在途时 pollOverview 让路并排队补跑', async () => {
    const env = createEnv();
    const S = env.S;
    S.auth = { required: true, authenticated: true };
    S.overview = mkOverview('init', 3);
    S.overviewSig = env.XM.overviewSig(S.overview);
    S.pollInFlight = false;
    S.overviewRefreshInFlight = null;
    S.pollQueued = false;
    env.XM.onOverviewUpdated = async () => {};
    let fetches = 0;
    let resolveOv = null;
    env.setFetch(() => { fetches++; return new Promise((res) => { resolveOv = res; }); });
    const r = env.XM.refreshOverviewOnly();
    await env.XM.pollOverview();
    assert.strictEqual(fetches, 1);
    assert.strictEqual(S.pollQueued, true);
    resolveOv(jsonResp(mkOverview('fresh', 1)));
    await r;
    assert.strictEqual(S.pollQueued, false);
    assert.ok(S.eventRefreshTimer != null, '补跑未排队');
    clearTimeout(S.eventRefreshTimer);
    S.eventRefreshTimer = null;
  });

  await test('P2-11 过期的 refreshOverviewOnly 仍返回 ov 但不写回 S.overview', async () => {
    const env = createEnv();
    const S = env.S;
    S.auth = { required: true, authenticated: true };
    const init = mkOverview('init', 3);
    S.overview = init;
    S.overviewSig = env.XM.overviewSig(S.overview);
    S.pollInFlight = false;
    S.overviewRefreshInFlight = null;
    S.pollQueued = false;
    env.XM.onOverviewUpdated = async () => {};
    const resolvers = [];
    env.setFetch(() => new Promise((res) => resolvers.push(res)));
    const r1 = env.XM.refreshOverviewOnly();
    S.overviewRefreshInFlight = null;
    const p = env.XM.pollOverview();
    assert.strictEqual(resolvers.length, 2);
    const ovStale = mkOverview('stale', 9);
    resolvers[0](jsonResp(ovStale));
    const got = await r1;
    assert.strictEqual(JSON.stringify(got), JSON.stringify(ovStale));
    assert.strictEqual(JSON.stringify(S.overview), JSON.stringify(init));
    const ovFresh = mkOverview('fresh', 1);
    resolvers[1](jsonResp(ovFresh));
    await p;
    assert.strictEqual(JSON.stringify(S.overview), JSON.stringify(ovFresh));
  });

  await test('翻译平台热切换：下拉不再被 env 禁用，不显示锁定提示', async () => {
    const env = createEnv();
    const S = env.S;
    S.settingsOpen = true;
    S.settingsTab = 'translation';
    const d = JSON.parse(JSON.stringify(TRANSLATION_DATA));
    d.provider = 'custom';
    d.provider_from_env = true;
    S.settingsTranslation = d;
    const html = env.XM.renderTranslationPane();
    assert.ok(html.indexOf('id="translation-provider" disabled') === -1, '下拉仍被禁用');
    assert.ok(html.indexOf('不能在此切换') === -1, '仍显示锁定提示');
    assert.ok(html.indexOf('立即热生效') >= 0, '缺少热生效提示');
  });

  await test('翻译平台热切换：切换下拉 PUT 仅带 provider，成功后更新状态与用量并重置阅读器译文', async () => {
    const env = createEnv();
    const S = env.S;
    const data = setupTranslationEnv(env);
    data.provider_from_env = true;
    const calls = [];
    env.setFetch(async (url, init) => {
      const method = (init && init.method) || 'GET';
      calls.push({ url, method, body: init && init.body ? JSON.parse(init.body) : null });
      if (url === '/api/settings/translation' && method === 'PUT') {
        const next = JSON.parse(JSON.stringify(data));
        next.provider = 'custom';
        next.provider_label = '自选平台';
        next.usage = { provider: 'custom', month_chars: 123 };
        return jsonResp(next);
      }
      if (url === '/api/capabilities') return jsonResp({ translation: {} });
      throw new Error('unexpected fetch ' + method + ' ' + url);
    });
    S.translation = { messageId: 7, showTranslated: true, bodyText: '旧平台译文' };
    S.translationSeq = 1;
    S.translationAbort = null;
    env.setEl('translation-provider-error', { textContent: '', hidden: true });
    const sel = env.setEl('translation-provider', { value: 'custom', disabled: false });
    env.el('translation-target-lang').value = 'zh';  // 用户未改目标语言
    await env.XM.switchTranslationProvider(sel);
    const puts = calls.filter((c) => c.method === 'PUT');
    assert.strictEqual(puts.length, 1);
    assert.strictEqual(JSON.stringify(puts[0].body), JSON.stringify({ provider: 'custom' }));
    assert.strictEqual(S.settingsTranslation.provider, 'custom');
    assert.strictEqual(S.settingsTranslation.usage.month_chars, 123);
    assert.strictEqual(S.translation.messageId, null, '阅读器旧译文未清');
    assert.strictEqual(S.translation.showTranslated, false);
    assert.strictEqual(sel.disabled, false);
  });

  await test('翻译平台热切换：失败回滚下拉值并显示错误，保留表单未保存输入', async () => {
    const env = createEnv();
    const S = env.S;
    setupTranslationEnv(env);
    env.setFetch(async (url, init) => {
      const method = (init && init.method) || 'GET';
      if (method === 'PUT') return jsonResp({ error: '不支持的平台' }, 400);
      throw new Error('unexpected fetch');
    });
    env.setEl('translation-provider-error', { textContent: '', hidden: true });
    const sel = env.setEl('translation-provider', { value: 'custom', disabled: false });
    env.el('translation-app-id').value = 'UNSAVED-APP';
    await env.XM.switchTranslationProvider(sel);
    assert.strictEqual(sel.value, 'baidu');
    assert.strictEqual(sel.disabled, false);
    assert.strictEqual(env.el('translation-provider-error').textContent, '不支持的平台');
    assert.strictEqual(env.el('translation-provider-error').hidden, false);
    assert.strictEqual(S.settingsTranslation.provider, 'baidu');
    assert.strictEqual(env.el('translation-app-id').value, 'UNSAVED-APP');
  });

  await test('翻译平台热切换：选回当前平台不发请求；用量 SSE 不清阅读器译文', async () => {
    const env = createEnv();
    const S = env.S;
    setupTranslationEnv(env);
    let puts = 0;
    env.setFetch(async (url, init) => {
      const method = (init && init.method) || 'GET';
      if (method === 'PUT') { puts++; return jsonResp({}); }
      return jsonResp({ translation: { provider: 'baidu' } });
    });
    env.setEl('translation-provider-error', { textContent: '', hidden: true });
    const sel = env.setEl('translation-provider', { value: 'baidu', disabled: false });
    await env.XM.switchTranslationProvider(sel);
    assert.strictEqual(puts, 0);

    S.settingsOpen = false;
    S.translation = { messageId: 9, showTranslated: true, bodyText: '刚翻好的译文' };
    env.XM.handleServerEvent({ kind: 'change', scope: 'translation' });
    assert.strictEqual(S.translation.bodyText, '刚翻好的译文', '用量事件误清了阅读器译文');

    S.translation = { messageId: 9, showTranslated: true, bodyText: '旧平台译文' };
    env.XM.handleServerEvent({ kind: 'change', scope: 'translation', action: 'settings' });
    assert.strictEqual(S.translation.messageId, null, '设置保存事件未清阅读器译文');
  });

  const failed = results.filter((r) => !r.ok);
  console.log(JSON.stringify(results, null, 2));
  process.exit(failed.length ? 1 : 0);
})().catch((e) => {
  console.error(e && e.stack || e);
  process.exit(2);
});
"""


def test_frontend_review_fixes(tmp_path: Path):
    script = tmp_path / "frontend_review_fixes.js"
    script.write_text(HARNESS, encoding="utf-8")
    proc = subprocess.run(
        [NODE, str(script), str(ROOT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if proc.returncode != 0:
        details = proc.stdout + "\n" + proc.stderr
        try:
            results = json.loads(proc.stdout)
            bad = [r for r in results if not r.get("ok")]
            details = "\n".join(f"{r['name']}: {r.get('error')}" for r in bad)
        except Exception:
            pass
        pytest.fail(f"Node vm 前端回归失败：\n{details}")
