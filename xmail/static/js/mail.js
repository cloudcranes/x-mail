/* X-Mail · 侧栏、列表、阅读窗 */
(function () {
  'use strict';

  const XM = window.XM;
  const {
    S, I, esc, $id, api, toast, copyText, confirmDialog, CATS, CAT_MAP, VIEWS,
    fmtTime, fmtFull, fmtRelative, fmtSize, initialOf, avatarStyle, accountById,
    shortAccount, formatAddr, senderAddr, ensurePrefix, refreshOverviewOnly,
  } = XM;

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

  /* ---------- 侧栏 ---------- */
  function renderSidebar() {
    const root = $id('sidebar');
    if (!root) return;
    const ov = S.overview;
    const accounts = ov.accounts || [];
    const counts = ov.counts || {};
    const cats = ov.categories || {};
    const sync = ov.sync || {};
    const syncingIds = sync.syncing || [];
    const totalUnread = accounts.reduce((n, a) => n + (a.unread || 0), 0);
    const totalAll = Object.values(cats).reduce((a, b) => a + (b || 0), 0);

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
      html += '<button type="button" class="side-item' + (active ? ' active' : '') + '" data-side-action="view" data-view="' + key + '">' +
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
      (S.auth && S.auth.required ? '<button type="button" class="side-settings-btn" data-side-action="logout" aria-label="退出登录" title="退出登录">' + I('logout') + '</button>' : '') +
      '<button type="button" class="side-settings-btn" data-side-action="settings" aria-label="设置" title="设置">' + I('sliders') + '</button>' +
      '</div>';

    root.innerHTML = html;
  }

  function openSidebar() {
    S.sidebarOpen = true;
    const sb = $id('sidebar');
    const ov = $id('sidebar-overlay');
    if (sb) sb.classList.add('open');
    if (ov) ov.classList.add('show');
  }
  function closeSidebar() {
    S.sidebarOpen = false;
    const sb = $id('sidebar');
    const ov = $id('sidebar-overlay');
    if (sb) sb.classList.remove('open');
    if (ov) ov.classList.remove('show');
  }
  XM.closeSidebar = closeSidebar;

  function handleSideAction(action, el) {
    if (action === 'close-sidebar') { closeSidebar(); return; }
    if (action === 'compose') { closeSidebar(); XM.openCompose('new'); return; }
    if (action === 'view') {
      closeSidebar();
      S.view = el.dataset.view || 'inbox';
      S.category = '';
      S.selectedIds.clear();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'category') {
      closeSidebar();
      const cat = el.dataset.cat || '';
      S.view = 'inbox';
      S.category = cat;
      S.selectedIds.clear();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'all-accounts') {
      closeSidebar();
      S.accountId = null;
      S.selectedIds.clear();
      clearSearchSilent();
      loadMessages();
      return;
    }
    if (action === 'account') {
      closeSidebar();
      const id = Number(el.dataset.id);
      S.accountId = (Number(S.accountId) === id) ? null : id;
      S.selectedIds.clear();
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
        S.auth = Object.assign({}, S.auth || {}, { authenticated: false });
        S.sidebarOpen = false;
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

  function renderListHeader() {
    const titleEl = $id('list-title');
    const subEl = $id('list-subtitle');
    const tabsEl = $id('category-tabs');
    const filtersEl = $id('active-filters');
    const bulkEl = $id('bulk-bar');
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
      if (S.q) {
        bits.push('搜索「' + S.q + '」');
        bits.push('找到 ' + S.total + ' 封');
      } else {
        bits.push('共 ' + S.total + ' 封');
        if (S.view === 'unread') bits.push('未读 ' + S.total);
        else if (acc) bits.push(acc.unread ? (acc.unread + ' 封未读') : '全部已读');
        else bits.push(counts.unread ? (counts.unread + ' 封未读') : '全部已读');
      }
    }
    subEl.textContent = bits.join(' · ');
    if (searchClear) searchClear.hidden = !S.q;

    // 分类标签
    if (accounts.length === 0) {
      tabsEl.innerHTML = '';
      tabsEl.hidden = true;
    } else {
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

    // 筛选条件
    const chips = [];
    if (acc) chips.push('<span class="filter-chip">' + I('user', 'ic-sm') + esc(shortAccount(acc)) + '<button type="button" data-clear-account aria-label="清除账户筛选">' + I('x', 'ic-sm') + '</button></span>');
    if (S.q) chips.push('<span class="filter-chip">搜索：' + esc(S.q) + '<button type="button" data-clear-search aria-label="清除搜索">' + I('x', 'ic-sm') + '</button></span>');
    filtersEl.innerHTML = chips.join('');
    filtersEl.hidden = chips.length === 0;

    // 批量操作条
    const nSel = S.selectedIds.size;
    if (nSel > 0) {
      bulkEl.hidden = false;
      bulkEl.innerHTML = '<span class="bulk-count">已选 ' + nSel + ' 封</span>' +
        '<button type="button" class="bulk-btn" data-bulk="read">' + I('check', 'ic-sm') + '标为已读</button>' +
        '<button type="button" class="bulk-btn" data-bulk="unread">' + I('mail', 'ic-sm') + '标为未读</button>' +
        '<button type="button" class="bulk-btn" data-bulk="star">' + I('star', 'ic-sm') + '加星标</button>' +
        '<span class="bulk-spacer"></span>' +
        '<button type="button" class="bulk-btn danger" data-bulk="delete">' + I('trash', 'ic-sm') + '删除</button>' +
        '<button type="button" class="bulk-btn bulk-close" data-bulk="clear" aria-label="取消选择">' + I('x', 'ic-sm') + '</button>';
    } else {
      bulkEl.hidden = true;
      bulkEl.innerHTML = '';
    }
    updateSyncBtn();
  }
  XM.renderListHeader = renderListHeader;

  /* ---------- 加载与渲染列表 ---------- */
  function clearSearchSilent() {
    S.q = '';
    const inp = $id('search-input');
    if (inp) inp.value = '';
  }

  function renderListSkeleton() {
    const listEl = $id('message-list');
    if (!listEl) return;
    let html = '<div class="list-skeleton">';
    for (let i = 0; i < 6; i++) {
      html += '<div class="skel-row"><div class="skel skel-avatar"></div><div><div class="skel skel-line w40"></div><div class="skel skel-line w90"></div><div class="skel skel-line w70"></div></div></div>';
    }
    html += '</div>';
    listEl.innerHTML = html;
  }

  async function loadMessages(opts) {
    opts = opts || {};
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) {
      S.items = [];
      S.total = 0;
      S.categoryCounts = {};
      S.selectedIds.clear();
      renderListHeader();
      renderList();
      return;
    }
    const seq = ++S.listSeq;
    if (opts.append) {
      if (S.appending) return;
      S.appending = true;
    } else if (!opts.silent) {
      S.listLoading = true;
      renderListSkeleton();
    }
    const params = new URLSearchParams();
    params.set('view', S.view);
    params.set('limit', String(S.limit));
    params.set('offset', String(opts.append ? S.items.length : 0));
    if (S.category) params.set('category', S.category);
    if (S.accountId != null) params.set('account_id', String(S.accountId));
    if (S.q) params.set('q', S.q);
    try {
      const res = await api('/api/messages?' + params.toString());
      if (seq !== S.listSeq) return;
      S.items = opts.append ? S.items.concat(res.items) : res.items;
      S.total = res.total;
      S.categoryCounts = res.category_counts || {};
      S.listLoading = false;
      S.appending = false;
      // 清理已不存在的选中项
      const ids = new Set(S.items.map((i) => i.id));
      S.selectedIds.forEach((id) => { if (!ids.has(id)) S.selectedIds.delete(id); });
      if (S.selectedId && !ids.has(S.selectedId) && !opts.keepDetail) {
        S.selectedId = null;
        S.detail = null;
        S.showImages = false;
        document.body.classList.remove('reading');
        renderReader();
      }
      renderListHeader();
      const listEl = $id('message-list');
      const prev = listEl ? listEl.scrollTop : 0;
      renderList();
      if (listEl) listEl.scrollTop = opts.preserveScroll || opts.append ? prev : 0;
      if (S.detail) updateReaderToolbar();
    } catch (e) {
      if (seq !== S.listSeq) return;
      S.listLoading = false;
      S.appending = false;
      if (e.status === 401) return;
      renderListError(e.message || '加载失败');
    }
  }
  XM.loadMessages = loadMessages;

  async function loadMore() {
    if (S.appending || S.listLoading || S.items.length >= S.total) return;
    await loadMessages({ append: true, silent: true });
  }
  XM.loadMore = loadMore;

  function renderListKeepScroll() {
    const listEl = $id('message-list');
    const prev = listEl ? listEl.scrollTop : 0;
    renderList();
    if (listEl) listEl.scrollTop = prev;
  }

  function renderListError(msg) {
    const listEl = $id('message-list');
    if (!listEl) return;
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

  function rowHtml(item) {
    const acc = accountById(item.account_id);
    const active = item.id === S.selectedId;
    const checked = S.selectedIds.has(item.id);
    const unread = !item.seen;
    const cat = CAT_MAP[item.category] || { label: item.category || '邮件', color: '#7e8277' };
    const sender = item.sender_name || item.sender_email || '未知发件人';
    const av = avatarStyle(sender + item.sender_email);
    let html = '<article class="msg-row' + (active ? ' active' : '') + (unread ? ' unread' : '') + (checked ? ' checked' : '') + '" data-id="' + item.id + '" tabindex="0" role="button" aria-label="' + esc(sender + '：' + (item.subject || '无主题')) + '">';
    html += '<input type="checkbox" class="row-check" data-id="' + item.id + '"' + (checked ? ' checked' : '') + ' aria-label="选择邮件">';
    html += '<span class="avatar" style="' + av + '" aria-hidden="true">' + esc(initialOf(item.sender_name, item.sender_email)) + '</span>';
    html += '<div class="msg-main">';
    html += '<div class="msg-top">' + (unread ? '<span class="unread-dot"></span>' : '') +
      '<span class="msg-sender">' + esc(sender) + '</span>' +
      (acc ? '<span class="msg-acct" title="' + esc(acc.email) + '"><i style="background:' + esc(acc.color) + '"></i>' + esc(shortAccount(acc)) + '</span>' : '') +
      '<span class="msg-time">' + esc(fmtTime(item.date_ts)) + '</span></div>';
    html += '<div class="msg-subject"><span class="subj-text">' + esc(item.subject || '（无主题）') + '</span>' +
      (item.code_value ? '<button type="button" class="code-pill" data-copy-code="' + esc(item.code_value) + '" title="点击复制验证码">' + esc(item.code_value) + '</button>' : '') +
      '</div>';
    html += '<div class="msg-snippet">' + esc(item.snippet || '（无正文预览）') + '</div>';
    html += '<div class="msg-foot"><span class="cat-badge cat-' + esc(item.category) + '"><span class="dot"></span>' + esc(cat.label) + '</span>' +
      '<span class="spacer"></span>' +
      (item.has_attachments ? '<span class="foot-ic" title="含附件">' + I('paperclip', 'ic-sm') + '</span>' : '') +
      '<button type="button" class="star-btn' + (item.flagged ? ' on' : '') + '" data-row-star="' + item.id + '" aria-label="' + (item.flagged ? '取消星标' : '加星标') + '" title="' + (item.flagged ? '取消星标' : '加星标') + '">' + I(item.flagged ? 'star-filled' : 'star', 'ic-sm') + '</button>' +
      '</div></div></article>';
    return html;
  }

  function renderList() {
    const listEl = $id('message-list');
    if (!listEl) return;
    const accounts = S.overview.accounts || [];
    if (accounts.length === 0) {
      listEl.innerHTML = onboardingHtml();
      return;
    }
    if (S.items.length === 0) {
      listEl.innerHTML = listEmptyHtml();
      return;
    }
    let html = '';
    S.items.forEach((item) => { html += rowHtml(item); });
    if (S.items.length < S.total) {
      html += '<div class="load-more"><button type="button" class="btn btn-secondary btn-sm" data-list-action="load-more">加载更多（还有 ' + (S.total - S.items.length) + ' 封）</button></div>';
    } else {
      html += '<div class="list-end">— 已显示全部 ' + S.total + ' 封 —</div>';
    }
    listEl.innerHTML = html;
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
    S.selectedIds.clear();
    loadMessages();
  }
  XM.clearSearch = clearSearch;

  function clearFilters() {
    S.accountId = null;
    S.category = '';
    clearSearchSilent();
    S.selectedIds.clear();
    loadMessages();
  }

  function doSearch(q) {
    const next = String(q || '').trim();
    if (next === S.q) return;
    S.q = next;
    S.selectedIds.clear();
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

    let html = '<div class="reader-view">';
    html += '<div class="reader-toolbar">' +
      '<div class="tb-left">' +
      '<button type="button" class="icon-btn mobile-back" data-reader-action="close-reader" aria-label="返回列表" title="返回列表">' + I('arrow-left') + '</button>' +
      '<span class="cat-badge cat-' + esc(d.category) + '"><span class="dot"></span>' + esc(cat.label) + '</span>' +
      (acc ? '<span class="acct-chip" title="' + esc(acc.email) + '"><i style="background:' + esc(acc.color) + '"></i>' + esc(acc.display_name || acc.email) + '</span>' : '') +
      '</div>' +
      '<div class="tb-right">' +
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
  }

  function closeReader() {
    S.selectedId = null;
    S.detail = null;
    S.showImages = false;
    S.readerLoading = false;
    S.readerError = '';
    document.body.classList.remove('reading');
    renderListKeepScroll();
    renderReader();
  }
  XM.closeReader = closeReader;

  async function loadDetail(id) {
    S.readerLoading = true;
    S.readerError = '';
    S.detail = null;
    renderReader();
    try {
      const detail = await api('/api/messages/' + id);
      if (S.selectedId !== id) return;
      S.detail = detail;
      S.readerLoading = false;
      renderReader();
      markReadOnOpen(id);
    } catch (e) {
      if (S.selectedId !== id) return;
      S.readerLoading = false;
      if (e.status === 401) return;
      S.readerError = e.message || '加载失败';
      renderReader();
    }
  }

  function selectMessage(id) {
    id = Number(id);
    if (S.selectedId === id && (S.readerLoading || (S.detail && S.detail.id === id))) {
      if (window.innerWidth <= 760) document.body.classList.add('reading');
      return;
    }
    S.selectedId = id;
    S.showImages = false;
    S.readerError = '';
    document.body.classList.add('reading');
    closeSidebar();
    renderListKeepScroll();
    loadDetail(id);
  }
  XM.selectMessage = selectMessage;

  async function markReadOnOpen(id) {
    const item = S.items.find((i) => i.id === id);
    if (!item || item.seen) return;
    item.seen = true;
    if (S.detail && S.detail.id === id) S.detail.seen = true;
    const counts = S.overview.counts || {};
    counts.unread = Math.max(0, (counts.unread || 0) - 1);
    const acc = accountById(item.account_id);
    if (acc) acc.unread = Math.max(0, (acc.unread || 0) - 1);
    renderSidebar();
    renderListHeader();
    renderListKeepScroll();
    updateReaderToolbar();
    try {
      await api('/api/messages/action', { method: 'POST', body: { ids: [id], action: 'read' } });
    } catch (e) {
      if (e.status !== 401) toast(e.message || '标记已读失败', 'error', 4000);
      await refreshAfterMutation();
      return;
    }
    await refreshOverviewOnly();
    if (S.view === 'unread') await loadMessages({ silent: true, preserveScroll: true, keepDetail: true });
  }

  async function refreshAfterMutation() {
    await refreshOverviewOnly();
    await loadMessages({ silent: true, preserveScroll: true, keepDetail: true });
    if (S.detail) updateReaderToolbar();
  }
  XM.refreshAfterMutation = refreshAfterMutation;

  async function toggleFlag(id, kind) {
    const item = S.items.find((i) => i.id === id);
    const dMatch = S.detail && S.detail.id === id;
    if (!item && !dMatch) return;
    const cur = kind === 'star'
      ? (dMatch ? !!S.detail.flagged : !!item.flagged)
      : (dMatch ? !!S.detail.seen : !!item.seen);
    const action = kind === 'star' ? (cur ? 'unstar' : 'star') : (cur ? 'unread' : 'read');
    const next = !cur;
    if (item) item[kind === 'star' ? 'flagged' : 'seen'] = next;
    if (dMatch) S.detail[kind === 'star' ? 'flagged' : 'seen'] = next;
    const counts = S.overview.counts || {};
    if (kind === 'star') {
      counts.starred = Math.max(0, (counts.starred || 0) + (next ? 1 : -1));
    } else {
      counts.unread = Math.max(0, (counts.unread || 0) + (next ? -1 : 1));
      const acc = accountById(item ? item.account_id : S.detail.account_id);
      if (acc) acc.unread = Math.max(0, (acc.unread || 0) + (next ? -1 : 1));
    }
    renderSidebar();
    renderListHeader();
    renderListKeepScroll();
    updateReaderToolbar();
    try {
      await api('/api/messages/action', { method: 'POST', body: { ids: [id], action } });
    } catch (e) {
      if (e.status !== 401) toast(e.message || '操作失败', 'error', 4500);
      await refreshAfterMutation();
      return;
    }
    await refreshOverviewOnly();
    await loadMessages({ silent: true, preserveScroll: true, keepDetail: true });
  }
  XM.toggleFlag = toggleFlag;

  async function doAction(ids, action, opts) {
    opts = opts || {};
    if (!ids || !ids.length) return false;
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
        action === 'star' ? ('已加星标 ' + n + ' 封') : '操作完成';
      toast(msg, 'success', 2200);
    }
    if (action === 'delete') {
      if (ids.includes(S.selectedId)) closeReader();
      ids.forEach((id) => S.selectedIds.delete(Number(id)));
    }
    await refreshAfterMutation();
    return true;
  }
  XM.doAction = doAction;

  async function confirmDelete(ids) {
    const n = ids.length;
    const ok = await confirmDialog({
      title: n > 1 ? ('删除选中的 ' + n + ' 封邮件？') : '删除这封邮件？',
      message: '邮件会被移至邮箱的垃圾箱文件夹。演示账户的邮件只从本地移除。',
      confirmText: '移至垃圾箱',
      danger: true,
    });
    if (!ok) return;
    S.selectedIds = new Set(ids.map(Number));
    await doAction(ids, 'delete');
    S.selectedIds.clear();
    renderListHeader();
  }

  function handleReaderAction(action, el) {
    const d = S.detail;
    if (action === 'open-wizard') { XM.openWizard(); return; }
    if (action === 'close-reader') { closeReader(); return; }
    if (action === 'retry-open') { if (S.selectedId != null) loadDetail(S.selectedId); return; }
    if (!d) return;
    if (action === 'reply') { XM.openCompose('reply', d); return; }
    if (action === 'reply-all') { XM.openCompose('reply_all', d); return; }
    if (action === 'forward') { XM.openCompose('forward', d); return; }
    if (action === 'toggle-star') { toggleFlag(d.id, 'star'); return; }
    if (action === 'toggle-read') { toggleFlag(d.id, 'read'); return; }
    if (action === 'delete') { confirmDelete([d.id]); return; }
    if (action === 'copy-code') { copyText(d.code_value, '验证码已复制'); return; }
    if (action === 'show-images') { S.showImages = true; renderReader(); return; }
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
      menuBtn.addEventListener('click', openSidebar);
    }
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
        S.searchTimer = setTimeout(() => doSearch(val), 260);
      });
      searchInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          clearTimeout(S.searchTimer);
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
          S.selectedIds.clear();
          loadMessages();
          return;
        }
        if (e.target.closest('[data-clear-account]')) {
          S.accountId = null;
          S.selectedIds.clear();
          loadMessages();
          return;
        }
        if (e.target.closest('[data-clear-search]')) { clearSearch(); return; }
        const bulkBtn = e.target.closest('[data-bulk]');
        if (bulkBtn) {
          const action = bulkBtn.dataset.bulk;
          if (action === 'clear') {
            S.selectedIds.clear();
            renderListKeepScroll();
            renderListHeader();
            return;
          }
          const ids = Array.from(S.selectedIds);
          if (!ids.length) return;
          if (action === 'delete') { await confirmDelete(ids); return; }
          S.selectedIds.clear();
          await doAction(ids, action);
          renderListHeader();
        }
      });
    }

    const listEl = $id('message-list');
    if (listEl) {
      listEl.addEventListener('click', (e) => {
        if (e.target.closest('.row-check')) return;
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
        const id = Number(cb.dataset.id);
        if (cb.checked) S.selectedIds.add(id); else S.selectedIds.delete(id);
        const row = cb.closest('.msg-row');
        if (row) row.classList.toggle('checked', cb.checked);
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
    renderSidebar();
    renderListHeader();
    renderReader();
    await loadMessages();
  };

  XM.onOverviewUpdated = async function (info) {
    renderSidebar();
    if (info && info.listChanged) {
      await loadMessages({ silent: true, preserveScroll: true, keepDetail: true });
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
