/* X-Mail · 附件中心：目录树（年 → 月 → 账户）+ 右侧文件列表 */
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

  const LIMIT = 40;
  const MAX_ZIP_ITEMS = 200;
  const KIND_ICON = {
    image: 'image',
    document: 'file-text',
    archive: 'archive',
    media: 'play',
    other: 'file',
  };

  let searchTimer = null;

  function ac() { return S.attachCenter; }

  function keyOf(item) {
    return Number(item.message_id) + ':' + Number(item.idx);
  }

  function itemByKey(key) {
    return ac().items.find((it) => keyOf(it) === key) || null;
  }

  function selectedItems() {
    const sel = ac().selected;
    return ac().items.filter((it) => sel.has(keyOf(it)));
  }

  function hasFilters() {
    const a = ac();
    return !!(a.q || a.kind || a.year || a.month || S.accountId != null);
  }

  function kindLabel(kind) {
    const found = (XM.ATTACHMENT_KINDS || []).find((k) => k.key === kind);
    return found ? found.label : '其他';
  }

  function kindIcon(kind) {
    return KIND_ICON[kind] || 'file';
  }

  /* ---------- 目录节点（年 → 月 → 账户） ---------- */

  function nodeParts() {
    const a = ac();
    const year = Number(a.year) || 0;
    const month = year ? (Number(a.month) || 0) : 0;
    const raw = S.accountId;
    const accountId = raw == null ? null : Number(raw);
    return {
      year,
      month,
      accountId: accountId != null && Number.isFinite(accountId) ? accountId : null,
    };
  }

  function nodeKeyOf(parts) {
    const year = Number(parts.year) || 0;
    const month = year ? (Number(parts.month) || 0) : 0;
    const accountId = parts.accountId == null ? null : Number(parts.accountId);
    if (!year && accountId == null) return 'all';
    const bits = [];
    if (year) bits.push('y:' + year);
    if (month) bits.push('m:' + month);
    if (accountId != null) bits.push('a:' + accountId);
    return bits.join(':');
  }

  function parseNodeKey(key) {
    const k = String(key == null ? '' : key).trim();
    if (!k || k === 'all') return { year: 0, month: 0, accountId: null };
    const bits = k.split(':');
    if (!bits.length || bits.length % 2 !== 0) return null;
    let year = 0;
    let month = 0;
    let accountId = null;
    for (let i = 0; i < bits.length; i += 2) {
      const tag = bits[i];
      const val = Number(bits[i + 1]);
      if (!Number.isInteger(val)) return null;
      if (tag === 'y' && val >= 1970 && val <= 9999 && !year) year = val;
      else if (tag === 'm' && val >= 1 && val <= 12 && !month) month = val;
      else if (tag === 'a' && val >= 1 && accountId == null) accountId = val;
      else return null;
    }
    if (month && !year) return null;
    return { year, month, accountId };
  }

  function currentNodeKey() {
    return nodeKeyOf(nodeParts());
  }

  function isExpanded(key) {
    return ac().expanded.has(key);
  }

  function toggleExpand(key) {
    const a = ac();
    if (!key) return;
    if (a.expanded.has(key)) a.expanded.delete(key); else a.expanded.add(key);
    renderTree();
  }

  function nodeDateRange(parts) {
    if (!parts.year) return null;
    const from = new Date(parts.year, parts.month ? parts.month - 1 : 0, 1, 0, 0, 0, 0);
    const to = parts.month
      ? new Date(parts.year, parts.month, 1, 0, 0, 0, 0)
      : new Date(parts.year + 1, 0, 1, 0, 0, 0, 0);
    const fromTs = Math.floor(from.getTime() / 1000);
    const toTs = Math.floor(to.getTime() / 1000) - 1;
    if (!Number.isFinite(fromTs) || !Number.isFinite(toTs) || toTs < fromTs) return null;
    return [fromTs, toTs];
  }

  function attachmentParams(cursor, limit) {
    const a = ac();
    const p = new URLSearchParams();
    if (a.q) p.set('q', a.q);
    if (a.kind) p.set('kind', a.kind);
    if (S.accountId != null) p.set('account_id', String(S.accountId));
    const range = nodeDateRange(nodeParts());
    if (range) {
      p.set('date_from', String(range[0]));
      p.set('date_to', String(range[1]));
    }
    p.set('limit', String(limit || LIMIT));
    if (cursor) {
      p.set('cursor', cursor);
      if (a.asOfId) p.set('as_of_id', String(a.asOfId));
    }
    return p;
  }

  /* ---------- 左侧目录树 ---------- */

  function accountsSig() {
    return (S.overview.accounts || []).map((x) => [x.id, x.display_name, x.email].join(':')).join('|');
  }

  function treeRow(opts) {
    const level = Number(opts.level) || 0;
    const pad = 8 + level * 14;
    const twist = opts.twist
      ? '<button type="button" class="acx-twist" data-acx-expand="' + esc(opts.key) + '" tabindex="-1" aria-label="' + (opts.expanded ? '折叠' : '展开') + '">' +
          I(opts.expanded ? 'chevron-down' : 'chevron-right', 'ic-sm') + '</button>'
      : '<span class="acx-twist acx-twist-empty" aria-hidden="true"></span>';
    const dot = opts.color ? '<i class="acx-tdot" style="background:' + esc(opts.color) + '"></i>' : '';
    return '<div class="acx-tnode" style="padding-left:' + pad + 'px">' +
      twist +
      '<button type="button" class="acx-tbtn' + (opts.active ? ' active' : '') + '" data-acx-node="' + esc(opts.key) + '" role="treeitem" aria-level="' + (level + 1) + '" aria-selected="' + (opts.active ? 'true' : 'false') + '"' +
        (opts.twist ? ' aria-expanded="' + (opts.expanded ? 'true' : 'false') + '"' : '') + '>' +
        dot +
        '<span class="acx-tname">' + esc(opts.label) + '</span>' +
        '<span class="acx-tcount" title="' + esc(fmtSize(opts.size || 0)) + '">' + esc(String(opts.count || 0)) + '</span>' +
      '</button>' +
    '</div>';
  }

  function renderTree() {
    const root = $id('attachment-center');
    if (!root) return;
    const a = ac();
    const active = document.activeElement;
    let focusAttr = '';
    let focusKey = '';
    if (active && root.contains(active) && active.dataset) {
      if (active.dataset.acxExpand != null) { focusAttr = 'data-acx-expand'; focusKey = active.dataset.acxExpand; }
      else if (active.dataset.acxNode != null) { focusAttr = 'data-acx-node'; focusKey = active.dataset.acxNode; }
    }
    let html = '';
    if (!a.tree) {
      if (a.treeError) {
        html = '<div class="acx-error"><div class="acx-error-box">' + I('alert-circle', 'ic-sm') +
          '<span>' + esc(a.treeError) + '</span>' +
          '<button type="button" class="acx-link-btn" data-acx-tree-retry>重试</button></div></div>';
      } else {
        html = '<div class="acx-tree-skel" aria-hidden="true">';
        for (let i = 0; i < 8; i++) html += '<span class="acx-skel acx-skel-tree" style="width:' + (58 + (i % 3) * 14) + '%"></span>';
        html += '</div>';
      }
    } else {
      const t = a.tree;
      const cur = currentNodeKey();
      html += '<div class="acx-tree" role="tree" aria-label="附件目录">';
      html += treeRow({ key: 'all', label: '全部附件', count: t.total, size: t.total_size, level: 0, twist: false, active: cur === 'all' });
      (t.years || []).forEach((y) => {
        const yKey = 'y:' + y.year;
        const yOpen = isExpanded(yKey);
        html += treeRow({ key: yKey, label: y.year + '年', count: y.count, size: y.size, level: 1, twist: true, expanded: yOpen, active: cur === yKey });
        if (!yOpen) return;
        (y.months || []).forEach((m) => {
          const mKey = yKey + ':m:' + m.month;
          const mOpen = isExpanded(mKey);
          html += treeRow({ key: mKey, label: m.month + '月', count: m.count, size: m.size, level: 2, twist: true, expanded: mOpen, active: cur === mKey });
          if (!mOpen) return;
          (m.accounts || []).forEach((row) => {
            const aKey = mKey + ':a:' + row.account_id;
            const acc = XM.accountById ? XM.accountById(row.account_id) : null;
            const label = acc
              ? (XM.shortAccount ? XM.shortAccount(acc) : (acc.display_name || acc.email))
              : ('账户 ' + row.account_id);
            html += treeRow({
              key: aKey,
              label,
              count: row.count,
              size: row.size,
              level: 3,
              twist: false,
              active: cur === aKey,
              color: acc ? acc.color : '',
            });
          });
        });
      });
      html += '</div>';
    }
    root.innerHTML = html;
    root.dataset.treeAcctSig = accountsSig();
    if (focusKey) {
      let el = null;
      try { el = root.querySelector('[' + focusAttr + '="' + focusKey.replace(/"/g, '\\"') + '"]'); } catch (e) { el = null; }
      if (el && el.focus) { try { el.focus(); } catch (e) { /* ignore */ } }
    }
  }

  async function loadAttachmentTree() {
    const a = ac();
    const seq = ++a.treeSeq;
    a.treeLoading = true;
    if (!a.tree) renderTree();
    try {
      const tz = -new Date().getTimezoneOffset();
      const res = await XM.api('/api/attachments/tree?tz=' + encodeURIComponent(String(tz)));
      if (seq !== a.treeSeq) return false;
      a.tree = res && Array.isArray(res.years) ? res : { total: 0, total_size: 0, years: [] };
      a.treeError = '';
      a.treeLoading = false;
    } catch (e) {
      if (seq !== a.treeSeq) return false;
      a.treeLoading = false;
      if (e && e.canceled) return false;
      a.treeError = (e && e.message) || '加载附件目录失败';
    }
    renderTree();
    renderAttachmentCenterHeader();
    return true;
  }

  /* ---------- 右侧文件列表（reader pane） ---------- */

  function filesPane() {
    return $id('reader-pane');
  }

  function filesShell() {
    const pane = filesPane();
    return pane ? pane.querySelector('.acf-view') : null;
  }

  function filesScrollEl() {
    const pane = filesPane();
    return pane ? pane.querySelector('.acf-scroll') : null;
  }

  function onFilesScroll(e) {
    if (S.view !== 'files') return;
    const el = e.currentTarget;
    const a = ac();
    a.scrollTop = el.scrollTop;
    a.scrollNode = currentNodeKey();
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 160) {
      if (a.nextCursor && !a.loading && !a.appending) loadMoreAttachments();
    }
  }

  function ensureFilesShell() {
    const pane = filesPane();
    if (!pane) return null;
    let shell = pane.querySelector('.acf-view');
    if (shell) return shell;
    const chips = (XM.ATTACHMENT_KINDS || []).map((k) =>
      '<button type="button" class="acx-chip" data-acx-kind="' + esc(k.key) + '" aria-pressed="false">' + esc(k.label) + '</button>'
    ).join('');
    pane.innerHTML =
      '<div class="acf-view">' +
        '<div class="acf-head">' +
          '<button type="button" class="icon-btn mobile-back" data-reader-action="close-reader" aria-label="返回目录" title="返回目录">' + I('arrow-left') + '</button>' +
          '<nav class="acf-crumbs" aria-label="目录路径"></nav>' +
          '<span class="acf-summary" aria-live="polite"></span>' +
        '</div>' +
        '<div class="acx-toolbar acf-toolbar" role="search" aria-label="在当前目录中筛选附件">' +
          '<div class="acx-search">' +
            '<span class="acx-search-icon">' + I('search', 'ic-sm') + '</span>' +
            '<input type="search" class="acx-search-input" placeholder="在当前目录中按文件名搜索" aria-label="按文件名搜索附件" autocomplete="off" spellcheck="false">' +
            '<button type="button" class="acx-search-clear" data-acx-search-clear aria-label="清除搜索" hidden>' + I('x', 'ic-sm') + '</button>' +
          '</div>' +
          '<div class="acx-chips" role="group" aria-label="按附件类型筛选">' +
            '<button type="button" class="acx-chip" data-acx-kind="" aria-pressed="false">全部</button>' + chips +
          '</div>' +
          '<div class="acx-meta-row">' +
            '<label class="acx-select-all-label"><input type="checkbox" class="acx-select-all"><span>全选已加载</span></label>' +
            '<span class="acx-result-count" aria-live="polite"></span>' +
          '</div>' +
        '</div>' +
        '<div class="acf-scroll">' +
          '<div class="acx-error" role="alert" hidden></div>' +
          '<div class="acx-list" role="list"></div>' +
          '<div class="acx-empty" hidden></div>' +
          '<div class="acx-more" hidden></div>' +
        '</div>' +
        '<div class="acx-bulk" hidden></div>' +
      '</div>';
    shell = pane.querySelector('.acf-view');
    const scroller = pane.querySelector('.acf-scroll');
    if (scroller) {
      scroller.addEventListener('scroll', onFilesScroll, { passive: true });
      const a = ac();
      if (a.scrollNode && a.scrollNode === currentNodeKey() && a.scrollTop) {
        try { scroller.scrollTop = a.scrollTop; } catch (e) { /* ignore */ }
      }
    }
    return shell;
  }

  function crumbsHtml() {
    const parts = nodeParts();
    const crumbs = [{ key: 'all', label: '全部附件' }];
    if (parts.year) {
      crumbs.push({ key: 'y:' + parts.year, label: parts.year + '年' });
      if (parts.month) crumbs.push({ key: 'y:' + parts.year + ':m:' + parts.month, label: parts.month + '月' });
    }
    if (parts.accountId != null) {
      const acc = XM.accountById ? XM.accountById(parts.accountId) : null;
      const label = acc ? (acc.display_name || acc.email) : ('账户 ' + parts.accountId);
      crumbs.push({ key: currentNodeKey(), label });
    }
    return crumbs.map((c, i) => {
      const last = i === crumbs.length - 1;
      return (i ? '<span class="acf-crumb-sep" aria-hidden="true">/</span>' : '') +
        '<button type="button" class="acf-crumb' + (last ? ' current' : '') + '" data-acx-node="' + esc(c.key) + '"' + (last ? ' aria-current="page"' : '') + '>' + esc(c.label) + '</button>';
    }).join('');
  }

  function syncFilesHead(shell) {
    const a = ac();
    const nav = shell.querySelector('.acf-crumbs');
    if (nav) nav.innerHTML = crumbsHtml();
    const summary = shell.querySelector('.acf-summary');
    if (summary) {
      let text = '';
      if (a.error && !a.items.length) text = '加载失败';
      else if (!a.loaded || (a.loading && !a.items.length)) text = '正在加载…';
      else {
        text = a.total + ' 个附件';
        if (a.totalSize) text += ' · 共 ' + fmtSize(a.totalSize);
        if (a.q || a.kind) text += ' · 已筛选';
      }
      summary.textContent = text;
    }
  }

  function syncSelectAll(shell) {
    shell = shell || filesShell();
    if (!shell) return;
    const box = shell.querySelector('.acx-select-all');
    if (!box) return;
    const items = ac().items;
    const sel = ac().selected;
    let count = 0;
    items.forEach((it) => { if (sel.has(keyOf(it))) count++; });
    box.disabled = items.length === 0;
    box.checked = items.length > 0 && count === items.length;
    box.indeterminate = count > 0 && count < items.length;
    const label = shell.querySelector('.acx-select-all-label span');
    if (label) label.textContent = items.length ? '全选已加载（' + items.length + '）' : '全选已加载';
  }

  function updateBulkBar(shell) {
    shell = shell || filesShell();
    if (!shell) return;
    const bar = shell.querySelector('.acx-bulk');
    if (!bar) return;
    const sel = selectedItems();
    if (!sel.length) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    const totalSize = sel.reduce((n, it) => n + (Number(it.size) || 0), 0);
    const busy = !!ac().zipBusy;
    bar.hidden = false;
    bar.innerHTML =
      '<span class="acx-bulk-count">已选 ' + sel.length + ' 个 · ' + esc(fmtSize(totalSize)) + '</span>' +
      '<span class="acx-bulk-spacer"></span>' +
      '<button type="button" class="acx-bulk-btn acx-bulk-primary" data-acx-zip' + (busy ? ' disabled' : '') + '>' +
        I(busy ? 'loader' : 'download', 'ic-sm' + (busy ? ' spin' : '')) + (busy ? '正在打包…' : '下载 ZIP') +
      '</button>' +
      '<button type="button" class="acx-bulk-btn" data-acx-clear-selection' + (busy ? ' disabled' : '') + '>取消选择</button>';
  }

  function syncFilesToolbar(shell) {
    if (!shell) return;
    const a = ac();
    const search = shell.querySelector('.acx-search-input');
    if (search && document.activeElement !== search) search.value = a.q || '';
    const clearSearch = shell.querySelector('[data-acx-search-clear]');
    if (clearSearch) clearSearch.hidden = !a.q;

    shell.querySelectorAll('[data-acx-kind]').forEach((btn) => {
      const on = (btn.dataset.acxKind || '') === (a.kind || '');
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });

    syncSelectAll(shell);
    updateBulkBar(shell);

    const countEl = shell.querySelector('.acx-result-count');
    if (countEl) {
      let text = '';
      if (a.loading && !a.items.length) text = '加载中…';
      else if (a.appending) text = '已加载 ' + a.items.length + ' / ' + a.total + ' · 正在加载…';
      else if (a.total > a.items.length) text = '已加载 ' + a.items.length + ' / ' + a.total + ' 个';
      else if (a.total) text = '共 ' + a.total + ' 个';
      countEl.textContent = text;
    }
  }

  function skeletonHtml() {
    let html = '<div class="acx-skel-list" aria-hidden="true">';
    for (let i = 0; i < 6; i++) {
      html += '<div class="acx-skel-row">' +
        '<span class="acx-skel acx-skel-check"></span>' +
        '<span class="acx-skel acx-skel-thumb"></span>' +
        '<span class="acx-skel-lines">' +
          '<span class="acx-skel acx-skel-line w70"></span>' +
          '<span class="acx-skel acx-skel-line w45"></span>' +
          '<span class="acx-skel acx-skel-line w60"></span>' +
        '</span>' +
      '</div>';
    }
    html += '</div>';
    return html;
  }

  function emptyHtml() {
    const a = ac();
    if (a.q || a.kind) {
      return '<div class="acx-empty-box">' +
        '<span class="acx-empty-icon">' + I('filter', 'ic-lg') + '</span>' +
        '<p class="acx-empty-title">没有符合条件的附件</p>' +
        '<p class="acx-empty-text">试试调整文件名或类型筛选。</p>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-acx-clear-filters>清除筛选</button>' +
      '</div>';
    }
    if (a.year || a.month || S.accountId != null) {
      return '<div class="acx-empty-box">' +
        '<span class="acx-empty-icon">' + I('folder', 'ic-lg') + '</span>' +
        '<p class="acx-empty-title">此目录下没有附件</p>' +
        '<p class="acx-empty-text">换一个目录，或回到「全部附件」。</p>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-acx-node="all">回到全部附件</button>' +
      '</div>';
    }
    return '<div class="acx-empty-box">' +
      '<span class="acx-empty-icon">' + I('paperclip', 'ic-lg') + '</span>' +
      '<p class="acx-empty-title">还没有附件</p>' +
      '<p class="acx-empty-text">收件箱、归档等文件夹中的附件会汇总在这里；垃圾邮件与废纸篓不包含在内。</p>' +
    '</div>';
  }

  function itemHtml(item) {
    const key = keyOf(item);
    const selected = ac().selected.has(key);
    const acc = XM.accountById ? XM.accountById(item.account_id) : null;
    const accLabel = acc ? XM.shortAccount(acc) : ('账户 ' + item.account_id);
    const accColor = (acc && acc.color) ? acc.color : 'var(--accent)';
    const sender = item.sender_name || item.sender_email || '未知发件人';
    const subject = item.subject || '（无主题）';
    const previewable = !!(XM.attPreviewKind && XM.attPreviewKind(item));
    const kind = item.kind || 'other';
    const icon = kindIcon(kind);
    const href = '/api/messages/' + Number(item.message_id) + '/attachments/' + Number(item.idx);
    const thumb = item.thumbnail
      ? '<div class="acx-thumb">' +
          '<img class="acx-thumb-img" loading="lazy" decoding="async" draggable="false" alt="" src="' + href + '?inline=1">' +
          '<span class="acx-thumb-fallback">' + I(icon, 'ic-lg') + '</span>' +
        '</div>'
      : '<div class="acx-thumb acx-thumb-icon">' + I(icon, 'ic-lg') + '</div>';
    return '<div class="acx-item' + (selected ? ' selected' : '') + '" role="listitem" data-acx-key="' + esc(key) + '">' +
      '<label class="acx-item-check-label" title="选择此附件">' +
        '<input type="checkbox" class="acx-item-check" data-acx-key="' + esc(key) + '"' + (selected ? ' checked' : '') + ' aria-label="选择 ' + esc(item.filename || '附件') + '">' +
      '</label>' +
      thumb +
      '<div class="acx-item-main">' +
        '<div class="acx-item-top">' +
          '<span class="acx-item-name" title="' + esc(item.filename || '') + '">' + esc(item.filename || '未命名附件') + '</span>' +
          '<span class="acx-item-size">' + esc(fmtSize(item.size)) + '</span>' +
        '</div>' +
        '<div class="acx-item-sub">' +
          '<span class="acx-item-kind">' + esc(kindLabel(kind)) + '</span>' +
          '<span class="acx-dot">·</span>' +
          '<span class="acx-item-sender" title="' + esc(sender) + '">' + esc(sender) + '</span>' +
          '<span class="acx-dot">·</span>' +
          '<span class="acx-item-time" title="' + esc(fmtFull(item.date_ts)) + '">' + esc(fmtTime(item.date_ts)) + '</span>' +
        '</div>' +
        '<div class="acx-item-subject" title="' + esc(subject) + '">' + I('mail', 'ic-sm') + '<span>' + esc(subject) + '</span></div>' +
        '<div class="acx-item-meta">' +
          '<span class="acx-acct"><i style="background:' + esc(accColor) + '"></i>' + esc(accLabel) + '</span>' +
          '<span class="acx-item-actions">' +
            (previewable ? '<button type="button" class="acx-act" data-acx-preview="' + esc(key) + '" title="预览">' + I('eye', 'ic-sm') + '<span>预览</span></button>' : '') +
            '<a class="acx-act" href="' + href + '" download title="下载">' + I('download', 'ic-sm') + '<span>下载</span></a>' +
            '<button type="button" class="acx-act" data-acx-open-message="' + Number(item.message_id) + '" data-acx-account="' + Number(item.account_id) + '" title="查看原邮件">' + I('mail-open', 'ic-sm') + '<span>原邮件</span></button>' +
          '</span>' +
        '</div>' +
      '</div>' +
    '</div>';
  }

  function renderAttachmentCenterHeader() {
    const titleEl = $id('list-title');
    const subEl = $id('list-subtitle');
    if (!titleEl) return;
    const a = ac();
    titleEl.textContent = '附件中心';
    titleEl.title = '附件中心';
    if (XM.updateSyncBtn) XM.updateSyncBtn();
    const root = $id('attachment-center');
    if (root && a.tree && root.dataset.treeAcctSig !== accountsSig()) renderTree();
    if (!subEl) return;
    if (a.error && !a.items.length && !a.tree) {
      subEl.textContent = '加载失败';
      return;
    }
    if (!a.loaded && !a.tree) {
      subEl.textContent = '正在加载附件…';
      return;
    }
    const bits = [];
    const total = a.tree ? Number(a.tree.total) || 0 : a.total;
    const totalSize = a.tree ? Number(a.tree.total_size) || 0 : a.totalSize;
    bits.push(total + ' 个附件');
    if (totalSize) bits.push('共 ' + fmtSize(totalSize));
    if (hasFilters()) bits.push('已筛选');
    bits.push('不含垃圾邮件与废纸篓');
    subEl.textContent = bits.join(' · ');
  }

  function setAttachmentViewing(key, opts) {
    const pane = filesPane();
    if (!pane) return;
    let target = null;
    pane.querySelectorAll('.acx-item').forEach((row) => {
      const on = !!key && row.dataset.acxKey === key;
      row.classList.toggle('viewing', on);
      if (on) target = row;
    });
    if (target && opts && opts.scroll && target.scrollIntoView) {
      try { target.scrollIntoView({ block: 'nearest' }); } catch (e) { /* ignore */ }
    }
  }
  XM.setAttachmentViewing = setAttachmentViewing;

  function renderFilesList(shell) {
    const a = ac();
    const listEl = shell.querySelector('.acx-list');
    const emptyEl = shell.querySelector('.acx-empty');
    const moreEl = shell.querySelector('.acx-more');
    const errEl = shell.querySelector('.acx-error');
    if (!listEl || !emptyEl || !moreEl || !errEl) return;
    if (a.error) {
      errEl.hidden = false;
      errEl.innerHTML = '<div class="acx-error-box">' + I('alert-circle', 'ic-sm') +
        '<span>' + esc(a.error) + '</span>' +
        '<button type="button" class="acx-link-btn" data-acx-retry>重试</button></div>';
    } else {
      errEl.hidden = true;
      errEl.innerHTML = '';
    }

    if ((a.loading && !a.items.length) || (!a.loaded && !a.items.length && !a.error)) {
      listEl.hidden = false;
      listEl.innerHTML = skeletonHtml();
      emptyEl.hidden = true;
      moreEl.hidden = true;
      syncFilesToolbar(shell);
      return;
    }

    if (!a.items.length) {
      listEl.hidden = true;
      listEl.innerHTML = '';
      emptyEl.hidden = !!a.error;
      emptyEl.innerHTML = a.error ? '' : emptyHtml();
      moreEl.hidden = true;
      moreEl.innerHTML = '';
      syncFilesToolbar(shell);
      return;
    }

    emptyEl.hidden = true;
    listEl.hidden = false;
    listEl.innerHTML = a.items.map(itemHtml).join('');
    setAttachmentViewing(S.attachViewer && S.attachViewer.key);
    if (a.nextCursor) {
      moreEl.hidden = false;
      moreEl.innerHTML = '<button type="button" class="acx-more-btn" data-acx-load-more' + (a.appending ? ' disabled' : '') + '>' +
        (a.appending ? I('loader', 'ic-sm spin') + '正在加载…' : '加载更多') + '</button>';
    } else {
      moreEl.hidden = true;
      moreEl.innerHTML = '';
    }
    syncFilesToolbar(shell);
  }

  function renderFilesPane() {
    if (S.view !== 'files') return;
    const pane = filesPane();
    if (!pane) return;
    if (S.attachViewer && S.attachViewer.key) return;
    const shell = ensureFilesShell();
    if (!shell) return;
    syncFilesHead(shell);
    renderFilesList(shell);
  }
  XM.renderAttachmentFilesPane = renderFilesPane;

  function updateSelectionUi() {
    const shell = filesShell();
    if (!shell) return;
    const sel = ac().selected;
    shell.querySelectorAll('.acx-item').forEach((row) => {
      const key = row.dataset.acxKey || '';
      const on = sel.has(key);
      row.classList.toggle('selected', on);
      const cb = row.querySelector('.acx-item-check');
      if (cb) cb.checked = on;
    });
    syncSelectAll(shell);
    updateBulkBar(shell);
  }

  function pruneSelection() {
    const a = ac();
    const keys = new Set(a.items.map(keyOf));
    Array.from(a.selected).forEach((key) => { if (!keys.has(key)) a.selected.delete(key); });
  }

  function reloadAttachments() {
    const a = ac();
    a.selected.clear();
    if (XM.renderSidebar) XM.renderSidebar();
    return loadAttachmentCenter({ reset: true, skipTree: true });
  }

  function reloadForFilters() {
    return reloadAttachments();
  }

  function clearAttachmentFilters() {
    const a = ac();
    a.q = '';
    a.kind = '';
    const shell = filesShell();
    const input = shell && shell.querySelector('.acx-search-input');
    if (input) input.value = '';
    reloadForFilters();
  }

  function clearSearchInput() {
    const a = ac();
    a.q = '';
    clearTimeout(searchTimer);
    searchTimer = null;
    const shell = filesShell();
    const input = shell && shell.querySelector('.acx-search-input');
    if (input) {
      input.value = '';
      try { input.focus(); } catch (e) { /* ignore */ }
    }
    const clear = shell && shell.querySelector('[data-acx-search-clear]');
    if (clear) clear.hidden = true;
    reloadForFilters();
  }

  function onSearchInput(value) {
    const a = ac();
    const next = String(value || '').slice(0, 200);
    a.q = next;
    const shell = filesShell();
    const clear = shell && shell.querySelector('[data-acx-search-clear]');
    if (clear) clear.hidden = !next;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      searchTimer = null;
      if (S.view === 'files' && ac().q === next) reloadForFilters();
    }, 250);
  }

  function selectNode(key) {
    const parts = parseNodeKey(key);
    if (!parts) return;
    const a = ac();
    a.year = parts.year;
    a.month = parts.month;
    S.accountId = parts.accountId;
    if (parts.year) a.expanded.add('y:' + parts.year);
    if (parts.year && parts.month) a.expanded.add('y:' + parts.year + ':m:' + parts.month);
    a.scrollTop = 0;
    a.scrollNode = nodeKeyOf(parts);
    if (S.attachViewer && S.attachViewer.key && XM.closeAttachmentPreview) {
      XM.closeAttachmentPreview({ skipHistory: true, skipRender: true });
    }
    if (window.innerWidth <= 760 && document.body && document.body.classList) document.body.classList.add('reading');
    reloadAttachments();
  }

  function onTreeNodeClick(key) {
    const parts = parseNodeKey(key);
    if (!parts) return;
    if (currentNodeKey() === key && parts.year && parts.accountId == null) {
      toggleExpand(key);
      return;
    }
    selectNode(key);
  }

  function setItemSelected(key, checked) {
    const a = ac();
    const item = itemByKey(key);
    if (!item) return;
    if (checked) {
      if (!a.selected.has(key) && a.selected.size >= MAX_ZIP_ITEMS) {
        XM.toast('一次最多下载 ' + MAX_ZIP_ITEMS + ' 个附件', 'error');
        updateSelectionUi();
        return;
      }
      a.selected.add(key);
    } else {
      a.selected.delete(key);
    }
    updateSelectionUi();
  }

  function toggleAllLoaded(checked) {
    const a = ac();
    if (!checked) {
      a.items.forEach((it) => a.selected.delete(keyOf(it)));
      updateSelectionUi();
      return;
    }
    let limited = false;
    for (const it of a.items) {
      const key = keyOf(it);
      if (a.selected.has(key)) continue;
      if (a.selected.size >= MAX_ZIP_ITEMS) { limited = true; break; }
      a.selected.add(key);
    }
    if (limited) XM.toast('一次最多下载 ' + MAX_ZIP_ITEMS + ' 个附件，已选择前 ' + MAX_ZIP_ITEMS + ' 个', 'error');
    updateSelectionUi();
  }

  function zipFilename(header) {
    if (!header) return '';
    const star = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header);
    if (star) {
      try {
        return decodeURIComponent(star[1].trim().replace(/^"|"$/g, ''));
      } catch (e) { /* ignore */ }
    }
    const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header);
    return plain ? plain[1].trim() : '';
  }

  async function downloadSelectedZip() {
    const a = ac();
    if (a.zipBusy) return;
    const items = selectedItems();
    if (!items.length) return;
    if (items.length > MAX_ZIP_ITEMS) {
      XM.toast('一次最多下载 ' + MAX_ZIP_ITEMS + ' 个附件', 'error');
      return;
    }
    a.zipBusy = true;
    updateBulkBar();
    try {
      const resp = await fetch('/api/attachments/zip', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          items: items.map((it) => ({ message_id: Number(it.message_id), idx: Number(it.idx) })),
        }),
      });
      if (!resp.ok) {
        let msg = '打包下载失败（' + resp.status + '）';
        try {
          const data = await resp.json();
          if (data && data.error) msg = data.error;
        } catch (e) { /* ignore */ }
        if (resp.status === 401 && XM.resetUiForAuthLoss) XM.resetUiForAuthLoss();
        throw new Error(msg);
      }
      const blob = await resp.blob();
      const name = zipFilename(resp.headers.get('Content-Disposition')) || '附件.zip';
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => { try { URL.revokeObjectURL(url); } catch (e) { /* ignore */ } }, 2000);
      XM.toast('已开始下载 ' + items.length + ' 个附件', 'success', 2600);
    } catch (e) {
      XM.toast((e && e.message) || '打包下载失败', 'error', 5000);
    } finally {
      a.zipBusy = false;
      updateBulkBar();
    }
  }

  async function loadMoreAttachments() {
    const a = ac();
    if (S.view !== 'files' || a.loading || a.appending || !a.nextCursor) return false;
    const seq = a.seq;
    a.appending = true;
    renderFilesPane();
    try {
      const res = await XM.api('/api/attachments?' + attachmentParams(a.nextCursor, LIMIT).toString());
      if (seq !== a.seq) return false;
      const existing = new Set(a.items.map(keyOf));
      const fresh = (res.items || []).filter((it) => !existing.has(keyOf(it)));
      a.items = a.items.concat(fresh);
      a.total = Number(res.total) || a.total;
      a.totalSize = Number(res.total_size) || a.totalSize;
      if (res.as_of_id) a.asOfId = Number(res.as_of_id);
      a.nextCursor = res.next_cursor || '';
      a.appending = false;
      renderFilesPane();
      renderAttachmentCenterHeader();
      if (XM.updateAttachmentViewerNav) XM.updateAttachmentViewerNav();
      return true;
    } catch (e) {
      if (seq !== a.seq) return false;
      a.appending = false;
      renderFilesPane();
      XM.toast((e && e.message) || '加载更多失败', 'error');
      return false;
    }
  }

  async function loadAttachmentCenter(opts) {
    opts = opts || {};
    if (S.view !== 'files') return false;
    const a = ac();
    if (!opts.skipTree) loadAttachmentTree();
    if (XM.renderSidebar) XM.renderSidebar();
    if (a.abort) {
      try { a.abort.abort(); } catch (e) { /* ignore */ }
    }
    const ctrl = new AbortController();
    a.abort = ctrl;
    const seq = ++a.seq;
    const silent = !!opts.silent;
    const scrollBefore = filesScrollEl();
    const prevScroll = silent && scrollBefore ? scrollBefore.scrollTop : 0;
    if (!silent) {
      a.items = [];
      a.total = 0;
      a.totalSize = 0;
      a.nextCursor = '';
      a.asOfId = 0;
      a.selected.clear();
      a.error = '';
    } else {
      a.error = '';
    }
    a.loading = true;
    a.appending = false;
    renderTree();
    renderFilesPane();
    renderAttachmentCenterHeader();

    const limit = silent && a.items.length ? Math.min(100, Math.max(LIMIT, a.items.length)) : LIMIT;
    const params = attachmentParams('', limit);
    try {
      const res = await XM.api('/api/attachments?' + params.toString(), { signal: ctrl.signal });
      if (seq !== a.seq) return false;
      a.items = Array.isArray(res.items) ? res.items : [];
      a.total = Number(res.total) || 0;
      a.totalSize = Number(res.total_size) || 0;
      a.asOfId = Number(res.as_of_id) || 0;
      a.nextCursor = res.next_cursor || '';
      a.loading = false;
      a.loaded = true;
      a.abort = null;
      pruneSelection();
      renderFilesPane();
      renderAttachmentCenterHeader();
      if (XM.updateAttachmentViewerNav) XM.updateAttachmentViewerNav();
      if (XM.syncUrlState) XM.syncUrlState();
      const el = filesScrollEl();
      if (el) {
        if (silent) requestAnimationFrame(() => { try { el.scrollTop = prevScroll; } catch (e) { /* ignore */ } });
        else el.scrollTop = 0;
      }
      return true;
    } catch (e) {
      if (seq !== a.seq || (e && e.canceled)) return false;
      a.loading = false;
      a.loaded = true;
      a.abort = null;
      a.error = (e && e.message) || '加载附件失败';
      renderFilesPane();
      renderAttachmentCenterHeader();
      return false;
    }
  }

  function handleAcClick(e) {
    const expandBtn = e.target.closest('[data-acx-expand]');
    if (expandBtn) {
      e.preventDefault();
      toggleExpand(expandBtn.dataset.acxExpand || '');
      return;
    }
    if (e.target.closest('[data-acx-tree-retry]')) {
      loadAttachmentTree();
      return;
    }
    const kindBtn = e.target.closest('[data-acx-kind]');
    if (kindBtn) {
      ac().kind = kindBtn.dataset.acxKind || '';
      reloadForFilters();
      return;
    }
    if (e.target.closest('[data-acx-clear-filters]')) {
      clearAttachmentFilters();
      return;
    }
    if (e.target.closest('[data-acx-retry]')) {
      loadAttachmentCenter({ reset: true });
      return;
    }
    if (e.target.closest('[data-acx-load-more]')) {
      loadMoreAttachments();
      return;
    }
    if (e.target.closest('[data-acx-clear-selection]')) {
      ac().selected.clear();
      updateSelectionUi();
      return;
    }
    if (e.target.closest('[data-acx-zip]')) {
      downloadSelectedZip();
      return;
    }
    if (e.target.closest('[data-acx-search-clear]')) {
      clearSearchInput();
      return;
    }
    const nodeBtn = e.target.closest('[data-acx-node]');
    if (nodeBtn) {
      const key = nodeBtn.dataset.acxNode || '';
      if (nodeBtn.closest('.acf-crumbs')) selectNode(key);
      else onTreeNodeClick(key);
      return;
    }
    const previewBtn = e.target.closest('[data-acx-preview]');
    if (previewBtn) {
      const item = itemByKey(previewBtn.dataset.acxPreview || '');
      if (item && XM.openAttachmentPreviewFor) XM.openAttachmentPreviewFor(Number(item.message_id), item, { source: 'files' });
      return;
    }
    const openBtn = e.target.closest('[data-acx-open-message]');
    if (openBtn) {
      const mid = Number(openBtn.dataset.acxOpenMessage);
      const accRaw = openBtn.dataset.acxAccount;
      const accId = accRaw === '' || accRaw == null ? null : Number(accRaw);
      if (mid && XM.openMessageFromAttachment) XM.openMessageFromAttachment(mid, Number.isFinite(accId) ? accId : null);
    }
  }

  function handleAcChange(e) {
    const t = e.target;
    if (!t) return;
    if (t.classList && t.classList.contains('acx-item-check')) {
      setItemSelected(t.dataset.acxKey || '', !!t.checked);
      return;
    }
    if (t.classList && t.classList.contains('acx-select-all')) {
      toggleAllLoaded(!!t.checked);
    }
  }

  function handleAcInput(e) {
    const t = e.target;
    if (t && t.classList && t.classList.contains('acx-search-input')) onSearchInput(t.value);
  }

  function handleAcKeydown(e) {
    const t = e.target;
    if (!t || !t.classList || !t.classList.contains('acx-search-input')) return;
    if (e.key === 'Enter') {
      e.preventDefault();
      clearTimeout(searchTimer);
      searchTimer = null;
      reloadForFilters();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      if (t.value) clearSearchInput();
      else t.blur();
    }
  }

  function handleAcError(e) {
    const img = e.target;
    if (!img || !img.classList || !img.classList.contains('acx-thumb-img')) return;
    img.hidden = true;
    const wrap = img.closest('.acx-thumb');
    if (wrap) wrap.classList.add('thumb-failed');
  }

  function bindAttachmentCenter() {
    const root = $id('attachment-center');
    if (root && root.dataset.acBound !== '1') {
      root.dataset.acBound = '1';
      root.addEventListener('click', handleAcClick);
      root.addEventListener('error', handleAcError, true);
    }
    const pane = $id('reader-pane');
    if (pane && pane.dataset.acBound !== '1') {
      pane.dataset.acBound = '1';
      pane.addEventListener('click', handleAcClick);
      pane.addEventListener('change', handleAcChange);
      pane.addEventListener('input', handleAcInput);
      pane.addEventListener('keydown', handleAcKeydown);
      pane.addEventListener('error', handleAcError, true);
    }
  }

  XM.loadAttachmentCenter = loadAttachmentCenter;
  XM.loadMoreAttachments = loadMoreAttachments;
  XM.renderAttachmentCenterHeader = renderAttachmentCenterHeader;
  XM.bindAttachmentCenter = bindAttachmentCenter;
  XM.attachmentNodeKey = nodeKeyOf;
  XM.parseAttachmentNodeKey = parseNodeKey;
  XM.attachmentNodeDateRange = nodeDateRange;

  if (XM.views && typeof XM.views.register === 'function') {
    XM.views.register({
      key: 'files',
      label: '附件中心',
      icon: 'file',
      order: 50,
      sidebar: { group: 'main', order: 50, countKind: 'attachment_total', showCount: true },
      layout: { modeClass: 'files-mode', appClass: '', containerId: 'attachment-center', ariaLabel: '附件中心' },
      caps: { listLoad: false, readerPane: 'external-list', listChrome: false, keyboardMail: false, accountFilterKeep: true },
      hooks: {
        load: (opts) => loadAttachmentCenter(opts),
        renderHeader: () => renderAttachmentCenterHeader(),
        render: () => renderFilesPane(),
        bind: () => bindAttachmentCenter(),
        resetAccountScope: () => {
          if (S.attachCenter) { S.attachCenter.year = 0; S.attachCenter.month = 0; }
        },
        readUrl: (p) => {
          const acState = S.attachCenter;
          if (!acState) return;
          acState.q = (p.get('aq') || '').slice(0, 200);
          const ak = (p.get('akind') || '').toLowerCase();
          acState.kind = (XM.ATTACHMENT_KIND_KEYS && XM.ATTACHMENT_KIND_KEYS.has(ak)) ? ak : '';
          const ay = Number(p.get('ayear') || 0);
          const am = Number(p.get('amonth') || 0);
          const yearOk = Number.isInteger(ay) && ay >= 1970 && ay <= 9999;
          acState.year = yearOk ? ay : 0;
          acState.month = (yearOk && Number.isInteger(am) && am >= 1 && am <= 12) ? am : 0;
          if (acState.year && acState.expanded) {
            acState.expanded.add('y:' + acState.year);
            if (acState.month) acState.expanded.add('y:' + acState.year + ':m:' + acState.month);
          }
        },
        writeUrl: (p) => {
          const acState = S.attachCenter || {};
          if (acState.q) p.set('aq', acState.q);
          if (acState.kind) p.set('akind', acState.kind);
          if (acState.year) p.set('ayear', String(acState.year));
          if (acState.year && acState.month) p.set('amonth', String(acState.month));
        },
      },
    });
  }
})();
