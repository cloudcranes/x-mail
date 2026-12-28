"""toast 堆叠上限回归：超过 4 个 toast 时不得卡死浏览器主线程。"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');

function makeEl(tag) {
  const el = {
    tagName: (tag || 'div').toUpperCase(),
    children: [],
    childNodes: [],
    style: {},
    dataset: {},
    attributes: {},
    className: '',
    innerHTML: '',
    textContent: '',
    hidden: false,
    _listeners: {},
    get firstElementChild() { return this.children[0] || null; },
    get innerText() { return this.textContent || ''; },
    set innerHTML(v) { this._html = v; if (v === '') this.children = []; },
    get innerHTML() { return this._html || ''; },
    appendChild(c) { this.children.push(c); c.parentNode = this; return c; },
    remove() {
      if (this.parentNode) {
        const p = this.parentNode;
        p.children = p.children.filter((x) => x !== this);
        this.parentNode = null;
      }
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k]; },
    addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
    querySelector() { return makeEl('span'); },
    querySelectorAll() { return []; },
  };
  return el;
}

const root = makeEl('div');
root.id = 'toast-root';
const documentStub = {
  getElementById(id) { return id === 'toast-root' ? root : null; },
  createElement(tag) { return makeEl(tag); },
  createTextNode(txt) { const e = makeEl('span'); e.textContent = txt; return e; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  documentElement: makeEl('html'),
  body: makeEl('body'),
  hidden: true,
};

const sandbox = {
  console,
  setTimeout: (fn) => 1,
  clearTimeout: () => {},
  setInterval: () => 1,
  clearInterval: () => {},
  requestAnimationFrame: () => 1,
  cancelAnimationFrame: () => {},
  Promise,
  Date,
  Math,
  JSON,
  Object,
  Array,
  String,
  Number,
  Boolean,
  RegExp,
  Error,
  Map,
  Set,
  URL,
  AbortController,
  navigator: { language: 'zh-CN' },
  location: { href: 'http://127.0.0.1/', origin: 'http://127.0.0.1', pathname: '/', search: '', hash: '' },
  history: { pushState() {}, replaceState() {} },
  document: documentStub,
  window: null,
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.window.xmIcon = function () { return ''; };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.resolve('xmail/static/js/core.js'), 'utf8'), sandbox);

const t0 = Date.now();
for (let i = 0; i < 10; i++) sandbox.XM.toast('消息 ' + i, 'error', 60000);
const elapsed = Date.now() - t0;
console.log(JSON.stringify({ elapsed, children: root.children.length }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_toast_cap_does_not_freeze_main_thread():
    proc = subprocess.run(
        ["node", "-e", HARNESS],
        cwd=str(__import__("pathlib").Path(__file__).resolve().parents[1]),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["children"] <= 4
    assert out["elapsed"] < 5000
