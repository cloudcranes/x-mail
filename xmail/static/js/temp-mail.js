/* X-Mail · 临时邮箱：Cloudflare temp-mail 服务代理视图 + 设置页 */
(function () {
  'use strict';

  const XM = (window.XM = window.XM || {});
  const S = XM.S;
  const I = window.xmIcon;
  const $id = XM.$id;
  const esc = XM.esc;
  const fmtSize = XM.fmtSize;
  const fmtTime = XM.fmtTime;
  const fmtFull = XM.fmtFull;
  const toast = typeof XM.toast === 'function' ? XM.toast : function () {};

  const ID_RE = /^[A-Za-z0-9_-]{1,64}$/;
  const POLL_MS = 10000;
  const STORE_PINS = 'xmail.tempMail.pins';
  const STORE_DENSITY = 'xmail.tempMail.density';
  const POLL_BACKOFF_STEPS = [0, 0, 15000, 35000, 65000]; // 连续失败 1/2/3/4 次后的等待（毫秒级只用于跳过后续轮询）

  if (typeof XM.registerIcon === 'function') {
    XM.registerIcon('pin', '<path d="M9 3h6l-1 6 4 3v2H6v-2l4-3-1-6Z"/><path d="M12 14v7"/>');
    XM.registerIcon('pin-filled', '<path fill="currentColor" stroke="none" d="M9 3h6l-1 6 4 3v2H6v-2l4-3-1-6Z"/><path d="M12 14v7"/>');
    XM.registerIcon('qr', '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM20 14v.01M14 20v.01M20 20v.01M17 18h.01M18 17h.01"/>');
  }

  /* ---------- 本地偏好（置顶 / 列表密度） ---------- */

  function storageGet(key) {
    try {
      const ls = window.localStorage;
      return ls ? ls.getItem(key) : null;
    } catch (e) { return null; }
  }

  function storageSet(key, value) {
    try {
      const ls = window.localStorage;
      if (ls) ls.setItem(key, value);
    } catch (e) { /* ignore */ }
  }

  function loadPins() {
    const raw = storageGet(STORE_PINS);
    if (!raw) return [];
    try {
      const arr = JSON.parse(raw);
      if (!Array.isArray(arr)) return [];
      return arr.filter((x) => typeof x === 'string' && ID_RE.test(x)).slice(0, 200);
    } catch (e) { return []; }
  }

  function savePins() {
    const tm = tmState();
    storageSet(STORE_PINS, JSON.stringify(tm.pins || []));
  }

  function loadDensity() {
    return storageGet(STORE_DENSITY) === 'compact' ? 'compact' : 'cozy';
  }

  /* ---------- 状态 ---------- */

  function tmState() {
    if (!S.tempMail) {
      S.tempMail = {
        status: null,
        statusLoading: false,
        statusError: '',
        mailboxes: [],
        mailboxesLoading: false,
        mailboxesLoaded: false,
        mailboxesError: '',
        mailboxId: '',
        messages: [],
        messagesMailbox: '',
        messagesLoading: false,
        messagesLoaded: false,
        messagesError: '',
        hasMore: false,
        nextBefore: null,
        total: 0,
        unreadCount: 0,
        loadingMore: false,
        messageId: '',
        detail: null,
        detailLoading: false,
        detailError: '',
        creating: false,
        createBusy: false,
        domains: [],
        renaming: '',
        mobilePane: '',
        seq: 0,
        detailSeq: 0,
        pollTimer: 0,
        pollBusy: false,
        pollFailures: 0,
        pollBackoffUntil: 0,
        mailboxQuery: '',
        msgQuery: '',
        msgFilter: 'all',
        pins: loadPins(),
        density: loadDensity(),
        qrOpen: false,
        syncInflight: {},
        listEpoch: 0,
        imagesFor: '',
        codeCount: 0,
        renameBusy: false,
        deleteBusy: false,
      };
    }
    return S.tempMail;
  }

  function findMailbox(id) {
    const tm = tmState();
    const key = String(id || '');
    if (!key) return null;
    for (let i = 0; i < tm.mailboxes.length; i++) {
      const mb = tm.mailboxes[i];
      if (mb && idOf(mb) === key) return mb;
    }
    return null;
  }

  function addressOf(id) {
    const mb = findMailbox(id);
    return mb && mb.address ? String(mb.address) : '';
  }

  function enc(v) {
    return encodeURIComponent(String(v == null ? '' : v));
  }

  function idOf(mb) {
    return String((mb && (mb.id || mb.mailboxId)) || '');
  }

  function isPinned(id) {
    return tmState().pins.indexOf(String(id || '')) >= 0;
  }

  // 置顶的邮箱排在前面，其余保持上游返回顺序
  function orderedMailboxes() {
    const tm = tmState();
    const pins = tm.pins || [];
    const pinned = [];
    const rest = [];
    tm.mailboxes.forEach((mb) => {
      if (pins.indexOf(idOf(mb)) >= 0) pinned.push(mb); else rest.push(mb);
    });
    return pinned.concat(rest);
  }

  function visibleMailboxes() {
    const tm = tmState();
    const q = String(tm.mailboxQuery || '').trim().toLowerCase();
    const list = orderedMailboxes();
    if (!q) return list;
    return list.filter((mb) => {
      const hay = (String(mb.address || '') + ' ' + String(mb.label || '')).toLowerCase();
      return hay.indexOf(q) >= 0;
    });
  }

  function messageMatches(m, q, f) {
    if (!m) return false;
    if (f === 'unread' && m.read_at) return false;
    if (f === 'code' && !String(m.verification_code || '')) return false;
    if (q) {
      const hay = (String(m.subject || '') + ' ' + String(m.from_addr || '') + ' ' + String(m.verification_code || '')).toLowerCase();
      if (hay.indexOf(q) < 0) return false;
    }
    return true;
  }

  function filterMessages() {
    const tm = tmState();
    const q = String(tm.msgQuery || '').trim().toLowerCase();
    const f = tm.msgFilter || 'all';
    if (!q && f === 'all') return tm.messages.slice();
    return tm.messages.filter((m) => messageMatches(m, q, f));
  }

  function hasActiveMsgFilter() {
    const tm = tmState();
    return !!(String(tm.msgQuery || '').trim() || (tm.msgFilter && tm.msgFilter !== 'all'));
  }

  /* ---------- 小工具 ---------- */

  function setHtml(el, html) {
    if (!el) return false;
    const next = String(html == null ? '' : html);
    if (el.__tmHtml === next) return false;
    el.__tmHtml = next;
    el.innerHTML = next;
    return true;
  }

  // 重渲染滚动容器时保留滚动位置（「加载更多」后不跳回顶部）
  function setHtmlScroll(el, html) {
    if (!el) return false;
    const top = Number(el.scrollTop) || 0;
    const changed = setHtml(el, html);
    if (changed && top) {
      try { el.scrollTop = top; } catch (e) { /* ignore */ }
    }
    return changed;
  }

  // 重渲染后把焦点放回同一控件（重渲染会替换 DOM）
  function restoreFocus(selector) {
    try {
      if (typeof document === 'undefined' || typeof document.querySelector !== 'function') return;
      const el = document.querySelector(selector);
      if (el && typeof el.focus === 'function') el.focus();
    } catch (e) { /* ignore */ }
  }

  function cssAttr(v) {
    return String(v == null ? '' : v).replace(/["\\]/g, '\\$&');
  }

  function senderName(fromAddr) {
    const raw = String(fromAddr || '').trim();
    if (!raw) return '未知发件人';
    const m = raw.match(/^\s*"?(.*?)"?\s*<([^<>]+)>\s*$/);
    if (m) return (m[1] || '').trim() || m[2].trim();
    return raw;
  }

  function applyThemeVariant(html) {
    if (!html) return '';
    if (typeof XM.frameDocForTheme === 'function') {
      try { return XM.frameDocForTheme(html); } catch (e) { /* ignore */ }
    }
    return html;
  }

  /* ---------- 数据加载 ---------- */

  async function fetchStatus() {
    const tm = tmState();
    if (tm.statusLoading) return;
    tm.statusLoading = true;
    try {
      const res = await XM.api('/api/temp-mail/status');
      tm.status = res || null;
      tm.statusError = '';
    } catch (e) {
      if (e && e.status === 401) return;
      tm.statusError = (e && e.message) || '读取临时邮箱配置失败';
    } finally {
      tm.statusLoading = false;
    }
  }

  function applyMailboxes(list) {
    const tm = tmState();
    tm.mailboxes = (Array.isArray(list) ? list : []).filter((x) => x && (x.id || x.mailboxId));
    tm.mailboxesLoaded = true;
    tm.mailboxesError = '';
  }

  async function fetchMailboxes() {
    const tm = tmState();
    const epoch = tm.listEpoch;
    tm.mailboxesLoading = true;
    try {
      // 走聚合接口 /api/temp-mail/sync：不带 mailbox_id 时只取邮箱列表（active 为 null）
      const res = await XM.api('/api/temp-mail/sync?limit=50', { timeout: 30000 });
      if (epoch !== tm.listEpoch) return;
      if (!res || !Array.isArray(res.mailboxes)) {
        tm.mailboxesError = '临时邮箱返回异常响应';
        return;
      }
      applyMailboxes(res.mailboxes);
    } catch (e) {
      if (epoch !== tm.listEpoch) return;
      if (e && e.status === 401) return;
      tm.mailboxesError = (e && e.message) || '加载临时邮箱失败';
    } finally {
      tm.mailboxesLoading = false;
    }
  }

  function applyMessagesPage(mailboxId, res, append) {
    const tm = tmState();
    const list = res && Array.isArray(res.messages) ? res.messages : [];
    if (append) {
      const seen = new Set(tm.messages.map((m) => String((m && m.id) || '')));
      tm.messages = tm.messages.concat(list.filter((m) => !seen.has(String((m && m.id) || ''))));
    } else if (tm.messagesMailbox === mailboxId && tm.messages.length > list.length && list.length >= 200) {
      // 轮询单页最多 200 条：已「加载更多」超过一页时保留旧页里不在新页的行
      const fresh = new Set(list.map((m) => String((m && m.id) || '')));
      tm.messages = list.concat(tm.messages.filter((m) => !fresh.has(String((m && m.id) || ''))));
    } else {
      tm.messages = list;
    }
    tm.messagesMailbox = mailboxId;
    tm.total = Number(res && res.total) || 0;
    tm.unreadCount = Number(res && res.unread_count) || 0;
    tm.codeCount = Number(res && res.code_count) || 0;
    tm.hasMore = !!(res && res.has_more);
    tm.nextBefore = res && res.next_before != null ? res.next_before : null;
    tm.messagesLoaded = true;
    tm.messagesError = '';
    const mb = findMailbox(mailboxId);
    if (mb) {
      mb.unreadCount = tm.unreadCount;
      mb.messageCount = tm.total;
    }
  }

  function applyActiveIfMatch(active) {
    const tm = tmState();
    if (!active) return false;
    const activeId = String(active.mailbox_id || active.mailboxId || '');
    if (!activeId || activeId !== tm.mailboxId) return false;
    applyMessagesPage(activeId, active, false);
    return true;
  }

  // /api/temp-mail/sync 请求去重：同一组参数并发时共用一次请求（轮询与手动刷新不重复发包）
  function tempSyncRequest(params) {
    const tm = tmState();
    const key = params.toString();
    const inflight = tm.syncInflight || (tm.syncInflight = {});
    if (inflight[key]) return inflight[key];
    const p = XM.api('/api/temp-mail/sync?' + key, { timeout: 30000 });
    inflight[key] = p;
    const done = () => { if (inflight[key] === p) delete inflight[key]; };
    p.then(done, done);
    return p;
  }

  async function fetchMessages(mailboxId, opts) {
    opts = opts || {};
    const tm = tmState();
    if (!mailboxId) return;
    const seq = ++tm.seq;
    const epoch = tm.listEpoch;
    const append = !!opts.append;
    if (!opts.silent) {
      if (append) tm.loadingMore = true; else tm.messagesLoading = true;
      tm.messagesError = '';
      renderMsgList();
    }
    try {
      const params = new URLSearchParams();
      params.set('limit', '50');
      params.set('mailbox_id', mailboxId);
      if (append && tm.nextBefore != null) params.set('before', String(tm.nextBefore));
      // 走聚合接口 /api/temp-mail/sync：一次请求同时刷新邮箱列表与当前邮箱邮件页
      const res = await tempSyncRequest(params);
      if (epoch !== tm.listEpoch) return;
      if (seq !== tm.seq) return;
      if (tm.mailboxId !== mailboxId) return;
      if (res && Array.isArray(res.mailboxes)) applyMailboxes(res.mailboxes);
      const active = res && res.active;
      if (active && String(active.mailbox_id || active.mailboxId || '') === mailboxId) {
        applyMessagesPage(mailboxId, active, append);
      } else {
        if (!append) { tm.messages = []; tm.messagesMailbox = mailboxId; tm.messagesLoaded = true; }
        tm.hasMore = false;
        tm.nextBefore = null;
        tm.messagesError = '临时邮箱不存在或已删除';
      }
    } catch (e) {
      if (seq !== tm.seq) return;
      if (e && e.status === 401) return;
      if (append) toast((e && e.message) || '加载更多失败', 'error', 3000);
      else tm.messagesError = (e && e.message) || '加载邮件失败';
    } finally {
      if (seq === tm.seq) { tm.messagesLoading = false; tm.loadingMore = false; }
    }
    if (seq === tm.seq) renderTempMail();
  }

  // 首屏 / 刷新：一次 /api/temp-mail/bootstrap 拿域名、邮箱列表与当前邮箱邮件
  async function bootstrapTempMail(mailboxId) {
    const tm = tmState();
    const qs = new URLSearchParams();
    qs.set('limit', '50');
    if (mailboxId) qs.set('mailbox_id', mailboxId);
    let res;
    try {
      res = await XM.api('/api/temp-mail/bootstrap?' + qs.toString(), { timeout: 30000 });
    } catch (e) {
      if (e && e.status === 401) return null;
      tm.mailboxesError = (e && e.message) || '加载临时邮箱失败';
      return null;
    }
    if (!res || !Array.isArray(res.mailboxes)) {
      tm.mailboxesError = '临时邮箱返回异常响应';
      return null;
    }
    return res;
  }

  // 轮询 / 手动刷新：一次 /api/temp-mail/sync 拿邮箱列表与当前邮箱邮件
  async function syncTempMail(mailboxId) {
    const tm = tmState();
    const epoch = tm.listEpoch;
    const loaded = tm.messagesMailbox === mailboxId ? tm.messages.length : 0;
    const qs = new URLSearchParams();
    qs.set('limit', String(Math.min(200, Math.max(50, loaded))));
    if (mailboxId) qs.set('mailbox_id', mailboxId);
    try {
      const res = await tempSyncRequest(qs);
      if (epoch !== tm.listEpoch) return { stale: true };
      if (!res || !Array.isArray(res.mailboxes)) {
        tm.mailboxesError = '临时邮箱返回异常响应';
        return null;
      }
      applyMailboxes(res.mailboxes);
      return res;
    } catch (e) {
      if (epoch !== tm.listEpoch) return { stale: true };
      if (e && e.status === 401) return null;
      tm.mailboxesError = (e && e.message) || '加载临时邮箱失败';
      return null;
    }
  }

  function applySyncActive(res) {
    const tm = tmState();
    if (!res || !tm.mailboxId || !findMailbox(tm.mailboxId)) return false;
    return applyActiveIfMatch(res.active);
  }

  function notePollFailure() {
    const tm = tmState();
    tm.pollFailures = Math.min(POLL_BACKOFF_STEPS.length - 1, (Number(tm.pollFailures) || 0) + 1);
    const wait = POLL_BACKOFF_STEPS[tm.pollFailures] || 0;
    tm.pollBackoffUntil = wait > 0 ? Date.now() + wait : 0;
  }

  function resetPollBackoff() {
    const tm = tmState();
    tm.pollFailures = 0;
    tm.pollBackoffUntil = 0;
  }

  // 当前邮箱已不在邮箱列表里（上游已删除/过期）：清空并自动切到下一个可用邮箱
  function handleMissingMailbox() {
    const tm = tmState();
    tm.listEpoch += 1;
    tm.mailboxId = '';
    tm.messageId = '';
    tm.detail = null;
    tm.detailError = '';
    tm.detailLoading = false;
    tm.imagesFor = '';
    tm.codeCount = 0;
    tm.messages = [];
    tm.messagesLoaded = false;
    tm.messagesMailbox = '';
    tm.hasMore = false;
    tm.nextBefore = null;
    tm.messagesError = '';
    tm.qrOpen = false;
    tm.renaming = '';
    tm.mobilePane = 'mailboxes';
    tm.seq++;
    tm.detailSeq++;
    const ordered = orderedMailboxes();
    const first = ordered.length ? idOf(ordered[0]) : '';
    if (first) {
      selectMailbox(first, { force: true, silent: true });
      return;
    }
    renderTempMail();
    renderTempMailHeader();
    if (XM.syncUrlState) XM.syncUrlState();
  }

  // 一次 sync 结果落到界面：命中当前邮箱就直接套用，不再补发第二次 sync；
  // active 缺失/不匹配但邮箱仍在时，补拉一次邮件列表（与旧轮询行为一致）
  async function applyPollResult(res) {
    const tm = tmState();
    if (!res || res.stale) return false;
    if (!tm.mailboxId) {
      // 尚无选中邮箱：自动选中第一个可用邮箱（置顶优先）
      const ordered = orderedMailboxes();
      const first = ordered.length ? idOf(ordered[0]) : '';
      if (first) selectMailbox(first, { force: true, silent: true });
      return false;
    }
    const prevIds = (tm.messagesMailbox === tm.mailboxId && tm.messagesLoaded)
      ? new Set(tm.messages.map((m) => String((m && m.id) || '')))
      : null;
    if (applySyncActive(res)) {
      if (prevIds && prevIds.size) {
        const fresh = tm.messages.filter((m) => m && !prevIds.has(String(m.id || ''))).length;
        if (fresh > 0) toast('收到 ' + fresh + ' 封新邮件', 'info', 2500);
      }
      return true;
    }
    if (!findMailbox(tm.mailboxId)) {
      // 仅当邮箱列表非空且确实不含当前邮箱时，才视为已删除/过期（避免畸形响应误清空）
      if (tm.mailboxes.length) handleMissingMailbox();
      return false;
    }
    await fetchMessages(tm.mailboxId, { silent: true });
    return false;
  }

  let refreshPending = null;

  // 手动刷新（顶部同步按钮 / 邮箱头部刷新 / 页面恢复可见）：一次 sync 搞定
  function refreshTempMail() {
    const tm = tmState();
    if (S.view !== 'temp-mail') return Promise.resolve(false);
    if (refreshPending) return refreshPending;
    refreshPending = (async () => {
      if (!tm.status) {
        await fetchStatus();
        renderTempMail();
        renderTempMailHeader();
      }
      if (!tm.status || !tm.status.configured) {
        renderTempMail();
        renderTempMailHeader();
        return false;
      }
      const res = await syncTempMail(tm.mailboxId || '');
      if (!res) {
        notePollFailure();
        renderTempMail();
        renderTempMailHeader();
        return false;
      }
      if (res.stale) {
        // 期间切换/创建/删除了邮箱：这次响应已过期，不覆盖新状态
        renderTempMail();
        renderTempMailHeader();
        return false;
      }
      resetPollBackoff();
      await applyPollResult(res);
      if (tm.mailboxId && tm.messageId) {
        fetchDetail(tm.mailboxId, tm.messageId, { silent: true, images: tm.imagesFor === tm.messageId });
      }
      renderTempMail();
      renderTempMailHeader();
      return true;
    })();
    const clear = () => { refreshPending = null; };
    refreshPending.then(clear, clear);
    return refreshPending;
  }

  async function fetchDetail(mailboxId, messageId, opts) {
    opts = opts || {};
    const tm = tmState();
    if (!mailboxId || !messageId) return;
    const seq = ++tm.detailSeq;
    if (!opts.silent) {
      tm.detailError = '';
      tm.detailLoading = true;
      if (!opts.keep) tm.detail = null;
      renderDetail();
    }
    try {
      const theme = (XM.effectiveTheme && XM.effectiveTheme()) || 'light';
      const qs = new URLSearchParams();
      qs.set('theme', theme === 'dark' ? 'dark' : 'light');
      if (opts.images) qs.set('images', '1');
      const d = await XM.api('/api/temp-mail/mailboxes/' + enc(mailboxId) + '/messages/' + enc(messageId) + '?' + qs.toString(), { timeout: 40000 });
      if (seq !== tm.detailSeq) return;
      if (S.view !== 'temp-mail') return;
      if (tm.mailboxId !== mailboxId || tm.messageId !== messageId) return;
      tm.detail = d || null;
      tm.detailLoading = false;
      tm.detailError = '';
      if (opts.images) tm.imagesFor = messageId;
      renderTempMail();
      if (!opts.silent) maybeMarkRead(mailboxId, messageId, d);
    } catch (e) {
      if (seq !== tm.detailSeq) return;
      if (e && e.status === 401) { tm.detailLoading = false; return; }
      tm.detailLoading = false;
      // 已有正文（静默刷新 / 「显示本次图片」失败）：保留当前正文；非静默时提示失败
      if (tm.detail) {
        if (!opts.silent) toast((e && e.message) || '加载邮件内容失败', 'error', 3000);
        return;
      }
      tm.detailError = (e && e.message) || '加载邮件内容失败';
      renderDetail();
    }
  }

  async function maybeMarkRead(mailboxId, messageId, d) {
    const tm = tmState();
    if (d && d.read_at) return;
    const row = tm.messages.find((m) => m && String(m.id) === String(messageId));
    if (row && row.read_at) return;
    const now = Math.floor(Date.now() / 1000);
    if (row) row.read_at = now;
    if (d) d.read_at = now;
    if (tm.unreadCount > 0) tm.unreadCount -= 1;
    const mb = findMailbox(mailboxId);
    if (mb && Number(mb.unreadCount) > 0) mb.unreadCount = Number(mb.unreadCount) - 1;
    renderTempMail();
    try {
      await XM.api('/api/temp-mail/mailboxes/' + enc(mailboxId) + '/messages/' + enc(messageId) + '/read', { method: 'POST' });
    } catch (e) { /* 忽略：本地已按已读显示 */ }
  }

  /* ---------- 视图入口 ---------- */

  async function loadTempMail(opts) {
    opts = opts || {};
    if (S.view !== 'temp-mail') return false;
    const tm = tmState();
    startPolling();
    bindTempMail();
    if (!tm.status) {
      await fetchStatus();
      renderTempMail();
      renderTempMailHeader();
    }
    if (!tm.status || !tm.status.configured) {
      renderTempMail();
      renderTempMailHeader();
      return false;
    }
    const fresh = !!(tm.mailboxId && tm.mailboxesLoaded && tm.messagesLoaded && tm.messagesMailbox === tm.mailboxId);
    let boot = null;
    if (!opts.silent || !fresh) {
      // 首屏 / 刷新：一次 /api/temp-mail/bootstrap 拿域名、邮箱列表与当前邮箱邮件
      if (!tm.mailboxesLoaded) {
        tm.mailboxesLoading = true;
        renderTempMail();
        renderTempMailHeader();
      }
      try {
        boot = await bootstrapTempMail(tm.mailboxId || '');
        if (boot) {
          if (Array.isArray(boot.domains)) applyDomains(boot.domains);
          applyMailboxes(boot.mailboxes);
        }
      } finally {
        tm.mailboxesLoading = false;
      }
    }
    if (!tm.mailboxesLoaded) {
      renderTempMail();
      renderTempMailHeader();
      return false;
    }
    if (!tm.mailboxId || !findMailbox(tm.mailboxId)) {
      const ordered = orderedMailboxes();
      const first = ordered.length ? idOf(ordered[0]) : '';
      if (tm.mailboxId !== first) {
        tm.listEpoch += 1;
        tm.messageId = '';
        tm.detail = null;
        tm.detailError = '';
        tm.detailLoading = false;
        tm.imagesFor = '';
        tm.codeCount = 0;
        tm.messages = [];
        tm.messagesLoaded = false;
        tm.hasMore = false;
        tm.nextBefore = null;
        tm.messagesMailbox = '';
      }
      tm.mailboxId = first;
    }
    renderTempMail();
    if (tm.mailboxId) {
      const applied = boot ? applyActiveIfMatch(boot.active) : false;
      if (!applied) {
        const freshNow = tm.messagesLoaded && tm.messagesMailbox === tm.mailboxId;
        if (!opts.silent || !freshNow) {
          await fetchMessages(tm.mailboxId, { silent: !!opts.silent });
        }
      }
    }
    if (tm.mailboxId && tm.messageId) {
      const have = tm.detail && String(tm.detail.id) === String(tm.messageId);
      if (!have && !tm.detailLoading) {
        await fetchDetail(tm.mailboxId, tm.messageId, { silent: !!opts.silent, images: tm.imagesFor === tm.messageId });
      }
    }
    renderTempMail();
    renderTempMailHeader();
    if (XM.syncUrlState) XM.syncUrlState();
    return true;
  }

  function renderTempMailHeader() {
    // 迟到的轮询/刷新响应不应覆盖其它视图的列表标题与同步按钮
    if (S.view !== 'temp-mail') return;
    if (XM.updateSyncBtn) XM.updateSyncBtn();
    const titleEl = $id('list-title');
    if (!titleEl) return;
    titleEl.textContent = '临时邮箱';
    titleEl.title = '临时邮箱';
    const subEl = $id('list-subtitle');
    if (!subEl) return;
    const tm = tmState();
    if (!tm.status) { subEl.textContent = tm.statusLoading ? '正在读取配置…' : (tm.statusError || ''); return; }
    if (!tm.status.configured) { subEl.textContent = '尚未配置访问密码'; return; }
    const mb = findMailbox(tm.mailboxId);
    if (mb) {
      const bits = [String(mb.address || '')];
      bits.push('共 ' + (Number(mb.messageCount) || 0) + ' 封');
      if (Number(mb.unreadCount)) bits.push(Number(mb.unreadCount) + ' 封未读');
      subEl.textContent = bits.join(' · ');
      return;
    }
    subEl.textContent = tm.mailboxes.length + ' 个临时邮箱';
  }

  /* ---------- 轮询 ---------- */

  function startPolling() {
    const tm = tmState();
    if (tm.pollTimer) return;
    tm.pollTimer = setInterval(pollTick, POLL_MS);
  }

  function stopPolling() {
    const tm = tmState();
    if (tm.pollTimer) { clearInterval(tm.pollTimer); tm.pollTimer = 0; }
  }

  async function pollTick(opts) {
    opts = opts || {};
    const tm = tmState();
    if (S.view !== 'temp-mail') { stopPolling(); return; }
    if (!tm.status || !tm.status.configured) return;
    if (tm.pollBusy) return;
    if (document.hidden) return;
    if (tm.qrOpen || S.modalType) return;
    if (!opts.force && tm.pollBackoffUntil && Date.now() < tm.pollBackoffUntil) return;
    tm.pollBusy = true;
    try {
      // 一次 /api/temp-mail/sync 同时拿邮箱列表与当前邮箱邮件
      const res = await syncTempMail(tm.mailboxId || '');
      if (res) {
        if (!res.stale) {
          resetPollBackoff();
          await applyPollResult(res);
        }
      } else {
        notePollFailure();
      }
      renderTempMail();
      renderTempMailHeader();
    } finally {
      tm.pollBusy = false;
    }
  }

  /* ---------- 视图 DOM ---------- */

  function notConfiguredHtml(st) {
    const err = st && st.api_base_error ? '<p class="form-error" role="alert">' + esc(st.api_base_error) + '</p>' : '';
    return '<div class="tm-state">' +
      '<div class="tm-state-icon">' + I('mail-plus') + '</div>' +
      '<h2>临时邮箱尚未配置</h2>' +
      '<p>临时邮箱通过 Cloudflare 上的 temp-mail 服务接收一次性邮件与验证码。填入服务的访问密码后即可在此新建邮箱、查看邮件。</p>' +
      err +
      '<button type="button" class="btn btn-primary" data-tm-action="open-settings">' + I('sliders', 'ic-sm') + '前往设置</button>' +
      '</div>';
  }

  function shellHtml() {
    return '<div class="tm-view" data-pane="mailboxes">' +
      '<aside class="tm-side" aria-label="临时邮箱列表">' +
        '<div class="tm-side-head">' +
          '<h2 class="tm-side-title">临时邮箱</h2>' +
          '<button type="button" class="btn btn-primary btn-sm" data-tm-action="toggle-create">' + I('plus', 'ic-sm') + '新建</button>' +
        '</div>' +
        '<div class="tm-side-search"><input class="input tm-search" id="tm-mailbox-search" type="search" placeholder="搜索邮箱或备注" aria-label="搜索临时邮箱" autocomplete="off" spellcheck="false"></div>' +
        '<form class="tm-create" id="tm-create-form" autocomplete="off" hidden>' +
          '<label class="tm-field"><span>前缀（可选）</span><input class="input" id="tm-create-local" type="text" maxlength="32" placeholder="留空随机生成" autocomplete="off" spellcheck="false"></label>' +
          '<label class="tm-field"><span>域名</span><select class="input" id="tm-create-domain"><option value="">默认</option></select></label>' +
          '<label class="tm-field"><span>类型</span><select class="input" id="tm-create-mode"><option value="persistent">长期邮箱</option><option value="temp">临时邮箱（到期自动清理）</option></select></label>' +
          '<label class="tm-field"><span>备注（可选）</span><input class="input" id="tm-create-label" type="text" maxlength="40" placeholder="例如：注册某站点" autocomplete="off"></label>' +
          '<p class="form-error" id="tm-create-error" role="alert" hidden></p>' +
          '<div class="tm-create-actions">' +
            '<button type="submit" class="btn btn-primary btn-sm" data-tm-action="create-mailbox">创建</button>' +
            '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="cancel-create">取消</button>' +
          '</div>' +
        '</form>' +
        '<div class="tm-mailboxes" id="tm-mailbox-list"></div>' +
      '</aside>' +
      '<section class="tm-msgs" aria-label="邮件列表">' +
        '<div class="tm-msg-head" id="tm-msg-head"></div>' +
        '<div class="tm-msg-tools" id="tm-msg-tools"></div>' +
        '<div class="tm-msg-list" id="tm-msg-list"></div>' +
      '</section>' +
      '<section class="tm-detail" id="tm-detail" aria-label="邮件内容"></section>' +
      '<div class="tm-modal" id="tm-qr-modal" hidden></div>' +
      '</div>';
  }

  function paneOf(tm) {
    if (tm.mobilePane === 'mailboxes') return 'mailboxes';
    if (tm.mobilePane === 'msgs') return tm.mailboxId ? 'msgs' : 'mailboxes';
    if (tm.mobilePane === 'detail' && tm.messageId) return 'detail';
    if (tm.messageId) return 'detail';
    if (tm.mailboxId) return 'msgs';
    return 'mailboxes';
  }

  function renderTempMail() {
    const root = $id('temp-mail-center');
    if (!root) return;
    const tm = tmState();
    const st = tm.status;
    if (!st) {
      if (tm.statusError) {
        setHtml(root, '<div class="tm-state"><div class="tm-error-box">' + I('alert-circle', 'ic-sm') +
          '<span>' + esc(tm.statusError) + '</span>' +
          '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="reload-status">重试</button></div></div>');
      } else {
        setHtml(root, '<div class="tm-state"><div class="tm-loading">' + I('loader', 'ic-sm spin') + '<span>正在读取临时邮箱配置…</span></div></div>');
      }
      return;
    }
    if (!st.configured) {
      setHtml(root, notConfiguredHtml(st));
      return;
    }
    setHtml(root, shellHtml());
    const viewEl = root.querySelector('.tm-view');
    if (viewEl) {
      viewEl.setAttribute('data-pane', paneOf(tm));
      if (viewEl.classList && typeof viewEl.classList.toggle === 'function') {
        viewEl.classList.toggle('compact', tm.density === 'compact');
      }
    }
    renderMailboxList();
    renderMsgHead();
    renderMsgTools();
    renderMsgList();
    renderDetail();
    renderQrModal();
  }

  function mailboxRowHtml(mb, active) {
    const id = idOf(mb);
    const addr = String(mb.address || '');
    const unread = Number(mb.unreadCount) || 0;
    const total = Number(mb.messageCount) || 0;
    const mode = mb.mode === 'temp' ? 'temp' : 'persistent';
    const pinned = isPinned(id);
    let badges = '<span class="tm-badge ' + mode + '">' + (mode === 'temp' ? '临时' : '长期') + '</span>';
    if (mb.expiresAt) {
      const left = Number(mb.expiresAt) - Math.floor(Date.now() / 1000);
      let label = fmtTime(mb.expiresAt) + ' 到期';
      let cls = 'tm-badge exp';
      if (left <= 0) { label = '已过期'; cls += ' expired'; }
      else if (left < 3600) { label = '剩余 ' + Math.max(1, Math.round(left / 60)) + ' 分钟'; cls += ' soon'; }
      else if (left < 86400) { label = '剩余 ' + Math.round(left / 3600) + ' 小时'; cls += ' soon'; }
      badges += '<span class="' + cls + '" title="' + esc(fmtFull(mb.expiresAt)) + '">' + esc(label) + '</span>';
    }
    return '<div class="tm-mb-item' + (pinned ? ' pinned' : '') + '">' +
      '<button type="button" class="tm-mb' + (active ? ' active' : '') + '" data-tm-action="select-mailbox" data-id="' + esc(id) + '"' + (active ? ' aria-current="true"' : '') + '>' +
      '<span class="tm-mb-top"><span class="tm-mb-addr" title="' + esc(addr) + '">' + esc(addr) + '</span>' +
      (unread ? '<span class="tm-mb-unread">' + unread + '</span>' : '') +
      '</span>' +
      (mb.label ? '<span class="tm-mb-label">' + esc(mb.label) + '</span>' : '') +
      '<span class="tm-mb-meta">' + badges + '<span class="tm-mb-count">' + total + ' 封</span></span>' +
      '</button>' +
      '<button type="button" class="tm-pin-btn' + (pinned ? ' on' : '') + '" data-tm-action="toggle-pin" data-id="' + esc(id) + '" aria-pressed="' + (pinned ? 'true' : 'false') + '" title="' + (pinned ? '取消置顶' : '置顶') + '" aria-label="' + (pinned ? '取消置顶' : '置顶') + '">' + I(pinned ? 'pin-filled' : 'pin', 'ic-sm') + '</button>' +
      '</div>';
  }

  function renderMailboxList() {
    const el = $id('tm-mailbox-list');
    if (!el) return;
    const tm = tmState();
    const searchEl = $id('tm-mailbox-search');
    if (searchEl && searchEl.value !== tm.mailboxQuery) searchEl.value = tm.mailboxQuery || '';
    const list = visibleMailboxes();
    const searching = !!String(tm.mailboxQuery || '').trim();
    let html = '';
    if (tm.mailboxesError) {
      html += '<div class="tm-error-box">' + I('alert-circle', 'ic-sm') + '<span>' + esc(tm.mailboxesError) + '</span>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="reload-mailboxes">重试</button></div>';
    }
    if (tm.mailboxesLoading && !tm.mailboxes.length) {
      html += '<div class="tm-loading">' + I('loader', 'ic-sm spin') + '<span>加载中…</span></div>';
    } else if (!tm.mailboxes.length && !tm.mailboxesError) {
      html += '<div class="tm-placeholder"><p>还没有临时邮箱</p><p class="tm-placeholder-sub">点击「新建」创建一个。</p></div>';
    } else if (!list.length && searching) {
      html += '<div class="tm-placeholder"><p>没有匹配的邮箱</p>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="clear-mailbox-search">清除搜索</button></div>';
    }
    list.forEach((mb) => {
      html += mailboxRowHtml(mb, idOf(mb) === tm.mailboxId);
    });
    setHtmlScroll(el, html);
  }

  function togglePin(id) {
    const tm = tmState();
    id = String(id || '');
    if (!id) return;
    const idx = tm.pins.indexOf(id);
    if (idx >= 0) tm.pins.splice(idx, 1); else tm.pins.push(id);
    savePins();
    renderMailboxList();
    toast(idx >= 0 ? '已取消置顶' : '已置顶', 'success', 1500);
  }

  function renderMsgHead() {
    const el = $id('tm-msg-head');
    if (!el) return;
    const tm = tmState();
    const mb = findMailbox(tm.mailboxId);
    if (!mb) { setHtml(el, ''); return; }
    if (tm.renaming && tm.renaming === idOf(mb) && el.querySelector('#tm-rename-form')) return;
    const addr = String(mb.address || '');
    const bits = [];
    if (mb.label) bits.push(mb.label);
    bits.push(mb.mode === 'temp' ? '临时邮箱' : '长期邮箱');
    if (mb.createdAt) bits.push('创建于 ' + fmtFull(mb.createdAt));
    if (mb.expiresAt) bits.push('有效期至 ' + fmtFull(mb.expiresAt));
    bits.push('共 ' + (Number(mb.messageCount) || 0) + ' 封');
    let html = '<div class="tm-mh-top">' +
      '<button type="button" class="tm-back btn btn-ghost btn-sm" data-tm-action="back-to-mailboxes" aria-label="返回邮箱列表">' + I('arrow-left', 'ic-sm') + '</button>' +
      '<strong class="tm-mh-addr" title="' + esc(addr) + '">' + esc(addr) + '</strong>' +
      '<button type="button" class="btn btn-ghost btn-sm" data-tm-action="show-qr" title="邮箱地址二维码" aria-label="显示邮箱地址二维码">' + I('qr', 'ic-sm') + '</button>' +
      '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="copy-address">' + I('copy', 'ic-sm') + '复制地址</button>' +
      '</div>' +
      '<div class="tm-mh-actions">' +
        '<button type="button" class="btn btn-ghost btn-sm" data-tm-action="refresh-mailbox">' + I('refresh', 'ic-sm') + '刷新</button>' +
        '<button type="button" class="btn btn-ghost btn-sm" data-tm-action="rename-mailbox">' + I('edit', 'ic-sm') + '备注</button>' +
        '<button type="button" class="btn btn-danger-ghost btn-sm" data-tm-action="delete-mailbox">' + I('trash', 'ic-sm') + '删除</button>' +
      '</div>' +
      '<div class="tm-mh-sub">' + esc(bits.join(' · ')) + '</div>';
    if (tm.renaming && tm.renaming === idOf(mb)) {
      html += '<form class="tm-rename" id="tm-rename-form" autocomplete="off">' +
        '<input class="input" id="tm-rename-input" type="text" maxlength="40" placeholder="备注（留空清除）" value="' + esc(mb.label || '') + '" aria-label="邮箱备注">' +
        '<button type="submit" class="btn btn-primary btn-sm">保存</button>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="rename-cancel">取消</button>' +
        '</form>';
    }
    const changed = setHtml(el, html);
    if (changed && tm.renaming && tm.renaming === idOf(mb)) {
      setTimeout(() => {
        const inp = $id('tm-rename-input');
        if (inp) { try { inp.focus(); inp.select(); } catch (e) { /* ignore */ } }
      }, 20);
    }
  }

  function renderMsgTools() {
    const el = $id('tm-msg-tools');
    if (!el) return;
    const tm = tmState();
    if (!tm.mailboxId) { setHtml(el, ''); return; }
    const f = tm.msgFilter || 'all';
    const chip = (key, label) => '<button type="button" class="tm-chip' + (f === key ? ' active' : '') +
      '" data-tm-action="filter-messages" data-filter="' + key + '" aria-pressed="' + (f === key ? 'true' : 'false') + '">' + label + '</button>';
    const densityLabel = tm.density === 'compact' ? '舒适列表' : '紧凑列表';
    const html = '<div class="tm-tools-row">' +
      '<input class="input tm-search" id="tm-msg-search" type="search" placeholder="搜索主题、发件人或验证码" aria-label="搜索邮件" autocomplete="off" spellcheck="false">' +
      '<button type="button" class="btn btn-ghost btn-sm tm-density-btn" data-tm-action="toggle-density" title="' + densityLabel + '" aria-label="' + densityLabel + '">' + I('list', 'ic-sm') + '</button>' +
      '</div>' +
      '<div class="tm-chips" role="group" aria-label="筛选邮件">' + chip('all', '全部') + chip('unread', '未读') + chip('code', '含验证码') + '</div>';
    setHtml(el, html);
    const inp = el.querySelector ? el.querySelector('#tm-msg-search') : null;
    if (inp && inp.value !== (tm.msgQuery || '') && document.activeElement !== inp) inp.value = tm.msgQuery || '';
  }

  function qrSvg(text) {
    const QR = window.XMQRCode;
    if (typeof QR !== 'function' || !text) return '';
    try {
      const qr = QR(0, 'M');
      qr.addData(text);
      qr.make();
      const n = qr.getModuleCount();
      const quiet = 4;
      const size = n + quiet * 2;
      let path = '';
      for (let r = 0; r < n; r += 1) {
        for (let c = 0; c < n; c += 1) {
          if (qr.isDark(r, c)) path += 'M' + (c + quiet) + ',' + (r + quiet) + 'h1v1h-1z';
        }
      }
      return '<svg class="tm-qr-svg" viewBox="0 0 ' + size + ' ' + size + '" shape-rendering="crispEdges" role="img" aria-label="邮箱地址二维码">' +
        '<rect width="' + size + '" height="' + size + '" fill="#fff"/>' +
        '<path fill="#10231a" d="' + path + '"/></svg>';
    } catch (e) {
      return '';
    }
  }

  function renderQrModal() {
    const el = $id('tm-qr-modal');
    if (!el) return;
    const tm = tmState();
    const addr = tm.qrOpen ? addressOf(tm.mailboxId) : '';
    if (!addr) {
      if (el.hidden !== true) el.hidden = true;
      setHtml(el, '');
      return;
    }
    const svg = qrSvg(addr);
    const body = svg ? '<div class="tm-qr-wrap">' + svg + '</div>' : '<p class="tm-qr-error">二维码生成失败：缺少二维码组件</p>';
    const html = '<div class="tm-modal-backdrop" data-tm-action="close-qr"></div>' +
      '<div class="tm-modal-card" role="dialog" aria-modal="true" aria-label="邮箱地址二维码">' +
        '<div class="tm-modal-head"><strong>邮箱地址二维码</strong>' +
        '<button type="button" class="btn btn-ghost btn-sm" data-tm-action="close-qr" aria-label="关闭">' + I('x', 'ic-sm') + '</button></div>' +
        body +
        '<div class="tm-qr-addr">' + esc(addr) + '</div>' +
        '<div class="tm-modal-actions">' +
          '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="copy-address">' + I('copy', 'ic-sm') + '复制地址</button>' +
        '</div>' +
      '</div>';
    el.hidden = false;
    setHtml(el, html);
  }

  function messageRowHtml(m, tm) {
    const id = String(m.id || '');
    const unread = !m.read_at;
    const active = tm.messageId === id;
    const code = String(m.verification_code || '');
    const attCount = Number(m.attachment_count) || 0;
    let meta = '';
    if (code) meta += '<span class="tm-code-chip" data-tm-copy-code="' + esc(code) + '" title="点击复制验证码">' + esc(code) + '</span>';
    if (attCount) meta += '<span class="tm-att-chip" title="附件">' + I('paperclip', 'ic-sm') + attCount + '</span>';
    return '<button type="button" class="tm-msg' + (unread ? ' unread' : '') + (active ? ' active' : '') + '" data-tm-action="open-message" data-id="' + esc(id) + '"' + (active ? ' aria-current="true"' : '') + '>' +
      '<span class="tm-msg-top">' + (unread ? '<span class="tm-unread-dot" aria-hidden="true"></span>' : '') +
      '<span class="tm-msg-from">' + esc(senderName(m.from_addr)) + '</span>' +
      '<span class="tm-msg-time">' + esc(fmtTime(m.received_at)) + '</span></span>' +
      '<span class="tm-msg-subject">' + esc(m.subject || '（无主题）') + '</span>' +
      (meta ? '<span class="tm-msg-meta">' + meta + '</span>' : '') +
      '</button>';
  }

  function renderMsgList() {
    const el = $id('tm-msg-list');
    if (!el) return;
    const tm = tmState();
    if (!tm.mailboxId) {
      if (tm.mailboxesLoading && !tm.mailboxesLoaded) {
        setHtml(el, '<div class="tm-loading">' + I('loader', 'ic-sm spin') + '<span>正在加载…</span></div>');
      } else {
        setHtml(el, '<div class="tm-placeholder"><p>选择或新建一个临时邮箱</p></div>');
      }
      return;
    }
    const all = tm.messages;
    const filtering = hasActiveMsgFilter();
    const list = filterMessages();
    let html = '';
    if (tm.messagesError) {
      html += '<div class="tm-error-box">' + I('alert-circle', 'ic-sm') + '<span>' + esc(tm.messagesError) + '</span>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="reload-messages">重试</button></div>';
    }
    if (tm.messagesLoaded && !tm.messagesError && all.length) {
      const totalShown = tm.total || all.length;
      const bits = ['共 ' + totalShown + ' 封', '未读 ' + (Number(tm.unreadCount) || 0), '含验证码 ' + (Number(tm.codeCount) || 0)];
      if (all.length < totalShown) bits.push('已加载 ' + all.length + ' 封');
      html += '<div class="tm-stats">' + esc(bits.join(' · ')) + '</div>';
    }
    if (tm.messagesLoading && !all.length) {
      html += '<div class="tm-loading">' + I('loader', 'ic-sm spin') + '<span>正在加载邮件…</span></div>';
    } else if (!all.length && !tm.messagesError && tm.messagesLoaded) {
      html += '<div class="tm-placeholder"><p>还没有邮件</p><p class="tm-placeholder-sub">把地址 ' + esc(addressOf(tm.mailboxId)) + ' 填到需要的地方，新邮件会自动出现在这里。</p></div>';
    } else {
      if (filtering) {
        html += '<div class="tm-filter-note"><span>已加载 ' + all.length + ' 封，筛选出 ' + list.length + ' 封</span>' +
          '<button type="button" class="btn btn-ghost btn-sm" data-tm-action="clear-msg-filter">清除筛选</button></div>';
      }
      list.forEach((m) => { if (m) html += messageRowHtml(m, tm); });
      if (filtering && !list.length) {
        html += '<div class="tm-placeholder"><p>没有匹配的邮件</p><p class="tm-placeholder-sub">搜索只覆盖已加载的邮件，可先「加载更多」再试。</p></div>';
      }
    }
    if (tm.hasMore && tm.nextBefore != null) {
      html += '<div class="tm-more"><button type="button" class="btn btn-secondary btn-sm" data-tm-action="load-more"' + (tm.loadingMore ? ' disabled' : '') + '>' +
        (tm.loadingMore ? '加载中…' : '加载更多') + '</button></div>';
    }
    setHtmlScroll(el, html);
  }

  function attachmentsHtml(d, mailboxId) {
    const atts = Array.isArray(d.attachments) ? d.attachments : [];
    if (!atts.length) return '';
    let rows = '';
    atts.forEach((a) => {
      const aid = String((a && a.id) || '');
      if (!aid) return;
      const href = '/api/temp-mail/mailboxes/' + enc(mailboxId) + '/attachments/' + enc(aid);
      rows += '<a class="tm-att" href="' + esc(href) + '" download data-tm-action="download-attachment" data-url="' + esc(href) + '" data-name="' + esc(String(a.filename || '附件')) + '">' +
        I('paperclip', 'ic-sm') +
        '<span class="tm-att-name">' + esc(a.filename || '附件') + '</span>' +
        '<span class="tm-att-size">' + esc(fmtSize(a.size || 0)) + '</span>' +
        I('download', 'ic-sm') + '</a>';
    });
    if (!rows) return '';
    return '<div class="tm-atts" aria-label="附件">' + rows + '</div>';
  }

  function detailFrameHtml(d) {
    return (d.images_loaded && d.html_images) ? d.html_images : (d.html || '');
  }

  function renderDetail() {
    const el = $id('tm-detail');
    if (!el) return;
    const tm = tmState();
    let html = '';
    let frameDoc = '';
    if (!tm.mailboxId) {
      html = '<div class="tm-empty">' + I('mail-plus') + '<p>从左侧选择一个临时邮箱</p></div>';
    } else if (!tm.messageId) {
      html = '<div class="tm-empty">' + I('mail-open') + '<p>选择一封邮件查看内容</p></div>';
    } else if (tm.detailLoading && !tm.detail) {
      html = '<div class="tm-detail-loading">' + I('loader', 'ic-sm spin') + '<span>正在加载邮件…</span></div>';
    } else if (tm.detailError && !tm.detail) {
      html = '<div class="tm-detail-error"><div class="tm-error-box">' + I('alert-circle', 'ic-sm') +
        '<span>' + esc(tm.detailError) + '</span>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="retry-detail">重试</button></div></div>';
    } else if (tm.detail) {
      const d = tm.detail;
      frameDoc = detailFrameHtml(d);
      let banner = '';
      if (d.remote_images_blocked) {
        banner = '<div class="tm-banner warn">' + I('eye-off', 'ic-sm') +
          '<span>已阻止 ' + Number(d.remote_image_count || 0) + ' 个远程资源</span>' +
          '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="show-images">显示本次图片</button>' +
          '<button type="button" class="btn btn-ghost btn-sm" data-tm-action="open-privacy-settings">图片策略</button>' +
          '</div>';
      } else if (d.images_loaded && d.has_remote_images) {
        banner = '<div class="tm-banner ok">' + I('check-circle', 'ic-sm') + '<span>已加载远程图片</span></div>';
      }
      let codeRow = '';
      if (d.verification_code) {
        codeRow = '<div class="tm-code-row"><span class="tm-code-label">验证码</span>' +
          '<code class="tm-code-val">' + esc(d.verification_code) + '</code>' +
          '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="copy-code">' + I('copy', 'ic-sm') + '复制</button></div>';
      }
      const frameSig = String(d.id || '') + ':' + frameDoc.length + ':' + (d.images_loaded ? '1' : '0') + ':' + (d.theme || '');
      html = '<div class="tm-detail-inner">' +
        '<div class="tm-detail-head">' +
          '<div class="tm-detail-title-row">' +
            '<button type="button" class="tm-back btn btn-ghost btn-sm" data-tm-action="back-to-messages" aria-label="返回邮件列表">' + I('arrow-left', 'ic-sm') + '</button>' +
            '<div class="tm-detail-subject">' + esc(d.subject || '（无主题）') + '</div>' +
          '</div>' +
          '<div class="tm-detail-meta">' +
            '<span class="tm-detail-from" title="' + esc(d.from_addr || '') + '">' + esc(senderName(d.from_addr)) + '</span>' +
            '<span>' + esc(fmtFull(d.received_at)) + '</span>' +
            (d.size ? '<span>' + esc(fmtSize(d.size)) + '</span>' : '') +
          '</div>' +
          codeRow +
        '</div>' +
        banner +
        attachmentsHtml(d, tm.mailboxId) +
        '<div class="tm-detail-body"><iframe class="email-frame tm-email-frame" data-tm-frame="' + esc(frameSig) + '" sandbox="allow-popups allow-popups-to-escape-sandbox allow-downloads" referrerpolicy="no-referrer" title="邮件正文"></iframe></div>' +
        '</div>';
    } else {
      html = '<div class="tm-detail-loading">' + I('loader', 'ic-sm spin') + '<span>正在加载邮件…</span></div>';
    }
    const changed = setHtml(el, html);
    if (changed && frameDoc) {
      const frame = el.querySelector('iframe.tm-email-frame');
      if (frame) frame.srcdoc = applyThemeVariant(frameDoc);
    }
  }

  /* ---------- 动作 ---------- */

  function selectMailbox(id, opts) {
    opts = opts || {};
    const tm = tmState();
    id = String(id || '');
    if (!id) return;
    const same = tm.mailboxId === id;
    if (same && !opts.force) {
      // 移动端：从邮件面板返回邮箱列表后，再点当前邮箱要回到邮件列表
      if (tm.mobilePane !== 'msgs') {
        tm.mobilePane = 'msgs';
        renderTempMail();
      }
      return;
    }
    tm.listEpoch += 1;
    if (!same) {
      tm.messageId = '';
      tm.detail = null;
      tm.detailError = '';
      tm.detailLoading = false;
      tm.imagesFor = '';
      tm.codeCount = 0;
      tm.messages = [];
      tm.messagesLoaded = false;
      tm.messagesMailbox = '';
      tm.hasMore = false;
      tm.nextBefore = null;
      tm.messagesError = '';
      tm.msgQuery = '';
      tm.msgFilter = 'all';
      tm.qrOpen = false;
      tm.renaming = '';
      tm.seq++;
      tm.detailSeq++;
    }
    tm.mailboxId = id;
    tm.qrOpen = false;
    tm.mobilePane = 'msgs';
    renderTempMail();
    renderTempMailHeader();
    if (XM.syncUrlState) XM.syncUrlState();
    fetchMessages(id, { silent: !!opts.silent });
  }

  function openMessage(id) {
    const tm = tmState();
    id = String(id || '');
    if (!id || !tm.mailboxId) return;
    tm.mobilePane = 'detail';
    if (tm.messageId === id && tm.detail && !tm.detailError) { renderTempMail(); return; }
    if (tm.messageId !== id) tm.imagesFor = '';
    tm.messageId = id;
    tm.detail = null;
    tm.detailError = '';
    tm.detailLoading = true;
    renderTempMail();
    if (XM.syncUrlState) XM.syncUrlState();
    fetchDetail(tm.mailboxId, id, { images: tm.imagesFor === id });
  }

  function toggleCreateForm(show) {
    const tm = tmState();
    const form = $id('tm-create-form');
    const next = show === undefined ? !tm.creating : !!show;
    tm.creating = next;
    if (form) form.hidden = !next;
    if (next) {
      setTimeout(() => {
        const inp = $id('tm-create-local');
        if (inp) { try { inp.focus(); } catch (e) { /* ignore */ } }
      }, 20);
    }
  }

  function applyDomains(list) {
    const tm = tmState();
    tm.domains = Array.isArray(list) ? list.filter((d) => typeof d === 'string' && d) : [];
    const sel = $id('tm-create-domain');
    if (sel) {
      const current = sel.value || '';
      let opts = '<option value="">默认</option>';
      tm.domains.forEach((d) => { opts += '<option value="' + esc(d) + '">' + esc(d) + '</option>'; });
      sel.innerHTML = opts;
      if (current && tm.domains.indexOf(current) >= 0) sel.value = current;
    }
  }

  function showCreateError(msg) {
    const el = $id('tm-create-error');
    if (!el) return;
    el.textContent = String(msg || '');
    el.hidden = !msg;
  }

  function resetCreateForm() {
    ['tm-create-local', 'tm-create-label'].forEach((id) => { const el = $id(id); if (el) el.value = ''; });
    const modeEl = $id('tm-create-mode');
    if (modeEl) modeEl.value = 'persistent';
    const domEl = $id('tm-create-domain');
    if (domEl) domEl.value = '';
    showCreateError('');
  }

  async function createMailbox() {
    const tm = tmState();
    if (tm.createBusy) return;
    const localEl = $id('tm-create-local');
    const domEl = $id('tm-create-domain');
    const modeEl = $id('tm-create-mode');
    const labelEl = $id('tm-create-label');
    const local = ((localEl && localEl.value) || '').trim().toLowerCase();
    const domain = (domEl && domEl.value) || '';
    const mode = (modeEl && modeEl.value) || 'persistent';
    const label = ((labelEl && labelEl.value) || '').trim();
    const body = { mode };
    if (local) body.local_part = local;
    if (domain) body.domain = domain;
    if (label) body.label = label.slice(0, 40);
    tm.createBusy = true;
    showCreateError('');
    const btn = document.querySelector('#tm-create-form [data-tm-action="create-mailbox"]');
    if (btn) btn.disabled = true;
    try {
      const created = await XM.api('/api/temp-mail/mailboxes', { method: 'POST', body, timeout: 30000 });
      tm.createBusy = false;
      tm.listEpoch += 1;
      if (btn) btn.disabled = false;
      tm.creating = false;
      const form = $id('tm-create-form');
      if (form) form.hidden = true;
      resetCreateForm();
      await fetchMailboxes();
      const newId = String((created && (created.id || created.mailboxId)) || '');
      if (newId) {
        tm.mailboxId = '';
        selectMailbox(newId);
      } else {
        renderTempMail();
      }
      toast('已创建 ' + ((created && created.address) || '临时邮箱'), 'success', 2400);
    } catch (e) {
      tm.createBusy = false;
      if (btn) btn.disabled = false;
      if (e && e.status === 401) return;
      showCreateError((e && e.message) || '创建临时邮箱失败');
    }
  }

  async function saveRename() {
    const tm = tmState();
    if (tm.renameBusy) return;
    const input = $id('tm-rename-input');
    const id = tm.renaming;
    if (!input || !id) return;
    const label = String(input.value || '').trim().slice(0, 40);
    tm.renameBusy = true;
    const form = $id('tm-rename-form');
    const btn = form && form.querySelector ? form.querySelector('button[type="submit"]') : null;
    if (btn) btn.disabled = true;
    try {
      await XM.api('/api/temp-mail/mailboxes/' + enc(id), { method: 'PATCH', body: { label }, timeout: 30000 });
      tm.renameBusy = false;
      tm.listEpoch += 1;
      tm.renaming = '';
      await fetchMailboxes();
      renderTempMail();
      renderTempMailHeader();
      toast(label ? '备注已保存' : '备注已清除', 'success', 1800);
    } catch (e) {
      tm.renameBusy = false;
      if (btn) btn.disabled = false;
      if (e && e.status === 401) return;
      toast((e && e.message) || '保存备注失败', 'error', 3000);
    }
  }

  async function deleteMailbox() {
    const tm = tmState();
    if (tm.deleteBusy) return;
    const id = tm.mailboxId;
    const mb = findMailbox(id);
    if (!id || !mb) return;
    tm.deleteBusy = true;
    try {
      const ok = await XM.confirmDialog({
        title: '删除临时邮箱',
        message: '确认删除 ' + (mb.address || '该邮箱') + '？该邮箱及其全部邮件将被永久删除。',
        confirmText: '删除',
        danger: true,
      });
      if (!ok) return;
      const order = visibleMailboxes().map(idOf);
      const idx = order.indexOf(id);
      try {
        await XM.api('/api/temp-mail/mailboxes/' + enc(id), { method: 'DELETE', timeout: 30000 });
      } catch (e) {
        if (e && e.status === 401) return;
        toast((e && e.message) || '删除失败', 'error', 3000);
        return;
      }
      tm.listEpoch += 1;
      toast('已删除临时邮箱', 'success', 2000);
      const pinIdx = tm.pins.indexOf(id);
      if (pinIdx >= 0) { tm.pins.splice(pinIdx, 1); savePins(); }
      tm.mailboxId = '';
      tm.messageId = '';
      tm.detail = null;
      tm.detailError = '';
      tm.detailLoading = false;
      tm.imagesFor = '';
      tm.codeCount = 0;
      tm.messages = [];
      tm.messagesLoaded = false;
      tm.messagesMailbox = '';
      tm.hasMore = false;
      tm.nextBefore = null;
      tm.messagesError = '';
      tm.qrOpen = false;
      tm.renaming = '';
      tm.seq++;
      tm.detailSeq++;
      await fetchMailboxes();
      // 删除后自动选中下一个（原位置优先，其次前一个）；列表被筛空时退回全部邮箱，没有其它邮箱时回到空态
      let list = visibleMailboxes();
      if (!list.length) list = orderedMailboxes();
      let nextId = '';
      if (list.length) {
        const pick = list[Math.min(Math.max(idx, 0), list.length - 1)];
        nextId = idOf(pick);
      }
      if (nextId) {
        selectMailbox(nextId, { force: true });
        return;
      }
      tm.mobilePane = 'mailboxes';
      renderTempMail();
      renderTempMailHeader();
      if (XM.syncUrlState) XM.syncUrlState();
    } finally {
      tm.deleteBusy = false;
    }
  }

  function handleAction(action, el) {
    const tm = tmState();
    if (action === 'open-settings') { if (XM.openSettings) XM.openSettings('temp-mail'); return; }
    if (action === 'reload-status') { fetchStatus().then(() => { renderTempMail(); renderTempMailHeader(); }); return; }
    if (action === 'reload-mailboxes') { fetchMailboxes().then(() => renderTempMail()); return; }
    if (action === 'reload-messages') { fetchMessages(tm.mailboxId, {}); return; }
    if (action === 'select-mailbox') { selectMailbox(el.dataset.id || ''); return; }
    if (action === 'open-message') { openMessage(el.dataset.id || ''); return; }
    if (action === 'copy-address') {
      const addr = addressOf(tm.mailboxId);
      if (addr) XM.copyText(addr, '临时邮箱地址已复制');
      return;
    }
    if (action === 'copy-code') {
      const code = tm.detail && tm.detail.verification_code;
      if (code) XM.copyText(code, '验证码已复制');
      return;
    }
    if (action === 'show-images') {
      if (tm.mailboxId && tm.messageId) fetchDetail(tm.mailboxId, tm.messageId, { images: true, keep: true });
      return;
    }
    if (action === 'download-attachment') { downloadAttachment(el); return; }
    if (action === 'open-privacy-settings') { if (XM.openSettings) XM.openSettings('appearance'); return; }
    if (action === 'refresh-mailbox') { refreshTempMail(); return; }
    if (action === 'show-qr') { openQr(); return; }
    if (action === 'close-qr') { closeQr(); return; }
    if (action === 'toggle-pin') {
      const id = el && el.dataset ? el.dataset.id || '' : '';
      togglePin(id);
      restoreFocus('[data-tm-action="toggle-pin"][data-id="' + cssAttr(id) + '"]');
      return;
    }
    if (action === 'toggle-density') {
      tm.density = tm.density === 'compact' ? 'cozy' : 'compact';
      storageSet(STORE_DENSITY, tm.density);
      renderTempMail();
      restoreFocus('[data-tm-action="toggle-density"]');
      return;
    }
    if (action === 'filter-messages') {
      const f = String((el && el.dataset && el.dataset.filter) || 'all');
      tm.msgFilter = (f === 'unread' || f === 'code') ? f : 'all';
      renderMsgTools();
      renderMsgList();
      restoreFocus('[data-tm-action="filter-messages"][data-filter="' + cssAttr(tm.msgFilter) + '"]');
      return;
    }
    if (action === 'clear-msg-filter') {
      tm.msgQuery = '';
      tm.msgFilter = 'all';
      const inp = $id('tm-msg-search');
      if (inp) inp.value = '';
      renderMsgTools();
      renderMsgList();
      return;
    }
    if (action === 'clear-mailbox-search') {
      tm.mailboxQuery = '';
      renderMailboxList();
      return;
    }
    if (action === 'rename-mailbox') {
      tm.renaming = tm.mailboxId;
      renderMsgHead();
      return;
    }
    if (action === 'rename-cancel') { tm.renaming = ''; renderMsgHead(); return; }
    if (action === 'delete-mailbox') { deleteMailbox(); return; }
    if (action === 'load-more') {
      if (tm.mailboxId && tm.hasMore && tm.nextBefore != null && !tm.loadingMore) fetchMessages(tm.mailboxId, { append: true });
      return;
    }
    if (action === 'retry-detail') {
      if (tm.mailboxId && tm.messageId) fetchDetail(tm.mailboxId, tm.messageId, { images: tm.imagesFor === tm.messageId });
      return;
    }
    if (action === 'toggle-create') { toggleCreateForm(); return; }
    if (action === 'cancel-create') { tm.creating = false; const f = $id('tm-create-form'); if (f) f.hidden = true; resetCreateForm(); return; }
    if (action === 'back-to-mailboxes') { tm.mobilePane = 'mailboxes'; renderTempMail(); return; }
    if (action === 'back-to-messages') { tm.mobilePane = 'msgs'; renderTempMail(); return; }
  }

  function openQr() {
    const tm = tmState();
    tm.qrOpen = true;
    renderQrModal();
    try {
      const el = $id('tm-qr-modal');
      const btn = el && el.querySelector ? el.querySelector('button[data-tm-action="close-qr"]') : null;
      if (btn && btn.focus) btn.focus();
    } catch (e) { /* ignore */ }
  }

  function closeQr() {
    const tm = tmState();
    if (!tm.qrOpen) return false;
    tm.qrOpen = false;
    renderQrModal();
    try {
      const el = $id('tm-msg-head');
      const btn = el && el.querySelector ? el.querySelector('[data-tm-action="show-qr"]') : null;
      if (btn && btn.focus) btn.focus();
    } catch (e) { /* ignore */ }
    return true;
  }

  // 附件下载：先 fetch 判断状态（404/410/413 等以 JSON error 提示），成功后再触发浏览器下载
  async function downloadAttachment(el) {
    const url = (el && el.dataset && el.dataset.url) || '';
    const name = (el && el.dataset && el.dataset.name) || '附件';
    if (!url) return;
    let ctrl = null;
    let timer = 0;
    try {
      if (typeof AbortController === 'function') ctrl = new AbortController();
      if (ctrl) timer = setTimeout(() => { try { ctrl.abort(); } catch (e) { /* ignore */ } }, 60000);
    } catch (e) { ctrl = null; }
    try {
      const resp = await fetch(url, { credentials: 'same-origin', signal: ctrl ? ctrl.signal : undefined });
      if (!resp || !resp.ok) {
        let msg = '下载附件失败' + (resp && resp.status ? '（' + resp.status + '）' : '');
        try {
          const data = await resp.json();
          if (data && data.error) msg = String(data.error);
        } catch (e) { /* ignore */ }
        toast(msg, 'error', 4000);
        return;
      }
      if (typeof URL === 'undefined' || !URL.createObjectURL || typeof resp.blob !== 'function') {
        if (typeof window !== 'undefined' && window.location) window.location.href = url;
        return;
      }
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = objUrl;
      a.download = name;
      if (document.body && document.body.appendChild) document.body.appendChild(a);
      a.click();
      if (a.parentNode && a.parentNode.removeChild) a.parentNode.removeChild(a);
      setTimeout(() => { try { URL.revokeObjectURL(objUrl); } catch (e) { /* ignore */ } }, 30000);
    } catch (e) {
      if (e && e.name === 'AbortError') toast('下载超时，请重试', 'error', 3500);
      else toast((e && e.message) || '下载附件失败', 'error', 3500);
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  function onTempClick(e) {
    const t = e && e.target;
    if (!t || !t.closest) return;
    const codeEl = t.closest('[data-tm-copy-code]');
    if (codeEl) {
      // 列表里的验证码点一下直接复制，不打开邮件
      if (e.preventDefault) e.preventDefault();
      if (e.stopPropagation) e.stopPropagation();
      const code = (codeEl.getAttribute && codeEl.getAttribute('data-tm-copy-code')) || '';
      if (code) XM.copyText(String(code), '验证码已复制');
      return;
    }
    const el = t.closest('[data-tm-action]');
    if (!el) return;
    const action = el.dataset.tmAction || '';
    if (!action) return;
    if (action === 'create-mailbox') {
      // 交给表单 submit 统一处理；不能在这里 preventDefault，否则会取消 submit 默认行为
      return;
    }
    if (action === 'download-attachment') {
      // 自己 fetch 判断状态，失败时用 toast 提示而不是把 JSON 当附件下载
      if (e.preventDefault) e.preventDefault();
      downloadAttachment(el);
      return;
    }
    handleAction(action, el);
  }

  function onTempInput(e) {
    const t = e && e.target;
    if (!t || !t.id) return;
    const tm = tmState();
    if (t.id === 'tm-mailbox-search') {
      tm.mailboxQuery = String(t.value || '');
      renderMailboxList();
      return;
    }
    if (t.id === 'tm-msg-search') {
      tm.msgQuery = String(t.value || '');
      renderMsgList();
    }
  }

  function onTempKeydown(e) {
    if (!e || S.view !== 'temp-mail') return;
    if (e.defaultPrevented) return;
    if (e.key === 'Enter' || e.key === ' ') {
      // 键盘操作验证码 chip 等价于点击（复制，不打开邮件）
      const t = e.target;
      const codeEl = t && t.closest ? t.closest('[data-tm-copy-code]') : null;
      if (codeEl) {
        if (e.preventDefault) e.preventDefault();
        if (e.stopPropagation) e.stopPropagation();
        const code = (codeEl.getAttribute && codeEl.getAttribute('data-tm-copy-code')) || '';
        if (code) XM.copyText(String(code), '验证码已复制');
      }
      return;
    }
    if (e.key !== 'Escape') return;
    const tm = tmState();
    if (tm.qrOpen) {
      if (e.preventDefault) e.preventDefault();
      closeQr();
      return;
    }
    if (tm.renaming) {
      if (e.preventDefault) e.preventDefault();
      tm.renaming = '';
      renderMsgHead();
      return;
    }
    if (tm.creating) {
      if (e.preventDefault) e.preventDefault();
      tm.creating = false;
      const f = $id('tm-create-form');
      if (f) f.hidden = true;
      resetCreateForm();
    }
  }

  function onTempSubmit(e) {
    const form = e && e.target;
    if (!form || !form.id) return;
    if (form.id === 'tm-create-form') { e.preventDefault(); createMailbox(); return; }
    if (form.id === 'tm-rename-form') { e.preventDefault(); saveRename(); }
  }

  function bindTempMail() {
    const root = $id('temp-mail-center');
    if (!root || root.__tmBound) return;
    root.__tmBound = true;
    root.addEventListener('click', onTempClick);
    root.addEventListener('submit', onTempSubmit);
    root.addEventListener('input', onTempInput);
    root.addEventListener('keydown', onTempKeydown);
    // Esc 关闭二维码弹窗：焦点可能在页面任意位置，挂在 document 上更稳
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('keydown', onTempKeydown);
    }
  }

  /* ---------- URL 状态 ---------- */

  function readTempUrl(p) {
    const tm = tmState();
    const mb = (p.get('tmbox') || '').trim();
    const msg = (p.get('tmsg') || '').trim();
    const nextMb = ID_RE.test(mb) ? mb : '';
    const nextMsg = ID_RE.test(msg) ? msg : '';
    if (tm.mailboxId !== nextMb) { tm.messages = []; tm.messagesLoaded = false; tm.messagesMailbox = ''; tm.hasMore = false; tm.nextBefore = null; }
    if (tm.messageId !== nextMsg) { tm.detail = null; tm.detailError = ''; tm.detailLoading = false; tm.imagesFor = ''; }
    tm.mailboxId = nextMb;
    tm.messageId = nextMsg;
    tm.mobilePane = '';
  }

  function writeTempUrl(p) {
    const tm = tmState();
    if (tm.mailboxId) p.set('tmbox', tm.mailboxId);
    if (tm.messageId) p.set('tmsg', tm.messageId);
  }

  /* ---------- 设置页 ---------- */

  const setState = { status: null, error: '', loading: false, testing: false };

  function settingsStatusPill(s) {
    if (s.configured) return '<span class="pill-status ok">已配置</span>';
    return '<span class="pill-status">未配置</span>';
  }

  function renderSettingsPane() {
    const s = setState.status;
    if (!s) {
      if (setState.error) {
        return '<div class="settings-pane"><h4>临时邮箱</h4>' +
          '<div class="callout warn" style="margin-top:12px">' + I('alert-circle') + '<div>' + esc(setState.error) + '</div></div>' +
          '<div class="settings-actions-row"><button type="button" class="btn btn-secondary btn-sm" data-settings-action="tm-settings-reload">' + I('rotate-ccw', 'ic-sm') + '重试</button></div></div>';
      }
      return '<div class="settings-pane"><h4>临时邮箱</h4><p class="lead">正在读取临时邮箱配置…</p>' +
        '<div class="reader-loading" style="padding:6px 0"><div class="skel skel-line"></div><div class="skel skel-line" style="width:70%"></div></div></div>';
    }
    const baseLocked = !!s.api_base_from_env;
    const pwLocked = !!s.password_from_env;
    const pwPill = pwLocked
      ? '<span class="pill-status ok">由环境变量提供</span>'
      : (s.has_password ? '<span class="pill-status ok">已保存</span>' : '<span class="pill-status">未设置</span>');
    return '<div class="settings-pane">' +
      '<h4>临时邮箱 ' + settingsStatusPill(s) + '</h4>' +
      '<p class="lead">临时邮箱来自 Cloudflare 上的 temp-mail 服务，用来接收一次性邮件与验证码。X-Mail 由服务端代理访问上游接口，访问密码与令牌只保存在这台服务器上，不会发送到浏览器。</p>' +
      '<div class="settings-oauth-section">' +
        '<h5>' + I('server', 'ic-sm') + ' 接口地址</h5>' +
        '<p class="help">默认使用 ' + esc(s.default_api_base || '') + '。只有自建同款服务时才需要修改，必须是 HTTPS 443 地址。</p>' +
        '<div class="form-grid-2">' +
          '<label class="field-stack"><span>接口地址</span><input class="input" id="tm-settings-base" type="text" placeholder="' + esc(s.default_api_base || '') + '" value="' + esc(s.api_base || '') + '" autocomplete="off" spellcheck="false"' + (baseLocked ? ' disabled' : '') + '></label>' +
        '</div>' +
        (s.api_base_error ? '<p class="form-error" role="alert">' + esc(s.api_base_error) + '</p>' : '') +
        (baseLocked ? '<p class="help">接口地址由环境变量 XMAIL_TEMPMAIL_API_BASE 指定，此处不可修改。</p>' : '') +
      '</div>' +
      '<div class="settings-oauth-section">' +
        '<h5>' + I('key', 'ic-sm') + ' 访问密码 ' + pwPill + '</h5>' +
        '<p class="help">在 temp-mail 站点登录时使用的访问密码。密码使用 AES-256-GCM 加密保存在本机数据库，保存后不再回显。</p>' +
        '<div class="form-grid-2">' +
          '<label class="field-stack"><span>访问密码</span><input class="input" id="tm-settings-password" type="password" placeholder="' + (s.has_password ? '已保存 · 留空则保持不变' : '填写临时邮箱访问密码') + '" value="" autocomplete="new-password"' + (pwLocked ? ' disabled' : '') + '></label>' +
        '</div>' +
        (pwLocked ? '<p class="help">访问密码由环境变量 XMAIL_TEMPMAIL_PASSWORD 提供，此处不可修改。</p>' : '') +
        (s.has_password && !pwLocked ? '<div class="settings-actions-row" style="justify-content:flex-start;margin-top:8px"><label class="check-line"><input type="checkbox" id="tm-settings-clear-password"> 清除已保存的访问密码</label></div>' : '') +
      '</div>' +
      '<div class="settings-actions-row">' +
        '<button type="button" class="btn btn-primary btn-sm" data-settings-action="tm-settings-save">保存</button>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="tm-settings-test">测试连接</button>' +
        '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="tm-settings-reload">' + I('rotate-ccw', 'ic-sm') + '重新读取</button>' +
      '</div>' +
      '<div class="callout info">' + I('shield') + '<div>「测试连接」会用保存的访问密码向上游登录一次，验证密码与连通性；多次失败会被上游限流一段时间。</div></div>' +
      '</div>';
  }

  function resetTempStateAfterSettings() {
    const tm = tmState();
    tm.listEpoch += 1;
    tm.status = null;
    tm.statusError = '';
    tm.domains = [];
    tm.mailboxes = [];
    tm.mailboxesLoaded = false;
    tm.mailboxesError = '';
    tm.mailboxesLoading = false;
    tm.mailboxId = '';
    tm.messages = [];
    tm.messagesLoaded = false;
    tm.messagesMailbox = '';
    tm.messagesError = '';
    tm.hasMore = false;
    tm.nextBefore = null;
    tm.total = 0;
    tm.unreadCount = 0;
    tm.codeCount = 0;
    tm.messageId = '';
    tm.detail = null;
    tm.detailError = '';
    tm.detailLoading = false;
    tm.imagesFor = '';
    tm.creating = false;
    tm.renaming = '';
    tm.qrOpen = false;
    tm.mobilePane = '';
    tm.loadingMore = false;
    tm.pollFailures = 0;
    tm.pollBackoffUntil = 0;
    tm.seq++;
    tm.detailSeq++;
  }

  async function loadTempSettings() {
    setState.status = null;
    setState.error = '';
    if (XM.refreshSettingsTab) XM.refreshSettingsTab('temp-mail');
    try {
      const res = await XM.api('/api/temp-mail/status');
      setState.status = res || null;
      setState.error = '';
    } catch (e) {
      if (e && e.status === 401) return;
      setState.error = (e && e.message) || '读取临时邮箱配置失败';
    }
    if (XM.refreshSettingsTab) XM.refreshSettingsTab('temp-mail');
  }

  async function saveTempSettings(btn, opts) {
    opts = opts || {};
    const s = setState.status || {};
    const body = {};
    const baseEl = $id('tm-settings-base');
    if (baseEl && !baseEl.disabled) {
      const v = baseEl.value.trim();
      if (v !== String(s.api_base || '')) body.api_base = v;
    }
    const pwEl = $id('tm-settings-password');
    if (pwEl && !pwEl.disabled && pwEl.value) body.password = pwEl.value;
    const clearEl = $id('tm-settings-clear-password');
    if (clearEl && clearEl.checked && !clearEl.disabled) body.clear_password = true;
    if (!Object.keys(body).length) {
      if (!opts.silent) toast('没有需要保存的修改', 'info', 2000);
      return s;
    }
    if (btn) btn.disabled = true;
    try {
      const res = await XM.api('/api/temp-mail/settings', { method: 'PUT', body });
      setState.status = res || null;
      setState.error = '';
      resetTempStateAfterSettings();
      if (!opts.silent) toast('临时邮箱设置已保存', 'success', 2200);
      if (XM.refreshSettingsTab) XM.refreshSettingsTab('temp-mail');
      if (S.view === 'temp-mail') loadTempMail({});
      return res;
    } catch (e) {
      if (e && e.status === 401) return null;
      // 保存失败保留表单里已填的内容（不重读设置把输入冲掉）
      toast((e && e.message) || '保存临时邮箱设置失败', 'error', 3500);
      return null;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function testTempSettings(btn) {
    if (setState.testing) return;
    const saved = await saveTempSettings(btn, { silent: true });
    if (!saved) return;
    setState.testing = true;
    if (btn) btn.disabled = true;
    try {
      const res = await XM.api('/api/temp-mail/test', { method: 'POST' });
      toast('连接成功：已登录临时邮箱服务（' + (Number(res && res.mailbox_count) || 0) + ' 个邮箱）', 'success', 3200);
    } catch (e) {
      if (e && e.status === 401) return;
      toast((e && e.message) || '测试连接失败', 'error', 4000);
    } finally {
      setState.testing = false;
      if (btn) btn.disabled = false;
    }
  }

  /* ---------- 注册 ---------- */

  if (XM.views && typeof XM.views.register === 'function') {
    XM.views.register({
      key: 'temp-mail',
      label: '临时邮箱',
      icon: 'mail-plus',
      order: 55,
      feature: 'temp_mail',
      sidebar: { group: 'main', order: 55, showCount: false },
      layout: { modeClass: '', appClass: 'temp-mail-mode', containerId: 'temp-mail-center', ariaLabel: '临时邮箱' },
      caps: { listLoad: false, readerPane: 'hidden', listChrome: false, keyboardMail: false, accountFilterKeep: false },
      hooks: {
        load: (opts) => loadTempMail(opts),
        renderHeader: () => renderTempMailHeader(),
        render: () => renderTempMail(),
        bind: () => bindTempMail(),
        readUrl: (p) => readTempUrl(p),
        writeUrl: (p) => writeTempUrl(p),
        onExit: () => { stopPolling(); tmState().qrOpen = false; },
        onSync: () => refreshTempMail(),
        syncLabel: () => '刷新临时邮箱',
      },
    });
  }

  if (XM.settingsTabs && typeof XM.settingsTabs.register === 'function') {
    XM.settingsTabs.register({
      key: 'temp-mail',
      label: '临时邮箱',
      icon: 'mail-plus',
      order: 45,
      feature: 'temp_mail',
      render: () => renderSettingsPane(),
      load: () => loadTempSettings(),
      onAction: (action, btn) => {
        if (action === 'tm-settings-reload') { loadTempSettings(); return true; }
        if (action === 'tm-settings-save') { saveTempSettings(btn); return true; }
        if (action === 'tm-settings-test') { testTempSettings(btn); return true; }
        return false;
      },
    });
  }

  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) return;
      if (S.view !== 'temp-mail') return;
      const tm = tmState();
      if (!tm.status || !tm.status.configured) return;
      tm.pollBackoffUntil = 0;
      refreshTempMail();
    });
  }

  if (XM.events && typeof XM.events.on === 'function') {
    XM.events.on('theme:changed', () => {
      if (S.view !== 'temp-mail') return;
      const tm = tmState();
      if (tm.mailboxId && tm.messageId && tm.detail) {
        fetchDetail(tm.mailboxId, tm.messageId, { silent: true, images: tm.imagesFor === tm.messageId });
      }
    });
    XM.events.on('capabilities:changed', () => {
      if (S.view === 'temp-mail' && XM.featureEnabled && !XM.featureEnabled('temp_mail')) {
        if (XM.openView) XM.openView('inbox');
      }
    });
  }

  // 认证失效 / 退出登录时清掉临时邮箱状态（不重新创建 S.tempMail）
  function reset() {
    if (S.tempMail && S.tempMail.pollTimer) {
      try { clearInterval(S.tempMail.pollTimer); } catch (e) { /* ignore */ }
    }
    S.tempMail = null;
  }

  XM.TempMail = {
    state: tmState,
    render: renderTempMail,
    load: loadTempMail,
    selectMailbox,
    stopPolling,
    refresh: refreshTempMail,
    handleAction,
    poll: pollTick,
    closeQr,
    reset,
  };
})();
