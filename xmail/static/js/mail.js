/* X-Mail · 侧栏、列表、阅读窗 */
(function () {
  'use strict';

  const XM = window.XM;
  const {
    S, I, esc, $id, api, toast, copyText, confirmDialog, CATS, CAT_MAP, VIEWS,
    fmtTime, fmtFull, fmtRelative, fmtSize, initialOf, avatarStyle, accountById,
    shortAccount, formatAddr, senderAddr, ensurePrefix, refreshOverviewOnly,
  } = XM;

  const THREADS_KEY = 'xmail.threads.v1';

  /* ---------- 插画 ---------- */
  function readerArt() {
    return '<svg viewBox="0 0 260 200" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<circle cx="130" cy="100" r="82" fill="#f2eee3"/>' +
      '<circle cx="130" cy="96" r="58" fill="#e6efe9"/>' +
      '<path d="M78 44c10-12 26-12 30 2 12-4 24 6 20 18-14 4-40 2-50-20Z" fill="#d98b5f" opacity=".75"/>' +
      '<path d="M178 152c-2-18 10-32 26-36 2 18-8 32-26 36Z" fill="#9ab8a8"/>' +
      '<rect x="60" y="76" width="140" height="96" rx="14" fill="#1f5d4d"/>' +
      '<path d="M60 88l70 45 70-45" stroke="#f4efe2" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>' +
      '<rect x="94" y="40" width="88" height="60" rx="10" transform="rotate(-6 138 70)" fill="#fffdf8" stroke="#e3dccb" stroke-width="1.5"/>' +
      '<path d="M108 56l52-5M110 67l44-4M112 78l30-3" stroke="#d9d2c1" stroke-width="3" stroke-linecap="round" transform="rotate(-6 138 70)"/>' +
      '<circle cx="173" cy="47" r="9" fill="#c8553d"/>' +
      '<path d="M170 47l2.2 2.2 4-4.4" stroke="#fff8f2" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>' +
      '</svg>';
  }

  function emptyArt(kind) {
    if (kind === 'onboard') {
      return '<svg viewBox="0 0 180 140" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
        '<circle cx="90" cy="70" r="56" fill="#f2eee3"/>' +
        '<rect x="42" y="50" width="96" height="64" rx="11" fill="#1f5d4d"/>' +
        '<path d="M42 58l48 30 48-30" stroke="#f4efe2" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>' +
        '<circle cx="128" cy="46" r="16" fill="#c8553d"/>' +
        '<path d="M128 39v14M121 46h14" stroke="#fff8f2" stroke-width="2.4" stroke-linecap="round"/>' +
        '<path d="M32 110c8-8 20-8 24 0" stroke="#d98b5f" stroke-width="3" stroke-linecap="round"/>' +
        '</svg>';
    }
    if (kind === 'done') {
      return '<svg viewBox="0 0 180 140" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
        '<circle cx="90" cy="70" r="56" fill="#e9f1ec"/>' +
        '<path d="M58 76l48 30 52-34v38a12 12 0 0 1-12 12H70a12 12 0 0 1-12-12z" fill="#cfe1d6"/>' +
        '<rect x="54" y="46" width="108" height="72" rx="12" fill="#fffdf8" stroke="#d9d2c1" stroke-width="1.5"/>' +
        '<path d="M54 54l54 34 54-34" stroke="#1f5d4d" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>' +
        '<circle cx="136" cy="46" r="14" fill="#1f5d4d"/>' +
        '<path d="M130 46l4.2 4.2 7.4-8" stroke="#fffdf8" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>' +
        '</svg>';
    }
    return '<svg viewBox="0 0 180 140" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<circle cx="90" cy="70" r="56" fill="#f2eee3"/>' +
      '<rect x="46" y="44" width="88" height="62" rx="10" fill="#fffdf8" stroke="#d9d2c1" stroke-width="1.5"/>' +
      '<path d="M60 60h48M60 72h58M60 84h34" stroke="#ddd5c5" stroke-width="3" stroke-linecap="round"/>' +
      '<circle cx="118" cy="92" r="19" fill="#1f5d4d"/>' +
      '<path d="M111 92l5 5 9-10" stroke="#fffdf8" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>' +
      '</svg>';
  }

  /* ---------- 会话偏好 ---------- */
  function threadsEnabled() {
    try { return localStorage.getItem(THREADS_KEY) !== '0'; } catch (e) { return true; }
  }
  function setThreadsEnabled(on) {
    try { localStorage.setItem(THREADS_KEY, on ? '1' : '0'); } catch (e) { /* ignore */ }
  }
  function isThreadItem(item) {
    return !!(S.threaded && item && item.thread_key);
  }
  function summaryIds(item) {
    if (item && Array.isArray(item.thread_ids) && item.thread_ids.length) return item.thread_ids.map(Number);
    return item ? [Number(item.id)] : [];
  }
  function itemUnread(item) {
    if (isThreadItem(item)) return (Number(item.thread_unread) || 0) > 0;
    return !item.seen;
  }
  function itemFlagged(item) {
    if (isThreadItem(item)) return !!item.thread_flagged;
    return !!item.flagged;
  }

  /* ---------- 侧栏 ---------- */
  const mqMobile = window.matchMedia ? window.matchMedia('(max-width: 960px)') : null;

  function sidebarSig() {
    const ov = S.overview || {};
    return JSON.stringify([
      (ov.accounts || []).map((a) => [a.id, a.display_name, a.email, a.color, a.unread, a.syncing, a.last_error, a.last_sync_at, a.enabled]),
      ov.counts || {}, ov.categories || {}, (ov.sync && ov.sync.syncing) || [],
      S.view, S.category, S.accountId, ov.demo ? 1 : 0,
      (S.auth && S.auth.required) ? 1 : 0,
      XM.effectiveTheme(), XM.getThemePref(),
    ]);
  }

  function renderSidebar() {
    const root = $id('sidebar');
    if (!root) return;
    const sig = sidebarSig();
    if (sig === S.sidebarSig && root.children.length) return;
    S.sidebarSig = sig;
    const activeEl = document.activeElement;
    let focusSel = null;
    if (activeEl && root.contains(activeEl) && activeEl.dataset && activeEl.dataset.sideAction) {
      focusSel = '[data-side-action="' + activeEl.dataset.sideAction + '"]' +
        (activeEl.dataset.view ? '[data-view="' + activeEl.dataset.view + '"]' : '') +
        (activeEl.dataset.cat != null ? '[data-cat="' + activeEl.dataset.cat + '"]' : '') +
        (activeEl.dataset.id ? '[data-id="' + activeEl.dataset.id + '"]' : '');
    }
    const ov = S.overview;
    const accounts = ov.accounts || [];
    const counts = ov.counts || {};
    const cats = ov.categories || {};
    const sync = ov.sync || {};
    const syncingIds = sync.syncing || [];
    const totalUnread = accounts.reduce((n, a) => n + (a.unread || 0), 0);
    const totalAll = Object.values(cats).reduce((a, b) => a + (b || 0), 0);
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
    ['inbox', 'unread', 'starred', 'attachments'].forEach((key) => {
      const v = VIEWS[key];
      const n = counts[key] || 0;
      const active = S.view === key;
      html += '<button type="button" class="side-item' + (active ? ' active' : '') + '" data-side-action="view" data-view="' + key + '"' + (active ? ' aria-current="page"' : '') + '>' +
        I(v.icon) + '<span>' + v.label + '</span><span class="count' + (n ? '' : ' zero') + '">' + n + '</span></button>';
    });
    html += '</nav>';

    html += '<div class="side-section"><span>智能分类</span></div><div class="cat-list">';
    html += '<button type="button" class="cat-item' + (S.view === 'inbox' && !S.category ? ' active' : '') + '" data-side-action="category" data-cat="">' +
      '<span class="cat-dot" style="background:#e6b27a"></span><span>全部邮件</span><span class="count">' + totalAll + '</span></button>';
    CATS.forEach((c) => {
      const n = cats[c.key] || 0;
      const active = S.view === 'inbox' && S.category === c.key;
      html += '<button type="button" class="cat-item' + (active ? ' active' : '') + '" data-side-action="category" data-cat="' + c.key + '">' +
        '<span class="cat-dot" style="background:' + c.color + '"></span><span>' + c.label + '</span><span class="count">' + n + '</span></button>';
    });
    html += '</div>';

    html += '<div class="side-section"><span>邮箱账户</span><button type="button" data-side-action="add-account" aria-label="添加邮箱" title="添加邮箱">' + I('plus', 'ic-sm') + '</button></div>';
    html += '<div class="acct-list">';
    html += '<button type="button" class="acct-item' + (S.accountId == null ? ' active' : '') + '" data-side-action="all-accounts">' +
      '<span class="acct-avatar" style="background:#2a3a33;color:#e6b27a">' + I('inbox', 'ic-sm') + '</span>' +
      '<span class="acct-text"><span class="acct-name">所有邮箱</span><span class="acct-mail">' + accounts.length + ' 个账户</span></span>' +
      (totalUnread ? '<span class="acct-badge"><span class="acct-unread">' + totalUnread + '</span></span>' : '') +
      '</button>';
    accounts.forEach((a) => {
      const active = Number(S.accountId) === Number(a.id);
      let badge = '';
      if (syncingIds.includes(a.id) || a.syncing) {
        badge = '<span class="acct-badge"><span class="acct-sync">' + I('loader', 'ic-sm spin') + '</span></span>';
      } else if (a.last_error) {
        badge = '<span class="acct-badge"><span class="acct-warn" title="' + esc(a.last_error) + '">' + I('alert-circle', 'ic-sm') + '</span></span>';
      } else if (a.unread) {
        badge = '<span class="acct-badge"><span class="acct-unread">' + a.unread + '</span></span>';
      }
      html += '<button type="button" class="acct-item' + (active ? ' active' : '') + '" data-side-action="account" data-id="' + a.id + '" title="' + esc(a.email) + '">' +
        '<span class="acct-avatar" style="background:' + esc(a.color) + '">' + esc(initialOf(a.display_name, a.email)) + '</span>' +
        '<span class="acct-text"><span class="acct-name">' + esc(a.display_name || a.email) + '</span><span class="acct-mail">' + esc(a.email) + '</span></span>' +
        badge + '</button>';
    });
    html += '</div>';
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
    if (focusSel) {
      const el = root.querySelector(focusSel);
      if (el) { try { el.focus(); } catch (e) { /* ignore */ } }
    }
  }

  function syncSidebarA11y() {
    const sb = $id('sidebar');
    if (!sb) return;
    const mobile = mqMobile ? mqMobile.matches : false;
    const hidden = mobile && !S.sidebarOpen;
    if ('inert' in sb) sb.inert = hidden;
    if (hidden) sb.setAttribute('inert', ''); else sb.removeAttribute('inert');
    if (hidden) sb.setAttribute('aria-hidden', 'true'); else sb.removeAttribute('aria-hidden');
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
  }

  function handleSideAction(action, el) {
    if (action === 'close-sidebar') { closeSidebar(); return; }
    if (action === 'compose') { closeSidebar(); XM.openCompose('new'); return; }
    if (action === 'theme') {
      XM.applyTheme(XM.effectiveTheme() === 'dark' ? 'light' : 'dark');
      return;
    }
    if (action === 'help') { closeSidebar(); if (XM.openHelp) XM.openHelp(); return; }
    if (action === 'view') {
      closeSidebar();
      S.view = el.dataset.view || 'inbox';
      S.category = '';
      resetSelection();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'category') {
      closeSidebar();
      const cat = el.dataset.cat || '';
      S.view = 'inbox';
      S.category = cat;
      resetSelection();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'all-accounts') {
      closeSidebar();
      S.accountId = null;
      resetSelection();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'account') {
      closeSidebar();
      const id = Number(el.dataset.id);
      S.accountId = (Number(S.accountId) === id) ? null : id;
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

  /* ---------- 列表头部 ---------- */
  function updateSyncBtn() {
    const btn = $id('sync-btn');
    if (!btn) return;
    const syncing = S.manualSync || !!(S.overview.sync && S.overview.sync.syncing && S.overview.sync.syncing.length);
    btn.innerHTML = I('refresh', syncing ? 'spin' : '');
    btn.title = syncing ? '正在同步…' : '同步全部邮箱';
    btn.setAttribute('aria-label', syncing ? '正在同步' : '同步全部邮箱');
  }

  function renderListMeta() {
    const titleEl = $id('list-title');
    const subEl = $id('list-subtitle');
    const searchClear = $id('search-clear');
    if (!titleEl) return;
    const accounts = S.overview.accounts || [];
    const acc = accountById(S.accountId);
    const counts = S.overview.counts || {};
    const title = acc ? (acc.display_name || acc.email) : VIEWS[S.view].label;
    titleEl.textContent = title;
    titleEl.title = title;

    const bits = [];
    if (accounts.length === 0) {
      bits.push('连接你的第一个邮箱');
    } else {
      if (acc) bits.push(VIEWS[S.view].label);
      if (S.category && CAT_MAP[S.category]) bits.push(CAT_MAP[S.category].label);
      const grouped = S.threaded && S.messageTotal > S.total;
      if (S.q) {
        bits.push('搜索「' + S.q + '」');
        bits.push(grouped ? ('找到 ' + S.total + ' 个会话 · ' + S.messageTotal + ' 封') : ('找到 ' + S.total + ' 封'));
      } else {
        bits.push(grouped ? ('共 ' + S.total + ' 个会话 · ' + S.messageTotal + ' 封') : ('共 ' + S.total + ' 封'));
        if (S.view === 'unread') bits.push(grouped ? ('未读 ' + S.messageTotal + ' 封') : ('未读 ' + S.total));
        else if (acc) bits.push(acc.unread ? (acc.unread + ' 封未读') : '全部已读');
        else bits.push(counts.unread ? (counts.unread + ' 封未读') : '全部已读');
      }
    }
    subEl.textContent = bits.join(' · ');
    if (searchClear) searchClear.hidden = !S.q;
  }

  function renderCategoryTabs() {
    const tabsEl = $id('category-tabs');
    if (!tabsEl) return;
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) {
      tabsEl.innerHTML = '';
      tabsEl.hidden = true;
      return;
    }
    tabsEl.hidden = false;
    const total = Object.values(S.categoryCounts || {}).reduce((a, b) => a + (b || 0), 0);
    let html = '<button type="button" class="cat-tab' + (!S.category ? ' active' : '') + '" data-cat="">全部<span class="n">' + total + '</span></button>';
    CATS.forEach((c) => {
      const n = (S.categoryCounts && S.categoryCounts[c.key]) || 0;
      html += '<button type="button" class="cat-tab' + (S.category === c.key ? ' active' : '') + '" data-cat="' + c.key + '">' +
        '<span class="cat-dot" style="background:' + c.color + '"></span>' + c.label + '<span class="n">' + n + '</span></button>';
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
    filtersEl.innerHTML = chips.join('');
    filtersEl.hidden = chips.length === 0;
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
    const on = threadsEnabled();
    el.innerHTML =
      '<label class="tool-check-label"><input type="checkbox" id="select-all" class="tool-check"' + (all ? ' checked' : '') + ' aria-label="全选已加载的邮件"><span>全选</span></label>' +
      '<span class="tool-spacer"></span>' +
      '<button type="button" class="tool-btn' + (on ? ' on' : '') + '" data-tool="toggle-threads" aria-pressed="' + (on ? 'true' : 'false') + '" title="' + (on ? '当前按会话聚合，点击切换为单封显示' : '当前为单封显示，点击切换为会话聚合') + '">' + I('layers', 'ic-sm') + '<span>' + (on ? '会话聚合' : '单封显示') + '</span></button>';
    const cb = el.querySelector('#select-all');
    if (cb && some && !all) cb.indeterminate = true;
  }

  function renderBulkBar() {
    const bulkEl = $id('bulk-bar');
    if (!bulkEl) return;
    if (S.bulkBusy && S.bulkProgress) {
      const p = S.bulkProgress;
      bulkEl.hidden = false;
      bulkEl.innerHTML = '<span class="bulk-count"><span class="bulk-spin">' + I('loader', 'ic-sm spin') + '</span>正在处理… 已处理 ' + p.done + ' 封</span><span class="bulk-spacer"></span>';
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
    const loaded = loadedSelectableIds();
    const loadedAllSelected = loaded.length > 0 && loaded.every((id) => isSelected(id));
    const canSelectAll = !S.scopeAll && loadedAllSelected && S.messageTotal > loaded.length;
    let html = '<span class="bulk-count">' + (S.scopeAll ? ('已选全部 ' + nSel + ' 封') : ('已选 ' + nSel + ' 封')) + '</span>' +
      '<button type="button" class="bulk-btn" data-bulk="read">' + I('check', 'ic-sm') + '标为已读</button>' +
      '<button type="button" class="bulk-btn" data-bulk="unread">' + I('mail', 'ic-sm') + '标为未读</button>' +
      '<button type="button" class="bulk-btn" data-bulk="star">' + I('star', 'ic-sm') + '加星标</button>';
    if (canSelectAll) html += '<button type="button" class="bulk-btn bulk-scope" data-bulk="select-all-scope">选择全部 ' + S.messageTotal + ' 封</button>';
    html += '<span class="bulk-spacer"></span>' +
      '<button type="button" class="bulk-btn danger" data-bulk="delete">' + I('trash', 'ic-sm') + '删除</button>' +
      '<button type="button" class="bulk-btn bulk-close" data-bulk="clear" aria-label="取消选择" title="取消选择">' + I('x', 'ic-sm') + '</button>';
    bulkEl.innerHTML = html;
  }

  function renderListHeader() {
    if (!$id('list-title')) return;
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

  function setAllLoadedSelected(checked) {
    const ids = loadedSelectableIds();
    if (S.scopeAll) {
      if (checked) ids.forEach((id) => S.excludedIds.delete(id));
      else resetSelection();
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
  }

  function listParams(offset, limit) {
    const params = new URLSearchParams();
    params.set('view', S.view);
    params.set('limit', String(limit));
    params.set('offset', String(offset));
    if (S.category) params.set('category', S.category);
    if (S.accountId != null) params.set('account_id', String(S.accountId));
    if (S.q) params.set('q', S.q);
    if (threadsEnabled()) params.set('threads', '1');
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
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) {
      S.items = [];
      S.total = 0;
      S.messageTotal = 0;
      S.threaded = false;
      S.categoryCounts = {};
      S.listLoading = false;
      S.appending = false;
      resetSelection();
      renderListHeader();
      renderList();
      return;
    }
    if (opts.append) {
      if (S.appending || S.listLoading) return;
      const seq = S.listSeq;
      const appendSeq = ++S.appendSeq;
      S.appending = true;
      const params = listParams(S.items.length, S.limit);
      try {
        const res = await api('/api/messages?' + params.toString());
        if (seq !== S.listSeq) return;
        const existing = new Set(S.items.map((i) => Number(i.id)));
        const fresh = (res.items || []).filter((i) => !existing.has(Number(i.id)));
        S.items = S.items.concat(fresh);
        S.total = res.total;
        S.messageTotal = res.message_total != null ? res.message_total : res.total;
        S.threaded = !!res.threaded;
        S.categoryCounts = res.category_counts || {};
        S.appending = false;
        pruneSelection();
        renderListHeader();
        renderListKeepScroll();
        if (S.detail) updateReaderToolbar();
      } catch (e) {
        if (S.appendSeq === appendSeq) S.appending = false;
        if (seq !== S.listSeq) return;
        if (e.status === 401 || e.canceled) return;
        toast(e.message || '加载更多失败', 'error', 3500);
      }
      return;
    }

    const seq = ++S.listSeq;
    if (S.listAbort) { try { S.listAbort.abort(); } catch (e) { /* ignore */ } }
    const ctrl = new AbortController();
    S.listAbort = ctrl;
    S.appending = false;
    const keepCount = !!opts.keepCount;
    const target = keepCount ? Math.min(300, Math.max(S.limit, S.items.length)) : S.limit;
    if (!opts.silent && !keepCount) {
      S.listLoading = true;
      renderListSkeleton();
    }
    const listEl = $id('message-list');
    const anchor = (opts.preserveScroll || keepCount) && listEl ? captureAnchor(listEl) : null;
    try {
      let items = [];
      let res = null;
      let offset = 0;
      while (offset < target) {
        const chunk = Math.min(100, target - offset);
        const params = listParams(offset, chunk);
        res = await api('/api/messages?' + params.toString(), { signal: ctrl.signal });
        if (seq !== S.listSeq) return;
        const batch = res.items || [];
        items = items.concat(batch);
        offset += batch.length;
        if (batch.length < chunk || offset >= (res.total || 0)) break;
      }
      if (seq !== S.listSeq) return;
      S.items = items;
      S.total = res ? res.total : 0;
      S.messageTotal = res && res.message_total != null ? res.message_total : S.total;
      S.threaded = !!(res && res.threaded);
      S.categoryCounts = (res && res.category_counts) || {};
      S.listLoading = false;
      pruneSelection();
      const keys = new Set(S.items.map((i) => i.thread_key).filter(Boolean));
      Array.from(S.expandedThreads).forEach((k) => { if (!keys.has(k)) S.expandedThreads.delete(k); });
      Object.keys(S.threadChildren).forEach((k) => {
        if (!keys.has(k)) { delete S.threadChildren[k]; delete S.threadErrors[k]; }
      });
      if (S.selectedId && !findRow(S.selectedId) && !opts.keepDetail) {
        S.selectedId = null;
        S.detail = null;
        S.showImages = false;
        document.body.classList.remove('reading');
        renderReader();
      }
      renderListHeader();
      renderList();
      if (anchor) restoreAnchor(listEl, anchor);
      else if (listEl && !opts.preserveScroll) listEl.scrollTop = 0;
      if (S.detail) updateReaderToolbar();
    } catch (e) {
      if (seq !== S.listSeq) return;
      S.listLoading = false;
      if (e.canceled || e.status === 401) return;
      if (opts.silent || keepCount) return;
      renderListError(e.message || '加载失败');
    }
  }
  XM.loadMessages = loadMessages;

  async function loadMore() {
    if (S.appending || S.listLoading || S.items.length >= S.total) return;
    await loadMessages({ append: true });
  }
  XM.loadMore = loadMore;

  function refreshLoaded() {
    return loadMessages({ silent: true, preserveScroll: true, keepDetail: true, keepCount: true });
  }
  XM.refreshLoaded = refreshLoaded;

  function renderListError(msg) {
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
      '<div class="onboard-step"><span class="n">3</span><span>凭据加密保存在本机，远程图片默认拦截</span></div>' +
      '</div>' +
      '<div class="empty-actions"><button type="button" class="btn btn-primary btn-lg" data-list-action="open-wizard">' + I('plus') + '添加邮箱账户</button></div>' +
      '</div>';
  }

  function listEmptyHtml() {
    if (S.q) {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
        '<h3>没有找到相关邮件</h3><p>没有与「' + esc(S.q) + '」匹配的邮件，换个关键词或清除搜索条件试试。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-secondary" data-list-action="clear-search">清除搜索</button></div></div>';
    }
    if (S.view === 'unread') {
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('done') + '</div>' +
        '<h3>未读邮件清零了</h3><p>所有邮件都已读。给自己泡杯茶，或者写一封新的邮件。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-primary" data-list-action="compose">' + I('compose') + '写邮件</button></div></div>';
    }
    if (S.category) {
      const c = CAT_MAP[S.category];
      return '<div class="empty-state"><div class="empty-art">' + emptyArt('done') + '</div>' +
        '<h3>「' + (c ? c.label : '') + '」分类已清空</h3><p>当前范围内没有这一类的邮件。可以切换其他分类，或者同步一下邮箱。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-secondary" data-list-action="clear-filters">查看全部邮件</button><button type="button" class="btn btn-primary" data-list-action="sync">' + I('refresh') + '同步邮箱</button></div></div>';
    }
    const filtered = S.accountId != null;
    return '<div class="empty-state"><div class="empty-art">' + emptyArt('default') + '</div>' +
      '<h3>' + (filtered ? '这个邮箱还没有邮件' : '收件箱空空的') + '</h3>' +
      '<p>' + (filtered ? '试试同步这个账户，或切换到「所有邮箱」查看其他邮件。' : '同步完成后，新邮件会出现在这里。也可以先写一封邮件。') + '</p>' +
      '<div class="empty-actions">' +
      (filtered ? '<button type="button" class="btn btn-secondary" data-list-action="clear-filters">查看所有邮箱</button>' : '') +
      '<button type="button" class="btn btn-primary" data-list-action="sync">' + I('refresh') + '同步邮箱</button>' +
      '<button type="button" class="btn btn-secondary" data-list-action="compose">' + I('compose') + '写邮件</button>' +
      '</div></div>';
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

  function rowHtml(item, child) {
    const acc = accountById(item.account_id);
    const active = Number(item.id) === Number(S.selectedId);
    const unread = child ? !item.seen : itemUnread(item);
    const flagged = child ? !!item.flagged : itemFlagged(item);
    const thread = !child && isThreadItem(item) && (Number(item.thread_count) || 0) > 1;
    const sel = rowSelection(item, !!child);
    const cat = CAT_MAP[item.category] || { label: item.category || '邮件', color: '#7e8277' };
    const sender = item.sender_name || item.sender_email || '未知发件人';
    const av = avatarStyle(sender + item.sender_email);
    const expanded = thread && item.thread_key && S.expandedThreads.has(item.thread_key);
    const label = sender + '：' + (item.subject || '无主题') + (thread ? '（会话 ' + item.thread_count + ' 封）' : '');
    let html = '<article class="msg-row' + (child ? ' msg-child' : '') + (thread ? ' thread-summary' : '') + (active ? ' active' : '') + (unread ? ' unread' : '') + (sel.checked ? ' checked' : '') + (sel.indeterminate ? ' partial' : '') + '" data-id="' + item.id + '"' + (active ? ' aria-current="true"' : '') + ' tabindex="0" role="listitem" aria-label="' + esc(label) + '">';
    html += '<input type="checkbox" class="row-check" data-id="' + item.id + '"' + (sel.checked ? ' checked' : '') + (sel.indeterminate ? ' data-indeterminate="1" aria-checked="mixed"' : '') + ' aria-label="' + (thread ? '选择该会话' : '选择邮件') + '">';
    if (!child) html += '<span class="avatar" style="' + av + '" aria-hidden="true">' + esc(initialOf(item.sender_name, item.sender_email)) + '</span>';
    html += '<div class="msg-main">';
    html += '<div class="msg-top">' + (unread ? '<span class="unread-dot"></span>' : '') +
      '<span class="msg-sender">' + esc(sender) + '</span>' +
      (thread ? '<span class="thread-count" title="会话内 ' + item.thread_count + ' 封邮件">' + item.thread_count + '</span>' : '') +
      (acc ? '<span class="msg-acct" title="' + esc(acc.email) + '"><i style="background:' + esc(acc.color) + '"></i>' + esc(shortAccount(acc)) + '</span>' : '') +
      '<span class="msg-time">' + esc(fmtTime(item.date_ts)) + '</span>' +
      (thread ? '<button type="button" class="thread-toggle" data-thread-toggle="' + esc(item.thread_key) + '" aria-expanded="' + (expanded ? 'true' : 'false') + '" aria-label="' + (expanded ? '收起会话' : '展开会话') + '" title="' + (expanded ? '收起会话' : '展开会话') + '">' + I(expanded ? 'chevron-up' : 'chevron-down', 'ic-sm') + '</button>' : '') +
      '</div>';
    html += '<div class="msg-subject"><span class="subj-text">' + esc(item.subject || '（无主题）') + '</span>' +
      (item.code_value ? '<button type="button" class="code-pill" data-copy-code="' + esc(item.code_value) + '" title="点击复制验证码">' + esc(item.code_value) + '</button>' : '') +
      '</div>';
    html += '<div class="msg-snippet">' + esc(item.snippet || '（无正文预览）') + '</div>';
    html += '<div class="msg-foot"><span class="cat-badge cat-' + esc(item.category) + '"><span class="dot"></span>' + esc(cat.label) + '</span>' +
      '<span class="spacer"></span>' +
      (item.has_attachments ? '<span class="foot-ic" title="含附件">' + I('paperclip', 'ic-sm') + '</span>' : '') +
      '<button type="button" class="star-btn' + (flagged ? ' on' : '') + '" data-row-star="' + item.id + '" aria-label="' + (flagged ? '取消星标' : '加星标') + '" title="' + (flagged ? '取消星标' : '加星标') + '">' + I(flagged ? 'star-filled' : 'star', 'ic-sm') + '</button>' +
      '</div></div></article>';
    return html;
  }

  function threadChildrenHtml(item) {
    const key = item.thread_key;
    if (S.threadLoading[key] || S.threadChildren[key] === undefined) {
      return '<div class="thread-loading" role="status">' + I('loader', 'ic-sm spin') + '<span>正在加载会话…</span></div>';
    }
    if (S.threadChildren[key] === null) {
      return '<div class="thread-error">' + I('alert-circle', 'ic-sm') + '<span>' + esc(S.threadErrors[key] || '会话加载失败') + '</span><button type="button" class="btn-link" data-thread-retry="' + esc(key) + '">重试</button></div>';
    }
    const kids = (S.threadChildren[key] || []).filter((c) => Number(c.id) !== Number(item.id));
    if (!kids.length) return '';
    let html = '';
    kids.forEach((c) => { html += rowHtml(c, true); });
    return html;
  }

  function renderList() {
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
    let html = '';
    S.items.forEach((item) => {
      html += rowHtml(item, false);
      if (isThreadItem(item) && (Number(item.thread_count) || 0) > 1 && item.thread_key && S.expandedThreads.has(item.thread_key)) {
        html += threadChildrenHtml(item);
      }
    });
    const grouped = S.threaded && S.messageTotal > S.total;
    if (S.items.length < S.total) {
      const rest = S.total - S.items.length;
      html += '<div class="load-more"><button type="button" class="btn btn-secondary btn-sm" data-list-action="load-more">' +
        (grouped ? ('加载更多（还有 ' + rest + ' 个会话）') : ('加载更多（还有 ' + rest + ' 封）')) + '</button></div>';
    } else {
      html += '<div class="list-end">— ' + (grouped ? ('已显示全部 ' + S.total + ' 个会话') : ('已显示全部 ' + S.total + ' 封')) + ' —</div>';
    }
    listEl.innerHTML = html;
    listEl.querySelectorAll('.row-check[data-indeterminate="1"]').forEach((cb) => { cb.indeterminate = true; });
  }

  function handleListAction(action) {
    if (action === 'open-wizard') XM.openWizard();
    else if (action === 'compose') XM.openCompose('new');
    else if (action === 'clear-search') clearSearch();
    else if (action === 'clear-filters') clearFilters();
    else if (action === 'sync') manualSync();
    else if (action === 'load-more') loadMore();
    else if (action === 'retry-load') loadMessages();
  }

  function clearSearch() {
    clearSearchSilent();
    resetSelection();
    loadMessages();
  }
  XM.clearSearch = clearSearch;

  function clearFilters() {
    S.accountId = null;
    S.category = '';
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
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) { XM.openWizard(); return; }
    if (S.manualSync) { toast('正在同步中，请稍候…', 'info', 1800); return; }
    S.manualSync = true;
    updateSyncBtn();
    try {
      const res = await api('/api/sync', { method: 'POST', body: {} });
      const started = (res && res.started) || [];
      if (!started.length) {
        S.manualSync = false;
        updateSyncBtn();
        const hasReal = accounts.some((a) => !a.is_demo && a.enabled);
        toast(hasReal ? '邮箱正在同步或已暂停' : '演示账户不会连接网络；添加真实邮箱后即可同步', 'info', 3000);
        return;
      }
      toast('正在同步 ' + started.length + ' 个邮箱…', 'info', 2200);
      XM.schedulePoll(800);
    } catch (e) {
      S.manualSync = false;
      updateSyncBtn();
      if (e.status !== 401) toast(e.message || '同步失败', 'error', 4500);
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

  async function loadThreadChildren(key) {
    if (!key || S.threadLoading[key]) return;
    S.threadLoading[key] = true;
    delete S.threadErrors[key];
    try {
      const res = await api('/api/messages?thread=' + encodeURIComponent(key) + '&limit=100');
      S.threadChildren[key] = res.items || [];
    } catch (e) {
      S.threadChildren[key] = null;
      if (e.status !== 401 && !e.canceled) S.threadErrors[key] = e.message || '会话加载失败';
    } finally {
      delete S.threadLoading[key];
    }
    renderListKeepScroll();
    if (S.detail) updateReaderToolbar();
  }

  async function toggleThread(key, forceExpand) {
    if (!key) return;
    const wantOpen = forceExpand != null ? !!forceExpand : !S.expandedThreads.has(key);
    if (wantOpen) {
      S.expandedThreads.add(key);
      if (!S.threadChildren[key]) {
        renderListKeepScroll();
        if (S.detail) updateReaderToolbar();
        await loadThreadChildren(key);
        return;
      }
    } else {
      S.expandedThreads.delete(key);
    }
    renderListKeepScroll();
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
      S.selectedId = id;
      S.showImages = false;
      S.readerError = '';
      setActiveRow(id);
      loadDetail(id);
      return;
    }
    selectMessage(id);
    scrollRowIntoView(id);
  }
  XM.openMessageById = openMessageById;

  function applyThreadsPref(on) {
    setThreadsEnabled(!!on);
    resetSelection();
    S.expandedThreads.clear();
    S.threadChildren = {};
    S.threadErrors = {};
    S.threadLoading = {};
    loadMessages();
  }
  XM.applyThreadsPref = applyThreadsPref;
  XM.threadsEnabled = threadsEnabled;

  function toggleThreadsPref() {
    const next = !threadsEnabled();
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
    const eff = { unread: 0, starred: 0, changed: 0, acc: {} };
    const counts = S.overview.counts || (S.overview.counts = {});
    const touched = new Set();
    ids.forEach((raw) => {
      const id = Number(raw);
      const loc = findRow(id);
      if (!loc) return;
      const item = loc.item;
      const thread = loc.child ? threadOfChild(id) : (isThreadItem(item) ? item : null);
      let changed = false;
      if (action === 'read' || action === 'unread') {
        const next = action === 'read';
        if (!!item.seen !== next) {
          item.seen = next;
          changed = true;
          const d = next ? -1 : 1;
          eff.unread += d;
          eff.acc[item.account_id] = (eff.acc[item.account_id] || 0) + d;
          if (thread) {
            thread.thread_unread = Math.max(0, Math.min(Number(thread.thread_count) || 0, (Number(thread.thread_unread) || 0) + d));
          }
        }
      } else if (action === 'star' || action === 'unstar') {
        const next = action === 'star';
        if (!!item.flagged !== next) {
          item.flagged = next;
          changed = true;
          eff.starred += next ? 1 : -1;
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
    if (eff.unread) counts.unread = Math.max(0, (counts.unread || 0) + eff.unread);
    if (eff.starred) counts.starred = Math.max(0, (counts.starred || 0) + eff.starred);
    Object.keys(eff.acc).forEach((aid) => {
      const a = accountById(Number(aid));
      if (a) a.unread = Math.max(0, (a.unread || 0) + eff.acc[aid]);
    });
    if (S.detail && ids.some((x) => Number(x) === Number(S.detail.id))) {
      if (action === 'read') S.detail.seen = true;
      else if (action === 'unread') S.detail.seen = false;
      else if (action === 'star') S.detail.flagged = true;
      else if (action === 'unstar') S.detail.flagged = false;
    }
    touched.forEach((id) => {
      const loc = findRow(id);
      if (loc) patchRowDom(id, loc.child);
    });
    return eff;
  }

  function removeLocalRows(ids) {
    const set = new Set(ids.map(Number));
    const listEl = $id('message-list');
    const anchor = listEl ? captureAnchor(listEl) : null;
    const hadFocus = !!(listEl && document.activeElement && listEl.contains(document.activeElement));
    const removedCats = {};
    let removed = 0;
    const keep = [];
    S.items.forEach((it) => {
      if (set.has(Number(it.id))) {
        removed++;
        removedCats[it.category] = (removedCats[it.category] || 0) + 1;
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
      if (!S.threaded) S.messageTotal = Math.max(0, (S.messageTotal || 0) - removed);
      Object.keys(removedCats).forEach((cat) => {
        if (S.categoryCounts && S.categoryCounts[cat] != null) S.categoryCounts[cat] = Math.max(0, S.categoryCounts[cat] - removedCats[cat]);
      });
    }
    ids.forEach((raw) => {
      const id = Number(raw);
      S.selectedIds.delete(id);
      S.excludedIds.delete(id);
    });
    renderListHeader();
    renderList();
    if (anchor) restoreAnchor(listEl, anchor);
    if (hadFocus && listEl) {
      const row = listEl.querySelector('.msg-row') || listEl;
      try { row.focus(); } catch (e) { /* ignore */ }
    }
    if (S.detail) updateReaderToolbar();
  }

  /* ---------- 阅读窗 ---------- */
  function renderReaderEmpty() {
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

  function renderReader() {
    const pane = $id('reader-pane');
    if (!pane) return;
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
    const acc = d.account || accountById(d.account_id);
    const sender = d.sender_name || d.sender_email || '未知发件人';
    const av = avatarStyle(sender + d.sender_email);
    const cat = CAT_MAP[d.category] || { label: d.category_label || '邮件', color: '#7e8277' };
    const attachments = (d.attachments || []).filter((a) => !a.inline);
    const avPrev = stepAvailability();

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
      '<button type="button" class="tb-btn primary" data-reader-action="reply" title="回复 (R)">' + I('reply') + '<span>回复</span></button>' +
      '<button type="button" class="icon-btn" data-reader-action="reply-all" aria-label="回复全部" title="回复全部">' + I('reply-all') + '</button>' +
      '<button type="button" class="icon-btn" data-reader-action="forward" aria-label="转发" title="转发 (F)">' + I('forward') + '</button>' +
      '<span class="tb-sep"></span>' +
      '<button type="button" class="icon-btn' + (d.flagged ? ' active' : '') + '" data-reader-action="toggle-star" aria-label="星标" title="' + (d.flagged ? '取消星标' : '加星标') + '">' + I(d.flagged ? 'star-filled' : 'star') + '</button>' +
      '<button type="button" class="icon-btn" data-reader-action="toggle-read" aria-label="已读状态" title="' + (d.seen ? '标为未读' : '标为已读') + '">' + I(d.seen ? 'mail-open' : 'mail') + '</button>' +
      '<button type="button" class="icon-btn danger" data-reader-action="delete" aria-label="删除" title="删除">' + I('trash') + '</button>' +
      '</div></div>';

    html += '<div class="reader-head">';
    html += '<h2 class="reader-subject">' + esc(d.subject || '（无主题）') + '</h2>';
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

    if (d.code_value) {
      html += '<div class="code-callout"><div><div class="cc-label">验证码</div><div class="cc-value">' + esc(d.code_value) + '</div></div>' +
        '<button type="button" class="btn btn-sm" data-reader-action="copy-code">' + I('copy', 'ic-sm') + '复制验证码</button></div>';
    }

    if (d.has_remote_images && !S.showImages) {
      html += '<div class="img-banner">' + I('shield') + '<span>已拦截远程图片，避免发件人追踪你的阅读状态。</span>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-reader-action="show-images">显示图片</button></div>';
    }

    if (attachments.length) {
      html += '<div class="attachments">';
      attachments.forEach((a) => {
        html += '<a class="att-card" href="/api/messages/' + d.id + '/attachments/' + a.idx + '" download title="下载 ' + esc(a.filename) + '">' +
          '<span class="att-ic">' + I(attIcon(a), 'ic-sm') + '</span>' +
          '<span class="att-meta"><span class="att-name">' + esc(a.filename) + '</span><span class="att-size">' + esc(fmtSize(a.size)) + '</span></span>' +
          '<span class="att-dl">' + I('download', 'ic-sm') + '</span></a>';
      });
      html += '</div>';
    }
    html += '</div>';

    html += '<div class="reader-body"><iframe class="email-frame" sandbox="allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer" title="邮件正文"></iframe></div>';
    html += '</div>';
    pane.innerHTML = html;
    const frame = pane.querySelector('iframe.email-frame');
    if (frame) frame.srcdoc = (S.showImages && d.html_images) ? d.html_images : (d.html || '');
  }

  function updateReaderToolbar() {
    const d = S.detail;
    if (!d) return;
    const pane = $id('reader-pane');
    if (!pane) return;
    const starBtn = pane.querySelector('[data-reader-action="toggle-star"]');
    if (starBtn) {
      starBtn.classList.toggle('active', !!d.flagged);
      starBtn.title = d.flagged ? '取消星标' : '加星标';
      starBtn.innerHTML = I(d.flagged ? 'star-filled' : 'star');
    }
    const readBtn = pane.querySelector('[data-reader-action="toggle-read"]');
    if (readBtn) {
      readBtn.title = d.seen ? '标为未读' : '标为已读';
      readBtn.innerHTML = I(d.seen ? 'mail-open' : 'mail');
    }
    const av = stepAvailability();
    const prevBtn = pane.querySelector('[data-reader-action="prev-msg"]');
    if (prevBtn) prevBtn.disabled = !av.prev;
    const nextBtn = pane.querySelector('[data-reader-action="next-msg"]');
    if (nextBtn) nextBtn.disabled = !av.next;
  }

  function closeReader() {
    S.selectedId = null;
    S.detail = null;
    S.showImages = false;
    S.readerLoading = false;
    S.readerError = '';
    S.detailSeq++;
    document.body.classList.remove('reading');
    setActiveRow(null);
    renderReader();
  }
  XM.closeReader = closeReader;

  async function loadDetail(id) {
    const seq = ++S.detailSeq;
    S.readerLoading = true;
    S.readerError = '';
    S.detail = null;
    renderReader();
    try {
      const theme = XM.effectiveTheme();
      const detail = await api('/api/messages/' + id + '?images=0&theme=' + encodeURIComponent(theme));
      if (seq !== S.detailSeq || Number(S.selectedId) !== Number(id)) return;
      S.detail = detail;
      S.readerLoading = false;
      renderReader();
      markReadOnOpen(id);
    } catch (e) {
      if (seq !== S.detailSeq || Number(S.selectedId) !== Number(id)) return;
      S.readerLoading = false;
      if (e.status === 401 || e.canceled) return;
      S.readerError = e.message || '加载失败';
      renderReader();
    }
  }

  function selectMessage(id) {
    id = Number(id);
    if (Number(S.selectedId) === id && (S.readerLoading || (S.detail && Number(S.detail.id) === id))) {
      if (window.innerWidth <= 760) document.body.classList.add('reading');
      return;
    }
    S.selectedId = id;
    S.showImages = false;
    S.readerError = '';
    document.body.classList.add('reading');
    closeSidebar();
    setActiveRow(id);
    loadDetail(id);
  }
  XM.selectMessage = selectMessage;

  async function markReadOnOpen(id) {
    id = Number(id);
    const loc = findRow(id);
    if (!loc || loc.item.seen) return;
    const eff = applyOptimistic([id], 'read');
    if (!eff.changed) return;
    renderSidebar();
    renderListHeader();
    updateReaderToolbar();
    if (!S.threaded && S.view === 'unread') removeLocalRows([id]);
    try {
      await api('/api/messages/action', { method: 'POST', body: { ids: [id], action: 'read' } });
    } catch (e) {
      if (e.status !== 401) toast(e.message || '标记已读失败', 'error', 4000);
      await refreshAfterMutation();
      return;
    }
    if (S.threaded) await refreshLoaded();
    await refreshOverviewOnly();
  }

  async function refreshAfterMutation() {
    await refreshOverviewOnly();
    await refreshLoaded();
    if (S.detail) updateReaderToolbar();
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
      if (kind === 'star') {
        counts.starred = Math.max(0, (counts.starred || 0) + (action === 'star' ? 1 : -1));
      } else {
        const d = action === 'read' ? -1 : 1;
        counts.unread = Math.max(0, (counts.unread || 0) + d);
        const acc = accountById(S.detail.account_id);
        if (acc) acc.unread = Math.max(0, (acc.unread || 0) + d);
      }
    }
    if (eff.changed || dMatch) {
      renderSidebar();
      renderListHeader();
      updateReaderToolbar();
    }
    try {
      await api('/api/messages/action', { method: 'POST', body: { ids: [id], action } });
    } catch (e) {
      if (e.status !== 401) toast(e.message || '操作失败', 'error', 4500);
      await refreshAfterMutation();
      return;
    }
    if (S.threaded) {
      await refreshLoaded();
    } else {
      let remove = false;
      if (loc) {
        if (action === 'read' && S.view === 'unread') remove = true;
        else if (action === 'unstar' && S.view === 'starred') remove = true;
      }
      if (remove) removeLocalRows([id]);
      else renderListHeader();
    }
    await refreshOverviewOnly();
  }
  XM.toggleFlag = toggleFlag;

  async function doAction(ids, action, opts) {
    opts = opts || {};
    ids = (ids || []).map(Number).filter((n) => !Number.isNaN(n));
    if (!ids.length) return false;
    if (action !== 'delete') {
      applyOptimistic(ids, action);
      renderSidebar();
      renderListHeader();
      updateReaderToolbar();
    }
    try {
      await api('/api/messages/action', { method: 'POST', body: { ids, action } });
    } catch (e) {
      if (e.status !== 401) toast(e.message || '操作失败', 'error', 5000);
      await refreshAfterMutation();
      return false;
    }
    if (!opts.silent) {
      const n = ids.length;
      const msg = action === 'delete' ? ('已删除 ' + n + ' 封邮件') :
        action === 'read' ? ('已标为已读 ' + n + ' 封') :
        action === 'unread' ? ('已标为未读 ' + n + ' 封') :
        action === 'star' ? ('已加星标 ' + n + ' 封') :
        action === 'unstar' ? ('已取消星标 ' + n + ' 封') : '操作完成';
      toast(msg, 'success', 2200);
    }
    if (action === 'delete') {
      if (ids.includes(Number(S.selectedId))) closeReader();
      ids.forEach((id) => { S.selectedIds.delete(id); S.excludedIds.delete(id); });
    }
    if (S.threaded) {
      await refreshLoaded();
    } else {
      let remove = false;
      if (action === 'delete') remove = true;
      else if (action === 'read' && S.view === 'unread') remove = true;
      else if (action === 'unstar' && S.view === 'starred') remove = true;
      if (remove) removeLocalRows(ids);
      else renderListHeader();
    }
    await refreshOverviewOnly();
    return true;
  }
  XM.doAction = doAction;

  async function runScopeAction(action) {
    const initial = selectedCount();
    S.bulkBusy = true;
    S.bulkProgress = { done: 0, total: initial, action };
    renderListHeader();
    const scope = {
      view: S.view,
      category: S.category || '',
      account_id: S.accountId != null ? S.accountId : null,
      q: S.q || '',
      exclude_ids: Array.from(S.excludedIds),
    };
    let updated = 0;
    let complete = false;
    try {
      for (let round = 0; round < 100; round++) {
        const res = await api('/api/messages/action', { method: 'POST', body: { action, scope }, timeout: 120000 });
        const n = Number(res.updated) || 0;
        updated += n;
        if (S.bulkProgress) S.bulkProgress.done = updated;
        renderListHeader();
        const remaining = Number(res.remaining) || 0;
        if (remaining <= 0) { complete = true; break; }
        if (n <= 0) break;
      }
    } catch (e) {
      if (e.status !== 401) toast(e.message || '批量操作中断', 'error', 5000);
    }
    S.bulkBusy = false;
    S.bulkProgress = null;
    clearSelection();
    if (updated) {
      const msg = action === 'delete' ? ('已删除 ' + updated + ' 封邮件') :
        action === 'read' ? ('已标为已读 ' + updated + ' 封') :
        action === 'unread' ? ('已标为未读 ' + updated + ' 封') :
        action === 'star' ? ('已加星标 ' + updated + ' 封') : '操作完成';
      toast(msg + (complete ? '' : '（未全部完成）'), complete ? 'success' : 'info', 2800);
    } else if (!complete) {
      toast('没有可处理的邮件', 'info', 2200);
    }
    await refreshAfterMutation();
  }

  async function runBulk(action) {
    if (S.bulkBusy) return;
    const count = selectedCount();
    if (!count) return;
    if (S.scopeAll) {
      if (action === 'delete') {
        const ok = await confirmDialog({
          title: '删除全部 ' + count + ' 封邮件？',
          message: '将按当前筛选范围分批移至垃圾箱（每次最多 200 封），此操作不可撤销。',
          confirmText: '全部移至垃圾箱',
          danger: true,
        });
        if (!ok) return;
      }
      await runScopeAction(action);
      return;
    }
    const ids = Array.from(S.selectedIds);
    if (!ids.length) return;
    if (action === 'delete') {
      await confirmDelete(ids);
      renderListHeader();
      return;
    }
    const ok = await doAction(ids, action);
    if (ok) clearSelection();
  }

  async function confirmDelete(ids) {
    ids = (ids || []).map(Number).filter((n) => !Number.isNaN(n));
    const n = ids.length;
    if (!n) return false;
    const ok = await confirmDialog({
      title: n > 1 ? ('删除选中的 ' + n + ' 封邮件？') : '删除这封邮件？',
      message: '邮件会被移至邮箱的垃圾箱文件夹。演示账户的邮件只从本地移除。',
      confirmText: '移至垃圾箱',
      danger: true,
    });
    if (!ok) return false;
    return await doAction(ids, 'delete');
  }

  async function showImages() {
    const d = S.detail;
    if (!d || S.showImages || !d.has_remote_images) return;
    const id = Number(d.id);
    try {
      const detail = await api('/api/messages/' + id + '?images=1&theme=' + encodeURIComponent(XM.effectiveTheme()));
      if (!S.detail || Number(S.detail.id) !== id) return;
      S.detail = detail;
      S.showImages = true;
      const frame = document.querySelector('#reader-pane iframe.email-frame');
      if (frame) frame.srcdoc = detail.html_images || detail.html || '';
      const banner = document.querySelector('#reader-pane .img-banner');
      if (banner) banner.remove();
      updateReaderToolbar();
    } catch (e) {
      if (e.status !== 401) toast(e.message || '加载图片失败', 'error', 3500);
    }
  }

  let themeRefetchSeq = 0;
  async function onThemeChanged() {
    renderSidebar();
    if (S.detail && Number(S.selectedId) === Number(S.detail.id)) {
      const id = Number(S.detail.id);
      const images = S.showImages ? 1 : 0;
      const seq = ++themeRefetchSeq;
      try {
        const detail = await api('/api/messages/' + id + '?images=' + images + '&theme=' + encodeURIComponent(XM.effectiveTheme()));
        if (seq !== themeRefetchSeq || !S.detail || Number(S.detail.id) !== id) return;
        S.detail = detail;
        const frame = document.querySelector('#reader-pane iframe.email-frame');
        if (frame) frame.srcdoc = (images && detail.html_images) ? detail.html_images : (detail.html || '');
      } catch (e) { /* ignore */ }
    }
    if (S.settingsOpen && XM.onSettingsThemeChanged) {
      try { XM.onSettingsThemeChanged(XM.effectiveTheme()); } catch (e) { /* ignore */ }
    }
  }
  XM.onThemeChanged = onThemeChanged;

  function handleReaderAction(action, el) {
    const d = S.detail;
    if (action === 'open-wizard') { XM.openWizard(); return; }
    if (action === 'close-reader') { closeReader(); return; }
    if (action === 'retry-open') { if (S.selectedId != null) loadDetail(S.selectedId); return; }
    if (action === 'prev-msg') { stepMessage(-1); return; }
    if (action === 'next-msg') { stepMessage(1); return; }
    if (!d) return;
    if (action === 'reply') { XM.openCompose('reply', d); return; }
    if (action === 'reply-all') { XM.openCompose('reply_all', d); return; }
    if (action === 'forward') { XM.openCompose('forward', d); return; }
    if (action === 'toggle-star') { toggleFlag(d.id, 'star'); return; }
    if (action === 'toggle-read') { toggleFlag(d.id, 'read'); return; }
    if (action === 'delete') { confirmDelete([d.id]); return; }
    if (action === 'copy-code') { copyText(d.code_value, '验证码已复制'); return; }
    if (action === 'show-images') { showImages(); return; }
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
    syncSidebarA11y();
    const composeMini = $id('compose-mini-btn');
    if (composeMini) {
      composeMini.innerHTML = I('compose');
      composeMini.addEventListener('click', () => XM.openCompose('new'));
    }
    const syncBtn = $id('sync-btn');
    if (syncBtn) syncBtn.addEventListener('click', manualSync);

    const searchIcon = $id('search-icon');
    if (searchIcon) searchIcon.innerHTML = I('search', 'ic-sm');
    const searchClear = $id('search-clear');
    if (searchClear) {
      searchClear.innerHTML = I('x', 'ic-sm');
      searchClear.addEventListener('click', () => { clearSearch(); const inp = $id('search-input'); if (inp) inp.focus(); });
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

    const listHead = document.querySelector('.list-head');
    if (listHead) {
      listHead.addEventListener('click', async (e) => {
        const tab = e.target.closest('.cat-tab');
        if (tab) {
          const cat = tab.dataset.cat || '';
          S.category = (S.category === cat) ? '' : cat;
          resetSelection();
          loadMessages();
          return;
        }
        if (e.target.closest('[data-clear-account]')) {
          S.accountId = null;
          resetSelection();
          loadMessages();
          return;
        }
        if (e.target.closest('[data-clear-search]')) { clearSearch(); return; }
        const tool = e.target.closest('[data-tool]');
        if (tool && tool.dataset.tool === 'toggle-threads') { toggleThreadsPref(); return; }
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
          await runBulk(action);
        }
      });
      listHead.addEventListener('change', (e) => {
        if (e.target && e.target.id === 'select-all') setAllLoadedSelected(e.target.checked);
      });
    }

    const listEl = $id('message-list');
    if (listEl) {
      listEl.addEventListener('click', (e) => {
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
        const act = e.target.closest('[data-list-action]');
        if (act) {
          handleListAction(act.dataset.listAction);
          return;
        }
        const row = e.target.closest('.msg-row');
        if (row) selectMessage(Number(row.dataset.id));
      });
      listEl.addEventListener('change', (e) => {
        const cb = e.target.closest('.row-check');
        if (!cb) return;
        const row = cb.closest('.msg-row');
        if (!row) return;
        const id = Number(cb.dataset.id);
        let ids = [id];
        if (row.classList.contains('thread-summary')) {
          const it = S.items.find((x) => Number(x.id) === id);
          if (it && isThreadItem(it) && (Number(it.thread_count) || 0) > 1) ids = summaryIds(it);
        }
        setIdsSelected(ids, cb.checked);
        syncSelectionDom();
        renderListHeader();
      });
      listEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          const row = e.target.closest('.msg-row');
          if (row && e.target === row) {
            e.preventDefault();
            selectMessage(Number(row.dataset.id));
          }
        }
      });
      let scrollTick = false;
      listEl.addEventListener('scroll', () => {
        if (scrollTick) return;
        scrollTick = true;
        requestAnimationFrame(() => {
          scrollTick = false;
          if (S.listLoading || S.appending || S.items.length >= S.total) return;
          if (listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - 180) loadMore();
        });
      });
    }

    const reader = $id('reader-pane');
    if (reader) {
      reader.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-reader-action]');
        if (btn) handleReaderAction(btn.dataset.readerAction, btn);
      });
    }
  }
  XM.bindApp = bindApp;

  XM.onAppReady = async function () {
    syncSidebarA11y();
    renderSidebar();
    renderListHeader();
    renderReader();
    await loadMessages();
  };

  XM.onOverviewUpdated = async function (info) {
    renderSidebar();
    if (info && info.listChanged) {
      await refreshLoaded();
    } else {
      renderListHeader();
    }
    if (S.settingsOpen && S.settingsTab === 'accounts' && XM.refreshSettingsAccounts) XM.refreshSettingsAccounts();
  };

  XM.openSidebar = openSidebar;
  XM.renderSidebar = renderSidebar;
  XM.renderList = renderList;
  XM.renderReader = renderReader;
  XM.clearFilters = clearFilters;
  XM.clearSearch = clearSearch;
})();
