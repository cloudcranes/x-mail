/* X-Mail · 侧栏、列表、阅读窗 */
(function () {
  'use strict';

  const XM = window.XM;
  const {
    S, I, esc, $id, api, toast, copyText, confirmDialog, CATS, CAT_MAP, VIEWS,
    fmtTime, fmtFull, fmtRelative, fmtSize, initialOf, avatarStyle, accountById,
    shortAccount, formatAddr, senderAddr, ensurePrefix, refreshOverviewOnly,
    markLocalChange, closeModal,
  } = XM;

  const THREADS_KEY = 'xmail.threads.v1';
  const INBOX_VIEWS = new Set(['inbox', 'unread', 'starred', 'attachments']);
  const FOLDER_VIEWS = [
    { key: 'sent', label: '已发送', icon: 'send' },
    { key: 'archive', label: '归档', icon: 'archive' },
    { key: 'junk', label: '垃圾邮件', icon: 'alert-triangle' },
    { key: 'trash', label: '废纸篓', icon: 'trash' },
  ];
  const MAIL_BUILTIN_VIEWS = [
    { key: 'inbox', order: 10, mainNav: true },
    { key: 'unread', order: 20, mainNav: true },
    { key: 'starred', order: 30, mainNav: true },
    { key: 'attachments', order: 40, mainNav: true },
    { key: 'snoozed', order: 60, mainNav: true },
    { key: 'sent', order: 70, mainNav: false },
    { key: 'archive', order: 80, mainNav: false },
    { key: 'junk', order: 90, mainNav: false },
    { key: 'trash', order: 100, mainNav: false },
    { key: 'all', order: 110, mainNav: false },
    { key: 'folder', order: 120, mainNav: false },
  ];
  if (XM.views && typeof XM.views.register === 'function') {
    MAIL_BUILTIN_VIEWS.forEach((item) => {
      const meta = VIEWS[item.key] || {};
      const sb = item.mainNav ? { group: 'main', order: item.order, showCount: true } : null;
      XM.views.register({
        key: item.key, label: meta.label || item.key, icon: meta.icon || 'mail',
        order: item.order, sidebar: sb,
      });
    });
    // 兜底 manifest：未加载 dashboard.js / attachments.js 的 harness 亦保持布局与能力位一致（模块加载后按 key 合并覆盖）
    XM.views.register({
      key: 'dashboard', label: (VIEWS.dashboard && VIEWS.dashboard.label) || '看板', icon: 'chart', order: 5,
      sidebar: { group: 'main', order: 5, showCount: false, separatorAfter: true },
      layout: { modeClass: 'dashboard-mode', appClass: 'dashboard-mode', containerId: 'dashboard-center', ariaLabel: '看板' },
      caps: { listLoad: false, readerPane: 'hidden', listChrome: false, keyboardMail: false, accountFilterKeep: false },
      hooks: {
        load: (opts) => (XM.loadDashboard ? XM.loadDashboard(opts) : false),
        renderHeader: () => { if (XM.renderDashboardHeader) XM.renderDashboardHeader(); },
        render: () => { if (XM.renderDashboard) XM.renderDashboard(); },
        bind: () => { if (XM.bindDashboard) XM.bindDashboard(); },
        onAccountFilter: () => 'inbox',
      },
    });
    XM.views.register({
      key: 'files', label: (VIEWS.files && VIEWS.files.label) || '附件中心', icon: 'file', order: 50,
      sidebar: { group: 'main', order: 50, countKind: 'attachment_total', showCount: true },
      layout: { modeClass: 'files-mode', appClass: '', containerId: 'attachment-center', ariaLabel: '附件中心' },
      caps: { listLoad: false, readerPane: 'external-list', listChrome: false, keyboardMail: false, accountFilterKeep: true },
      hooks: {
        load: (opts) => (XM.loadAttachmentCenter ? XM.loadAttachmentCenter(opts) : false),
        renderHeader: () => { if (XM.renderAttachmentCenterHeader) XM.renderAttachmentCenterHeader(); },
        render: () => { if (XM.renderAttachmentFilesPane) XM.renderAttachmentFilesPane(); },
        bind: () => { if (XM.bindAttachmentCenter) XM.bindAttachmentCenter(); },
        resetAccountScope: () => { if (S.attachCenter) { S.attachCenter.year = 0; S.attachCenter.month = 0; } },
        readUrl: (p) => {
          const ac = S.attachCenter;
          if (!ac) return;
          ac.q = (p.get('aq') || '').slice(0, 200);
          const ak = (p.get('akind') || '').toLowerCase();
          ac.kind = (XM.ATTACHMENT_KIND_KEYS && XM.ATTACHMENT_KIND_KEYS.has(ak)) ? ak : '';
          const ay = Number(p.get('ayear') || 0);
          const am = Number(p.get('amonth') || 0);
          const yearOk = Number.isInteger(ay) && ay >= 1970 && ay <= 9999;
          ac.year = yearOk ? ay : 0;
          ac.month = (yearOk && Number.isInteger(am) && am >= 1 && am <= 12) ? am : 0;
          if (ac.year && ac.expanded) {
            ac.expanded.add('y:' + ac.year);
            if (ac.month) ac.expanded.add('y:' + ac.year + ':m:' + ac.month);
          }
        },
        writeUrl: (p) => {
          const ac = S.attachCenter || {};
          if (ac.q) p.set('aq', ac.q);
          if (ac.kind) p.set('akind', ac.kind);
          if (ac.year) p.set('ayear', String(ac.year));
          if (ac.year && ac.month) p.set('amonth', String(ac.month));
        },
      },
    });
  }

  function currentViewDef() {
    if (XM.views && typeof XM.views.resolve === 'function') {
      const d = XM.views.resolve(S.view);
      if (d) return d;
    }
    return {
      key: S.view || 'inbox', label: (VIEWS[S.view] || VIEWS.inbox || {}).label || '',
      caps: { listLoad: true, readerPane: 'message', listChrome: true, keyboardMail: true, accountFilterKeep: true },
      layout: {}, sidebar: null, hooks: {},
    };
  }
  function viewCaps() { return currentViewDef().caps || {}; }
  function isListLoadView() { return viewCaps().listLoad !== false; }
  function isExternalListView() { return viewCaps().readerPane === 'external-list'; }

  function featureOn(key) {
    return !(XM.featureEnabled && !XM.featureEnabled(key));
  }

  function viewSidebarFeatureOk(key) {
    if (key === 'snoozed') return featureOn('snooze');
    const def = (XM.views && typeof XM.views.get === 'function') ? XM.views.get(key) : null;
    if (def && typeof def.visible === 'function') {
      try { return !!def.visible(); } catch (e) { return false; }
    }
    if (def && def.visible === false) return false;
    return true;
  }

  function enterViewByKey(key, opts) {
    opts = opts || {};
    const target = XM.views ? XM.views.get(key) : null;
    const prevKey = S.view;
    const prevDef = currentViewDef();
    if (prevKey !== key && prevDef.hooks && typeof prevDef.hooks.onExit === 'function') {
      try { prevDef.hooks.onExit({ nextKey: key }); } catch (e) { /* ignore */ }
    }
    S.view = key;
    S.folder = '';
    S.category = '';
    if (target && target.hooks && typeof target.hooks.onEnter === 'function') {
      try { target.hooks.onEnter(opts); } catch (e) { /* ignore */ }
    }
  }
  const STRUCTURAL_ACTIONS = new Set(['delete', 'archive', 'junk', 'notjunk', 'move']);
  const LABEL_ACTIONS = new Set(['add_label', 'remove_label']);
  const ACTION_DONE = { read: '已标为已读', unread: '已标为未读', star: '已加星标', unstar: '已取消星标' };
  const CAT_EXTRA = { sent: '已发送', archive: '归档', junk: '垃圾邮件', trash: '废纸篓' };

  function catInfo(category, fallback) {
    if (CAT_MAP[category]) return CAT_MAP[category];
    if (CAT_EXTRA[category]) return { label: CAT_EXTRA[category], color: '#7e8277' };
    return { label: fallback || category || '邮件', color: '#7e8277' };
  }

  function folderLeaf(name) {
    const s = String(name || '');
    const parts = s.split(/[\/\\]/).filter(Boolean);
    return parts.length ? parts[parts.length - 1] : s;
  }

  function actionDoneText(action, n, folder, permanent) {
    if (action === 'delete') return permanent ? ('已永久删除 ' + n + ' 封邮件') : ('已删除 ' + n + ' 封邮件');
    if (action === 'archive') return '已归档 ' + n + ' 封邮件';
    if (action === 'junk') return '已标为垃圾邮件 ' + n + ' 封';
    if (action === 'notjunk') return '已移回收件箱 ' + n + ' 封';
    if (action === 'move') return '已移动 ' + n + ' 封邮件到「' + folderLeaf(folder || '文件夹') + '」';
    if (action === 'add_label') return '已为 ' + n + ' 封邮件添加标签';
    if (action === 'remove_label') return '已从 ' + n + ' 封邮件移除标签';
    return (ACTION_DONE[action] || '操作完成') + ' ' + n + ' 封';
  }

  let swipeSuppressClickUntil = 0;
  let bulkMenuOutsideBound = false;
  let stateVersion = 0;
  let attachPreviewSeq = 0;

  /* ---------- 插画 ---------- */
  /* 颜色走 --art-* 变量（styles.css 按主题定义），避免写死的奶油色在深色主题下刺眼。 */
  function readerArt() {
    return '<svg viewBox="0 0 260 200" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<circle cx="130" cy="100" r="82" fill="var(--art-bg)"/>' +
      '<circle cx="130" cy="96" r="58" fill="var(--art-bg-2)"/>' +
      '<path d="M78 44c10-12 26-12 30 2 12-4 24 6 20 18-14 4-40 2-50-20Z" fill="var(--art-leaf)" opacity=".75"/>' +
      '<path d="M178 152c-2-18 10-32 26-36 2 18-8 32-26 36Z" fill="var(--art-leaf-2)"/>' +
      '<rect x="60" y="76" width="140" height="96" rx="14" fill="var(--art-envelope)"/>' +
      '<path d="M60 88l70 45 70-45" stroke="var(--art-flap)" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>' +
      '<rect x="94" y="40" width="88" height="60" rx="10" transform="rotate(-6 138 70)" fill="var(--art-paper)" stroke="var(--art-paper-line)" stroke-width="1.5"/>' +
      '<path d="M108 56l52-5M110 67l44-4M112 78l30-3" stroke="var(--art-line)" stroke-width="3" stroke-linecap="round" transform="rotate(-6 138 70)"/>' +
      '<circle cx="173" cy="47" r="9" fill="var(--art-accent)"/>' +
      '<path d="M170 47l2.2 2.2 4-4.4" stroke="var(--art-on-accent)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
      '</svg>';
  }

  function emptyArt(kind) {
    if (kind === 'onboard') {
      return '<svg viewBox="0 0 180 140" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
        '<circle cx="90" cy="70" r="56" fill="var(--art-bg)"/>' +
        '<rect x="42" y="50" width="96" height="64" rx="11" fill="var(--art-envelope)"/>' +
        '<path d="M42 58l48 30 48-30" stroke="var(--art-flap)" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>' +
        '<circle cx="128" cy="46" r="16" fill="var(--art-accent)"/>' +
        '<path d="M128 39v14M121 46h14" stroke="var(--art-on-accent)" stroke-width="2.4" stroke-linecap="round"/>' +
        '<path d="M32 110c8-8 20-8 24 0" stroke="var(--art-leaf)" stroke-width="3" stroke-linecap="round"/>' +
        '</svg>';
    }
    if (kind === 'done') {
      return '<svg viewBox="0 0 180 140" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
        '<circle cx="90" cy="70" r="56" fill="var(--art-bg-2)"/>' +
        '<path d="M58 76l48 30 52-34v38a12 12 0 0 1-12 12H70a12 12 0 0 1-12-12z" fill="var(--art-envelope-soft)"/>' +
        '<rect x="54" y="46" width="108" height="72" rx="12" fill="var(--art-paper)" stroke="var(--art-paper-line)" stroke-width="1.5"/>' +
        '<path d="M54 54l54 34 54-34" stroke="var(--art-envelope)" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>' +
        '<circle cx="136" cy="46" r="14" fill="var(--art-envelope)"/>' +
        '<path d="M130 46l4.2 4.2 7.4-8" stroke="var(--art-on-accent)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>' +
        '</svg>';
    }
    return '<svg viewBox="0 0 180 140" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<circle cx="90" cy="70" r="56" fill="var(--art-bg)"/>' +
      '<rect x="46" y="44" width="88" height="62" rx="10" fill="var(--art-paper)" stroke="var(--art-paper-line)" stroke-width="1.5"/>' +
      '<path d="M60 60h48M60 72h58M60 84h34" stroke="var(--art-line)" stroke-width="3" stroke-linecap="round"/>' +
      '<circle cx="118" cy="92" r="19" fill="var(--art-envelope)"/>' +
      '<path d="M111 92l5 5 9-10" stroke="var(--art-on-accent)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>' +
      '</svg>';
  }

  /* ---------- 会话偏好 ---------- */
  function threadsEnabled() {
    try { return localStorage.getItem(THREADS_KEY) !== '0'; } catch (e) { return true; }
  }
  function setThreadsEnabled(on) {
    try { localStorage.setItem(THREADS_KEY, on ? '1' : '0'); } catch (e) { /* ignore */ }
  }
  function effectiveThreads() {
    return S.threadsOverride != null ? !!S.threadsOverride : threadsEnabled();
  }
  function detailImageSuffix(id) {
    return (S.sessionImages && S.sessionImages.has(Number(id))) ? '&images=1' : '';
  }
  function detailFetchUrl(id, theme) {
    return '/api/messages/' + Number(id) + '?compact=1&theme=' + encodeURIComponent(theme) + detailImageSuffix(id);
  }
  function printUrl(d, theme) {
    if (!d) return '#';
    return '/api/messages/' + Number(d.id) + '/print?theme=' + encodeURIComponent(theme || XM.effectiveTheme()) + detailImageSuffix(d.id);
  }
  function readerMuteChipHtml(d) {
    if (!d || !d.thread_muted) return '';
    return '<span class="thread-mute-chip" role="status">' + I('bell', 'ic-sm') + '此会话已静音新邮件提醒' +
      '<button type="button" class="btn-link" data-reader-action="toggle-mute">取消静音</button></span>';
  }
  function isThreadItem(item) {
    return !!(S.threaded && item && item.thread_key);
  }
  function summaryIds(item) {
    if (item && Array.isArray(item.thread_ids) && item.thread_ids.length) return item.thread_ids.map(Number);
    return item ? [Number(item.id)] : [];
  }
  function summaryUnreadIds(item) {
    if (item && Array.isArray(item.thread_unread_ids)) return item.thread_unread_ids.map(Number);
    if (item && !item.seen) return [Number(item.id)];
    return [];
  }
  function itemUnread(item) {
    if (isThreadItem(item)) return (Number(item.thread_unread) || 0) > 0;
    return !item.seen;
  }
  function itemFlagged(item) {
    if (isThreadItem(item)) return !!item.thread_flagged;
    return !!item.flagged;
  }
  function itemRole(item) {
    return (item && item.folder_role) || 'inbox';
  }
  function itemSnoozed(item) {
    const until = Number(item && item.snoozed_until) || 0;
    if (!until) return false;
    const now = Number((S.overview && S.overview.server_time) || 0) || Math.floor(Date.now() / 1000);
    return until > now;
  }

  /* ---------- 侧栏 ---------- */
  const mqMobile = window.matchMedia ? window.matchMedia('(max-width: 960px)') : null;
  const mqPhone = window.matchMedia ? window.matchMedia('(max-width: 760px)') : null;

  /* ---------- 移动端列表头部折叠 / 回顶 / 下拉刷新 ---------- */
  const PULL_READY = 54;
  const PULL_MAX = 92;
  const PULL_HOLD_MS = 650;
  let listHeaderCollapsed = false;
  let lastListScrollTop = 0;
  let listScrollDir = 0;
  let listScrollAccum = 0;
  let ptrBusy = false;
  let ptrHideTimer = 0;
  let ptrUiState = 'idle';

  function canCollapseListHeader() {
    if (!isListLoadView()) return false;
    if (window.innerWidth > 760) return false;
    if (document.body.classList.contains('reading')) return false;
    if (S.sidebarOpen) return false;
    const active = document.activeElement;
    if (active && active.closest && active.closest('#list-collapsible')) {
      const tag = active.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || active.isContentEditable) return false;
    }
    const panel = $id('filter-panel');
    if (panel && !panel.hidden) return false;
    return true;
  }

  function setListHeaderCollapsed(collapsed) {
    collapsed = !!collapsed;
    if (collapsed && !canCollapseListHeader()) return;
    if (listHeaderCollapsed === collapsed) return;
    listHeaderCollapsed = collapsed;
    const pane = document.querySelector('.list-pane');
    const wrap = $id('list-collapsible');
    if (pane) pane.classList.toggle('head-collapsed', collapsed);
    if (wrap) {
      const active = document.activeElement;
      if (collapsed && active && wrap.contains(active) && typeof active.blur === 'function') active.blur();
      wrap.toggleAttribute('inert', collapsed);
      wrap.setAttribute('aria-hidden', collapsed ? 'true' : 'false');
    }
  }

  function resetListScrollTracking(el) {
    lastListScrollTop = el ? el.scrollTop : 0;
    listScrollDir = 0;
    listScrollAccum = 0;
  }

  function expandListHeader() { setListHeaderCollapsed(false); }
  XM.expandListHeader = expandListHeader;

  function updateScrollTopBtn() {
    const btn = $id('scroll-top-btn');
    const listEl = $id('message-list');
    if (!btn || !listEl) return;
    if (!isListLoadView()) { btn.hidden = true; return; }
    const show = window.innerWidth <= 760 && listEl.scrollTop > 620 && !document.body.classList.contains('reading');
    if (btn.hidden === !show) return;
    btn.hidden = !show;
  }

  function resetListScrollChrome() {
    setListHeaderCollapsed(false);
    const btn = $id('scroll-top-btn');
    if (btn) btn.hidden = true;
  }

  function ptrApply(dist, opacity) {
    const pane = document.querySelector('.list-pane');
    if (!pane) return;
    pane.style.setProperty('--ptr', Math.max(0, Number(dist) || 0).toFixed(1) + 'px');
    const op = Math.max(0, Math.min(1, Number(opacity) || 0));
    pane.style.setProperty('--ptr-opacity', String(op));
    const el = $id('pull-refresh');
    if (el) el.setAttribute('aria-hidden', op > 0 ? 'false' : 'true');
  }

  function ptrSetProgress(progress) {
    const ring = $id('ptr-ring-fg');
    if (!ring) return;
    const v = Math.max(0, Math.min(1, Number(progress) || 0));
    ring.style.strokeDashoffset = String(100 - v * 100);
  }

  function ptrSetState(state) {
    if (ptrUiState === state) return;
    ptrUiState = state;
    const el = $id('pull-refresh');
    if (!el) return;
    el.classList.toggle('ptr-ready', state === 'ready');
    el.classList.toggle('ptr-refreshing', state === 'refreshing');
    el.classList.toggle('ptr-pending', state === 'pending');
    el.classList.toggle('ptr-done', state === 'done');
    el.classList.toggle('ptr-error', state === 'error');
    const text = $id('ptr-text');
    if (text) {
      text.textContent = state === 'ready' ? '按住以刷新'
        : state === 'refreshing' ? '正在刷新…'
        : state === 'pending' ? '后台同步中'
        : state === 'done' ? '已刷新'
        : state === 'error' ? '刷新失败'
        : '下拉刷新';
    }
    const icon = $id('ptr-icon');
    if (icon) {
      if (state === 'refreshing' || state === 'pending') icon.innerHTML = I('refresh', 'spin');
      else if (state === 'done') icon.innerHTML = I('check');
      else if (state === 'error') icon.innerHTML = I('alert-triangle');
      else icon.innerHTML = I('chevron-down');
    }
  }

  function finishPullRefresh(ok, msg) {
    const neutral = ok === null || ok === undefined;
    if (msg) toast(msg, neutral ? 'info' : (ok ? 'success' : 'info'), 2800);
    ptrSetState(neutral ? 'pending' : (ok ? 'done' : 'error'));
    ptrApply(PULL_READY + 6, 1);
    ptrSetProgress(1);
    const el = $id('pull-refresh');
    if (el) el.classList.remove('ptr-dragging');
    clearTimeout(ptrHideTimer);
    ptrHideTimer = setTimeout(() => {
      ptrApply(0, 0);
      ptrSetProgress(0);
      ptrSetState('idle');
      ptrBusy = false;
    }, neutral ? 1100 : (ok ? 700 : 1100));
  }

  async function doPullRefresh() {
    if (ptrBusy) return;
    ptrBusy = true;
    let settled = false;
    let trackedKey = null;
    const settle = (ok, msg) => {
      if (settled) return;
      settled = true;
      finishPullRefresh(ok, msg);
    };
    const el = $id('pull-refresh');
    if (el) el.classList.remove('ptr-dragging');
    ptrSetState('refreshing');
    ptrApply(PULL_READY + 6, 1);
    ptrSetProgress(1);
    try {
      const acc = S.accountId != null ? accountById(S.accountId) : null;
      if (S.accountId != null && !acc) { settle(false, '该邮箱不存在或已删除'); return; }
      if (acc && acc.is_demo) { settle(false, '演示账户不会连接网络；添加真实邮箱后即可同步'); return; }
      if (acc && (acc.enabled === 0 || acc.enabled === false)) { settle(false, '该邮箱已停用'); return; }
      const allAccounts = S.overview.accounts || [];
      const realAccounts = allAccounts.filter((a) => !a.is_demo && a.enabled !== 0 && a.enabled !== false);
      if (!acc && realAccounts.length === 0) {
        settle(false, allAccounts.length ? '演示账户不会连接网络；添加真实邮箱后即可同步' : '还没有可同步的真实邮箱');
        return;
      }
      let res = null;
      try {
        res = acc
          ? await api('/api/accounts/' + Number(acc.id) + '/sync', { method: 'POST', body: { scope: 'inbox' } })
          : await api('/api/sync', { method: 'POST', body: { scope: 'inbox' } });
      } catch (e) {
        if (e.status !== 401) toast(e.message || '刷新失败', 'error', 4000);
        settle(false, '');
        return;
      }
      const targetIds = Array.from(new Set([
        ...((res && res.started) || []),
        ...((res && res.running) || []),
        ...((res && res.queued) || []),
      ].map(Number).filter(Boolean)));
      if (!targetIds.length) { settle(false, '没有可同步的已启用邮箱'); return; }
      trackedKey = acc ? Number(acc.id) : 'all';
      S.manualSyncIds.add(trackedKey);
      S.manualSync = true;
      updateSyncBtn();
      let finished = false;
      const deadline = Date.now() + 25000;
      while (Date.now() < deadline) {
        try {
          const st = await api('/api/sync/status', { timeout: 4000 });
          const active = new Set([...((st && st.syncing) || []), ...((st && st.pending) || [])].map(Number));
          if (!targetIds.some((id) => active.has(id))) { finished = true; break; }
        } catch (e) {
          if (e && e.status === 401) break;
        }
        await new Promise((resolve) => setTimeout(resolve, 300));
      }
      if (finished) {
        try { await refreshOverviewOnly(); } catch (e) { /* ignore */ }
        try { await refreshLoaded(); } catch (e) { /* ignore */ }
        settle(true, '');
      } else {
        XM.schedulePoll(1500);
        settle(null, '后台同步中，完成后会自动更新');
      }
    } catch (e) {
      if (!e || e.status !== 401) toast((e && e.message) || '刷新失败', 'error', 4000);
      settle(false, '');
    } finally {
      if (trackedKey !== null) {
        S.manualSyncIds.delete(trackedKey);
        S.manualSync = false;
        updateSyncBtn();
      }
    }
  }

  function triggerPullRefresh() {
    if (!isListLoadView() || ptrBusy) return false;
    void doPullRefresh();
    return true;
  }

  function sidebarSig() {
    const ov = S.overview || {};
    return JSON.stringify([
      (ov.accounts || []).map((a) => [a.id, a.display_name, a.email, a.color, a.unread, a.syncing, a.last_error, a.last_sync_at, a.enabled]),
      ov.counts || {}, ov.attachment_total || 0, (ov.sync && ov.sync.syncing) || [], (ov.sync && ov.sync.pending) || [],
      ov.folders || [],
      ov.snoozed || null,
      (S.labels || []).map((l) => [l.id, l.name, l.color, l.count, l.unread]),
      (S.views || []).map((v) => [v.id, v.name, v.icon, v.valid]),
      S.view, S.folder, S.category, S.accountId, S.labelId, S.viewId, ov.demo ? 1 : 0,
      S.customFoldersOpen ? 1 : 0, S.accountsExpanded ? 1 : 0,
      (S.auth && S.auth.required) ? 1 : 0,
      XM.effectiveTheme(),
      (S.capabilities && S.capabilities.features) || null,
    ]);
  }

  function renderSidebar() {
    const root = $id('sidebar');
    if (!root) return;
    const sig = sidebarSig();
    if (sig === S.sidebarSig && root.children.length) return;
    S.sidebarSig = sig;
    const activeEl = document.activeElement;
    let focusInfo = null;
    if (activeEl && root.contains(activeEl) && activeEl.dataset && activeEl.dataset.sideAction) {
      focusInfo = {
        action: activeEl.dataset.sideAction,
        view: activeEl.dataset.view || '',
        id: activeEl.dataset.id || '',
        name: activeEl.dataset.name || '',
      };
    }
    const ov = S.overview;
    const accounts = ov.accounts || [];
    const counts = ov.counts || {};
    const sync = ov.sync || {};
    const syncingIds = Array.from(new Set([...(sync.syncing || []), ...(sync.pending || [])]));
    const totalUnread = accounts.reduce((n, a) => n + (a.unread || 0), 0);
    const eff = XM.effectiveTheme();

    let html = '<div class="sidebar-head">' +
      '<div class="brand">' +
      '<span class="brand-mark" aria-hidden="true"><svg viewBox="0 0 40 40" fill="none"><rect x="2" y="2" width="36" height="36" rx="11" fill="currentColor"/><path d="M12 14.5 20 21l8-6.5M12 26.5l5.4-4.6M28 26.5l-5.4-4.6" stroke="#16241f" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>' +
      '<span class="brand-text"><strong>X-Mail</strong><small>聚合邮箱</small></span>' +
      '</div>' +
      '<button type="button" class="sidebar-close" data-side-action="close-sidebar" aria-label="关闭导航">' + I('x') + '</button>' +
      '</div>';

    html += '<button type="button" class="compose-btn" data-side-action="compose">' + I('compose') + '<span>写邮件</span></button>';

    html += '<nav class="side-nav" aria-label="邮件视图">';
    const mainDefs = (XM.views ? XM.views.list() : []).filter((d) => d.sidebar && d.sidebar.group === 'main' && viewSidebarFeatureOk(d.key));
    mainDefs.forEach((d) => {
      const key = d.key;
      const sb = d.sidebar || {};
      const v = VIEWS[key] || d;
      const n = sb.countKind === 'attachment_total'
        ? Number(ov.attachment_total || 0)
        : (key === 'snoozed' ? Number((ov.snoozed && ov.snoozed.count) || 0) : (counts[key] || 0));
      const active = S.view === key && !S.viewId;
      const snoozeTitle = key === 'snoozed' && ov.snoozed && ov.snoozed.unread ? ' title="' + esc(ov.snoozed.unread + ' 封未读') + '"' : '';
      const countHtml = sb.showCount === false ? '' : '<span class="count' + (n ? '' : ' zero') + '">' + n + '</span>';
      html += '<button type="button" class="side-item' + (active ? ' active' : '') + '" data-side-action="view" data-view="' + esc(key) + '"' + (active ? ' aria-current="page"' : '') + snoozeTitle + '>' +
        I(v.icon || d.icon || 'mail') + '<span>' + esc(d.label || v.label) + '</span>' + countHtml + '</button>';
      if (sb.separatorAfter) html += '<div class="side-divider" aria-hidden="true"></div>';
    });
    html += '</nav>';

    html += '<div class="side-section"><span>文件夹</span></div>';
    html += '<nav class="side-nav side-nav-folders" aria-label="邮件文件夹">';
    FOLDER_VIEWS.forEach((f) => {
      const n = counts[f.key] || 0;
      const active = S.view === f.key && !S.viewId;
      html += '<button type="button" class="side-item' + (active ? ' active' : '') + '" data-side-action="view" data-view="' + f.key + '"' + (active ? ' aria-current="page"' : '') + '>' +
        I(f.icon) + '<span>' + f.label + '</span><span class="count' + (n ? '' : ' zero') + '">' + n + '</span></button>';
    });
    const customFolders = (ov.folders || []).filter((f) => f.role === 'custom');
    if (customFolders.length) {
      const customMany = customFolders.length > 4;
      const customOpen = !customMany || !!S.customFoldersOpen;
      html += '<div class="side-section"><span>自定义文件夹' + (customMany ? '<span class="side-note">' + customFolders.length + '</span>' : '') + '</span>' +
        (customMany ? '<button type="button" data-side-action="toggle-custom-folders" aria-expanded="' + (customOpen ? 'true' : 'false') + '" aria-controls="custom-folder-list" aria-label="' + (customOpen ? '收起' : '展开') + '自定义文件夹" title="' + (customOpen ? '收起' : '展开') + '自定义文件夹">' + I(customOpen ? 'chevron-up' : 'chevron-down', 'ic-sm') + '</button>' : '') +
        '</div>';
      if (customOpen) {
        html += '<div class="folder-list" id="custom-folder-list">';
        customFolders.forEach((f) => {
          const acc = accountById(f.account_id);
          const active = S.view === 'folder' && S.folder === f.name && Number(S.accountId) === Number(f.account_id) && !S.viewId;
          const full = (acc ? ((acc.display_name || acc.email) + ' · ') : '') + f.name;
          html += '<button type="button" class="side-item folder-item' + (active ? ' active' : '') + '" data-side-action="folder" data-id="' + f.account_id + '" data-name="' + esc(f.name) + '" title="' + esc(full) + '"' + (active ? ' aria-current="page"' : '') + '>' +
            '<span class="folder-dot" style="background:' + esc(acc ? acc.color : '#7e8277') + '"></span>' +
            '<span class="folder-label">' + esc(folderLeaf(f.name)) + '</span><span class="count' + (f.total ? '' : ' zero') + '">' + f.total + '</span></button>';
        });
        html += '</div>';
      }
    }
    html += '</nav>';

    if (XM.labelSidebarHtml) html += XM.labelSidebarHtml();

    const accountsMany = accounts.length > 4;
    const accountsOpen = !accountsMany || !!S.accountsExpanded;
    let visibleAccounts = accounts;
    if (accountsMany && !accountsOpen) {
      visibleAccounts = accounts.slice(0, 4);
      const activeAcc = accounts.find((a) => Number(S.accountId) === Number(a.id));
      if (activeAcc && !visibleAccounts.some((a) => Number(a.id) === Number(activeAcc.id))) {
        visibleAccounts = visibleAccounts.slice(0, 3).concat(activeAcc);
      }
    }
    html += '<div class="side-section"><span>邮箱账户</span></div>';
    html += '<div class="acct-list" id="acct-list">';
    html += '<button type="button" class="acct-item' + (S.accountId == null && !S.labelId && !S.viewId ? ' active' : '') + '" data-side-action="all-accounts">' +
      '<span class="acct-avatar" style="background:#2a3a33;color:#e6b27a">' + I('inbox', 'ic-sm') + '</span>' +
      '<span class="acct-text"><span class="acct-name">所有邮箱</span><span class="acct-mail">' + accounts.length + ' 个账户</span></span>' +
      (totalUnread ? '<span class="acct-badge"><span class="acct-unread">' + totalUnread + '</span></span>' : '') +
      '</button>';
    visibleAccounts.forEach((a) => {
      const active = Number(S.accountId) === Number(a.id);
      let badge = '';
      if (syncingIds.includes(a.id) || a.syncing) {
        badge = '<span class="acct-badge"><span class="acct-sync">' + I('loader', 'ic-sm spin') + '</span></span>';
      } else if (a.last_error) {
        badge = '<span class="acct-badge"><span class="acct-warn" title="' + esc(a.last_error) + '">' + I('alert-circle', 'ic-sm') + '</span></span>';
      } else if (a.unread) {
        badge = '<span class="acct-badge"><span class="acct-unread">' + a.unread + '</span></span>';
      }
      const a11yBits = [];
      if (syncingIds.includes(a.id) || a.syncing) a11yBits.push('正在同步');
      else if (a.last_error) a11yBits.push('同步失败：' + a.last_error);
      else if (a.unread) a11yBits.push(a.unread + ' 封未读');
      const accLabel = (a.display_name || a.email) + '（' + a.email + '）' + (a11yBits.length ? '，' + a11yBits.join('，') : '');
      html += '<button type="button" class="acct-item' + (active ? ' active' : '') + '" data-side-action="account" data-id="' + a.id + '" title="' + esc(a.email) + '" aria-label="' + esc(accLabel) + '">' +
        '<span class="acct-avatar" style="background:' + esc(a.color) + '">' + esc(initialOf(a.display_name, a.email)) + '</span>' +
        '<span class="acct-name">' + esc(a.display_name || a.email) + '</span>' +
        badge + '</button>';
    });
    html += '</div>';
    if (accountsMany) {
      html += '<button type="button" class="side-more" data-side-action="toggle-accounts" aria-expanded="' + (accountsOpen ? 'true' : 'false') + '" aria-controls="acct-list">' +
        I(accountsOpen ? 'chevron-up' : 'chevron-down', 'ic-sm') + '<span>' + (accountsOpen ? '收起账户' : '展开全部 ' + accounts.length + ' 个账户') + '</span></button>';
    }
    html += '<button type="button" class="add-acct-btn" data-side-action="add-account">' + I('plus', 'ic-sm') + '<span>添加邮箱账户</span></button>';

    let statusText = '';
    let statusCls = '';
    if (ov.demo) {
      statusText = '演示模式 · 本地数据';
      statusCls = 'live';
    } else if (syncingIds.length) {
      statusText = '正在同步 ' + syncingIds.length + ' 个邮箱…';
      statusCls = 'busy';
    } else if (accounts.some((a) => a.last_error)) {
      statusText = '部分邮箱同步失败';
      statusCls = 'error';
    } else {
      const times = accounts.map((a) => a.last_sync_at || 0).filter(Boolean);
      const last = times.length ? Math.max.apply(null, times) : 0;
      statusText = last ? ('上次同步 ' + fmtRelative(last)) : (accounts.length ? '尚未同步' : '等待添加邮箱');
      statusCls = last ? 'live' : '';
    }
    html += '<div class="side-foot">' +
      '<div class="sync-status ' + statusCls + '" title="' + esc(statusText) + '"><span class="dot"></span><span>' + esc(statusText) + '</span></div>' +
      '<button type="button" class="side-settings-btn" data-side-action="theme" aria-label="切换主题" title="' + (eff === 'dark' ? '切换到浅色主题' : '切换到深色主题') + '">' + I(eff === 'dark' ? 'sun' : 'moon') + '</button>' +
      '<button type="button" class="side-settings-btn" data-side-action="help" aria-label="快捷键与搜索语法" title="快捷键与搜索语法 (?)">' + I('help') + '</button>' +
      (S.auth && S.auth.required ? '<button type="button" class="side-settings-btn" data-side-action="logout" aria-label="退出登录" title="退出登录">' + I('logout') + '</button>' : '') +
      '<button type="button" class="side-settings-btn" data-side-action="settings" aria-label="设置" title="设置">' + I('sliders') + '</button>' +
      '</div>';

    root.innerHTML = html;
    if (focusInfo) {
      const buttons = root.querySelectorAll('[data-side-action]');
      for (const btn of buttons) {
        if (btn.dataset.sideAction === focusInfo.action
          && (btn.dataset.view || '') === focusInfo.view
          && (btn.dataset.id || '') === focusInfo.id
          && (btn.dataset.name || '') === focusInfo.name) {
          try { btn.focus(); } catch (e) { /* ignore */ }
          break;
        }
      }
    }
  }

  function syncSidebarA11y() {
    const sb = $id('sidebar');
    if (!sb) return;
    const mobile = mqMobile ? mqMobile.matches : false;
    const hidden = mobile && !S.sidebarOpen;
    sb.toggleAttribute('inert', hidden);
    if (hidden) sb.setAttribute('aria-hidden', 'true'); else sb.removeAttribute('aria-hidden');
    const covered = [document.querySelector('.list-pane'), $id('reader-pane')];
    covered.forEach((el) => { if (el) el.toggleAttribute('inert', mobile && S.sidebarOpen); });
    const menuBtn = $id('menu-btn');
    if (menuBtn) menuBtn.setAttribute('aria-expanded', S.sidebarOpen ? 'true' : 'false');
  }

  function openSidebar() {
    S.sidebarOpen = true;
    const sb = $id('sidebar');
    const ov = $id('sidebar-overlay');
    if (sb) sb.classList.add('open');
    if (ov) ov.classList.add('show');
    syncSidebarA11y();
    if (sb) {
      const target = sb.querySelector('.sidebar-close, .side-item.active, button');
      if (target) setTimeout(() => { try { target.focus(); } catch (e) { /* ignore */ } }, 30);
    }
  }
  function closeSidebar() {
    const sb = $id('sidebar');
    const hadFocus = !!(sb && document.activeElement && sb.contains(document.activeElement));
    S.sidebarOpen = false;
    const ov = $id('sidebar-overlay');
    if (sb) sb.classList.remove('open');
    if (ov) ov.classList.remove('show');
    syncSidebarA11y();
    if (hadFocus) {
      const menuBtn = $id('menu-btn');
      if (menuBtn && mqMobile && mqMobile.matches) { try { menuBtn.focus(); } catch (e) { /* ignore */ } }
    }
  }
  XM.closeSidebar = closeSidebar;

  function resetSelection() {
    S.selectedIds.clear();
    S.excludedIds.clear();
    S.scopeAll = false;
    S.selectMode = false;
    document.body.classList.remove('select-mode');
  }

  function handleSideAction(action, el) {
    if (action === 'close-sidebar') { closeSidebar(); return; }
    if (action === 'compose') { closeSidebar(); XM.openCompose('new'); return; }
    if (action === 'theme') {
      if (XM.toggleTheme) XM.toggleTheme();
      return;
    }
    if (action === 'help') { closeSidebar(); if (XM.openHelp) XM.openHelp(); return; }
    if (action === 'view') {
      closeSidebar();
      const targetKey = el.dataset.view || 'inbox';
      if (!viewSidebarFeatureOk(targetKey) || !(VIEWS[targetKey] || (XM.views && XM.views.get(targetKey)))) return;
      const targetDef = (XM.views && XM.views.get(targetKey)) || null;
      if (XM.resetFilterState) XM.resetFilterState();
      enterViewByKey(targetKey, {});
      if (targetDef && targetDef.caps && targetDef.caps.listLoad === false && !targetDef.caps.accountFilterKeep) S.accountId = null;
      resetSelection();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'label') {
      if (!featureOn('labels')) return;
      closeSidebar();
      const id = Number(el.dataset.id);
      if (!id) return;
      clearSearchSilent();
      if (XM.resetFilterState) XM.resetFilterState();
      S.view = 'all';
      S.folder = '';
      S.category = '';
      S.accountId = null;
      S.labelId = id;
      S.filters = [{ field: 'label', op: 'eq', value: id }];
      S.filterMatch = 'all';
      S.filterSort = 'date';
      resetSelection();
      loadMessages();
      return;
    }
    if (action === 'saved-view') {
      if (!featureOn('views')) return;
      closeSidebar();
      const id = Number(el.dataset.id);
      const view = (S.views || []).find((v) => Number(v.id) === id);
      if (view && XM.applySavedView) XM.applySavedView(view);
      return;
    }
    if (action === 'manage-labels' || action === 'manage-views') {
      if ((action === 'manage-labels' && !featureOn('labels')) || (action === 'manage-views' && !featureOn('views'))) return;
      closeSidebar();
      if (XM.openSettings) XM.openSettings('organize');
      return;
    }
    if (action === 'folder') {
      closeSidebar();
      if (XM.resetFilterState) XM.resetFilterState();
      S.view = 'folder';
      S.folder = el.dataset.name || '';
      S.accountId = Number(el.dataset.id);
      S.category = '';
      S.customFoldersOpen = true;
      resetSelection();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'toggle-custom-folders') {
      S.customFoldersOpen = !S.customFoldersOpen;
      renderSidebar();
      return;
    }
    if (action === 'toggle-accounts') {
      S.accountsExpanded = !S.accountsExpanded;
      renderSidebar();
      return;
    }
    if (action === 'all-accounts') {
      closeSidebar();
      if (XM.resetFilterState) XM.resetFilterState();
      S.accountId = null;
      if (S.view === 'folder') { S.view = 'inbox'; S.folder = ''; }
      const curHooks0 = currentViewDef().hooks || {};
      if (typeof curHooks0.resetAccountScope === 'function') curHooks0.resetAccountScope();
      resetSelection();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'account') {
      closeSidebar();
      if (XM.resetFilterState) XM.resetFilterState();
      const id = Number(el.dataset.id);
      const wasFolder = S.view === 'folder';
      const prevKey = S.view;
      const curHooks = currentViewDef().hooks || {};
      if (wasFolder) { S.view = 'inbox'; S.folder = ''; S.category = ''; }
      if (!isListLoadView() && typeof curHooks.onAccountFilter === 'function') {
        const nextView = curHooks.onAccountFilter();
        if (nextView) { S.view = nextView; S.folder = ''; S.category = ''; }
      }
      S.accountId = wasFolder ? id : ((Number(S.accountId) === id) ? null : id);
      if (S.view === prevKey && typeof curHooks.resetAccountScope === 'function') curHooks.resetAccountScope();
      resetSelection();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'add-account') { closeSidebar(); XM.openWizard(); return; }
    if (action === 'settings') { closeSidebar(); XM.openSettings('accounts'); return; }
    if (action === 'logout') {
      closeSidebar();
      (async () => {
        try { await api('/api/auth/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
        XM.resetUiForAuthLoss();
        S.auth = Object.assign({}, S.auth || {}, { authenticated: false });
        XM.showLogin();
      })();
    }
  }

  /* 看板等外部入口切换视图：与侧栏「视图」点击同口径（清空筛选 / 账户 / 搜索） */
  function openView(key, opts) {
    opts = opts || {};
    if (!key || (!VIEWS[key] && !(XM.views && XM.views.get(key)))) return false;
    if (!viewSidebarFeatureOk(key)) return false;
    if (XM.resetFilterState) XM.resetFilterState();
    enterViewByKey(key, opts);
    S.folder = '';
    S.category = (opts.category && CAT_MAP[opts.category] && INBOX_VIEWS.has(key)) ? opts.category : '';
    S.accountId = (opts.accountId != null && Number.isFinite(Number(opts.accountId))) ? Number(opts.accountId) : null;
    if (Array.isArray(opts.filters) && opts.filters.length) {
      S.filters = opts.filters.map((f) => Object.assign({}, f));
      S.filterMatch = opts.filterMatch === 'any' ? 'any' : 'all';
    }
    if (opts.q != null) {
      S.q = String(opts.q).slice(0, 200);
      const inp = $id('search-input');
      if (inp) inp.value = S.q;
    } else {
      clearSearchSilent();
    }
    resetSelection();
    loadMessages();
    return true;
  }
  XM.openView = openView;

  /* ---------- 列表头部 ---------- */
  function updateSyncBtn() {
    const btn = $id('sync-btn');
    if (!btn) return;
    const def = currentViewDef() || {};
    const hooks = def.hooks || {};
    const customLabel = typeof hooks.syncLabel === 'function' ? String(hooks.syncLabel() || '') : '';
    const sync = S.overview.sync || {};
    const hasAcc = S.accountId != null;
    const acc = hasAcc ? accountById(S.accountId) : null;
    const scopeKey = hasAcc ? Number(S.accountId) : 'all';
    const syncIds = [...((sync.syncing) || []), ...((sync.pending) || [])].map(Number);
    const accountSyncing = hasAcc ? syncIds.includes(Number(S.accountId)) : syncIds.length > 0;
    const manualIds = S.manualSyncIds || new Set();
    // 自定义视图（如临时邮箱）自己管刷新状态，不显示 IMAP 同步转圈
    const syncing = customLabel ? false : (manualIds.has(scopeKey) || accountSyncing);
    const idleLabel = customLabel || (hasAcc ? '同步此邮箱' : '同步全部邮箱');
    btn.innerHTML = I('refresh', syncing ? 'spin' : '');
    btn.title = syncing ? '正在同步…' : idleLabel;
    btn.setAttribute('aria-label', syncing ? '正在同步' : idleLabel);
  }
  XM.updateSyncBtn = updateSyncBtn;

  function renderListMeta() {
    const titleEl = $id('list-title');
    const subEl = $id('list-subtitle');
    const searchClear = $id('search-clear');
    if (!titleEl) return;
    const accounts = S.overview.accounts || [];
    const acc = accountById(S.accountId);
    const counts = S.overview.counts || {};
    const v = VIEWS[S.view] || VIEWS.inbox;
    const activeLabel = S.labelId ? (S.labels || []).find((l) => Number(l.id) === Number(S.labelId)) : null;
    const activeView = S.viewId ? (S.views || []).find((x) => Number(x.id) === Number(S.viewId)) : null;
    const title = activeLabel
      ? activeLabel.name
      : (activeView ? activeView.name : (S.view === 'folder' ? (S.folder || v.label) : (acc ? (acc.display_name || acc.email) : v.label)));
    titleEl.textContent = title;
    titleEl.title = title;

    const bits = [];
    if (accounts.length === 0) {
      bits.push('连接你的第一个邮箱');
    } else {
      if (activeLabel) bits.push('标签');
      else if (activeView) {
        bits.push('智能视图');
        if (activeView.valid === false) bits.push('条件失效');
        else if (S.filters && S.filters.length) bits.push(S.filters.length + ' 个条件');
      }
      if (!activeLabel && !activeView && acc) bits.push(S.view === 'folder' ? shortAccount(acc) : v.label);
      if (S.category && CAT_MAP[S.category] && INBOX_VIEWS.has(S.view)) bits.push(CAT_MAP[S.category].label);
      const grouped = effectiveThreads() && S.messageTotal > S.total;
      if (S.q) {
        bits.push('搜索「' + S.q + '」');
        bits.push(grouped ? ('找到 ' + S.total + ' 个会话 · ' + S.messageTotal + ' 封') : ('找到 ' + S.total + ' 封'));
      } else {
        bits.push(grouped ? ('共 ' + S.total + ' 个会话 · ' + S.messageTotal + ' 封') : ('共 ' + S.total + ' 封'));
        if (S.view === 'unread') bits.push(grouped ? ('未读 ' + S.messageTotal + ' 封') : ('未读 ' + S.total));
        else if (S.view === 'starred') bits.push(S.unreadTotal ? (S.unreadTotal + ' 封未读') : '全部已读');
        else if (INBOX_VIEWS.has(S.view)) {
          if (S.category) bits.push(S.unreadTotal ? (S.unreadTotal + ' 封未读') : '全部已读');
          else if (acc) bits.push(acc.unread ? (acc.unread + ' 封未读') : '全部已读');
          else bits.push(counts.unread ? (counts.unread + ' 封未读') : '全部已读');
        }
      }
    }
    subEl.textContent = bits.join(' · ');
    if (searchClear) searchClear.hidden = !S.q;
    renderSyncBanner(accounts);
  }

  function failedSyncAccounts(accounts) {
    return (accounts || []).filter((a) => a && a.last_error && !a.is_demo);
  }

  function syncBannerSig(failed) {
    return failed.map((a) => a.id + ':' + a.last_error).join('|');
  }

  function renderSyncBanner(accounts) {
    const banner = $id('sync-banner');
    if (!banner) return;
    const failed = failedSyncAccounts(accounts);
    if (!failed.length) {
      S.syncBannerDismissed = '';
      banner.hidden = true;
      banner.innerHTML = '';
      return;
    }
    const sig = syncBannerSig(failed);
    if (S.syncBannerDismissed === sig) { banner.hidden = true; banner.innerHTML = ''; return; }
    const first = failed[0];
    const text = failed.length === 1
      ? ((first.display_name || first.email) + ' 同步失败：' + first.last_error)
      : (failed.length + ' 个邮箱同步失败：' + first.last_error);
    banner.hidden = false;
    banner.innerHTML = I('alert-triangle', 'ic-sm') + '<div class="sync-banner-text">' + esc(text) + '</div>' +
      '<button type="button" class="btn-link" data-list-action="open-account-settings">查看账户</button>' +
      '<button type="button" class="sync-banner-close" data-list-action="dismiss-sync-banner" aria-label="关闭同步失败提示">' + I('x', 'ic-sm') + '</button>';
  }

  function renderCategoryTabs() {
    const tabsEl = $id('category-tabs');
    if (!tabsEl) return;
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0 || !INBOX_VIEWS.has(S.view)) {
      tabsEl.innerHTML = '';
      tabsEl.hidden = true;
      return;
    }
    tabsEl.hidden = false;
    const catCounts = S.categoryCounts || {};
    // 星标视图会汇总已发送文件夹中 category='sent' 的邮件，不能只加六个分类的计数。
    const total = Object.keys(catCounts).reduce((a, c) => a + (c === 'promo' ? 0 : (Number(catCounts[c]) || 0)), 0);
    let html = '<button type="button" aria-pressed="' + (!S.category ? 'true' : 'false') + '" class="cat-tab' + (!S.category ? ' active' : '') + '" data-cat="">全部<span class="n">' + total + '</span></button>';
    CATS.forEach((c) => {
      const n = (S.categoryCounts && S.categoryCounts[c.key]) || 0;
      const on = S.category === c.key;
      html += '<button type="button" aria-pressed="' + (on ? 'true' : 'false') + '" class="cat-tab' + (on ? ' active' : '') + '" data-cat="' + c.key + '">' +
        '<span class="cat-dot cat-' + c.key + '"></span>' + c.label + '<span class="n">' + n + '</span></button>';
    });
    tabsEl.innerHTML = html;
  }

  function renderActiveFilters() {
    const filtersEl = $id('active-filters');
    if (!filtersEl) return;
    const acc = accountById(S.accountId);
    const chips = [];
    if (acc) chips.push('<span class="filter-chip">' + I('user', 'ic-sm') + esc(shortAccount(acc)) + '<button type="button" data-clear-account aria-label="清除账户筛选">' + I('x', 'ic-sm') + '</button></span>');
    if (S.q) chips.push('<span class="filter-chip">搜索：' + esc(S.q) + '<button type="button" data-clear-search aria-label="清除搜索">' + I('x', 'ic-sm') + '</button></span>');
    const adv = XM.filterChipsHtml ? XM.filterChipsHtml() : '';
    filtersEl.innerHTML = chips.join('') + adv;
    filtersEl.hidden = chips.length === 0 && !adv;
    if (XM.renderFilterUi) XM.renderFilterUi();
  }

  function isSelected(id) {
    id = Number(id);
    return S.scopeAll ? !S.excludedIds.has(id) : S.selectedIds.has(id);
  }

  function loadedSelectableIds() {
    const ids = [];
    const seen = new Set();
    S.items.forEach((it) => {
      const list = isThreadItem(it) ? summaryIds(it) : [Number(it.id)];
      list.forEach((id) => { if (!seen.has(id)) { seen.add(id); ids.push(id); } });
    });
    return ids;
  }

  function selectedCount() {
    if (S.scopeAll) return Math.max(0, (S.messageTotal || 0) - S.excludedIds.size);
    return S.selectedIds.size;
  }

  function renderListTools() {
    const el = $id('list-tools');
    if (!el) return;
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0 || S.items.length === 0) {
      el.hidden = true;
      el.innerHTML = '';
      return;
    }
    el.hidden = false;
    const ids = loadedSelectableIds();
    let all = ids.length > 0;
    let some = false;
    ids.forEach((id) => {
      if (isSelected(id)) some = true; else all = false;
    });
    const on = effectiveThreads();
    const unread = Math.max(0, Number(S.unreadTotal) || 0);
    const loading = !!S.listLoading;
    const readTitle = S.bulkBusy ? '正在处理当前范围的邮件…' : (loading ? '正在加载当前范围的邮件…' : (unread > 0 ? ('将当前范围的 ' + unread + ' 封未读邮件全部标为已读') : '当前范围没有未读邮件'));
    let html = '';
    if (S.selectMode) {
      html += '<label class="tool-check-label"><input type="checkbox" id="select-all" class="tool-check"' + (all ? ' checked' : '') + (S.bulkBusy ? ' disabled' : '') + ' aria-label="全选已加载的邮件"><span>全选</span></label>' +
        '<button type="button" class="tool-btn tool-select on" data-tool="toggle-select" aria-pressed="true"' + (S.bulkBusy ? ' disabled' : '') + ' title="退出选择并清空已选邮件">' + I('x', 'ic-sm') + '<span>退出选择</span></button>';
    } else {
      html += '<button type="button" class="tool-btn tool-select" data-tool="toggle-select" aria-pressed="false"' + (S.bulkBusy ? ' disabled' : '') + ' title="选择邮件以批量操作">' + I('check', 'ic-sm') + '<span>选择</span></button>' +
        '<button type="button" class="tool-btn tool-read-all' + (unread > 0 ? ' has-unread' : '') + '" data-tool="mark-all-read"' + ((unread <= 0 || S.bulkBusy || loading) ? ' disabled' : '') + ' aria-label="' + esc(readTitle) + '" title="' + esc(readTitle) + '">' + I('check', 'ic-sm') + '<span>全部已读</span>' + (unread > 0 ? '<span class="tool-count">' + unread + '</span>' : '') + '</button>';
    }
    html += '<span class="tool-spacer"></span>' +
      '<button type="button" class="tool-btn' + (on ? ' on' : '') + '" data-tool="toggle-threads" aria-pressed="' + (on ? 'true' : 'false') + '" title="' + (on ? '当前按会话聚合，点击切换为单封显示' : '当前为单封显示，点击切换为会话聚合') + '">' + I('layers', 'ic-sm') + '<span>' + (on ? '会话聚合' : '单封显示') + '</span></button>';
    el.innerHTML = html;
    const cb = el.querySelector('#select-all');
    if (cb && some && !all) cb.indeterminate = true;
  }

  function renderBulkBar() {
    const bulkEl = $id('bulk-bar');
    if (!bulkEl) return;
    if (S.bulkBusy && S.bulkProgress) {
      const p = S.bulkProgress;
      bulkEl.hidden = false;
      bulkEl.innerHTML = '<span class="bulk-count"><span class="bulk-spin">' + I('loader', 'ic-sm spin') + '</span>正在处理… 已处理 ' + p.done + (p.total ? (' / ' + p.total) : '') + ' 封</span><span class="bulk-spacer"></span>';
      return;
    }
    const nSel = selectedCount();
    if (nSel <= 0) {
      if (S.scopeAll) { S.scopeAll = false; S.excludedIds.clear(); }
      bulkEl.hidden = true;
      bulkEl.innerHTML = '';
      return;
    }
    bulkEl.hidden = false;
    const isTrash = S.view === 'trash';
    const loaded = loadedSelectableIds();
    const loadedAllSelected = loaded.length > 0 && loaded.every((id) => isSelected(id));
    const canSelectAll = !S.scopeAll && loadedAllSelected && S.messageTotal > loaded.length;
    const targets = moveFolderTargets();
    const inJunk = S.view === 'junk';
    let menu = '<div class="bulk-menu" role="menu" data-bulk-menu-panel="move" hidden>' +
      '<div class="menu-label">移动到</div>' +
      (S.view !== 'archive' ? '<button type="button" class="menu-item" role="menuitem" data-bulk="archive">' + I('archive', 'ic-sm') + '归档</button>' : '') +
      (inJunk
        ? '<button type="button" class="menu-item" role="menuitem" data-bulk="notjunk">' + I('inbox', 'ic-sm') + '移回收件箱</button>'
        : '<button type="button" class="menu-item" role="menuitem" data-bulk="junk">' + I('alert-triangle', 'ic-sm') + '标为垃圾邮件</button>') +
      (targets.length
        ? '<div class="menu-sep"></div><div class="menu-label">文件夹</div>' +
          targets.map((name) => '<button type="button" class="menu-item" role="menuitem" data-bulk="move" data-folder="' + esc(name) + '">' + I('folder', 'ic-sm') + '<span>' + esc(folderLeaf(name)) + '</span></button>').join('')
        : '') +
      '</div>';
    const labels = S.labels || [];
    const labelMenu = featureOn('labels') ? '<div class="bulk-menu bulk-menu-labels" role="menu" data-bulk-menu-panel="label" hidden>' +
      (labels.length
        ? '<div class="menu-label">添加标签</div>' +
          labels.map((l) => '<button type="button" class="menu-item" role="menuitem" data-bulk="add_label" data-label-id="' + l.id + '"><span class="label-dot" style="background:' + esc(l.color) + '"></span><span>' + esc(l.name) + '</span></button>').join('') +
          '<div class="menu-sep"></div><div class="menu-label">移除标签</div>' +
          labels.map((l) => '<button type="button" class="menu-item" role="menuitem" data-bulk="remove_label" data-label-id="' + l.id + '"><span class="label-dot" style="background:' + esc(l.color) + '"></span><span>' + esc(l.name) + '</span></button>').join('')
        : '<div class="menu-empty">还没有标签</div>') +
      '<div class="menu-sep"></div><button type="button" class="menu-item" role="menuitem" data-bulk="manage-labels">' + I('tag', 'ic-sm') + '<span>管理标签…</span></button>' +
      '</div>' : '';
    const snoozeTitle = S.scopeAll ? '全选范围不支持稍后提醒，请取消全选后选择具体邮件' : '设置稍后提醒';
    let html = '<span class="bulk-count">' + (S.scopeAll ? ('已选全部 ' + nSel + ' 封') : ('已选 ' + nSel + ' 封')) + '</span>' +
      '<button type="button" class="bulk-btn" data-bulk="read">' + I('check', 'ic-sm') + '标为已读</button>' +
      '<button type="button" class="bulk-btn" data-bulk="unread">' + I('mail', 'ic-sm') + '标为未读</button>' +
      '<button type="button" class="bulk-btn" data-bulk="star">' + I('star', 'ic-sm') + '加星标</button>' +
      (featureOn('snooze') ? '<button type="button" class="bulk-btn" data-bulk="snooze" title="' + esc(snoozeTitle) + '"' + (S.scopeAll ? ' aria-disabled="true"' : '') + '>' + I('clock', 'ic-sm') + '稍后</button>' : '') +
      (featureOn('labels') ? '<button type="button" class="bulk-btn bulk-label-btn" data-bulk-menu="label" aria-haspopup="menu" aria-expanded="false">' + I('tag', 'ic-sm') + '标签 ▾</button>' : '') +
      (S.view !== 'archive' ? '<button type="button" class="bulk-btn" data-bulk="archive">' + I('archive', 'ic-sm') + '归档</button>' : '') +
      '<button type="button" class="bulk-btn bulk-move-btn" data-bulk-menu="move" aria-haspopup="menu" aria-expanded="false">' + I('folder', 'ic-sm') + '移动到 ▾</button>' +
      menu + labelMenu;
    if (canSelectAll) html += '<button type="button" class="bulk-btn bulk-scope" data-bulk="select-all-scope">选择全部 ' + S.messageTotal + ' 封</button>';
    html += '<span class="bulk-spacer"></span>' +
      '<button type="button" class="bulk-btn danger" data-bulk="delete">' + I('trash', 'ic-sm') + (isTrash ? '永久删除' : '删除') + '</button>' +
      '<button type="button" class="bulk-btn bulk-close" data-bulk="clear" aria-label="取消选择" title="取消选择">' + I('x', 'ic-sm') + '</button>';
    bulkEl.innerHTML = html;
  }

  function moveFolderTargets() {
    const names = [];
    (S.overview.folders || []).forEach((f) => {
      if (f.role !== 'custom') return;
      if (S.accountId != null && Number(f.account_id) !== Number(S.accountId)) return;
      if (S.view === 'folder' && S.folder === f.name && Number(S.accountId) === Number(f.account_id)) return;
      if (!names.includes(f.name)) names.push(f.name);
    });
    return names;
  }

  function hideBulkMenu() {
    const bar = $id('bulk-bar');
    if (!bar) return;
    bar.querySelectorAll('.bulk-menu').forEach((m) => { m.hidden = true; });
    bar.querySelectorAll('[data-bulk-menu]').forEach((b) => b.setAttribute('aria-expanded', 'false'));
  }
  XM.hideBulkMenu = hideBulkMenu;

  function toggleBulkMenu(btn) {
    const bar = $id('bulk-bar');
    if (!bar) return;
    const which = btn.dataset.bulkMenu || '';
    const m = bar.querySelector('.bulk-menu[data-bulk-menu-panel="' + which + '"]');
    if (!m) return;
    const open = m.hidden;
    hideBulkMenu();
    if (open) {
      m.hidden = false;
      btn.setAttribute('aria-expanded', 'true');
      const first = m.querySelector('.menu-item');
      if (first) setTimeout(() => { try { first.focus({ preventScroll: true }); } catch (e) { /* ignore */ } }, 0);
    }
  }

  function applyListPaneMode() {
    const def = currentViewDef();
    const layout = def.layout || {};
    const modeClasses = new Set(['files-mode', 'dashboard-mode']);
    const appClasses = new Set(['dashboard-mode']);
    const containerIds = new Set(['attachment-center', 'dashboard-center']);
    if (XM.views) {
      XM.views.list().forEach((d) => {
        const l = d.layout || {};
        if (l.modeClass) modeClasses.add(l.modeClass);
        if (l.appClass) appClasses.add(l.appClass);
        if (l.containerId) containerIds.add(l.containerId);
      });
    }
    const customMode = !layout.modeClass && viewCaps().listChrome === false;
    const pane = document.querySelector('.list-pane');
    if (pane) {
      modeClasses.forEach((cls) => pane.classList.toggle(cls, cls === layout.modeClass));
      pane.classList.toggle('custom-view-mode', customMode);
      pane.setAttribute('aria-label', layout.ariaLabel || '邮件列表');
    }
    containerIds.forEach((cid) => {
      const el = $id(cid);
      if (el) el.hidden = cid !== layout.containerId;
    });
    const app = $id('app');
    if (app) appClasses.forEach((cls) => app.classList.toggle(cls, cls === layout.appClass));
  }
  XM.applyListPaneMode = applyListPaneMode;

  function renderListHeader() {
    if (!$id('list-title')) return;
    applyListPaneMode();
    if (!isListLoadView()) {
      const hooks = currentViewDef().hooks || {};
      if (typeof hooks.renderHeader === 'function') hooks.renderHeader();
      updateSyncBtn();
      return;
    }
    renderListMeta();
    renderCategoryTabs();
    renderActiveFilters();
    renderListTools();
    renderBulkBar();
    updateSyncBtn();
  }
  XM.renderListHeader = renderListHeader;

  /* ---------- 选择 ---------- */
  function setIdsSelected(ids, checked) {
    ids.forEach((raw) => {
      const id = Number(raw);
      if (S.scopeAll) {
        if (checked) S.excludedIds.delete(id); else S.excludedIds.add(id);
      } else if (checked) {
        S.selectedIds.add(id);
      } else {
        S.selectedIds.delete(id);
      }
    });
  }

  function syncSelectionDom() {
    const listEl = $id('message-list');
    if (!listEl) return;
    listEl.querySelectorAll('.msg-row').forEach((row) => {
      const loc = findRow(Number(row.dataset.id));
      if (loc) updateRowEl(row, loc.item, loc.child);
    });
  }

  function clearSelection() {
    resetSelection();
    syncSelectionDom();
    renderListHeader();
  }

  function toggleSelectMode() {
    if (S.bulkBusy) return;
    if (S.selectMode) {
      resetSelection();
    } else {
      S.selectMode = true;
      document.body.classList.add('select-mode');
    }
    syncSelectionDom();
    renderListHeader();
    if (XM.announce) XM.announce(S.selectMode ? '选择模式：点击邮件即可勾选' : '已退出选择模式');
  }

  function rowSelectionIds(row, id) {
    if (row && row.classList.contains('thread-summary')) {
      const it = S.items.find((x) => Number(x.id) === id);
      if (it && isThreadItem(it) && (Number(it.thread_count) || 0) > 1) return summaryIds(it);
    }
    return [id];
  }

  function toggleRowSelected(row) {
    if (!row) return;
    const id = Number(row.dataset.id);
    const ids = rowSelectionIds(row, id);
    const next = !ids.every((x) => isSelected(x));
    setIdsSelected(ids, next);
    syncSelectionDom();
    renderListHeader();
  }

  function setAllLoadedSelected(checked) {
    const ids = loadedSelectableIds();
    if (S.scopeAll) {
      if (checked) {
        ids.forEach((id) => S.excludedIds.delete(id));
      } else {
        S.scopeAll = false;
        S.excludedIds.clear();
        S.selectedIds.clear();
      }
    } else if (checked) {
      ids.forEach((id) => S.selectedIds.add(id));
    } else {
      S.selectedIds.clear();
    }
    syncSelectionDom();
    renderListHeader();
  }

  /* ---------- 加载与渲染列表 ---------- */
  function clearSearchSilent() {
    clearTimeout(S.searchTimer);
    S.searchTimer = null;
    S.q = '';
    const inp = $id('search-input');
    if (inp) inp.value = '';
  }

  function renderListSkeleton() {
    if (!isListLoadView()) return;
    const listEl = $id('message-list');
    if (!listEl) return;
    listEl.removeAttribute('role');
    let html = '<div class="list-skeleton">';
    for (let i = 0; i < 6; i++) {
      html += '<div class="skel-row"><div class="skel skel-avatar"></div><div><div class="skel skel-line w40"></div><div class="skel skel-line w90"></div><div class="skel skel-line w70"></div></div></div>';
    }
    html += '</div>';
    listEl.innerHTML = html;
  }

  function captureAnchor(listEl) {
    if (!listEl) return null;
    const top = listEl.getBoundingClientRect().top;
    const rows = listEl.querySelectorAll('.msg-row');
    for (let i = 0; i < rows.length; i++) {
      const r = rows[i].getBoundingClientRect();
      if (r.bottom > top + 1) return { id: rows[i].dataset.id, top: r.top - top };
    }
    return null;
  }

  function restoreAnchor(listEl, anchor) {
    if (!listEl || !anchor) return;
    const row = listEl.querySelector('.msg-row[data-id="' + anchor.id + '"]');
    if (!row) return;
    const top = listEl.getBoundingClientRect().top;
    const delta = (row.getBoundingClientRect().top - top) - anchor.top;
    if (Math.abs(delta) > 1) listEl.scrollTop += delta;
  }

  function renderListKeepScroll() {
    const listEl = $id('message-list');
    const anchor = captureAnchor(listEl);
    renderList();
    restoreAnchor(listEl, anchor);
    resetListScrollTracking(listEl);
  }

  function listParams(offset, limit, opts) {
    opts = opts || {};
    const params = new URLSearchParams();
    params.set('view', S.view);
    params.set('limit', String(limit));
    if (opts.cursor) params.set('cursor', opts.cursor);
    else params.set('offset', String(offset));
    if (S.view === 'folder' && S.folder) params.set('folder', S.folder);
    if (S.category) params.set('category', S.category);
    if (S.accountId != null) params.set('account_id', String(S.accountId));
    if (S.q) params.set('q', S.q);
    if (effectiveThreads()) params.set('threads', '1');
    if (XM.decorateFilterParams) XM.decorateFilterParams(params, opts);
    return params;
  }

  function pruneSelection() {
    if (S.scopeAll) return;
    const ids = new Set();
    S.items.forEach((it) => {
      if (isThreadItem(it)) summaryIds(it).forEach((id) => ids.add(id));
      else ids.add(Number(it.id));
    });
    Object.keys(S.threadChildren).forEach((k) => {
      const arr = S.threadChildren[k];
      if (Array.isArray(arr)) arr.forEach((c) => ids.add(Number(c.id)));
    });
    S.selectedIds.forEach((id) => { if (!ids.has(id)) S.selectedIds.delete(id); });
    S.excludedIds.forEach((id) => { if (!ids.has(id)) S.excludedIds.delete(id); });
  }

  async function loadMessages(opts) {
    opts = opts || {};
    renderSidebar();
    if (!isListLoadView()) {
      if (S.attachViewer && S.attachViewer.key) {
        closeAttachmentPreview({ skipHistory: true, keepReading: true, skipRender: true });
      }
      applyListPaneMode();
      closeReader({ skipHistory: true });
      const hooks = currentViewDef().hooks || {};
      if (typeof hooks.load === 'function') return hooks.load(opts);
      return false;
    }
    if (S.attachViewer && S.attachViewer.key) closeAttachmentPreview({ skipHistory: true });
    applyListPaneMode();
    const filesPaneEl = $id('reader-pane');
    if (filesPaneEl && filesPaneEl.querySelector('.acf-view')) renderReader();
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) {
      S.items = [];
      S.total = 0;
      S.messageTotal = 0;
      S.unreadTotal = 0;
      S.threaded = false;
      S.categoryCounts = {};
      S.asOfId = 0;
      S.nextCursor = '';
      S.listLoading = false;
      S.appending = false;
      resetSelection();
      renderListHeader();
      renderList();
      resetListScrollChrome();
      resetListScrollTracking(null);
      return true;
    }
    if (opts.append) {
      if (S.appending || S.listLoading) return false;
      const seq = S.listSeq;
      const ver = stateVersion;
      const appendSeq = ++S.appendSeq;
      S.appending = true;
      const params = listParams(S.items.length, S.limit, { asOfId: S.asOfId || undefined, cursor: S.nextCursor || undefined });
      try {
        const res = await api('/api/messages?' + params.toString());
        if (seq !== S.listSeq) return false;
        if (ver !== stateVersion) { if (S.appendSeq === appendSeq) S.appending = false; return false; }
        const existing = new Set(S.items.map((i) => Number(i.id)));
        const fresh = (res.items || []).filter((i) => !existing.has(Number(i.id)));
        S.items = S.items.concat(fresh);
        S.total = res.total;
        S.messageTotal = res.message_total != null ? res.message_total : res.total;
        S.unreadTotal = res.unread_total != null ? (Number(res.unread_total) || 0) : 0;
        S.threaded = !!res.threaded;
        S.categoryCounts = res.category_counts || {};
        if (res.as_of_id) S.asOfId = Number(res.as_of_id);
        S.nextCursor = res.next_cursor || '';
        S.appending = false;
        pruneSelection();
        renderListHeader();
        appendListRows(fresh);
        if (S.threaded && S.expandedThreads.size) {
          fresh.forEach((item) => {
            const key = item.thread_key;
            if (key && S.expandedThreads.has(key) && S.threadChildren[key] === undefined && !S.threadLoading[key]) loadThreadChildren(key);
          });
        }
        if (S.detail) updateReaderToolbar();
        return true;
      } catch (e) {
        if (S.appendSeq === appendSeq) S.appending = false;
        if (seq !== S.listSeq) return false;
        if (e.status === 401 || e.canceled) return false;
        toast(e.message || '加载更多失败', 'error', 3500);
        return false;
      }
    }

    const seq = ++S.listSeq;
    const ver = stateVersion;
    if (S.listAbort) { try { S.listAbort.abort(); } catch (e) { /* ignore */ } }
    const ctrl = new AbortController();
    S.listAbort = ctrl;
    S.appending = false;
    const keepCount = !!opts.keepCount;
    const target = keepCount ? Math.min(300, Math.max(S.limit, S.items.length)) : S.limit;
    if (!opts.silent && !keepCount) {
      S.listLoading = true;
      S.unreadTotal = 0;
      S.threadChildren = {};
      S.threadErrors = {};
      S.threadLoading = {};
      S.threadTotals = {};
      S.threadMoreLoading = {};
      renderListHeader();
      renderListSkeleton();
    }
    const listEl = $id('message-list');
    const anchor = (opts.preserveScroll || keepCount) && listEl ? captureAnchor(listEl) : null;
    try {
      let items = [];
      let res = null;
      let offset = 0;
      let asOf = 0;
      let cursor = '';
      while (offset < target) {
        const chunk = Math.min(100, target - offset);
        const params = listParams(offset, chunk, { asOfId: asOf || undefined, cursor: cursor || undefined });
        res = await api('/api/messages?' + params.toString(), { signal: ctrl.signal });
        if (seq !== S.listSeq) return false;
        if (!asOf && res.as_of_id) asOf = Number(res.as_of_id) || 0;
        const batch = res.items || [];
        items = items.concat(batch);
        offset += batch.length;
        const nextCursor = res.next_cursor || '';
        if (batch.length < chunk || offset >= (res.total || 0)) { cursor = nextCursor; break; }
        if (!nextCursor) { cursor = ''; break; }
        cursor = nextCursor;
      }
      if (seq !== S.listSeq) return false;
      if ((opts.silent || keepCount) && ver !== stateVersion) return false;
      S.items = items;
      S.total = res ? res.total : 0;
      S.messageTotal = res && res.message_total != null ? res.message_total : S.total;
      S.unreadTotal = res && res.unread_total != null ? (Number(res.unread_total) || 0) : 0;
      S.threaded = !!(res && res.threaded);
      S.categoryCounts = (res && res.category_counts) || {};
      S.asOfId = asOf || (res && res.as_of_id ? Number(res.as_of_id) : 0);
      S.nextCursor = cursor || '';
      S.listLoading = false;
      pruneSelection();
      const keys = new Set(S.items.map((i) => i.thread_key).filter(Boolean));
      Array.from(S.expandedThreads).forEach((k) => { if (!keys.has(k)) S.expandedThreads.delete(k); });
      Object.keys(S.threadChildren).forEach((k) => {
        if (!keys.has(k)) { delete S.threadChildren[k]; delete S.threadErrors[k]; }
      });
      Object.keys(S.threadTotals).forEach((k) => { if (!keys.has(k)) delete S.threadTotals[k]; });
      Object.keys(S.threadMoreLoading).forEach((k) => { if (!keys.has(k)) delete S.threadMoreLoading[k]; });
      if (S.selectedId && !findRow(S.selectedId) && !opts.keepDetail) {
        closeReader({ skipHistory: true });
      }
      if (!opts.silent && !keepCount) S.pendingListRefresh = false;
      renderListHeader();
      renderList();
      if (anchor) restoreAnchor(listEl, anchor);
      else if (listEl && !opts.preserveScroll) listEl.scrollTop = 0;
      if (!opts.preserveScroll && !keepCount) resetListScrollChrome();
      resetListScrollTracking(listEl);
      syncUrlState();
      if (S.threaded && S.expandedThreads.size) {
        Array.from(S.expandedThreads).forEach((key) => {
          if (S.threadChildren[key] === undefined && !S.threadLoading[key]) loadThreadChildren(key);
        });
      }
      if (S.detail) updateReaderToolbar();
      return true;
    } catch (e) {
      if (seq !== S.listSeq) return false;
      S.listLoading = false;
      if (e.canceled || e.status === 401) return false;
      if (opts.silent || keepCount) return false;
      renderListError(e.message || '加载失败');
      return false;
    }
  }
  XM.loadMessages = loadMessages;

  async function loadMore() {
    if (!isListLoadView()) return;
    if (S.appending || S.listLoading || S.items.length >= S.total) return;
    await loadMessages({ append: true });
  }
  XM.loadMore = loadMore;

  function refreshLoaded() {
    return loadMessages({ silent: true, preserveScroll: true, keepDetail: true, keepCount: true });
  }
  XM.refreshLoaded = refreshLoaded;

  function renderListError(msg) {
    if (!isListLoadView()) return;
    const listEl = $id('message-list');
    if (!listEl) return;
    listEl.removeAttribute('role');
    listEl.innerHTML = '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
      '<h3>邮件加载失败</h3><p>' + esc(msg || '请稍后重试') + '</p>' +
      '<div class="empty-actions"><button type="button" class="btn btn-secondary" data-list-action="retry-load">' + I('refresh') + '重试</button></div></div>';
  }

  function onboardingHtml() {
    return '<div class="empty-state">' +
      '<div class="empty-art">' + emptyArt('onboard') + '</div>' +
      '<h3>把所有邮箱收进一个收件箱</h3>' +
      '<p>支持 Gmail、Outlook、QQ、163、iCloud 等主流邮箱。添加后自动同步，并按重要、验证码、账单等分类整理。</p>' +
      '<div class="onboard-steps">' +
      '<div class="onboard-step"><span class="n">1</span><span>选择邮箱服务商，填写授权码或授权登录</span></div>' +
      '<div class="onboard-step"><span class="n">2</span><span>自动同步最近邮件，统一阅读与回复</span></div>' +
      '<div class="onboard-step"><span class="n">3</span><span>凭据加密保存在本机，正文沙箱隔离渲染</span></div>' +
      '</div>' +
      '<div class="empty-actions"><button type="button" class="btn btn-primary btn-lg" data-list-action="open-wizard">' + I('plus') + '添加邮箱账户</button></div>' +
      '</div>';
  }

  function hiddenPromoCount() {
    if (!INBOX_VIEWS.has(S.view) || S.category) return 0;
    return Math.max(0, Number(S.categoryCounts && S.categoryCounts.promo) || 0);
  }

  function showPromoButton(n) {
    return '<button type="button" class="btn btn-secondary" data-list-action="show-promo">查看推广（' + n + '）</button>';
  }

  function listEmptyHtml() {
    const hiddenPromo = hiddenPromoCount();
    if (S.q) {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
        '<h3>没有找到相关邮件</h3><p>' +
        (hiddenPromo
          ? '主视图里没有与「' + esc(S.q) + '」匹配的邮件；「推广」分类中另有 ' + hiddenPromo + ' 封匹配邮件。'
          : '没有与「' + esc(S.q) + '」匹配的邮件，换个关键词或清除搜索条件试试。') +
        '</p><div class="empty-actions">' + (hiddenPromo ? showPromoButton(hiddenPromo) : '') +
        '<button type="button" class="btn btn-secondary" data-list-action="clear-search">清除搜索</button></div></div>';
    }
    const activeLabel = S.labelId ? (S.labels || []).find((l) => Number(l.id) === Number(S.labelId)) : null;
    if (S.labelId && !activeLabel) {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
        '<h3>标签不存在</h3><p>这个标签可能已被删除。可以回到收件箱继续查看邮件。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-primary" data-list-action="back-inbox">回到收件箱</button></div></div>';
    }
    if (activeLabel) {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
        '<h3>标签「' + esc(activeLabel.name) + '」里还没有邮件</h3><p>在邮件阅读器或列表中为邮件添加这个标签，它们会汇总到这里。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-secondary" data-list-action="clear-filters">查看全部邮件</button></div></div>';
    }
    if (S.filters && S.filters.length) {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
        '<h3>没有符合筛选条件的邮件</h3><p>当前范围里没有匹配这些条件的邮件。可以调整条件、放宽匹配方式，或清除筛选。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-primary" data-open-filters>' + I('edit', 'ic-sm') + '编辑筛选</button>' +
        '<button type="button" class="btn btn-secondary" data-list-action="clear-filters">清除筛选</button></div></div>';
    }
    if (S.view === 'snoozed') {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('done') + '</div>' +
        '<h3>没有稍后提醒的邮件</h3><p>在邮件阅读器或批量操作里选择「稍后提醒」，到点后邮件会回到收件箱并提醒你。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-primary" data-list-action="back-inbox">回到收件箱</button></div></div>';
    }
    if (S.view === 'all') {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
        '<h3>还没有任何邮件</h3><p>同步邮箱后，所有账户的邮件会汇总显示在这里。</p>' +
        '<div class="empty-actions">' + syncEmptyButton() + '</div></div>';
    }
    if (S.view === 'unread') {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('done') + '</div>' +
        '<h3>未读邮件清零了</h3><p>' +
        (hiddenPromo ? ('主视图的未读邮件都已处理；「推广」分类中另有 ' + hiddenPromo + ' 封未读邮件。') : '所有邮件都已读。给自己泡杯茶，或者写一封新的邮件。') +
        '</p>' +
        '<div class="empty-actions">' + (hiddenPromo ? showPromoButton(hiddenPromo) : '') +
        '<button type="button" class="btn btn-primary" data-list-action="compose">' + I('compose') + '写邮件</button></div></div>';
    }
    if (S.view === 'folder') {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
        '<h3>「' + esc(folderLeaf(S.folder) || '文件夹') + '」里还没有邮件</h3><p>同步这个邮箱后，该文件夹里的邮件会出现在这里；也可以在收件箱里把邮件移动过来。</p>' +
        '<div class="empty-actions">' + syncEmptyButton() + '<button type="button" class="btn btn-secondary" data-list-action="back-inbox">回到收件箱</button></div></div>';
    }
    if (S.view === 'sent' || S.view === 'archive' || S.view === 'junk' || S.view === 'trash') {
      const info = {
        sent: ['还没有已发送的邮件', '发出的邮件会保存在这里，并同步到服务器的已发送文件夹。'],
        archive: ['归档里还没有邮件', '在收件箱里把处理完的邮件归档，让收件箱保持清爽。'],
        junk: ['垃圾邮件文件夹是空的', '被标为垃圾的邮件会移到这里，可随时移回收件箱。'],
        trash: ['废纸篓是空的', '删除的邮件会先移到这里；在废纸篓里再次删除才会彻底清除。'],
      }[S.view];
      const art = (S.view === 'trash' || S.view === 'junk') ? 'done' : 'default';
      return '<div class="empty-state"><div class="empty-art">' + emptyArt(art) + '</div>' +
        '<h3>' + info[0] + '</h3><p>' + info[1] + '</p>' +
        '<div class="empty-actions">' + syncEmptyButton() + '<button type="button" class="btn btn-secondary" data-list-action="back-inbox">回到收件箱</button></div></div>';
    }
    if (S.category) {
      const c = CAT_MAP[S.category];
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('done') + '</div>' +
        '<h3>「' + (c ? c.label : '') + '」分类已清空</h3><p>当前范围内没有这一类的邮件。可以切换其他分类，或者同步一下邮箱。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-secondary" data-list-action="clear-filters">查看全部邮件</button>' + syncEmptyButton() + '</div></div>';
    }
    if (S.view === 'starred') {
      const accFiltered = S.accountId != null;
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
        '<h3>' + (hiddenPromo ? '星标主视图暂无邮件' : (accFiltered ? '这个邮箱还没有星标的邮件' : '还没有星标的邮件')) + '</h3><p>' +
        (hiddenPromo
          ? '主视图里没有星标邮件；「推广」分类中另有 ' + hiddenPromo + ' 封星标邮件。'
          : (accFiltered
            ? '在邮件列表或阅读器里点击星标，这个邮箱中收件箱、归档和其他文件夹的星标邮件都会汇总到这里。'
            : '在邮件列表或阅读器里点击星标，收件箱、归档和其他文件夹中的星标邮件都会汇总到这里。')) +
        '</p><div class="empty-actions">' + (hiddenPromo ? showPromoButton(hiddenPromo) : '') +
        '<button type="button" class="btn btn-primary" data-list-action="back-inbox">回到收件箱</button></div></div>';
    }
    const filtered = S.accountId != null;
    return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
      '<h3>' + (filtered ? (hiddenPromo ? '这个邮箱没有其他邮件' : '这个邮箱还没有邮件') : (hiddenPromo ? '收件箱里没有其他邮件' : '收件箱空空的')) + '</h3>' +
      '<p>' + (hiddenPromo
        ? '带有「推广」标签的邮件已收进「推广」分类，不再显示在收件箱、未读、星标等主视图。'
        : (filtered ? '试试同步这个账户，或切换到「所有邮箱」查看其他邮件。' : '同步完成后，新邮件会出现在这里。也可以先写一封邮件。')) + '</p>' +
      '<div class="empty-actions">' +
      (hiddenPromo ? showPromoButton(hiddenPromo) : '') +
      (filtered ? '<button type="button" class="btn btn-secondary" data-list-action="clear-filters">查看所有邮箱</button>' : '') +
      syncEmptyButton() +
      '<button type="button" class="btn btn-secondary" data-list-action="compose">' + I('compose') + '写邮件</button>' +
      '</div></div>';
  }

  function syncEmptyButton() {
    const label = S.accountId != null ? '同步此邮箱' : '同步邮箱';
    return '<button type="button" class="btn btn-primary" data-list-action="sync">' + I('refresh') + label + '</button>';
  }

  function rowSelection(item, child) {
    if (child) return { checked: isSelected(item.id), indeterminate: false };
    if (isThreadItem(item)) {
      const ids = summaryIds(item);
      let n = 0;
      ids.forEach((id) => { if (isSelected(id)) n++; });
      return { checked: n > 0 && n === ids.length, indeterminate: n > 0 && n < ids.length };
    }
    return { checked: isSelected(item.id), indeterminate: false };
  }

  function rowAriaLabel(item, child) {
    const acc = accountById(item.account_id);
    const unread = child ? !item.seen : itemUnread(item);
    const flagged = child ? !!item.flagged : itemFlagged(item);
    const thread = !child && isThreadItem(item) && (Number(item.thread_count) || 0) > 1;
    const sender = item.sender_name || item.sender_email || '未知发件人';
    const bits = [];
    if (unread) bits.push('未读');
    if (flagged) bits.push('已星标');
    if (thread) bits.push('会话 ' + item.thread_count + ' 封');
    if (acc) bits.push(shortAccount(acc));
    if (item.has_attachments) bits.push('含附件');
    if (item.snoozed_until) bits.push('稍后提醒：' + fmtFull(item.snoozed_until));
    if (Array.isArray(item.labels) && item.labels.length) bits.push('标签：' + item.labels.map((l) => l.name).join('、'));
    const cat = catInfo(item.category);
    if (cat && cat.label) bits.push(cat.label);
    const when = fmtTime(item.date_ts);
    if (when) bits.push(when);
    return sender + '：' + (item.subject || '无主题') + '，' + bits.join('，');
  }

  function rowHtml(item, child, threadKey) {
    const acc = accountById(item.account_id);
    const active = Number(item.id) === Number(S.selectedId);
    const unread = child ? !item.seen : itemUnread(item);
    const flagged = child ? !!item.flagged : itemFlagged(item);
    const thread = !child && isThreadItem(item) && (Number(item.thread_count) || 0) > 1;
    const sel = rowSelection(item, !!child);
    const cat = catInfo(item.category);
    const sender = item.sender_name || item.sender_email || '未知发件人';
    const av = avatarStyle(sender + item.sender_email);
    const expanded = thread && item.thread_key && S.expandedThreads.has(item.thread_key);
    const label = rowAriaLabel(item, !!child);
    const checkLabel = (thread ? '选择会话' : '选择邮件') + '：' + (item.subject || '无主题') + '（' + sender + '）';
    let html = '<article class="msg-row' + (child ? ' msg-child' : '') + (thread ? ' thread-summary' : '') + (active ? ' active' : '') + (unread ? ' unread' : '') + (sel.checked ? ' checked' : '') + (sel.indeterminate ? ' partial' : '') + '" data-id="' + item.id + '"' + (child && threadKey ? ' data-thread-for="' + esc(threadKey) + '"' : '') + (active ? ' aria-current="true"' : '') + ' tabindex="0" role="listitem" aria-label="' + esc(label) + '">';
    html += '<input type="checkbox" class="row-check" data-id="' + item.id + '"' + (sel.checked ? ' checked' : '') + (sel.indeterminate ? ' data-indeterminate="1" aria-checked="mixed"' : '') + ' aria-label="' + esc(checkLabel) + '">';
    if (!child) html += '<span class="avatar" style="' + av + '" aria-hidden="true">' + esc(initialOf(item.sender_name, item.sender_email)) + '</span>';
    html += '<div class="msg-main">';
    html += '<div class="msg-top">' + (unread ? '<span class="unread-dot"></span>' : '') +
      '<span class="msg-sender">' + esc(sender) + '</span>' +
      (thread ? '<span class="thread-count" title="会话内 ' + item.thread_count + ' 封邮件">' + item.thread_count + '</span>' : '') +
      (acc ? '<span class="msg-acct" title="' + esc(acc.email) + '"><i style="background:' + esc(acc.color) + '"></i><span class="msg-acct-name">' + esc(shortAccount(acc)) + '</span></span>' : '') +
      '<span class="msg-time">' + esc(fmtTime(item.date_ts)) + '</span>' +
      (thread ? '<button type="button" class="thread-toggle" data-thread-toggle="' + esc(item.thread_key) + '" aria-expanded="' + (expanded ? 'true' : 'false') + '" aria-label="' + (expanded ? '收起会话' : '展开会话') + '" title="' + (expanded ? '收起会话' : '展开会话') + '">' + I(expanded ? 'chevron-up' : 'chevron-down', 'ic-sm') + '</button>' : '') +
      '</div>';
    html += '<div class="msg-subject"><span class="subj-text">' + esc(item.subject || '（无主题）') + '</span>' +
      (item.code_value ? '<button type="button" class="code-pill" data-copy-code="' + esc(item.code_value) + '" title="点击复制验证码">' + esc(item.code_value) + '</button>' : '') +
      '</div>';
    html += '<div class="msg-snippet">' + esc(item.snippet || '（无正文预览）') + '</div>';
    html += '<div class="msg-foot"><span class="cat-badge cat-' + esc(item.category) + '"><span class="dot"></span>' + esc(cat.label) + '</span>' +
      (XM.itemLabelsHtml ? XM.itemLabelsHtml(item) : '') +
      (item.snoozed_until ? '<span class="snooze-badge" title="稍后提醒：' + esc(fmtFull(item.snoozed_until)) + '">' + I('clock', 'ic-sm') + '<span>' + esc(fmtTime(item.snoozed_until)) + '</span></span>' : '') +
      '<span class="spacer"></span>' +
      (item.has_attachments ? '<span class="foot-ic" title="含附件">' + I('paperclip', 'ic-sm') + '</span>' : '') +
      '<button type="button" class="star-btn' + (flagged ? ' on' : '') + '" data-row-star="' + item.id + '" aria-label="' + (flagged ? '取消星标' : '加星标') + '" aria-pressed="' + (flagged ? 'true' : 'false') + '" title="' + (flagged ? '取消星标' : '加星标') + '">' + I(flagged ? 'star-filled' : 'star', 'ic-sm') + '</button>' +
      '</div></div></article>';
    return html;
  }

  function threadChildrenHtml(item) {
    const key = item.thread_key;
    if (S.threadLoading[key] || S.threadChildren[key] === undefined) {
      return '<div class="thread-loading" role="status" data-thread-for="' + esc(key) + '">' + I('loader', 'ic-sm spin') + '<span>正在加载会话…</span></div>';
    }
    if (S.threadChildren[key] === null) {
      return '<div class="thread-error" data-thread-for="' + esc(key) + '">' + I('alert-circle', 'ic-sm') + '<span>' + esc(S.threadErrors[key] || '会话加载失败') + '</span><button type="button" class="btn-link" data-thread-retry="' + esc(key) + '">重试</button></div>';
    }
    const kids = (S.threadChildren[key] || []).filter((c) => Number(c.id) !== Number(item.id));
    let html = '';
    kids.forEach((c) => { html += rowHtml(c, true, key); });
    const loaded = (S.threadChildren[key] || []).length;
    const total = Number(S.threadTotals[key]) || 0;
    if (total > loaded) {
      const remaining = total - loaded;
      html += '<div class="load-more" data-thread-for="' + esc(key) + '">' +
        '<button type="button" class="btn btn-secondary btn-sm" data-thread-more="' + esc(key) + '"' +
        (S.threadMoreLoading[key] ? ' disabled' : '') + '>' +
        (S.threadMoreLoading[key] ? '正在加载…' : ('加载更多（还有 ' + remaining + ' 封）')) +
        '</button></div>';
    }
    return html;
  }

  function threadExpanded(item) {
    return !!(isThreadItem(item) && (Number(item.thread_count) || 0) > 1 && item.thread_key && S.expandedThreads.has(item.thread_key));
  }

  function footerHtml() {
    const grouped = S.threaded && S.messageTotal > S.total;
    if (S.items.length < S.total) {
      const rest = S.total - S.items.length;
      return '<div class="load-more"><button type="button" class="btn btn-secondary btn-sm" data-list-action="load-more">' +
        (grouped ? ('加载更多（还有 ' + rest + ' 个会话）') : ('加载更多（还有 ' + rest + ' 封）')) + '</button></div>';
    }
    return '<div class="list-end">— ' + (grouped ? ('已显示全部 ' + S.total + ' 个会话') : ('已显示全部 ' + S.total + ' 封')) + ' —</div>';
  }

  function rowBlockHtml(item) {
    let html = rowHtml(item, false);
    if (threadExpanded(item)) html += threadChildrenHtml(item);
    return html;
  }

  function captureListFocus(listEl) {
    const active = document.activeElement;
    if (!active || !listEl.contains(active)) return null;
    const row = active.closest('.msg-row');
    if (!row) {
      const act = active.closest('[data-list-action]');
      return act ? { listAction: act.dataset.listAction } : null;
    }
    let ctl = '';
    if (active.classList.contains('row-check')) ctl = 'row-check';
    else if (active.matches('[data-row-star]')) ctl = 'star';
    else if (active.matches('[data-thread-toggle]')) ctl = 'thread';
    else if (active.matches('.code-pill')) ctl = 'code';
    return { id: row.dataset.id, ctl };
  }

  function restoreListFocus(listEl, info) {
    if (!info || !listEl) return;
    let el = null;
    if (info.listAction) {
      el = listEl.querySelector('[data-list-action="' + info.listAction + '"]');
    } else {
      const row = listEl.querySelector('.msg-row[data-id="' + Number(info.id) + '"]');
      if (row) {
        if (info.ctl === 'row-check') el = row.querySelector('.row-check');
        else if (info.ctl === 'star') el = row.querySelector('.star-btn');
        else if (info.ctl === 'thread') el = row.querySelector('[data-thread-toggle]');
        else if (info.ctl === 'code') el = row.querySelector('.code-pill');
        else el = row;
      }
    }
    if (!el) return;
    try { el.focus({ preventScroll: true }); } catch (e) { try { el.focus(); } catch (err) { /* ignore */ } }
  }

  function renderList() {
    if (!isListLoadView()) return;
    const listEl = $id('message-list');
    if (!listEl) return;
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) {
      listEl.removeAttribute('role');
      listEl.innerHTML = onboardingHtml();
      return;
    }
    if (S.items.length === 0) {
      listEl.removeAttribute('role');
      listEl.innerHTML = listEmptyHtml();
      return;
    }
    listEl.setAttribute('role', 'list');
    const focusInfo = captureListFocus(listEl);
    let html = '';
    S.items.forEach((item) => { html += rowBlockHtml(item); });
    html += footerHtml();
    listEl.innerHTML = html;
    listEl.querySelectorAll('.row-check[data-indeterminate="1"]').forEach((cb) => { cb.indeterminate = true; });
    restoreListFocus(listEl, focusInfo);
  }

  function appendListRows(fresh) {
    const listEl = $id('message-list');
    if (!listEl) return;
    if (!listEl.querySelector('.msg-row')) { renderList(); return; }
    let html = '';
    fresh.forEach((item) => { html += rowBlockHtml(item); });
    const foot = listEl.querySelector('.load-more, .list-end');
    if (html) {
      if (foot) foot.insertAdjacentHTML('beforebegin', html);
      else listEl.insertAdjacentHTML('beforeend', html);
    }
    const oldFoot = listEl.querySelector('.load-more, .list-end');
    if (oldFoot) oldFoot.outerHTML = footerHtml();
    else listEl.insertAdjacentHTML('beforeend', footerHtml());
    listEl.querySelectorAll('.row-check[data-indeterminate="1"]').forEach((cb) => { cb.indeterminate = true; });
  }

  function renderThreadBlock(key) {
    const listEl = $id('message-list');
    if (!listEl) return;
    const item = S.items.find((it) => it.thread_key === key);
    if (!item) { renderListKeepScroll(); return; }
    const summary = listEl.querySelector('.msg-row[data-id="' + Number(item.id) + '"]:not(.msg-child)');
    if (!summary) { renderListKeepScroll(); return; }
    let next = summary.nextElementSibling;
    while (next && next.dataset && next.dataset.threadFor === key) {
      const after = next.nextElementSibling;
      next.remove();
      next = after;
    }
    const expanded = threadExpanded(item);
    const toggle = summary.querySelector('[data-thread-toggle]');
    if (toggle) {
      toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
      toggle.setAttribute('aria-label', expanded ? '收起会话' : '展开会话');
      toggle.title = expanded ? '收起会话' : '展开会话';
      toggle.innerHTML = I(expanded ? 'chevron-up' : 'chevron-down', 'ic-sm');
    }
    if (expanded) {
      const html = threadChildrenHtml(item);
      if (html) summary.insertAdjacentHTML('afterend', html);
    }
    listEl.querySelectorAll('.row-check[data-indeterminate="1"]').forEach((cb) => { cb.indeterminate = true; });
  }

  function handleListAction(action) {
    if (action === 'open-wizard') XM.openWizard();
    else if (action === 'compose') XM.openCompose('new');
    else if (action === 'clear-search') clearSearch();
    else if (action === 'show-promo') {
      S.category = 'promo';
      resetSelection();
      loadMessages();
    }
    else if (action === 'clear-filters') clearFilters();
    else if (action === 'back-inbox') {
      if (XM.resetFilterState) XM.resetFilterState();
      S.view = 'inbox';
      S.folder = '';
      S.category = '';
      S.accountId = null;
      resetSelection();
      clearSearchSilent();
      loadMessages();
    }
    else if (action === 'sync') manualSync();
    else if (action === 'load-more') loadMore();
    else if (action === 'retry-load') loadMessages();
    else if (action === 'open-account-settings') { if (XM.openSettings) XM.openSettings('accounts'); }
    else if (action === 'dismiss-sync-banner') {
      const failed = failedSyncAccounts(S.overview.accounts || []);
      S.syncBannerDismissed = failed.length ? syncBannerSig(failed) : '';
      renderListHeader();
    }
  }

  function clearSearch() {
    clearSearchSilent();
    resetSelection();
    loadMessages();
  }
  XM.clearSearch = clearSearch;

  function clearFilters() {
    if (XM.resetFilterState) XM.resetFilterState();
    S.accountId = null;
    S.category = '';
    S.labelId = null;
    S.viewId = null;
    S.filters = [];
    S.filterSort = 'date';
    if (!INBOX_VIEWS.has(S.view)) { S.view = 'inbox'; S.folder = ''; }
    clearSearchSilent();
    resetSelection();
    loadMessages();
  }
  XM.clearFilters = clearFilters;

  function doSearch(q) {
    clearTimeout(S.searchTimer);
    S.searchTimer = null;
    const next = String(q || '').trim();
    if (next === S.q) return;
    S.q = next;
    resetSelection();
    loadMessages();
  }

  async function manualSync() {
    const def = currentViewDef() || {};
    if (def.hooks && typeof def.hooks.onSync === 'function') {
      // 自定义视图（如临时邮箱）接管顶部同步按钮：刷新自己的数据，不走 IMAP 同步
      try { await def.hooks.onSync(); } catch (e) { /* ignore */ }
      return;
    }
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) { XM.openWizard(); return; }
    const acc = S.accountId != null ? accountById(S.accountId) : null;
    if (S.accountId != null && !acc) { toast('该邮箱不存在或已删除', 'error', 3000); return; }
    if (acc && acc.is_demo) { toast('演示账户不会连接网络；添加真实邮箱后即可同步', 'info', 3000); return; }
    if (acc && (acc.enabled === 0 || acc.enabled === false)) { toast('该邮箱已停用', 'info', 3000); return; }
    const scopeKey = acc ? Number(acc.id) : 'all';
    if ((S.manualSyncIds || new Set()).has(scopeKey)) { toast('正在同步中，请稍候…', 'info', 1800); return; }
    S.manualSyncIds.add(scopeKey);
    updateSyncBtn();
    let keepTracking = false;
    try {
      const res = acc
        ? await api('/api/accounts/' + Number(acc.id) + '/sync', { method: 'POST', body: { scope: 'inbox' } })
        : await api('/api/sync', { method: 'POST', body: { scope: 'inbox' } });
      const started = (res && res.started) || [];
      const running = (res && res.running) || [];
      const queued = (res && res.queued) || [];
      const targetIds = Array.from(new Set([...started, ...running, ...queued].map(Number).filter(Boolean)));
      if (!targetIds.length) {
        if (acc) {
          toast('该邮箱当前无法同步', 'info', 3000);
        } else {
          const hasReal = accounts.some((a) => !a.is_demo && a.enabled);
          toast(hasReal ? '当前没有可同步的已启用邮箱' : '演示账户不会连接网络；添加真实邮箱后即可同步', 'info', 3000);
        }
        return;
      }
      keepTracking = true;
      if (running.length || queued.length) toast('已有同步任务，正在等待完成…', 'info', 2400);
      else if (acc) toast('正在同步「' + (acc.display_name || acc.email) + '」…', 'info', 2200);
      else toast('正在同步 ' + targetIds.length + ' 个邮箱…', 'info', 2200);
      try { await refreshOverviewOnly(); } catch (e) { /* ignore */ }
      XM.schedulePoll(800);
      // 标记保留到该同步确实开始并结束（或超时兜底），期间连点只提示不重复排队
      const watchIds = targetIds.slice();
      const deadline = Date.now() + 30000;
      void (async () => {
        try {
          while (Date.now() < deadline) {
            await new Promise((resolve) => setTimeout(resolve, 800));
            let st = null;
            try { st = await api('/api/sync/status', { timeout: 4000 }); } catch (e) { continue; }
            const active = new Set([...((st && st.syncing) || []), ...((st && st.pending) || [])].map(Number));
            if (!watchIds.some((id) => active.has(id))) break;
          }
        } finally {
          S.manualSyncIds.delete(scopeKey);
          updateSyncBtn();
          try { await refreshOverviewOnly(); } catch (e) { /* ignore */ }
          try { await refreshLoaded(); } catch (e) { /* ignore */ }
        }
      })();
    } catch (e) {
      if (e.status !== 401) toast(e.message || '同步失败', 'error', 4500);
    } finally {
      if (!keepTracking) {
        S.manualSyncIds.delete(scopeKey);
        updateSyncBtn();
      }
    }
  }
  XM.manualSync = manualSync;

  /* ---------- 会话展开 / 导航 ---------- */
  function findRow(id) {
    id = Number(id);
    for (const it of S.items) if (Number(it.id) === id) return { item: it, child: false };
    const keys = Object.keys(S.threadChildren);
    for (const key of keys) {
      const arr = S.threadChildren[key];
      if (!Array.isArray(arr)) continue;
      for (const c of arr) if (Number(c.id) === id) return { item: c, child: true, threadKey: key };
    }
    return null;
  }

  function threadOfChild(id) {
    id = Number(id);
    for (const it of S.items) {
      if (!isThreadItem(it) || !it.thread_key) continue;
      const arr = S.threadChildren[it.thread_key];
      if (Array.isArray(arr) && arr.some((c) => Number(c.id) === id)) return it;
    }
    return null;
  }

  function threadFilterSig() {
    return JSON.stringify([S.view || 'inbox', S.view === 'folder' ? (S.folder || '') : '', S.category || '', S.accountId != null ? Number(S.accountId) : null, S.q || '', S.filters || [], S.filterMatch || 'all', S.filterSort || 'date']);
  }

  async function loadThreadChildren(key, opts) {
    opts = opts || {};
    const append = !!opts.append;
    if (!key) return;
    if (append) {
      if (S.threadMoreLoading[key]) return;
      if (!Array.isArray(S.threadChildren[key])) return;
    } else if (S.threadLoading[key]) {
      return;
    }
    const sig = threadFilterSig();
    const ver = stateVersion;
    const loadingMap = append ? S.threadMoreLoading : S.threadLoading;
    const prevCount = append ? (S.threadChildren[key] || []).length : 0;
    loadingMap[key] = true;
    if (!append) delete S.threadErrors[key];
    if (S.expandedThreads.has(key)) renderThreadBlock(key);
    let res = null;
    let err = null;
    try {
      const params = new URLSearchParams();
      params.set('thread', key);
      params.set('limit', '100');
      if (append) params.set('offset', String(prevCount));
      params.set('view', S.view);
      if (S.view === 'folder' && S.folder) params.set('folder', S.folder);
      if (S.category) params.set('category', S.category);
      if (S.accountId != null) params.set('account_id', String(S.accountId));
      if (S.q) params.set('q', S.q);
      if (XM.decorateFilterParams) XM.decorateFilterParams(params, { asOfId: S.asOfId || undefined });
      res = await api('/api/messages?' + params.toString());
    } catch (e) {
      err = e;
    }
    if (loadingMap[key]) delete loadingMap[key];
    if (sig !== threadFilterSig()) return;
    if (err && err.status === 401) return;
    if (ver !== stateVersion) {
      if (!append && !err && S.expandedThreads.has(key) && S.threadChildren[key] === undefined) {
        await loadThreadChildren(key);
      }
      return;
    }
    if (err) {
      if (!append) {
        S.threadChildren[key] = null;
        if (!err.canceled) S.threadErrors[key] = err.message || '会话加载失败';
      } else if (!err.canceled) {
        toast(err.message || '加载更多会话失败', 'error', 3200);
      }
    } else {
      const items = (res && res.items) || [];
      if (res && res.total != null) S.threadTotals[key] = Number(res.total) || 0;
      if (append) {
        const base = Array.isArray(S.threadChildren[key]) ? S.threadChildren[key] : [];
        const seen = new Set(base.map((c) => Number(c.id)));
        S.threadChildren[key] = base.concat(items.filter((c) => !seen.has(Number(c.id))));
      } else {
        S.threadChildren[key] = items;
      }
    }
    renderThreadBlock(key);
    if (S.detail) updateReaderToolbar();
    if (!err && opts.minLoaded && Array.isArray(S.threadChildren[key])) {
      let guard = 0;
      while (S.threadChildren[key].length < opts.minLoaded && guard < 20) {
        guard += 1;
        const before = S.threadChildren[key].length;
        const total = Number(S.threadTotals[key]) || 0;
        if (total && before >= total) break;
        await loadThreadChildren(key, { append: true });
        if (!Array.isArray(S.threadChildren[key]) || S.threadChildren[key].length <= before) break;
      }
    }
  }

  async function toggleThread(key, forceExpand) {
    if (!key) return;
    const wantOpen = forceExpand != null ? !!forceExpand : !S.expandedThreads.has(key);
    if (wantOpen) {
      S.expandedThreads.add(key);
      renderThreadBlock(key);
      if (S.threadChildren[key] === undefined || S.threadChildren[key] === null) {
        if (S.detail) updateReaderToolbar();
        await loadThreadChildren(key);
        return;
      }
    } else {
      S.expandedThreads.delete(key);
      renderThreadBlock(key);
    }
    if (S.detail) updateReaderToolbar();
  }

  function navSequence() {
    const seq = [];
    S.items.forEach((it) => {
      if (isThreadItem(it) && (Number(it.thread_count) || 0) > 1 && it.thread_key) {
        seq.push(Number(it.id));
        if (S.expandedThreads.has(it.thread_key)) {
          const kids = S.threadChildren[it.thread_key];
          if (Array.isArray(kids)) kids.forEach((c) => { if (Number(c.id) !== Number(it.id)) seq.push(Number(c.id)); });
        }
      } else {
        seq.push(Number(it.id));
      }
    });
    return seq;
  }
  XM.navSequence = navSequence;

  function stepAvailability() {
    const seq = navSequence();
    const idx = seq.indexOf(Number(S.selectedId));
    if (idx === -1) return { prev: seq.length > 0, next: seq.length > 0 };
    return { prev: idx > 0, next: idx < seq.length - 1 };
  }

  function scrollRowIntoView(id) {
    const listEl = $id('message-list');
    if (!listEl) return;
    const row = listEl.querySelector('.msg-row[data-id="' + Number(id) + '"]');
    if (row && row.scrollIntoView) row.scrollIntoView({ block: 'nearest' });
  }

  function stepMessage(delta) {
    const seq = navSequence();
    if (!seq.length) return false;
    const cur = seq.indexOf(Number(S.selectedId));
    let next;
    if (cur === -1) next = delta > 0 ? 0 : seq.length - 1;
    else next = cur + delta;
    if (next < 0 || next >= seq.length) return false;
    const id = seq[next];
    if (id !== Number(S.selectedId)) selectMessage(id);
    scrollRowIntoView(id);
    return true;
  }
  XM.stepMessage = stepMessage;

  async function openMessageById(id) {
    id = Number(id);
    if (!isListLoadView()) {
      if (!id) return;
      // 从通知点击或非阅读视图打开邮件：先切到全部邮件，解除看板/附件中心对阅读窗的隐藏
      if (XM.resetFilterState) XM.resetFilterState();
      resetSelection();
      clearSearchSilent();
      closeReader({ skipHistory: true });
      S.view = 'all';
      S.folder = '';
      S.category = '';
      S.labelId = null;
      S.viewId = null;
      S.accountId = null;
      await loadMessages({ keepDetail: true });
      if (S.view === 'all') await openMessageById(id);
      return;
    }
    if (!findRow(id)) {
      for (const it of S.items) {
        if (isThreadItem(it) && it.thread_key && summaryIds(it).includes(id)) {
          await toggleThread(it.thread_key, true);
          break;
        }
      }
    }
    if (!findRow(id)) {
      // 不在当前列表：直接加载详情
      if (window.innerWidth <= 760) document.body.classList.add('reading');
      pushReaderHistory();
      S.selectedId = id;
      S.readerError = '';
      setActiveRow(id);
      syncUrlState();
      loadDetail(id);
      return;
    }
    selectMessage(id);
    scrollRowIntoView(id);
  }
  XM.openMessageById = openMessageById;

  async function openMessageFromAttachment(messageId, accountId) {
    const id = Number(messageId);
    if (!id) return;
    if (S.attachViewer && S.attachViewer.key) {
      const fromFiles = S.attachViewer.from === 'files';
      closeAttachmentPreview({ skipHistory: true, keepReading: true, skipRender: true });
      if (fromFiles && mobileReading()) {
        try {
          history.replaceState({ xmailReader: 1 }, '');
          S.readerPushed = true;
        } catch (e) { /* ignore */ }
      }
    }
    if (XM.resetFilterState) XM.resetFilterState();
    resetSelection();
    clearSearchSilent();
    S.view = 'all';
    S.folder = '';
    S.category = '';
    S.labelId = null;
    S.viewId = null;
    S.accountId = accountId == null || !Number.isFinite(Number(accountId)) ? null : Number(accountId);
    await loadMessages();
    await openMessageById(id);
  }
  XM.openMessageFromAttachment = openMessageFromAttachment;

  function applyThreadsPref(on) {
    setThreadsEnabled(!!on);
    S.viewId = null;
    S.threadsOverride = null;
    resetSelection();
    S.expandedThreads.clear();
    S.threadChildren = {};
    S.threadErrors = {};
    S.threadLoading = {};
    S.threadTotals = {};
    S.threadMoreLoading = {};
    loadMessages();
  }
  XM.applyThreadsPref = applyThreadsPref;
  XM.threadsEnabled = threadsEnabled;
  XM.loadThreadChildren = loadThreadChildren;
  XM.toggleThread = toggleThread;

  function toggleThreadsPref() {
    const next = !effectiveThreads();
    applyThreadsPref(next);
    toast(next ? '已开启会话聚合' : '已切换为单封显示', 'info', 1800);
    if (XM.announce) XM.announce(next ? '已开启会话聚合' : '已切换为单封显示');
  }

  /* ---------- 行级更新（不重建列表） ---------- */
  function updateRowEl(rowEl, item, child) {
    if (!rowEl || !item) return;
    const unread = child ? !item.seen : itemUnread(item);
    const flagged = child ? !!item.flagged : itemFlagged(item);
    const sel = rowSelection(item, !!child);
    const active = Number(item.id) === Number(S.selectedId);
    rowEl.classList.toggle('unread', unread);
    rowEl.classList.toggle('active', active);
    rowEl.classList.toggle('checked', sel.checked);
    rowEl.classList.toggle('partial', sel.indeterminate);
    if (active) rowEl.setAttribute('aria-current', 'true'); else rowEl.removeAttribute('aria-current');
    rowEl.setAttribute('aria-label', rowAriaLabel(item, !!child));
    const cb = rowEl.querySelector('.row-check');
    if (cb) {
      cb.checked = sel.checked;
      cb.indeterminate = sel.indeterminate;
      if (sel.indeterminate) cb.setAttribute('aria-checked', 'mixed'); else cb.removeAttribute('aria-checked');
    }
    const star = rowEl.querySelector('.star-btn');
    if (star) {
      star.classList.toggle('on', flagged);
      star.setAttribute('aria-label', flagged ? '取消星标' : '加星标');
      star.setAttribute('aria-pressed', flagged ? 'true' : 'false');
      star.title = flagged ? '取消星标' : '加星标';
      star.innerHTML = I(flagged ? 'star-filled' : 'star', 'ic-sm');
    }
    const top = rowEl.querySelector('.msg-top');
    if (top) {
      const dot = top.querySelector('.unread-dot');
      if (unread && !dot) {
        const s = document.createElement('span');
        s.className = 'unread-dot';
        top.insertBefore(s, top.firstChild);
      } else if (!unread && dot) {
        dot.remove();
      }
    }
    const toggle = rowEl.querySelector('[data-thread-toggle]');
    if (toggle && item.thread_key) {
      const expanded = S.expandedThreads.has(item.thread_key);
      toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
      toggle.setAttribute('aria-label', expanded ? '收起会话' : '展开会话');
      toggle.title = expanded ? '收起会话' : '展开会话';
      toggle.innerHTML = I(expanded ? 'chevron-up' : 'chevron-down', 'ic-sm');
    }
  }

  function patchRowDom(id, child) {
    const listEl = $id('message-list');
    if (!listEl) return;
    const row = listEl.querySelector('.msg-row[data-id="' + Number(id) + '"]');
    if (!row) return;
    const loc = findRow(id);
    if (!loc) return;
    updateRowEl(row, loc.item, !!child);
  }

  function setActiveRow(newId) {
    const listEl = $id('message-list');
    if (!listEl) return;
    const prev = listEl.querySelector('.msg-row.active');
    if (prev && Number(prev.dataset.id) !== Number(newId)) {
      prev.classList.remove('active');
      prev.removeAttribute('aria-current');
    }
    if (newId != null) {
      const row = listEl.querySelector('.msg-row[data-id="' + Number(newId) + '"]');
      if (row) { row.classList.add('active'); row.setAttribute('aria-current', 'true'); }
    }
  }

  function applyOptimistic(ids, action) {
    const eff = { unread: 0, scopeUnread: 0, starred: 0, changed: 0, acc: {} };
    const counts = S.overview.counts || (S.overview.counts = {});
    const touched = new Set();
    ids.forEach((raw) => {
      const id = Number(raw);
      const loc = findRow(id);
      if (!loc) return;
      const item = loc.item;
      const thread = loc.child ? threadOfChild(id) : (isThreadItem(item) ? item : null);
      const role = itemRole(item);
      const nonPromo = item.category !== 'promo';
      const snoozed = itemSnoozed(item);
      const affectsUnread = role === 'inbox' && nonPromo && !snoozed;
      const affectsStarred = role !== 'junk' && role !== 'trash' && nonPromo && !snoozed;
      let changed = false;
      if (action === 'read' || action === 'unread') {
        const next = action === 'read';
        if (!!item.seen !== next) {
          item.seen = next;
          changed = true;
          const d = next ? -1 : 1;
          eff.scopeUnread += d;
          if (affectsUnread) {
            eff.unread += d;
            eff.acc[item.account_id] = (eff.acc[item.account_id] || 0) + d;
          }
          if (thread) {
            thread.thread_unread = Math.max(0, Math.min(Number(thread.thread_count) || 0, (Number(thread.thread_unread) || 0) + d));
          }
        }
      } else if (action === 'star' || action === 'unstar') {
        const next = action === 'star';
        if (!!item.flagged !== next) {
          item.flagged = next;
          changed = true;
          if (affectsStarred) eff.starred += next ? 1 : -1;
          if (thread) {
            if (next) {
              thread.thread_flagged = true;
            } else {
              const kids = Array.isArray(S.threadChildren[thread.thread_key]) ? S.threadChildren[thread.thread_key] : [];
              const any = (Number(thread.id) !== id && !!thread.flagged) || kids.some((k) => Number(k.id) !== id && !!k.flagged);
              thread.thread_flagged = any;
            }
          }
        }
      } else if (action === 'delete') {
        changed = true;
      }
      if (changed) {
        eff.changed++;
        if (loc.child) {
          touched.add(id);
          if (thread) touched.add(Number(thread.id));
        } else {
          touched.add(Number(item.id));
        }
      }
    });
    if (eff.scopeUnread) S.unreadTotal = Math.max(0, (S.unreadTotal || 0) + eff.scopeUnread);
    if (eff.unread) counts.unread = Math.max(0, (counts.unread || 0) + eff.unread);
    if (eff.starred) counts.starred = Math.max(0, (counts.starred || 0) + eff.starred);
    Object.keys(eff.acc).forEach((aid) => {
      const a = accountById(Number(aid));
      if (a) a.unread = Math.max(0, (a.unread || 0) + eff.acc[aid]);
    });
    let detailChanged = false;
    if (S.detail && ids.some((x) => Number(x) === Number(S.detail.id))) {
      if (action === 'read') { S.detail.seen = true; detailChanged = true; }
      else if (action === 'unread') { S.detail.seen = false; detailChanged = true; }
      else if (action === 'star') { S.detail.flagged = true; detailChanged = true; }
      else if (action === 'unstar') { S.detail.flagged = false; detailChanged = true; }
    }
    if (eff.changed || detailChanged) stateVersion++;
    touched.forEach((id) => {
      const loc = findRow(id);
      if (loc) patchRowDom(id, loc.child);
    });
    return eff;
  }

  function applyThreadReadOptimistic(thread, ids) {
    const eff = { unread: 0, scopeUnread: 0, starred: 0, changed: 0, acc: {} };
    const n = (ids || []).length;
    if (!thread || !n) return eff;
    const counts = S.overview.counts || (S.overview.counts = {});
    // 只把收件箱（非推广、非稍后提醒）中的未读计入侧栏未读；星标视图会汇总归档等文件夹。
    let overviewUnread = 0;
    (ids || []).forEach((raw) => {
      const loc = findRow(Number(raw));
      const it = loc ? loc.item : thread;
      if (itemRole(it) !== 'inbox' || it.category === 'promo' || itemSnoozed(it)) return;
      overviewUnread++;
      const aid = Number(it.account_id);
      if (Number.isFinite(aid)) eff.acc[aid] = (eff.acc[aid] || 0) - 1;
    });
    thread.seen = true;
    thread.thread_unread = Math.max(0, (Number(thread.thread_unread) || 0) - n);
    eff.scopeUnread -= n;
    eff.changed = n;
    eff.unread -= overviewUnread;
    S.unreadTotal = Math.max(0, (S.unreadTotal || 0) - n);
    counts.unread = Math.max(0, (counts.unread || 0) - overviewUnread);
    Object.keys(eff.acc).forEach((aid) => {
      const a = accountById(Number(aid));
      if (a) a.unread = Math.max(0, (a.unread || 0) + eff.acc[aid]);
    });
    const setIds = new Set((ids || []).map(Number));
    const kids = (Array.isArray(S.threadChildren[thread.thread_key]) ? S.threadChildren[thread.thread_key] : [])
      .filter((k) => Number(k.id) !== Number(thread.id));
    kids.forEach((k) => { if (setIds.has(Number(k.id))) k.seen = true; });
    if (S.detail && (setIds.has(Number(S.detail.id)) || Number(S.detail.id) === Number(thread.id))) S.detail.seen = true;
    stateVersion++;
    patchRowDom(Number(thread.id), false);
    kids.forEach((k) => { if (setIds.has(Number(k.id))) patchRowDom(Number(k.id), true); });
    return eff;
  }

  function removeLocalRows(ids) {
    const set = new Set(ids.map(Number));
    const listEl = $id('message-list');
    const anchor = listEl ? captureAnchor(listEl) : null;
    const hadFocus = !!(listEl && document.activeElement && listEl.contains(document.activeElement));
    const removedCats = {};
    let removed = 0;
    let removedMsgs = 0;
    let removedUnread = 0;
    const keep = [];
    S.items.forEach((it) => {
      if (set.has(Number(it.id))) {
        const thread = isThreadItem(it);
        const msgs = thread ? Math.max(1, summaryIds(it).length || Number(it.thread_count) || 1) : 1;
        removed++;
        removedMsgs += msgs;
        removedUnread += thread ? (Number(it.thread_unread) || 0) : (it.seen ? 0 : 1);
        removedCats[it.category] = (removedCats[it.category] || 0) + msgs;
        return;
      }
      keep.push(it);
    });
    Object.keys(S.threadChildren).forEach((k) => {
      const arr = S.threadChildren[k];
      if (!Array.isArray(arr)) return;
      if (arr.some((c) => set.has(Number(c.id)))) S.threadChildren[k] = arr.filter((c) => !set.has(Number(c.id)));
    });
    if (removed > 0) {
      S.items = keep;
      S.total = Math.max(0, S.total - removed);
      S.messageTotal = Math.max(0, (S.messageTotal || 0) - removedMsgs);
      if (removedUnread) S.unreadTotal = Math.max(0, (S.unreadTotal || 0) - removedUnread);
      Object.keys(removedCats).forEach((cat) => {
        if (S.categoryCounts && S.categoryCounts[cat] != null) S.categoryCounts[cat] = Math.max(0, S.categoryCounts[cat] - removedCats[cat]);
      });
      stateVersion++;
    }
    ids.forEach((raw) => {
      const id = Number(raw);
      S.selectedIds.delete(id);
      S.excludedIds.delete(id);
    });
    renderListHeader();
    renderList();
    if (anchor) restoreAnchor(listEl, anchor);
    resetListScrollTracking(listEl);
    if (hadFocus && listEl) {
      const row = listEl.querySelector('.msg-row') || listEl;
      try { row.focus(); } catch (e) { /* ignore */ }
    }
    if (S.detail) updateReaderToolbar();
    if (removed > 0 && !S.threaded && S.items.length === 0 && S.total > 0) refreshLoaded();
  }

  function leavingIdsForAction(ids) {
    const out = new Set();
    if (S.view !== 'unread' && S.view !== 'starred') return [];
    ids.forEach((raw) => {
      const id = Number(raw);
      const loc = findRow(id);
      if (!loc) return;
      const thread = loc.child ? threadOfChild(id) : (isThreadItem(loc.item) ? loc.item : null);
      if (S.view === 'unread') {
        if (loc.child) {
          if (thread) { if (!(Number(thread.thread_unread) > 0)) out.add(Number(thread.id)); }
          else if (loc.item.seen) out.add(id);
        } else if (thread) {
          if (!(Number(loc.item.thread_unread) > 0)) out.add(Number(loc.item.id));
        } else if (loc.item.seen) out.add(id);
      } else {
        if (loc.child) {
          if (thread) { if (!itemFlagged(thread)) out.add(Number(thread.id)); }
          else if (!loc.item.flagged) out.add(id);
        } else if (thread) {
          if (!itemFlagged(loc.item)) out.add(Number(loc.item.id));
        } else if (!loc.item.flagged) out.add(id);
      }
    });
    return Array.from(out);
  }

  function pruneLeavingRows(ids) {
    const leaving = leavingIdsForAction(ids);
    if (leaving.length) removeLocalRows(leaving);
    else renderListHeader();
  }

  /* ---------- 阅读窗 ---------- */
  function renderReaderEmpty() {
    if (isExternalListView()) {
      return '<div class="reader-empty"><div class="reader-empty-art">' + readerArt() + '</div>' +
        '<h2>选中附件即可预览</h2>' +
        '<p>在左侧附件中心选择图片、PDF 或文本附件，预览会直接显示在这里；可以用 J / K 切换上下一个。</p>' +
        '<div class="shortcut-grid">' +
        '<span class="shortcut-hint"><kbd class="key">J</kbd><kbd class="key">K</kbd> 切换附件</span>' +
        '<span class="shortcut-hint"><kbd class="key">Esc</kbd> 关闭预览</span>' +
        '</div></div>';
    }
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) {
      return '<div class="reader-empty"><div class="reader-empty-art">' + readerArt() + '</div>' +
        '<h2>先把邮箱接进来</h2>' +
        '<p>连接 Gmail、Outlook、QQ、163、iCloud 等邮箱，所有来信会安静地汇入同一个收件箱。</p>' +
        '<button type="button" class="btn btn-primary btn-lg" data-reader-action="open-wizard">' + I('plus') + '添加邮箱账户</button></div>';
    }
    return '<div class="reader-empty"><div class="reader-empty-art">' + readerArt() + '</div>' +
      '<h2>把喧嚣留在门外</h2>' +
      '<p>从左侧选择一封邮件开始阅读，或者写一封新的。未读邮件打开后会自动标为已读。</p>' +
      '<div class="shortcut-grid">' +
      '<span class="shortcut-hint"><kbd class="key">J</kbd><kbd class="key">K</kbd> 切换邮件</span>' +
      '<span class="shortcut-hint"><kbd class="key">S</kbd> 星标</span>' +
      '<span class="shortcut-hint"><kbd class="key">U</kbd> 已读 / 未读</span>' +
      '<span class="shortcut-hint"><kbd class="key">E</kbd> 归档</span>' +
      '<span class="shortcut-hint"><kbd class="key">R</kbd> 回复</span>' +
      '<span class="shortcut-hint"><kbd class="key">C</kbd> 写邮件</span>' +
      '<span class="shortcut-hint"><kbd class="key">/</kbd> 搜索</span>' +
      '<span class="shortcut-hint"><kbd class="key">?</kbd> 全部快捷键</span>' +
      '</div></div>';
  }

  function recipientSummary(detail) {
    const to = detail.to || [];
    if (!to.length) return '收件人：我';
    const names = to.map((a) => a.name || a.email);
    return '收件人：' + names.join('、');
  }

  function attIcon(att) {
    const ct = (att.content_type || '').toLowerCase();
    const fn = (att.filename || '').toLowerCase();
    if (ct.startsWith('image/')) return 'image';
    if (ct.includes('pdf') || ct.includes('word') || ct.includes('text') || fn.endsWith('.pdf') || fn.endsWith('.docx') || fn.endsWith('.txt')) return 'file-text';
    return 'file';
  }

  const PREVIEW_IMAGE_CT = /^image\/(png|jpe?g|gif|webp|bmp|x-ms-bmp|svg\+xml|avif)$/;
  const PREVIEW_IMAGE_EXT = /\.(png|jpe?g|gif|webp|bmp|svg|avif)$/;

  function attPreviewKind(att) {
    const ct = String(att.content_type || '').toLowerCase().split(';')[0].trim();
    const fn = String(att.filename || '').toLowerCase();
    if (PREVIEW_IMAGE_CT.test(ct)) return 'image';
    if (!ct.startsWith('image/') && PREVIEW_IMAGE_EXT.test(fn)) return 'image';
    if (ct === 'application/pdf' || ct.includes('pdf') || fn.endsWith('.pdf')) return 'pdf';
    if (ct.startsWith('text/') || /\.(txt|md|csv|log|json)$/.test(fn)) return 'text';
    return '';
  }
  XM.attIcon = attIcon;
  XM.attPreviewKind = attPreviewKind;

  function readerMoveTargets(d) {
    const names = [];
    (S.overview.folders || []).forEach((f) => {
      if (f.role !== 'custom') return;
      if (Number(f.account_id) !== Number(d.account_id)) return;
      if (f.name === d.folder) return;
      if (!names.includes(f.name)) names.push(f.name);
    });
    return names;
  }

  function readerMenuHtml(d, attachments) {
    const role = d.folder_role || 'inbox';
    const inJunk = role === 'junk' || (d.folder || '').toLowerCase() === 'junk';
    const phone = !!(mqPhone && mqPhone.matches);
    let html = '<div class="reader-menu" role="menu" hidden>';
    if (phone) {
      html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="prev-msg">' + I('chevron-up', 'ic-sm') + '上一封</button>';
      html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="next-msg">' + I('chevron-down', 'ic-sm') + '下一封</button>';
      html += '<div class="menu-sep"></div>';
    }
    html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="toggle-read">' + I(d.seen ? 'mail-open' : 'mail', 'ic-sm') + (d.seen ? '标为未读' : '标为已读') + '</button>';
    html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="reply-all">' + I('reply-all', 'ic-sm') + '回复全部</button>';
    html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="forward">' + I('forward', 'ic-sm') + '转发</button>';
    html += '<div class="menu-sep"></div>';
    if (role !== 'archive') html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="archive">' + I('archive', 'ic-sm') + '归档</button>';
    if (inJunk) html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="notjunk">' + I('inbox', 'ic-sm') + '移回收件箱</button>';
    else html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="junk">' + I('alert-triangle', 'ic-sm') + '标为垃圾邮件</button>';
    const targets = readerMoveTargets(d);
    if (targets.length) {
      html += '<div class="menu-sep"></div><div class="menu-label">移动到文件夹</div>';
      targets.forEach((name) => {
        html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="move" data-folder="' + esc(name) + '">' + I('folder', 'ic-sm') + '<span>' + esc(folderLeaf(name)) + '</span></button>';
      });
    }
    const menuItems = (featureOn('snooze') ? '<button type="button" class="menu-item" role="menuitem" data-reader-action="snooze-one">' + I('clock', 'ic-sm') + (d.snoozed_until ? '修改稍后提醒' : '稍后提醒') + '</button>' : '') +
      (featureOn('labels') ? '<button type="button" class="menu-item" role="menuitem" data-reader-action="edit-labels">' + I('tag', 'ic-sm') + '编辑标签</button>' : '');
    if (menuItems) html += '<div class="menu-sep"></div>' + menuItems;
    const senderMenu = (d.sender_email ? (
      (featureOn('rules_v2') ? '<button type="button" class="menu-item" role="menuitem" data-reader-action="rule-sender">' + I('filter', 'ic-sm') + '按此发件人建规则</button>' : '') +
      (featureOn('sender_blocks') ? '<button type="button" class="menu-item" role="menuitem" data-reader-action="block-sender">' + I('shield', 'ic-sm') + '屏蔽发件人…</button>' : '')
    ) : '');
    if (senderMenu) html += '<div class="menu-sep"></div>' + senderMenu;
    if (d.thread_key && featureOn('sender_blocks')) {
      html += '<button type="button" class="menu-item" role="menuitem" data-reader-action="toggle-mute">' + I('bell', 'ic-sm') + (d.thread_muted ? '取消会话静音' : '静音此会话') + '</button>';
    }
    html += '<div class="menu-sep"></div>';
    if (phone) {
      html += '<button type="button" class="menu-item danger" role="menuitem" data-reader-action="delete">' + I('trash', 'ic-sm') + (role === 'trash' ? '永久删除' : '删除') + '</button>' +
        '<div class="menu-sep"></div>';
    }
    html += '<a class="menu-item" role="menuitem" href="/api/messages/' + d.id + '/raw" download>' + I('download', 'ic-sm') + '导出 .eml</a>' +
      '<a class="menu-item" role="menuitem" href="' + esc(printUrl(d, XM.effectiveTheme())) + '" target="_blank" rel="noopener">' + I('printer', 'ic-sm') + '打印</a>';
    if (attachments.length > 1) {
      html += '<a class="menu-item" role="menuitem" href="/api/messages/' + d.id + '/attachments.zip" download>' + I('paperclip', 'ic-sm') + '全部附件（ZIP）</a>';
    }
    html += '</div>';
    return html;
  }

  function emptyTranslationState() {
    return {
      messageId: null, showTranslated: false, loading: false, error: '',
      subject: '', bodyText: '', html: '', htmlImages: '', theme: '', targetLang: '', targetLabel: '',
      provider: '', providerLabel: '',
      translatedAt: 0, cached: false, truncated: false,
    };
  }

  function resetReaderTranslation() {
    if (S.translationAbort) {
      try { S.translationAbort.abort(); } catch (e) { /* ignore */ }
      S.translationAbort = null;
    }
    S.translationSeq = (S.translationSeq || 0) + 1;
    S.translation = emptyTranslationState();
  }

  function translationFor(d) {
    const tr = S.translation;
    return tr && Number(tr.messageId) === Number(d && d.id) ? tr : null;
  }

  function translationViewState(d) {
    const tr = translationFor(d);
    const loading = !!(tr && tr.loading);
    const error = (tr && tr.error) || '';
    const hasTranslation = !!(tr && !loading && !error && (tr.targetLang || tr.bodyText || tr.subject || tr.translatedAt));
    return { tr, loading, error, hasTranslation, showing: !!(hasTranslation && tr.showTranslated) };
  }

  function activeTranslateProviderLabel() {
    const t = (S.settingsTranslation && S.settingsTranslation.provider_label) ||
      (S.capabilities && S.capabilities.translation && S.capabilities.translation.provider_label) || '';
    return t ? String(t) : '';
  }

  function translationButtonMeta(d) {
    const st = translationViewState(d);
    const pLabel = activeTranslateProviderLabel();
    let text = '翻译';
    let label = '翻译邮件';
    let title = pLabel ? '使用' + pLabel + '翻译邮件' : '翻译邮件';
    if (st.loading) {
      text = '翻译中';
      label = '正在翻译';
      title = '正在翻译…';
    } else if (st.showing) {
      text = '原文';
      label = '查看原文';
      title = '查看邮件原文';
    } else if (st.hasTranslation) {
      text = '译文';
      label = '查看译文';
      title = '查看邮件译文';
    } else if (st.error) {
      text = '重试';
      label = '重试翻译';
      title = '重试翻译';
    }
    return { st, text, label, title, icon: st.loading ? 'loader' : 'languages', spin: st.loading ? 'spin' : '' };
  }

  function translationButtonHtml(d) {
    if (!featureOn('translation')) return '';
    const meta = translationButtonMeta(d);
    const active = meta.st.showing ? ' active' : '';
    const disabled = meta.st.loading ? ' disabled' : '';
    return '<button type="button" class="tb-btn tb-translate' + active + '" data-reader-action="toggle-translation" aria-label="' + meta.label + '" aria-pressed="' + (meta.st.showing ? 'true' : 'false') + '" title="' + meta.title + '"' + disabled + '>' +
      I(meta.icon, meta.spin) + '<span>' + meta.text + '</span></button>';
  }

  function translationBannerHtml(d) {
    const st = translationViewState(d);
    if (!st.tr) return '';
    if (st.loading) {
      return '<div class="translation-banner loading" role="status">' + I('loader', 'spin') +
        '<div class="translation-text"><strong>正在翻译</strong><span>主题与正文将发送至当前翻译平台，请稍候…</span></div></div>';
    }
    if (st.error) {
      return '<div class="translation-banner error" role="alert">' + I('alert-circle') +
        '<div class="translation-text"><strong>翻译失败</strong><span>' + esc(st.error) + '</span></div>' +
        '<div class="translation-actions"><button type="button" class="btn btn-secondary btn-sm" data-reader-action="toggle-translation">' + I('refresh', 'ic-sm') + '重试</button></div></div>';
    }
    if (st.hasTranslation) {
      const lang = st.tr.targetLabel || st.tr.targetLang || '目标语言';
      const providerLabel = st.tr.providerLabel || '翻译平台';
      const cacheNote = (st.tr.cached ? ' · 缓存' : '') + (st.tr.truncated ? ' · 仅翻译前部' : '');
      return '<div class="translation-banner" role="status">' + I('languages') +
        '<div class="translation-text"><strong>' + (st.showing ? '正在查看译文' : '译文已就绪') + '</strong>' +
        '<span>' + esc(providerLabel) + ' · ' + esc(lang) + cacheNote + '</span></div>' +
        '<div class="translation-actions"><button type="button" class="btn ' + (st.showing ? 'btn-secondary' : 'btn-primary') + ' btn-sm" data-reader-action="toggle-translation">' + (st.showing ? '查看原文' : '查看译文') + '</button></div></div>';
    }
    return '';
  }

  function updateReaderTranslationDom() {
    const d = S.detail;
    const pane = $id('reader-pane');
    if (!d || !pane) return;
    const meta = translationButtonMeta(d);
    const btn = pane.querySelector('.tb-translate');
    if (btn) {
      btn.disabled = meta.st.loading;
      btn.classList.toggle('active', meta.st.showing);
      btn.setAttribute('aria-pressed', meta.st.showing ? 'true' : 'false');
      btn.setAttribute('aria-label', meta.label);
      btn.setAttribute('title', meta.title);
      btn.innerHTML = I(meta.icon, meta.spin) + '<span>' + meta.text + '</span>';
    }
    const slot = pane.querySelector('.reader-translation-slot');
    if (slot) slot.innerHTML = translationBannerHtml(d);
  }

  function renderReader() {
    const pane = $id('reader-pane');
    if (!pane) return;
    if (S.attachViewer && S.attachViewer.key) {
      renderAttachmentViewer();
      return;
    }
    if (isExternalListView()) {
      const hooks = currentViewDef().hooks || {};
      if (typeof hooks.render === 'function') { hooks.render(); return; }
      if (XM.renderAttachmentFilesPane) { XM.renderAttachmentFilesPane(); return; }
    }
    if (S.readerLoading) {
      pane.innerHTML = '<div class="reader-view"><div class="reader-toolbar"><div class="tb-left"><span class="skel" style="width:76px;height:22px;border-radius:999px"></span><span class="skel" style="width:110px;height:12px"></span></div><div class="tb-right"><span class="skel" style="width:68px;height:32px;border-radius:9px"></span><span class="skel" style="width:100px;height:32px;border-radius:9px"></span></div></div>' +
        '<div class="reader-loading"><div class="skel skel-line skel-title"></div><div class="skel skel-line w40"></div><div class="skel skel-line w70"></div><div class="skel skel-line w90"></div><div class="skel skel-line w90"></div><div class="skel skel-line w70"></div></div></div>';
      return;
    }
    if (S.readerError) {
      pane.innerHTML = '<div class="reader-empty"><div class="reader-empty-art">' + readerArt() + '</div>' +
        '<h2>这封邮件没能打开</h2><p>' + esc(S.readerError) + '</p>' +
        '<button type="button" class="btn btn-secondary" data-reader-action="retry-open">' + I('refresh') + '重新加载</button></div>';
      return;
    }
    const d = S.detail;
    if (!d) {
      pane.innerHTML = renderReaderEmpty();
      return;
    }
    const prevActive = document.activeElement;
    const focusAction = prevActive && pane.contains(prevActive) && prevActive.dataset && prevActive.dataset.readerAction
      ? prevActive.dataset.readerAction : '';
    const acc = d.account || accountById(d.account_id);
    const sender = d.sender_name || d.sender_email || '未知发件人';
    const av = avatarStyle(sender + d.sender_email);
    const cat = catInfo(d.category, d.category_label);
    const attachments = (d.attachments || []).filter((a) => !a.inline);
    const avPrev = stepAvailability();
    const trView = translationViewState(d);

    let html = '<div class="reader-view">';
    html += '<div class="reader-toolbar">' +
      '<div class="tb-left">' +
      '<button type="button" class="icon-btn mobile-back" data-reader-action="close-reader" aria-label="返回列表" title="返回列表">' + I('arrow-left') + '</button>' +
      '<span class="cat-badge cat-' + esc(d.category) + '"><span class="dot"></span>' + esc(cat.label) + '</span>' +
      (acc ? '<span class="acct-chip" title="' + esc(acc.email) + '"><i style="background:' + esc(acc.color) + '"></i>' + esc(acc.display_name || acc.email) + '</span>' : '') +
      '</div>' +
      '<div class="tb-right">' +
      '<button type="button" class="icon-btn" data-reader-action="prev-msg" aria-label="上一封" title="上一封 (K)"' + (avPrev.prev ? '' : ' disabled') + '>' + I('chevron-up') + '</button>' +
      '<button type="button" class="icon-btn" data-reader-action="next-msg" aria-label="下一封" title="下一封 (J)"' + (avPrev.next ? '' : ' disabled') + '>' + I('chevron-down') + '</button>' +
      '<span class="tb-sep"></span>' +
      '<button type="button" class="tb-btn primary" data-reader-action="reply" aria-label="回复" title="回复 (R)">' + I('reply') + '<span>回复</span></button>' +
      '<button type="button" class="icon-btn" data-reader-action="reply-all" aria-label="回复全部" title="回复全部">' + I('reply-all') + '</button>' +
      '<button type="button" class="icon-btn" data-reader-action="forward" aria-label="转发" title="转发 (F)">' + I('forward') + '</button>' +
      translationButtonHtml(d) +
      '<span class="tb-sep"></span>' +
      '<button type="button" class="icon-btn' + (d.flagged ? ' active' : '') + '" data-reader-action="toggle-star" aria-label="' + (d.flagged ? '取消星标' : '加星标') + '" aria-pressed="' + (d.flagged ? 'true' : 'false') + '" title="' + (d.flagged ? '取消星标' : '加星标') + '">' + I(d.flagged ? 'star-filled' : 'star') + '</button>' +
      '<button type="button" class="icon-btn" data-reader-action="toggle-read" aria-label="' + (d.seen ? '标为未读' : '标为已读') + '" aria-pressed="' + (d.seen ? 'true' : 'false') + '" title="' + (d.seen ? '标为未读' : '标为已读') + '">' + I(d.seen ? 'mail-open' : 'mail') + '</button>' +
      (featureOn('snooze') ? '<button type="button" class="icon-btn' + (d.snoozed_until ? ' active' : '') + '" data-reader-action="snooze-one" aria-label="' + (d.snoozed_until ? '修改稍后提醒' : '稍后提醒') + '" title="' + (d.snoozed_until ? '修改稍后提醒' : '稍后提醒') + '">' + I('clock') + '</button>' : '') +
      '<button type="button" class="icon-btn" data-reader-action="archive" aria-label="归档" title="归档"' + ((d.folder_role || 'inbox') === 'archive' ? ' disabled' : '') + '>' + I('archive') + '</button>' +
      '<span class="tb-more-wrap">' +
      '<button type="button" class="icon-btn" data-reader-action="toggle-more" aria-label="更多操作" aria-haspopup="menu" aria-expanded="false" title="更多操作">' + I('more-horizontal') + '</button>' +
      readerMenuHtml(d, attachments) +
      '</span>' +
      '<button type="button" class="icon-btn danger" data-reader-action="delete" aria-label="' + ((d.folder_role || 'inbox') === 'trash' ? '永久删除' : '删除') + '" title="' + ((d.folder_role || 'inbox') === 'trash' ? '永久删除' : '删除') + '">' + I('trash') + '</button>' +
      '</div></div>';

    html += '<div class="reader-head">';
    const subjectText = trView.showing && trView.tr.subject ? trView.tr.subject : (d.subject || '（无主题）');
    html += '<h2 class="reader-subject">' + esc(subjectText) + '</h2>';
    html += '<div class="sender-row">' +
      '<span class="avatar avatar-lg" style="' + av + '" aria-hidden="true">' + esc(initialOf(d.sender_name, d.sender_email)) + '</span>' +
      '<div class="sender-info">' +
      '<div class="sender-name-line"><strong>' + esc(sender) + '</strong>' + (d.sender_email ? '<span class="sender-email">&lt;' + esc(d.sender_email) + '&gt;</span>' : '') + '</div>' +
      '<button type="button" class="recipients-toggle" data-reader-action="toggle-recipients" aria-expanded="false">' + esc(recipientSummary(d)) + ' ' + I('chevron-down', 'ic-sm') + '</button>' +
      '<div class="recipients-detail" hidden>' +
      '<div><b>发件人</b>' + esc(senderAddr({ name: d.sender_name, email: d.sender_email })) + '</div>' +
      '<div><b>收件人</b>' + esc((d.to || []).map(senderAddr).join('，') || '—') + '</div>' +
      ((d.cc || []).length ? '<div><b>抄送</b>' + esc((d.cc || []).map(senderAddr).join('，')) + '</div>' : '') +
      '</div></div>' +
      '<span class="reader-date" title="' + esc(d.date_raw || '') + '">' + esc(fmtFull(d.date_ts)) + '</span>' +
      '</div>';

    if (XM.readerLabelsHtml) html += XM.readerLabelsHtml(d);
    html += '<div class="reader-snooze-slot">' + (XM.snoozeBannerHtml ? XM.snoozeBannerHtml(d) : '') + '</div>';
    html += '<div class="reader-mute-slot">' + readerMuteChipHtml(d) + '</div>';
    if (XM.privacyBannerHtml) html += XM.privacyBannerHtml(d);
    if (XM.unsubscribeBarHtml) html += XM.unsubscribeBarHtml(d);
    html += '<div class="reader-translation-slot">' + translationBannerHtml(d) + '</div>';

    if (d.code_value) {
      html += '<div class="code-callout"><div><div class="cc-label">验证码</div><div class="cc-value">' + esc(d.code_value) + '</div></div>' +
        '<button type="button" class="btn btn-sm" data-reader-action="copy-code">' + I('copy', 'ic-sm') + '复制验证码</button></div>';
    }

    if (attachments.length) {
      html += '<div class="attachments">';
      if (attachments.length > 1) {
        html += '<div class="att-head"><span>附件 ' + attachments.length + ' 个</span>' +
          '<a class="att-zip" href="/api/messages/' + d.id + '/attachments.zip" download title="打包下载全部附件">' + I('download', 'ic-sm') + '全部下载（ZIP）</a></div>';
      }
      attachments.forEach((a) => {
        const kind = attPreviewKind(a);
        const href = '/api/messages/' + d.id + '/attachments/' + a.idx;
        const inner = '<span class="att-ic">' + I(attIcon(a), 'ic-sm') + '</span>' +
          '<span class="att-meta"><span class="att-name">' + esc(a.filename) + '</span><span class="att-size">' + esc(fmtSize(a.size)) + '</span></span>';
        const main = kind
          ? '<a class="att-open" href="' + href + '" data-att-preview="' + a.idx + '" title="预览 ' + esc(a.filename) + '">' + inner + '</a>'
          : '<a class="att-open" href="' + href + '" download title="下载 ' + esc(a.filename) + '">' + inner + '</a>';
        html += '<div class="att-card">' + main +
          '<a class="att-dl" href="' + href + '" download aria-label="下载 ' + esc(a.filename) + '" title="下载">' + I('download', 'ic-sm') + '</a></div>';
      });
      html += '</div>';
    }
    html += '</div>';

    // sandbox 必须带 allow-downloads：邮件内的下载外链（如电子发票 PDF，Content-Disposition: attachment）在缺少该 token 时会被 Chromium 静默拦截
    const trHasHtml = !!(trView.tr && (trView.tr.html || trView.tr.htmlImages));
    if (trView.showing && trHasHtml) {
      html += '<div class="reader-body translation-body"><iframe class="email-frame translation-frame" sandbox="allow-popups allow-popups-to-escape-sandbox allow-downloads" referrerpolicy="no-referrer" title="邮件译文"></iframe></div>';
    } else if (trView.showing) {
      html += '<div class="reader-body translation-body plain"><div class="translated-content">' + esc(trView.tr.bodyText || '（无正文）') + '</div>' +
        (trView.tr.truncated ? '<p class="translation-note">' + I('info', 'ic-sm') + '正文较长，仅翻译了前部内容。</p>' : '') + '</div>';
    } else {
      html += '<div class="reader-body"><iframe class="email-frame" sandbox="allow-popups allow-popups-to-escape-sandbox allow-downloads" referrerpolicy="no-referrer" title="邮件正文"></iframe></div>';
    }
    html += '</div>';
    pane.innerHTML = html;
    const frame = pane.querySelector('iframe.email-frame');
    if (frame) {
      if (trView.showing) {
        frame.srcdoc = frameDocForTheme((d.images_loaded && trView.tr.htmlImages) ? trView.tr.htmlImages : (trView.tr.html || ''));
      } else {
        frame.srcdoc = frameDocForTheme(d.html_images || d.html || '');
      }
    }
    if (focusAction) {
      const back = pane.querySelector('[data-reader-action="' + focusAction + '"]');
      if (back && !back.disabled) {
        try { back.focus({ preventScroll: true }); } catch (e) { try { back.focus(); } catch (err) { /* ignore */ } }
      }
    }
  }

  function updateReaderToolbar() {
    const d = S.detail;
    if (!d) return;
    const pane = $id('reader-pane');
    if (!pane) return;
    pane.querySelectorAll('[data-reader-action="toggle-star"]').forEach((starBtn) => {
      const label = d.flagged ? '取消星标' : '加星标';
      if (starBtn.classList.contains('menu-item')) {
        starBtn.innerHTML = I(d.flagged ? 'star-filled' : 'star', 'ic-sm') + label;
        return;
      }
      starBtn.classList.toggle('active', !!d.flagged);
      starBtn.title = label;
      starBtn.setAttribute('aria-label', label);
      starBtn.setAttribute('aria-pressed', d.flagged ? 'true' : 'false');
      starBtn.innerHTML = I(d.flagged ? 'star-filled' : 'star');
    });
    pane.querySelectorAll('[data-reader-action="toggle-read"]').forEach((readBtn) => {
      const label = d.seen ? '标为未读' : '标为已读';
      if (readBtn.classList.contains('menu-item')) {
        readBtn.innerHTML = I(d.seen ? 'mail-open' : 'mail', 'ic-sm') + label;
        return;
      }
      readBtn.title = label;
      readBtn.setAttribute('aria-label', label);
      readBtn.setAttribute('aria-pressed', d.seen ? 'true' : 'false');
      readBtn.innerHTML = I(d.seen ? 'mail-open' : 'mail');
    });
    const av = stepAvailability();
    const prevBtn = pane.querySelector('[data-reader-action="prev-msg"]');
    if (prevBtn) prevBtn.disabled = !av.prev;
    const nextBtn = pane.querySelector('[data-reader-action="next-msg"]');
    if (nextBtn) nextBtn.disabled = !av.next;
  }

  function mobileReading() {
    return window.innerWidth <= 760;
  }

  function pushReaderHistory() {
    if (S.readerPushed || !mobileReading()) return;
    try {
      history.pushState({ xmailReader: 1 }, '');
      S.readerPushed = true;
    } catch (e) {
      S.readerPushed = false;
    }
  }

  function closeReader(opts) {
    opts = opts || {};
    if (!opts.fromHistory && !opts.skipHistory && S.readerPushed) {
      S.readerPushed = false;
      try {
        history.back();
        return;
      } catch (e) { /* fall through and close */ }
    }
    if (S.attachViewer && S.attachViewer.key) {
      clearAttachmentViewerState();
      if (XM.setAttachmentViewing) XM.setAttachmentViewing('');
    }
    const releaseHistory = !!(opts.skipHistory && S.readerPushed);
    if (S.detailAbort) {
      try { S.detailAbort.abort(); } catch (e) { /* ignore */ }
      S.detailAbort = null;
    }
    resetReaderTranslation();
    S.readerPushed = false;
    S.selectedId = null;
    S.detail = null;
    S.readerLoading = false;
    S.readerError = '';
    S.detailSeq++;
    if (!opts.keepReading) document.body.classList.remove('reading');
    setActiveRow(null);
    renderReader();
    updateScrollTopBtn();
    syncUrlState();
    if (releaseHistory) {
      try { history.back(); } catch (e) { /* ignore */ }
    }
  }
  XM.closeReader = closeReader;

  async function loadDetail(id, opts) {
    opts = opts || {};
    const silent = !!opts.silent && !!(S.detail && Number(S.detail.id) === Number(id)) && Number(S.selectedId) === Number(id);
    if (!silent && S.attachViewer && S.attachViewer.key) {
      closeAttachmentPreview({ skipHistory: true, keepReading: true, skipRender: true });
    }
    const seq = ++S.detailSeq;
    if (S.detailAbort) {
      try { S.detailAbort.abort(); } catch (e) { /* ignore */ }
      S.detailAbort = null;
    }
    const ctrl = new AbortController();
    S.detailAbort = ctrl;
    if (!silent) {
      resetReaderTranslation();
      S.readerLoading = true;
      S.readerError = '';
      S.detail = null;
      renderReader();
    }
    try {
      const theme = XM.effectiveTheme();
      const detail = await api(detailFetchUrl(id, theme), { signal: ctrl.signal });
      if (S.detailAbort === ctrl) S.detailAbort = null;
      if (seq !== S.detailSeq || Number(S.selectedId) !== Number(id)) return;
      if (viewCaps().readerPane === 'hidden') return;
      if (theme !== XM.effectiveTheme()) {
        loadDetail(id, opts);
        return;
      }
      S.detail = detail;
      S.readerLoading = false;
      S.readerError = '';
      renderReader();
      if (
        S.translation && Number(S.translation.messageId) === Number(id)
        && S.translation.showTranslated && !S.translation.loading
        && detail.images_loaded && !S.translation.htmlImages
      ) {
        refreshTranslationTheme(id, XM.effectiveTheme());
      }
      if (!silent) markReadOnOpen(id);
    } catch (e) {
      if (S.detailAbort === ctrl) S.detailAbort = null;
      if (seq !== S.detailSeq || Number(S.selectedId) !== Number(id)) return;
      if (viewCaps().readerPane === 'hidden') return;
      if (silent) {
        if (e.status !== 401 && !e.canceled) toast(e.message || '刷新邮件失败', 'error', 3500);
        return;
      }
      S.readerLoading = false;
      if (e.status === 401 || e.canceled) return;
      S.readerError = e.message || '加载失败';
      renderReader();
    }
  }

  function selectMessage(id) {
    id = Number(id);
    if (Number(S.selectedId) === id && (S.readerLoading || (S.detail && Number(S.detail.id) === id))) {
      if (S.attachViewer && S.attachViewer.key) closeAttachmentPreview({ skipHistory: true, keepReading: true });
      if (window.innerWidth <= 760) {
        document.body.classList.add('reading');
        pushReaderHistory();
      }
      return;
    }
    S.selectedId = id;
    S.readerError = '';
    document.body.classList.add('reading');
    pushReaderHistory();
    closeSidebar();
    setActiveRow(id);
    syncUrlState();
    loadDetail(id);
  }
  XM.selectMessage = selectMessage;

  async function markReadOnOpen(id) {
    id = Number(id);
    const loc = findRow(id);
    if (!loc) {
      // 当前列表未加载该邮件（如直接打开链接）：仍按详情状态标记已读
      if (S.detail && Number(S.detail.id) === id && !S.detail.seen) await toggleFlag(id, 'read');
      return;
    }
    const item = loc.item;
    const isThreadSummary = !loc.child && isThreadItem(item) && (Number(item.thread_count) || 0) > 1;
    let ids = [id];
    if (isThreadSummary) {
      ids = summaryUnreadIds(item);
      if (!ids.length) return;
      const eff = applyThreadReadOptimistic(item, ids);
      if (!eff.changed) return;
    } else {
      if (item.seen) return;
      const eff = applyOptimistic([id], 'read');
      if (!eff.changed) return;
    }
    renderSidebar();
    renderListHeader();
    updateReaderToolbar();
    try {
      markLocalChange();
      await api('/api/messages/action', { method: 'POST', body: { ids, action: 'read' } });
    } catch (e) {
      if (e.status !== 401) toast(e.message || '标记已读失败', 'error', 4000);
      await refreshAfterMutation();
      return;
    }
    pruneLeavingRows([id]);
    await refreshOverviewOnly();
  }

  async function refreshAfterMutation() {
    await refreshOverviewOnly();
    const ok = await refreshLoaded();
    if (S.detail) updateReaderToolbar();
    return ok;
  }
  XM.refreshAfterMutation = refreshAfterMutation;

  async function toggleFlag(id, kind) {
    id = Number(id);
    const loc = findRow(id);
    const dMatch = !!(S.detail && Number(S.detail.id) === id);
    if (!loc && !dMatch) return;
    let action;
    if (loc) {
      action = kind === 'star'
        ? (loc.item.flagged ? 'unstar' : 'star')
        : (loc.item.seen ? 'unread' : 'read');
    } else {
      action = kind === 'star'
        ? (S.detail.flagged ? 'unstar' : 'star')
        : (S.detail.seen ? 'unread' : 'read');
    }
    const eff = applyOptimistic([id], action);
    if (!eff.changed && dMatch && !loc) {
      const counts = S.overview.counts || (S.overview.counts = {});
      const d = S.detail;
      const role = d.folder_role || 'inbox';
      const inInbox = role === 'inbox';
      const nonPromo = d.category !== 'promo';
      const snoozed = itemSnoozed(d);
      const affectsUnread = inInbox && nonPromo && !snoozed;
      const affectsStarred = role !== 'junk' && role !== 'trash' && nonPromo && !snoozed;
      const inScopeAccount = S.accountId == null || Number(d.account_id) === Number(S.accountId);
      const affectsScope = S.view === 'starred'
        ? (!!d.flagged && role !== 'junk' && role !== 'trash' && !snoozed && inScopeAccount &&
            (S.category ? d.category === S.category : nonPromo))
        : (INBOX_VIEWS.has(S.view)
            ? (inInbox && !snoozed && inScopeAccount && (S.category ? d.category === S.category : nonPromo))
            : true);
      if (kind === 'star') {
        if (affectsStarred) counts.starred = Math.max(0, (counts.starred || 0) + (action === 'star' ? 1 : -1));
      } else {
        const delta = action === 'read' ? -1 : 1;
        if (affectsUnread) {
          counts.unread = Math.max(0, (counts.unread || 0) + delta);
          const acc = accountById(d.account_id);
          if (acc) acc.unread = Math.max(0, (acc.unread || 0) + delta);
        }
        if (affectsScope) S.unreadTotal = Math.max(0, (S.unreadTotal || 0) + delta);
      }
    }
    if (eff.changed || dMatch) {
      renderSidebar();
      renderListHeader();
      updateReaderToolbar();
    }
    try {
      markLocalChange();
      await api('/api/messages/action', { method: 'POST', body: { ids: [id], action } });
    } catch (e) {
      if (e.status !== 401) toast(e.message || '操作失败', 'error', 4500);
      await refreshAfterMutation();
      return;
    }
    if (loc) pruneLeavingRows([id]);
    else renderListHeader();
    await refreshOverviewOnly();
  }
  XM.toggleFlag = toggleFlag;

  async function doAction(ids, action, opts) {
    opts = opts || {};
    ids = (ids || []).map(Number).filter((n) => !Number.isNaN(n));
    if (!ids.length) return false;
    if (action === 'move' && !opts.folder) {
      toast('请选择目标文件夹', 'info', 2200);
      return false;
    }
    const structural = STRUCTURAL_ACTIONS.has(action);
    const isLabel = LABEL_ACTIONS.has(action);
    const permanent = action === 'delete' && S.view === 'trash';
    if (isLabel && !opts.labelId) {
      toast('请选择标签', 'info', 2200);
      return false;
    }
    if (!structural && !isLabel) {
      applyOptimistic(ids, action);
      renderSidebar();
      renderListHeader();
      updateReaderToolbar();
    }
    let updated = ids.length;
    let skipped = 0;
    try {
      const body = { ids, action };
      if (action === 'move') body.folder = opts.folder || '';
      if (isLabel) body.label_id = Number(opts.labelId);
      markLocalChange();
      const res = await api('/api/messages/action', { method: 'POST', body });
      if (res && res.updated != null && Number.isFinite(Number(res.updated))) updated = Number(res.updated);
      skipped = Number(res && res.skipped) || 0;
    } catch (e) {
      if (e.status !== 401) toast(e.message || '操作失败', 'error', 5000);
      await refreshAfterMutation();
      return false;
    }
    if (skipped > 0) {
      if (updated > 0) {
        toast(actionDoneText(action, updated, opts.folder, permanent) + '；目标文件夹不可用，已跳过 ' + skipped + ' 封', 'info', 3500);
        await refreshAfterMutation();
        if (structural && ids.includes(Number(S.selectedId)) && !findRow(S.selectedId)) {
          closeReader({ skipHistory: true });
        }
        return true;
      }
      toast('未处理：目标文件夹不可用，已跳过 ' + skipped + ' 封', 'error', 4500);
      return false;
    }
    if (!opts.silent) {
      toast(actionDoneText(action, updated, opts.folder, permanent), 'success', 2200);
    }
    if (isLabel) {
      ids.forEach((id) => { S.selectedIds.delete(id); S.excludedIds.delete(id); });
      await refreshLoaded();
      await refreshOverviewOnly();
      if (S.detail && ids.includes(Number(S.detail.id))) await loadDetail(S.detail.id, { silent: true });
      return true;
    }
    if (structural) {
      if (ids.includes(Number(S.selectedId))) closeReader({ skipHistory: true });
      ids.forEach((id) => { S.selectedIds.delete(id); S.excludedIds.delete(id); });
    }
    if (structural) {
      if (S.threaded || S.view === 'starred') await refreshLoaded();
      else removeLocalRows(ids);
    } else {
      pruneLeavingRows(ids);
    }
    await refreshOverviewOnly();
    return true;
  }
  XM.doAction = doAction;

  function currentScopeMatches(scope) {
    return (S.view || 'inbox') === (scope.view || 'inbox')
      && (S.view === 'folder' ? (S.folder || '') : '') === (scope.folder || '')
      && (S.category || '') === (scope.category || '')
      && (S.accountId != null ? Number(S.accountId) : null) === (scope.account_id != null ? Number(scope.account_id) : null)
      && (S.q || '') === (scope.q || '')
      && JSON.stringify(S.filters || []) === JSON.stringify(scope.filters || [])
      && (S.filterMatch || 'all') === (scope.match || 'all')
      && (S.filterSort || 'date') === (scope.sort || 'date');
  }

  function detailMatchesScope(d, scope) {
    if (!d || scope.q || S.q) return false;
    const id = Number(d.id);
    if ((scope.exclude_ids || []).some((x) => Number(x) === id)) return false;
    const view = scope.view || 'inbox';
    if (view === 'folder') {
      if (Number(d.account_id) !== Number(scope.account_id)) return false;
      if ((d.folder || '') !== (scope.folder || '')) return false;
    } else {
      const dRole = d.folder_role || 'inbox';
      if (view === 'starred') {
        if (dRole === 'junk' || dRole === 'trash') return false;
        if (!d.flagged) return false;
        if (d.snoozed_until && Number(d.snoozed_until) > (Number((S.overview && S.overview.server_time) || 0) || Math.floor(Date.now() / 1000))) return false;
      } else {
        const role = { inbox: 'inbox', unread: 'inbox', attachments: 'inbox', sent: 'sent', archive: 'archive', junk: 'junk', trash: 'trash' }[view] || 'inbox';
        if (dRole !== role) return false;
        if ((view === 'inbox' || view === 'unread' || view === 'attachments') &&
            d.snoozed_until && Number(d.snoozed_until) > (Number((S.overview && S.overview.server_time) || 0) || Math.floor(Date.now() / 1000))) return false;
        if (view === 'unread' && d.seen) return false;
        if (view === 'attachments' && !d.has_attachments) return false;
      }
      if (scope.account_id != null && Number(d.account_id) !== Number(scope.account_id)) return false;
    }
    if (scope.category && d.category !== scope.category) return false;
    if (!scope.category && INBOX_VIEWS.has(view) && d.category === 'promo') return false;
    return true;
  }

  async function runScopeAction(action, folder, opts) {
    opts = opts || {};
    const isLabel = LABEL_ACTIONS.has(action);
    if (isLabel && !opts.labelId) {
      toast('请选择标签', 'info', 2200);
      return;
    }
    const initial = opts.total != null ? opts.total : selectedCount();
    const detailId = S.detail ? Number(S.detail.id) : null;
    S.bulkBusy = true;
    S.bulkProgress = { done: 0, total: initial, action };
    renderListHeader();
    const scope = {
      view: S.view,
      folder: S.view === 'folder' ? (S.folder || '') : '',
      category: S.category || '',
      account_id: S.accountId != null ? S.accountId : null,
      q: S.q || '',
      filters: S.filters && S.filters.length ? S.filters : undefined,
      match: S.filterMatch || 'all',
      sort: S.filterSort || 'date',
      as_of_id: S.asOfId || undefined,
      exclude_ids: opts.markAll ? [] : Array.from(S.excludedIds),
    };
    let updated = 0;
    let skippedAny = false;
    let complete = false;
    try {
      for (let round = 0; round < 100; round++) {
        const body = { action, scope };
        if (action === 'move') body.folder = folder || '';
        if (isLabel) body.label_id = Number(opts.labelId);
        markLocalChange();
        const res = await api('/api/messages/action', { method: 'POST', body, timeout: 120000 });
        const n = Number(res.updated) || 0;
        updated += n;
        if (Number(res.skipped) > 0) skippedAny = true;
        if (S.bulkProgress) S.bulkProgress.done = updated;
        renderListHeader();
        const remaining = Number(res.remaining) || 0;
        if (remaining <= 0) { complete = true; break; }
        if (n <= 0) break;
      }
    } catch (e) {
      if (e.status !== 401) toast(e.message || '批量操作中断', 'error', 5000);
    }
    if (updated) stateVersion++;
    S.bulkProgress = null;
    clearSelection();
    try {
      if (updated) {
        const msg = actionDoneText(action, updated, folder, S.view === 'trash') +
          (skippedAny ? '；部分邮件因目标文件夹不可用已跳过' : '');
        const type = complete && !skippedAny ? 'success' : 'info';
        toast(msg + (complete ? '' : '（未全部完成）'), type, 2800);
      } else if (complete && opts.markAll) {
        toast('当前范围没有未读邮件', 'info', 2200);
      } else if (!complete) {
        toast(skippedAny ? '未处理：目标文件夹不可用，部分邮件已跳过' : '没有可处理的邮件', skippedAny ? 'error' : 'info', 2800);
      }
      const refreshThreads = S.threaded;
      const prevThreadCounts = {};
      if (refreshThreads) {
        Object.keys(S.threadChildren).forEach((k) => {
          if (Array.isArray(S.threadChildren[k])) prevThreadCounts[k] = S.threadChildren[k].length;
        });
        S.threadChildren = {};
        S.threadErrors = {};
        S.threadLoading = {};
        S.threadTotals = {};
        S.threadMoreLoading = {};
      }
      const refreshOk = await refreshAfterMutation();
      if (refreshThreads && S.expandedThreads.size) {
        await Promise.all(Array.from(S.expandedThreads).map((key) => loadThreadChildren(key, { minLoaded: prevThreadCounts[key] || 100 })));
      }
      if (!refreshOk && updated > 0 && currentScopeMatches(scope)) {
        if (action === 'read') S.unreadTotal = (opts.markAll && complete) ? 0 : Math.max(0, (Number(S.unreadTotal) || 0) - updated);
        else if (action === 'unread') S.unreadTotal = Math.max(0, (Number(S.unreadTotal) || 0) + updated);
        renderListHeader();
      }
      if (isLabel && updated > 0 && S.detail) {
        await loadDetail(S.detail.id, { silent: true });
      }
      if (detailId != null && S.detail && Number(S.detail.id) === detailId) {
        const inScope = currentScopeMatches(scope) && detailMatchesScope(S.detail, scope);
        if (STRUCTURAL_ACTIONS.has(action)) {
          if (updated > 0 && (refreshOk ? (!findRow(detailId) && (inScope || !!scope.q)) : (complete && inScope))) closeReader({ skipHistory: true });
        } else if (action === 'read' || action === 'unread' || action === 'star' || action === 'unstar') {
          const field = action === 'star' || action === 'unstar' ? 'flagged' : 'seen';
          const value = action === 'read' || action === 'star';
          const loc = refreshOk ? findRow(detailId) : null;
          if (loc) S.detail[field] = !!loc.item[field];
          else if (updated > 0 && complete && inScope) S.detail[field] = value;
          updateReaderToolbar();
        }
      }
    } finally {
      S.bulkBusy = false;
      renderListHeader();
    }
  }

  async function markAllRead() {
    if (S.bulkBusy) return;
    let total = Math.max(0, Number(S.unreadTotal) || 0);
    if (total <= 0) return;
    if (mqPhone && mqPhone.matches) {
      const ok = await confirmDialog({
        title: '将当前范围的 ' + total + ' 封未读邮件标为已读？',
        message: '这会改变这些邮件的已读状态；需要时可在每封邮件中重新标为未读。',
        confirmText: '全部标为已读',
      });
      if (!ok) return;
      if (S.bulkBusy) return;
      total = Math.max(0, Number(S.unreadTotal) || 0);
      if (total <= 0) return;
    }
    resetSelection();
    syncSelectionDom();
    if (XM.announce) XM.announce('正在将当前范围的 ' + total + ' 封未读邮件标为已读');
    await runScopeAction('read', '', { total, markAll: true });
  }

  async function runBulk(action, folder, labelId) {
    if (S.bulkBusy) return;
    const count = selectedCount();
    if (!count) return;
    if (action === 'move' && !folder) {
      toast('请选择目标文件夹', 'info', 2200);
      return;
    }
    const isLabel = LABEL_ACTIONS.has(action);
    if (isLabel && !featureOn('labels')) return;
    const lid = labelId != null ? Number(labelId) : 0;
    if (isLabel && !lid) {
      toast('请选择标签', 'info', 2200);
      return;
    }
    if (S.scopeAll) {
      const permanent = S.view === 'trash';
      if (action === 'delete') {
        const ok = await confirmDialog({
          title: (permanent ? '永久删除全部 ' : '删除全部 ') + count + ' 封邮件？',
          message: permanent
            ? '将按当前筛选范围分批彻底删除（每次最多 200 封），此操作无法恢复。'
            : '将按当前筛选范围分批移至废纸篓（每次最多 200 封）；在废纸篓中再次删除才会彻底清除。',
          confirmText: permanent ? '全部永久删除' : '全部移至废纸篓',
          danger: true,
        });
        if (!ok) return;
      }
      await runScopeAction(action, folder, isLabel ? { labelId: lid } : undefined);
      return;
    }
    const ids = Array.from(S.selectedIds);
    if (!ids.length) return;
    if (action === 'delete') {
      await confirmDelete(ids);
      renderListHeader();
      return;
    }
    const opts = { folder };
    if (isLabel) opts.labelId = lid;
    const ok = await doAction(ids, action, opts);
    if (ok) clearSelection();
  }

  async function confirmDelete(ids) {
    ids = (ids || []).map(Number).filter((n) => !Number.isNaN(n));
    const n = ids.length;
    if (!n) return false;
    const permanent = S.view === 'trash';
    const ok = await confirmDialog({
      title: permanent
        ? (n > 1 ? ('永久删除选中的 ' + n + ' 封邮件？') : '永久删除这封邮件？')
        : (n > 1 ? ('删除选中的 ' + n + ' 封邮件？') : '删除这封邮件？'),
      message: permanent
        ? '邮件将从邮箱服务器和本地缓存中彻底删除，无法恢复。'
        : '邮件会被移至废纸篓文件夹；在废纸篓中再次删除会彻底清除。',
      confirmText: permanent ? '永久删除' : '移至废纸篓',
      danger: true,
    });
    if (!ok) return false;
    return await doAction(ids, 'delete');
  }

  /* ---------- 附件预览（阅读窗格内） ---------- */
  function attachmentPreviewKey(messageId, att) {
    return Number(messageId) + ':' + Number(att && att.idx);
  }

  function revokeAttViewerUrl(v) {
    if (!v) return;
    if (v.url && window.URL && URL.revokeObjectURL) {
      try { URL.revokeObjectURL(v.url); } catch (e) { /* ignore */ }
    }
    if (v.probeUrl && window.URL && URL.revokeObjectURL) {
      try { URL.revokeObjectURL(v.probeUrl); } catch (e) { /* ignore */ }
    }
    v.url = '';
    v.probeUrl = '';
  }

  function clearAttachmentViewerState() {
    attachPreviewSeq += 1;
    const v = S.attachViewer;
    if (!v) return;
    if (v.abort) {
      try { v.abort.abort(); } catch (e) { /* ignore */ }
      v.abort = null;
    }
    revokeAttViewerUrl(v);
    S.attachViewer = null;
  }

  function pushPreviewHistory() {
    if (!mobileReading()) return false;
    try {
      history.pushState({ xmailPreview: 1 }, '');
      return true;
    } catch (e) {
      return false;
    }
  }

  /* 附件查看器数据源适配器：不直接耦合附件中心的内部存储字段 */
  function attachmentViewerSource(v) {
    if (v && v.from === 'files') {
      const items = (S.attachCenter && S.attachCenter.items) || [];
      return {
        items,
        hasMore: !!(S.attachCenter && S.attachCenter.nextCursor),
        loadMore: () => (XM.loadMoreAttachments ? XM.loadMoreAttachments() : Promise.resolve(false)),
      };
    }
    const d = S.detail;
    return {
      items: (d && d.attachments) || [],
      hasMore: false,
      loadMore: () => Promise.resolve(false),
    };
  }

  function viewerSequence() {
    const v = S.attachViewer;
    if (!v || !v.key) return [];
    if (v.from === 'files') {
      const items = attachmentViewerSource(v).items || [];
      return items
        .filter((it) => attPreviewKind(it))
        .map((it) => ({
          key: attachmentPreviewKey(it.message_id, it),
          messageId: Number(it.message_id),
          att: it,
        }));
    }
    const d = S.detail;
    if (!d) return [];
    return (d.attachments || [])
      .filter((a) => !a.inline && attPreviewKind(a))
      .map((a) => ({
        key: attachmentPreviewKey(d.id, a),
        messageId: Number(d.id),
        att: a,
      }));
  }

  function viewerNavState() {
    const v = S.attachViewer;
    if (!v || !v.key) return { prev: false, next: false, index: -1, total: 0 };
    const seq = viewerSequence();
    const index = seq.findIndex((x) => x.key === v.key);
    const more = attachmentViewerSource(v).hasMore;
    if (index === -1) {
      return { prev: seq.length > 0, next: seq.length > 0 || more, index: -1, total: seq.length };
    }
    return {
      prev: index > 0,
      next: index < seq.length - 1 || more,
      index,
      total: seq.length,
    };
  }

  function renderAttachmentViewer() {
    const pane = $id('reader-pane');
    const v = S.attachViewer;
    if (!pane || !v) return;
    const att = v.item || {};
    const filename = att.filename || '附件';
    const href = '/api/messages/' + Number(v.messageId) + '/attachments/' + Number(v.idx);
    const nav = viewerNavState();
    const fromDetail = S.detail && Number(S.detail.id) === Number(v.messageId) ? S.detail : null;
    const subject = att.subject || (fromDetail && fromDetail.subject) || '';
    const sender = att.sender_name || att.sender_email || (fromDetail && (fromDetail.sender_name || fromDetail.sender_email)) || '';
    const dateTs = Number(att.date_ts || (fromDetail && fromDetail.date_ts) || 0);
    const metaBits = [];
    if (att.size != null) metaBits.push(fmtSize(att.size));
    if (att.content_type) metaBits.push(att.content_type);
    if (sender) metaBits.push(sender);
    if (dateTs) metaBits.push(fmtFull(dateTs));

    const zoomHtml = v.kind === 'image'
      ? '<div class="att-viewer-zoom" role="group" aria-label="图片缩放">' +
          [['contain', '适应窗口'], ['width', '适应宽度'], ['actual', '原始大小']].map(([z, label]) =>
            '<button type="button" class="att-zoom-btn' + (v.zoom === z ? ' active' : '') + '" data-att-zoom="' + z + '" aria-pressed="' + (v.zoom === z ? 'true' : 'false') + '">' + label + '</button>'
          ).join('') +
        '</div>'
      : '';

    let bodyHtml = '';
    if (v.loading) {
      bodyHtml = '<div class="att-viewer-state">' + I('loader', 'spin') + '<span>正在加载预览…</span></div>';
    } else if (v.error) {
      bodyHtml = '<div class="att-viewer-state error">' + I('alert-circle') + '<span>' + esc(v.error) + '</span>' +
        '<a class="btn btn-secondary btn-sm" href="' + href + '" download>' + I('download', 'ic-sm') + '下载文件</a></div>';
    } else if (v.kind === 'image' && v.url) {
      bodyHtml = '<div class="att-viewer-scroll zoom-' + esc(v.zoom) + '">' +
        '<img class="att-viewer-img" alt="' + esc(filename) + '" src="' + v.url + '">' +
        '</div>';
    } else if (v.kind === 'pdf' && v.url) {
      bodyHtml = '<iframe class="att-viewer-pdf" title="' + esc(filename) + '" src="' + v.url + '"></iframe>';
    } else if (v.kind === 'text') {
      bodyHtml = '<pre class="att-viewer-text">' + esc(v.text || '') + '</pre>';
    } else {
      bodyHtml = '<div class="att-viewer-state"><span>此格式暂不支持在线预览，请下载后查看。</span></div>';
    }

    let html = '<div class="reader-view att-viewer" data-att-viewer="1">';
    html += '<div class="reader-toolbar att-viewer-toolbar">' +
      '<div class="tb-left">' +
      '<button type="button" class="icon-btn mobile-back" data-att-viewer-action="close" aria-label="返回" title="返回">' + I('arrow-left') + '</button>' +
      '<span class="att-viewer-badge">' + I('eye', 'ic-sm') + '<span>附件预览</span></span>' +
      (subject ? '<span class="att-viewer-subject" title="' + esc(subject) + '">' + esc(subject) + '</span>' : '') +
      '</div>' +
      '<div class="tb-right">' +
      '<button type="button" class="icon-btn" data-att-viewer-action="prev" aria-label="上一个附件" title="上一个附件 (K)"' + (nav.prev ? '' : ' disabled') + '>' + I('chevron-up') + '</button>' +
      '<button type="button" class="icon-btn" data-att-viewer-action="next" aria-label="下一个附件" title="下一个附件 (J)"' + (nav.next ? '' : ' disabled') + '>' + I('chevron-down') + '</button>' +
      '<span class="tb-sep"></span>' +
      '<a class="tb-btn att-viewer-download" href="' + href + '" download title="下载">' + I('download', 'ic-sm') + '<span>下载</span></a>' +
      (v.from === 'files'
        ? '<button type="button" class="tb-btn att-viewer-origin" data-att-viewer-action="open-message" title="查看原邮件">' + I('mail-open', 'ic-sm') + '<span>原邮件</span></button>'
        : '<button type="button" class="tb-btn att-viewer-origin" data-att-viewer-action="back-message" title="返回邮件">' + I('mail', 'ic-sm') + '<span>返回邮件</span></button>') +
      '<button type="button" class="icon-btn" data-att-viewer-action="close" aria-label="关闭预览" title="关闭预览 (Esc)">' + I('x') + '</button>' +
      '</div>' +
      '</div>';
    html += '<div class="att-viewer-head">' +
      '<div class="att-viewer-title-row">' +
      '<h2 class="att-viewer-name" title="' + esc(filename) + '">' + esc(filename) + '</h2>' +
      zoomHtml +
      '</div>' +
      '<div class="att-viewer-meta">' + esc(metaBits.join(' · ')) + '</div>' +
      '</div>';
    html += '<div class="reader-body att-viewer-body">' + bodyHtml + '</div>';
    html += '</div>';
    pane.innerHTML = html;
  }

  function setViewerZoom(zoom) {
    const v = S.attachViewer;
    if (!v || v.kind !== 'image') return;
    if (zoom !== 'contain' && zoom !== 'width' && zoom !== 'actual') return;
    v.zoom = zoom;
    v.zoomTouched = true;
    const wrap = document.querySelector('#reader-pane .att-viewer-scroll');
    if (wrap) {
      wrap.classList.remove('zoom-contain', 'zoom-width', 'zoom-actual');
      wrap.classList.add('zoom-' + zoom);
      try { wrap.scrollTop = 0; wrap.scrollLeft = 0; } catch (e) { /* ignore */ }
    }
    document.querySelectorAll('#reader-pane [data-att-zoom]').forEach((btn) => {
      const on = btn.dataset.attZoom === zoom;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }

  function updateAttachmentViewerNav() {
    const v = S.attachViewer;
    if (!v || !v.key) return;
    const pane = $id('reader-pane');
    if (!pane) return;
    const nav = viewerNavState();
    const prev = pane.querySelector('[data-att-viewer-action="prev"]');
    if (prev) prev.disabled = !nav.prev;
    const next = pane.querySelector('[data-att-viewer-action="next"]');
    if (next) next.disabled = !nav.next;
  }
  XM.updateAttachmentViewerNav = updateAttachmentViewerNav;

  function closeAttachmentPreview(opts) {
    opts = opts || {};
    const v = S.attachViewer;
    if (!v || !v.key) {
      if (S.modalType === 'preview') closeModal();
      return;
    }
    if (!opts.fromHistory && !opts.skipHistory && v.pushedHistory) {
      v.pushedHistory = false;
      try {
        history.back();
        return;
      } catch (e) { /* fall through */ }
    }
    const wasFromFiles = v.from === 'files';
    const stayReading = !!opts.keepReading || isExternalListView();
    clearAttachmentViewerState();
    if (XM.setAttachmentViewing) XM.setAttachmentViewing('');
    if (wasFromFiles && !stayReading) document.body.classList.remove('reading');
    if (!opts.skipRender) renderReader();
  }
  XM.closeAttachmentPreview = closeAttachmentPreview;

  async function openAttachmentPreviewFor(messageId, att, opts) {
    opts = opts || {};
    if (!att) return;
    const kind = attPreviewKind(att);
    if (!kind) {
      toast('此格式暂不支持在线预览，请下载后查看', 'info', 3000);
      return;
    }
    const prev = S.attachViewer;
    const from = opts.source || (prev && prev.from) || (isExternalListView() ? 'files' : 'reader');
    const keepHistory = !!opts.keepHistory && !!prev;
    const pushedHistory = keepHistory ? prev.pushedHistory : pushPreviewHistory();
    if (prev) {
      if (prev.abort) { try { prev.abort.abort(); } catch (e) { /* ignore */ } }
      revokeAttViewerUrl(prev);
    }
    if (S.modalType) { try { closeModal(); } catch (e) { /* ignore */ } }
    const seq = ++attachPreviewSeq;
    const ctrl = new AbortController();
    const viewer = {
      key: attachmentPreviewKey(messageId, att),
      messageId: Number(messageId),
      idx: Number(att.idx),
      item: att,
      kind,
      from,
      loading: true,
      error: '',
      url: '',
      probeUrl: '',
      text: '',
      seq,
      zoom: 'contain',
      zoomTouched: false,
      naturalW: 0,
      naturalH: 0,
      pushedHistory,
      abort: ctrl,
    };
    S.attachViewer = viewer;
    if (mobileReading()) document.body.classList.add('reading');
    renderReader();
    if (XM.setAttachmentViewing) XM.setAttachmentViewing(viewer.key, { scroll: true });
    const href = '/api/messages/' + viewer.messageId + '/attachments/' + viewer.idx;
    try {
      const resp = await fetch(href, { credentials: 'same-origin', signal: ctrl.signal });
      if (!resp.ok) throw new Error('加载附件失败（' + resp.status + '）');
      const blob = await resp.blob();
      if (!S.attachViewer || S.attachViewer.seq !== seq) return;
      if (kind === 'text') {
        if (blob.size > 5 * 1024 * 1024) throw new Error('文本附件较大，请下载后查看');
        const full = await blob.text();
        if (!S.attachViewer || S.attachViewer.seq !== seq) return;
        const v = S.attachViewer;
        v.text = full.length > 300000 ? full.slice(0, 300000) + '\n…（仅预览前部内容，完整内容请下载）' : full;
        v.loading = false;
        v.error = '';
        v.abort = null;
        renderReader();
      } else if (kind === 'image') {
        if (blob.size > 25 * 1024 * 1024) throw new Error('图片较大，请下载后查看');
        const url = URL.createObjectURL(blob);
        const probe = new Image();
        probe.onload = () => {
          if (!S.attachViewer || S.attachViewer.seq !== seq) {
            try { URL.revokeObjectURL(url); } catch (e) { /* ignore */ }
            return;
          }
          const v = S.attachViewer;
          if (v.probeUrl === url) v.probeUrl = '';
          if (v.url && v.url !== url) revokeAttViewerUrl(v);
          v.url = url;
          v.naturalW = probe.naturalWidth;
          v.naturalH = probe.naturalHeight;
          if (!v.zoomTouched) v.zoom = probe.naturalHeight > probe.naturalWidth * 1.5 ? 'width' : 'contain';
          v.loading = false;
          v.error = '';
          v.abort = null;
          renderReader();
        };
        probe.onerror = () => {
          try { URL.revokeObjectURL(url); } catch (e) { /* ignore */ }
          if (!S.attachViewer || S.attachViewer.seq !== seq) return;
          const v = S.attachViewer;
          if (v.probeUrl === url) v.probeUrl = '';
          v.loading = false;
          v.error = '图片无法显示，请下载后查看';
          v.abort = null;
          renderReader();
        };
        viewer.probeUrl = url;
        probe.src = url;
      } else if (kind === 'pdf') {
        if (blob.size > 30 * 1024 * 1024) throw new Error('PDF 较大，请下载后查看');
        // 部分邮件附件以 application/octet-stream 存储，需显式指定 PDF MIME 才会被浏览器内嵌查看器渲染
        const pdfBlob = new Blob([blob], { type: 'application/pdf' });
        const url = URL.createObjectURL(pdfBlob);
        if (!S.attachViewer || S.attachViewer.seq !== seq) {
          try { URL.revokeObjectURL(url); } catch (e) { /* ignore */ }
          return;
        }
        const v = S.attachViewer;
        v.url = url;
        v.loading = false;
        v.error = '';
        v.abort = null;
        renderReader();
      }
    } catch (e) {
      if (!S.attachViewer || S.attachViewer.seq !== seq) return;
      if (e && (e.name === 'AbortError' || e.canceled)) return;
      const v = S.attachViewer;
      v.loading = false;
      v.abort = null;
      v.error = (e && e.message) || '预览失败';
      renderReader();
    }
  }
  XM.openAttachmentPreviewFor = openAttachmentPreviewFor;

  async function openAttachmentPreview(id, idx) {
    const d = S.detail;
    if (!d || Number(d.id) !== Number(id)) return;
    const att = (d.attachments || []).find((a) => Number(a.idx) === Number(idx));
    if (!att) return;
    return openAttachmentPreviewFor(d.id, att, { source: 'reader' });
  }
  XM.openAttachmentPreview = openAttachmentPreview;

  async function stepAttachmentPreview(delta) {
    const v = S.attachViewer;
    if (!v || !v.key) return false;
    let seq = viewerSequence();
    let idx = seq.findIndex((x) => x.key === v.key);
    if (idx === -1) {
      if (!seq.length) return false;
      idx = delta > 0 ? -1 : seq.length;
    }
    let next = idx + delta;
    if (next < 0 || next >= seq.length) {
      if (delta > 0 && attachmentViewerSource(v).hasMore) {
        const ok = await attachmentViewerSource(v).loadMore();
        if (ok) {
          seq = viewerSequence();
          idx = seq.findIndex((x) => x.key === v.key);
          next = (idx === -1 ? -1 : idx) + delta;
        }
      }
      if (next < 0 || next >= seq.length) return false;
    }
    const target = seq[next];
    if (!target) return false;
    await openAttachmentPreviewFor(target.messageId, target.att, { source: v.from, keepHistory: true });
    return true;
  }
  XM.stepAttachmentPreview = stepAttachmentPreview;

  function handleAttachmentViewerAction(action) {
    const v = S.attachViewer;
    if (!v) return;
    if (action === 'prev') { stepAttachmentPreview(-1); return; }
    if (action === 'next') { stepAttachmentPreview(1); return; }
    if (action === 'close' || action === 'back-message') { closeAttachmentPreview(); return; }
    if (action === 'open-message') {
      openMessageFromAttachment(v.messageId, v.item && v.item.account_id);
    }
  }

  function closeReaderMenu() {
    const pane = $id('reader-pane');
    if (!pane) return;
    const menu = pane.querySelector('.reader-menu');
    if (menu) menu.hidden = true;
    const btn = pane.querySelector('[data-reader-action="toggle-more"]');
    if (btn) btn.setAttribute('aria-expanded', 'false');
  }
  XM.closeReaderMenu = closeReaderMenu;

  function toggleReaderMenu(btn) {
    const wrap = btn.closest('.tb-more-wrap');
    const menu = wrap ? wrap.querySelector('.reader-menu') : null;
    if (!menu) return;
    const open = menu.hidden;
    menu.hidden = !open;
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      const first = menu.querySelector('.menu-item');
      if (first) setTimeout(() => { try { first.focus({ preventScroll: true }); } catch (e) { /* ignore */ } }, 0);
    }
  }

  let themeRefetchSeq = 0;
  let themeAbort = null;
  const EMAIL_VARIANT_CSS = {
    sepia: 'html,body{background:#fdf6e6!important;color:#2b2418!important}a{color:#7a4b20!important}blockquote{border-left-color:#d9c7a4!important;color:#61553c!important}img[data-xmail-blocked]{outline-color:#d9c7a4!important;background:#f6ecd2!important}',
    mist: 'html,body{background:#fbfdfd!important;color:#142126!important}a{color:#1c5a6e!important}blockquote{border-left-color:#d6e0e3!important;color:#50606a!important}img[data-xmail-blocked]{outline-color:#d6e0e3!important;background:#eef4f6!important}',
    midnight: 'html,body{background:#0b0c0e!important;color:#eceef2!important}a{color:#74c7ab!important}blockquote{border-left-color:#2a2d33!important;color:#a0a5ad!important}img[data-xmail-blocked]{outline-color:#3a3d44!important;background:#141519!important}pre{background:#141519!important;color:#eceef2!important}',
  };
  function frameDocForTheme(html) {
    if (!html) return html;
    const variant = (XM.getActiveTheme && XM.getActiveTheme()) || 'light';
    const css = EMAIL_VARIANT_CSS[variant];
    if (!css) return html;
    // 自带颜色的邮件保留作者配色（服务端标记 data-xmail-colored）；深色变体另需服务端已切深色文档
    if (html.indexOf('data-xmail-colored="1"') !== -1) return html;
    if (variant === 'midnight' && html.indexOf('data-xmail-theme="dark"') === -1) return html;
    const style = '<style data-xmail-variant="' + variant + '">' + css + '</style>';
    return html.indexOf('</head>') >= 0 ? html.replace('</head>', style + '</head>') : style + html;
  }
  XM.frameDocForTheme = frameDocForTheme;
  function applyFrameTheme() {
    const d = S.detail;
    const frame = document.querySelector('#reader-pane iframe.email-frame');
    if (!frame) return;
    if (!d) return;
    const tr = S.translation && Number(S.translation.messageId) === Number(d.id) ? S.translation : null;
    const trShowing = !!(tr && tr.showTranslated && (tr.html || tr.htmlImages));
    frame.srcdoc = frameDocForTheme(trShowing
      ? ((d.images_loaded && tr.htmlImages) ? tr.htmlImages : (tr.html || ''))
      : (d.html_images || d.html || ''));
  }

  async function onThemeChanged(eff, themeId, prevEff) {
    const nextEff = eff || XM.effectiveTheme();
    if (S.settingsOpen && XM.onSettingsThemeChanged) {
      try { XM.onSettingsThemeChanged(nextEff); } catch (e) { /* ignore */ }
    }
    if (prevEff !== undefined && prevEff === nextEff) {
      applyFrameTheme();
      return;
    }
    renderSidebar();
    if (S.detail && Number(S.selectedId) === Number(S.detail.id)) {
      const id = Number(S.detail.id);
      const seq = ++themeRefetchSeq;
      if (themeAbort) { try { themeAbort.abort(); } catch (e) { /* ignore */ } }
      const ctrl = new AbortController();
      themeAbort = ctrl;
      try {
        const theme = XM.effectiveTheme();
        const detail = await api(detailFetchUrl(id, theme), { signal: ctrl.signal });
        if (themeAbort === ctrl) themeAbort = null;
        if (seq !== themeRefetchSeq || !S.detail || Number(S.detail.id) !== id) return;
        S.detail = detail;
        const tr = S.translation && Number(S.translation.messageId) === id ? S.translation : null;
        const trShowing = !!(tr && tr.showTranslated && (tr.html || tr.htmlImages));
        const frame = document.querySelector('#reader-pane iframe.email-frame');
        if (frame && !trShowing) frame.srcdoc = frameDocForTheme(detail.html_images || detail.html || '');
        const printLink = document.querySelector('#reader-pane .reader-menu a[href*="/print"]');
        if (printLink) printLink.href = printUrl(detail, theme);
        if (tr && (tr.html || tr.htmlImages) && !tr.loading) refreshTranslationTheme(id, theme);
      } catch (e) {
        if (themeAbort === ctrl) themeAbort = null;
      }
    } else if (themeAbort) {
      try { themeAbort.abort(); } catch (e) { /* ignore */ }
      themeAbort = null;
    }
  }
  XM.events.on('theme:changed', (p) => {
    p = p || {};
    return onThemeChanged(p.eff, p.id, p.prevEff);
  });

  async function refreshTranslationTheme(id, theme) {
    try {
      const current = S.detail;
      if (!current || Number(current.id) !== Number(id)) return;
      const images = !!current.images_loaded;
      const res = await api('/api/messages/' + encodeURIComponent(id) + '/translate', {
        method: 'POST',
        body: { theme, images, target_lang: (S.translation && S.translation.targetLang) || '' },
        timeout: 90000,
      });
      if (!res || !res.ok) return;
      if (theme !== XM.effectiveTheme()) return;
      if (!S.translation || Number(S.translation.messageId) !== Number(id)) return;
      S.translation.html = res.html || '';
      S.translation.htmlImages = res.html_images || '';
      S.translation.theme = res.theme || theme;
      if (res.provider) S.translation.provider = res.provider;
      if (res.provider_label) S.translation.providerLabel = res.provider_label;
      const d = S.detail;
      const frame = document.querySelector('#reader-pane iframe.email-frame');
      if (frame && d && Number(d.id) === Number(id) && S.translation.showTranslated) {
        frame.srcdoc = frameDocForTheme((d.images_loaded && S.translation.htmlImages)
          ? S.translation.htmlImages
          : (S.translation.html || ''));
      }
    } catch (e) { /* ignore */ }
  }

  async function requestTranslation(id) {
    const d = S.detail;
    if (!d || Number(d.id) !== Number(id)) return;
    if (S.translationAbort) {
      try { S.translationAbort.abort(); } catch (e) { /* ignore */ }
      S.translationAbort = null;
    }
    const ctrl = new AbortController();
    S.translationAbort = ctrl;
    const seq = ++S.translationSeq;
    if (!S.translation || Number(S.translation.messageId) !== Number(id)) {
      S.translation = Object.assign(emptyTranslationState(), { messageId: Number(id) });
    }
    const tr = S.translation;
    tr.messageId = Number(id);
    tr.loading = true;
    tr.error = '';
    tr.showTranslated = false;
    updateReaderTranslationDom();
    try {
      const theme = XM.effectiveTheme();
      const res = await api('/api/messages/' + encodeURIComponent(id) + '/translate', {
        method: 'POST',
        body: { theme, images: !!d.images_loaded },
        timeout: 90000,
        signal: ctrl.signal,
      });
      if (S.translationAbort === ctrl) S.translationAbort = null;
      if (seq !== S.translationSeq) return;
      if (!S.detail || Number(S.detail.id) !== Number(id)) return;
      if (!res || !res.ok) throw new Error((res && res.error) || '翻译失败');
      S.translation = Object.assign(emptyTranslationState(), {
        messageId: Number(id),
        showTranslated: true,
        loading: false,
        error: '',
        subject: res.subject || '',
        bodyText: res.body_text || '',
        html: res.html || '',
        htmlImages: res.html_images || '',
        theme: res.theme || theme,
        targetLang: res.target_lang || '',
        targetLabel: res.target_label || '',
        provider: res.provider || '',
        providerLabel: res.provider_label || '',
        translatedAt: res.translated_at || 0,
        cached: !!res.cached,
        truncated: !!res.truncated,
      });
      renderReader();
      if (theme !== XM.effectiveTheme()) refreshTranslationTheme(id, XM.effectiveTheme());
    } catch (e) {
      if (S.translationAbort === ctrl) S.translationAbort = null;
      if (seq !== S.translationSeq) return;
      if (e.status === 401 || e.canceled) return;
      if (!S.detail || Number(S.detail.id) !== Number(id)) return;
      S.translation.loading = false;
      S.translation.showTranslated = false;
      S.translation.error = e.message || '翻译失败';
      updateReaderTranslationDom();
    }
  }

  function handleToggleTranslation() {
    const d = S.detail;
    if (!d) return;
    const st = translationViewState(d);
    if (st.loading) return;
    if (st.hasTranslation) {
      S.translation.showTranslated = !S.translation.showTranslated;
      renderReader();
      return;
    }
    requestTranslation(Number(d.id));
  }

  async function handleReaderAction(action, el) {
    const d = S.detail;
    if (action === 'open-wizard') { XM.openWizard(); return; }
    if (action === 'close-reader') { closeReader(); return; }
    if (action === 'retry-open') { if (S.selectedId != null) loadDetail(S.selectedId); return; }
    if (action === 'prev-msg') { closeReaderMenu(); stepMessage(-1); return; }
    if (action === 'next-msg') { closeReaderMenu(); stepMessage(1); return; }
    if (!d) return;
    if (action === 'reply') { XM.openCompose('reply', d); return; }
    if (action === 'reply-all') { XM.openCompose('reply_all', d); return; }
    if (action === 'forward') { XM.openCompose('forward', d); return; }
    if (action === 'toggle-translation') { if (!featureOn('translation')) return; handleToggleTranslation(); return; }
    if (action === 'toggle-star' || action === 'toggle-read') {
      if (el && el.closest && el.closest('.reader-menu')) {
        closeReaderMenu();
        const more = document.querySelector('#reader-pane [data-reader-action="toggle-more"]');
        if (more) {
          try { more.focus({ preventScroll: true }); } catch (e) { try { more.focus(); } catch (err) { /* ignore */ } }
        }
      }
      toggleFlag(d.id, action === 'toggle-star' ? 'star' : 'read');
      return;
    }
    if (action === 'toggle-more') { toggleReaderMenu(el); return; }
    if (action === 'archive') { closeReaderMenu(); doAction([d.id], 'archive'); return; }
    if (action === 'junk') { closeReaderMenu(); doAction([d.id], 'junk'); return; }
    if (action === 'notjunk') { closeReaderMenu(); doAction([d.id], 'notjunk'); return; }
    if (action === 'move') {
      const folder = el.dataset.folder || '';
      closeReaderMenu();
      if (folder) doAction([d.id], 'move', { folder });
      return;
    }
    if (action === 'delete') { closeReaderMenu(); confirmDelete([d.id]); return; }
    if (action === 'rule-sender') {
      if (!featureOn('rules_v2')) return;
      closeReaderMenu();
      if (XM.openRuleForSender && d.sender_email) XM.openRuleForSender(d.sender_email);
      return;
    }
    if (action === 'edit-labels') {
      if (!featureOn('labels')) return;
      closeReaderMenu();
      if (XM.openLabelPicker) XM.openLabelPicker([d.id], { onDone: async () => { await refreshLoaded(); } });
      return;
    }
    if (action === 'remove-label') {
      if (!featureOn('labels')) return;
      const labelId = Number(el && el.dataset ? el.dataset.labelId : 0);
      if (!labelId) return;
      const removed = (d.labels || []).find((l) => Number(l.id) === labelId);
      markLocalChange();
      try {
        await api('/api/messages/action', { method: 'POST', body: { ids: [d.id], action: 'remove_label', label_id: labelId } });
        d.labels = (d.labels || []).filter((l) => Number(l.id) !== labelId);
        if (XM.updateReaderLabelDom) XM.updateReaderLabelDom(d);
        toast('已移除标签' + (removed && removed.name ? '「' + removed.name + '」' : ''), 'success', 2000);
        await refreshAfterMutation();
      } catch (e) {
        if (e.status !== 401) toast(e.message || '移除标签失败', 'error', 3500);
      }
      return;
    }
    if (action === 'snooze-one') {
      if (!featureOn('snooze')) return;
      closeReaderMenu();
      if (!XM.openSnoozePicker) return;
      XM.openSnoozePicker([d.id], {
        onDone: async (until) => {
          d.snoozed_until = until;
          await refreshAfterMutation();
          if (S.detail && Number(S.detail.id) === Number(d.id)) loadDetail(d.id, { silent: true });
        },
      });
      return;
    }
    if (action === 'unsnooze') {
      if (!featureOn('snooze')) return;
      markLocalChange();
      try {
        await api('/api/messages/unsnooze', { method: 'POST', body: { ids: [d.id] } });
        d.snoozed_until = null;
        toast('已取消稍后提醒', 'success', 2200);
        await refreshAfterMutation();
        if (S.detail && Number(S.detail.id) === Number(d.id)) loadDetail(d.id, { silent: true });
      } catch (e) {
        if (e.status !== 401) toast(e.message || '取消稍后提醒失败', 'error', 3500);
      }
      return;
    }
    if (action === 'block-sender') {
      if (!featureOn('sender_blocks')) return;
      closeReaderMenu();
      if (XM.openBlockSenderModal) XM.openBlockSenderModal(d);
      return;
    }
    if (action === 'toggle-mute') {
      if (!featureOn('sender_blocks')) return;
      closeReaderMenu();
      if (!d.thread_key) { toast('这封邮件没有会话信息', 'info', 2400); return; }
      const next = !d.thread_muted;
      markLocalChange();
      try {
        await api('/api/threads/' + encodeURIComponent(d.thread_key) + '/mute', {
          method: 'POST',
          body: { muted: next, account_id: Number(d.account_id) },
        });
        d.thread_muted = next;
        d.notify_suppressed = next;
        toast(next ? '已静音此会话的新邮件提醒' : '已取消此会话的静音', 'success', 2600);
        const menuItem = document.querySelector('#reader-pane .reader-menu [data-reader-action="toggle-mute"]');
        if (menuItem) menuItem.innerHTML = I('bell', 'ic-sm') + (next ? '取消会话静音' : '静音此会话');
        const slot = document.querySelector('#reader-pane .reader-mute-slot');
        if (slot) slot.innerHTML = readerMuteChipHtml(d);
        await refreshOverviewOnly();
      } catch (e) {
        if (e.status !== 401) toast(e.message || '更新会话静音失败', 'error', 3500);
      }
      return;
    }
    if (action === 'show-images-once') {
      closeReaderMenu();
      S.sessionImages.add(Number(d.id));
      loadDetail(d.id, { silent: true });
      return;
    }
    if (action === 'allow-sender-images') {
      if (!featureOn('privacy_images')) return;
      closeReaderMenu();
      if (!XM.setSenderImagesAllowed) return;
      try {
        await XM.setSenderImagesAllowed(d, true);
        S.sessionImages.delete(Number(d.id));
        toast('已始终允许此发件地址的远程图片', 'success', 2800);
        loadDetail(d.id, { silent: true });
      } catch (e) {
        if (e.status !== 401) toast(e.message || '保存图片白名单失败', 'error', 3500);
      }
      return;
    }
    if (action === 'block-sender-images') {
      if (!featureOn('privacy_images')) return;
      closeReaderMenu();
      if (!XM.setSenderImagesAllowed) return;
      try {
        await XM.setSenderImagesAllowed(d, false);
        S.sessionImages.delete(Number(d.id));
        toast('已将此发件地址移出图片白名单', 'success', 2600);
        loadDetail(d.id, { silent: true });
      } catch (e) {
        if (e.status !== 401) toast(e.message || '移出图片白名单失败', 'error', 3500);
      }
      return;
    }
    if (action === 'open-privacy-settings') {
      if (XM.openSettings) XM.openSettings('appearance');
      return;
    }
    if (action === 'unsubscribe-mailto') {
      closeReaderMenu();
      if (XM.handleUnsubscribeAction) XM.handleUnsubscribeAction(d, 'mailto');
      return;
    }
    if (action === 'unsubscribe-oneclick') {
      closeReaderMenu();
      if (XM.handleUnsubscribeAction) XM.handleUnsubscribeAction(d, 'one_click');
      return;
    }
    if (action === 'copy-code') { copyText(d.code_value, '验证码已复制'); return; }
    if (action === 'toggle-recipients') {
      const box = el.closest('.sender-info').querySelector('.recipients-detail');
      if (!box) return;
      const open = box.hidden;
      box.hidden = !open;
      el.setAttribute('aria-expanded', open ? 'true' : 'false');
      const ic = el.querySelector('.ic');
      if (ic) ic.style.transform = open ? 'rotate(180deg)' : '';
    }
  }

  /* ---------- 绑定 ---------- */
  function bindApp() {
    const sidebar = $id('sidebar');
    if (sidebar) {
      sidebar.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-side-action]');
        if (btn) handleSideAction(btn.dataset.sideAction, btn);
      });
    }
    const overlay = $id('sidebar-overlay');
    if (overlay) overlay.addEventListener('click', closeSidebar);
    const menuBtn = $id('menu-btn');
    if (menuBtn) {
      menuBtn.innerHTML = I('menu');
      menuBtn.setAttribute('aria-controls', 'sidebar');
      menuBtn.setAttribute('aria-expanded', 'false');
      menuBtn.addEventListener('click', openSidebar);
    }
    if (mqMobile) {
      const onMq = () => { if (!mqMobile.matches) S.sidebarOpen = false; syncSidebarA11y(); };
      if (mqMobile.addEventListener) mqMobile.addEventListener('change', onMq);
      else if (mqMobile.addListener) mqMobile.addListener(onMq);
    }
    if (mqPhone) {
      const onPhone = () => {
        if (!mqPhone.matches) setListHeaderCollapsed(false);
        updateScrollTopBtn();
      };
      if (mqPhone.addEventListener) mqPhone.addEventListener('change', onPhone);
      else if (mqPhone.addListener) mqPhone.addListener(onPhone);
    }
    syncSidebarA11y();
    const composeMini = $id('compose-mini-btn');
    if (composeMini) {
      composeMini.innerHTML = I('compose');
      composeMini.addEventListener('click', () => XM.openCompose('new'));
    }
    const syncBtn = $id('sync-btn');
    if (syncBtn) syncBtn.addEventListener('click', manualSync);
    const scrollTopBtn = $id('scroll-top-btn');
    if (scrollTopBtn) {
      scrollTopBtn.innerHTML = I('chevron-up');
      scrollTopBtn.addEventListener('click', () => {
        const listEl = $id('message-list');
        if (!listEl) return;
        const reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        try { listEl.scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' }); }
        catch (e) { listEl.scrollTop = 0; }
      });
    }
    const ptrIcon = $id('ptr-icon');
    if (ptrIcon) ptrIcon.innerHTML = I('chevron-down');

    const searchIcon = $id('search-icon');
    if (searchIcon) searchIcon.innerHTML = I('search', 'ic-sm');
    const searchClear = $id('search-clear');
    if (searchClear) {
      searchClear.innerHTML = I('x', 'ic-sm');
      searchClear.addEventListener('click', () => { clearSearch(); const inp = $id('search-input'); if (inp) inp.focus(); });
    }
    const searchHelp = $id('search-help');
    if (searchHelp) {
      searchHelp.innerHTML = I('help', 'ic-sm');
      searchHelp.addEventListener('click', () => { if (XM.openHelp) XM.openHelp(); });
    }
    const searchInput = $id('search-input');
    if (searchInput) {
      searchInput.addEventListener('input', () => {
        clearTimeout(S.searchTimer);
        const val = searchInput.value;
        S.searchTimer = setTimeout(() => { S.searchTimer = null; doSearch(val); }, 260);
      });
      searchInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          clearTimeout(S.searchTimer);
          S.searchTimer = null;
          doSearch(searchInput.value);
        } else if (e.key === 'Escape') {
          e.preventDefault();
          if (searchInput.value) { clearSearch(); } else { searchInput.blur(); }
        }
      });
    }

    if (XM.bindSearchUi) XM.bindSearchUi();
    const listHead = document.querySelector('.list-head');
    if (listHead) {
      listHead.addEventListener('click', async (e) => {
        const tab = e.target.closest('.cat-tab');
        if (tab) {
          const cat = tab.dataset.cat || '';
          S.viewId = null;
          S.threadsOverride = null;
          S.category = (S.category === cat) ? '' : cat;
          resetSelection();
          loadMessages();
          return;
        }
        if (e.target.closest('[data-clear-account]')) {
          S.accountId = null;
          if (S.view === 'folder') { S.view = 'inbox'; S.folder = ''; }
          resetSelection();
          loadMessages();
          return;
        }
        if (e.target.closest('[data-clear-search]')) { clearSearch(); return; }
        const listAct = e.target.closest('[data-list-action]');
        if (listAct) { handleListAction(listAct.dataset.listAction); return; }
        const tool = e.target.closest('[data-tool]');
        if (tool && tool.dataset.tool === 'toggle-select') { toggleSelectMode(); return; }
        if (tool && tool.dataset.tool === 'toggle-threads') { toggleThreadsPref(); return; }
        if (tool && tool.dataset.tool === 'mark-all-read') { markAllRead(); return; }
        const menuBtn = e.target.closest('[data-bulk-menu]');
        if (menuBtn) { toggleBulkMenu(menuBtn); return; }
        const bulkBtn = e.target.closest('[data-bulk]');
        if (bulkBtn) {
          const action = bulkBtn.dataset.bulk;
          if (action === 'clear') { clearSelection(); return; }
          if (action === 'select-all-scope') {
            S.scopeAll = true;
            S.selectedIds.clear();
            S.excludedIds.clear();
            syncSelectionDom();
            renderListHeader();
            if (XM.announce) XM.announce('已选择全部 ' + selectedCount() + ' 封邮件');
            return;
          }
          hideBulkMenu();
          if (action === 'manage-labels') {
            if (!featureOn('labels')) return;
            if (XM.openSettings) XM.openSettings('organize');
            return;
          }
          if (action === 'snooze') {
            if (!featureOn('snooze')) return;
            if (S.scopeAll) {
              toast('全选范围不支持稍后提醒，请取消全选后选择具体邮件', 'info', 3200);
              return;
            }
            const ids = Array.from(S.selectedIds);
            if (!ids.length || !XM.openSnoozePicker) return;
            XM.openSnoozePicker(ids, {
              onDone: async () => {
                clearSelection();
                await refreshAfterMutation();
                if (S.detail && ids.includes(Number(S.detail.id))) loadDetail(S.detail.id, { silent: true });
              },
            });
            return;
          }
          const labelId = bulkBtn.dataset.labelId ? Number(bulkBtn.dataset.labelId) : null;
          await runBulk(action, bulkBtn.dataset.folder || '', labelId);
        }
      });
      listHead.addEventListener('change', (e) => {
        if (e.target && e.target.id === 'select-all') setAllLoadedSelected(e.target.checked);
      });
    }

    const listEl = $id('message-list');
    if (listEl) {
      listEl.addEventListener('click', (e) => {
        if (Date.now() < swipeSuppressClickUntil) { e.preventDefault(); e.stopPropagation(); return; }
        if (e.target.closest('.row-check')) return;
        const tgl = e.target.closest('[data-thread-toggle]');
        if (tgl) {
          e.stopPropagation();
          toggleThread(tgl.dataset.threadToggle);
          return;
        }
        const retry = e.target.closest('[data-thread-retry]');
        if (retry) {
          e.stopPropagation();
          loadThreadChildren(retry.dataset.threadRetry);
          return;
        }
        const more = e.target.closest('[data-thread-more]');
        if (more) {
          e.stopPropagation();
          loadThreadChildren(more.dataset.threadMore, { append: true });
          return;
        }
        const copyBtn = e.target.closest('[data-copy-code]');
        if (copyBtn) {
          e.stopPropagation();
          copyText(copyBtn.dataset.copyCode, '验证码已复制');
          return;
        }
        const starBtn = e.target.closest('[data-row-star]');
        if (starBtn) {
          e.stopPropagation();
          toggleFlag(Number(starBtn.dataset.rowStar), 'star');
          return;
        }
        if (e.target.closest('[data-open-filters]')) {
          e.preventDefault();
          if (XM.toggleFilterPanel) XM.toggleFilterPanel();
          return;
        }
        const act = e.target.closest('[data-list-action]');
        if (act) {
          handleListAction(act.dataset.listAction);
          return;
        }
        const row = e.target.closest('.msg-row');
        if (row) {
          if (S.selectMode) {
            e.preventDefault();
            toggleRowSelected(row);
          } else {
            selectMessage(Number(row.dataset.id));
          }
        }
      });
      listEl.addEventListener('change', (e) => {
        const cb = e.target.closest('.row-check');
        if (!cb) return;
        const row = cb.closest('.msg-row');
        if (!row) return;
        const id = Number(cb.dataset.id);
        const ids = rowSelectionIds(row, id);
        setIdsSelected(ids, cb.checked);
        syncSelectionDom();
        renderListHeader();
      });
      listEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          const row = e.target.closest('.msg-row');
          if (row && e.target === row) {
            e.preventDefault();
            if (S.selectMode) toggleRowSelected(row);
            else selectMessage(Number(row.dataset.id));
          }
        }
      });
      let scrollLoadTimer = 0;
      listEl.addEventListener('scroll', () => {
        if (!isListLoadView()) return;
        if (scrollLoadTimer) clearTimeout(scrollLoadTimer);
        scrollLoadTimer = 0;
        if (S.listLoading || S.appending || S.items.length >= S.total) return;
        if (listEl.scrollTop + listEl.clientHeight < listEl.scrollHeight - 180) return;
        // 停顿后再自动加载，避免“加载更多”按钮在点击前移位导致误点邮件行
        scrollLoadTimer = setTimeout(() => {
          scrollLoadTimer = 0;
          if (S.listLoading || S.appending || S.items.length >= S.total) return;
          if (listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - 180) loadMore();
        }, 180);
      });

      /* 移动端：上滑隐藏搜索框与标签栏，回到顶部或下滑时展开 */
      let headerScrollRaf = 0;
      resetListScrollTracking(listEl);
      const updateListScrollChrome = () => {
        headerScrollRaf = 0;
        if (!isListLoadView()) return;
        const top = listEl.scrollTop;
        const delta = top - lastListScrollTop;
        if (top <= 28) {
          listScrollDir = 0;
          listScrollAccum = 0;
          setListHeaderCollapsed(false);
        } else if (delta > 0) {
          if (listScrollDir !== 1) { listScrollDir = 1; listScrollAccum = 0; }
          listScrollAccum += delta;
          if (listScrollAccum >= 12 && top > 80) {
            if (canCollapseListHeader()) setListHeaderCollapsed(true);
            listScrollAccum = 0;
          }
        } else if (delta < 0) {
          if (listScrollDir !== -1) { listScrollDir = -1; listScrollAccum = 0; }
          listScrollAccum += -delta;
          if (listScrollAccum >= 10) {
            setListHeaderCollapsed(false);
            listScrollAccum = 0;
          }
        }
        lastListScrollTop = top;
        updateScrollTopBtn();
      };
      listEl.addEventListener('scroll', () => {
        if (!headerScrollRaf) headerScrollRaf = requestAnimationFrame(updateListScrollChrome);
      }, { passive: true });

      /* 触屏滑动手势：右滑加星标，左滑归档 */
      let swipe = null;
      const clearSwipeVisual = (s) => {
        if (!s) return;
        s.row.style.transform = '';
        s.row.classList.remove('swiping', 'swipe-star', 'swipe-archive');
      };
      listEl.addEventListener('touchstart', (e) => {
        swipe = null;
        if (e.touches.length !== 1) return;
        if (e.target.closest('button, a, input, select, textarea, label')) return;
        const row = e.target.closest('.msg-row');
        if (!row || !listEl.contains(row)) return;
        const t = e.touches[0];
        swipe = { row, id: Number(row.dataset.id), x: t.clientX, y: t.clientY, dx: 0, axis: '', active: false };
      }, { passive: true });
      listEl.addEventListener('touchmove', (e) => {
        if (!swipe) return;
        const t = e.touches[0];
        const dx = t.clientX - swipe.x;
        const dy = t.clientY - swipe.y;
        if (!swipe.axis) {
          if (Math.abs(dx) > 10 && Math.abs(dx) > Math.abs(dy) * 1.3) swipe.axis = 'x';
          else if (Math.abs(dy) > 8) { swipe = null; return; }
          else return;
        }
        if (swipe.axis !== 'x') return;
        if (e.cancelable) e.preventDefault();
        swipe.active = true;
        const max = 112;
        const dist = Math.sign(dx) * Math.min(max, Math.abs(dx) * (Math.abs(dx) < max ? 1 : 0.4));
        swipe.dx = dist;
        swipe.row.style.transform = 'translateX(' + dist + 'px)';
        swipe.row.classList.add('swiping');
        swipe.row.classList.toggle('swipe-star', dist > 0);
        swipe.row.classList.toggle('swipe-archive', dist < 0);
      }, { passive: false });
      const endSwipe = () => {
        if (!swipe) return;
        const s = swipe;
        swipe = null;
        clearSwipeVisual(s);
        if (!s.active || Math.abs(s.dx) < 64) return;
        swipeSuppressClickUntil = Date.now() + 400;
        if (s.dx < 0) {
          if (S.view === 'archive') return;
          doAction([s.id], 'archive');
        } else {
          toggleFlag(s.id, 'star');
        }
      };
      listEl.addEventListener('touchend', endSwipe, { passive: true });
      listEl.addEventListener('touchcancel', () => {
        if (!swipe) return;
        clearSwipeVisual(swipe);
        swipe = null;
      }, { passive: true });

      /* 顶部下拉并按住：刷新当前邮箱账户（未选账户时同步全部） */
      let pull = null;
      const isTouchInteractive = (target) => !!(target && target.closest && target.closest('button, a, input, select, textarea, label, [contenteditable="true"]'));
      const cancelPullHold = (p) => {
        if (!p) return;
        if (p.raf) { cancelAnimationFrame(p.raf); p.raf = 0; }
        if (p.timer) { clearTimeout(p.timer); p.timer = 0; }
      };
      const firePullRefresh = () => {
        if (!pull || pull.triggered) return;
        pull.triggered = true;
        pull.state = 'refreshing';
        cancelPullHold(pull);
        triggerPullRefresh();
      };
      const resetPullGesture = (p) => {
        if (p) cancelPullHold(p);
        const el = $id('pull-refresh');
        if (el) el.classList.remove('ptr-dragging');
        ptrApply(0, 0);
        ptrSetProgress(0);
        ptrSetState('idle');
      };
      listEl.addEventListener('touchstart', (e) => {
        pull = null;
        if (e.touches.length !== 1 || ptrBusy) return;
        if (window.innerWidth > 760 || document.body.classList.contains('reading') || S.sidebarOpen) return;
        if (listEl.scrollTop > 1) return;
        if (isTouchInteractive(e.target)) return;
        const t = e.touches[0];
        pull = { startX: t.clientX, startY: t.clientY, axis: '', state: 'pull', readyAt: 0, raf: 0, timer: 0, triggered: false, dist: 0 };
      }, { passive: true });
      listEl.addEventListener('touchmove', (e) => {
        if (!pull || pull.triggered) return;
        if (e.touches.length !== 1) return;
        const t = e.touches[0];
        const dx = t.clientX - pull.startX;
        const dy = t.clientY - pull.startY;
        if (!pull.axis) {
          if (Math.abs(dx) < 7 && Math.abs(dy) < 7) return;
          if (Math.abs(dx) > Math.abs(dy) * 1.15 && Math.abs(dx) > 8) { pull = null; return; }
          if (dy > 0) pull.axis = 'y';
          else { pull = null; return; }
        }
        if (listEl.scrollTop > 1) { resetPullGesture(pull); pull = null; return; }
        if (dy <= 0) { resetPullGesture(pull); pull = null; return; }
        if (e.cancelable) e.preventDefault();
        const raw = Math.max(0, dy - 6);
        const dist = Math.min(PULL_MAX, raw * 0.62);
        pull.dist = dist;
        const el = $id('pull-refresh');
        if (el) el.classList.add('ptr-dragging');
        ptrApply(dist, Math.min(1, dist / 26));
        if (pull.state === 'pull') ptrSetState('pull');
        if (dist >= PULL_READY) {
          if (pull.state !== 'ready') {
            pull.state = 'ready';
            pull.readyAt = performance.now();
            ptrSetState('ready');
            ptrSetProgress(0.5);
            if (navigator.vibrate) { try { navigator.vibrate(10); } catch (err) { /* ignore */ } }
            const tick = () => {
              if (!pull || pull.state !== 'ready') return;
              const elapsed = performance.now() - pull.readyAt;
              const p = Math.min(1, elapsed / PULL_HOLD_MS);
              ptrSetProgress(0.5 + p * 0.5);
              if (p >= 1) { firePullRefresh(); return; }
              pull.raf = requestAnimationFrame(tick);
            };
            pull.raf = requestAnimationFrame(tick);
            pull.timer = setTimeout(firePullRefresh, PULL_HOLD_MS);
          }
        } else {
          if (pull.state === 'ready') {
            cancelPullHold(pull);
            pull.state = 'pull';
            ptrSetState('pull');
          }
          ptrSetProgress(Math.min(1, dist / PULL_READY) * 0.5);
        }
      }, { passive: false });
      const endPullGesture = () => {
        if (!pull) return;
        const p = pull;
        pull = null;
        cancelPullHold(p);
        if (p.triggered || p.state === 'refreshing') return;
        if (p.state === 'ready' && performance.now() - p.readyAt >= 280) {
          p.triggered = true;
          triggerPullRefresh();
          return;
        }
        resetPullGesture(p);
      };
      listEl.addEventListener('touchend', endPullGesture, { passive: true });
      listEl.addEventListener('touchcancel', () => {
        if (!pull) return;
        const p = pull;
        pull = null;
        cancelPullHold(p);
        if (!p.triggered && p.state !== 'refreshing') resetPullGesture(p);
      }, { passive: true });
    }

    const reader = $id('reader-pane');
    if (reader) {
      reader.addEventListener('click', (e) => {
        const viewerBtn = e.target.closest('[data-att-viewer-action]');
        if (viewerBtn) {
          e.preventDefault();
          handleAttachmentViewerAction(viewerBtn.dataset.attViewerAction);
          return;
        }
        const zoomBtn = e.target.closest('[data-att-zoom]');
        if (zoomBtn) {
          e.preventDefault();
          setViewerZoom(zoomBtn.dataset.attZoom);
          return;
        }
        const prev = e.target.closest('[data-att-preview]');
        if (prev) {
          e.preventDefault();
          if (S.detail) openAttachmentPreview(Number(S.detail.id), Number(prev.dataset.attPreview));
          return;
        }
        if (e.target.closest('.reader-menu a.menu-item')) closeReaderMenu();
        const btn = e.target.closest('[data-reader-action]');
        if (btn) handleReaderAction(btn.dataset.readerAction, btn);
      });
    }

    const modalRoot = $id('modal-root');
    if (modalRoot && !modalRoot.dataset.previewBound) {
      modalRoot.dataset.previewBound = '1';
      modalRoot.addEventListener('click', (e) => {
        if (S.modalType !== 'preview') return;
        if ((e.target.classList && e.target.classList.contains('modal-backdrop')) || e.target.closest('[data-preview-close]')) closeAttachmentPreview();
      });
    }

    window.addEventListener('popstate', () => {
      if (S.attachViewer && S.attachViewer.key) {
        closeAttachmentPreview({ fromHistory: true });
        return;
      }
      if (document.body.classList.contains('reading')) {
        S.readerPushed = false;
        closeReader({ fromHistory: true });
      }
    });

    if (!bulkMenuOutsideBound) {
      bulkMenuOutsideBound = true;
      document.addEventListener('click', (e) => {
        if (!e.target.closest || !e.target.closest('#bulk-bar')) hideBulkMenu();
        if (!e.target.closest || (!e.target.closest('.tb-more-wrap') && !e.target.closest('.reader-menu'))) closeReaderMenu();
      });
    }
    const boundViews = new Set();
    if (XM.views) {
      XM.views.list().forEach((d) => {
        if (!d || boundViews.has(d.key)) return;
        boundViews.add(d.key);
        if (d.hooks && typeof d.hooks.bind === 'function') d.hooks.bind();
      });
    }
    if (!boundViews.has('files') && XM.bindAttachmentCenter) XM.bindAttachmentCenter();
    if (!boundViews.has('dashboard') && XM.bindDashboard) XM.bindDashboard();
  }
  XM.bindApp = bindApp;

  function currentTargetIds() {
    if (S.selectedId == null) return [];
    const id = Number(S.selectedId);
    const loc = findRow(id);
    if (loc && !loc.child && isThreadItem(loc.item)) return summaryIds(loc.item);
    return [id];
  }

  function archiveCurrent() {
    if (S.selectedId == null || S.view === 'archive') return false;
    doAction([Number(S.selectedId)], 'archive');
    return true;
  }

  function deleteCurrent() {
    if (S.selectedId == null) return false;
    confirmDelete([Number(S.selectedId)]);
    return true;
  }

  function toggleSelectCurrent() {
    if (S.selectedId == null) return false;
    const ids = currentTargetIds();
    if (!ids.length) return false;
    const allSel = ids.every((x) => isSelected(x));
    setIdsSelected(ids, !allSel);
    syncSelectionDom();
    renderListHeader();
    if (XM.announce) XM.announce(allSel ? '已取消选择' : '已选择邮件');
    return true;
  }
  XM.archiveCurrent = archiveCurrent;
  XM.deleteCurrent = deleteCurrent;
  XM.toggleSelectCurrent = toggleSelectCurrent;

  function applyUrlState() {
    let p;
    try { p = new URLSearchParams(window.location.search || ''); } catch (e) { return; }
    const accounts = S.overview.accounts || [];
    if (p.has('view')) {
      const v = p.get('view') || '';
      const known = VIEWS[v] || (XM.views && XM.views.get(v));
      if (known && viewSidebarFeatureOk(v)) S.view = v;
    }
    if (S.view === 'folder') {
      const f = p.get('folder') || '';
      const a = Number(p.get('account'));
      if (f && Number.isFinite(a) && accounts.some((x) => Number(x.id) === a)) {
        S.folder = f;
        S.accountId = a;
      } else {
        S.view = 'inbox';
        S.folder = '';
      }
    } else {
      S.folder = '';
      const a = p.get('account');
      if ((isListLoadView() || viewCaps().accountFilterKeep) && a && /^\d+$/.test(a) && accounts.some((x) => Number(x.id) === Number(a))) S.accountId = Number(a);
    }
    if (INBOX_VIEWS.has(S.view)) {
      const c = p.get('category') || '';
      S.category = (c && CAT_MAP[c]) ? c : '';
    } else {
      S.category = '';
    }
    const q = p.get('q');
    const urlHooks = currentViewDef().hooks || {};
    if (isListLoadView()) {
      if (q) {
        S.q = q.slice(0, 200);
        const inp = $id('search-input');
        if (inp) inp.value = S.q;
      }
    } else if (typeof urlHooks.readUrl === 'function') {
      urlHooks.readUrl(p);
      if (viewCaps().listChrome === false) {
        S.q = '';
        const inp = $id('search-input');
        if (inp) inp.value = '';
      }
    }
    if (XM.views && typeof XM.views.resolve === 'function' && !XM.views.resolve(S.view)) {
      S.view = 'inbox';
    }
    const labelParam = featureOn('labels') ? p.get('label') : null;
    if (labelParam && /^\d+$/.test(labelParam)) {
      const lid = Number(labelParam);
      if ((S.labels || []).some((l) => Number(l.id) === lid)) {
        S.view = 'all';
        S.folder = '';
        S.category = '';
        S.accountId = null;
        S.q = '';
        const inp = $id('search-input');
        if (inp) inp.value = '';
        S.labelId = lid;
        S.filters = [{ field: 'label', op: 'eq', value: lid }];
        S.filterMatch = 'all';
        S.filterSort = 'date';
      }
    }
    const m = p.get('m');
    if (m && /^\d+$/.test(m)) {
      if (viewCaps().readerPane === 'hidden') {
        S.view = 'all';
        S.folder = '';
        S.category = '';
        S.accountId = null;
      }
      S.initialMessageId = Number(m);
    }
  }
  XM.applyUrlState = applyUrlState;

  function syncUrlState() {
    if (!S.auth || !S.auth.authenticated) return;
    try {
      const p = new URLSearchParams();
      if (S.view && S.view !== 'inbox') p.set('view', S.view);
      if (S.accountId != null) p.set('account', String(S.accountId));
      if (S.view === 'folder' && S.folder) p.set('folder', S.folder);
      if (S.category) p.set('category', S.category);
      if (!isListLoadView()) {
        const syncHooks = currentViewDef().hooks || {};
        if (typeof syncHooks.writeUrl === 'function') syncHooks.writeUrl(p);
        else if (S.q) p.set('q', S.q);
      } else if (S.q) {
        p.set('q', S.q);
      }
      if (S.viewId && featureOn('views')) p.set('vid', String(S.viewId));
      else if (S.labelId && featureOn('labels')) p.set('label', String(S.labelId));
      if (S.selectedId != null && !mobileReading() && viewCaps().readerPane !== 'hidden') p.set('m', String(S.selectedId));
      const qs = p.toString();
      const next = window.location.pathname + (qs ? '?' + qs : '') + window.location.hash;
      const cur = window.location.pathname + window.location.search + window.location.hash;
      if (next !== cur) window.history.replaceState(window.history.state, '', next);
    } catch (e) { /* ignore */ }
  }
  XM.syncUrlState = syncUrlState;

  const _onAppReadyImpl = async function () {
    if (XM.syncLabelsFromOverview) XM.syncLabelsFromOverview(S.overview);
    applyUrlState();
    if (XM.restoreSavedViewFromUrl) XM.restoreSavedViewFromUrl();
    syncSidebarA11y();
    renderSidebar();
    renderListHeader();
    renderReader();
    if (XM.loadPreferences) XM.loadPreferences().catch(() => {});
    if (XM.loadCapabilities) XM.loadCapabilities().catch(() => {});
    await loadMessages();
    if (S.initialMessageId != null) {
      const mid = S.initialMessageId;
      S.initialMessageId = null;
      openMessageById(mid);
    }
  };

  const _onOverviewUpdatedImpl = async function (info) {
    if (info && info.ov && XM.syncLabelsFromOverview) XM.syncLabelsFromOverview(info.ov);
    let needReload = false;
    const oldLabelId = S.labelId != null ? Number(S.labelId) : null;
    if (S.accountId != null && !accountById(S.accountId)) {
      S.accountId = null;
      if (S.view === 'folder') { S.view = 'inbox'; S.folder = ''; }
      needReload = true;
    }
    if (oldLabelId != null && !(S.labels || []).some((l) => Number(l.id) === oldLabelId)) {
      S.labelId = null;
      S.filters = (S.filters || []).filter((f) => !(f.field === 'label' && Number(f.value) === oldLabelId));
      if (!S.filters.length) S.filterSort = 'date';
      if (S.view === 'all') S.view = 'inbox';
      needReload = true;
    }
    if (S.viewId != null && !(S.views || []).some((v) => Number(v.id) === Number(S.viewId))) {
      S.viewId = null;
      S.threadsOverride = null;
      if (S.view === 'all' && !S.labelId && !(S.filters && S.filters.length)) S.view = 'inbox';
      needReload = true;
    }
    if (needReload) resetSelection();
    renderSidebar();
    if (info && info.listChanged) {
      if (document.hidden) S.pendingListRefresh = true;
      else await refreshLoaded();
    } else if (needReload) {
      await refreshLoaded();
    }
    renderListHeader();
    if (S.settingsOpen && S.settingsTab === 'accounts' && XM.refreshSettingsAccounts) XM.refreshSettingsAccounts();
  };

  const _flushListRefreshImpl = async function () {
    if (!S.pendingListRefresh) return;
    S.pendingListRefresh = false;
    await refreshLoaded();
  };

  XM.events.on('capabilities:changed', () => {
    if (S.view !== 'inbox' && !viewSidebarFeatureOk(S.view) && !(S.view === 'folder' || S.view === 'all')) {
      enterViewByKey('inbox', {});
    }
    if (S.labelId && !featureOn('labels')) {
      S.labelId = null;
      S.filters = (S.filters || []).filter((f) => !(f.field === 'label'));
      if (S.view === 'all') S.view = 'inbox';
    }
    if (S.viewId && !featureOn('views')) {
      S.viewId = null;
      S.filters = [];
      if (S.view === 'all') S.view = 'inbox';
    }
    renderSidebar();
    renderListHeader();
    renderBulkBar();
    renderReader();
    syncUrlState();
  });
  XM.events.on('app:ready', _onAppReadyImpl);
  XM.events.on('overview:updated', _onOverviewUpdatedImpl);
  XM.events.on('list:flush', _flushListRefreshImpl);

  XM.openSidebar = openSidebar;
  XM.renderSidebar = renderSidebar;
  XM.renderList = renderList;
  XM.renderReader = renderReader;
  XM.resetReaderTranslation = resetReaderTranslation;
  XM.clearFilters = clearFilters;
  XM.clearSearch = clearSearch;
})();
