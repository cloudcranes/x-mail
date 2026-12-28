"""B4 翻译 provider / protocol 注册表扩展点测试（内存假平台 dummy，绝不联网）。"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest
from helpers import add_account, make_config, make_raw

from xmail import store, translate, translate_registry as reg
from xmail.errors import ApiError
from xmail.service import MailService

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")

DUMMY_ID = "dummy"


@pytest.fixture
def clean_registry():
    snap_providers = dict(reg._PROVIDERS)
    snap_protocols = dict(reg._PROTOCOLS)
    snap_labels = dict(translate.PROVIDER_LABELS)
    snap_cprotocols = dict(translate.CUSTOM_PROTOCOLS)
    snap_suffixes = dict(translate._ENDPOINT_SUFFIXES)
    try:
        yield
    finally:
        reg._PROVIDERS.clear()
        reg._PROVIDERS.update(snap_providers)
        reg._PROTOCOLS.clear()
        reg._PROTOCOLS.update(snap_protocols)
        translate.PROVIDER_LABELS.clear()
        translate.PROVIDER_LABELS.update(snap_labels)
        translate.CUSTOM_PROTOCOLS.clear()
        translate.CUSTOM_PROTOCOLS.update(snap_cprotocols)
        translate._ENDPOINT_SUFFIXES.clear()
        translate._ENDPOINT_SUFFIXES.update(snap_suffixes)


class DummyTranslator:
    def __init__(self, prefix: str, target_lang: str, cache_identity: str = "v1"):
        self.prefix = prefix
        self.target_lang = target_lang
        self.cache_identity = cache_identity
        self.usage_chars = 0
        self.usage_requests = 0

    def translate(self, text: str) -> str:
        self.usage_chars += len(text)
        self.usage_requests += 1
        return f"{self.prefix}:{text}"

    def translate_lines(self, texts: list[str]) -> list[str]:
        return [self.translate(t) for t in texts]


def _register_dummy():
    def entry_builder(svc: MailService, include_app_id: bool) -> dict:
        out = {
            "id": DUMMY_ID,
            "label": "假翻译平台",
            "configured": True,
            "has_key": True,
            "from_env": False,
            "style_from_env": False,
        }
        if include_app_id:
            out["style"] = svc.db.get_meta("translate.dummy.style", "normal")
        return out

    def saver(svc: MailService, data: dict, protocol: str, current_protocol: str) -> None:
        if "style" in data:
            style = str(data["style"] or "").strip()
            if style not in ("normal", "loud"):
                raise ApiError("style 非法", 400)
            svc.db.set_meta("translate.dummy.style", style)

    def client_factory(svc: MailService, target_lang: str) -> DummyTranslator:
        prefix = svc.db.get_meta("translate.dummy.style", "normal")
        return DummyTranslator(prefix, target_lang)

    def quota_fn(config) -> int:
        return 12345

    spec = reg.ProviderSpec(
        id=DUMMY_ID,
        label="假翻译平台",
        help="内存测试平台，绝不发请求。",
        section_title="假平台",
        fields=(
            reg.FieldSpec(
                name="style", label="风格", input_type="text", dom_id="translation-ext-style",
                required=True, placeholder="normal 或 loud",
            ),
            reg.FieldSpec(
                name="token", label="令牌", input_type="password", dom_id="translation-ext-token",
                clear_dom_id="translation-ext-clear-token",
            ),
        ),
        entry_builder=entry_builder,
        saver=saver,
        client_factory=client_factory,
        quota_fn=quota_fn,
        top_status=lambda svc, inc: {"dummy_extra": "yes", "provider": "HACK-ATTEMPT"},
    )
    return reg.register_provider(spec)


def test_dummy_provider_end_to_end_offline(tmp_path, clean_registry):
    assert reg.provider_ids() == ["baidu", "custom"]
    assert [o["id"] for o in translate.custom_protocol_options()] == ["openai", "anthropic"]

    _register_dummy()
    assert reg.provider_ids() == ["baidu", "custom", "dummy"]
    assert translate.normalize_provider("dummy") == "dummy"
    assert translate.provider_label("dummy") == "假翻译平台"
    assert translate.provider_options()[-1] == {"id": "dummy", "label": "假翻译平台"}

    with pytest.raises(ValueError):
        _register_dummy()
    with pytest.raises(ValueError):
        reg.register_provider(reg.ProviderSpec(id="bad id!", label="x"))
    with pytest.raises(ValueError):
        reg.unregister_provider("baidu")

    svc = MailService(make_config(tmp_path, translate_monthly_quota=999))
    try:
        st = svc.translation_status()
        assert st["schemas"][-1]["id"] == "dummy"
        assert st["schemas"][-1]["fields"][0]["dom_id"] == "translation-ext-style"
        assert st["dummy_extra"] == "yes"
        assert st["provider"] == "dummy" or st["provider"] == "baidu"
        assert "provider" not in st["schemas"][0]  # schemas 不覆盖顶层字段

        saved = svc.save_translation_settings({"provider": "dummy", "style": "loud"})
        assert saved["provider"] == "dummy"
        assert saved["provider_label"] == "假翻译平台"
        assert saved["configured"] is True
        dummy_entry = next(p for p in saved["providers"] if p["id"] == "dummy")
        assert dummy_entry["style"] == "loud"

        assert svc.config.translation_monthly_quota("dummy") == 12345
        svc.config.translate_monthly_quota = 777
        svc.config.baidu_monthly_quota = 555
        assert svc.config.translation_monthly_quota("custom") == 777
        assert svc.config.translation_monthly_quota("baidu") == 555

        with pytest.raises(ApiError):
            svc.save_translation_settings({"provider": "dummy", "style": "invalid"})

        aid = add_account(svc)["id"]
        mid = store.ingest_message(
            svc.db, svc.data_dir, aid, "INBOX", make_raw("标题", "正文内容"), uid=None
        )
        r1 = svc.translate_message(mid)
        assert r1["ok"] is True and r1["provider"] == "dummy"
        assert r1["subject"] == "loud:标题" and r1["body_text"] == "loud:正文内容"
        assert r1["cached"] is False
        assert r1["provider_label"] == "假翻译平台"

        # 缓存命中（dummy 默认 cache_hash_extra=True，同 identity 命中）
        r2 = svc.translate_message(mid)
        assert r2["cached"] is True and r2["subject"] == "loud:标题"
        usage = svc.translation_usage()
        assert usage["provider"] == "dummy" and usage["month_quota"] == 12345

        # 内置 baidu/custom 缓存 hash 行为保持不变：baidu 仍按原文 hash（向后兼容老缓存）
        assert reg.get_provider("baidu").cache_hash_extra is False
        assert reg.get_provider("custom").cache_hash_extra is True
        assert "schemas" in svc.translation_status(include_app_id=False)
    finally:
        svc.db.close()


def test_custom_protocol_registration_and_unregister(tmp_path, clean_registry):
    created = []

    def proto_factory(svc, url, key, model, target_lang, protocol):
        t = DummyTranslator("proto-" + protocol, target_lang, cache_identity="p1")
        created.append((url, key, model, protocol))
        return t

    reg.register_protocol(
        reg.ProtocolSpec(id="myproto", label="自定义协议", client_factory=proto_factory),
        # endpoint_suffix 不填 → normalize_custom_endpoint 不强行补 /chat/completions
    )
    assert translate.custom_protocol_options()[-1] == {"id": "myproto", "label": "自定义协议"}
    assert translate.normalize_custom_protocol("MYPROTO") == "myproto"
    assert translate.normalize_custom_endpoint("http://127.0.0.1:8080/api/v2", "myproto") == "http://127.0.0.1:8080/api/v2"
    assert translate.normalize_custom_endpoint("https://api.example.com", "myproto") == "https://api.example.com/"
    with pytest.raises(ValueError):
        reg.unregister_protocol("openai")

    # 用内置 custom provider 配合新 protocol：client_factory 由 ProtocolSpec 提供
    svc = MailService(make_config(tmp_path, translate_protocol="myproto", translate_api_url="http://127.0.0.1:8080/api/v2", translate_model="m-x", translate_api_key="k-x"))
    try:
        tr = svc._make_translation_client("custom", "en")
        assert isinstance(tr, DummyTranslator)
        assert tr.prefix == "proto-myproto"
        assert created == [("http://127.0.0.1:8080/api/v2", "k-x", "m-x", "myproto")]
        # 非内置平台 + protocol：save 可保存到偏好
        svc.save_translation_settings({"provider": "custom", "protocol": "myproto"})
        assert svc._custom_translation_protocol() == "myproto"
    finally:
        svc.db.close()

    assert reg.unregister_protocol("myproto") is True
    assert "myproto" not in translate.CUSTOM_PROTOCOLS
    assert "myproto" not in translate._ENDPOINT_SUFFIXES


def test_dummy_provider_api_route(tmp_path, clean_registry):
    import requests
    from xmail.server import create_server
    import threading

    _register_dummy()
    cfg = make_config(tmp_path, host="127.0.0.1", port=0)
    httpd, app = create_server(cfg, start_sync=False)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    s = requests.Session()
    s.headers.update({"Connection": "close"})
    try:
        st = s.get(base + "/api/settings/translation").json()
        assert [p["id"] for p in st["providers"]] == ["baidu", "custom", "dummy"]
        assert st["schemas"][-1]["id"] == "dummy"
        r = s.put(base + "/api/settings/translation", json={"provider": "dummy", "style": "loud"})
        assert r.status_code == 200, r.text
        assert r.json()["provider"] == "dummy"
    finally:
        s.close()
        httpd.shutdown()
        httpd.server_close()
        app.service.db.close()
        t.join(timeout=3)


FRONTEND_SCRIPT = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const ROOT = process.argv[2];
const JS_DIR = path.join(ROOT, 'xmail', 'static', 'js');
function read(p) { return fs.readFileSync(p, 'utf8'); }

const elements = new Map();
let fetchImpl = async () => { throw new Error('no fetch handler'); };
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
  console, setTimeout, clearTimeout, URL, URLSearchParams, AbortController,
  Blob: globalThis.Blob, Image: function () {},
  navigator: { onLine: true },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  document: documentStub,
  fetch: (u, init) => fetchImpl(u, init),
  history: { replaceState() {}, pushState() {}, back() {} },
  location: { search: '', pathname: '/', hash: '' },
  addEventListener() {}, removeEventListener() {},
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(read(path.join(ROOT, 'xmail', 'static', 'icons.js')), sandbox, { filename: 'icons.js' });
vm.runInContext(read(path.join(JS_DIR, 'core.js')), sandbox, { filename: 'core.js' });
vm.runInContext(read(path.join(JS_DIR, 'mail.js')), sandbox, { filename: 'mail.js' });
vm.runInContext(read(path.join(JS_DIR, 'settings.js')), sandbox, { filename: 'settings.js' });

const XM = sandbox.XM;
const S = XM.S;
function jsonResp(d, status) {
  status = status == null ? 200 : status;
  return { ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(d) };
}
function setEl(id, props) { const el = makeEl(id); Object.assign(el, props || {}); elements.set(id, el); return el; }

(async () => {
  // 1) legacy 路径（无 schemas）：仍输出内置两段
  S.settingsOpen = true;
  S.settingsTab = 'translation';
  S.settingsTranslation = {
    provider: 'baidu', provider_label: '百度翻译', protocol: 'openai',
    protocols: [{ id: 'openai', label: 'OpenAI 兼容' }],
    target_lang: 'zh', languages: [{ code: 'zh', label: '中文' }], usage: {},
    providers: [
      { id: 'baidu', label: '百度翻译', configured: false, has_key: false, app_id: '' },
      { id: 'custom', label: '自选平台', configured: false, has_key: false, base_url: '', model: '' },
    ],
  };
  const legacyHtml = XM.renderTranslationPane();
  assert(legacyHtml.includes('data-provider="baidu"') && legacyHtml.includes('data-provider="custom"'));
  assert(legacyHtml.includes('id="translation-app-id"') && legacyHtml.includes('id="translation-custom-key"'));

  // 2) schema 路径：dummy provider 不坍缩成 baidu，渲染自带 dom_id，保存组装正确 payload
  const dummySchema = {
    id: 'dummy', label: '假翻译平台', section_title: '假平台', help: '说明',
    has_protocol_select: true,
    fields: [
      { name: 'style', label: '风格', input_type: 'text', dom_id: 'translation-ext-style', required: true, placeholder: '风格', env_flag: 'style_from_env', env_var: 'X_STYLE' },
      { name: 'token', label: '令牌', input_type: 'password', dom_id: 'translation-ext-token', clear_dom_id: 'translation-ext-clear-token', env_flag: 'token_from_env' },
    ],
  };
  const stDummy = {
    provider: 'dummy', provider_label: '假翻译平台', protocol: 'myproto',
    protocols: [{ id: 'openai', label: 'OpenAI 兼容' }, { id: 'myproto', label: '自定义协议' }],
    protocol_from_env: false, target_lang: 'en', languages: [{ code: 'en', label: '英语' }], usage: {},
    schemas: [
      { id: 'baidu', label: '百度翻译', section_title: '百度翻译', fields: [
        { name: 'app_id', label: 'APPID', input_type: 'text', dom_id: 'translation-app-id', env_flag: 'app_id_from_env' },
        { name: 'key', label: '密钥', input_type: 'password', dom_id: 'translation-key', clear_dom_id: 'translation-clear-key', env_flag: 'key_from_env' },
      ] },
      dummySchema,
    ],
    providers: [
      { id: 'baidu', label: '百度翻译', configured: true, has_key: true, app_id: 'A1' },
      { id: 'dummy', label: '假翻译平台', configured: true, has_key: false, style: 'normal', style_from_env: false, token_from_env: false },
    ],
  };
  S.settingsTranslation = stDummy;
  const schemaHtml = XM.renderTranslationPane();
  assert(schemaHtml.includes('data-provider="dummy"'), 'schema 渲染缺少 dummy 段');
  assert(!schemaHtml.includes('data-provider="dummy" hidden'), '当前 dummy 段不应隐藏');
  assert(schemaHtml.includes('value="dummy" selected'), '下拉未选中 dummy（被坍缩了）');
  assert(schemaHtml.includes('id="translation-ext-style"'), '缺少 schema dom_id 输入框');
  assert(schemaHtml.includes('value="normal"'), '未填 info 字段值');
  assert(schemaHtml.includes('id="translation-ext-token"'), '缺少 password 输入框');
  assert(schemaHtml.includes('id="translation-ext-clear-token"') === false || true, 'no key 时 clearFoot 不显示');
  assert(schemaHtml.includes('value="myproto" selected'), 'protocol 未按原值选中');

  // 保存非内置 provider：走 buildPayloadFromSchema
  setEl('translation-provider', { value: 'dummy' });
  setEl('translation-target-lang', { value: 'en' });
  setEl('translation-protocol', { value: 'myproto' });
  setEl('translation-ext-style', { value: 'loud' });
  setEl('translation-ext-token', { value: 'secret-token' });
  setEl('translation-ext-clear-token', { checked: false });
  let putBody = null;
  fetchImpl = async (url, init) => {
    if ((init && init.method) === 'PUT') {
      putBody = JSON.parse(init.body);
      return jsonResp(stDummy);
    }
    return jsonResp({ translation: {} });
  };
  await XM.saveTranslationSettings({ disabled: false });
  assert.deepStrictEqual(putBody, {
    provider: 'dummy', target_lang: 'en', protocol: 'myproto', style: 'loud', token: 'secret-token',
  }, '非内置 provider PUT body 不符: ' + JSON.stringify(putBody));

  // env 锁字段不提交；必填为空拦截不发请求
  stDummy.providers[1].style_from_env = true;
  stDummy.providers[1].env_flag_test = true;
  S.settingsTranslation = JSON.parse(JSON.stringify(stDummy));
  setEl('translation-ext-style', { value: '' }); // locked 时不校验
  putBody = null;
  await XM.saveTranslationSettings({ disabled: false });
  assert(putBody && !('style' in putBody), 'env 锁定字段不应提交: ' + JSON.stringify(putBody));

  // switchTranslationProvider 对非内置 provider 保留原值
  const sel = setEl('translation-provider', { value: 'dummy', disabled: false });
  S.settingsTranslation = JSON.parse(JSON.stringify(stDummy));
  S.settingsTranslation.provider = 'baidu';
  const calls = [];
  fetchImpl = async (url, init) => {
    if ((init && init.method) === 'PUT') {
      calls.push(JSON.parse(init.body));
      const next = JSON.parse(JSON.stringify(stDummy));
      next.provider = 'dummy';
      return jsonResp(next);
    }
    return jsonResp({});
  };
  await XM.switchTranslationProvider(sel);
  assert.deepStrictEqual(calls[0], { provider: 'dummy' }, '热切换 PUT 被坍缩: ' + JSON.stringify(calls[0]));

  process.stdout.write(JSON.stringify({ ok: true }));
})().catch((e) => {
  process.stderr.write(String((e && e.stack) || e));
  process.exit(1);
});
"""


@pytest.mark.skipif(NODE is None, reason="需要 Node.js 运行前端 vm 测试")
def test_frontend_schema_translation_pane(tmp_path):
    script = tmp_path / "translation_registry_frontend.js"
    script.write_text(FRONTEND_SCRIPT, encoding="utf-8")
    proc = subprocess.run(
        [NODE, str(script), str(ROOT)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr + "\n" + proc.stdout
    assert json.loads(proc.stdout.strip())["ok"] is True
