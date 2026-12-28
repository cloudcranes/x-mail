/* X-Mail · 高级筛选与统一查询参数（B1） */
(function () {
  'use strict';

  const XM = window.XM;
  const { S, I, esc, $id, toast } = XM;

  const MAX_FILTERS = 12;
  const VALID_SCOPES = ['inbox', 'unread', 'starred', 'attachments', 'sent', 'archive', 'junk', 'trash', 'snoozed', 'all'];

  const FIELD_DEFS = [
    { key: 'from', label: '发件人', type: 'text', ops: ['contains', 'equals', 'not_contains', 'not_equals'], placeholder: '例如 alice@example.com 或姓名' },
    { key: 'to', label: '收件人', type: 'text', ops: ['contains', 'equals', 'not_contains', 'not_equals'], placeholder: '例如 bob@example.com' },
    { key: 'subject', label: '主题', type: 'text', ops: ['contains', 'equals', 'not_contains', 'not_equals'], placeholder: '主题中的文字' },
    { key: 'body', label: '正文', type: 'text', ops: ['contains', 'equals', 'not_contains', 'not_equals'], placeholder: '正文纯文本中的文字' },
    { key: 'text', label: '全文', type: 'text', ops: ['contains', 'not_contains'], placeholder: '主题、地址与正文' },
    { key: 'date', label: '日期', type: 'date', ops: ['gte', 'lte', 'eq', 'gt', 'lt'] },
    { key: 'size', label: '大小', type: 'size', ops: ['gte', 'lte', 'eq', 'gt', 'lt'] },
    { key: 'has_attachment', label: '附件', type: 'bool', ops: ['eq'] },
    { key: 'seen', label: '已读状态', type: 'bool', ops: ['eq'] },
    { key: 'flagged', label: '星标', type: 'bool', ops: ['eq'] },
    { key: 'account_id', label: '账户', type: 'account', ops: ['eq', 'in'] },
    { key: 'folder', label: '文件夹', type: 'folder', ops: ['eq', 'in', 'not_equals'] },
    { key: 'folder_role', label: '文件夹角色', type: 'role', ops: ['eq', 'in', 'not_equals'] },
    { key: 'category', label: '分类', type: 'category', ops: ['eq', 'in', 'not_equals'] },
    { key: 'label', label: '标签', type: 'label', ops: ['eq', 'in', 'not_in'] },
  ];
  const FIELD_BY_KEY = {};
  FIELD_DEFS.forEach((d) => { FIELD_BY_KEY[d.key] = d; });

  const ROLE_LABELS = {
    inbox: '收件箱', sent: '已发送', archive: '归档', junk: '垃圾邮件', trash: '废纸篓', custom: '自定义文件夹',
  };
  const CAT_LABELS = { sent: '已发送', archive: '归档', junk: '垃圾邮件', trash: '废纸篓' };
  const OP_LABELS = {
    contains: '包含', equals: '等于', not_contains: '不含', not_equals: '不等于',
    eq: '等于', gte: '大于等于', lte: '小于等于', gt: '大于', lt: '小于',
    in: '属于任一', not_in: '不属于任一',
  };

  function pad2(n) { return String(n).padStart(2, '0'); }
  function fieldDef(field) { return FIELD_BY_KEY[field] || null; }
  function typeOf(field) { const d = fieldDef(field); return d ? d.type : 'text'; }

  function opLabel(field, op) {
    const type = typeOf(field);
    if (type === 'date') {
      return { gte: '不早于', lte: '不晚于', gt: '晚于', lt: '早于', eq: '等于' }[op] || OP_LABELS[op] || op;
    }
    if (type === 'size') {
      return { gte: '不小于', lte: '不大于', gt: '大于', lt: '小于', eq: '等于' }[op] || OP_LABELS[op] || op;
    }
    return OP_LABELS[op] || op;
  }

  function accountName(id) {
    const acc = (S.overview.accounts || []).find((a) => Number(a.id) === Number(id));
    if (!acc) return '已删除账户 #' + id;
    return acc.display_name || acc.email || ('账户 #' + id);
  }
  function labelName(id) {
    const found = (S.labels || []).find((l) => Number(l.id) === Number(id));
    return found ? found.name : ('已删除标签 #' + id);
  }
  function categoryLabel(key) {
    if (XM.CAT_MAP && XM.CAT_MAP[key]) return XM.CAT_MAP[key].label;
    return CAT_LABELS[key] || key;
  }

  function fmtLocalInput(ts) {
    if (ts === '' || ts == null) return '';
    let d;
    const s = String(ts).trim();
    if (!s) return '';
    if (/^-?\d+(\.\d+)?$/.test(s)) d = new Date(Number(s) * 1000);
    else d = new Date(s);
    if (!d || isNaN(d.getTime())) return '';
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + 'T' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  function fmtDateDisplay(ts) {
    let d;
    if (typeof ts === 'number' || (typeof ts === 'string' && /^-?\d+(\.\d+)?$/.test(ts.trim()))) d = new Date(Number(ts) * 1000);
    else d = new Date(ts);
    if (!d || isNaN(d.getTime())) return String(ts || '');
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }

  function isListOp(field, op) {
    const type = typeOf(field);
    if (type === 'folder') return op === 'in';
    if (type === 'account' || type === 'label' || type === 'role' || type === 'category') {
      return op === 'in' || op === 'not_in';
    }
    return false;
  }

  function labelOptionsWithDeleted(value) {
    const list = (S.labels || []).map((l) => ({ id: Number(l.id), name: l.name, deleted: false }));
    const known = new Set(list.map((l) => l.id));
    const vals = Array.isArray(value) ? value : (value == null || value === '' ? [] : [value]);
    vals.forEach((raw) => {
      const id = Number(raw);
      if (!Number.isNaN(id) && !known.has(id)) {
        known.add(id);
        list.push({ id, name: '已删除标签 #' + id, deleted: true });
      }
    });
    return list;
  }

  function checkboxListHtml(name, options, selectedVals) {
    if (!options.length) return '<span class="filter-novalue">暂无可选项</span><input type="hidden" class="f-value" value="">';
    const sel = new Set((Array.isArray(selectedVals) ? selectedVals : (selectedVals == null || selectedVals === '' ? [] : [selectedVals])).map(String));
    return '<div class="filter-check-list" role="group" aria-label="' + esc(name) + '">' + options.map((o) => {
      const on = sel.has(String(o.value));
      return '<label class="filter-check' + (o.deleted ? ' deleted' : '') + '"><input type="checkbox" class="f-value f-check" value="' + esc(o.value) + '"' + (on ? ' checked' : '') + '><span>' + esc(o.label) + '</span></label>';
    }).join('') + '</div>';
  }

  function valueControlHtml(field, op, value) {
    const def = fieldDef(field);
    const type = def ? def.type : 'text';
    if (type === 'text') {
      return '<input class="input f-value" type="text" maxlength="200" autocomplete="off" value="' + esc(value == null ? '' : value) + '" placeholder="' + esc((def && def.placeholder) || '筛选值') + '" aria-label="筛选值">';
    }
    if (type === 'date') {
      return '<input class="input f-value" type="datetime-local" step="60" value="' + esc(fmtLocalInput(value)) + '" aria-label="日期时间">';
    }
    if (type === 'size') {
      let kb = '';
      if (value !== '' && value != null) {
        const n = Number(value);
        if (!Number.isNaN(n)) kb = String(Math.round(n / 1024 * 100) / 100);
      }
      return '<div class="filter-size-wrap"><input class="input f-value" type="number" min="0" step="any" inputmode="decimal" value="' + esc(kb) + '" placeholder="例如 512" aria-label="大小（KB）"><span class="filter-unit">KB</span></div>';
    }
    if (type === 'bool') {
      let on = true;
      if (typeof value === 'string') on = !['0', 'false', 'no', 'off', ''].includes(value.toLowerCase());
      else if (value === 0 || value === false) on = false;
      return '<select class="input f-value" aria-label="布尔值"><option value="true"' + (on ? ' selected' : '') + '>是</option><option value="false"' + (!on ? ' selected' : '') + '>否</option></select>';
    }
    if (type === 'account') {
      const accounts = S.overview.accounts || [];
      if (isListOp(field, op)) {
        return checkboxListHtml('选择账户', accounts.map((a) => ({ value: String(a.id), label: a.display_name || a.email })), value);
      }
      const cur = Array.isArray(value) ? String(value[0] || '') : String(value == null ? '' : value);
      let html = '<select class="input f-value" aria-label="选择账户"><option value="">选择账户…</option>';
      accounts.forEach((a) => { html += '<option value="' + a.id + '"' + (cur === String(a.id) ? ' selected' : '') + '>' + esc(a.display_name || a.email) + '</option>'; });
      if (cur && !accounts.some((a) => String(a.id) === cur)) html += '<option value="' + esc(cur) + '" selected>已删除账户 #' + esc(cur) + '</option>';
      return html + '</select>';
    }
    if (type === 'label') {
      const opts = labelOptionsWithDeleted(value);
      if (isListOp(field, op)) {
        if (!opts.length) return '<span class="filter-novalue">还没有标签，请先创建标签</span><input type="hidden" class="f-value" value="">';
        return checkboxListHtml('选择标签', opts.map((l) => ({ value: String(l.id), label: l.name, deleted: l.deleted })), value);
      }
      const cur = Array.isArray(value) ? String(value[0] || '') : String(value == null ? '' : value);
      if (!opts.length) return '<span class="filter-novalue">还没有标签，请先创建标签</span><input type="hidden" class="f-value" value="">';
      let html = '<select class="input f-value" aria-label="选择标签"><option value="">选择标签…</option>';
      opts.forEach((l) => { html += '<option value="' + l.id + '"' + (cur === String(l.id) ? ' selected' : '') + '>' + esc(l.name) + '</option>'; });
      return html + '</select>';
    }
    if (type === 'folder') {
      if (op === 'in') {
        const text = Array.isArray(value) ? value.join(', ') : String(value == null ? '' : value);
        return '<input class="input f-value" type="text" maxlength="400" autocomplete="off" value="' + esc(text) + '" placeholder="多个文件夹用逗号分隔，例如 INBOX, 工作" aria-label="文件夹列表">';
      }
      return '<input class="input f-value" type="text" maxlength="255" autocomplete="off" value="' + esc(value == null ? '' : value) + '" placeholder="完整文件夹名，例如 INBOX" aria-label="文件夹名">';
    }
    if (type === 'role') {
      const opts = Object.keys(ROLE_LABELS).map((k) => ({ value: k, label: ROLE_LABELS[k] }));
      if (isListOp(field, op)) return checkboxListHtml('选择文件夹角色', opts, value);
      const cur = String(value == null ? '' : value);
      return '<select class="input f-value" aria-label="选择文件夹角色"><option value="">选择角色…</option>' + opts.map((o) => '<option value="' + o.value + '"' + (cur === o.value ? ' selected' : '') + '>' + esc(o.label) + '</option>').join('') + '</select>';
    }
    if (type === 'category') {
      const keys = (XM.CATS || []).map((c) => c.key).concat(['sent']);
      const opts = keys.map((k) => ({ value: k, label: categoryLabel(k) }));
      if (isListOp(field, op)) return checkboxListHtml('选择分类', opts, value);
      const cur = String(value == null ? '' : value);
      return '<select class="input f-value" aria-label="选择分类"><option value="">选择分类…</option>' + opts.map((o) => '<option value="' + o.value + '"' + (cur === o.value ? ' selected' : '') + '>' + esc(o.label) + '</option>').join('') + '</select>';
    }
    return '<input class="input f-value" type="text" value="' + esc(value == null ? '' : value) + '" aria-label="筛选值">';
  }

  function fieldOptionsHtml(current) {
    return FIELD_DEFS.filter((d) => d.key !== 'label' || !XM.featureEnabled || XM.featureEnabled('labels')).map((d) => '<option value="' + d.key + '"' + (d.key === current ? ' selected' : '') + '>' + esc(d.label) + '</option>').join('');
  }
  function opOptionsHtml(field, current) {
    const def = fieldDef(field);
    const ops = def ? def.ops : ['contains'];
    const op = ops.includes(current) ? current : ops[0];
    return ops.map((o) => '<option value="' + o + '"' + (o === op ? ' selected' : '') + '>' + esc(opLabel(field, o)) + '</option>').join('');
  }

  function condRowHtml(f, idx) {
    const field = f && fieldDef(f.field) ? f.field : 'subject';
    const def = fieldDef(field);
    const op = f && def.ops.includes(f.op) ? f.op : def.ops[0];
    const value = f ? f.value : defaultInputValue(field, op);
    return '<div class="filter-cond-row" data-idx="' + idx + '" data-field="' + esc(field) + '" data-op="' + esc(op) + '">' +
      '<select class="input f-field" aria-label="筛选字段">' + fieldOptionsHtml(field) + '</select>' +
      '<select class="input f-op" aria-label="筛选操作">' + opOptionsHtml(field, op) + '</select>' +
      '<div class="f-value-wrap">' + valueControlHtml(field, op, value) + '</div>' +
      '<button type="button" class="icon-btn filter-row-del" data-filter-action="remove" aria-label="删除此条件" title="删除此条件">' + I('x', 'ic-sm') + '</button>' +
      '</div>';
  }

  function defaultInputValue(field, op) {
    const type = typeOf(field);
    if (type === 'bool') return true;
    if (isListOp(field, op)) return [];
    return '';
  }

  function readRawValue(row, field, op) {
    const def = fieldDef(field);
    const type = def ? def.type : 'text';
    const wrap = row.querySelector('.f-value-wrap');
    if (!wrap) return '';
    if (isListOp(field, op)) {
      if (type === 'folder') {
        const inp = wrap.querySelector('.f-value');
        return inp ? inp.value : '';
      }
      return Array.from(wrap.querySelectorAll('.f-check:checked')).map((el) => el.value);
    }
    const el = wrap.querySelector('.f-value');
    return el ? el.value : '';
  }

  function coerceInputValue(oldField, oldOp, raw, newField, newOp) {
    const oldType = typeOf(oldField);
    const newType = typeOf(newField);
    if (oldType === newType) {
      if (newType === 'text' || newType === 'folder') return raw || '';
      if (newType === 'date' || newType === 'size') return raw || '';
      if (newType === 'bool') return raw === 'false' ? false : true;
      if (newType === 'account' || newType === 'label' || newType === 'role' || newType === 'category') {
        const oldList = isListOp(oldField, oldOp);
        const newList = isListOp(newField, newOp);
        if (oldList && newList) return Array.isArray(raw) ? raw : [];
        if (!oldList && newList) return raw ? [raw] : [];
        if (oldList && !newList) return Array.isArray(raw) ? (raw[0] || '') : (raw || '');
        return Array.isArray(raw) ? (raw[0] || '') : (raw || '');
      }
    }
    return defaultInputValue(newField, newOp);
  }

  function panelRowsHtml() {
    const list = Array.isArray(S.filters) ? S.filters : [];
    if (!list.length) return '';
    return list.map((f, i) => condRowHtml(f, i)).join('');
  }

  function renderFilterPanel() {
    const panel = $id('filter-panel');
    if (!panel) return;
    const hasFilters = Array.isArray(S.filters) && S.filters.length > 0;
    panel.innerHTML = '<div class="filter-panel-head"><div class="filter-panel-title">' + I('sliders', 'ic-sm') + '<strong>高级筛选</strong><span class="help">最多 ' + MAX_FILTERS + ' 个条件，可保存为智能视图</span></div>' +
      '<button type="button" class="icon-btn" data-filter-action="close" aria-label="关闭高级筛选" title="关闭">' + I('x', 'ic-sm') + '</button></div>' +
      '<div class="filter-cond-list" id="filter-cond-list">' + panelRowsHtml() +
      '<p class="filter-empty-hint" id="filter-empty-hint"' + (hasFilters ? ' hidden' : '') + '>还没有筛选条件，点击下方「添加条件」开始组合发件人、日期、标签等条件。</p></div>' +
      '<button type="button" class="btn btn-ghost btn-sm filter-add-btn" data-filter-action="add">' + I('plus', 'ic-sm') + '添加条件</button>' +
      '<div class="filter-panel-opts">' +
      '<label class="field-stack"><span>条件匹配</span><select class="input input-sm" id="filter-match"><option value="all"' + (S.filterMatch !== 'any' ? ' selected' : '') + '>全部满足（AND）</option><option value="any"' + (S.filterMatch === 'any' ? ' selected' : '') + '>任一满足（OR）</option></select></label>' +
      '<label class="field-stack"><span>结果排序</span><select class="input input-sm" id="filter-sort"><option value="date"' + (S.filterSort !== 'relevance' ? ' selected' : '') + '>按日期（最新在前）</option><option value="relevance"' + (S.filterSort === 'relevance' ? ' selected' : '') + '>按相关度（有搜索词时）</option></select></label>' +
      '</div>' +
      '<p class="form-error filter-error" id="filter-error" role="alert"' + (S.filterError ? '' : ' hidden') + '>' + esc(S.filterError || '') + '</p>' +
      '<div class="filter-panel-actions">' +
      '<div class="filter-action-group">' +
      '<button type="button" class="btn btn-ghost btn-sm" data-filter-action="clear">' + I('trash', 'ic-sm') + '清除条件</button>' +
      (!XM.featureEnabled || XM.featureEnabled('views') ? '<button type="button" class="btn btn-secondary btn-sm" data-filter-action="save-view">' + I('layers', 'ic-sm') + '保存为视图</button>' : '') +
      '</div>' +
      '<div class="filter-action-group filter-action-group-end">' +
      '<button type="button" class="btn btn-ghost btn-sm" data-filter-action="close">取消</button>' +
      '<button type="button" class="btn btn-primary btn-sm" data-filter-action="apply">' + I('check', 'ic-sm') + '应用筛选</button>' +
      '</div>' +
      '</div>';
    panel.hidden = false;
    S.filterPanelOpen = true;
    S.filterError = '';
    updateFilterButton();
  }

  function openFilterPanel() {
    S.filterPanelOpen = true;
    S.filterError = '';
    if (XM.expandListHeader) XM.expandListHeader();
    renderFilterPanel();
    const first = document.querySelector('#filter-panel .filter-cond-row .f-value');
    if (first && first.focus) setTimeout(() => { try { first.focus(); } catch (e) { /* ignore */ } }, 20);
  }

  function closeFilterPanel() {
    const panel = $id('filter-panel');
    if (panel) { panel.hidden = true; panel.innerHTML = ''; }
    S.filterPanelOpen = false;
    S.filterError = '';
    updateFilterButton();
  }
  XM.closeFilterPanel = closeFilterPanel;

  function toggleFilterPanel() {
    if (S.filterPanelOpen) closeFilterPanel();
    else openFilterPanel();
  }
  XM.toggleFilterPanel = toggleFilterPanel;

  function updateFilterButton() {
    const btn = $id('search-filter-btn');
    if (!btn) return;
    btn.setAttribute('aria-expanded', S.filterPanelOpen ? 'true' : 'false');
    const n = (S.filters || []).length;
    let badge = btn.querySelector('.filter-count');
    if (!badge) {
      badge = document.createElement('span');
      badge.className = 'filter-count';
      btn.appendChild(badge);
    }
    badge.textContent = n > 0 ? String(n) : '';
    badge.hidden = n <= 0;
    btn.classList.toggle('active', n > 0 || S.filterSort === 'relevance');
    btn.title = n > 0 ? ('高级筛选（已启用 ' + n + ' 个条件）') : '高级筛选';
    btn.setAttribute('aria-label', n > 0 ? ('高级筛选，已启用 ' + n + ' 个条件') : '高级筛选');
  }
  XM.renderFilterUi = function () {
    updateFilterButton();
  };

  function showPanelError(msg) {
    S.filterError = msg || '';
    const el = document.querySelector('#filter-panel #filter-error');
    if (el) {
      el.textContent = S.filterError;
      el.hidden = !S.filterError;
    }
  }

  function readRow(row) {
    const field = row.querySelector('.f-field').value;
    const op = row.querySelector('.f-op').value;
    const def = fieldDef(field);
    if (!def) return { error: '不支持的筛选字段' };
    const type = def.type;
    const wrap = row.querySelector('.f-value-wrap');
    if (type === 'text') {
      const el = wrap.querySelector('.f-value');
      const val = el ? el.value.trim() : '';
      if (!val) return { error: '「' + def.label + '」的值不能为空' };
      if (val.length > 200) return { error: '「' + def.label + '」的值不能超过 200 个字符' };
      return { filter: { field, op, value: val } };
    }
    if (type === 'date') {
      const el = wrap.querySelector('.f-value');
      const val = el ? el.value : '';
      if (!val) return { error: '请选择日期与时间' };
      const d = new Date(val);
      if (isNaN(d.getTime())) return { error: '日期时间格式无效' };
      return { filter: { field, op, value: Math.floor(d.getTime() / 1000) } };
    }
    if (type === 'size') {
      const el = wrap.querySelector('.f-value');
      const raw = el ? el.value.trim() : '';
      if (raw === '') return { error: '请填写大小' };
      const num = Number(raw);
      if (!Number.isFinite(num) || num < 0) return { error: '大小必须是不小于 0 的数字' };
      return { filter: { field, op, value: Math.round(num * 1024) } };
    }
    if (type === 'bool') {
      const el = wrap.querySelector('.f-value');
      return { filter: { field, op, value: el ? el.value === 'true' : true } };
    }
    if (type === 'folder') {
      const el = wrap.querySelector('.f-value');
      const raw = el ? el.value.trim() : '';
      if (op === 'in') {
        const parts = raw.split(/[,，]/).map((s) => s.trim()).filter(Boolean);
        if (!parts.length) return { error: '请填写至少一个文件夹名' };
        if (parts.length > 50) return { error: '文件夹条件最多 50 个' };
        if (parts.some((p) => p.length > 255)) return { error: '文件夹名过长' };
        return { filter: { field, op, value: parts } };
      }
      if (!raw) return { error: '请填写文件夹名' };
      if (raw.length > 255) return { error: '文件夹名过长' };
      return { filter: { field, op, value: raw } };
    }
    if (type === 'account' || type === 'label' || type === 'role' || type === 'category') {
      if (isListOp(field, op)) {
        const vals = Array.from(wrap.querySelectorAll('.f-check:checked')).map((el) => el.value);
        if (!vals.length) return { error: '请至少选择一项' };
        if (field === 'account' || field === 'label') {
          const ints = vals.map(Number);
          if (ints.some((n) => !Number.isInteger(n) || n <= 0)) return { error: '选择的项目无效' };
          return { filter: { field, op, value: ints } };
        }
        return { filter: { field, op, value: vals } };
      }
      const el = wrap.querySelector('.f-value');
      const val = el ? el.value : '';
      if (!val) return { error: '请选择一项' };
      if (field === 'account' || field === 'label') {
        const num = Number(val);
        if (!Number.isInteger(num) || num <= 0) return { error: '选择的项目无效' };
        return { filter: { field, op, value: num } };
      }
      return { filter: { field, op, value: val } };
    }
    return { error: '不支持的筛选字段' };
  }

  function collectPanel() {
    const panel = $id('filter-panel');
    if (!panel) return { error: '筛选面板未打开' };
    const rows = Array.from(panel.querySelectorAll('.filter-cond-row'));
    if (rows.length > MAX_FILTERS) return { error: '最多添加 ' + MAX_FILTERS + ' 个筛选条件' };
    const filters = [];
    for (let i = 0; i < rows.length; i++) {
      const res = readRow(rows[i]);
      if (res.error) return { error: '第 ' + (i + 1) + ' 个条件：' + res.error, row: rows[i] };
      filters.push(res.filter);
    }
    const matchEl = panel.querySelector('#filter-match');
    const sortEl = panel.querySelector('#filter-sort');
    const match = matchEl && matchEl.value === 'any' ? 'any' : 'all';
    const sort = sortEl && sortEl.value === 'relevance' ? 'relevance' : 'date';
    return { filters, match, sort };
  }

  function resetSelectionState() {
    S.selectedIds.clear();
    S.excludedIds.clear();
    S.scopeAll = false;
    if (S.bulkProgress) S.bulkProgress = null;
  }

  function syncLabelStateFromFilters() {
    if (!S.labelId) return;
    const id = Number(S.labelId);
    const keep = (S.filters || []).some((f) => {
      if (f.field !== 'label') return false;
      if (f.op === 'eq') return Number(f.value) === id;
      if (Array.isArray(f.value)) return f.value.map(Number).includes(id);
      return false;
    });
    if (!keep) {
      S.labelId = null;
      if (S.view === 'all') S.view = 'inbox';
    }
  }

  function applyFilterStateChange(filters, match, sort, opts) {
    opts = opts || {};
    S.filters = filters;
    S.filterMatch = match === 'any' ? 'any' : 'all';
    S.filterSort = sort === 'relevance' ? 'relevance' : 'date';
    S.viewId = opts.keepView ? S.viewId : null;
    S.threadsOverride = null;
    if (!opts.keepLabel) syncLabelStateFromFilters();
    S.asOfId = 0;
    S.nextCursor = '';
    S.filterPanelOpen = false;
    S.filterError = '';
    const panel = $id('filter-panel');
    if (panel) { panel.hidden = true; panel.innerHTML = ''; }
    resetSelectionState();
    updateFilterButton();
    if (!opts.silentReload && XM.loadMessages) XM.loadMessages();
  }

  function applyFiltersFromPanel() {
    const res = collectPanel();
    if (res.error) {
      showPanelError(res.error);
      if (res.row) {
        const firstBad = res.row.querySelector('.f-value, .f-check');
        if (firstBad && firstBad.focus) { try { firstBad.focus(); } catch (e) { /* ignore */ } }
      }
      return false;
    }
    showPanelError('');
    const hadLabel = !!S.labelId;
    S.labelId = null;
    if (hadLabel && !res.filters.length && S.view === 'all') S.view = 'inbox';
    applyFilterStateChange(res.filters, res.match, res.sort, { keepLabel: true });
    return true;
  }

  function addConditionRow() {
    const list = $id('filter-cond-list');
    if (!list) return;
    const existing = list.querySelectorAll('.filter-cond-row').length;
    if (existing >= MAX_FILTERS) {
      showPanelError('最多添加 ' + MAX_FILTERS + ' 个筛选条件');
      return;
    }
    showPanelError('');
    const hint = $id('filter-empty-hint');
    if (hint) hint.hidden = true;
    const div = document.createElement('div');
    div.innerHTML = condRowHtml({ field: 'subject', op: 'contains', value: '' }, existing);
    const row = div.firstElementChild;
    list.appendChild(row);
    const inp = row.querySelector('.f-value');
    if (inp && inp.focus) { try { inp.focus(); } catch (e) { /* ignore */ } }
  }

  function removeConditionRow(btn) {
    const row = btn.closest('.filter-cond-row');
    if (!row) return;
    row.remove();
    const list = $id('filter-cond-list');
    const hint = $id('filter-empty-hint');
    if (hint) hint.hidden = !!(list && list.querySelector('.filter-cond-row'));
    showPanelError('');
  }

  function clearAllAdvanced(opts) {
    opts = opts || {};
    S.labelId = null;
    if (S.view === 'all' && opts.resetAllView !== false) S.view = 'inbox';
    applyFilterStateChange([], 'all', 'date', { keepLabel: true });
  }
  XM.clearAdvancedFilters = clearAllAdvanced;

  function resetFilterState() {
    S.filters = [];
    S.filterMatch = 'all';
    S.filterSort = 'date';
    S.filterDraft = null;
    S.filterPanelOpen = false;
    S.filterError = '';
    S.viewId = null;
    S.threadsOverride = null;
    S.labelId = null;
    S.asOfId = 0;
    S.nextCursor = '';
    const panel = $id('filter-panel');
    if (panel) { panel.hidden = true; panel.innerHTML = ''; }
    updateFilterButton();
  }
  XM.resetFilterState = resetFilterState;

  function scopeForSave() {
    if (VALID_SCOPES.includes(S.view)) return S.view;
    return 'inbox';
  }

  function saveCurrentAsView() {
    if (XM.featureEnabled && !XM.featureEnabled('views')) return;
    const res = collectPanel();
    if (res.error) {
      showPanelError(res.error);
      if (res.row) {
        const firstBad = res.row.querySelector('.f-value, .f-check');
        if (firstBad && firstBad.focus) { try { firstBad.focus(); } catch (e) { /* ignore */ } }
      }
      return;
    }
    showPanelError('');
    if (!XM.openViewModal) return;
    XM.openViewModal({
      view: null,
      filters: { filters: res.filters, match: res.match },
      scope: scopeForSave(),
      sort: res.sort,
      threadsOverride: S.threadsOverride != null ? !!S.threadsOverride : null,
      openAfter: true,
    });
  }

  function prepareSavedView(view, opts) {
    if (XM.featureEnabled && !XM.featureEnabled('views')) return;
    opts = opts || {};
    S.view = VALID_SCOPES.includes(view.scope) ? view.scope : 'inbox';
    S.folder = '';
    S.category = '';
    S.accountId = null;
    S.labelId = null;
    S.q = '';
    const inp = $id('search-input');
    if (inp) inp.value = '';
    const raw = view.filters && Array.isArray(view.filters.filters) ? view.filters.filters : [];
    S.filters = raw.map((f) => ({
      field: f.field,
      op: f.op,
      value: Array.isArray(f.value) ? f.value.slice() : f.value,
    }));
    S.filterMatch = (view.filters && view.filters.match === 'any') ? 'any' : 'all';
    S.filterSort = view.sort === 'relevance' ? 'relevance' : 'date';
    S.viewId = view.id;
    S.threadsOverride = view.group_by === 'message' ? false : true;
    S.asOfId = 0;
    S.nextCursor = '';
    S.filterPanelOpen = false;
    S.filterDraft = null;
    S.filterError = '';
    const panel = $id('filter-panel');
    if (panel) { panel.hidden = true; panel.innerHTML = ''; }
    resetSelectionState();
    updateFilterButton();
    if (!opts.deferLoad && XM.loadMessages) XM.loadMessages();
  }

  function applySavedView(view) {
    if (!view) return;
    prepareSavedView(view);
  }
  XM.applySavedView = applySavedView;

  function restoreSavedViewFromUrl() {
    let p;
    try { p = new URLSearchParams(window.location.search || ''); } catch (e) { return false; }
    const vid = p.get('vid');
    if (!vid || !/^\d+$/.test(vid)) return false;
    const view = (S.views || []).find((v) => Number(v.id) === Number(vid));
    if (!view) return false;
    prepareSavedView(view, { deferLoad: true });
    return true;
  }
  XM.restoreSavedViewFromUrl = restoreSavedViewFromUrl;

  /* ---------- 条件描述与筛选标签 ---------- */
  function describeFilter(f) {
    if (!f || typeof f !== 'object') return '无效条件';
    const def = fieldDef(f.field);
    if (!def) return '未知条件';
    const op = f.op || def.ops[0];
    const opText = opLabel(def.key, op);
    const val = f.value;
    if (def.type === 'bool') {
      let on = true;
      if (typeof val === 'string') on = !['0', 'false', 'no', 'off', ''].includes(val.toLowerCase());
      else if (val === 0 || val === false) on = false;
      return def.label + '：' + (on ? '是' : '否');
    }
    if (def.type === 'date') return '日期 ' + opText + ' ' + fmtDateDisplay(val);
    if (def.type === 'size') return '大小 ' + opText + ' ' + (XM.fmtSize ? XM.fmtSize(val) : (val + ' B'));
    if (def.type === 'account') {
      const list = Array.isArray(val) ? val : [val];
      return '账户 ' + opText + ' ' + list.map(accountName).join('、');
    }
    if (def.type === 'label') {
      const list = Array.isArray(val) ? val : [val];
      return '标签 ' + opText + ' ' + list.map(labelName).join('、');
    }
    if (def.type === 'folder') {
      const list = Array.isArray(val) ? val : [val];
      return '文件夹 ' + opText + ' ' + list.join('、');
    }
    if (def.type === 'role') {
      const list = Array.isArray(val) ? val : [val];
      return '文件夹角色 ' + opText + ' ' + list.map((v) => ROLE_LABELS[v] || v).join('、');
    }
    if (def.type === 'category') {
      const list = Array.isArray(val) ? val : [val];
      return '分类 ' + opText + ' ' + list.map(categoryLabel).join('、');
    }
    const list = Array.isArray(val) ? val : [val];
    return def.label + ' ' + opText + ' “' + list.join('、') + '”';
  }
  XM.describeFilter = describeFilter;

  function filtersSummaryHtml(obj) {
    const list = (obj && Array.isArray(obj.filters)) ? obj.filters : [];
    if (!list.length) return '';
    let html = '';
    const match = (obj && obj.match === 'any') ? 'any' : 'all';
    if (list.length > 1) html += '<span class="filter-chip passive">' + (match === 'any' ? '匹配任一' : '匹配全部') + '</span>';
    const max = 6;
    list.slice(0, max).forEach((f) => { html += '<span class="filter-chip passive">' + esc(describeFilter(f)) + '</span>'; });
    if (list.length > max) html += '<span class="filter-chip passive">+' + (list.length - max) + ' 个条件</span>';
    return html;
  }
  XM.filtersSummaryHtml = filtersSummaryHtml;

  function filterChipsHtml() {
    const chips = [];
    const filters = Array.isArray(S.filters) ? S.filters : [];
    if (filters.length) {
      if (filters.length > 1) {
        chips.push('<span class="filter-chip filter-chip-adv filter-match-chip" title="匹配方式">' + I('filter', 'ic-sm') + (S.filterMatch === 'any' ? '匹配任一' : '匹配全部') + '</span>');
      }
      filters.forEach((f, idx) => {
        const desc = describeFilter(f);
        chips.push('<span class="filter-chip filter-chip-adv">' + esc(desc) +
          '<button type="button" data-remove-filter="' + idx + '" aria-label="移除筛选：' + esc(desc) + '" title="移除条件">' + I('x', 'ic-sm') + '</button></span>');
      });
      if (S.filterSort === 'relevance') {
        chips.push('<span class="filter-chip filter-chip-adv">按相关度<button type="button" data-remove-sort aria-label="恢复按日期排序" title="恢复按日期排序">' + I('x', 'ic-sm') + '</button></span>');
      }
      chips.push('<button type="button" class="filter-chip-action" data-open-filters>' + I('edit', 'ic-sm') + '编辑筛选</button>');
      chips.push('<button type="button" class="filter-chip-action" data-clear-advanced>清除筛选</button>');
    } else if (S.filterSort === 'relevance') {
      chips.push('<span class="filter-chip filter-chip-adv">按相关度<button type="button" data-remove-sort aria-label="恢复按日期排序" title="恢复按日期排序">' + I('x', 'ic-sm') + '</button></span>');
    }
    const activeView = S.viewId ? (S.views || []).find((v) => Number(v.id) === Number(S.viewId)) : null;
    if (activeView && activeView.valid === false) {
      chips.push('<span class="filter-chip filter-chip-warn">' + I('alert-triangle', 'ic-sm') + '视图条件失效<button type="button" data-edit-view="' + activeView.id + '">修复</button></span>');
    }
    return chips.join('');
  }
  XM.filterChipsHtml = filterChipsHtml;

  function decorateFilterParams(params, opts) {
    opts = opts || {};
    if (S.filters && S.filters.length) {
      params.set('filters', JSON.stringify({ filters: S.filters, match: S.filterMatch || 'all', sort: S.filterSort || 'date' }));
      params.set('match', S.filterMatch || 'all');
      params.set('sort', S.filterSort || 'date');
    } else if (S.filterSort === 'relevance') {
      params.set('sort', 'relevance');
    }
    if (opts.asOfId) params.set('as_of_id', String(opts.asOfId));
    if (opts.cursor) params.set('cursor', opts.cursor);
    return params;
  }
  XM.decorateFilterParams = decorateFilterParams;

  function removeChipFilter(idx) {
    const filters = Array.isArray(S.filters) ? S.filters.slice() : [];
    if (idx < 0 || idx >= filters.length) return;
    filters.splice(idx, 1);
    const sort = S.filterSort;
    S.viewId = null;
    S.threadsOverride = null;
    applyFilterStateChange(filters, S.filterMatch, sort, { keepLabel: false });
  }

  function handleFilterAction(action, btn) {
    if (action === 'close') { closeFilterPanel(); return; }
    if (action === 'add') { addConditionRow(); return; }
    if (action === 'remove') { removeConditionRow(btn); return; }
    if (action === 'apply') { applyFiltersFromPanel(); return; }
    if (action === 'clear') {
      clearAllAdvanced();
      return;
    }
    if (action === 'save-view') { saveCurrentAsView(); return; }
  }

  function updateRowForField(row) {
    const oldField = row.dataset.field || 'subject';
    const oldOp = row.dataset.op || 'contains';
    const raw = readRawValue(row, oldField, oldOp);
    const fieldSel = row.querySelector('.f-field');
    const opSel = row.querySelector('.f-op');
    const field = fieldSel.value;
    const def = fieldDef(field);
    const op = def.ops.includes(opSel.value) ? opSel.value : def.ops[0];
    opSel.innerHTML = opOptionsHtml(field, op);
    const coerced = coerceInputValue(oldField, oldOp, raw, field, op);
    row.querySelector('.f-value-wrap').innerHTML = valueControlHtml(field, op, coerced);
    row.dataset.field = field;
    row.dataset.op = op;
  }

  function updateRowForOp(row) {
    const field = row.dataset.field || 'subject';
    const oldOp = row.dataset.op || 'contains';
    const raw = readRawValue(row, field, oldOp);
    const opSel = row.querySelector('.f-op');
    const op = opSel.value;
    const coerced = coerceInputValue(field, oldOp, raw, field, op);
    row.querySelector('.f-value-wrap').innerHTML = valueControlHtml(field, op, coerced);
    row.dataset.op = op;
  }

  function bindSearchUi() {
    if (S.searchUiBound) return;
    S.searchUiBound = true;
    const btn = $id('search-filter-btn');
    if (btn) {
      btn.innerHTML = I('filter');
      btn.addEventListener('click', (e) => { e.preventDefault(); toggleFilterPanel(); });
    }
    const panel = $id('filter-panel');
    if (panel) {
      panel.addEventListener('click', (e) => {
        const msgBtn = e.target.closest('[data-filter-action]');
        if (!msgBtn) return;
        e.preventDefault();
        handleFilterAction(msgBtn.dataset.filterAction, msgBtn);
      });
      panel.addEventListener('change', (e) => {
        const row = e.target.closest('.filter-cond-row');
        if (!row) return;
        if (e.target.classList.contains('f-field')) {
          updateRowForField(row);
          showPanelError('');
        } else if (e.target.classList.contains('f-op')) {
          updateRowForOp(row);
          showPanelError('');
        } else {
          showPanelError('');
        }
      });
      panel.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && e.target && e.target.classList.contains('f-value') && e.target.tagName === 'INPUT' && e.target.type !== 'checkbox') {
          e.preventDefault();
          applyFiltersFromPanel();
        }
      });
    }
    const head = document.querySelector('.list-head');
    if (head) {
      head.addEventListener('click', (e) => {
        const rem = e.target.closest('[data-remove-filter]');
        if (rem) {
          e.preventDefault();
          e.stopPropagation();
          const idx = Number(rem.dataset.removeFilter);
          if (S.filterPanelOpen) { S.filterPanelOpen = false; const p = $id('filter-panel'); if (p) { p.hidden = true; p.innerHTML = ''; } }
          removeChipFilter(idx);
          return;
        }
        if (e.target.closest('[data-remove-sort]')) {
          e.preventDefault();
          e.stopPropagation();
          S.filterSort = 'date';
          S.viewId = null;
          S.threadsOverride = null;
          applyFilterStateChange(S.filters || [], S.filterMatch, 'date', { keepLabel: true });
          return;
        }
        if (e.target.closest('[data-open-filters]')) {
          e.preventDefault();
          e.stopPropagation();
          if (!S.filterPanelOpen) openFilterPanel(); else closeFilterPanel();
          return;
        }
        if (e.target.closest('[data-clear-advanced]')) {
          e.preventDefault();
          e.stopPropagation();
          clearAllAdvanced();
          return;
        }
        const editView = e.target.closest('[data-edit-view]');
        if (editView) {
          e.preventDefault();
          e.stopPropagation();
          const view = (S.views || []).find((v) => Number(v.id) === Number(editView.dataset.editView));
          if (view && XM.openViewModal) {
            XM.openViewModal({ view, filters: view.filters, sort: view.sort, openAfter: true });
          }
        }
      });
    }
    updateFilterButton();
  }
  XM.bindSearchUi = bindSearchUi;

  // 供其他模块读取当前有效排序
  XM.effectiveSort = function () { return S.filterSort === 'relevance' ? 'relevance' : 'date'; };
})();
