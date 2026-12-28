"""看板前端回归（Node vm 加载真实 core.js / dashboard.js）。

覆盖：
- renderDashboard：KPI 卡、近 30 天 / 近 12 个月柱状图、分类分布、附件类型、账户分布、Top 发件人
- renderDashboardHeader：标题 / 副标题（加载中、成功、失败）
- loadDashboard：请求带 tz、成功渲染、失败错误态 + 重试、并发竞态（旧响应不覆盖新数据）
- 事件委托：KPI 跳转、分类 / 附件类型 / 账户 / Top 发件人点击、重试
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

function createEnv() {
  const elements = new Map();
  function makeEl(id) {
    return {
      id: id || '',
      innerHTML: '', textContent: '', title: '', value: '', checked: false, disabled: false, hidden: false,
      scrollTop: 0, style: {}, dataset: {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute() {}, removeAttribute() {}, toggleAttribute() {},
      addEventListener() {}, removeEventListener() {},
      querySelector() { return null; }, querySelectorAll() { return []; },
      contains() { return false; }, appendChild() {}, insertAdjacentHTML() {}, remove() {},
      closest() { return null; }, focus() {},
    };
  }
  ['dashboard-center', 'list-title', 'list-subtitle'].forEach((id) => elements.set(id, makeEl(id)));
  const documentStub = {
    hidden: false, title: '', activeElement: null,
    documentElement: { style: {} },
    body: { classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, appendChild() {} },
    getElementById(id) { return elements.get(id) || null; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    createElement() { return makeEl(''); },
    addEventListener() {}, removeEventListener() {}, contains() { return false; },
    execCommand() { return false; },
  };
  const localStorageStub = {
    _m: new Map(),
    getItem(k) { return this._m.has(k) ? this._m.get(k) : null; },
    setItem(k, v) { this._m.set(k, String(v)); },
    removeItem(k) { this._m.delete(k); },
  };
  const sandbox = {
    console, setTimeout, clearTimeout, URLSearchParams, AbortController,
    navigator: { onLine: true, clipboard: null },
    localStorage: localStorageStub,
    document: documentStub,
    fetch: async () => { throw new Error('no fetch handler'); },
    history: { replaceState() {}, pushState() {}, back() {} },
    location: { search: '', pathname: '/', hash: '' },
    addEventListener() {}, removeEventListener() {},
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read(ICONS), sandbox, { filename: 'icons.js' });
  vm.runInContext(read(path.join(JS_DIR, 'core.js')), sandbox, { filename: 'core.js' });
  vm.runInContext(read(path.join(JS_DIR, 'dashboard.js')), sandbox, { filename: 'dashboard.js' });
  return { XM: sandbox.XM, elements };
}

function sampleData(overrides) {
  const daily = [];
  for (let i = 0; i < 30; i++) {
    daily.push({ date: '2026-12-' + String(i + 1).padStart(2, '0'), count: i === 29 ? 9 : i });
  }
  const monthly = [];
  for (let i = 0; i < 12; i++) {
    monthly.push({ month: '2026-' + String(i + 1).padStart(2, '0'), count: (i + 1) * 3 });
  }
  const base = {
    generated_at: 1798459200,
    tz: 480,
    totals: {
      messages: 1000, mail: 950, inbox: 800, unread: 12, starred: 3,
      attachments: 7, attachment_size: 2048, accounts: 2, size: 5 * 1024 * 1024,
      today: 9, week: 40, month: 36,
    },
    categories: [
      { key: 'important', label: '重要', count: 100 },
      { key: 'code', label: '验证码', count: 50 },
      { key: 'bill', label: '账单', count: 30 },
      { key: 'notice', label: '通知', count: 200 },
      { key: 'promo', label: '推广', count: 400 },
      { key: 'social', label: '社交', count: 20 },
    ],
    daily,
    monthly,
    accounts: [
      { id: 1, email: 'a@example.com', display_name: '甲', color: '#123456', enabled: 1,
        inbox_total: 500, inbox_unread: 4, messages: 600, size: 1024, syncing: false, last_error: '' },
      { id: 2, email: 'b@example.com', display_name: '乙', color: '#654321', enabled: 0,
        inbox_total: 300, inbox_unread: 0, messages: 400, size: 2048, syncing: true, last_error: '超时' },
    ],
    attachment_kinds: [
      { kind: 'image', count: 4, size: 1024 },
      { kind: 'document', count: 2, size: 512 },
      { kind: 'archive', count: 1, size: 512 },
      { kind: 'media', count: 0, size: 0 },
      { kind: 'other', count: 0, size: 0 },
    ],
    top_senders: [
      { email: 'x@example.com', name: 'X 公司', count: 50 },
      { email: 'y@example.com', name: '', count: 20 },
    ],
  };
  if (overrides) Object.assign(base, overrides);
  return base;
}

function targetFor(sel, dataset) {
  const node = { dataset: dataset || {} };
  return { closest(s) { return s === sel ? node : null; } };
}

const results = [];
async function test(name, fn) {
  try { await fn(); results.push({ name, ok: true }); }
  catch (e) { results.push({ name, ok: false, error: String((e && e.stack) || e) }); }
}

(async () => {
  const env = createEnv();
  const XM = env.XM;
  const S = XM.S;
  const root = env.elements.get('dashboard-center');
  const titleEl = env.elements.get('list-title');
  const subEl = env.elements.get('list-subtitle');

  function resetDash() {
    S.dashboard.data = null;
    S.dashboard.loading = false;
    S.dashboard.loaded = false;
    S.dashboard.error = '';
    S.dashboard.seq = 0;
    S.dashboard.abort = null;
    root.innerHTML = '';
    S.view = 'dashboard';
    S.attachCenter.kind = 'image';
    S.attachCenter.q = 'abc';
    S.attachCenter.year = 2026;
    S.attachCenter.month = 3;
  }

  await test('renderDashboard：六大区块与 KPI', async () => {
    resetDash();
    S.dashboard.data = sampleData();
    XM.renderDashboard();
    const html = root.innerHTML;
    assert.strictEqual((html.match(/class="dash-kpi(?=[ "])/g) || []).length, 6, 'KPI 卡数量');
    assert.ok(html.includes('data-dash-go="inbox"'));
    assert.ok(html.includes('data-dash-go="unread"'));
    assert.ok(html.includes('data-dash-go="starred"'));
    assert.ok(html.includes('data-dash-go="files"'));
    assert.ok(html.includes('data-dash-go="accounts"'));
    assert.ok(html.includes('1,000'), '千分位');
    assert.ok(html.includes('5.0 MB'), '本地占用');
    assert.strictEqual((html.match(/class="dash-bar-col"/g) || []).length, 42, '30 天 + 12 月柱');
    assert.strictEqual((html.match(/data-dash-cat="/g) || []).length, 6);
    assert.strictEqual((html.match(/data-dash-kind="/g) || []).length, 5);
    assert.strictEqual((html.match(/data-dash-acct="/g) || []).length, 2);
    assert.strictEqual((html.match(/data-dash-sender="/g) || []).length, 2);
    assert.ok(html.includes('dash-cat-bill'), '分类色类名');
    assert.ok(html.includes('data-dash-kind="media" disabled'), '0 计数禁用');
    assert.ok(html.includes('dash-acct-warn'), 'last_error 警示');
    assert.ok(html.includes('dash-acct-sync'), 'syncing 标记');
    assert.ok(html.includes('已停用'), '停用账户标记');
    assert.ok(html.includes('dash-bars-month'));
    assert.ok(html.includes('近 30 天邮件量'));
    assert.ok(html.includes('近 12 个月'));
    assert.ok(html.includes('Top 发件人'));
    assert.ok(html.includes('账户分布'));
    assert.ok(html.includes('分类分布'));
    assert.ok(html.includes('附件类型'));
  });

  await test('renderDashboard：空库提示与转义', async () => {
    resetDash();
    const data = sampleData();
    data.totals = Object.assign({}, data.totals, { messages: 0, inbox: 0, size: 0 });
    data.accounts = [{ id: 9, email: '<img src=x>', display_name: '<b>坏</b>', color: '#000', enabled: 1,
      inbox_total: 0, inbox_unread: 0, messages: 0, size: 0 }];
    data.top_senders = [];
    S.dashboard.data = data;
    XM.renderDashboard();
    const html = root.innerHTML;
    assert.ok(html.includes('dash-empty'));
    assert.ok(!html.includes('<img src=x>'), '邮箱必须转义');
    assert.ok(html.includes('&lt;img src=x&gt;'));
    assert.ok(html.includes('dash-empty-inline'), '无发件人提示');
  });

  await test('renderDashboard：加载骨架 / 错误态 / 空态', async () => {
    resetDash();
    S.dashboard.loading = true;
    XM.renderDashboard();
    assert.ok(root.innerHTML.includes('dash-skel-kpi'));
    resetDash();
    S.dashboard.error = '网络错误';
    XM.renderDashboard();
    assert.ok(root.innerHTML.includes('data-dash-retry'));
    assert.ok(root.innerHTML.includes('网络错误'));
    resetDash();
    XM.renderDashboard();
    assert.strictEqual(root.innerHTML, '');
  });

  await test('renderDashboardHeader：标题与副标题', async () => {
    resetDash();
    XM.renderDashboardHeader();
    assert.strictEqual(titleEl.textContent, '看板');
    assert.strictEqual(subEl.textContent, '');

    S.dashboard.loading = true;
    XM.renderDashboardHeader();
    assert.strictEqual(subEl.textContent, '正在加载看板…');

    S.dashboard.loading = false;
    S.dashboard.error = '失败';
    XM.renderDashboardHeader();
    assert.strictEqual(subEl.textContent, '加载失败');

    S.dashboard.error = '';
    S.dashboard.data = sampleData();
    XM.renderDashboardHeader();
    assert.ok(subEl.textContent.includes('1,000 封邮件'));
    assert.ok(subEl.textContent.includes('2 个账户'));
    assert.ok(subEl.textContent.includes('占用 5.0 MB'));
  });

  await test('loadDashboard：请求带 tz 并渲染', async () => {
    resetDash();
    const calls = [];
    XM.api = async (p) => { calls.push(p); return sampleData(); };
    const ok = await XM.loadDashboard({});
    assert.strictEqual(ok, true);
    assert.strictEqual(calls.length, 1);
    assert.ok(calls[0].startsWith('/api/dashboard?tz='), calls[0]);
    const tz = Number(decodeURIComponent(calls[0].split('tz=')[1]));
    const expectedTz = -new Date().getTimezoneOffset();
    // 严格相等区分 +0/-0：UTC 下 expectedTz 为 -0，而 URL 里是 "0"，按数值比较
    assert.ok(tz === expectedTz, `tz=${tz} expected=${expectedTz}`);
    assert.strictEqual(S.dashboard.loaded, true);
    assert.strictEqual(S.dashboard.loading, false);
    assert.strictEqual(S.dashboard.error, '');
    assert.ok(root.innerHTML.includes('data-dash-go="inbox"'));
    assert.strictEqual(titleEl.textContent, '看板');
  });

  await test('loadDashboard：非看板视图直接返回', async () => {
    resetDash();
    S.view = 'inbox';
    let called = false;
    XM.api = async () => { called = true; return sampleData(); };
    const ok = await XM.loadDashboard({});
    assert.strictEqual(ok, false);
    assert.strictEqual(called, false);
  });

  await test('loadDashboard：失败显示错误与重试', async () => {
    resetDash();
    XM.api = async () => { throw new Error('boom'); };
    const ok = await XM.loadDashboard({});
    assert.strictEqual(ok, false);
    assert.strictEqual(S.dashboard.error, 'boom');
    assert.ok(root.innerHTML.includes('data-dash-retry'));
    assert.strictEqual(subEl.textContent, '加载失败');
  });

  await test('loadDashboard：并发竞态，旧响应不覆盖新数据', async () => {
    resetDash();
    const pending = [];
    XM.api = () => new Promise((resolve) => pending.push(resolve));
    const p1 = XM.loadDashboard({});
    const p2 = XM.loadDashboard({});
    const newer = sampleData();
    newer.totals = Object.assign({}, newer.totals, { messages: 222 });
    const older = sampleData();
    older.totals = Object.assign({}, older.totals, { messages: 111 });
    pending[1](newer);
    await p2;
    pending[0](older);
    await p1;
    assert.strictEqual(S.dashboard.data.totals.messages, 222);
    assert.ok(root.innerHTML.includes('222'));
  });

  await test('事件委托：KPI / 分类 / 附件类型 / 账户 / 发件人 / 重试', async () => {
    resetDash();
    const views = [];
    let settingsTab = null;
    let retried = 0;
    XM.openView = (key, opts) => { views.push([key, opts === undefined ? null : opts]); return true; };
    XM.openSettings = (tab) => { settingsTab = tab; };
    XM.api = async () => { retried++; return sampleData(); };

    XM.handleDashboardClick({ target: targetFor('[data-dash-go]', { dashGo: 'inbox' }) });
    assert.deepStrictEqual(views.pop(), ['inbox', null]);

    XM.handleDashboardClick({ target: targetFor('[data-dash-go]', { dashGo: 'accounts' }) });
    assert.strictEqual(settingsTab, 'accounts');

    S.attachCenter.kind = 'image';
    S.attachCenter.q = 'zzz';
    S.attachCenter.year = 2026;
    S.attachCenter.month = 5;
    XM.handleDashboardClick({ target: targetFor('[data-dash-go]', { dashGo: 'files' }) });
    assert.deepStrictEqual(views.pop(), ['files', null]);
    assert.strictEqual(S.attachCenter.kind, '');
    assert.strictEqual(S.attachCenter.q, '');
    assert.strictEqual(S.attachCenter.year, 0);
    assert.strictEqual(S.attachCenter.month, 0);

    XM.handleDashboardClick({ target: targetFor('[data-dash-cat]', { dashCat: 'bill' }) });
    assert.strictEqual(JSON.stringify(views.pop()), JSON.stringify(['inbox', { category: 'bill' }]));

    S.attachCenter.kind = '';
    XM.handleDashboardClick({ target: targetFor('[data-dash-kind]', { dashKind: 'archive' }) });
    assert.deepStrictEqual(views.pop(), ['files', null]);
    assert.strictEqual(S.attachCenter.kind, 'archive');

    XM.handleDashboardClick({ target: targetFor('[data-dash-acct]', { dashAcct: '3' }) });
    assert.strictEqual(JSON.stringify(views.pop()), JSON.stringify(['inbox', { accountId: 3 }]));

    XM.handleDashboardClick({ target: targetFor('[data-dash-sender]', { dashSender: 'x@example.com' }) });
    assert.strictEqual(JSON.stringify(views.pop()), JSON.stringify(['inbox', { filters: [{ field: 'from', op: 'equals', value: 'x@example.com' }], filterMatch: 'all' }]));

    XM.handleDashboardClick({ target: targetFor('[data-dash-retry]', {}) });
    await new Promise((r) => setTimeout(r, 0));
    assert.strictEqual(retried, 1);
  });

  await test('bindDashboard：只绑定一次', async () => {
    const env2 = createEnv();
    const r2 = env2.elements.get('dashboard-center');
    let n = 0;
    const orig = r2.addEventListener;
    r2.addEventListener = function (t, fn) { n++; orig.call(this, t, fn); };
    env2.XM.bindDashboard();
    env2.XM.bindDashboard();
    assert.strictEqual(n, 1);
    assert.strictEqual(r2.dataset.dashBound, '1');
  });

  const failed = results.filter((r) => !r.ok);
  console.log(JSON.stringify(results, null, 2));
  process.exit(failed.length ? 1 : 0);
})().catch((e) => {
  console.error(e && e.stack || e);
  process.exit(2);
});
"""


def test_dashboard_frontend(tmp_path: Path):
    script = tmp_path / "dashboard_frontend.js"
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
        pytest.fail(f"Node vm 看板前端回归失败：\n{details}")
