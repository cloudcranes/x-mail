"""看板与阅读器 / 快捷键 / 筛选 / URL 联动的前端回归（Node vm 加载真实 core/mail/search/dashboard/app）。

覆盖独立审查确认的问题：
- Top 发件人点击下钻条件经真实 decorateFilterParams 序列化后能精确匹配发件地址
- 进入看板无条件关闭进行中的详情加载（含 S.detail 尚未返回时），中止请求并清空 selectedId / body.reading
- 看板态下按 s/u/e/x/#/Delete/a/r/f// 快捷键不触发邮件写操作或打开隐藏搜索框
- openMessageById（通知点击等）与 URL ?view=dashboard&m=<id> 自动退出看板并正常展示阅读器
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

function createEnv(opts) {
  opts = opts || {};
  const elements = new Map();
  const listeners = {};
  const docListeners = {};
  const historyCalls = [];
  let fetchImpl = async () => { throw new Error('no fetch handler'); };

  function makeClassList() {
    const set = new Set();
    return {
      _set: set,
      add(...cls) { cls.forEach((c) => set.add(c)); },
      remove(...cls) { cls.forEach((c) => set.delete(c)); },
      toggle(cls, force) {
        const on = force === undefined ? !set.has(cls) : !!force;
        if (on) set.add(cls); else set.delete(cls);
        return on;
      },
      contains(cls) { return set.has(cls); },
    };
  }

  function makeEl(id, tag) {
    const listenersEl = {};
    return {
      id: id || '',
      tagName: (tag || 'DIV').toUpperCase(),
      innerHTML: '', textContent: '', title: '', value: '', checked: false, disabled: false, hidden: false,
      scrollTop: 0, scrollHeight: 0, clientHeight: 0, offsetHeight: 0,
      style: { setProperty() {} }, dataset: {}, children: [],
      classList: makeClassList(),
      setAttribute() {}, removeAttribute() {}, toggleAttribute() {}, hasAttribute() { return false; },
      getAttribute() { return null; },
      addEventListener(t, fn) { (listenersEl[t] = listenersEl[t] || []).push(fn); },
      removeEventListener() {},
      _emit(t, ev) { (listenersEl[t] || []).forEach((fn) => fn(ev || {})); },
      querySelector() { return null; }, querySelectorAll() { return []; },
      contains() { return false; }, appendChild() {}, insertAdjacentHTML() {}, remove() {},
      closest() { return null; }, focus() {}, select() {}, click() {},
      getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; },
      getClientRects() { return [{ width: 10, height: 10 }]; },
    };
  }

  const ids = [
    'app', 'sidebar', 'message-list', 'reader-pane', 'list-title', 'list-subtitle',
    'dashboard-center', 'attachment-center', 'search-input', 'sync-btn', 'filter-panel',
  ];
  ids.forEach((id) => elements.set(id, makeEl(id)));
  const listPane = makeEl('list-pane');
  listPane.classList.add('list-pane');
  const appEl = elements.get('app');
  appEl.classList.add('app');

  const documentStub = {
    hidden: false,
    title: '',
    readyState: opts.docReadyState || 'complete',
    activeElement: null,
    documentElement: { style: { setProperty() {} }, classList: makeClassList() },
    body: { classList: makeClassList(), appendChild() {}, contains() { return true; } },
    getElementById(id) { return elements.get(id) || null; },
    querySelector(sel) {
      if (sel === '.list-pane') return listPane;
      return null;
    },
    querySelectorAll() { return []; },
    createElement(tag) { return makeEl('', tag); },
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    removeEventListener() {},
    contains() { return true; },
    execCommand() { return false; },
  };

  const localStorageStub = {
    _m: new Map(),
    getItem(k) { return this._m.has(k) ? this._m.get(k) : null; },
    setItem(k, v) { this._m.set(k, String(v)); },
    removeItem(k) { this._m.delete(k); },
  };

  const sandbox = {
    console,
    setTimeout, clearTimeout, setInterval, clearInterval,
    URL, URLSearchParams, AbortController,
    Blob: globalThis.Blob,
    Image: function () {},
    innerWidth: opts.innerWidth || 1280,
    navigator: { onLine: true, clipboard: null, userAgent: 'node-vm' },
    localStorage: localStorageStub,
    document: documentStub,
    fetch: (url, init) => fetchImpl(url, init),
    history: {
      state: null,
      replaceState(s, _t, url) { historyCalls.push(['replace', url]); this.state = s; },
      pushState(s, _t, url) { historyCalls.push(['push', url]); this.state = s; },
      back() { historyCalls.push(['back']); },
    },
    location: { search: opts.search || '', pathname: '/', hash: '', href: 'http://localhost/' + (opts.search || '') },
    addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
    removeEventListener() {},
    matchMedia() { return { matches: false, addEventListener() {}, addListener() {} }; },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(read(ICONS), sandbox, { filename: 'icons.js' });
  for (const f of ['core.js', 'mail.js', 'dashboard.js', 'search.js', 'app.js']) {
    vm.runInContext(read(path.join(JS_DIR, f)), sandbox, { filename: f });
  }

  const S = sandbox.XM.S;
  S.auth = { required: false, authenticated: true };
  S.overview.accounts = [{ id: 1, email: 'a@b.c', display_name: 'A', color: '#123456', enabled: 1, unread: 0, total: 0 }];
  S.overview.counts = { inbox: 1, unread: 1, starred: 0, attachments: 0, sent: 0, archive: 0, junk: 0, trash: 0 };

  function keydown(key, extra) {
    let prevented = false;
    const ev = Object.assign({
      key,
      target: { tagName: 'BODY', closest() { return null; } },
      preventDefault() { prevented = true; },
      stopPropagation() {},
    }, extra || {});
    (docListeners.keydown || []).forEach((fn) => fn(ev));
    return prevented;
  }

  return {
    sandbox, XM: sandbox.XM, S,
    elements, listPane, appEl, document: documentStub,
    historyCalls, keydown,
    el(id) { return elements.get(id) || elements.set(id, makeEl(id)).get(id); },
    setFetch(fn) { fetchImpl = fn; },
  };
}

function jsonResp(data, status) {
  status = status == null ? 200 : status;
  return { ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(data) };
}

function mkMsg(id) {
  return {
    id, thread_key: '', subject: 'subj ' + id, sender_name: 'Sender', sender_email: 's' + id + '@example.com',
    date_ts: 1798459200 - id, seen: 0, flagged: 0, category: 'important', folder_role: 'inbox',
    folder: 'INBOX', account_id: 1, has_attachments: 0, snippet: '', size: 100,
  };
}

function mkDetail(id) {
  return Object.assign(mkMsg(id), {
    body_text: '正文 ' + id, body_html: '<p>正文 ' + id + '</p>', body_html_clean: '<p>正文 ' + id + '</p>',
    attachments: [], recipients_to: 'me@example.com', recipients_cc: '', message_id: '<m' + id + '>',
    account: { id: 1, email: 'a@b.c', display_name: 'A' }, images_loaded: true,
  });
}

function listResponse(items, total) {
  return {
    items, total: total == null ? items.length : total, offset: 0, limit: 50,
    unread_total: items.filter((x) => !x.seen).length, category_counts: {},
    view: 'inbox', category: '', folder: '', sort: 'date', as_of_id: 999, next_cursor: '', threaded: false,
  };
}

const results = [];
async function test(name, fn) {
  try { await fn(); results.push({ name, ok: true }); }
  catch (e) { results.push({ name, ok: false, error: String((e && e.stack) || e) }); }
}

(async () => {
  await test('Top 发件人点击：经真实 decorateFilterParams 序列化 filters（equals 发件地址）', async () => {
    const env = createEnv();
    const { XM, S } = env;
    S.view = 'dashboard';
    const urls = [];
    env.setFetch(async (u) => {
      urls.push(String(u));
      return jsonResp(listResponse([mkMsg(1)], 1));
    });
    XM.handleDashboardClick({
      target: { closest(sel) { return sel === '[data-dash-sender]' ? { dataset: { dashSender: '"john doe"@example.com' } } : null; } },
    });
    await tick(10);
    const listUrl = urls.find((u) => u.startsWith('/api/messages?'));
    assert.ok(listUrl, '应请求 /api/messages，实际: ' + JSON.stringify(urls));
    const q = new URL(listUrl, 'http://x').searchParams;
    assert.strictEqual(q.get('view'), 'inbox');
    assert.strictEqual(q.get('q'), null, '不应依赖 q=from: 分词');
    const filters = JSON.parse(q.get('filters'));
    assert.strictEqual(filters.match, 'all');
    assert.deepStrictEqual(filters.filters, [{ field: 'from', op: 'equals', value: '"john doe"@example.com' }]);
  });

  await test('切入看板时中止在途详情并清空阅读状态（S.detail 尚未返回）', async () => {
    const env = createEnv();
    const { XM, S, document } = env;
    S.view = 'inbox';
    S.threadsOverride = false;
    const detailSignals = [];
    env.setFetch(async (u, init) => {
      u = String(u);
      if (u.startsWith('/api/messages?')) return jsonResp(listResponse([mkMsg(55)], 1));
      if (u.startsWith('/api/messages/55')) {
        if (init && init.signal) detailSignals.push(init.signal);
        // 模拟慢接口：即使被 abort，稍后仍 resolve，检验 seq / 视图守卫
        await tick(40);
        return jsonResp(mkDetail(55));
      }
      if (u.includes('/action')) throw new Error('看板态不应发起写操作: ' + u);
      return jsonResp({});
    });

    await XM.loadMessages();
    // 点击邮件行（通过 selectMessage 入口，详情在途）
    XM.selectMessage(55);
    assert.strictEqual(S.selectedId, 55);
    assert.strictEqual(S.detail, null);
    assert.ok(document.body.classList.contains('reading'));

    // 立即切到看板（详情尚未返回）
    XM.openView('dashboard');
    await tick(80);

    assert.strictEqual(S.view, 'dashboard');
    assert.ok(env.appEl.classList.contains('dashboard-mode'));
    assert.strictEqual(S.selectedId, null, 'selectedId 必须清空');
    assert.strictEqual(S.detail, null, 'detail 不得在看板背后写入');
    assert.strictEqual(S.readerLoading, false, 'readerLoading 不得卡住');
    assert.ok(!document.body.classList.contains('reading'), 'body.reading 必须移除（防移动端双隐藏白屏）');
    assert.ok(detailSignals.length >= 1 && detailSignals[0].aborted, '详情请求必须被 abort');
    assert.ok(!String(env.sandbox.location.href).includes('m=55') && env.historyCalls.every((c) => !String(c[1]).includes('m=55')), 'URL 不得残留 m=55: ' + JSON.stringify(env.historyCalls));
  });

  await test('看板态下键盘快捷键不操作隐藏邮件、不聚焦隐藏搜索框', async () => {
    const env = createEnv();
    const { XM, S } = env;
    // 故意注入残留状态（即便有历史残留也不得触发写操作）
    S.view = 'dashboard';
    S.selectedId = 55;
    S.detail = mkDetail(55);
    S.items = [mkMsg(55)];
    S.overview.accounts = [];
    env.appEl.classList.add('dashboard-mode');
    env.document.body.classList.remove('reading');

    const calls = [];
    env.setFetch(async (u, init) => {
      calls.push({ u: String(u), method: (init && init.method) || 'GET' });
      return jsonResp({});
    });
    const writes = [];
    XM.toggleFlag = (id, kind) => { writes.push(['flag', id, kind]); };
    XM.archiveCurrent = () => { writes.push(['archive']); };
    XM.deleteCurrent = () => { writes.push(['delete']); };
    XM.toggleSelectCurrent = () => { writes.push(['select']); };
    XM.openCompose = (...args) => { writes.push(['compose', ...args]); };

    for (const k of ['s', 'u', 'e', 'x', '#', 'Delete', 'a', 'r', 'f', '/']) {
      env.keydown(k);
    }
    await tick(20);
    assert.deepStrictEqual(writes, [], '看板态不得触发邮件写/回复/转发/聚焦隐藏搜索框: ' + JSON.stringify(writes));
    assert.ok(calls.every((c) => c.method === 'GET'), '不应发出非 GET 请求');
  });

  await test('openMessageById 在看板态下先切到邮件视图再打开详情（通知点击场景）', async () => {
    for (const innerWidth of [1280, 390]) {
      const env = createEnv({ innerWidth });
      const { XM, S, document } = env;
      S.view = 'dashboard';
      S.threadsOverride = false;
      env.appEl.classList.add('dashboard-mode');
      env.el('dashboard-center').hidden = false;
      env.el('dashboard-center').innerHTML = '<div class="dash-view">旧看板</div>';
      const urls = [];
      env.setFetch(async (u) => {
        u = String(u);
        urls.push(u);
        if (u.startsWith('/api/dashboard')) return jsonResp({ totals: { messages: 1 }, daily: [], monthly: [], accounts: [], categories: [], attachment_kinds: [], top_senders: [] });
        if (u.startsWith('/api/messages?')) return jsonResp(listResponse([mkMsg(88)], 1));
        if (u.startsWith('/api/messages/88')) return jsonResp(mkDetail(88));
        if (u.includes('/read') || u.includes('/flag')) return jsonResp({});
        return jsonResp({});
      });

      await XM.openMessageById(88);
      await tick(30);

      assert.strictEqual(S.view, 'all', '应切到全部邮件视图（不受原筛选限制）');
      assert.ok(!env.appEl.classList.contains('dashboard-mode'), 'app.dashboard-mode 必须移除');
      assert.strictEqual(env.el('dashboard-center').hidden, true, '看板容器必须隐藏');
      assert.strictEqual(S.selectedId, 88);
      assert.ok(S.detail && Number(S.detail.id) === 88, '详情必须加载完成');
      assert.strictEqual(S.readerLoading, false);
      if (innerWidth <= 760) {
        assert.ok(document.body.classList.contains('reading'), '移动端阅读器必须可见（body.reading 且无 dashboard-mode）');
      }
      assert.ok(urls.some((u) => u.includes('view=all')), '列表请求 view=all');
    }
  });

  await test('URL ?view=dashboard&m=<id> 启动时退出看板并打开邮件，不触发双隐藏', async () => {
    const env = createEnv({ innerWidth: 390, search: '?view=dashboard&m=77', docReadyState: 'loading' });
    const { XM, S, document } = env;
    env.setFetch(async (u) => {
      u = String(u);
      if (u.startsWith('/api/messages?')) return jsonResp(listResponse([mkMsg(77)], 1));
      if (u.startsWith('/api/messages/77')) return jsonResp(mkDetail(77));
      return jsonResp({});
    });

    await XM.onAppReady();
    await tick(30);

    assert.strictEqual(S.view, 'all', 'URL 同时带 view=dashboard 与 m 时以打开邮件为准');
    assert.ok(!env.appEl.classList.contains('dashboard-mode'));
    assert.ok(!env.listPane.classList.contains('dashboard-mode'));
    assert.strictEqual(S.selectedId, 77);
    assert.ok(S.detail && Number(S.detail.id) === 77);
    assert.ok(document.body.classList.contains('reading'));
    // 阅读器可见：dashboard-mode 已去掉，reader-pane 不再被看板样式隐藏
    const listHidden = document.body.classList.contains('reading');
    const readerHiddenByDash = env.appEl.classList.contains('dashboard-mode');
    assert.ok(!(listHidden && readerHiddenByDash), 'list-pane 与 reader-pane 不得同时隐藏');
  });

  await test('纯 ?view=dashboard（不带 m）仍正常停留在看板', async () => {
    const env = createEnv({ search: '?view=dashboard', docReadyState: 'loading' });
    const { XM, S } = env;
    env.setFetch(async (u) => {
      u = String(u);
      if (u.startsWith('/api/dashboard')) {
        return jsonResp({ totals: { messages: 0 }, daily: [], monthly: [], accounts: [], categories: [], attachment_kinds: [], top_senders: [] });
      }
      if (u.startsWith('/api/messages?')) throw new Error('看板态不应拉邮件列表');
      return jsonResp({});
    });
    await XM.onAppReady();
    assert.strictEqual(S.view, 'dashboard');
    assert.ok(env.appEl.classList.contains('dashboard-mode'));
    assert.strictEqual(S.detail, null);
  });

  const failed = results.filter((r) => !r.ok);
  console.log(JSON.stringify(results, null, 2));
  process.exit(failed.length ? 1 : 0);
})().catch((e) => {
  console.error(e && e.stack || e);
  process.exit(2);
});
"""


def test_dashboard_integration(tmp_path: Path):
    script = tmp_path / "dashboard_integration.js"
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
        pytest.fail(f"Node vm 看板联动回归失败：\n{details}")
