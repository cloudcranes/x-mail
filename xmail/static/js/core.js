/* X-Mail · 核心：状态、工具、鉴权、概览轮询、弹窗基础 */
(function () {
  'use strict';

  const XM = (window.XM = window.XM || {});
  const I = window.xmIcon;
  const AUTH_PW = 'password';
  const PW_TYPE = 'password';

  const CATS = [
    { key: 'important', label: '重要' },
    { key: 'code', label: '验证码' },
    { key: 'bill', label: '账单' },
    { key: 'notice', label: '通知' },
    { key: 'promo', label: '推广' },
    { key: 'social', label: '社交' },
  ];

  /* ---------- 多播事件总线与 9 个单槽钩子兼容桥 ---------- */
  function createEventBus() {
    const listeners = Object.create(null);
    return {
      on(name, fn) {
        if (typeof fn !== 'function') return function () {};
        const key = String(name || '');
        if (!listeners[key]) listeners[key] = [];
        if (listeners[key].indexOf(fn) < 0) listeners[key].push(fn);
        const self = this;
        return function () { self.off(key, fn); };
      },
      off(name, fn) {
        const key = String(name || '');
        const arr = listeners[key];
        if (!arr) return;
        const idx = arr.indexOf(fn);
        if (idx >= 0) arr.splice(idx, 1);
      },
      listeners(name) {
        return (listeners[String(name || '')] || []).slice();
      },
      emit(name, payload) {
        const key = String(name || '');
        const arr = (listeners[key] || []).slice();
        const results = [];
        for (let i = 0; i < arr.length; i++) {
          try {
            results.push(arr[i](payload));
          } catch (e) {
            try { console.error('[XM.events] listener error on ' + key, e); } catch (_) { /* ignore */ }
            results.push(undefined);
          }
        }
        return results;
      },
      emitAsync(name, payload) {
        const key = String(name || '');
        const arr = (listeners[key] || []).slice();
        const tasks = arr.map((fn) => {
          try {
            return Promise.resolve(fn(payload)).catch((e) => {
              try { console.error('[XM.events] async listener error on ' + key, e); } catch (_) { /* ignore */ }
              return undefined;
            });
          } catch (e) {
            try { console.error('[XM.events] async listener error on ' + key, e); } catch (_) { /* ignore */ }
            return Promise.resolve(undefined);
          }
        });
        return Promise.all(tasks);
      },
    };
  }
  XM.createEventBus = createEventBus;
  XM.events = XM.events || createEventBus();

  // 默认属性槽 → 总线桥：保留 core.js 内既有 XM.onXxx 属性槽调用（测试可直接赋值覆盖槽），
  // 默认实现派发到总线事件，允许多个模块同时订阅互不覆盖。
  const DEFAULT_HOOK_SLOTS = {
    onOverviewUpdated: function (info) { return XM.events.emitAsync('overview:updated', info); },
    onTranslationEvent: function (msg) { return XM.events.emit('translation:event', msg); },
    onAppReady: function () { return XM.events.emitAsync('app:ready'); },
    flushListRefresh: function () { return XM.events.emitAsync('list:flush'); },
    onThemeChanged: function (eff, id, prevEff) { return XM.events.emit('theme:changed', { eff: eff, id: id, prevEff: prevEff }); },
    onSettingsThemeChanged: function (nextEff) { return XM.events.emit('settings:theme-changed', nextEff); },
    onBlocksEvent: function (msg) { return XM.events.emit('blocks:event', msg); },
    onPreferencesEvent: function (msg) { return XM.events.emit('preferences:event', msg); },
    onSearchEvent: function (msg) { return XM.events.emit('search:event', msg); },
  };
  Object.keys(DEFAULT_HOOK_SLOTS).forEach((k) => {
    if (typeof XM[k] !== 'function') XM[k] = DEFAULT_HOOK_SLOTS[k];
  });

  const CAT_MAP = {};
  CATS.forEach((c) => { CAT_MAP[c.key] = c; });

  const ATTACHMENT_KINDS = [
    { key: 'image', label: '图片' },
    { key: 'document', label: '文档' },
    { key: 'archive', label: '压缩包' },
    { key: 'media', label: '音视频' },
    { key: 'other', label: '其他' },
  ];
  const ATTACHMENT_KIND_KEYS = new Set(ATTACHMENT_KINDS.map((k) => k.key));

  const VIEWS = {
    dashboard: { label: '看板', icon: 'chart' },
    inbox: { label: '统一收件箱', icon: 'inbox' },
    unread: { label: '未读', icon: 'mail' },
    starred: { label: '星标', icon: 'star' },
    attachments: { label: '有附件', icon: 'paperclip' },
    files: { label: '附件中心', icon: 'file' },
    sent: { label: '已发送', icon: 'send' },
    archive: { label: '归档', icon: 'archive' },
    junk: { label: '垃圾邮件', icon: 'alert-triangle' },
    trash: { label: '废纸篓', icon: 'trash' },
    snoozed: { label: '稍后提醒', icon: 'clock' },
    all: { label: '全部邮件', icon: 'layers' },
    folder: { label: '文件夹', icon: 'folder' },
  };

  const AVATAR_PALETTE = [
    ['#e1eee7', '#265a4b'], ['#f7e7dc', '#96502f'], ['#e7eef7', '#335e8b'],
    ['#f2e8f7', '#69458b'], ['#f6eed7', '#7d5d18'], ['#e4f0f0', '#2c6868'],
    ['#f7e4e9', '#934157'], ['#ecebe3', '#54574e'],
  ];

  const S = (XM.S = {
    auth: null,
    providers: [],
    overview: { accounts: [], counts: {}, categories: {}, sync: { syncing: [], pending: [], errors: {}, seq: 0, last_done_at: 0 } },
    overviewSig: '',
    view: 'inbox',
    folder: '',
    category: '',
    accountId: null,
    q: '',
    labels: [],
    views: [],
    labelId: null,
    viewId: null,
    filters: [],
    filterMatch: 'all',
    filterSort: 'date',
    filterDraft: null,
    filterPanelOpen: false,
    filterError: '',
    asOfId: 0,
    nextCursor: '',
    threadsOverride: null,
    sessionImages: new Set(),
    translation: {
      messageId: null, showTranslated: false, loading: false, error: '',
      subject: '', bodyText: '', html: '', htmlImages: '', theme: '', targetLang: '', targetLabel: '',
      provider: '', providerLabel: '',
      translatedAt: 0, cached: false, truncated: false,
    },
    translationSeq: 0,
    translationAbort: null,
    preferences: null,
    capabilities: null,
    organize: { labelEditId: null },
    organizeError: '',
    settingsBlocks: null,
    settingsBlocksError: '',
    settingsPrefs: null,
    settingsPrefsError: '',
    settingsCaps: null,
    settingsCapsError: '',
    settingsTranslation: null,
    settingsTranslationLoading: false,
    settingsTranslationError: '',
    items: [],
    total: 0,
    messageTotal: 0,
    unreadTotal: 0,
    categoryCounts: {},
    limit: 40,
    selectedId: null,
    detail: null,
    selectedIds: new Set(),
    excludedIds: new Set(),
    scopeAll: false,
    selectMode: false,
    expandedThreads: new Set(),
    threaded: false,
    threadChildren: {},
    threadLoading: {},
    threadErrors: {},
    threadTotals: {},
    threadMoreLoading: {},
    detailSeq: 0,
    bulkBusy: false,
    bulkProgress: null,
    sidebarSig: '',
    listLoading: false,
    appending: false,
    appendSeq: 0,
    listSeq: 0,
    listAbort: null,
    readerLoading: false,
    readerError: '',
    modalType: null,
    modalReturnFocus: null,
    compose: null,
    wizard: null,
    settingsOpen: false,
    settingsTab: 'accounts',
    settingsData: { oauth: null, loading: false, error: '' },
    settingsRules: null,
    settingsRulesError: '',
    settingsRuleEdit: null,
    settingsRuleProgress: '',
    manualSync: false,
    manualSyncIds: new Set(),
    syncedErrors: new Set(),
    sidebarOpen: false,
    customFoldersOpen: false,
    accountsExpanded: false,
    appEventsBound: false,
    pollTimer: null,
    pollInFlight: false,
    pollQueued: false,
    searchTimer: null,
    eventSource: null,
    eventRefreshTimer: null,
    localChangeAt: 0,
    localPrefsAt: 0,
    localBlocksAt: 0,
    readerPushed: false,
    attachViewer: null,
    detailAbort: null,
    sseConnected: false,
    pendingListRefresh: false,
    overviewRefreshInFlight: null,
    initialMessageId: null,
    syncBannerDismissed: '',
    attachCenter: {
      q: '',
      kind: '',
      year: 0,
      month: 0,
      items: [],
      total: 0,
      totalSize: 0,
      asOfId: 0,
      nextCursor: '',
      loading: false,
      loaded: false,
      appending: false,
      error: '',
      selected: new Set(),
      seq: 0,
      abort: null,
      zipBusy: false,
      tree: null,
      treeLoading: false,
      treeError: '',
      treeSeq: 0,
      expanded: new Set(),
      scrollTop: 0,
      scrollNode: '',
    },
    dashboard: {
      data: null,
      loading: false,
      loaded: false,
      error: '',
      seq: 0,
      abort: null,
    },
  });

  XM.I = I;
  XM.AUTH_PW = AUTH_PW;
  XM.CATS = CATS;
  XM.CAT_MAP = CAT_MAP;
  XM.VIEWS = VIEWS;

  /* ---------- 功能开关（B7）与注册表可见性 ---------- */
  function featureEnabled(key) {
    if (!key) return true;
    const caps = S.capabilities;
    if (!caps || !caps.features) return true;
    return caps.features[key] !== false;
  }
  XM.featureEnabled = featureEnabled;

  function isVisibleDef(def) {
    if (!def) return false;
    if (def.feature && !featureEnabled(def.feature)) return false;
    if (typeof def.visible === 'function') {
      try { if (!def.visible()) return false; } catch (e) { return false; }
    } else if (def.visible === false) {
      return false;
    }
    return true;
  }

  /* ---------- 视图注册表 XM.views ---------- */
  const VIEW_CAPS_DEFAULT = { listLoad: true, readerPane: 'message', listChrome: true, keyboardMail: true, accountFilterKeep: false };
  const VIEW_LAYOUT_DEFAULT = { modeClass: '', appClass: '', containerId: '', ariaLabel: '' };
  const _viewDefs = new Map();

  function registerView(def) {
    if (!def || !def.key || typeof def.key !== 'string') throw new Error('view manifest requires string key');
    const key = def.key;
    const prev = _viewDefs.get(key) || {};
    const merged = Object.assign({}, prev, def, {
      key,
      caps: Object.assign({}, VIEW_CAPS_DEFAULT, prev.caps || {}, def.caps || {}),
      layout: Object.assign({}, VIEW_LAYOUT_DEFAULT, prev.layout || {}, def.layout || {}),
      sidebar: (def.sidebar !== undefined ? def.sidebar : (prev.sidebar || null)),
      hooks: Object.assign({}, prev.hooks || {}, def.hooks || {}),
      prefixes: (def.prefixes !== undefined ? def.prefixes : (prev.prefixes || [])),
    });
    if (merged.label === undefined) merged.label = prev.label || key;
    if (merged.icon === undefined) merged.icon = prev.icon || 'mail';
    if (merged.order === undefined) merged.order = prev.order !== undefined ? prev.order : 100;
    if (!Object.prototype.hasOwnProperty.call(VIEWS, key)) VIEWS[key] = { label: merged.label, icon: merged.icon };
    else {
      if (def.label !== undefined) VIEWS[key].label = def.label;
      if (def.icon !== undefined) VIEWS[key].icon = def.icon;
    }
    _viewDefs.set(key, merged);
    return merged;
  }

  function getView(key) { return _viewDefs.get(key) || null; }
  function hasView(key) { return _viewDefs.has(key); }

  function resolveView(key) {
    const k = String(key || '');
    const exact = _viewDefs.get(k);
    if (exact) return isVisibleDef(exact) ? exact : null;
    let match = null;
    _viewDefs.forEach((def) => {
      if (match || !def.prefixes || !def.prefixes.length || !isVisibleDef(def)) return;
      for (const p of def.prefixes) {
        const prefix = typeof p === 'string' ? p : (p && p.prefix);
        if (prefix && k.indexOf(prefix) === 0) {
          match = Object.assign({}, def, { resolvedKey: k });
          break;
        }
      }
    });
    return match;
  }

  function listViews() {
    const out = [];
    _viewDefs.forEach((def) => { if (isVisibleDef(def)) out.push(def); });
    out.sort((a, b) => ((a.order || 0) - (b.order || 0)) || String(a.key).localeCompare(String(b.key)));
    return out;
  }

  XM.views = {
    register: registerView,
    get: getView,
    has: hasView,
    resolve: resolveView,
    list: listViews,
  };

  /* ---------- 设置 Tab 注册表 XM.settingsTabs ---------- */
  const TAB_DEFAULTS = {
    icon: 'info', order: 100, feature: '', visible: null,
    load: null, render: null, onAction: null, onInput: null, onChange: null, onKeydown: null,
  };
  const _settingTabDefs = new Map();

  function registerSettingsTab(def) {
    if (!def || !def.key || typeof def.key !== 'string') throw new Error('settings tab requires string key');
    const prev = _settingTabDefs.get(def.key) || {};
    const merged = Object.assign({}, TAB_DEFAULTS, prev, def, { key: def.key });
    _settingTabDefs.set(def.key, merged);
    return merged;
  }

  function getSettingsTab(key) { return _settingTabDefs.get(key) || null; }

  function listSettingsTabs() {
    const out = [];
    _settingTabDefs.forEach((def) => { if (isVisibleDef(def)) out.push(def); });
    out.sort((a, b) => ((a.order || 0) - (b.order || 0)) || String(a.key).localeCompare(String(b.key)));
    return out;
  }

  XM.settingsTabs = {
    register: registerSettingsTab,
    get: getSettingsTab,
    list: listSettingsTabs,
  };

  XM.ATTACHMENT_KINDS = ATTACHMENT_KINDS;
  XM.ATTACHMENT_KIND_KEYS = ATTACHMENT_KIND_KEYS;

  /* ---------- 小工具 ---------- */
  const $id = (id) => document.getElementById(id);
  XM.$id = $id;

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }
  XM.esc = esc;

  const pad2 = (n) => String(n).padStart(2, '0');

  function fmtTime(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    const y = new Date(now.getTime() - 86400000);
    if (d.toDateString() === y.toDateString()) return '昨天';
    if (d.getFullYear() === now.getFullYear()) return (d.getMonth() + 1) + '月' + d.getDate() + '日';
    return d.getFullYear() + '/' + (d.getMonth() + 1) + '/' + d.getDate();
  }
  XM.fmtTime = fmtTime;

  function fmtFull(ts) {
    if (!ts) return '';
    const d = new Date(ts * 1000);
    return d.getFullYear() + '年' + (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  XM.fmtFull = fmtFull;

  function fmtRelative(ts) {
    if (!ts) return '';
    const diff = Math.max(0, Math.floor(Date.now() / 1000) - Number(ts));
    if (diff < 60) return '刚刚';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    if (diff < 86400 * 7) return Math.floor(diff / 86400) + ' 天前';
    return fmtTime(ts);
  }
  XM.fmtRelative = fmtRelative;

  function fmtSize(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' KB';
    return (n / 1024 / 1024).toFixed(1) + ' MB';
  }
  XM.fmtSize = fmtSize;

  function hashStr(str) {
    let h = 0;
    for (let i = 0; i < str.length; i++) h = ((h << 5) - h + str.charCodeAt(i)) | 0;
    return Math.abs(h);
  }

  function initialOf(name, email) {
    const source = (name || email || '?').trim();
    if (!source) return '?';
    const first = Array.from(source)[0] || '?';
    return first.toUpperCase();
  }
  XM.initialOf = initialOf;

  function avatarStyle(str) {
    const pair = AVATAR_PALETTE[hashStr(str || 'x') % AVATAR_PALETTE.length];
    return '--av-bg:' + pair[0] + ';--av-fg:' + pair[1];
  }
  XM.avatarStyle = avatarStyle;

  function accountById(id) {
    if (id == null) return null;
    return (S.overview.accounts || []).find((a) => Number(a.id) === Number(id)) || null;
  }
  XM.accountById = accountById;

  function shortAccount(acc) {
    if (!acc) return '';
    const name = acc.display_name || '';
    if (name.includes('·')) return name.split('·').pop().trim() || name;
    return name || (acc.email || '').split('@')[0];
  }
  XM.shortAccount = shortAccount;

  function senderAddr(addr) {
    if (!addr) return '';
    return addr.name ? (addr.name + ' <' + addr.email + '>') : addr.email;
  }
  XM.senderAddr = senderAddr;

  function formatAddr(name, email) {
    return name ? (name + ' <' + email + '>') : email;
  }
  XM.formatAddr = formatAddr;

  function ensurePrefix(subject, prefix) {
    const s = String(subject || '').trim();
    if (prefix === 'Re:' && /^re\s*:/i.test(s)) return s;
    if (prefix === 'Fwd:' && /^(fwd|fw)\s*:/i.test(s)) return s;
    return prefix + ' ' + (s || '（无主题）');
  }
  XM.ensurePrefix = ensurePrefix;

  function foldersSig(ov) {
    return (ov.folders || []).map((f) => [f.account_id, f.name, f.total, f.unread]);
  }

  function overviewSig(ov) {
    try {
      return JSON.stringify([
        ov.counts, ov.categories,
        ov.attachment_total || 0,
        (ov.accounts || []).map((a) => [a.id, a.unread, a.total, a.last_sync_at, a.last_error, a.enabled, a.syncing]),
        (ov.sync && ov.sync.syncing) || [],
        (ov.sync && ov.sync.pending) || [],
        (ov.sync && ov.sync.seq) || 0,
        (ov.sync && ov.sync.last_done_at) || 0,
        foldersSig(ov),
        ov.latest_inbox ? ov.latest_inbox.id : null,
        ov.labels || [],
        ov.views || [],
        ov.snoozed || null,
      ]);
    } catch (e) { return String(Date.now()); }
  }
  XM.overviewSig = overviewSig;

  function listSignature(ov) {
    ov = ov || {};
    return JSON.stringify([
      ov.counts, ov.categories,
      ov.attachment_total || 0,
      (ov.accounts || []).map((a) => [a.id, a.unread, a.total]),
      ov.folders || [],
      ov.latest_inbox ? [ov.latest_inbox.id, !!ov.latest_inbox.seen] : null,
      ov.labels || [],
      ov.views || [],
      ov.snoozed || null,
    ]);
  }
  XM.listSignature = listSignature;

  /* ---------- API ---------- */
  async function api(path, opts) {
    opts = opts || {};
    const method = opts.method || 'GET';
    const headers = Object.assign({}, opts.headers || {});
    const init = { method, headers, credentials: 'same-origin' };
    if (opts.raw !== undefined) {
      init.body = opts.raw;
    } else if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    const timeoutMs = opts.timeout != null ? opts.timeout : 20000;
    let timer = null;
    let controller = null;
    let timedOut = false;
    if (typeof AbortController !== 'undefined' && (opts.signal || timeoutMs > 0)) {
      controller = new AbortController();
      init.signal = controller.signal;
      if (timeoutMs > 0) {
        timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
      }
      if (opts.signal) {
        if (opts.signal.aborted) controller.abort();
        else opts.signal.addEventListener('abort', () => controller.abort(), { once: true });
      }
    }
    const abortError = () => {
      const err = new Error('请求已取消');
      err.status = 0;
      if (opts.signal && opts.signal.aborted) {
        err.canceled = true;
      } else if (timedOut) {
        err.message = '请求超时，请稍后重试';
        err.timeout = true;
      } else {
        err.message = '网络连接失败，请检查 X-Mail 服务是否正在运行';
      }
      return err;
    };
    let resp;
    try {
      resp = await fetch(path, init);
    } catch (e) {
      if (timer) clearTimeout(timer);
      throw abortError();
    }
    let text;
    try {
      text = await resp.text();
    } catch (e) {
      if (timer) clearTimeout(timer);
      const err = abortError();
      if (!err.canceled && !err.timeout) { err.message = '网络连接中断，请稍后重试'; }
      throw err;
    }
    if (timer) clearTimeout(timer);
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
    if (resp.status === 401 && path !== '/api/auth/login') {
      if (S.auth && S.auth.required) {
        resetUiForAuthLoss();
        S.auth.authenticated = false;
        showLogin();
      }
      const err = new Error((data && data.error) || '请先登录');
      err.status = 401;
      throw err;
    }
    if (!resp.ok) {
      const err = new Error((data && data.error) || ('请求失败（' + resp.status + '）'));
      err.status = resp.status;
      err.data = data;
      throw err;
    }
    return data;
  }
  XM.api = api;

  function announce(text) {
    const el = $id('sr-status');
    if (el) el.textContent = String(text || '');
  }
  XM.announce = announce;

  /* ---------- Toast / 复制 / 确认 ---------- */
  function toast(message, type, ms) {
    type = type || 'info';
    const root = $id('toast-root');
    if (!root) return;
    const div = document.createElement('div');
    div.className = 'toast ' + type;
    div.setAttribute('role', type === 'error' ? 'alert' : 'status');
    const iconName = type === 'error' ? 'alert-circle' : (type === 'success' ? 'check-circle' : 'info');
    div.innerHTML = I(iconName, 'ic-sm') + '<span></span>';
    div.querySelector('span').textContent = String(message || '');
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'toast-close';
    close.setAttribute('aria-label', '关闭提示');
    close.innerHTML = I('x', 'ic-sm');
    div.appendChild(close);
    let removed = false;
    let timer = null;
    const dismiss = () => {
      if (removed) return;
      removed = true;
      clearTimeout(timer);
      div.style.opacity = '0';
      div.style.transform = 'translateY(6px)';
      div.style.transition = 'opacity .2s ease, transform .2s ease';
      setTimeout(() => div.remove(), 230);
    };
    close.addEventListener('click', dismiss);
    div._dismiss = dismiss;
    root.appendChild(div);
    timer = setTimeout(dismiss, ms || 3600);
    div._timer = timer;
    // 超限时立即移除最旧节点（_dismiss 延迟 230ms 才移除 DOM，放 while 里会死循环）
    while (root.children.length > 4) {
      const oldest = root.firstElementChild;
      if (!oldest) break;
      if (oldest._timer) clearTimeout(oldest._timer);
      oldest.remove();
    }
  }
  XM.toast = toast;

  async function copyText(text, okMessage) {
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(String(text));
        ok = true;
      }
    } catch (e) { ok = false; }
    if (!ok) {
      const ta = document.createElement('textarea');
      ta.value = String(text);
      ta.setAttribute('readonly', '');
      ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
      document.body.appendChild(ta);
      ta.select();
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      ta.remove();
    }
    toast(ok ? (okMessage || '已复制') : '复制失败，请手动选择复制', ok ? 'success' : 'error', 2000);
    return ok;
  }
  XM.copyText = copyText;

  function syncModalInert() {
    const app = $id('app');
    const root = $id('modal-root');
    const confirmOpen = !!document.querySelector('.confirm-modal');
    const modalOpen = !!S.modalType;
    if (app) app.toggleAttribute('inert', modalOpen || confirmOpen);
    if (root) root.toggleAttribute('inert', confirmOpen);
  }
  XM.syncModalInert = syncModalInert;

  let uidCounter = 0;
  function confirmDialog(opts) {
    opts = opts || {};
    const title = opts.title || '确认操作';
    const message = opts.message || '';
    const confirmText = opts.confirmText || '确认';
    const cancelText = opts.cancelText || '取消';
    const danger = !!opts.danger;
    const prevFocus = document.activeElement;
    const uid = ++uidCounter;
    return new Promise((resolve) => {
      const wrap = document.createElement('div');
      wrap.className = 'modal-backdrop';
      wrap.style.zIndex = '500';
      wrap.innerHTML =
        '<div class="modal confirm-modal" role="alertdialog" aria-modal="true" aria-labelledby="confirm-title-' + uid + '" aria-describedby="confirm-desc-' + uid + '">' +
        '<h3 id="confirm-title-' + uid + '">' + esc(title) + '</h3><p id="confirm-desc-' + uid + '">' + esc(message) + '</p>' +
        '<div class="confirm-actions">' +
        '<button type="button" class="btn btn-secondary" data-c="0">' + esc(cancelText) + '</button>' +
        '<button type="button" class="btn ' + (danger ? 'btn-danger' : 'btn-primary') + '" data-c="1">' + esc(confirmText) + '</button>' +
        '</div></div>';
      const done = (value) => {
        wrap.remove();
        syncModalInert();
        document.removeEventListener('keydown', onKey, true);
        if (prevFocus && document.contains(prevFocus) && prevFocus.focus) {
          try { prevFocus.focus(); } catch (e) { /* ignore */ }
        }
        resolve(value);
      };
      const onKey = (e) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          done(false);
          return;
        }
        if (e.key === 'Tab') {
          const btns = Array.from(wrap.querySelectorAll('button'));
          if (!btns.length) return;
          const first = btns[0];
          const last = btns[btns.length - 1];
          const active = document.activeElement;
          if (e.shiftKey) {
            if (active === first || !wrap.contains(active)) { e.preventDefault(); last.focus(); }
          } else if (active === last || !wrap.contains(active)) {
            e.preventDefault();
            first.focus();
          }
          e.stopPropagation();
        }
      };
      wrap.addEventListener('click', (e) => {
        if (e.target === wrap) { done(false); return; }
        const b = e.target.closest('[data-c]');
        if (b) done(b.getAttribute('data-c') === '1');
      });
      document.addEventListener('keydown', onKey, true);
      document.body.appendChild(wrap);
      syncModalInert();
      setTimeout(() => {
        const f = wrap.querySelector(danger ? '[data-c="0"]' : '[data-c="1"]');
        if (f) f.focus();
      }, 20);
    });
  }
  XM.confirmDialog = confirmDialog;

  /* ---------- 弹窗基础 ---------- */
  function openModal(html, type) {
    const root = $id('modal-root');
    if (!S.modalType) S.modalReturnFocus = document.activeElement;
    root.innerHTML = html;
    S.modalType = type;
    syncModalInert();
    setTimeout(() => {
      const modal = root.querySelector('.modal');
      if (!modal || modal.contains(document.activeElement)) return;
      const target = modal.querySelector('input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [contenteditable="true"], button:not([disabled]), [href], [tabindex]:not([tabindex="-1"])');
      if (target) {
        try { target.focus(); } catch (e) { /* ignore */ }
      }
    }, 20);
  }
  XM.openModal = openModal;

  function closeModal() {
    const root = $id('modal-root');
    if (root) root.innerHTML = '';
    S.modalType = null;
    syncModalInert();
    const back = S.modalReturnFocus;
    S.modalReturnFocus = null;
    if (back && document.contains(back) && back.focus) {
      try { back.focus(); } catch (e) { /* ignore */ }
    }
  }
  XM.closeModal = closeModal;

  /* ---------- 会话过期 / 退出清理 ---------- */
  function resetUiForAuthLoss() {
    const releaseHistory = !!S.readerPushed;
    stopEventStream();
    clearTimeout(S.pollTimer);
    S.pollTimer = null;
    clearTimeout(S.searchTimer);
    S.searchTimer = null;
    clearTimeout(S.eventRefreshTimer);
    S.eventRefreshTimer = null;
    S.pollQueued = false;
    if (S.attachViewer) {
      if (S.attachViewer.abort) { try { S.attachViewer.abort.abort(); } catch (e) { /* ignore */ } }
      if (S.attachViewer.url && window.URL && URL.revokeObjectURL) {
        try { URL.revokeObjectURL(S.attachViewer.url); } catch (e) { /* ignore */ }
      }
      S.attachViewer = null;
    }
    if (S.listAbort) {
      try { S.listAbort.abort(); } catch (e) { /* ignore */ }
      S.listAbort = null;
    }
    if (S.detailAbort) {
      try { S.detailAbort.abort(); } catch (e) { /* ignore */ }
      S.detailAbort = null;
    }
    if (S.translationAbort) {
      try { S.translationAbort.abort(); } catch (e) { /* ignore */ }
      S.translationAbort = null;
    }
    if (XM.saveComposeDraftNow) {
      try { XM.saveComposeDraftNow(); } catch (e) { /* ignore */ }
    }
    if (XM.clearComposeTimers) {
      try { XM.clearComposeTimers(); } catch (e) { /* ignore */ }
    }
    const root = $id('modal-root');
    if (root) root.innerHTML = '';
    document.querySelectorAll('.modal-backdrop').forEach((el) => el.remove());
    S.modalType = null;
    S.modalReturnFocus = null;
    S.pendingListRefresh = false;
    S.overviewRefreshInFlight = null;
    S.sseConnected = false;
    S.initialMessageId = null;
    S.syncBannerDismissed = '';
    syncModalInert();
    S.compose = null;
    S.wizard = null;
    S.settingsOpen = false;
    S.settingsData = { oauth: null, loading: false, error: '' };
    S.settingsRules = null;
    S.settingsRulesError = '';
    S.settingsRuleEdit = null;
    S.settingsRuleProgress = '';
    if (XM.TempMail && typeof XM.TempMail.reset === 'function') {
      try { XM.TempMail.reset(); } catch (e) { /* ignore */ }
    }
    S.view = 'inbox';
    S.folder = '';
    S.category = '';
    S.accountId = null;
    S.q = '';
    S.labels = [];
    S.views = [];
    S.labelId = null;
    S.viewId = null;
    S.filters = [];
    S.filterMatch = 'all';
    S.filterSort = 'date';
    S.filterDraft = null;
    S.filterPanelOpen = false;
    S.filterError = '';
    S.asOfId = 0;
    S.nextCursor = '';
    S.threadsOverride = null;
    S.sessionImages = new Set();
    S.translation = {
      messageId: null, showTranslated: false, loading: false, error: '',
      subject: '', bodyText: '', html: '', htmlImages: '', theme: '', targetLang: '', targetLabel: '',
      translatedAt: 0, cached: false, truncated: false,
    };
    S.translationSeq++;
    S.preferences = null;
    S.capabilities = null;
    S.organize = { labelEditId: null };
    S.organizeError = '';
    S.settingsBlocks = null;
    S.settingsBlocksError = '';
    S.settingsPrefs = null;
    S.settingsPrefsError = '';
    S.settingsCaps = null;
    S.settingsCapsError = '';
    S.settingsTranslation = null;
    S.settingsTranslationLoading = false;
    S.settingsTranslationError = '';
    S.readerPushed = false;
    S.localChangeAt = 0;
    S.localPrefsAt = 0;
    S.localBlocksAt = 0;
    S.detail = null;
    S.selectedId = null;
    S.selectedIds = new Set();
    S.excludedIds = new Set();
    S.scopeAll = false;
    S.selectMode = false;
    S.unreadTotal = 0;
    S.expandedThreads = new Set();
    S.threaded = false;
    S.threadChildren = {};
    S.threadLoading = {};
    S.threadErrors = {};
    S.threadTotals = {};
    S.threadMoreLoading = {};
    S.bulkBusy = false;
    S.bulkProgress = null;
    S.sidebarSig = '';
    S.detailSeq++;
    S.listLoading = false;
    S.appending = false;
    S.readerLoading = false;
    S.readerError = '';
    S.manualSync = false;
    S.manualSyncIds.clear();
    S.sidebarOpen = false;
    S.customFoldersOpen = false;
    S.accountsExpanded = false;
    const sb = $id('sidebar');
    const ov = $id('sidebar-overlay');
    if (sb) sb.classList.remove('open');
    if (ov) ov.classList.remove('show');
    document.body.classList.remove('reading');
    document.body.classList.remove('select-mode');
    if (releaseHistory) {
      try { history.back(); } catch (e) { /* ignore */ }
    }
  }
  XM.resetUiForAuthLoss = resetUiForAuthLoss;

  /* ---------- 登录 ---------- */
  function showLogin() {
    const app = $id('app');
    const login = $id('login-view');
    if (!login) return;
    if (app) app.hidden = true;
    login.hidden = false;
    document.title = 'X-Mail · 聚合邮箱';
    document.body.classList.remove('reading');
    document.body.classList.remove('select-mode');
    const inp = $id('login-' + AUTH_PW);
    if (inp) setTimeout(() => inp.focus(), 40);
  }
  XM.showLogin = showLogin;

  function bindLogin() {
    const form = $id('login-form');
    if (!form) return;
    const input = $id('login-' + AUTH_PW);
    const toggle = $id('login-pw-toggle');
    const err = $id('login-error');
    const submit = $id('login-submit');
    const lock = $id('login-lock-icon');
    if (lock) lock.innerHTML = I('lock', 'ic-lg');
    if (toggle) {
      toggle.innerHTML = I('eye');
      toggle.addEventListener('click', () => {
        const show = input.type === PW_TYPE;
        input.type = show ? 'text' : PW_TYPE;
        toggle.innerHTML = I(show ? 'eye-off' : 'eye');
        toggle.setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
      });
    }
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      const pw = (input.value || '').trim();
      if (!pw) { showErr('请输入访问密码'); return; }
      err.hidden = true;
      submit.disabled = true;
      submit.textContent = '正在验证…';
      try {
        const resp = await fetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          credentials: 'same-origin',
          body: JSON.stringify({ [AUTH_PW]: pw }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          showErr(data.error || '登录失败');
          return;
        }
        input.value = '';
        S.auth = Object.assign({}, S.auth || {}, { required: true, authenticated: true });
        await enterApp();
      } catch (ex) {
        showErr('无法连接服务，请稍后再试');
      } finally {
        submit.disabled = false;
        submit.textContent = '进入 X-Mail';
      }
    });
    function showErr(msg) {
      err.textContent = msg;
      err.hidden = false;
      input.focus();
      input.select();
    }
  }
  XM.bindLogin = bindLogin;

  /* ---------- 主题 / 通知 / 角标 / 离线 ---------- */
  const THEME_KEY = 'xmail.theme';
  // 与 theme-init.js 及 styles.css 的 data-theme-variant 块保持同步（见 tests/test_core.py）。
  const THEME_LIST = [
    { id: 'auto', label: '跟随系统', desc: '随操作系统自动切换浅色或深色', category: 'auto', swatch: ['#ece8dd', '#0c1210'], accent: '#1f5d4d', color: '#ece8dd' },
    { id: 'light', label: '米白', desc: '暖纸底色与森林绿', category: 'light', swatch: ['#ece8dd', '#fffdf8'], accent: '#1f5d4d', color: '#ece8dd' },
    { id: 'sepia', label: '羊皮纸', desc: '暖棕底色与琥珀棕', category: 'light', swatch: ['#e7d7b9', '#fdf6e6'], accent: '#7a4b20', color: '#e7d7b9' },
    { id: 'mist', label: '晨雾', desc: '冷灰蓝底色与青蓝', category: 'light', swatch: ['#e4ebec', '#fbfdfd'], accent: '#1c5a6e', color: '#e4ebec' },
    { id: 'dark', label: '深林', desc: '深绿暗色', category: 'dark', swatch: ['#0c1210', '#141c18'], accent: '#5cb598', color: '#0c1210' },
    { id: 'midnight', label: '纯黑', desc: 'OLED 纯黑底色', category: 'dark', swatch: ['#000000', '#0b0c0e'], accent: '#5cb598', color: '#000000' },
  ];
  const THEME_MAP = {};
  THEME_LIST.forEach((t) => { THEME_MAP[t.id] = t; });
  const hasOwn = Object.prototype.hasOwnProperty;
  const LAST_KEY = 'xmail.theme.last';
  const lastVariant = (() => {
    const base = { light: 'light', dark: 'dark' };
    try {
      const raw = JSON.parse(localStorage.getItem(LAST_KEY) || 'null');
      if (raw && typeof raw === 'object') {
        ['light', 'dark'].forEach((cat) => {
          const v = raw[cat];
          const m = hasOwn.call(THEME_MAP, v) ? THEME_MAP[v] : null;
          if (m && m.category === cat) base[cat] = v;
        });
      }
    } catch (e) { /* ignore */ }
    return base;
  })();

  function normalizeThemePref(value) {
    return hasOwn.call(THEME_MAP, value) ? value : 'auto';
  }
  function systemTheme() {
    return (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
  }
  function themePref() {
    try { return normalizeThemePref(localStorage.getItem(THEME_KEY)); } catch (e) { return 'auto'; }
  }
  function activeTheme() {
    const pref = themePref();
    return pref === 'auto' ? systemTheme() : pref;
  }
  function effectiveTheme() {
    const meta = THEME_MAP[activeTheme()];
    return (meta && meta.category === 'dark') ? 'dark' : 'light';
  }
  function rememberVariant(id) {
    const meta = hasOwn.call(THEME_MAP, id) ? THEME_MAP[id] : null;
    if (meta && (meta.category === 'light' || meta.category === 'dark')) {
      lastVariant[meta.category] = id;
      try { localStorage.setItem(LAST_KEY, JSON.stringify(lastVariant)); } catch (e) { /* ignore */ }
    }
  }
  function toggleTheme() {
    return applyTheme(effectiveTheme() === 'dark' ? lastVariant.light : lastVariant.dark);
  }
  function applyTheme(pref) {
    if (pref !== undefined && pref !== null && pref !== '') {
      const next = normalizeThemePref(pref);
      try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* ignore */ }
    }
    const root = document.documentElement;
    const prevEff = root.getAttribute('data-theme') || '';
    const id = activeTheme();
    const meta = hasOwn.call(THEME_MAP, id) ? THEME_MAP[id] : THEME_MAP.light;
    rememberVariant(id);
    const eff = meta.category === 'dark' ? 'dark' : 'light';
    root.setAttribute('data-theme', eff);
    root.setAttribute('data-theme-variant', id);
    root.style.colorScheme = eff;
    const themeColor = document.querySelector('meta[name="theme-color"]');
    if (themeColor) themeColor.setAttribute('content', meta.color || '#ece8dd');
    if (XM.onThemeChanged) {
      try { XM.onThemeChanged(eff, id, prevEff); } catch (e) { /* ignore */ }
    }
    return eff;
  }
  XM.getThemePref = themePref;
  XM.getActiveTheme = activeTheme;
  XM.getThemeList = () => THEME_LIST.map((t) => Object.assign({}, t));
  XM.effectiveTheme = effectiveTheme;
  XM.applyTheme = applyTheme;
  XM.toggleTheme = toggleTheme;
  if (window.matchMedia) {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onMq = () => { if (themePref() === 'auto') applyTheme(); };
    if (mq.addEventListener) mq.addEventListener('change', onMq);
    else if (mq.addListener) mq.addListener(onMq);
  }

  let faviconCurrent = '';
  function updateFavicon(unread) {
    const nUnread = Math.max(0, Number(unread) || 0);
    document.title = (nUnread > 0 ? '(' + nUnread + ') ' : '') + 'X-Mail · 聚合邮箱';
    const link = document.querySelector('link[rel="icon"]');
    if (!link) return;
    const n = nUnread;
    let href = '/static/favicon.svg';
    if (n > 0) {
      const label = n > 99 ? '99+' : String(n);
      const size = label.length > 2 ? 24 : 30;
      const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">' +
        '<rect x="2" y="2" width="60" height="60" rx="16" fill="#1f5d4d"/>' +
        '<text x="32" y="42" text-anchor="middle" font-family="Arial,Helvetica,sans-serif" font-size="' + size + '" font-weight="700" fill="#fbf9f2">' + label + '</text></svg>';
      href = 'data:image/svg+xml,' + encodeURIComponent(svg);
    }
    if (href === faviconCurrent) return;
    faviconCurrent = href;
    link.href = href;
  }
  XM.updateFavicon = updateFavicon;

  function notifyPref() {
    try { return localStorage.getItem('xmail.notify.v1') === '1'; } catch (e) { return false; }
  }
  function setNotifyPref(on) {
    try { localStorage.setItem('xmail.notify.v1', on ? '1' : '0'); } catch (e) { /* ignore */ }
  }
  function notificationsActive() {
    return notifyPref() && typeof Notification !== 'undefined' && Notification.permission === 'granted';
  }
  XM.notifyPref = notifyPref;
  XM.setNotifyPref = setNotifyPref;
  XM.notificationsActive = notificationsActive;

  const SIGNATURE_KEY = 'xmail.signature.v1';
  function getSignature() {
    try { return localStorage.getItem(SIGNATURE_KEY) || ''; } catch (e) { return ''; }
  }
  function setSignature(text) {
    const value = String(text || '').slice(0, 2000);
    try { localStorage.setItem(SIGNATURE_KEY, value); } catch (e) { /* ignore */ }
    return value;
  }
  XM.getSignature = getSignature;
  XM.setSignature = setSignature;

  function openMessageFromNotification(id) {
    if (XM.openMessageById) XM.openMessageById(id);
  }

  function notifyBaseline(ov) {
    const latest = ov && ov.latest_inbox;
    if (!latest) return;
    let last = 0;
    let lastTs = 0;
    let rawTs = null;
    try {
      last = Number(localStorage.getItem('xmail.notifyLastId') || '0');
      rawTs = localStorage.getItem('xmail.notifyLastTs');
      lastTs = Number(rawTs || '0');
    } catch (e) { last = 0; lastTs = 0; rawTs = null; }
    const latestId = Number(latest.id) || 0;
    const latestTs = Number(latest.date_ts) || 0;
    if (!last || rawTs === null) {
      // 首次记录（或升级后首次记录时间水位）：以当前最新一封为基线，避免把存量邮件当新邮件。
      try {
        localStorage.setItem('xmail.notifyLastId', String(latestId));
        localStorage.setItem('xmail.notifyLastTs', String(latestTs));
      } catch (e) { /* ignore */ }
      return;
    }
    // 历史邮件回填会拿到更大的自增 id，但 date_ts 早于水位线，不弹「新邮件」通知也不卡住后续新邮件。
    if (document.hidden && notificationsActive() && latestId > last && latestTs >= lastTs && !latest.seen && !latest.notify_suppressed) {
      try {
        const n = new Notification('新邮件 · ' + (latest.sender_name || latest.sender_email || '未知发件人'), {
          body: latest.subject || '（无主题）',
          tag: 'xmail-' + latest.id,
        });
        n.onclick = () => {
          try { window.focus(); } catch (e) { /* ignore */ }
          n.close();
          openMessageFromNotification(latest.id);
        };
      } catch (e) { /* ignore */ }
    }
    if (latestId > last || latestTs > lastTs) {
      try {
        if (latestId > last) localStorage.setItem('xmail.notifyLastId', String(latestId));
        if (latestTs > lastTs) localStorage.setItem('xmail.notifyLastTs', String(latestTs));
      } catch (e) { /* ignore */ }
    }
  }
  XM.notifyBaseline = notifyBaseline;

  function bindOfflineBanner() {
    if (S.offlineBound) return;
    S.offlineBound = true;
    const show = () => {
      let bar = $id('offline-bar');
      if (!bar) {
        bar = document.createElement('div');
        bar.id = 'offline-bar';
        bar.className = 'offline-bar';
        bar.setAttribute('role', 'status');
        bar.textContent = '网络已断开，正在等待重新连接…';
        document.body.appendChild(bar);
      }
      bar.hidden = false;
    };
    const hide = () => {
      const bar = $id('offline-bar');
      if (bar) bar.hidden = true;
    };
    window.addEventListener('online', () => {
      hide();
      if (S.auth && S.auth.authenticated) {
        pollOverview().catch(() => {}).then(() => schedulePoll());
      }
    });
    window.addEventListener('offline', show);
    if (navigator.onLine === false) show();
  }

  /* ---------- 进入应用 / 概览轮询 ---------- */
  function handleOAuthReturn() {
    const params = new URLSearchParams(window.location.search || '');
    const oauth = params.get('oauth');
    if (!oauth) return;
    if (oauth === 'ok') {
      toast('邮箱授权成功，正在同步邮件…', 'success', 3500);
      schedulePoll(900);
    } else {
      toast(params.get('message') || '授权失败，请重试', 'error', 6500);
    }
    try {
      const keep = new URLSearchParams(params);
      keep.delete('oauth');
      keep.delete('message');
      const qs = keep.toString();
      window.history.replaceState({}, '', window.location.pathname + (qs ? '?' + qs : '') + window.location.hash);
    } catch (e) { /* ignore */ }
  }

  /* ---------- 实时事件（SSE，失败时退回轮询） ---------- */
  function markLocalChange() {
    S.localChangeAt = Date.now();
  }
  XM.markLocalChange = markLocalChange;

  let pendingForceList = false;
  let lastForceListAt = 0;

  function scheduleEventRefresh(forceList) {
    if (forceList) pendingForceList = true;
    if (S.eventRefreshTimer) return;
    S.eventRefreshTimer = setTimeout(async () => {
      S.eventRefreshTimer = null;
      if (!S.auth || !S.auth.authenticated) return;
      try { await pollOverview(); } catch (e) { /* ignore */ }
      schedulePoll();
    }, 350);
  }

  function showSnoozeReminder(ids) {
    const id = Number((ids && ids[0]) || 0);
    if (!id) return;
    let title = '稍后提醒';
    let body = '一封邮件已回到收件箱';
    const deliver = () => {
      toast(body === '一封邮件已回到收件箱' ? '稍后提醒：一封邮件已回到收件箱' : ('稍后提醒：' + body), 'info', 5200);
      if (notificationsActive() && document.hidden) {
        try {
          const n = new Notification(title, {
            body,
            tag: 'xmail-snooze-' + id,
          });
          n.onclick = () => {
            try { window.focus(); } catch (e) { /* ignore */ }
            n.close();
            openMessageFromNotification(id);
          };
        } catch (e) { /* ignore */ }
      }
    };
    api('/api/messages/' + id + '?compact=1', { timeout: 6000 }).then((d) => {
      if (d) {
        title = '稍后提醒 · ' + (d.sender_name || d.sender_email || '未知发件人');
        body = d.subject || '（无主题）';
      }
    }).catch(() => {}).then(deliver);
  }

  function handleServerEvent(msg) {
    if (!msg || !msg.kind) return;
    if (msg.kind === 'sync_start' || msg.kind === 'sync_done' || msg.kind === 'sync') {
      scheduleEventRefresh();
      return;
    }
    if (msg.kind === 'notify') {
      if (msg.scope === 'snooze') showSnoozeReminder(msg.ids || [msg.message_id]);
      return;
    }
    if (msg.kind === 'change') {
      if (msg.scope === 'messages') {
        if (msg.action === 'snooze_due') {
          if (Date.now() - S.localChangeAt >= 1200) scheduleEventRefresh();
          return;
        }
        if (msg.action === 'sync' || msg.action === 'sync-flags') {
          // 仅靠 overview 聚合计数判断不出「一升一降」的标志变化，强制刷新一次列表
          scheduleEventRefresh(true);
          return;
        }
        if (Date.now() - S.localChangeAt < 1200) return;
        scheduleEventRefresh();
      } else if (msg.scope === 'labels' || msg.scope === 'views') {
        if (Date.now() - S.localChangeAt >= 1200) scheduleEventRefresh();
        else if (XM.refreshLabelsViews) XM.refreshLabelsViews();
        XM.events.emit('sse:' + msg.scope, msg);
      } else if (msg.scope) {
        // 非核心 scope 统一广播 sse:<scope>，订阅方（settings/governance/插件）各自响应，互不覆盖
        XM.events.emit('sse:' + msg.scope, msg);
      }
    }
  }
  XM.handleServerEvent = handleServerEvent;
  XM.scheduleEventRefresh = scheduleEventRefresh;

  function startEventStream() {
    if (typeof EventSource === 'undefined' || S.eventSource) return;
    try {
      const es = new EventSource('/api/events');
      S.eventSource = es;
      es.onopen = () => { S.sseConnected = true; };
      es.addEventListener('update', (ev) => {
        let msg = null;
        try { msg = JSON.parse(ev.data); } catch (e) { return; }
        handleServerEvent(msg);
      });
      es.onerror = () => { S.sseConnected = false; /* 浏览器按 retry 自动重连，期间仍由轮询兜底 */ };
    } catch (e) {
      S.eventSource = null;
      S.sseConnected = false;
    }
  }

  function stopEventStream() {
    S.sseConnected = false;
    if (S.eventSource) {
      try { S.eventSource.close(); } catch (e) { /* ignore */ }
      S.eventSource = null;
    }
  }
  XM.startEventStream = startEventStream;
  XM.stopEventStream = stopEventStream;

  function hasSyncing(ov) {
    return !!(ov && ov.sync && ((ov.sync.syncing && ov.sync.syncing.length) || (ov.sync.pending && ov.sync.pending.length)));
  }

  async function enterApp() {
    const login = $id('login-view');
    const app = $id('app');
    if (login) login.hidden = true;
    if (app) app.hidden = false;
    if (!S.appEventsBound) {
      S.appEventsBound = true;
      if (XM.bindApp) XM.bindApp();
    }
    const ov = await api('/api/overview');
    S.overview = ov;
    S.overviewSig = overviewSig(S.overview);
    applyTheme();
    updateFavicon((S.overview.counts || {}).unread || 0);
    notifyBaseline(S.overview);
    bindOfflineBanner();
    startEventStream();
    refreshProviders();
    handleOAuthReturn();
    if (XM.onAppReady) await XM.onAppReady();
    if (!S.visibilityBound) {
      S.visibilityBound = true;
      document.addEventListener('visibilitychange', () => {
        if (!S.auth || !S.auth.authenticated) return;
        if (document.hidden) { schedulePoll(); return; }
        pollOverview().catch(() => {}).then(async () => {
          if (XM.flushListRefresh) {
            try { await XM.flushListRefresh(); } catch (e) { /* ignore */ }
          }
          schedulePoll();
        });
      });
    }
    if (document.hidden) schedulePoll();
    else schedulePoll(8000);
  }
  XM.enterApp = enterApp;

  let overviewReqSeq = 0;

  async function pollOverview() {
    if (S.pollInFlight || S.overviewRefreshInFlight) {
      S.pollQueued = true;
      return;
    }
    S.pollInFlight = true;
    try {
      const reqSeq = ++overviewReqSeq;
      let ov;
      try {
        ov = await api('/api/overview', { timeout: 8000 });
      } catch (e) {
        return;
      }
      if (reqSeq !== overviewReqSeq) return;
      const old = S.overview;
      const newSig = overviewSig(ov);
      notifyBaseline(ov);
      updateFavicon((ov.counts || {}).unread || 0);
      let forceList = false;
      if (pendingForceList) {
        const now = Date.now();
        if (now - S.localChangeAt >= 1200 && now - lastForceListAt >= 1200) {
          forceList = true;
          pendingForceList = false;
          lastForceListAt = now;
        }
      }
      if (newSig === S.overviewSig) {
        if (!hasSyncing(ov)) S.manualSync = false;
        if (forceList) {
          S.overview = ov;
          if (XM.onOverviewUpdated) await XM.onOverviewUpdated({ old, ov, listChanged: true });
        }
        return;
      }
      const listChanged = forceList || listSignature(old) !== listSignature(ov);
      S.overview = ov;
      S.overviewSig = newSig;
      if (!hasSyncing(ov)) S.manualSync = false;
      for (const a of (ov.accounts || [])) {
        if (a.last_error) {
          const key = a.id + ':' + a.last_error;
          if (!S.syncedErrors.has(key)) {
            S.syncedErrors.add(key);
            toast(a.email + ' 同步失败：' + a.last_error, 'error', 6000);
          }
        }
      }
      if (XM.onOverviewUpdated) await XM.onOverviewUpdated({ old, ov, listChanged });
    } finally {
      S.pollInFlight = false;
      if (S.pollQueued) {
        S.pollQueued = false;
        if (S.auth && S.auth.authenticated) scheduleEventRefresh();
      }
    }
  }
  XM.pollOverview = pollOverview;

  function nextPollDelay() {
    const busy = hasSyncing(S.overview);
    if (!document.hidden) {
      if (busy) return 1500;
      return S.sseConnected ? 45000 : 15000;
    }
    if (notificationsActive()) return busy ? 3000 : 15000;
    if (busy && !S.sseConnected) return 3000;
    return 0;
  }
  XM.nextPollDelay = nextPollDelay;

  function schedulePoll(ms) {
    clearTimeout(S.pollTimer);
    const delay = ms != null ? ms : nextPollDelay();
    if (!delay) {
      S.pollTimer = null;
      return;
    }
    S.pollTimer = setTimeout(async () => {
      if (S.auth && S.auth.authenticated) {
        try { await pollOverview(); } catch (e) { /* ignore */ }
      }
      schedulePoll();
    }, delay);
  }
  XM.schedulePoll = schedulePoll;

  function refreshOverviewOnly() {
    if (S.overviewRefreshInFlight) return S.overviewRefreshInFlight;
    S.overviewRefreshInFlight = (async () => {
      const reqSeq = ++overviewReqSeq;
      try {
        const ov = await api('/api/overview', { timeout: 8000 });
        if (reqSeq === overviewReqSeq) {
          const old = S.overview;
          S.overview = ov;
          S.overviewSig = overviewSig(ov);
          notifyBaseline(ov);
          updateFavicon((ov.counts || {}).unread || 0);
          if (XM.onOverviewUpdated) await XM.onOverviewUpdated({ old, ov, listChanged: false });
        }
        return ov;
      } catch (e) {
        return null;
      } finally {
        S.overviewRefreshInFlight = null;
        if (S.pollQueued) {
          S.pollQueued = false;
          if (S.auth && S.auth.authenticated) scheduleEventRefresh();
        }
      }
    })();
    return S.overviewRefreshInFlight;
  }
  XM.refreshOverviewOnly = refreshOverviewOnly;

  async function refreshProviders() {
    try {
      const data = await api('/api/providers');
      S.providers = (data && data.providers) || [];
    } catch (e) { /* ignore */ }
  }
  XM.refreshProviders = refreshProviders;

  async function boot() {
    bindLogin();
    try {
      const resp = await fetch('/api/auth/status', { credentials: 'same-origin' });
      const st = await resp.json();
      S.auth = st;
      if (st.required && !st.authenticated) {
        showLogin();
        return;
      }
      S.auth.authenticated = true;
      await enterApp();
    } catch (e) {
      console.error(e);
      S.auth = { required: true, authenticated: false };
      showLogin();
      const err = $id('login-error');
      if (err) {
        err.hidden = false;
        err.textContent = '无法连接 X-Mail 服务，请确认服务已启动后刷新页面。';
      }
    }
  }
  XM.boot = boot;
})();
