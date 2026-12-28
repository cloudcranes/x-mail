"""附件中心目录树前端纯函数回归（Node vm 加载真实 core.js / attachments.js）。

覆盖：
- 节点 key 编解码：all / y:年 / y:年:m:月 / y:年:m:月:a:账户 / y:年:a:账户 / a:账户
- 非法 key 返回 null（缺年有月、月份越界、账户 0、标签重复/未知、奇数段）
- 年 / 月日期范围（本地时区整点，date_to 为下界 - 1 秒）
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
      innerHTML: '', textContent: '', value: '', checked: false, disabled: false, hidden: false,
      style: {}, dataset: {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute() {}, removeAttribute() {}, toggleAttribute() {},
      addEventListener() {}, removeEventListener() {},
      querySelector() { return null; }, querySelectorAll() { return []; },
      contains() { return false; }, appendChild() {}, insertAdjacentHTML() {}, remove() {},
      closest() { return null; }, focus() {},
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
  vm.runInContext(read(path.join(JS_DIR, 'attachments.js')), sandbox, { filename: 'attachments.js' });
  return sandbox.XM;
}

const results = [];
async function test(name, fn) {
  try { await fn(); results.push({ name, ok: true }); }
  catch (e) { results.push({ name, ok: false, error: String((e && e.stack) || e) }); }
}

(async () => {
  const XM = createEnv();
  const key = XM.attachmentNodeKey;
  const parse = XM.parseAttachmentNodeKey;
  const range = XM.attachmentNodeDateRange;

  await test('node key 编解码往返', async () => {
    const cases = [
      [{ year: 0, month: 0, accountId: null }, 'all'],
      [{ year: 2026, month: 0, accountId: null }, 'y:2026'],
      [{ year: 2026, month: 12, accountId: null }, 'y:2026:m:12'],
      [{ year: 2026, month: 12, accountId: 3 }, 'y:2026:m:12:a:3'],
      [{ year: 2026, month: 0, accountId: 3 }, 'y:2026:a:3'],
      [{ year: 0, month: 0, accountId: 3 }, 'a:3'],
    ];
    for (const [parts, expected] of cases) {
      assert.strictEqual(key(parts), expected, JSON.stringify(parts));
      const back = parse(expected);
      assert.ok(back, expected);
      assert.strictEqual(back.year, parts.year, expected);
      assert.strictEqual(back.month, parts.month, expected);
      assert.strictEqual(back.accountId, parts.accountId, expected);
    }
  });

  await test('无年份时丢弃月份（节点模型约束）', async () => {
    assert.strictEqual(key({ year: 0, month: 12, accountId: null }), 'all');
    assert.strictEqual(key({ year: 0, month: 12, accountId: 5 }), 'a:5');
  });

  await test('parseNodeKey：空 / all 归零', async () => {
    for (const raw of ['', '  ', 'all', null, undefined]) {
      const p = parse(raw);
      assert.ok(p, String(raw));
      assert.strictEqual(p.year, 0);
      assert.strictEqual(p.month, 0);
      assert.strictEqual(p.accountId, null);
    }
  });

  await test('parseNodeKey：非法 key 返回 null', async () => {
    for (const bad of ['m:12', 'y:2026:m:13', 'y:2026:m:0', 'y:2026:a:0', 'y:1969',
      'y:2026:x:1', 'y:2026:m:12:a:3:z:1', 'y:2026:y:2027', 'y:2026:m:1:m:2', 'y:abc']) {
      assert.strictEqual(parse(bad), null, bad);
    }
  });

  await test('nodeDateRange：年 / 月边界（本地时区整点）', async () => {
    const startOf = (y, m) => Math.floor(new Date(y, m, 1, 0, 0, 0, 0).getTime() / 1000);
    const rng = (p) => { const r = range(p); return r ? [Number(r[0]), Number(r[1])] : null; };
    assert.strictEqual(rng({ year: 0, month: 0, accountId: null }), null);
    assert.strictEqual(rng({ year: 0, month: 0, accountId: 3 }), null);

    const year = rng({ year: 2026, month: 0, accountId: null });
    assert.deepStrictEqual(year, [startOf(2026, 0), startOf(2027, 0) - 1]);

    const dec = rng({ year: 2026, month: 12, accountId: 3 });
    assert.deepStrictEqual(dec, [startOf(2026, 11), startOf(2027, 0) - 1]);

    const jan = rng({ year: 2026, month: 1, accountId: null });
    assert.deepStrictEqual(jan, [startOf(2026, 0), startOf(2026, 1) - 1]);

    const jun = rng({ year: 2025, month: 6, accountId: null });
    assert.deepStrictEqual(jun, [startOf(2025, 5), startOf(2025, 6) - 1]);
    assert.ok(jun[0] < jun[1]);
    // 月范围必须窄于全年，且与树的按月分组口径一致
    assert.ok(dec[0] > year[0] && dec[1] === year[1]);
  });

  const failed = results.filter((r) => !r.ok);
  console.log(JSON.stringify(results, null, 2));
  process.exit(failed.length ? 1 : 0);
})().catch((e) => {
  console.error(e && e.stack || e);
  process.exit(2);
});
"""


def test_attachment_tree_frontend(tmp_path: Path):
    script = tmp_path / "attachment_tree_frontend.js"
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
        pytest.fail(f"Node vm 附件目录树回归失败：\n{details}")
