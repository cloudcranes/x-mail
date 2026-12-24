/* X-Mail · 核心：状态、工具、鉴权、概览轮询、弹窗基础 */
(function () {
  'use strict';

  const XM = (window.XM = window.XM || {});
  const I = window.xmIcon;
  const AUTH_PW = 'password';
  const PW_TYPE = 'password';

  const CATS = [
    { key: 'important', label: '重要', color: '#1f5d4d' },
    { key: 'code', label: '验证码', color: '#b0771b' },
    { key: 'bill', label: '账单', color: '#376a9e' },
    { key: 'notice', label: '通知', color: '#647067' },
    { key: 'promo', label: '推广', color: '#c8553d' },
    { key: 'social', label: '社交', color: '#76509a' },
  ];
  const CAT_MAP = {};
  CATS.forEach((c) => { CAT_MAP[c.key] = c; });

  const VIEWS = {
    inbox: { label: '统一收件箱', icon: 'inbox' },
    unread: { label: '未读', icon: 'mail' },
    starred: { label: '星标', icon: 'star' },
    attachments: { label: '有附件', icon: 'paperclip' },
  };

  const AVATAR_PALETTE = [
    ['#e1eee7', '#265a4b'], ['#f7e7dc', '#96502f'], ['#e7eef7', '#335e8b'],
    ['#f2e8f7', '#69458b'], ['#f6eed7', '#7d5d18'], ['#e4f0f0', '#2c6868'],
    ['#f7e4e9', '#934157'], ['#ecebe3', '#54574e'],
  ];

  const S = (XM.S = {
    auth: null,
    providers: [],
    overview: { accounts: [], counts: {}, categories: {}, sync: { syncing: [], errors: {} } },
    overviewSig: '',
    view: 'inbox',
    category: '',
    accountId: null,
    q: '',
    items: [],
    total: 0,
    categoryCounts: {},
    limit: 40,
    selectedId: null,
    detail: null,
    showImages: false,
    selectedIds: new Set(),
    listLoading: false,
    appending: false,
    listSeq: 0,
    readerLoading: false,
    readerError: '',
    modalType: null,
    compose: null,
    wizard: null,
    settingsOpen: false,
    settingsTab: 'accounts',
    settingsData: { oauth: null, loading: false, error: '' },
    manualSync: false,
    syncedErrors: new Set(),
    sidebarOpen: false,
    appEventsBound: false,
    pollTimer: null,
    searchTimer: null,
  });

  XM.I = I;
  XM.AUTH_PW = AUTH_PW;
  XM.CATS = CATS;
  XM.CAT_MAP = CAT_MAP;
  XM.VIEWS = VIEWS;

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

  function overviewSig(ov) {
    try {
      return JSON.stringify([
        ov.counts, ov.categories,
        (ov.accounts || []).map((a) => [a.id, a.unread, a.total, a.last_sync_at, a.last_error, a.enabled, a.syncing]),
        (ov.sync && ov.sync.syncing) || [],
      ]);
    } catch (e) { return String(Date.now()); }
  }
  XM.overviewSig = overviewSig;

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
    let resp;
    try {
      resp = await fetch(path, init);
    } catch (e) {
      const err = new Error('网络连接失败，请检查 X-Mail 服务是否正在运行');
      err.status = 0;
      throw err;
    }
    const text = await resp.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
    if (resp.status === 401 && path !== '/api/auth/login') {
      if (S.auth && S.auth.required) {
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

  /* ---------- Toast / 复制 / 确认 ---------- */
  function toast(message, type, ms) {
    type = type || 'info';
    const root = $id('toast-root');
    if (!root) return;
    const div = document.createElement('div');
    div.className = 'toast ' + type;
    const iconName = type === 'error' ? 'alert-circle' : (type === 'success' ? 'check-circle' : 'info');
    div.innerHTML = I(iconName, 'ic-sm') + '<span></span>';
    div.querySelector('span').textContent = String(message || '');
    root.appendChild(div);
    setTimeout(() => {
      div.style.opacity = '0';
      div.style.transform = 'translateY(6px)';
      div.style.transition = 'opacity .2s ease, transform .2s ease';
      setTimeout(() => div.remove(), 230);
    }, ms || 3600);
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

  function confirmDialog(opts) {
    opts = opts || {};
    const title = opts.title || '确认操作';
    const message = opts.message || '';
    const confirmText = opts.confirmText || '确认';
    const cancelText = opts.cancelText || '取消';
    const danger = !!opts.danger;
    return new Promise((resolve) => {
      const wrap = document.createElement('div');
      wrap.className = 'modal-backdrop';
      wrap.style.zIndex = '500';
      wrap.innerHTML =
        '<div class="modal confirm-modal" role="alertdialog" aria-modal="true">' +
        '<h3>' + esc(title) + '</h3><p>' + esc(message) + '</p>' +
        '<div class="confirm-actions">' +
        '<button type="button" class="btn btn-secondary" data-c="0">' + esc(cancelText) + '</button>' +
        '<button type="button" class="btn ' + (danger ? 'btn-danger' : 'btn-primary') + '" data-c="1">' + esc(confirmText) + '</button>' +
        '</div></div>';
      const done = (value) => {
        wrap.remove();
        document.removeEventListener('keydown', onKey, true);
        resolve(value);
      };
      const onKey = (e) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopPropagation();
          done(false);
        }
      };
      wrap.addEventListener('click', (e) => {
        if (e.target === wrap) { done(false); return; }
        const b = e.target.closest('[data-c]');
        if (b) done(b.getAttribute('data-c') === '1');
      });
      document.addEventListener('keydown', onKey, true);
      document.body.appendChild(wrap);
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
    root.innerHTML = html;
    S.modalType = type;
  }
  XM.openModal = openModal;

  function closeModal() {
    const root = $id('modal-root');
    if (root) root.innerHTML = '';
    S.modalType = null;
  }
  XM.closeModal = closeModal;

  /* ---------- 登录 ---------- */
  function showLogin() {
    const app = $id('app');
    const login = $id('login-view');
    if (!login) return;
    if (app) app.hidden = true;
    login.hidden = false;
    document.body.classList.remove('reading');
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
    try { window.history.replaceState({}, '', window.location.pathname); } catch (e) { /* ignore */ }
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
    const results = await Promise.all([api('/api/providers'), api('/api/overview')]);
    S.providers = (results[0] && results[0].providers) || [];
    S.overview = results[1];
    S.overviewSig = overviewSig(S.overview);
    if (XM.onAppReady) await XM.onAppReady();
    handleOAuthReturn();
    if (!S.visibilityBound) {
      S.visibilityBound = true;
      document.addEventListener('visibilitychange', async () => {
        if (document.hidden || !S.auth || !S.auth.authenticated) return;
        try { await pollOverview(); } catch (e) { /* ignore */ }
        const busy = S.overview && S.overview.sync && S.overview.sync.syncing && S.overview.sync.syncing.length;
        schedulePoll(busy ? 1500 : 15000);
      });
    }
    schedulePoll(8000);
  }
  XM.enterApp = enterApp;

  async function pollOverview() {
    let ov;
    try { ov = await api('/api/overview'); } catch (e) { return; }
    const old = S.overview;
    const newSig = overviewSig(ov);
    if (newSig === S.overviewSig) {
      if (!(ov.sync && ov.sync.syncing && ov.sync.syncing.length)) S.manualSync = false;
      return;
    }
    const listChanged = JSON.stringify([old.counts, old.categories, (old.accounts || []).map((a) => [a.id, a.unread, a.total, a.last_sync_at, a.last_error])]) !==
      JSON.stringify([ov.counts, ov.categories, (ov.accounts || []).map((a) => [a.id, a.unread, a.total, a.last_sync_at, a.last_error])]);
    S.overview = ov;
    S.overviewSig = newSig;
    if (!(ov.sync && ov.sync.syncing && ov.sync.syncing.length)) S.manualSync = false;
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
  }
  XM.pollOverview = pollOverview;

  function schedulePoll(ms) {
    clearTimeout(S.pollTimer);
    S.pollTimer = setTimeout(async () => {
      if (S.auth && S.auth.authenticated) {
        try { await pollOverview(); } catch (e) { /* ignore */ }
      }
      const busy = S.overview.sync && S.overview.sync.syncing && S.overview.sync.syncing.length;
      schedulePoll(busy ? 1500 : 15000);
    }, ms);
  }
  XM.schedulePoll = schedulePoll;

  async function refreshOverviewOnly() {
    try {
      const ov = await api('/api/overview');
      const old = S.overview;
      S.overview = ov;
      S.overviewSig = overviewSig(ov);
      if (XM.onOverviewUpdated) await XM.onOverviewUpdated({ old, ov, listChanged: false });
      return ov;
    } catch (e) {
      return null;
    }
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
