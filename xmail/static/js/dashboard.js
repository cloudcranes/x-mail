/* X-Mail · 看板：KPI、近 30 天、分类分布、附件类型、账户分布、Top 发件人、近 12 个月 */
(function () {
  'use strict';

  const XM = (window.XM = window.XM || {});
  const S = XM.S;
  const I = window.xmIcon;
  const $id = XM.$id;
  const esc = XM.esc;
  const fmtSize = XM.fmtSize;

  const KIND_ICON = {
    image: 'image',
    document: 'file-text',
    archive: 'archive',
    media: 'play',
    other: 'file',
  };

  function dash() { return S.dashboard; }

  function fmtNum(n) {
    const v = Math.round(Number(n) || 0);
    return String(v).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  function shortDate(iso) {
    const s = String(iso || '');
    return s.length >= 10 ? s.slice(5) : s;
  }

  function monthLabel(ym) {
    const s = String(ym || '');
    const m = Number(s.slice(5, 7));
    return m ? (m + '月') : s;
  }

  function barWidth(v, max) {
    const n = Number(v) || 0;
    const m = Number(max) || 0;
    if (n <= 0 || m <= 0) return 0;
    return Math.max(3, Math.round((n / m) * 100));
  }

  /* ---------- 各区块 HTML ---------- */

  function kpisHtml(t) {
    const items = [
      { go: 'inbox', icon: 'inbox', label: '收件箱', value: fmtNum(t.inbox), sub: '不含推广分类' },
      { go: 'unread', icon: 'mail', label: '未读', value: fmtNum(t.unread), sub: '收件箱未读' },
      { go: 'starred', icon: 'star', label: '星标', value: fmtNum(t.starred), sub: '已加星标' },
      { go: 'files', icon: 'paperclip', label: '附件', value: fmtNum(t.attachments), sub: t.attachment_size ? fmtSize(t.attachment_size) : '暂无附件' },
      { go: 'accounts', icon: 'server', label: '账户', value: fmtNum(t.accounts), sub: '共 ' + fmtNum(t.messages) + ' 封邮件' },
      { go: '', icon: 'layers', label: '本地占用', value: fmtSize(t.size), sub: '邮件原文大小' },
    ];
    const cards = items.map((it) => {
      const inner = '<span class="dash-kpi-top"><span class="dash-kpi-ic">' + I(it.icon, 'ic-sm') + '</span>' +
        '<span class="dash-kpi-label">' + esc(it.label) + '</span></span>' +
        '<span class="dash-kpi-value">' + esc(it.value) + '</span>' +
        '<span class="dash-kpi-sub">' + esc(it.sub) + '</span>';
      if (it.go) return '<button type="button" class="dash-kpi" data-dash-go="' + esc(it.go) + '">' + inner + '</button>';
      return '<div class="dash-kpi dash-kpi-static">' + inner + '</div>';
    }).join('');
    return '<section class="dash-kpis" aria-label="概览指标">' + cards + '</section>';
  }

  function barsHtml(items, opts) {
    opts = opts || {};
    const counts = items.map((x) => Number(x.count) || 0);
    const max = Math.max(1, ...counts);
    return items.map((it, i) => {
      const c = counts[i];
      const h = c > 0 ? Math.max(3, Math.round((c / max) * 100)) : 0;
      const label = opts.label ? opts.label(it, i) : '';
      const title = opts.title ? opts.title(it) : '';
      return '<div class="dash-bar-col" title="' + esc(title) + '">' +
        '<div class="dash-bar-track"><span class="dash-bar' + (c ? '' : ' zero') + '" style="height:' + h + '%"></span></div>' +
        '<span class="dash-bar-label">' + esc(label) + '</span>' +
        '</div>';
    }).join('');
  }

  function dailySection(data) {
    const daily = Array.isArray(data.daily) ? data.daily : [];
    if (!daily.length) return '';
    const counts = daily.map((x) => Number(x.count) || 0);
    const total = counts.reduce((a, b) => a + b, 0);
    const avg = Math.round((total / daily.length) * 10) / 10;
    let peakIdx = 0;
    counts.forEach((c, i) => { if (c > counts[peakIdx]) peakIdx = i; });
    const peak = daily[peakIdx] || { date: '', count: 0 };
    const meta = '共 ' + fmtNum(total) + ' 封 · 日均 ' + avg + ' 封 · 峰值 ' + fmtNum(peak.count) + '（' + shortDate(peak.date) + '）';
    const cols = barsHtml(daily, {
      title: (it) => it.date + '：' + fmtNum(it.count) + ' 封',
      label: (it, i) => (i === 0 || i === daily.length - 1 || i % 5 === 0) ? shortDate(it.date) : '',
    });
    return '<section class="dash-card">' +
      '<div class="dash-card-head"><h2>近 30 天邮件量</h2><span class="dash-card-meta">' + esc(meta) + '</span></div>' +
      '<div class="dash-bars" role="img" aria-label="近 30 天邮件量，共 ' + fmtNum(total) + ' 封">' + cols + '</div>' +
      '</section>';
  }

  function monthlySection(data) {
    const monthly = Array.isArray(data.monthly) ? data.monthly : [];
    if (!monthly.length) return '';
    const total = monthly.reduce((n, m) => n + (Number(m.count) || 0), 0);
    const first = monthly[0] ? String(monthly[0].month || '') : '';
    const last = monthly[monthly.length - 1] ? String(monthly[monthly.length - 1].month || '') : '';
    const cols = barsHtml(monthly, {
      title: (it) => it.month + '：' + fmtNum(it.count) + ' 封',
      label: (it) => monthLabel(it.month),
    });
    return '<section class="dash-card">' +
      '<div class="dash-card-head"><h2>近 12 个月</h2><span class="dash-card-meta">' + esc(first + ' 至 ' + last) + ' · 共 ' + fmtNum(total) + ' 封</span></div>' +
      '<div class="dash-bars dash-bars-month" role="img" aria-label="近 12 个月邮件量，共 ' + fmtNum(total) + ' 封">' + cols + '</div>' +
      '</section>';
  }

  function catsSection(data) {
    const cats = Array.isArray(data.categories) ? data.categories : [];
    if (!cats.length) return '';
    const max = Math.max(1, ...cats.map((c) => Number(c.count) || 0));
    const rows = cats.map((c) => {
      const key = String(c.key || '');
      const count = Number(c.count) || 0;
      const w = barWidth(count, max);
      return '<button type="button" class="dash-row dash-cat-' + esc(key) + '" data-dash-cat="' + esc(key) + '"' + (count ? '' : ' disabled') + '>' +
        '<span class="cat-dot cat-' + esc(key) + '"></span>' +
        '<span class="dash-row-label">' + esc(c.label || key) + '</span>' +
        '<span class="dash-row-bar"><i style="width:' + w + '%"></i></span>' +
        '<span class="dash-row-num">' + fmtNum(count) + '</span>' +
        '</button>';
    }).join('');
    return '<section class="dash-card">' +
      '<div class="dash-card-head"><h2>分类分布</h2><span class="dash-card-meta">收件箱 · 不含稍后提醒</span></div>' +
      '<div class="dash-rows">' + rows + '</div>' +
      '</section>';
  }

  function kindsSection(data) {
    const kinds = Array.isArray(data.attachment_kinds) ? data.attachment_kinds : [];
    if (!kinds.length) return '';
    const labels = {};
    (XM.ATTACHMENT_KINDS || []).forEach((k) => { labels[k.key] = k.label; });
    const max = Math.max(1, ...kinds.map((k) => Number(k.count) || 0));
    const totalCount = kinds.reduce((n, k) => n + (Number(k.count) || 0), 0);
    const totalSize = kinds.reduce((n, k) => n + (Number(k.size) || 0), 0);
    const rows = kinds.map((k) => {
      const key = String(k.kind || 'other');
      const count = Number(k.count) || 0;
      const w = barWidth(count, max);
      return '<button type="button" class="dash-row dash-kind" data-dash-kind="' + esc(key) + '"' + (count ? '' : ' disabled') + '>' +
        '<span class="dash-row-ic">' + I(KIND_ICON[key] || 'file', 'ic-sm') + '</span>' +
        '<span class="dash-row-label">' + esc(labels[key] || key) + '</span>' +
        '<span class="dash-row-bar"><i style="width:' + w + '%"></i></span>' +
        '<span class="dash-row-num">' + fmtNum(count) + '</span>' +
        '<span class="dash-row-sub">' + (count ? esc(fmtSize(k.size)) : '—') + '</span>' +
        '</button>';
    }).join('');
    return '<section class="dash-card">' +
      '<div class="dash-card-head"><h2>附件类型</h2><span class="dash-card-meta">共 ' + fmtNum(totalCount) + ' 个' + (totalSize ? ' · ' + fmtSize(totalSize) : '') + '</span></div>' +
      '<div class="dash-rows">' + rows + '</div>' +
      '</section>';
  }

  function accountsSection(data) {
    const accounts = Array.isArray(data.accounts) ? data.accounts : [];
    const rows = accounts.map((a) => {
      const name = a.display_name || a.email || ('账户 ' + a.id);
      const warn = a.last_error
        ? '<span class="dash-acct-warn" title="' + esc(a.last_error) + '">' + I('alert-circle', 'ic-sm') + '</span>'
        : '';
      const sync = a.syncing
        ? '<span class="dash-acct-sync" title="正在同步">' + I('refresh', 'ic-sm spin') + '</span>'
        : '';
      const off = (a.enabled === 0 || a.enabled === false)
        ? '<span class="dash-acct-off">已停用</span>'
        : '';
      return '<button type="button" class="dash-acct" data-dash-acct="' + Number(a.id) + '" title="查看 ' + esc(name) + ' 的收件箱">' +
        '<span class="dash-acct-id">' +
          '<span class="dash-acct-av" style="background:' + esc(a.color || '#5f6b62') + '">' + esc(XM.initialOf(a.display_name, a.email)) + '</span>' +
          '<span class="dash-acct-text"><strong>' + esc(name) + '</strong><small>' + esc(a.email || '') + '</small></span>' +
          off + warn + sync +
        '</span>' +
        '<span class="dash-acct-num dash-acct-inbox">' + fmtNum(a.inbox_total) + '</span>' +
        '<span class="dash-acct-num dash-acct-unread' + (Number(a.inbox_unread) ? ' hot' : '') + '">' + fmtNum(a.inbox_unread) + '</span>' +
        '<span class="dash-acct-num dash-acct-total">' + fmtNum(a.messages) + '</span>' +
        '<span class="dash-acct-num dash-acct-size">' + esc(fmtSize(a.size)) + '</span>' +
        '</button>';
    }).join('');
    return '<section class="dash-card">' +
      '<div class="dash-card-head"><h2>账户分布</h2><span class="dash-card-meta">' + fmtNum(accounts.length) + ' 个账户 · 点击查看收件箱</span></div>' +
      '<div class="dash-acct-head"><span>账户</span><span>收件箱</span><span>未读</span><span>邮件</span><span>占用</span></div>' +
      '<div class="dash-accts">' + (rows || '<div class="dash-empty-inline">还没有邮箱账户</div>') + '</div>' +
      '</section>';
  }

  function sendersSection(data) {
    const senders = Array.isArray(data.top_senders) ? data.top_senders : [];
    const max = Math.max(1, ...senders.map((s) => Number(s.count) || 0));
    const rows = senders.map((s, i) => {
      const count = Number(s.count) || 0;
      const email = String(s.email || '');
      const name = String(s.name || '');
      const w = barWidth(count, max);
      return '<button type="button" class="dash-sender" data-dash-sender="' + esc(email) + '" title="搜索来自 ' + esc(email) + ' 的邮件">' +
        '<span class="dash-sender-rank">' + (i + 1) + '</span>' +
        '<span class="dash-sender-id"><strong>' + esc(name || email) + '</strong>' + (name && email ? '<small>' + esc(email) + '</small>' : '') + '</span>' +
        '<span class="dash-row-bar"><i style="width:' + w + '%"></i></span>' +
        '<span class="dash-row-num">' + fmtNum(count) + '</span>' +
        '</button>';
    }).join('');
    return '<section class="dash-card">' +
      '<div class="dash-card-head"><h2>Top 发件人</h2><span class="dash-card-meta">收件箱 · 不含推广与稍后提醒</span></div>' +
      '<div class="dash-senders">' + (rows || '<div class="dash-empty-inline">暂无发件人数据</div>') + '</div>' +
      '</section>';
  }

  function dashboardHtml(data, err) {
    data = data || {};
    const t = data.totals || {};
    const empty = !(Number(t.messages) > 0);
    return '<div class="dash-view"><div class="dash-inner">' +
      (err ? errorHtml(err) : '') +
      (empty ? '<div class="dash-empty">' + I('chart', 'ic-sm') + '<span>还没有邮件数据，添加邮箱并同步后这里会显示统计。</span></div>' : '') +
      kpisHtml(t) +
      dailySection(data) +
      '<div class="dash-grid-2">' + catsSection(data) + kindsSection(data) + '</div>' +
      accountsSection(data) +
      '<div class="dash-grid-2">' + sendersSection(data) + monthlySection(data) + '</div>' +
      '</div></div>';
  }

  function errorHtml(message) {
    return '<div class="dash-error"><div class="dash-error-box">' + I('alert-circle', 'ic-sm') +
      '<span>' + esc(message || '加载看板失败') + '</span>' +
      '<button type="button" class="dash-retry" data-dash-retry>重试</button></div></div>';
  }

  function skeletonHtml() {
    const kpis = new Array(6).fill('<div class="skel dash-skel-kpi"></div>').join('');
    return '<div class="dash-view"><div class="dash-inner" aria-hidden="true">' +
      '<div class="dash-kpis">' + kpis + '</div>' +
      '<div class="skel dash-skel-card"></div>' +
      '<div class="skel dash-skel-card dash-skel-tall"></div>' +
      '</div></div>';
  }

  /* ---------- 渲染 ---------- */

  function renderDashboard() {
    const root = $id('dashboard-center');
    if (!root) return;
    const d = dash();
    const data = d.data;
    if (!data) {
      root.innerHTML = d.error
        ? '<div class="dash-view"><div class="dash-inner">' + errorHtml(d.error) + '</div></div>'
        : (d.loading ? skeletonHtml() : '');
      return;
    }
    root.innerHTML = dashboardHtml(data, d.error);
  }
  XM.renderDashboard = renderDashboard;

  function renderDashboardHeader() {
    if (XM.updateSyncBtn) XM.updateSyncBtn();
    const titleEl = $id('list-title');
    const subEl = $id('list-subtitle');
    if (!titleEl) return;
    titleEl.textContent = '看板';
    titleEl.title = '看板';
    if (!subEl) return;
    const d = dash();
    const data = d.data;
    if (d.error && !data) { subEl.textContent = '加载失败'; return; }
    if (!data) { subEl.textContent = d.loading ? '正在加载看板…' : ''; return; }
    const t = data.totals || {};
    const bits = [fmtNum(t.messages) + ' 封邮件', fmtNum(t.accounts) + ' 个账户'];
    if (Number(t.size) > 0) bits.push('占用 ' + fmtSize(t.size));
    if (data.generated_at && XM.fmtTime) bits.push('更新于 ' + XM.fmtTime(data.generated_at));
    subEl.textContent = bits.join(' · ');
  }
  XM.renderDashboardHeader = renderDashboardHeader;

  /* ---------- 加载 ---------- */

  async function loadDashboard(opts) {
    opts = opts || {};
    if (S.view !== 'dashboard') return false;
    const d = dash();
    if (d.abort) { try { d.abort.abort(); } catch (e) { /* ignore */ } }
    const ctrl = new AbortController();
    d.abort = ctrl;
    const seq = ++d.seq;
    const root = $id('dashboard-center');
    const prevScroll = root ? root.scrollTop : 0;
    if (!opts.silent) {
      d.loading = true;
      d.error = '';
      renderDashboard();
      renderDashboardHeader();
    }
    try {
      const tz = -new Date().getTimezoneOffset();
      const res = await XM.api('/api/dashboard?tz=' + encodeURIComponent(tz), { signal: ctrl.signal });
      if (seq !== d.seq) return false;
      d.data = res || null;
      d.loaded = true;
      d.loading = false;
      d.error = '';
      d.abort = null;
      if (S.view === 'dashboard') {
        renderDashboard();
        renderDashboardHeader();
        if (root && opts.silent) { try { root.scrollTop = prevScroll; } catch (e) { /* ignore */ } }
        if (XM.syncUrlState) XM.syncUrlState();
      }
      return true;
    } catch (e) {
      if (seq !== d.seq || (e && e.canceled)) return false;
      d.loading = false;
      d.loaded = true;
      d.abort = null;
      d.error = (e && e.message) || '加载看板失败';
      if (S.view === 'dashboard') {
        renderDashboard();
        renderDashboardHeader();
      }
      return false;
    }
  }
  XM.loadDashboard = loadDashboard;

  /* ---------- 交互（事件委托） ---------- */

  function handleDashboardClick(e) {
    const target = e && e.target;
    if (!target || !target.closest) return;
    if (target.closest('[data-dash-retry]')) { loadDashboard({}); return; }
    const go = target.closest('[data-dash-go]');
    if (go) {
      const key = go.dataset.dashGo || '';
      if (key === 'accounts') { if (XM.openSettings) XM.openSettings('accounts'); return; }
      if (key === 'files' && S.attachCenter) {
        S.attachCenter.q = '';
        S.attachCenter.kind = '';
        S.attachCenter.year = 0;
        S.attachCenter.month = 0;
      }
      if (XM.openView) XM.openView(key);
      return;
    }
    const cat = target.closest('[data-dash-cat]');
    if (cat) {
      if (XM.openView) XM.openView('inbox', { category: cat.dataset.dashCat || '' });
      return;
    }
    const kind = target.closest('[data-dash-kind]');
    if (kind) {
      const k = kind.dataset.dashKind || '';
      if (S.attachCenter) {
        S.attachCenter.q = '';
        S.attachCenter.year = 0;
        S.attachCenter.month = 0;
        S.attachCenter.kind = (XM.ATTACHMENT_KIND_KEYS && XM.ATTACHMENT_KIND_KEYS.has(k)) ? k : '';
      }
      if (XM.openView) XM.openView('files');
      return;
    }
    const acct = target.closest('[data-dash-acct]');
    if (acct) {
      const id = Number(acct.dataset.dashAcct);
      if (XM.openView) XM.openView('inbox', { accountId: Number.isFinite(id) ? id : null });
      return;
    }
    const sender = target.closest('[data-dash-sender]');
    if (sender) {
      const email = sender.dataset.dashSender || '';
      if (email && XM.openView) {
        XM.openView('inbox', {
          filters: [{ field: 'from', op: 'equals', value: email }],
          filterMatch: 'all',
        });
      }
    }
  }
  XM.handleDashboardClick = handleDashboardClick;

  function bindDashboard() {
    const root = $id('dashboard-center');
    if (!root || !root.addEventListener) return;
    if (root.dataset && root.dataset.dashBound === '1') return;
    if (root.dataset) root.dataset.dashBound = '1';
    root.addEventListener('click', handleDashboardClick);
  }
  XM.bindDashboard = bindDashboard;

  if (XM.views && typeof XM.views.register === 'function') {
    XM.views.register({
      key: 'dashboard',
      label: '看板',
      icon: 'chart',
      order: 5,
      sidebar: { group: 'main', order: 5, showCount: false, separatorAfter: true },
      layout: { modeClass: 'dashboard-mode', appClass: 'dashboard-mode', containerId: 'dashboard-center', ariaLabel: '看板' },
      caps: { listLoad: false, readerPane: 'hidden', listChrome: false, keyboardMail: false, accountFilterKeep: false },
      hooks: {
        load: (opts) => loadDashboard(opts),
        renderHeader: () => renderDashboardHeader(),
        render: () => renderDashboard(),
        bind: () => bindDashboard(),
        onAccountFilter: () => 'inbox',
      },
    });
  }
})();
