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

  const ID_RE = /^[A-Za-z0-9_-]{1,64}$/;
  const POLL_MS = 10000;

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
        domainsLoaded: false,
        domainsError: '',
        renaming: '',
        mobilePane: '',
        seq: 0,
        detailSeq: 0,
        pollTimer: 0,
        pollBusy: false,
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
      if (mb && String(mb.id) === key) return mb;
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

  /* ---------- 小工具 ---------- */

  function setHtml(el, html) {
    if (!el) return false;
    const next = String(html == null ? '' : html);
    if (el.__tmHtml === next) return false;
    el.__tmHtml = next;
    el.innerHTML = next;
    return true;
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
    tm.mailboxesLoading = true;
    try {
      // 走聚合接口 /api/temp-mail/sync：不带 mailbox_id 时只取邮箱列表（active 为 null）
      const res = await XM.api('/api/temp-mail/sync?limit=50');
      applyMailboxes(res && res.mailboxes);
    } catch (e) {
      if (e && e.status === 401) return;
      tm.mailboxesError = (e && e.message) || '加载临时邮箱失败';
    } finally {
      tm.mailboxesLoading = false;
    }
  }

  function applyMessagesPage(mailboxId, res, append) {
    const tm = tmState();
    const list = res && Array.isArray(res.messages) ? res.messages : [];
    tm.messages = append ? tm.messages.concat(list) : list;
    tm.messagesMailbox = mailboxId;
    tm.total = Number(res && res.total) || 0;
    tm.unreadCount = Number(res && res.unread_count) || 0;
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

  async function fetchMessages(mailboxId, opts) {
    opts = opts || {};
    const tm = tmState();
    if (!mailboxId) return;
    const seq = ++tm.seq;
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
      const res = await XM.api('/api/temp-mail/sync?' + params.toString());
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
      res = await XM.api('/api/temp-mail/bootstrap?' + qs.toString());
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
    const loaded = tm.messagesMailbox === mailboxId ? tm.messages.length : 0;
    const qs = new URLSearchParams();
    qs.set('limit', String(Math.min(200, Math.max(50, loaded))));
    if (mailboxId) qs.set('mailbox_id', mailboxId);
    try {
      const res = await XM.api('/api/temp-mail/sync?' + qs.toString());
      if (!res || !Array.isArray(res.mailboxes)) {
        tm.mailboxesError = '临时邮箱返回异常响应';
        return null;
      }
      applyMailboxes(res.mailboxes);
      return res;
    } catch (e) {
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

  async function fetchDetail(mailboxId, messageId, opts) {
    opts = opts || {};
    const tm = tmState();
    if (!mailboxId || !messageId) return;
    const seq = ++tm.detailSeq;
    tm.detailError = '';
    if (!opts.silent) {
      tm.detailLoading = true;
      tm.detail = null;
      renderDetail();
    }
    try {
      const theme = (XM.effectiveTheme && XM.effectiveTheme()) || 'light';
      const qs = new URLSearchParams();
      qs.set('theme', theme === 'dark' ? 'dark' : 'light');
      if (opts.images) qs.set('images', '1');
      const d = await XM.api('/api/temp-mail/mailboxes/' + enc(mailboxId) + '/messages/' + enc(messageId) + '?' + qs.toString());
      if (seq !== tm.detailSeq) return;
      if (S.view !== 'temp-mail') return;
      if (tm.mailboxId !== mailboxId || tm.messageId !== messageId) return;
      tm.detail = d || null;
      tm.detailLoading = false;
      tm.detailError = '';
      renderTempMail();
      if (!opts.silent) maybeMarkRead(mailboxId, messageId, d);
    } catch (e) {
      if (seq !== tm.detailSeq) return;
      if (e && e.status === 401) return;
      if (opts.silent) return;
      tm.detailLoading = false;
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
      boot = await bootstrapTempMail(tm.mailboxId || '');
      if (boot) {
        if (Array.isArray(boot.domains)) applyDomains(boot.domains);
        applyMailboxes(boot.mailboxes);
      }
    }
    if (!tm.mailboxesLoaded) {
      renderTempMail();
      renderTempMailHeader();
      return false;
    }
    if (!tm.mailboxId || !findMailbox(tm.mailboxId)) {
      const first = tm.mailboxes.length ? String(tm.mailboxes[0].id) : '';
      if (tm.mailboxId !== first) {
        tm.messageId = '';
        tm.detail = null;
        tm.detailError = '';
        tm.detailLoading = false;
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
        await fetchDetail(tm.mailboxId, tm.messageId, { silent: !!opts.silent });
      }
    }
    renderTempMail();
    renderTempMailHeader();
    if (XM.syncUrlState) XM.syncUrlState();
    return true;
  }

  function renderTempMailHeader() {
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

  async function pollTick() {
    const tm = tmState();
    if (S.view !== 'temp-mail') { stopPolling(); return; }
    if (!tm.status || !tm.status.configured) return;
    if (tm.pollBusy) return;
    if (document.hidden) return;
    if (tm.creating || tm.renaming || S.modalType) return;
    tm.pollBusy = true;
    try {
      // 一次 /api/temp-mail/sync 同时拿邮箱列表与当前邮箱邮件
      const res = await syncTempMail(tm.mailboxId || '');
      if (res && tm.mailboxId && findMailbox(tm.mailboxId)) {
        if (!applySyncActive(res)) {
          await fetchMessages(tm.mailboxId, { silent: true });
        }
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
        '<div class="tm-msg-list" id="tm-msg-list"></div>' +
      '</section>' +
      '<section class="tm-detail" id="tm-detail" aria-label="邮件内容"></section>' +
      '</div>';
  }

  function paneOf(tm) {
    if (tm.mobilePane === 'mailboxes') return 'mailboxes';
    if (tm.mobilePane === 'msgs') return 'msgs';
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
    if (viewEl) viewEl.setAttribute('data-pane', paneOf(tm));
    renderMailboxList();
    renderMsgHead();
    renderMsgList();
    renderDetail();
  }

  function mailboxRowHtml(mb, active) {
    const id = String(mb.id || mb.mailboxId || '');
    const addr = String(mb.address || '');
    const unread = Number(mb.unreadCount) || 0;
    const total = Number(mb.messageCount) || 0;
    const mode = mb.mode === 'temp' ? 'temp' : 'persistent';
    let badges = '<span class="tm-badge ' + mode + '">' + (mode === 'temp' ? '临时' : '长期') + '</span>';
    if (mb.expiresAt) badges += '<span class="tm-badge exp">' + esc(fmtTime(mb.expiresAt)) + ' 到期</span>';
    return '<button type="button" class="tm-mb' + (active ? ' active' : '') + '" data-tm-action="select-mailbox" data-id="' + esc(id) + '"' + (active ? ' aria-current="true"' : '') + '>' +
      '<span class="tm-mb-top"><span class="tm-mb-addr" title="' + esc(addr) + '">' + esc(addr) + '</span>' +
      (unread ? '<span class="tm-mb-unread">' + unread + '</span>' : '') +
      '</span>' +
      (mb.label ? '<span class="tm-mb-label">' + esc(mb.label) + '</span>' : '') +
      '<span class="tm-mb-meta">' + badges + '<span class="tm-mb-count">' + total + ' 封</span></span>' +
      '</button>';
  }

  function renderMailboxList() {
    const el = $id('tm-mailbox-list');
    if (!el) return;
    const tm = tmState();
    let html = '';
    if (tm.mailboxesError) {
      html += '<div class="tm-error-box">' + I('alert-circle', 'ic-sm') + '<span>' + esc(tm.mailboxesError) + '</span>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="reload-mailboxes">重试</button></div>';
    }
    if (tm.mailboxesLoading && !tm.mailboxes.length) {
      html += '<div class="tm-loading">' + I('loader', 'ic-sm spin') + '<span>加载中…</span></div>';
    } else if (!tm.mailboxes.length && !tm.mailboxesError) {
      html += '<div class="tm-placeholder"><p>还没有临时邮箱</p><p class="tm-placeholder-sub">点击「新建」创建一个。</p></div>';
    }
    tm.mailboxes.forEach((mb) => {
      html += mailboxRowHtml(mb, String(mb.id || mb.mailboxId) === tm.mailboxId);
    });
    setHtml(el, html);
  }

  function renderMsgHead() {
    const el = $id('tm-msg-head');
    if (!el) return;
    const tm = tmState();
    const mb = findMailbox(tm.mailboxId);
    if (!mb) { setHtml(el, ''); return; }
    if (tm.renaming && tm.renaming === String(mb.id) && el.querySelector('#tm-rename-form')) return;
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
      '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="copy-address">' + I('copy', 'ic-sm') + '复制地址</button>' +
      '</div>' +
      '<div class="tm-mh-actions">' +
        '<button type="button" class="btn btn-ghost btn-sm" data-tm-action="refresh-mailbox">' + I('refresh', 'ic-sm') + '刷新</button>' +
        '<button type="button" class="btn btn-ghost btn-sm" data-tm-action="rename-mailbox">' + I('edit', 'ic-sm') + '备注</button>' +
        '<button type="button" class="btn btn-danger-ghost btn-sm" data-tm-action="delete-mailbox">' + I('trash', 'ic-sm') + '删除</button>' +
      '</div>' +
      '<div class="tm-mh-sub">' + esc(bits.join(' · ')) + '</div>';
    if (tm.renaming && tm.renaming === String(mb.id)) {
      html += '<form class="tm-rename" id="tm-rename-form" autocomplete="off">' +
        '<input class="input" id="tm-rename-input" type="text" maxlength="40" placeholder="备注（留空清除）" value="' + esc(mb.label || '') + '" aria-label="邮箱备注">' +
        '<button type="submit" class="btn btn-primary btn-sm">保存</button>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="rename-cancel">取消</button>' +
        '</form>';
    }
    const changed = setHtml(el, html);
    if (changed && tm.renaming && tm.renaming === String(mb.id)) {
      setTimeout(() => {
        const inp = $id('tm-rename-input');
        if (inp) { try { inp.focus(); inp.select(); } catch (e) { /* ignore */ } }
      }, 20);
    }
  }

  function messageRowHtml(m, tm) {
    const id = String(m.id || '');
    const unread = !m.read_at;
    const active = tm.messageId === id;
    const code = String(m.verification_code || '');
    const attCount = Number(m.attachment_count) || 0;
    let meta = '';
    if (code) meta += '<span class="tm-code-chip" title="验证码">' + esc(code) + '</span>';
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
      setHtml(el, '<div class="tm-placeholder"><p>选择或新建一个临时邮箱</p></div>');
      return;
    }
    let html = '';
    if (tm.messagesError) {
      html += '<div class="tm-error-box">' + I('alert-circle', 'ic-sm') + '<span>' + esc(tm.messagesError) + '</span>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-tm-action="reload-messages">重试</button></div>';
    }
    if (tm.messagesLoading && !tm.messages.length) {
      html += '<div class="tm-loading">' + I('loader', 'ic-sm spin') + '<span>正在加载邮件…</span></div>';
    } else if (!tm.messages.length && !tm.messagesError && tm.messagesLoaded) {
      html += '<div class="tm-placeholder"><p>还没有邮件</p><p class="tm-placeholder-sub">把地址 ' + esc(addressOf(tm.mailboxId)) + ' 填到需要的地方，新邮件会自动出现在这里。</p></div>';
    }
    tm.messages.forEach((m) => { if (m) html += messageRowHtml(m, tm); });
    if (tm.hasMore) {
      html += '<div class="tm-more"><button type="button" class="btn btn-secondary btn-sm" data-tm-action="load-more"' + (tm.loadingMore ? ' disabled' : '') + '>' +
        (tm.loadingMore ? '加载中…' : '加载更多') + '</button></div>';
    }
    setHtml(el, html);
  }

  function attachmentsHtml(d, mailboxId) {
    const atts = Array.isArray(d.attachments) ? d.attachments : [];
    if (!atts.length) return '';
    let rows = '';
    atts.forEach((a) => {
      const aid = String((a && a.id) || '');
      if (!aid) return;
      const href = '/api/temp-mail/mailboxes/' + enc(mailboxId) + '/attachments/' + enc(aid);
      rows += '<a class="tm-att" href="' + esc(href) + '" download>' +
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
    if (same && !opts.force) return;
    if (!same) {
      tm.messageId = '';
      tm.detail = null;
      tm.detailError = '';
      tm.detailLoading = false;
      tm.messages = [];
      tm.messagesLoaded = false;
      tm.messagesMailbox = '';
      tm.hasMore = false;
      tm.nextBefore = null;
      tm.messagesError = '';
      tm.seq++;
      tm.detailSeq++;
    }
    tm.mailboxId = id;
    tm.mobilePane = 'msgs';
    renderTempMail();
    if (XM.syncUrlState) XM.syncUrlState();
    fetchMessages(id, { silent: !!opts.silent });
  }

  function openMessage(id) {
    const tm = tmState();
    id = String(id || '');
    if (!id || !tm.mailboxId) return;
    tm.mobilePane = 'detail';
    if (tm.messageId === id && tm.detail && !tm.detailError) { renderTempMail(); return; }
    tm.messageId = id;
    tm.detail = null;
    tm.detailError = '';
    tm.detailLoading = true;
    renderTempMail();
    if (XM.syncUrlState) XM.syncUrlState();
    fetchDetail(tm.mailboxId, id, {});
  }

  function toggleCreateForm(show) {
    const tm = tmState();
    const form = $id('tm-create-form');
    const next = show === undefined ? !tm.creating : !!show;
    tm.creating = next;
    if (form) form.hidden = !next;
    if (next) {
      loadDomains();
      setTimeout(() => {
        const inp = $id('tm-create-local');
        if (inp) { try { inp.focus(); } catch (e) { /* ignore */ } }
      }, 20);
    }
  }

  function applyDomains(list) {
    const tm = tmState();
    tm.domains = Array.isArray(list) ? list.filter((d) => typeof d === 'string' && d) : [];
    tm.domainsLoaded = true;
    tm.domainsError = '';
    const sel = $id('tm-create-domain');
    if (sel) {
      const current = sel.value || '';
      let opts = '<option value="">默认</option>';
      tm.domains.forEach((d) => { opts += '<option value="' + esc(d) + '">' + esc(d) + '</option>'; });
      sel.innerHTML = opts;
      if (current && tm.domains.indexOf(current) >= 0) sel.value = current;
    }
  }

  async function loadDomains() {
    const tm = tmState();
    if (tm.domainsLoaded) return;
    try {
      const res = await XM.api('/api/temp-mail/domains');
      applyDomains(res && res.domains);
    } catch (e) {
      if (e && e.status === 401) return;
      tm.domainsError = (e && e.message) || '获取可用域名失败';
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
      const created = await XM.api('/api/temp-mail/mailboxes', { method: 'POST', body });
      tm.createBusy = false;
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
    const input = $id('tm-rename-input');
    const id = tm.renaming;
    if (!input || !id) return;
    const label = String(input.value || '').trim().slice(0, 40);
    try {
      await XM.api('/api/temp-mail/mailboxes/' + enc(id), { method: 'PATCH', body: { label } });
      tm.renaming = '';
      await fetchMailboxes();
      renderTempMail();
      renderTempMailHeader();
      toast(label ? '备注已保存' : '备注已清除', 'success', 1800);
    } catch (e) {
      if (e && e.status === 401) return;
      toast((e && e.message) || '保存备注失败', 'error', 3000);
    }
  }

  async function deleteMailbox() {
    const tm = tmState();
    const id = tm.mailboxId;
    const mb = findMailbox(id);
    if (!id || !mb) return;
    const ok = await XM.confirmDialog({
      title: '删除临时邮箱',
      message: '确认删除 ' + (mb.address || '该邮箱') + '？该邮箱及其全部邮件将被永久删除。',
      confirmText: '删除',
      danger: true,
    });
    if (!ok) return;
    try {
      await XM.api('/api/temp-mail/mailboxes/' + enc(id), { method: 'DELETE' });
    } catch (e) {
      if (e && e.status === 401) return;
      toast((e && e.message) || '删除失败', 'error', 3000);
      return;
    }
    toast('已删除临时邮箱', 'success', 2000);
    tm.mailboxId = '';
    tm.messageId = '';
    tm.detail = null;
    tm.detailError = '';
    tm.messages = [];
    tm.messagesLoaded = false;
    tm.messagesMailbox = '';
    tm.seq++;
    tm.detailSeq++;
    await fetchMailboxes();
    renderTempMail();
    renderTempMailHeader();
    if (XM.syncUrlState) XM.syncUrlState();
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
      if (tm.mailboxId && tm.messageId) fetchDetail(tm.mailboxId, tm.messageId, { images: true });
      return;
    }
    if (action === 'open-privacy-settings') { if (XM.openSettings) XM.openSettings('appearance'); return; }
    if (action === 'refresh-mailbox') {
      syncTempMail(tm.mailboxId || '').then((res) => {
        if (res && tm.mailboxId && findMailbox(tm.mailboxId) && !applySyncActive(res)) {
          fetchMessages(tm.mailboxId, {});
        }
        renderTempMail();
        renderTempMailHeader();
        if (tm.messageId && tm.mailboxId) fetchDetail(tm.mailboxId, tm.messageId, { silent: true });
      });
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
      if (tm.mailboxId && tm.hasMore && !tm.loadingMore) fetchMessages(tm.mailboxId, { append: true });
      return;
    }
    if (action === 'retry-detail') {
      if (tm.mailboxId && tm.messageId) fetchDetail(tm.mailboxId, tm.messageId, {});
      return;
    }
    if (action === 'toggle-create') { toggleCreateForm(); return; }
    if (action === 'cancel-create') { tm.creating = false; const f = $id('tm-create-form'); if (f) f.hidden = true; resetCreateForm(); return; }
    if (action === 'back-to-mailboxes') { tm.mobilePane = 'mailboxes'; renderTempMail(); return; }
    if (action === 'back-to-messages') { tm.mobilePane = 'msgs'; renderTempMail(); return; }
  }

  function onTempClick(e) {
    const t = e && e.target;
    if (!t || !t.closest) return;
    const el = t.closest('[data-tm-action]');
    if (!el) return;
    const action = el.dataset.tmAction || '';
    if (!action) return;
    if (action === 'create-mailbox') {
      // 由表单 submit 统一处理，避免 click + submit 双触发
      const form = el.closest('form');
      if (form) e.preventDefault();
      return;
    }
    handleAction(action, el);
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
  }

  /* ---------- URL 状态 ---------- */

  function readTempUrl(p) {
    const tm = tmState();
    const mb = (p.get('tmbox') || '').trim();
    const msg = (p.get('tmsg') || '').trim();
    const nextMb = ID_RE.test(mb) ? mb : '';
    const nextMsg = ID_RE.test(msg) ? msg : '';
    if (tm.mailboxId !== nextMb) { tm.messages = []; tm.messagesLoaded = false; tm.messagesMailbox = ''; tm.hasMore = false; tm.nextBefore = null; }
    if (tm.messageId !== nextMsg) { tm.detail = null; tm.detailError = ''; tm.detailLoading = false; }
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
      '<div class="callout info">' + I('shield') + '<div>「测试连接」会用保存的访问密码向上游登录一次，验证密码与连通性；同一 IP 连续失败 8 次会被上游限流 15 分钟。</div></div>' +
      '</div>';
  }

  function resetTempStateAfterSettings() {
    const tm = tmState();
    tm.status = null;
    tm.statusError = '';
    tm.mailboxes = [];
    tm.mailboxesLoaded = false;
    tm.mailboxesError = '';
    tm.mailboxId = '';
    tm.messages = [];
    tm.messagesLoaded = false;
    tm.messagesMailbox = '';
    tm.messageId = '';
    tm.detail = null;
    tm.detailError = '';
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
      toast((e && e.message) || '保存临时邮箱设置失败', 'error', 3500);
      if (!opts.silent) loadTempSettings();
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
        onExit: () => stopPolling(),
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

  if (XM.events && typeof XM.events.on === 'function') {
    XM.events.on('theme:changed', () => {
      if (S.view !== 'temp-mail') return;
      const tm = tmState();
      if (tm.mailboxId && tm.messageId && tm.detail) {
        fetchDetail(tm.mailboxId, tm.messageId, { silent: true });
      }
    });
    XM.events.on('capabilities:changed', () => {
      if (S.view === 'temp-mail' && XM.featureEnabled && !XM.featureEnabled('temp_mail')) {
        if (XM.openView) XM.openView('inbox');
      }
    });
  }

  XM.TempMail = {
    state: tmState,
    render: renderTempMail,
    load: loadTempMail,
    selectMailbox,
    stopPolling,
  };
})();
