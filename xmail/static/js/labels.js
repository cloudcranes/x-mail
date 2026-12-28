/* X-Mail · 标签与智能视图：侧栏入口、选择器、保存视图与设置管理 */
(function () {
  'use strict';

  const XM = window.XM;
  const { S, I, esc, $id, api, toast, confirmDialog, openModal, closeModal, markLocalChange, refreshOverviewOnly } = XM;

  const LABEL_COLORS = ['#5d7a6c', '#3b7dd8', '#d98b2b', '#c94f4f', '#8a63d2', '#2f9e8f', '#6c7a89', '#b85c9e'];
  const VIEW_ICONS = ['filter', 'layers', 'star', 'inbox', 'mail', 'paperclip', 'clock', 'shield', 'sparkles', 'folder'];
  const VIEW_SCOPES = [
    ['inbox', '收件箱（不含推广与稍后提醒）'],
    ['unread', '未读'],
    ['starred', '星标'],
    ['attachments', '有附件'],
    ['sent', '已发送'],
    ['archive', '归档'],
    ['junk', '垃圾邮件'],
    ['trash', '废纸篓'],
    ['snoozed', '稍后提醒'],
    ['all', '全部邮件（不含废纸篓）'],
  ];

  function labels() { return Array.isArray(S.labels) ? S.labels : []; }
  function views() { return Array.isArray(S.views) ? S.views : []; }

  function colorOptions(current) {
    const cur = String(current || LABEL_COLORS[0]).toLowerCase();
    let html = '';
    LABEL_COLORS.forEach((c) => {
      html += '<option value="' + c + '"' + (cur === c ? ' selected' : '') + '>' + c + '</option>';
    });
    if (cur && !LABEL_COLORS.includes(cur)) {
      html = '<option value="' + esc(cur) + '" selected>' + esc(cur) + '</option>' + html;
    }
    return html;
  }

  function colorSwatches(current) {
    const cur = String(current || LABEL_COLORS[0]).toLowerCase();
    return LABEL_COLORS.map((c) => '<button type="button" class="label-color-swatch' + (cur === c ? ' active' : '') + '" data-label-color="' + c + '" style="background:' + c + '" aria-label="颜色 ' + c + '" title="' + c + '"></button>').join('');
  }

  /* ---------- 概览同步 ---------- */
  function syncFromOverview(ov) {
    if (!ov) return;
    if (Array.isArray(ov.labels)) S.labels = ov.labels;
    if (Array.isArray(ov.views)) S.views = ov.views;
  }
  XM.syncLabelsFromOverview = syncFromOverview;

  async function refreshLabelsViews() {
    try {
      const lOn = organizeFeatureOn('labels');
      const vOn = organizeFeatureOn('views');
      const [l, v] = await Promise.all([
        lOn ? api('/api/labels') : Promise.resolve(null),
        vOn ? api('/api/views') : Promise.resolve(null),
      ]);
      const sig = (a) => JSON.stringify(a || []);
      const nextL = lOn ? ((l && l.labels) || []) : [];
      const nextV = vOn ? ((v && v.views) || []) : [];
      const changed = sig(nextL) !== sig(S.labels) || sig(nextV) !== sig(S.views);
      S.labels = nextL;
      S.views = nextV;
      if (changed) {
        if (XM.renderSidebar) XM.renderSidebar();
        if (S.settingsOpen && S.settingsTab === 'organize' && XM.renderSettings) XM.renderSettings();
      }
      return { labels: nextL, views: nextV };
    } catch (e) {
      if (S.settingsOpen && S.settingsTab === 'organize') {
        S.organizeError = e.message || '加载标签与视图失败';
        if (XM.renderSettings) XM.renderSettings();
      }
      return null;
    }
  }
  XM.refreshLabelsViews = refreshLabelsViews;

  /* ---------- 侧栏 ---------- */
  function labelSidebarHtml() {
    let html = '';
    const ls = organizeFeatureOn('labels') ? labels() : [];
    if (ls.length) {
      html += '<div class="side-section"><span>标签</span><button type="button" data-side-action="manage-labels" aria-label="管理标签" title="管理标签">' + I('sliders', 'ic-sm') + '</button></div>';
      html += '<nav class="side-nav side-nav-labels" aria-label="标签">';
      ls.forEach((l) => {
        const active = !S.viewId && Number(S.labelId) === Number(l.id);
        const n = Number(l.count) || 0;
        html += '<button type="button" class="side-item label-item' + (active ? ' active' : '') + '" data-side-action="label" data-id="' + l.id + '"' + (active ? ' aria-current="page"' : '') + ' title="标签：' + esc(l.name) + '">' +
          '<span class="label-dot" style="background:' + esc(l.color || '#5d7a6c') + '"></span>' +
          '<span class="label-name">' + esc(l.name) + '</span>' +
          '<span class="count' + (n ? '' : ' zero') + '">' + n + '</span></button>';
      });
      html += '</nav>';
    }
    const vs = organizeFeatureOn('views') ? views() : [];
    if (vs.length) {
      html += '<div class="side-section"><span>智能视图</span><button type="button" data-side-action="manage-views" aria-label="管理智能视图" title="管理智能视图">' + I('sliders', 'ic-sm') + '</button></div>';
      html += '<nav class="side-nav side-nav-views" aria-label="智能视图">';
      vs.forEach((v) => {
        const active = Number(S.viewId) === Number(v.id);
        html += '<button type="button" class="side-item view-item' + (active ? ' active' : '') + (v.valid === false ? ' invalid' : '') + '" data-side-action="saved-view" data-id="' + v.id + '"' + (active ? ' aria-current="page"' : '') + ' title="' + esc(v.valid === false ? '视图条件失效：引用的标签已被删除' : ('智能视图：' + v.name)) + '">' +
          I(v.valid === false ? 'alert-triangle' : (v.icon || 'filter')) +
          '<span class="view-name">' + esc(v.name) + '</span>' +
          (v.valid === false ? '<span class="view-invalid" aria-label="条件失效">!</span>' : '') +
          '</button>';
      });
      html += '</nav>';
    }
    return html;
  }
  XM.labelSidebarHtml = labelSidebarHtml;

  /* ---------- 标签展示 ---------- */
  function labelChipHtml(l, opts) {
    if (!organizeFeatureOn('labels')) return '';
    opts = opts || {};
    const color = esc(l.color || '#5d7a6c');
    return '<span class="label-chip' + (opts.cls ? ' ' + opts.cls : '') + '"><i style="background:' + color + '"></i><span>' + esc(l.name) + '</span>' +
      (opts.removable ? '<button type="button" data-reader-action="remove-label" data-label-id="' + l.id + '" aria-label="移除标签 ' + esc(l.name) + '" title="移除标签">' + I('x', 'ic-sm') + '</button>' : '') +
      '</span>';
  }

  function itemLabelsHtml(item) {
    if (!organizeFeatureOn('labels')) return '';
    const arr = (item && Array.isArray(item.labels)) ? item.labels : [];
    if (!arr.length) return '';
    return arr.slice(0, 2).map((l) => '<span class="row-label" title="标签：' + esc(l.name) + '"><i style="background:' + esc(l.color || '#5d7a6c') + '"></i>' + esc(l.name) + '</span>').join('') +
      (arr.length > 2 ? '<span class="row-label more" title="' + esc(arr.slice(2).map((l) => l.name).join('、')) + '">+' + (arr.length - 2) + '</span>' : '');
  }
  XM.itemLabelsHtml = itemLabelsHtml;

  function readerLabelsHtml(d) {
    if (!organizeFeatureOn('labels')) return '';
    const arr = (d && Array.isArray(d.labels)) ? d.labels : [];
    let html = '<div class="reader-labels" aria-label="邮件标签">';
    arr.forEach((l) => { html += labelChipHtml(l, { removable: true }); });
    html += '<button type="button" class="label-add-btn" data-reader-action="edit-labels">' + I('tag', 'ic-sm') + '<span>' + (arr.length ? '编辑标签' : '添加标签') + '</span></button></div>';
    return html;
  }
  XM.readerLabelsHtml = readerLabelsHtml;

  function updateReaderLabelDom(d) {
    const box = document.querySelector('#reader-pane .reader-labels');
    if (!box) {
      if (!organizeFeatureOn('labels') && typeof document !== 'undefined' && document.querySelectorAll) {
        document.querySelectorAll('#reader-pane .reader-labels').forEach((el) => { if (el.parentNode) el.parentNode.removeChild(el); });
      }
      return;
    }
    const tmp = document.createElement('div');
    tmp.innerHTML = readerLabelsHtml(d);
    if (tmp.firstElementChild) box.replaceWith(tmp.firstElementChild);
  }
  XM.updateReaderLabelDom = updateReaderLabelDom;

  /* ---------- 标签选择弹窗 ---------- */
  function openLabelPicker(ids, opts) {
    if (!organizeFeatureOn('labels')) return;
    opts = opts || {};
    ids = (ids || []).map(Number).filter((n) => !Number.isNaN(n));
    if (!ids.length) { toast('请先选择邮件', 'info', 2200); return; }
    const single = ids.length === 1;
    const detailLabels = single && S.detail && Number(S.detail.id) === ids[0] && Array.isArray(S.detail.labels) ? S.detail.labels : null;
    const initial = new Set((detailLabels || opts.initialLabels || []).map((l) => Number(l.id)));
    const draft = new Set(initial);
    let all = labels().map((l) => ({ id: Number(l.id), name: l.name, color: l.color }));
    let newColor = LABEL_COLORS[0];
    if (!all.length && S.labels === null) all = [];

    function listHtml() {
      if (!all.length) return '<p class="label-empty">还没有标签。在下方输入名称创建第一个标签。</p>';
      return all.map((l) => {
        const on = draft.has(Number(l.id));
        return '<label class="label-check' + (on ? ' on' : '') + '">' +
          '<input type="checkbox" data-label-check="' + l.id + '"' + (on ? ' checked' : '') + '>' +
          '<span class="label-dot" style="background:' + esc(l.color || '#5d7a6c') + '"></span>' +
          '<span>' + esc(l.name) + '</span>' +
          (on ? '<span class="label-check-mark">' + I('check', 'ic-sm') + '</span>' : '') +
          '</label>';
      }).join('');
    }

    const html = '<div class="modal-backdrop" data-label-modal-backdrop>' +
      '<div class="modal label-picker-modal" role="dialog" aria-modal="true" aria-labelledby="label-picker-title">' +
      '<div class="modal-head"><div><h3 id="label-picker-title">' + (single ? '编辑邮件标签' : '为 ' + ids.length + ' 封邮件添加标签') + '</h3>' +
      '<p class="sub">' + (single ? '勾选或取消标签，保存后立即生效。' : '勾选的标签会添加到所有选中的邮件。') + '</p></div>' +
      '<button type="button" class="modal-close" data-label-action="close" aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="modal-body label-picker-body">' +
      '<div class="label-check-list" id="label-picker-list">' + listHtml() + '</div>' +
      '<div class="label-create-row">' +
      '<input class="input" id="label-new-name" type="text" maxlength="40" placeholder="新建标签名称" autocomplete="off" aria-label="新建标签名称">' +
      '<div class="label-color-row" role="group" aria-label="标签颜色">' + colorSwatches(newColor) + '</div>' +
      '<button type="button" class="btn btn-secondary btn-sm" data-label-action="create">' + I('plus', 'ic-sm') + '新建并勾选</button>' +
      '</div>' +
      '<p class="form-error" id="label-picker-error" role="alert" hidden></p>' +
      '</div>' +
      '<div class="confirm-actions modal-foot-actions">' +
      '<button type="button" class="btn btn-secondary" data-label-action="cancel">取消</button>' +
      '<button type="button" class="btn btn-primary" data-label-action="save">' + I('check', 'ic-sm') + '保存</button>' +
      '</div></div></div>';
    openModal(html, 'labels');

    const root = document.querySelector('#modal-root .label-picker-modal');
    if (!root) return;
    const listEl = root.querySelector('#label-picker-list');
    const errEl = root.querySelector('#label-picker-error');
    const showErr = (msg) => { if (!errEl) return; errEl.textContent = msg || ''; errEl.hidden = !msg; };
    const rerenderList = () => { if (listEl) listEl.innerHTML = listHtml(); };

    root.addEventListener('click', async (e) => {
      if (e.target.closest('[data-label-action="close"], [data-label-action="cancel"]')) { closeModal(); return; }
      const sw = e.target.closest('[data-label-color]');
      if (sw) {
        newColor = sw.dataset.labelColor || LABEL_COLORS[0];
        root.querySelectorAll('[data-label-color]').forEach((b) => b.classList.toggle('active', b.dataset.labelColor === newColor));
        return;
      }
      if (e.target.closest('[data-label-action="create"]')) {
        const inp = root.querySelector('#label-new-name');
        const name = inp ? inp.value.trim() : '';
        if (!name) { showErr('请填写标签名称'); if (inp) inp.focus(); return; }
        showErr('');
        try {
          const created = await api('/api/labels', { method: 'POST', body: { name, color: newColor } });
          const item = { id: Number(created.id), name: created.name, color: created.color, count: 0, unread: 0 };
          all.push(item);
          all.sort((a, b) => a.name.localeCompare(b.name, 'zh-CN', { sensitivity: 'base' }));
          draft.add(item.id);
          S.labels = labels().some((l) => Number(l.id) === item.id) ? labels() : labels().concat([item]);
          if (inp) inp.value = '';
          markLocalChange();
          rerenderList();
          refreshOverviewOnly();
          toast('标签「' + item.name + '」已创建', 'success', 2000);
        } catch (ex) {
          if (ex.status !== 401) showErr(ex.message || '创建标签失败');
        }
        return;
      }
      if (e.target.closest('[data-label-action="save"]')) {
        const btn = e.target.closest('[data-label-action="save"]');
        if (btn && btn.disabled) return;
        const addIds = [];
        const removeIds = [];
        draft.forEach((id) => { if (!initial.has(id)) addIds.push(id); });
        initial.forEach((id) => { if (!draft.has(id)) removeIds.push(id); });
        if (!addIds.length && !removeIds.length) { closeModal(); return; }
        if (btn) btn.disabled = true;
        showErr('');
        try {
          markLocalChange();
          const targets = addIds.concat(removeIds);
          for (const lid of targets) {
            const action = addIds.includes(lid) ? 'add_label' : 'remove_label';
            await api('/api/messages/action', { method: 'POST', body: { ids, action, label_id: lid } });
          }
          // 更新本地详情中的标签，避免阅读器整页重绘
          if (single && S.detail && Number(S.detail.id) === ids[0]) {
            const cur = Array.isArray(S.detail.labels) ? S.detail.labels.slice() : [];
            const next = cur.filter((l) => !removeIds.includes(Number(l.id)));
            addIds.forEach((lid) => {
              const found = all.find((l) => Number(l.id) === lid);
              if (found && !next.some((l) => Number(l.id) === lid)) next.push({ id: found.id, name: found.name, color: found.color });
            });
            S.detail.labels = next;
            updateReaderLabelDom(S.detail);
          }
          closeModal();
          toast('标签已更新', 'success', 2000);
          const ov = await refreshOverviewOnly();
          if (ov) syncFromOverview(ov);
          if (opts.onDone) await opts.onDone();
        } catch (ex) {
          if (btn) btn.disabled = false;
          if (ex.status !== 401) showErr(ex.message || '更新标签失败');
        }
      }
    });
    root.addEventListener('change', (e) => {
      const cb = e.target.closest('[data-label-check]');
      if (!cb) return;
      const id = Number(cb.dataset.labelCheck);
      if (cb.checked) draft.add(id); else draft.delete(id);
      rerenderList();
    });
    root.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target && e.target.id === 'label-new-name') {
        e.preventDefault();
        const btn = root.querySelector('[data-label-action="create"]');
        if (btn) btn.click();
      }
    });
    const backdrop = root.closest('.modal-backdrop');
    if (backdrop) backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeModal(); });
  }
  XM.openLabelPicker = openLabelPicker;

  /* ---------- 保存 / 编辑智能视图 ---------- */
  function openViewModal(opts) {
    if (!organizeFeatureOn('views')) return;
    opts = opts || {};
    const view = opts.view || null;
    const filtersObj = opts.filters || (view && view.filters) || { filters: [], match: 'all' };
    const filterList = Array.isArray(filtersObj.filters) ? filtersObj.filters : [];
    const sort = (opts.sort || (view && view.sort) || filtersObj.sort || 'date');
    const scope = (opts.scope || (view && view.scope) || (S.view && S.view !== 'folder' ? S.view : 'inbox'));
    const groupBy = (view && view.group_by) || ((opts.threadsOverride != null ? opts.threadsOverride : XM.threadsEnabled()) ? 'thread' : 'message');
    const title = view ? '编辑智能视图' : '保存为智能视图';
    const filtersSummary = filterList.length
      ? (XM.filtersSummaryHtml ? XM.filtersSummaryHtml({ filters: filterList, match: filtersObj.match || 'all' }) : esc(filterList.length + ' 个筛选条件'))
      : '<span class="muted">没有额外筛选条件（仅保存范围与排序）</span>';
    const iconOpts = VIEW_ICONS.map((ic) => '<option value="' + ic + '"' + ((view && view.icon) === ic ? ' selected' : '') + '>' + ic + '</option>').join('');
    const scopeOpts = VIEW_SCOPES.map((s) => '<option value="' + s[0] + '"' + (scope === s[0] ? ' selected' : '') + '>' + esc(s[1]) + '</option>').join('');
    const html = '<div class="modal-backdrop" data-view-modal-backdrop>' +
      '<div class="modal view-modal" role="dialog" aria-modal="true" aria-labelledby="view-modal-title">' +
      '<div class="modal-head"><div><h3 id="view-modal-title">' + title + '</h3><p class="sub">视图会保存筛选条件、范围、排序与分组方式，并出现在侧栏「智能视图」。</p></div>' +
      '<button type="button" class="modal-close" data-view-action="close" aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="modal-body">' +
      '<div class="form-grid-2">' +
      '<label class="field-stack"><span>视图名称</span><input class="input" id="view-name" type="text" maxlength="60" placeholder="例如：待处理账单" value="' + esc(view ? view.name : '') + '" autocomplete="off"></label>' +
      '<label class="field-stack"><span>图标</span><select class="input" id="view-icon">' + iconOpts + '</select></label>' +
      '<label class="field-stack"><span>范围</span><select class="input" id="view-scope">' + scopeOpts + '</select></label>' +
      '<label class="field-stack"><span>分组方式</span><select class="input" id="view-group"><option value="thread"' + (groupBy === 'thread' ? ' selected' : '') + '>按会话聚合</option><option value="message"' + (groupBy === 'message' ? ' selected' : '') + '>按单封显示</option></select></label>' +
      '<label class="field-stack"><span>排序</span><select class="input" id="view-sort"><option value="date"' + (sort !== 'relevance' ? ' selected' : '') + '>按日期（最新在前）</option><option value="relevance"' + (sort === 'relevance' ? ' selected' : '') + '>按相关度（有搜索关键词时）</option></select></label>' +
      '</div>' +
      '<div class="view-filter-preview"><div class="field-stack"><span>筛选条件</span><div class="filter-chip-row">' + filtersSummary + '</div></div></div>' +
      '<p class="form-error" id="view-modal-error" role="alert" hidden></p>' +
      '</div>' +
      '<div class="confirm-actions modal-foot-actions">' +
      '<button type="button" class="btn btn-secondary" data-view-action="cancel">取消</button>' +
      '<button type="button" class="btn btn-primary" data-view-action="save">' + I('check', 'ic-sm') + (view ? '保存修改' : '创建视图') + '</button>' +
      '</div></div></div>';
    openModal(html, 'view');

    const root = document.querySelector('#modal-root .view-modal');
    if (!root) return;
    const errEl = root.querySelector('#view-modal-error');
    const showErr = (msg) => { if (!errEl) return; errEl.textContent = msg || ''; errEl.hidden = !msg; };
    let saved = false;
    const closeView = () => {
      closeModal();
      if (S.settingsOpen && S.settingsTab === 'organize' && XM.renderSettings) XM.renderSettings();
    };
    root.addEventListener('click', async (e) => {
      if (e.target.closest('[data-view-action="close"], [data-view-action="cancel"]')) { closeView(); return; }
      const btn = e.target.closest('[data-view-action="save"]');
      if (!btn) return;
      if (btn.disabled) return;
      const name = (root.querySelector('#view-name') || {}).value || '';
      const icon = (root.querySelector('#view-icon') || {}).value || 'filter';
      const scopeVal = (root.querySelector('#view-scope') || {}).value || 'inbox';
      const group = (root.querySelector('#view-group') || {}).value || 'thread';
      const sortVal = (root.querySelector('#view-sort') || {}).value || 'date';
      const trimmed = name.trim();
      if (!trimmed) { showErr('请填写视图名称'); const inp = root.querySelector('#view-name'); if (inp) inp.focus(); return; }
      showErr('');
      btn.disabled = true;
      try {
        markLocalChange();
        const payload = {
          name: trimmed, icon, scope: scopeVal, group_by: group, sort: sortVal,
          filters: { filters: filterList, match: filtersObj.match || 'all' },
        };
        const res = view
          ? await api('/api/views/' + view.id, { method: 'PATCH', body: payload })
          : await api('/api/views', { method: 'POST', body: payload });
        saved = true;
        closeModal();
        toast(view ? '视图已更新' : '视图「' + trimmed + '」已创建', 'success', 2200);
        const ov = await refreshOverviewOnly();
        if (ov) syncFromOverview(ov);
        if (S.settingsOpen && S.settingsTab === 'organize' && XM.renderSettings) XM.renderSettings();
        if (opts.openAfter && res && XM.applySavedView) {
          XM.applySavedView(res);
        } else if (opts.onSaved) {
          await opts.onSaved(res);
        }
      } catch (ex) {
        btn.disabled = false;
        if (ex.status !== 401) showErr(ex.message || '保存视图失败');
      }
    });
    root.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target && e.target.id === 'view-name') {
        e.preventDefault();
        const btn = root.querySelector('[data-view-action="save"]');
        if (btn) btn.click();
      }
    });
    const backdrop = root.closest('.modal-backdrop');
    if (backdrop) backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeView(); });
    if (!saved) {
      setTimeout(() => { const inp = root.querySelector('#view-name'); if (inp) { try { inp.focus(); inp.select(); } catch (e) { /* ignore */ } } }, 30);
    }
  }
  XM.openViewModal = openViewModal;

  /* ---------- 设置：标签与视图管理 ---------- */
  function scopeLabel(scope) {
    const found = VIEW_SCOPES.find((s) => s[0] === scope);
    return found ? found[1] : (scope || '—');
  }

  function renderOrganizePane() {
    const org = S.organize || (S.organize = { labelEditId: null });
    const ls = labels();
    const vs = views();
    let labelRows = '';
    if (!ls.length) {
      labelRows = '<p class="help org-empty">还没有标签。可以在上方创建，或在阅读邮件时通过「添加标签」快速创建。</p>';
    } else {
      ls.forEach((l) => {
        const editing = Number(org.labelEditId) === Number(l.id);
        if (editing) {
          labelRows += '<div class="org-item editing" data-label-id="' + l.id + '">' +
            '<span class="label-dot" style="background:' + esc(l.color || '#5d7a6c') + '"></span>' +
            '<input class="input org-inline-input" id="org-label-edit-name" type="text" maxlength="40" value="' + esc(l.name) + '" aria-label="标签名称">' +
            '<select class="input org-inline-select" id="org-label-edit-color" aria-label="标签颜色">' + colorOptions(l.color) + '</select>' +
            '<div class="org-item-actions">' +
            '<button type="button" class="btn btn-primary btn-sm" data-settings-action="org-label-save" data-id="' + l.id + '">' + I('check', 'ic-sm') + '保存</button>' +
            '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="org-label-cancel">取消</button>' +
            '</div></div>';
        } else {
          labelRows += '<div class="org-item" data-label-id="' + l.id + '">' +
            '<span class="label-dot" style="background:' + esc(l.color || '#5d7a6c') + '"></span>' +
            '<div class="org-item-main"><strong>' + esc(l.name) + '</strong><span>' + (Number(l.count) || 0) + ' 封' + ((Number(l.unread) || 0) ? (' · ' + l.unread + ' 未读') : '') + '</span></div>' +
            '<div class="org-item-actions">' +
            '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="org-label-edit" data-id="' + l.id + '">' + I('edit', 'ic-sm') + '编辑</button>' +
            '<button type="button" class="btn btn-danger-ghost btn-sm" data-settings-action="org-label-delete" data-id="' + l.id + '">' + I('trash', 'ic-sm') + '删除</button>' +
            '</div></div>';
        }
      });
    }
    let viewRows = '';
    if (!vs.length) {
      viewRows = '<p class="help org-empty">还没有智能视图。在邮件列表点击搜索框右侧的「筛选」设置条件后，可以「保存为视图」；这里也可以基于当前条件创建。</p>';
    } else {
      vs.forEach((v, idx) => {
        const summary = v.filters && Array.isArray(v.filters.filters) && v.filters.filters.length
          ? (XM.filtersSummaryHtml ? XM.filtersSummaryHtml(v.filters) : esc(v.filters.filters.length + ' 个条件'))
          : '<span class="muted">无额外条件</span>';
        const invalid = v.valid === false;
        viewRows += '<div class="org-item view-org-item' + (invalid ? ' invalid' : '') + '" data-view-id="' + v.id + '">' +
          '<span class="org-view-icon">' + I(invalid ? 'alert-triangle' : (v.icon || 'filter'), 'ic-sm') + '</span>' +
          '<div class="org-item-main"><div class="org-view-title"><strong>' + esc(v.name) + '</strong>' +
          (invalid ? '<span class="pill-status err">条件失效</span>' : '') +
          '<span class="pill-status">' + esc(scopeLabel(v.scope)) + '</span>' +
          '<span class="pill-status">' + (v.group_by === 'thread' ? '会话聚合' : '单封显示') + '</span>' +
          '<span class="pill-status">' + (v.sort === 'relevance' ? '相关度' : '日期') + '</span></div>' +
          '<div class="org-view-filters filter-chip-row">' + summary + '</div>' +
          (invalid ? '<div class="org-view-warn">引用的标签 ' + esc((v.missing_labels || []).map((id) => '#' + id).join('、')) + ' 已删除，请编辑筛选条件或删除此视图。</div>' : '') +
          '</div>' +
          '<div class="org-item-actions">' +
          '<button type="button" class="icon-btn org-move" data-settings-action="org-view-up" data-id="' + v.id + '" aria-label="上移" title="上移"' + (idx === 0 ? ' disabled' : '') + '>' + I('chevron-up', 'ic-sm') + '</button>' +
          '<button type="button" class="icon-btn org-move" data-settings-action="org-view-down" data-id="' + v.id + '" aria-label="下移" title="下移"' + (idx === vs.length - 1 ? ' disabled' : '') + '>' + I('chevron-down', 'ic-sm') + '</button>' +
          '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="org-view-edit" data-id="' + v.id + '">' + I('edit', 'ic-sm') + '编辑</button>' +
          '<button type="button" class="btn btn-danger-ghost btn-sm" data-settings-action="org-view-delete" data-id="' + v.id + '">' + I('trash', 'ic-sm') + '删除</button>' +
          '</div></div>';
      });
    }
    const lOn = organizeFeatureOn('labels');
    const vOn = organizeFeatureOn('views');
    const title = lOn && vOn ? '标签与智能视图' : (lOn ? '标签' : '智能视图');
    return '<div class="settings-pane">' +
      '<div class="settings-head-row"><div><h4>' + title + '</h4></div></div>' +
      (lOn && vOn ? '<p class="lead">标签是保存在本机的标记，不会改写邮箱服务商的分类；智能视图保存一组筛选条件，打开时实时查询，不会复制邮件。</p>' : '') +
      (S.organizeError ? '<div class="callout error" style="margin-bottom:10px">' + I('alert-circle') + '<div>' + esc(S.organizeError) + '</div></div>' : '') +
      (lOn ?
        '<section class="org-section"><div class="org-section-head"><h5>' + I('tag', 'ic-sm') + ' 标签</h5><span class="help">最多 100 个</span></div>' +
        '<div class="org-create-row">' +
        '<input class="input" id="org-label-name" type="text" maxlength="40" placeholder="新标签名称，例如：待跟进" autocomplete="off" aria-label="新标签名称">' +
        '<select class="input org-color-select" id="org-label-color" aria-label="标签颜色">' + colorOptions(LABEL_COLORS[0]) + '</select>' +
        '<button type="button" class="btn btn-primary btn-sm" data-settings-action="org-label-create">' + I('plus', 'ic-sm') + '添加标签</button>' +
        '</div><div class="org-list">' + labelRows + '</div></section>' : '') +
      (vOn ?
        '<section class="org-section"><div class="org-section-head"><h5>' + I('layers', 'ic-sm') + ' 智能视图</h5>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="org-view-new">' + I('plus', 'ic-sm') + '新建视图</button></div>' +
        '<div class="org-list">' + viewRows + '</div></section>' : '') +
      '</div>';
  }
  XM.renderOrganizePane = renderOrganizePane;

  async function handleOrganizeAction(btn) {
    const action = btn.dataset.settingsAction;
    if (action && action.indexOf('org-label-') === 0 && !organizeFeatureOn('labels')) return;
    if (action && action.indexOf('org-view-') === 0 && !organizeFeatureOn('views')) return;
    const id = Number(btn.dataset.id || 0);
    const org = S.organize || (S.organize = { labelEditId: null });
    S.organizeError = '';
    if (action === 'org-label-create') {
      const inp = $id('org-label-name');
      const col = $id('org-label-color');
      const name = inp ? inp.value.trim() : '';
      if (!name) { toast('请填写标签名称', 'info', 2200); if (inp) inp.focus(); return; }
      btn.disabled = true;
      try {
        markLocalChange();
        const created = await api('/api/labels', { method: 'POST', body: { name, color: col ? col.value : LABEL_COLORS[0] } });
        toast('标签「' + created.name + '」已创建', 'success', 2200);
        await refreshOverviewOnly();
        if (XM.renderSettings) XM.renderSettings();
      } catch (e) {
        btn.disabled = false;
        if (e.status !== 401) { S.organizeError = e.message || '创建标签失败'; if (XM.renderSettings) XM.renderSettings(); }
      }
      return;
    }
    if (action === 'org-label-edit') { org.labelEditId = id; if (XM.renderSettings) XM.renderSettings(); return; }
    if (action === 'org-label-cancel') { org.labelEditId = null; if (XM.renderSettings) XM.renderSettings(); return; }
    if (action === 'org-label-save') {
      const inp = $id('org-label-edit-name');
      const col = $id('org-label-edit-color');
      const name = inp ? inp.value.trim() : '';
      if (!name) { toast('请填写标签名称', 'info', 2200); if (inp) inp.focus(); return; }
      btn.disabled = true;
      try {
        markLocalChange();
        await api('/api/labels/' + id, { method: 'PATCH', body: { name, color: col ? col.value : undefined } });
        org.labelEditId = null;
        toast('标签已更新', 'success', 2000);
        await refreshOverviewOnly();
        if (XM.renderSettings) XM.renderSettings();
      } catch (e) {
        btn.disabled = false;
        if (e.status !== 401) { S.organizeError = e.message || '更新标签失败'; if (XM.renderSettings) XM.renderSettings(); }
      }
      return;
    }
    if (action === 'org-label-delete') {
      const label = labels().find((l) => Number(l.id) === id);
      const ok = await confirmDialog({
        title: '删除标签？',
        message: '将删除标签「' + ((label && label.name) || '') + '」以及它与所有邮件的关联，邮件本身不会被删除。引用此标签的智能视图会显示「条件失效」。',
        confirmText: '删除标签',
        danger: true,
      });
      if (!ok) return;
      btn.disabled = true;
      try {
        markLocalChange();
        await api('/api/labels/' + id, { method: 'DELETE' });
        if (Number(S.labelId) === id) {
          S.labelId = null;
          if (S.filters && S.filters.length === 1 && S.filters[0].field === 'label') S.filters = [];
        }
        if (org.labelEditId === id) org.labelEditId = null;
        toast('标签已删除', 'success', 2000);
        await refreshOverviewOnly();
        if (XM.renderSettings) XM.renderSettings();
        if (XM.refreshLoaded) XM.refreshLoaded();
      } catch (e) {
        btn.disabled = false;
        if (e.status !== 401) { S.organizeError = e.message || '删除标签失败'; if (XM.renderSettings) XM.renderSettings(); }
      }
      return;
    }
    if (action === 'org-view-new') {
      const filters = { filters: (S.filters || []).slice(), match: S.filterMatch || 'all' };
      openViewModal({ view: null, filters, scope: (S.view && S.view !== 'folder' ? S.view : 'inbox'), sort: S.filterSort, onSaved: () => { if (XM.renderSettings) XM.renderSettings(); } });
      return;
    }
    if (action === 'org-view-edit') {
      const view = views().find((v) => Number(v.id) === id);
      if (!view) return;
      openViewModal({ view, filters: view.filters, onSaved: () => { if (XM.renderSettings) XM.renderSettings(); } });
      return;
    }
    if (action === 'org-view-delete') {
      const view = views().find((v) => Number(v.id) === id);
      const ok = await confirmDialog({
        title: '删除智能视图？',
        message: '将删除视图「' + ((view && view.name) || '') + '」，不会删除任何邮件。',
        confirmText: '删除视图',
        danger: true,
      });
      if (!ok) return;
      btn.disabled = true;
      try {
        markLocalChange();
        await api('/api/views/' + id, { method: 'DELETE' });
        if (Number(S.viewId) === id) {
          S.viewId = null;
          S.threadsOverride = null;
        }
        toast('视图已删除', 'success', 2000);
        await refreshOverviewOnly();
        if (XM.renderSettings) XM.renderSettings();
      } catch (e) {
        btn.disabled = false;
        if (e.status !== 401) { S.organizeError = e.message || '删除视图失败'; if (XM.renderSettings) XM.renderSettings(); }
      }
      return;
    }
    if (action === 'org-view-up' || action === 'org-view-down') {
      const list = views().slice();
      const idx = list.findIndex((v) => Number(v.id) === id);
      const swap = action === 'org-view-up' ? idx - 1 : idx + 1;
      if (idx < 0 || swap < 0 || swap >= list.length) return;
      const tmp = list[idx]; list[idx] = list[swap]; list[swap] = tmp;
      btn.disabled = true;
      try {
        markLocalChange();
        const res = await api('/api/views/reorder', { method: 'POST', body: { ids: list.map((v) => v.id) } });
        S.views = (res && res.views) || list;
        if (XM.renderSidebar) XM.renderSidebar();
        if (XM.renderSettings) XM.renderSettings();
      } catch (e) {
        btn.disabled = false;
        if (e.status !== 401) toast(e.message || '调整顺序失败', 'error', 3500);
      }
    }
  }
  XM.handleOrganizeAction = handleOrganizeAction;

  function organizeFeatureOn(key) {
    return !XM.featureEnabled || XM.featureEnabled(key);
  }

  if (XM.settingsTabs && typeof XM.settingsTabs.register === 'function') {
    XM.settingsTabs.register({
      key: 'organize',
      label: '标签与视图',
      icon: 'tag',
      order: 30,
      feature: '',
      visible: () => organizeFeatureOn('labels') || organizeFeatureOn('views'),
      render: () => renderOrganizePane(),
      load: () => {
        if (!organizeFeatureOn('labels') && !organizeFeatureOn('views')) return null;
        return refreshLabelsViews();
      },
      onAction: (action, btn) => {
        if (typeof action === 'string' && action.indexOf('org-') === 0) {
          if (action.indexOf('org-label-') === 0 && !organizeFeatureOn('labels')) return true;
          if (action.indexOf('org-view-') === 0 && !organizeFeatureOn('views')) return true;
          handleOrganizeAction(btn);
          return true;
        }
        return false;
      },
    });
  }

  if (XM.events && typeof XM.events.on === 'function') {
    XM.events.on('sse:labels', () => { if (organizeFeatureOn('labels')) refreshLabelsViews(); });
    XM.events.on('sse:views', () => { if (organizeFeatureOn('views')) refreshLabelsViews(); });
    XM.events.on('capabilities:changed', () => {
      if (!organizeFeatureOn('labels')) S.labels = [];
      if (!organizeFeatureOn('views')) S.views = [];
      if (S.labelId && !organizeFeatureOn('labels')) S.labelId = null;
      if (S.viewId && !organizeFeatureOn('views')) S.viewId = null;
      if (XM.renderSidebar) XM.renderSidebar();
      if (S.settingsOpen && S.settingsTab === 'organize' && (organizeFeatureOn('labels') || organizeFeatureOn('views'))) {
        refreshLabelsViews();
      }
    });
  }
})();
