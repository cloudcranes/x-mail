/* X-Mail · 附件中心：跨邮件附件索引视图 */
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
    return !!(a.q || a.kind || a.dateFrom || a.dateTo || S.accountId != null);
  }

  function kindLabel(kind) {
    const found = (XM.ATTACHMENT_KINDS || []).find((k) => k.key === kind);
    return found ? found.label : '其他';
  }

  function kindIcon(kind) {
    return KIND_ICON[kind] || 'file';
  }

  function dateToTs(value, endOfDay) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
    if (!m) return null;
    const y = Number(m[1]);
    const mo = Number(m[2]);
    const d = Number(m[3]);
    const dt = endOfDay
      ? new Date(y, mo - 1, d, 23, 59, 59, 999)
      : new Date(y, mo - 1, d, 0, 0, 0, 0);
    if (Number.isNaN(dt.getTime())) return null;
    if (dt.getFullYear() !== y || dt.getMonth() !== mo - 1 || dt.getDate() !== d) return null;
    return Math.floor(dt.getTime() / 1000);
  }

  function attachmentParams(cursor, limit) {
    const a = ac();
    const p = new URLSearchParams();
    if (a.q) p.set('q', a.q);
    if (a.kind) p.set('kind', a.kind);
    if (S.accountId != null) p.set('account_id', String(S.accountId));
    const from = dateToTs(a.dateFrom, false);
    const to = dateToTs(a.dateTo, true);
    if (from != null) p.set('date_from', String(from));
    if (to != null) p.set('date_to', String(to));
    p.set('limit', String(limit || LIMIT));
    if (cursor) {
      p.set('cursor', cursor);
      if (a.asOfId) p.set('as_of_id', String(a.asOfId));
    }
    return p;
  }

  function scrollEl() {
    return $id('attachment-center');
  }

  function ensureShell() {
    const root = $id('attachment-center');
    if (!root) return null;
    if (root.dataset.acBuilt === '1') return root;
    root.dataset.acBuilt = '1';
    const chips = (XM.ATTACHMENT_KINDS || []).map((k) =>
      '<button type="button" class="acx-chip" data-acx-kind="' + esc(k.key) + '" aria-pressed="false">' + esc(k.label) + '</button>'
    ).join('');
    root.innerHTML =
      '<div class="acx-shell">' +
        '<div class="acx-toolbar" role="search" aria-label="附件筛选">' +
          '<div class="acx-search">' +
            '<span class="acx-search-icon">' + I('search', 'ic-sm') + '</span>' +
            '<input type="search" class="acx-search-input" placeholder="按文件名搜索附件" aria-label="按文件名搜索附件" autocomplete="off" spellcheck="false">' +
            '<button type="button" class="acx-search-clear" data-acx-search-clear aria-label="清除搜索" hidden>' + I('x', 'ic-sm') + '</button>' +
          '</div>' +
          '<div class="acx-chips" role="group" aria-label="按附件类型筛选">' +
            '<button type="button" class="acx-chip" data-acx-kind="" aria-pressed="false">全部</button>' + chips +
          '</div>' +
          '<div class="acx-filters">' +
            '<label class="acx-field acx-field-account"><span class="sr-only">账户</span><select class="acx-account" aria-label="按账户筛选"></select></label>' +
            '<label class="acx-field acx-field-date"><span class="acx-date-label">从</span><input type="date" class="acx-date-from" aria-label="起始日期"></label>' +
            '<label class="acx-field acx-field-date"><span class="acx-date-label">到</span><input type="date" class="acx-date-to" aria-label="结束日期"></label>' +
            '<button type="button" class="acx-clear-filters" data-acx-clear-filters hidden>清除筛选</button>' +
          '</div>' +
          '<div class="acx-meta-row">' +
            '<label class="acx-select-all-label"><input type="checkbox" class="acx-select-all"><span>全选已加载</span></label>' +
            '<span class="acx-result-count" aria-live="polite"></span>' +
          '</div>' +
        '</div>' +
        '<div class="acx-error" role="alert" hidden></div>' +
        '<div class="acx-list" role="list"></div>' +
        '<div class="acx-empty" hidden></div>' +
        '<div class="acx-more" hidden></div>' +
        '<div class="acx-bulk" hidden></div>' +
      '</div>';
    return root;
  }

  function syncSelectAll() {
    const root = $id('attachment-center');
    if (!root) return;
    const box = root.querySelector('.acx-select-all');
    if (!box) return;
    const items = ac().items;
    const sel = ac().selected;
    let count = 0;
    items.forEach((it) => { if (sel.has(keyOf(it))) count++; });
    box.disabled = items.length === 0;
    box.checked = items.length > 0 && count === items.length;
    box.indeterminate = count > 0 && count < items.length;
    const label = root.querySelector('.acx-select-all-label span');
    if (label) label.textContent = items.length ? '全选已加载（' + items.length + '）' : '全选已加载';
  }

  function updateBulkBar() {
    const root = $id('attachment-center');
    if (!root) return;
    const bar = root.querySelector('.acx-bulk');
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

  function syncToolbar() {
    const root = $id('attachment-center');
    if (!root) return;
    const a = ac();
    const search = root.querySelector('.acx-search-input');
    if (search && document.activeElement !== search) search.value = a.q || '';
    const clearSearch = root.querySelector('[data-acx-search-clear]');
    if (clearSearch) clearSearch.hidden = !a.q;

    root.querySelectorAll('[data-acx-kind]').forEach((btn) => {
      const on = (btn.dataset.acxKind || '') === (a.kind || '');
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });

    const acctSel = root.querySelector('.acx-account');
    if (acctSel) {
      const accounts = S.overview.accounts || [];
      const sig = accounts.map((x) => [x.id, x.display_name, x.email].join(':')).join('|');
      if (root.dataset.acctSig !== sig) {
        root.dataset.acctSig = sig;
        acctSel.innerHTML = '<option value="">全部账户</option>' + accounts.map((x) =>
          '<option value="' + esc(x.id) + '">' + esc(x.display_name || x.email) + '</option>'
        ).join('');
      }
      const want = S.accountId == null ? '' : String(S.accountId);
      acctSel.value = want;
      if (acctSel.value !== want) acctSel.value = '';
    }

    const from = root.querySelector('.acx-date-from');
    const to = root.querySelector('.acx-date-to');
    if (from && document.activeElement !== from) from.value = a.dateFrom || '';
    if (to && document.activeElement !== to) to.value = a.dateTo || '';

    const clear = root.querySelector('.acx-clear-filters');
    if (clear) clear.hidden = !hasFilters();

    syncSelectAll();
    updateBulkBar();

    const countEl = root.querySelector('.acx-result-count');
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
    const filtered = hasFilters();
    return '<div class="acx-empty-box">' +
      '<span class="acx-empty-icon">' + I(filtered ? 'filter' : 'paperclip', 'ic-lg') + '</span>' +
      '<p class="acx-empty-title">' + (filtered ? '没有符合条件的附件' : '还没有附件') + '</p>' +
      '<p class="acx-empty-text">' + (filtered
        ? '试试调整文件名、类型、账户或日期筛选。'
        : '收件箱、归档等文件夹中的附件会汇总在这里；垃圾邮件与废纸篓不包含在内。') + '</p>' +
      (filtered ? '<button type="button" class="btn btn-secondary btn-sm" data-acx-clear-filters>清除筛选</button>' : '') +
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
    if (!subEl) return;
    if (a.loading && !a.items.length) {
      subEl.textContent = '正在加载附件…';
      return;
    }
    if (a.error && !a.items.length) {
      subEl.textContent = '加载失败';
      return;
    }
    const bits = [];
    bits.push(a.total + ' 个附件');
    if (a.totalSize) bits.push('共 ' + fmtSize(a.totalSize));
    if (hasFilters()) bits.push('已筛选');
    bits.push('不含垃圾邮件与废纸篓');
    subEl.textContent = bits.join(' · ');
  }

  function setAttachmentViewing(key, opts) {
    const root = $id('attachment-center');
    if (!root) return;
    let target = null;
    root.querySelectorAll('.acx-item').forEach((row) => {
      const on = !!key && row.dataset.acxKey === key;
      row.classList.toggle('viewing', on);
      if (on) target = row;
    });
    if (target && opts && opts.scroll && target.scrollIntoView) {
      try { target.scrollIntoView({ block: 'nearest' }); } catch (e) { /* ignore */ }
    }
  }
  XM.setAttachmentViewing = setAttachmentViewing;

  function renderAttachmentCenter() {
    const root = $id('attachment-center');
    if (!root) return;
    const a = ac();
    const listEl = root.querySelector('.acx-list');
    const emptyEl = root.querySelector('.acx-empty');
    const moreEl = root.querySelector('.acx-more');
    const errEl = root.querySelector('.acx-error');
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

    if (a.loading && !a.items.length) {
      listEl.hidden = false;
      listEl.innerHTML = skeletonHtml();
      emptyEl.hidden = true;
      moreEl.hidden = true;
      syncToolbar();
      return;
    }

    if (!a.items.length) {
      listEl.hidden = true;
      listEl.innerHTML = '';
      emptyEl.hidden = !!a.error;
      emptyEl.innerHTML = a.error ? '' : emptyHtml();
      moreEl.hidden = true;
      moreEl.innerHTML = '';
      syncToolbar();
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
    syncToolbar();
  }

  function updateSelectionUi() {
    const root = $id('attachment-center');
    if (!root) return;
    const sel = ac().selected;
    root.querySelectorAll('.acx-item').forEach((row) => {
      const key = row.dataset.acxKey || '';
      const on = sel.has(key);
      row.classList.toggle('selected', on);
      const cb = row.querySelector('.acx-item-check');
      if (cb) cb.checked = on;
    });
    syncSelectAll();
    updateBulkBar();
  }

  function pruneSelection() {
    const a = ac();
    const keys = new Set(a.items.map(keyOf));
    Array.from(a.selected).forEach((key) => { if (!keys.has(key)) a.selected.delete(key); });
  }

  function reloadForFilters() {
    const a = ac();
    a.selected.clear();
    if (XM.renderSidebar) XM.renderSidebar();
    return loadAttachmentCenter({ reset: true });
  }

  function clearAttachmentFilters() {
    const a = ac();
    a.q = '';
    a.kind = '';
    a.dateFrom = '';
    a.dateTo = '';
    S.accountId = null;
    const root = $id('attachment-center');
    const input = root && root.querySelector('.acx-search-input');
    if (input) input.value = '';
    reloadForFilters();
  }

  function clearSearchInput() {
    const a = ac();
    a.q = '';
    clearTimeout(searchTimer);
    searchTimer = null;
    const root = $id('attachment-center');
    const input = root && root.querySelector('.acx-search-input');
    if (input) {
      input.value = '';
      try { input.focus(); } catch (e) { /* ignore */ }
    }
    const clear = root && root.querySelector('[data-acx-search-clear]');
    if (clear) clear.hidden = true;
    reloadForFilters();
  }

  function onSearchInput(value) {
    const a = ac();
    const next = String(value || '').slice(0, 200);
    a.q = next;
    const root = $id('attachment-center');
    const clear = root && root.querySelector('[data-acx-search-clear]');
    if (clear) clear.hidden = !next;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      searchTimer = null;
      if (S.view === 'files' && ac().q === next) reloadForFilters();
    }, 250);
  }

  function onDateChange(which, value) {
    const a = ac();
    const v = /^\d{4}-\d{2}-\d{2}$/.test(value || '') ? value : '';
    const nextFrom = which === 'from' ? v : a.dateFrom;
    const nextTo = which === 'to' ? v : a.dateTo;
    if (nextFrom && nextTo && nextFrom > nextTo) {
      XM.toast('起始日期不能晚于结束日期', 'error');
      syncToolbar();
      return;
    }
    if (which === 'from') a.dateFrom = nextFrom;
    else a.dateTo = nextTo;
    reloadForFilters();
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
    renderAttachmentCenter();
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
      renderAttachmentCenter();
      renderAttachmentCenterHeader();
      if (XM.updateAttachmentViewerNav) XM.updateAttachmentViewerNav();
      return true;
    } catch (e) {
      if (seq !== a.seq) return false;
      a.appending = false;
      renderAttachmentCenter();
      XM.toast((e && e.message) || '加载更多失败', 'error');
      return false;
    }
  }

  async function loadAttachmentCenter(opts) {
    opts = opts || {};
    if (S.view !== 'files') return false;
    const a = ac();
    ensureShell();
    if (XM.renderSidebar) XM.renderSidebar();
    if (a.abort) {
      try { a.abort.abort(); } catch (e) { /* ignore */ }
    }
    const ctrl = new AbortController();
    a.abort = ctrl;
    const seq = ++a.seq;
    const silent = !!opts.silent;
    const prevScroll = silent ? (scrollEl() ? scrollEl().scrollTop : 0) : 0;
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
    renderAttachmentCenter();
    renderAttachmentCenterHeader();
    syncToolbar();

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
      a.abort = null;
      pruneSelection();
      renderAttachmentCenter();
      renderAttachmentCenterHeader();
      syncToolbar();
      if (XM.updateAttachmentViewerNav) XM.updateAttachmentViewerNav();
      if (XM.syncUrlState) XM.syncUrlState();
      const el = scrollEl();
      if (el) {
        if (silent) requestAnimationFrame(() => { try { el.scrollTop = prevScroll; } catch (e) { /* ignore */ } });
        else el.scrollTop = 0;
      }
      return true;
    } catch (e) {
      if (seq !== a.seq || (e && e.canceled)) return false;
      a.loading = false;
      a.abort = null;
      a.error = (e && e.message) || '加载附件失败';
      renderAttachmentCenter();
      renderAttachmentCenterHeader();
      syncToolbar();
      return false;
    }
  }

  function bindAttachmentCenter() {
    const root = $id('attachment-center');
    if (!root || root.dataset.acBound === '1') return;
    root.dataset.acBound = '1';

    root.addEventListener('click', (e) => {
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
    });

    root.addEventListener('change', (e) => {
      const t = e.target;
      if (!t) return;
      if (t.classList && t.classList.contains('acx-item-check')) {
        setItemSelected(t.dataset.acxKey || '', !!t.checked);
        return;
      }
      if (t.classList && t.classList.contains('acx-select-all')) {
        toggleAllLoaded(!!t.checked);
        return;
      }
      if (t.classList && t.classList.contains('acx-account')) {
        S.accountId = t.value ? Number(t.value) : null;
        reloadForFilters();
        return;
      }
      if (t.classList && t.classList.contains('acx-date-from')) {
        onDateChange('from', t.value);
        return;
      }
      if (t.classList && t.classList.contains('acx-date-to')) {
        onDateChange('to', t.value);
      }
    });

    root.addEventListener('input', (e) => {
      const t = e.target;
      if (t && t.classList && t.classList.contains('acx-search-input')) onSearchInput(t.value);
    });

    root.addEventListener('keydown', (e) => {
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
    });

    root.addEventListener('scroll', () => {
      if (S.view !== 'files') return;
      const el = root;
      if (el.scrollTop + el.clientHeight >= el.scrollHeight - 160) {
        const a = ac();
        if (a.nextCursor && !a.loading && !a.appending) loadMoreAttachments();
      }
    }, { passive: true });

    root.addEventListener('error', (e) => {
      const img = e.target;
      if (!img || !img.classList || !img.classList.contains('acx-thumb-img')) return;
      img.hidden = true;
      const wrap = img.closest('.acx-thumb');
      if (wrap) wrap.classList.add('thumb-failed');
    }, true);
  }

  XM.loadAttachmentCenter = loadAttachmentCenter;
  XM.loadMoreAttachments = loadMoreAttachments;
  XM.renderAttachmentCenterHeader = renderAttachmentCenterHeader;
  XM.bindAttachmentCenter = bindAttachmentCenter;
})();
