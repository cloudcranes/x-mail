/* X-Mail · 设置：邮箱账户 / 授权登录（OAuth） / 关于 */
(function () {
  'use strict';

  const XM = window.XM;
  const {
    S, I, esc, $id, api, toast, copyText, confirmDialog, openModal, closeModal,
    fmtRelative, fmtFull, initialOf, accountById, refreshOverviewOnly, refreshProviders,
    schedulePoll, loadMessages, CATS, markLocalChange,
  } = XM;

  const PW_TYPE = 'pass' + 'word';

  const TAB_META = {
    accounts: { label: '邮箱账户', icon: 'user', order: 10 },
    rules: { label: '过滤规则', icon: 'filter', order: 20 },
    organize: { label: '标签与视图', icon: 'tag', order: 30 },
    translation: { label: '邮件翻译', icon: 'languages', order: 40 },
    appearance: { label: '外观与偏好', icon: 'sun', order: 50 },
    oauth: { label: '授权登录', icon: 'key', order: 60 },
    about: { label: '关于', icon: 'info', order: 70 },
  };

  const SHORTCUTS = [
    ['J / K', '下一封 / 上一封'],
    ['Enter', '打开选中的邮件'],
    ['S', '星标 / 取消星标'],
    ['U', '标为未读 / 已读'],
    ['E', '归档当前邮件'],
    ['X', '选中 / 取消选中当前邮件'],
    ['Delete / #', '删除当前邮件（废纸篓中为永久删除）'],
    ['R', '回复'],
    ['A', '回复全部'],
    ['F', '转发'],
    ['C', '写邮件'],
    ['/', '搜索'],
    ['?', '快捷键与搜索语法'],
    ['Esc', '关闭弹窗或返回列表'],
  ];

  const SEARCH_SYNTAX = [
    ['from:发件人', '发件人姓名或邮箱包含'],
    ['to:收件人', '收件人姓名或邮箱包含'],
    ['subject:关键词', '主题包含'],
    ['body:关键词', '正文包含'],
    ['has:attachment', '含附件的邮件'],
    ['is:unread / is:read', '未读 / 已读'],
    ['is:starred / is:flagged', '已加星标'],
    ['is:unstarred', '未加星标'],
    ['"完整短语"', '双引号内按短语匹配'],
  ];

  let settingsPaneTab = '';
  let translationLoadSeq = 0;
  let translationProviderSwitchSeq = 0;

  function settingsTabAvailable(key) {
    const def = XM.settingsTabs && XM.settingsTabs.get(key);
    if (!def) return false;
    if (def.feature && XM.featureEnabled && !XM.featureEnabled(def.feature)) return false;
    if (typeof def.visible === 'function') { try { return !!def.visible(); } catch (e) { return false; } }
    if (def.visible === false) return false;
    return true;
  }

  function resolveSettingsTabKey(key) {
    const want = key || 'accounts';
    if (settingsTabAvailable(want)) return want;
    if (settingsTabAvailable('accounts')) return 'accounts';
    const list = (XM.settingsTabs && XM.settingsTabs.list()) || [];
    return list.length ? list[0].key : 'accounts';
  }

  function callTabLoad(def, initial) {
    if (!def || typeof def.load !== 'function') return undefined;
    return def.load({ initial: !!initial });
  }

  function openSettings(tab) {
    if (S.modalType === 'compose') {
      if (XM.saveComposeDraftNow) XM.saveComposeDraftNow();
      S.compose = null;
    }
    if (S.modalType === 'wizard') S.wizard = null;
    S.settingsOpen = true;
    S.settingsTab = resolveSettingsTabKey(tab);
    S.settingsAccounts = null;
    S.settingsSig = '';
    S.settingsData = { oauth: null, loading: false, error: '' };
    S.settingsRuleEdit = null;
    S.settingsRulesError = '';
    S.settingsRuleProgress = '';
    S.settingsRuleProgressText = '';
    S.settingsBlocks = null;
    S.settingsBlocksError = '';
    S.settingsPrefs = null;
    S.settingsPrefsError = '';
    S.settingsCaps = null;
    S.settingsCapsError = '';
    S.settingsTranslation = null;
    S.settingsTranslationLoading = false;
    S.settingsTranslationError = '';
    translationLoadSeq += 1;
    translationProviderSwitchSeq += 1;
    S.organizeError = '';
    if (S.settingsTab === 'rules') S.settingsRules = null;
    settingsPaneTab = '';
    renderSettings({ forceShell: true });
    refreshSettingsAccounts();
    const def = XM.settingsTabs && XM.settingsTabs.get(S.settingsTab);
    return Promise.resolve(callTabLoad(def, true));
  }
  XM.openSettings = openSettings;

  function closeSettings() {
    flushSignatureSave();
    S.settingsOpen = false;
    settingsPaneTab = '';
    closeModal();
  }
  XM.closeSettings = closeSettings;

  function setSettingsNavState(nav) {
    if (!nav) return;
    nav.querySelectorAll('[data-settings-tab]').forEach((btn) => {
      const active = btn.dataset.settingsTab === S.settingsTab;
      btn.classList.toggle('active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });
  }

  function restoreSettingsFocus(nav, content, focusId) {
    if (focusId) {
      const el = document.getElementById(focusId);
      if (el && content.contains(el)) {
        try { el.focus(); return; } catch (e) { /* ignore */ }
      }
    }
    const navActive = nav.querySelector('.settings-tab.active');
    if (navActive) {
      try { navActive.focus(); } catch (e) { /* ignore */ }
    }
  }

  function renderSettings(opts) {
    if (!S.settingsOpen) return;
    opts = opts || {};
    const tabDef = (XM.settingsTabs && XM.settingsTabs.get(S.settingsTab)) || null;
    let body = '';
    if (tabDef && typeof tabDef.render === 'function') body = String(tabDef.render());
    else body = renderAboutPane();

    const root = $id('modal-root');
    const existing = !opts.forceShell && root && S.modalType === 'settings' ? root.querySelector('.settings-modal') : null;
    if (existing) {
      const nav = existing.querySelector('.settings-nav');
      const content = existing.querySelector('#settings-content');
      if (nav && content) {
        const tabChanged = settingsPaneTab !== S.settingsTab;
        const activeEl = document.activeElement;
        const activeInContent = !!(activeEl && content.contains(activeEl));
        const focusId = activeInContent && activeEl.id ? activeEl.id : '';
        const prevScroll = content.scrollTop;
        setSettingsNavState(nav);
        const nextBody = tabChanged ? body.replace('<div class="settings-pane"', '<div class="settings-pane pane-enter"') : body;
        content.innerHTML = nextBody;
        content.scrollTop = tabChanged ? 0 : prevScroll;
        settingsPaneTab = S.settingsTab;
        if (!tabChanged && activeInContent) restoreSettingsFocus(nav, content, focusId);
        return;
      }
    }

    let tabs = '';
    const visibleTabs = (XM.settingsTabs && XM.settingsTabs.list()) || [];
    visibleTabs.forEach((t) => {
      const active = S.settingsTab === t.key;
      tabs += '<button type="button" class="settings-tab' + (active ? ' active' : '') + '" data-settings-tab="' + t.key + '"' + (active ? ' aria-current="page"' : '') + '>' +
        I(t.icon, 'ic-sm') + '<span>' + esc(t.label) + '</span></button>';
    });

    const html =
      '<div class="modal-backdrop" data-settings-backdrop>' +
      '<div class="modal settings-modal" role="dialog" aria-modal="true" aria-label="设置">' +
      '<div class="modal-head"><div><h3>设置</h3></div>' +
      '<button type="button" class="modal-close" data-settings-action="close" aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="settings-layout">' +
      '<nav class="settings-nav" aria-label="设置分类">' + tabs + '</nav>' +
      '<div class="settings-content" id="settings-content">' + body + '</div>' +
      '</div></div></div>';
    settingsPaneTab = S.settingsTab;
    openModal(html, 'settings');
  }

  /* ---------- 账户 ---------- */
  function accountStatus(a) {
    if (a.is_demo) return '演示数据 · 仅保存在本地';
    if (a.syncing) return '正在同步…';
    if (!a.enabled) return '同步已暂停';
    if (a.last_error) return '上次同步失败';
    if (a.last_sync_at) return '上次同步 ' + fmtRelative(a.last_sync_at);
    return '尚未同步';
  }

  function accountsRowsHtml(accounts) {
    let rows = '';
    (accounts || []).forEach((a) => {
      let badges = '<span class="badge">' + esc(a.provider_label || '邮箱') + '</span>';
      if (a.is_demo) {
        badges += '<span class="badge warn">演示</span>';
      } else {
        badges += '<span class="badge' + (a.auth_type === 'oauth2' ? ' ok' : '') + '">' + (a.auth_type === 'oauth2' ? 'OAuth 授权' : '授权码登录') + '</span>';
      }
      let actions = '';
      if (!a.is_demo) {
        actions += '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="sync" data-id="' + a.id + '"' + (a.syncing || !a.enabled ? ' disabled' : '') + '>' +
          I('refresh', a.syncing ? 'spin' : 'ic-sm') + (a.syncing ? '同步中…' : '立即同步') + '</button>';
        if (a.auth_type !== 'oauth2') {
          actions += '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="edit" data-id="' + a.id + '">' + I('edit', 'ic-sm') + '编辑</button>';
        }
        actions += '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="toggle" data-id="' + a.id + '">' +
          I(a.enabled ? 'pause' : 'play', 'ic-sm') + (a.enabled ? '暂停同步' : '恢复同步') + '</button>';
      }
      actions += '<button type="button" class="btn btn-danger-ghost btn-sm" data-settings-action="delete" data-id="' + a.id + '">' + I('trash', 'ic-sm') + '删除</button>';
      rows += '<div class="settings-account" data-account-id="' + a.id + '">' +
        '<span class="acct-avatar" style="background:' + esc(a.color || '#5b6472') + '">' + esc(initialOf(a.display_name, a.email)) + '</span>' +
        '<div class="sa-main">' +
        '<div class="sa-title"><strong>' + esc(a.display_name || a.email) + '</strong><span>' + esc(a.email) + '</span></div>' +
        '<div class="sa-meta">' + badges +
        '<span>' + esc(accountStatus(a)) + '</span>' +
        '<span>' + (a.unread || 0) + ' 未读 · 共 ' + (a.total || 0) + ' 封</span>' +
        '</div>' +
        (a.last_error ? '<div class="sa-error">' + I('alert-triangle', 'ic-sm') + ' ' + esc(a.last_error) + '</div>' : '') +
        '<div class="sa-actions">' + actions + '</div>' +
        '</div></div>';
    });
    if (!rows) {
      rows = '<div class="empty-state" style="padding:26px 10px"><h3>还没有添加邮箱</h3><p>添加你的第一个邮箱账户，开始统一收发。</p></div>';
    }
    return rows;
  }

  function renderAccountsPane() {
    const accounts = S.settingsAccounts || S.overview.accounts || [];
    const demoOnly = accounts.length > 0 && accounts.every((a) => a.is_demo);
    return '<div class="settings-pane">' +
      '<div class="settings-head-row"><div><h4>邮箱账户</h4></div>' +
      '<button type="button" class="btn btn-primary btn-sm" data-settings-action="add">' + I('plus', 'ic-sm') + '添加邮箱</button></div>' +
      '<p class="lead">所有账户共享同一个收件箱。每个账户的授权码都使用 AES-256-GCM 加密后保存在本机；同步在后台进行，默认每 5 分钟一次。</p>' +
      (demoOnly ? '<div class="callout info" style="margin-bottom:12px">' + I('info') + '<div>当前是演示模式，演示账户不会连接真实邮箱，也不能发信。添加真实邮箱后即可正常收发。</div></div>' : '') +
      '<div id="settings-accounts-list">' + accountsRowsHtml(accounts) + '</div>' +
      '</div>';
  }

  function accountsSig(list) {
    return JSON.stringify((list || []).map((a) => [a.id, a.enabled, a.syncing, a.last_sync_at, a.last_error, a.unread, a.total, a.display_name, a.color]));
  }

  async function refreshSettingsAccounts() {
    let list;
    try {
      const data = await api('/api/accounts');
      list = (data && data.accounts) || [];
    } catch (e) {
      return;
    }
    S.settingsAccounts = list;
    const sig = accountsSig(list);
    if (!(S.settingsOpen && S.settingsTab === 'accounts')) {
      S.settingsSig = '';
      return;
    }
    if (sig === S.settingsSig) return;
    S.settingsSig = sig;
    const box = $id('settings-accounts-list');
    if (!box) { renderSettings(); return; }
    const activeEl = document.activeElement;
    let focusSel = null;
    if (activeEl && box.contains(activeEl) && activeEl.dataset && activeEl.dataset.settingsAction) {
      focusSel = '[data-settings-action="' + activeEl.dataset.settingsAction + '"]' + (activeEl.dataset.id ? '[data-id="' + activeEl.dataset.id + '"]' : '');
    }
    box.innerHTML = accountsRowsHtml(list);
    if (focusSel) {
      const el = box.querySelector(focusSel);
      if (el) { try { el.focus(); } catch (e) { /* ignore */ } }
    }
  }
  XM.refreshSettingsAccounts = refreshSettingsAccounts;

  async function settingsSync(btn, id) {
    btn.disabled = true;
    try {
      await api('/api/accounts/' + id + '/sync', { method: 'POST', body: {} });
      toast('已开始同步该邮箱…', 'info', 2000);
      schedulePoll(700);
      await refreshSettingsAccounts();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '无法开始同步', 'error', 4000);
    }
  }

  function settingsEdit(id) {
    const a = accountById(id);
    if (!a) return;
    S.settingsOpen = false;
    XM.openWizard(a.provider, a);
  }

  async function settingsToggle(btn, id) {
    const a = accountById(id);
    if (!a) return;
    const next = !a.enabled;
    btn.disabled = true;
    try {
      await api('/api/accounts/' + id, { method: 'PATCH', body: { enabled: next } });
      toast(next ? '已恢复同步' : '已暂停同步', 'success', 2200);
      await refreshOverviewOnly();
      await loadMessages({ silent: true, preserveScroll: true, keepDetail: true, keepCount: true });
      await refreshSettingsAccounts();
      if (next) {
        try {
          await api('/api/accounts/' + id + '/sync', { method: 'POST', body: {} });
          schedulePoll(700);
        } catch (e) { /* ignore */ }
      }
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '操作失败', 'error', 4000);
    }
  }

  async function settingsDelete(btn, id) {
    const a = accountById(id);
    if (!a) return;
    const ok = await confirmDialog({
      title: '删除邮箱账户？',
      message: '将从 X-Mail 移除 ' + a.email + ' 以及本地缓存的全部邮件。邮箱服务器上的邮件不受影响。',
      confirmText: '删除账户',
      danger: true,
    });
    if (!ok) return;
    btn.disabled = true;
    try {
      await api('/api/accounts/' + id, { method: 'DELETE' });
      if (Number(S.accountId) === Number(id)) S.accountId = null;
      if (S.detail && Number(S.detail.account_id) === Number(id)) XM.closeReader();
      toast('已删除邮箱账户', 'success', 2400);
      S.settingsAccounts = null;
      S.settingsSig = '';
      await refreshOverviewOnly();
      await loadMessages({ silent: true, preserveScroll: true });
      await refreshSettingsAccounts();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '删除失败', 'error', 4500);
    }
  }

  /* ---------- 过滤规则 ---------- */
  async function loadRules(opts) {
    const force = !!(opts && opts.force);
    const hadError = !!S.settingsRulesError;
    const prevRules = S.settingsRules;
    const prevSig = prevRules === null ? null : JSON.stringify(prevRules);
    S.settingsRulesError = '';
    let next;
    let errMsg = '';
    try {
      const data = await api('/api/rules');
      next = (data && data.rules) || [];
    } catch (e) {
      if (e.status === 401) return;
      next = prevRules || [];
      errMsg = e.message || '加载规则失败';
    }
    const changed = prevSig !== JSON.stringify(next);
    if (changed) S.settingsRules = next;
    S.settingsRulesError = errMsg;
    if (S.settingsOpen && S.settingsTab === 'rules' && (force || changed || errMsg || hadError)) renderSettings();
  }
  XM.loadRules = loadRules;
  XM.reloadSettingsRules = function () {
    if (S.settingsOpen && S.settingsTab === 'rules' && !S.settingsRuleEdit && !S.settingsRuleProgress) loadRules();
  };

  async function loadBlocksForPane() {
    if (!XM.loadBlocks) return;
    await XM.loadBlocks();
    if (S.settingsOpen && S.settingsTab === 'rules' && !S.settingsRuleEdit) renderSettings();
  }

  async function loadPrefsAndCapsForPane() {
    const tasks = [];
    if (XM.loadPreferences) tasks.push(XM.loadPreferences());
    if (XM.loadCapabilities) tasks.push(XM.loadCapabilities());
    await Promise.all(tasks);
    if (S.settingsOpen && S.settingsTab === 'appearance') renderSettings();
  }

  function ruleAccountLabel(accountId) {
    const id = Number(accountId) || 0;
    if (!id) return '全部账户';
    const a = accountById(id);
    return a ? (a.display_name || a.email) : ('账户 #' + id);
  }

  const RULE_FIELDS = [
    { key: 'from', label: '发件人', kind: 'text', ops: [['contains', '包含'], ['equals', '等于'], ['not_contains', '不包含']], hint: '姓名或邮箱，例如 github.com' },
    { key: 'to', label: '收件人', kind: 'text', ops: [['contains', '包含'], ['equals', '等于'], ['not_contains', '不包含']], hint: '例如 me@example.com' },
    { key: 'subject', label: '主题', kind: 'text', ops: [['contains', '包含'], ['equals', '等于'], ['not_contains', '不包含']], hint: '例如 invoice' },
    { key: 'body', label: '正文', kind: 'text', ops: [['contains', '包含'], ['equals', '等于'], ['not_contains', '不包含']], hint: '匹配纯文本正文' },
    { key: 'has_attachment', label: '附件', kind: 'bool', ops: [['eq', '等于']] },
    { key: 'category', label: '分类', kind: 'category', ops: [['eq', '是'], ['not_equals', '不是']] },
  ];
  const RULE_ACTION_SPECS = [
    { type: 'category', label: '设置分类', kind: 'category' },
    { type: 'star', label: '星标', kind: 'flag' },
    { type: 'seen', label: '已读状态', kind: 'seen' },
    { type: 'label', label: '添加标签', kind: 'label' },
    { type: 'mute', label: '不提醒', kind: 'none' },
    { type: 'move', label: '移动到', kind: 'move' },
  ];

  function ruleFieldDef(field) {
    return RULE_FIELDS.find((f) => f.key === field) || RULE_FIELDS[2];
  }
  function ruleActionSpec(type) {
    return RULE_ACTION_SPECS.find((a) => a.type === type) || RULE_ACTION_SPECS[0];
  }
  function defaultRuleCond() { return { field: 'subject', op: 'contains', value: '' }; }
  function defaultRuleAction() { return { type: 'category', value: (CATS[0] && CATS[0].key) || 'important' }; }

  function ruleFolderOptions(accountId) {
    const names = [];
    (S.overview.folders || []).forEach((f) => {
      if (f.role !== 'custom') return;
      if (accountId && Number(f.account_id) !== Number(accountId)) return;
      if (!names.includes(f.name)) names.push(f.name);
    });
    return names;
  }

  function ruleMoveActionOptionsHtml(accountId, current) {
    const cur = String(current || 'archive');
    const opt = (value, label) => '<option value="' + esc(value) + '"' + (cur === value ? ' selected' : '') + '>' + esc(label) + '</option>';
    let html = opt('archive', '归档') + opt('junk', '垃圾邮件') + opt('trash', '废纸篓');
    const names = ruleFolderOptions(accountId);
    if (cur.startsWith('folder:')) {
      const name = cur.slice(7);
      if (name && !names.includes(name)) names.push(name);
    }
    if (names.length) {
      html += '<optgroup label="自定义文件夹">' + names.map((name) => opt('folder:' + name, name)).join('') + '</optgroup>';
    }
    return html;
  }

  function ruleCondValueHtml(field, value) {
    if (field === 'has_attachment') {
      let on = true;
      if (typeof value === 'string') on = !['0', 'false', 'no', 'off', ''].includes(value.toLowerCase());
      else if (value === 0 || value === false) on = false;
      return '<select class="input rule-cond-value" aria-label="附件条件">' +
        '<option value="1"' + (on ? ' selected' : '') + '>含附件</option>' +
        '<option value="0"' + (!on ? ' selected' : '') + '>无附件</option></select>';
    }
    if (field === 'category') {
      const cur = String(value || (CATS[0] && CATS[0].key) || 'important');
      return '<select class="input rule-cond-value" aria-label="分类条件">' +
        CATS.map((c) => '<option value="' + esc(c.key) + '"' + (c.key === cur ? ' selected' : '') + '>' + esc(c.label) + '</option>').join('') + '</select>';
    }
    const def = ruleFieldDef(field);
    return '<input class="input rule-cond-value" type="text" maxlength="200" placeholder="' + esc(def.hint || '') + '" value="' + esc(value == null ? '' : String(value)) + '" autocomplete="off" aria-label="条件内容">';
  }

  function ruleCondRowHtml(cond) {
    const c = cond || defaultRuleCond();
    const def = ruleFieldDef(c.field);
    const curOp = def.ops.some((o) => o[0] === c.op) ? c.op : def.ops[0][0];
    const fieldOpts = RULE_FIELDS.map((f) => '<option value="' + f.key + '"' + (f.key === def.key ? ' selected' : '') + '>' + esc(f.label) + '</option>').join('');
    const opOpts = def.ops.map((o) => '<option value="' + o[0] + '"' + (o[0] === curOp ? ' selected' : '') + '>' + esc(o[1]) + '</option>').join('');
    return '<div class="rule-cond-row" data-rule-cond>' +
      '<select class="input rule-cond-field" aria-label="条件字段">' + fieldOpts + '</select>' +
      '<select class="input rule-cond-op" aria-label="条件操作">' + opOpts + '</select>' +
      '<span class="rule-cond-value-wrap">' + ruleCondValueHtml(def.key, c.value) + '</span>' +
      '<button type="button" class="icon-btn rule-row-del" data-settings-action="rule-cond-remove" aria-label="删除条件" title="删除条件">' + I('x', 'ic-sm') + '</button>' +
      '</div>';
  }

  function refreshRuleCondRow(row) {
    if (!row) return;
    const fSel = row.querySelector('.rule-cond-field');
    const oSel = row.querySelector('.rule-cond-op');
    const wrap = row.querySelector('.rule-cond-value-wrap');
    if (!fSel || !oSel || !wrap) return;
    const def = ruleFieldDef(fSel.value);
    const curOp = oSel.value;
    oSel.innerHTML = def.ops.map((o) => '<option value="' + o[0] + '">' + esc(o[1]) + '</option>').join('');
    oSel.value = def.ops.some((o) => o[0] === curOp) ? curOp : def.ops[0][0];
    wrap.innerHTML = ruleCondValueHtml(def.key, '');
  }

  function ruleActValueHtml(type, accountId, value) {
    const spec = ruleActionSpec(type);
    if (spec.kind === 'none') return '<span class="rule-act-note">新邮件不弹提醒，但仍保留未读状态</span>';
    if (spec.kind === 'category') {
      const cur = String(value || (CATS[0] && CATS[0].key) || 'important');
      return '<select class="input rule-act-value" aria-label="动作分类">' +
        CATS.map((c) => '<option value="' + esc(c.key) + '"' + (c.key === cur ? ' selected' : '') + '>' + esc(c.label) + '</option>').join('') + '</select>';
    }
    if (spec.kind === 'flag') {
      const cur = (value === false || value === 0 || value === '0') ? '0' : '1';
      return '<select class="input rule-act-value" aria-label="星标动作">' +
        '<option value="1"' + (cur === '1' ? ' selected' : '') + '>加星标</option>' +
        '<option value="0"' + (cur === '0' ? ' selected' : '') + '>取消星标</option></select>';
    }
    if (spec.kind === 'seen') {
      const cur = (value === false || value === 0 || value === '0') ? '0' : '1';
      return '<select class="input rule-act-value" aria-label="已读动作">' +
        '<option value="1"' + (cur === '1' ? ' selected' : '') + '>标为已读</option>' +
        '<option value="0"' + (cur === '0' ? ' selected' : '') + '>标为未读</option></select>';
    }
    if (spec.kind === 'label') {
      const labels = S.labels || [];
      const cur = value != null && value !== '' ? Number(value) : 0;
      let opts = '';
      if (!labels.length) opts += '<option value="">请先在「标签与视图」中创建标签</option>';
      labels.forEach((l) => {
        opts += '<option value="' + l.id + '"' + (Number(l.id) === cur ? ' selected' : '') + '>' + esc(l.name) + '</option>';
      });
      if (cur && !labels.some((l) => Number(l.id) === cur)) {
        opts = '<option value="' + cur + '" selected>标签 #' + cur + '（不存在）</option>' + opts;
      }
      return '<select class="input rule-act-value" aria-label="目标标签">' + opts + '</select>';
    }
    return '<select class="input rule-act-value" aria-label="移动目标">' + ruleMoveActionOptionsHtml(accountId, value) + '</select>';
  }

  function ruleActRowHtml(act, accountId) {
    const a = act || defaultRuleAction();
    const spec = ruleActionSpec(a.type);
    const typeOpts = RULE_ACTION_SPECS.map((s) => '<option value="' + s.type + '"' + (s.type === spec.type ? ' selected' : '') + '>' + esc(s.label) + '</option>').join('');
    return '<div class="rule-act-row" data-rule-act data-last-type="' + spec.type + '">' +
      '<select class="input rule-act-type" aria-label="动作类型">' + typeOpts + '</select>' +
      '<span class="rule-act-value-wrap">' + ruleActValueHtml(spec.type, accountId, a.value) + '</span>' +
      '<button type="button" class="icon-btn rule-row-del" data-settings-action="rule-act-remove" aria-label="删除动作" title="删除动作">' + I('x', 'ic-sm') + '</button>' +
      '</div>';
  }

  function currentRuleAccountId() {
    return Number(ruleVal('rule-account') || 0) || 0;
  }

  function refreshRuleActRow(row) {
    if (!row) return;
    const typeSel = row.querySelector('.rule-act-type');
    const wrap = row.querySelector('.rule-act-value-wrap');
    if (!typeSel || !wrap) return;
    row.dataset.lastType = typeSel.value;
    wrap.innerHTML = ruleActValueHtml(typeSel.value, currentRuleAccountId(), undefined);
  }

  function ruleFormHtml(rule) {
    const r = Object.assign({
      id: 0, name: '', account_id: 0, conditions: [defaultRuleCond()], match: 'all',
      actions: [defaultRuleAction()], stop_processing: true,
    }, rule || {});
    const conds = Array.isArray(r.conditions) && r.conditions.length ? r.conditions : [defaultRuleCond()];
    const acts = Array.isArray(r.actions) && r.actions.length ? r.actions : [defaultRuleAction()];
    const sel = (a, b) => (String(a) === String(b) ? ' selected' : '');
    const accId = Number(r.account_id) || 0;
    let accOpts = '<option value="0"' + sel(accId, 0) + '>全部账户</option>';
    (S.overview.accounts || []).forEach((a) => {
      accOpts += '<option value="' + a.id + '"' + sel(accId, a.id) + '>' + esc(a.display_name || a.email) + '（' + esc(a.email) + '）</option>';
    });
    return '<form class="rule-form" id="rule-form" novalidate>' +
      '<h5>' + (r.id ? '编辑规则' : '新建规则') + '</h5>' +
      '<div class="form-grid-2">' +
      '<label class="field-stack"><span>规则名称</span><input class="input" id="rule-name" type="text" maxlength="80" placeholder="例如：GitHub 通知归档" value="' + esc(r.name || '') + '" autocomplete="off"></label>' +
      '<label class="field-stack"><span>适用账户</span><select class="input" id="rule-account">' + accOpts + '</select></label>' +
      '</div>' +
      '<div class="rule-form-section"><span class="rule-section-title">匹配条件</span>' +
      '<div class="rule-section-tools">' +
      '<label class="rule-match-mode"><span>关系</span><select class="input rule-match-select" id="rule-match">' +
      '<option value="all"' + (r.match !== 'any' ? ' selected' : '') + '>全部满足（AND）</option>' +
      '<option value="any"' + (r.match === 'any' ? ' selected' : '') + '>任一满足（OR）</option>' +
      '</select></label>' +
      '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="rule-cond-add">' + I('plus', 'ic-sm') + '添加条件</button>' +
      '</div></div>' +
      '<div class="rule-cond-list" id="rule-cond-list">' + conds.map((c) => ruleCondRowHtml(c)).join('') + '</div>' +
      '<div class="rule-form-section"><span class="rule-section-title">执行动作</span>' +
      '<div class="rule-section-tools">' +
      '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="rule-act-add">' + I('plus', 'ic-sm') + '添加动作</button>' +
      '</div></div>' +
      '<div class="rule-act-list" id="rule-act-list">' + acts.map((a) => ruleActRowHtml(a, accId)).join('') + '</div>' +
      '<label class="check-line rule-stop-line"><input type="checkbox" id="rule-stop"' + (r.stop_processing !== false ? ' checked' : '') + '><span>命中此规则后停止匹配后续规则</span></label>' +
      '<p class="helper rule-form-hint">规则按从上到下的顺序匹配新到收件箱的邮件；屏蔽名单先于规则生效。同一类动作只能设置一次；移动到账户不存在的自定义文件夹时会跳过。</p>' +
      '<div class="rule-preview-result" id="rule-preview-result" role="status" hidden></div>' +
      '<p class="form-error" id="rule-form-error" role="alert" hidden></p>' +
      '<div class="settings-actions-row rule-form-actions">' +
      '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="rule-cancel">取消</button>' +
      '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="rule-preview">' + I('eye', 'ic-sm') + '预览影响</button>' +
      '<button type="button" class="btn btn-primary btn-sm" data-settings-action="rule-save" data-id="' + (r.id || 0) + '">' + I('check', 'ic-sm') + '保存规则</button>' +
      '</div></form>';
  }

  function blocksRowsHtml(blocks) {
    if (blocks === null || blocks === undefined) return '<p class="help">正在加载屏蔽列表…</p>';
    if (!blocks.length) return '<p class="help block-empty">还没有屏蔽任何发件人。</p>';
    let html = '';
    blocks.forEach((b) => {
      const scope = Number(b.account_id) ? ruleAccountLabel(b.account_id) : '全部账户';
      html += '<div class="block-row" data-block-id="' + b.id + '">' +
        '<span class="pill-status block-kind">' + (b.kind === 'domain' ? '域名' : '地址') + '</span>' +
        '<span class="block-value">' + esc(b.value) + '</span>' +
        '<span class="block-scope">' + esc(scope) + '</span>' +
        '<button type="button" class="btn btn-danger-ghost btn-sm" data-settings-action="block-delete" data-id="' + b.id + '">' + I('trash', 'ic-sm') + '解除</button>' +
        '</div>';
    });
    return html;
  }

  function renderBlocksSectionHtml() {
    const accounts = S.overview.accounts || [];
    let accOpts = '<option value="0">全部账户</option>';
    accounts.forEach((a) => {
      accOpts += '<option value="' + a.id + '">' + esc(a.display_name || a.email) + '</option>';
    });
    return '<section class="blocks-section" aria-labelledby="blocks-title">' +
      '<div class="settings-head-row"><div><h5 id="blocks-title">发件人屏蔽</h5></div></div>' +
      '<p class="lead">被屏蔽的发件人之后到达的新邮件会直接进入垃圾邮件且不提醒；屏蔽是本地策略，不会修改邮箱服务商的阻止名单，也不会移动历史邮件。</p>' +
      '<div class="block-add-form" id="block-form">' +
      '<select class="input" id="block-kind" aria-label="屏蔽类型"><option value="address">完整邮箱地址</option><option value="domain">整个域名</option></select>' +
      '<input class="input block-value-input" id="block-value" type="text" maxlength="320" placeholder="name@example.com" autocomplete="off" spellcheck="false" aria-label="要屏蔽的地址或域名">' +
      '<select class="input" id="block-account" aria-label="生效账户">' + accOpts + '</select>' +
      '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="block-add">' + I('plus', 'ic-sm') + '添加屏蔽</button>' +
      '</div>' +
      '<p class="form-error" id="block-form-error" role="alert" hidden></p>' +
      (S.settingsBlocksError ? '<div class="callout error" style="margin-bottom:8px">' + I('alert-circle') + '<div>' + esc(S.settingsBlocksError) + ' <button type="button" class="btn-link" data-settings-action="blocks-reload">重试</button></div></div>' : '') +
      '<div class="blocks-list" id="settings-blocks-list">' + blocksRowsHtml(S.settingsBlocks) + '</div>' +
      '</section>';
  }

  function renderRulesPane() {
    let body;
    if (S.settingsRulesError && !S.settingsRules) {
      body = '<div class="callout error" style="margin-top:10px">' + I('alert-circle') + '<div>' + esc(S.settingsRulesError) + '</div></div>';
    } else if (S.settingsRules === null) {
      body = '<div class="reader-loading" style="padding:8px 0 0"><div class="skel skel-line"></div><div class="skel skel-line" style="width:70%"></div></div>';
    } else {
      const rules = S.settingsRules;
      const edit = S.settingsRuleEdit;
      const isNew = !!(edit && !edit.id);
      let html = '';
      if (isNew) html += '<div class="rule-card editing-new">' + ruleFormHtml(edit) + '</div>';
      if (!rules.length && !isNew) {
        html += '<div class="empty-state" style="padding:28px 10px"><h3>还没有过滤规则</h3><p>创建规则后，新到的收件箱邮件会按顺序自动匹配；可以设置全部/任一条件、多个动作与命中后是否继续匹配，也可以先预览再应用到现有邮件。</p></div>';
      }
      rules.forEach((rule, idx) => {
        const editing = !!(edit && Number(edit.id) === Number(rule.id));
        const applying = S.settingsRuleProgress === ('apply:' + rule.id);
        const busy = !!S.settingsRuleProgress;
        html += '<div class="rule-card' + (rule.enabled ? '' : ' disabled') + '" data-rule-id="' + rule.id + '">' +
          '<div class="rule-head">' +
          '<strong class="rule-name">' + esc(rule.name || '未命名规则') + '</strong>' +
          '<span class="pill-status' + (rule.enabled ? ' ok' : '') + '">' + (rule.enabled ? '启用' : '已停用') + '</span>' +
          '<span class="rule-account">' + esc(ruleAccountLabel(rule.account_id)) + '</span>' +
          '<label class="switch rule-switch" title="' + (rule.enabled ? '点击停用' : '点击启用') + '"><input type="checkbox" data-settings-action="rule-toggle" data-id="' + rule.id + '"' + (rule.enabled ? ' checked' : '') + '><span class="switch-track" aria-hidden="true"></span><span class="sr-only">启用规则</span></label>' +
          '</div>' +
          '<div class="rule-summary">' + esc(rule.summary || '') + '</div>' +
          '<div class="rule-stop-note">' + (rule.stop_processing !== false ? '命中后停止匹配后续规则' : '命中后继续匹配后续规则') + '</div>' +
          '<div class="rule-actions">' +
          '<div class="rule-order-btns">' +
          '<button type="button" class="icon-btn" data-settings-action="rule-priority-up" data-id="' + rule.id + '" aria-label="上移规则" title="上移规则"' + (idx === 0 || busy ? ' disabled' : '') + '>' + I('chevron-up', 'ic-sm') + '</button>' +
          '<button type="button" class="icon-btn" data-settings-action="rule-priority-down" data-id="' + rule.id + '" aria-label="下移规则" title="下移规则"' + (idx === rules.length - 1 || busy ? ' disabled' : '') + '>' + I('chevron-down', 'ic-sm') + '</button>' +
          '</div>' +
          '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="rule-edit" data-id="' + rule.id + '"' + (busy ? ' disabled' : '') + '>' + I('edit', 'ic-sm') + '编辑</button>' +
          '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="rule-apply" data-id="' + rule.id + '"' + (busy ? ' disabled' : '') + '>' + I('play', 'ic-sm') + (applying ? '正在应用…' : '应用到现有邮件') + '</button>' +
          '<button type="button" class="btn btn-danger-ghost btn-sm" data-settings-action="rule-delete" data-id="' + rule.id + '"' + (busy ? ' disabled' : '') + '>' + I('trash', 'ic-sm') + '删除</button>' +
          '</div>' +
          (editing ? ruleFormHtml(rule) : '') +
          '</div>';
      });
      if (S.settingsRuleProgress) {
        html += '<p class="help rule-progress" role="status">' + esc(S.settingsRuleProgressText || '正在应用规则…') + '</p>';
      }
      body = html;
    }
    const rOn = !XM.featureEnabled || XM.featureEnabled('rules_v2');
    const bOn = !XM.featureEnabled || XM.featureEnabled('sender_blocks');
    if (!rOn && bOn) {
      return '<div class="settings-pane"><div class="settings-head-row"><div><h4>发件人屏蔽</h4></div></div>' + renderBlocksSectionHtml() + '</div>';
    }
    const newBtn = '<button type="button" class="btn btn-primary btn-sm" data-settings-action="rule-new"' + (S.settingsRuleEdit || S.settingsRuleProgress ? ' disabled' : '') + '>' + I('plus', 'ic-sm') + '新建规则</button></div>';
    return '<div class="settings-pane">' +
      '<div class="settings-head-row"><div><h4>过滤规则</h4></div>' + (rOn ? newBtn : '</div>') +
      (rOn ? '<p class="lead">新邮件进入收件箱时，按从上到下的顺序匹配启用规则。每条规则可设置全部/任一条件，并组合分类、星标、已读、标签、不提醒与移动等动作；默认命中第一条后停止。「应用到现有邮件」只处理收件箱里的邮件，每批最多 200 封，可重复执行直到完成。</p>' : '') +
      (rOn && S.settingsRulesError && S.settingsRules ? '<div class="callout error" style="margin-bottom:10px">' + I('alert-circle') + '<div>' + esc(S.settingsRulesError) + '</div></div>' : '') +
      (rOn ? body : '') +
      (bOn ? renderBlocksSectionHtml() : '') +
      '</div>';
  }

  function ruleVal(id) {
    const el = $id(id);
    return el ? String(el.value || '').trim() : '';
  }

  function collectRuleForm() {
    const conditions = [];
    document.querySelectorAll('#rule-cond-list [data-rule-cond]').forEach((row) => {
      const field = row.querySelector('.rule-cond-field') ? row.querySelector('.rule-cond-field').value : 'subject';
      const op = row.querySelector('.rule-cond-op') ? row.querySelector('.rule-cond-op').value : 'contains';
      const ctrl = row.querySelector('.rule-cond-value');
      let value;
      if (field === 'has_attachment') value = ctrl ? ctrl.value === '1' : true;
      else value = ctrl ? String(ctrl.value || '').trim() : '';
      conditions.push({ field, op, value });
    });
    const actions = [];
    document.querySelectorAll('#rule-act-list [data-rule-act]').forEach((row) => {
      const typeSel = row.querySelector('.rule-act-type');
      const type = typeSel ? typeSel.value : 'category';
      const ctrl = row.querySelector('.rule-act-value');
      const act = { type };
      if (type === 'mute') { actions.push(act); return; }
      if (type === 'star' || type === 'seen' || type === 'label') {
        act.value = Number(ctrl ? ctrl.value : 0) || 0;
      } else {
        act.value = ctrl ? String(ctrl.value || '').trim() : '';
      }
      actions.push(act);
    });
    const matchEl = $id('rule-match');
    const stopEl = $id('rule-stop');
    return {
      name: ruleVal('rule-name'),
      account_id: Number(ruleVal('rule-account') || 0),
      conditions,
      match: matchEl && matchEl.value === 'any' ? 'any' : 'all',
      actions,
      stop_processing: !!(stopEl && stopEl.checked),
    };
  }

  function validateRulePayload(payload) {
    if (!payload.conditions.length) return '至少设置一个匹配条件';
    if (payload.conditions.length > 10) return '最多设置 10 个匹配条件';
    for (let i = 0; i < payload.conditions.length; i++) {
      const c = payload.conditions[i];
      const def = ruleFieldDef(c.field);
      if (def.kind === 'text' && !String(c.value || '').trim()) return '第 ' + (i + 1) + ' 个条件缺少匹配内容';
    }
    if (!payload.actions.length) return '至少设置一个执行动作';
    if (payload.actions.length > 10) return '最多设置 10 个执行动作';
    const seen = new Set();
    for (const a of payload.actions) {
      if (a.type === 'label' && !a.value) return '请选择要添加的标签，或先创建标签';
      if (a.type === 'move' && !a.value) return '请选择移动目标';
      if (a.type === 'category' && !a.value) return '请选择动作分类';
      if (['category', 'star', 'seen', 'move'].includes(a.type)) {
        if (seen.has(a.type)) return '同一类动作只能设置一次';
        seen.add(a.type);
      }
    }
    return '';
  }

  function showRuleError(msg) {
    const el = $id('rule-form-error');
    if (!el) { toast(msg, 'error', 4000); return; }
    el.textContent = msg;
    el.hidden = false;
  }

  function hideRuleError() {
    const el = $id('rule-form-error');
    if (el) { el.hidden = true; el.textContent = ''; }
  }

  function clearRulePreview() {
    const el = $id('rule-preview-result');
    if (el) { el.hidden = true; el.innerHTML = ''; }
  }

  function showBlockError(msg) {
    const el = $id('block-form-error');
    if (!el) { toast(msg, 'error', 3600); return; }
    el.textContent = msg;
    el.hidden = !msg;
  }

  function refreshBlocksDom() {
    const box = $id('settings-blocks-list');
    if (box) box.innerHTML = blocksRowsHtml(S.settingsBlocks);
    if (S.settingsBlocksError) {
      const errBox = document.querySelector('.blocks-section');
      if (errBox && XM.renderSettings && !S.settingsRuleEdit) renderSettings();
    }
  }

  function addRuleCondRow() {
    const list = $id('rule-cond-list');
    if (!list) return;
    if (list.querySelectorAll('[data-rule-cond]').length >= 10) { showRuleError('最多设置 10 个匹配条件'); return; }
    hideRuleError();
    clearRulePreview();
    list.insertAdjacentHTML('beforeend', ruleCondRowHtml(defaultRuleCond()));
    const rows = list.querySelectorAll('[data-rule-cond]');
    const last = rows[rows.length - 1];
    const inp = last ? last.querySelector('.rule-cond-value') : null;
    if (inp) { try { inp.focus(); } catch (e) { /* ignore */ } }
  }

  function addRuleActRow() {
    const list = $id('rule-act-list');
    if (!list) return;
    if (list.querySelectorAll('[data-rule-act]').length >= 10) { showRuleError('最多设置 10 个执行动作'); return; }
    hideRuleError();
    clearRulePreview();
    list.insertAdjacentHTML('beforeend', ruleActRowHtml(defaultRuleAction(), currentRuleAccountId()));
    const rows = list.querySelectorAll('[data-rule-act]');
    const last = rows[rows.length - 1];
    const sel = last ? last.querySelector('.rule-act-type') : null;
    if (sel) { try { sel.focus(); } catch (e) { /* ignore */ } }
  }

  function removeRuleRow(btn, kind) {
    const selector = kind === 'cond' ? '[data-rule-cond]' : '[data-rule-act]';
    const row = btn.closest(selector);
    const list = row ? row.parentElement : null;
    if (!row || !list) return;
    if (list.querySelectorAll(selector).length <= 1) {
      toast(kind === 'cond' ? '至少保留一个匹配条件' : '至少保留一个执行动作', 'info', 2200);
      return;
    }
    row.remove();
    hideRuleError();
    clearRulePreview();
  }

  async function previewRule(btn) {
    if (btn.disabled) return;
    hideRuleError();
    clearRulePreview();
    const payload = collectRuleForm();
    const bad = validateRulePayload(payload);
    if (bad) { showRuleError(bad); return; }
    btn.disabled = true;
    try {
      const res = await api('/api/rules/preview', { method: 'POST', body: payload });
      const el = $id('rule-preview-result');
      if (el) {
        const matched = Number(res && res.matched) || 0;
        const pending = Number(res && res.pending) || 0;
        el.innerHTML = '<strong>预览结果</strong>收件箱中有 ' + matched + ' 封邮件符合条件，其中 ' + pending + ' 封需要更新。' +
          (res && res.truncated ? '（仅扫描前 5000 封候选邮件）' : '');
        el.hidden = false;
      }
    } catch (e) {
      if (e.status !== 401) showRuleError(e.message || '预览失败');
    } finally {
      btn.disabled = false;
    }
  }

  async function saveRule(btn, ruleId) {
    if (btn.disabled) return;
    hideRuleError();
    const payload = collectRuleForm();
    const bad = validateRulePayload(payload);
    if (bad) { showRuleError(bad); return; }
    btn.disabled = true;
    try {
      if (ruleId) await api('/api/rules/' + ruleId, { method: 'PATCH', body: payload });
      else await api('/api/rules', { method: 'POST', body: payload });
      markLocalChange();
      S.settingsRuleEdit = null;
      toast(ruleId ? '规则已更新' : '规则已创建', 'success', 2200);
      await loadRules({ force: true });
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) showRuleError(e.message || '保存失败');
    }
  }

  async function toggleRule(ruleId, on) {
    const rule = (S.settingsRules || []).find((r) => Number(r.id) === Number(ruleId));
    if (!rule) return;
    try {
      markLocalChange();
      await api('/api/rules/' + ruleId, { method: 'PATCH', body: { enabled: on } });
      rule.enabled = on;
      const card = document.querySelector('.rule-card[data-rule-id="' + Number(ruleId) + '"]');
      if (card) {
        card.classList.toggle('disabled', !on);
        const badge = card.querySelector('.rule-head .pill-status');
        if (badge) {
          badge.classList.toggle('ok', on);
          badge.textContent = on ? '启用' : '已停用';
        }
      }
      toast(on ? '规则已启用' : '规则已停用', 'success', 1800);
    } catch (e) {
      if (e.status !== 401) toast(e.message || '操作失败', 'error', 4000);
      renderSettings();
    }
  }

  async function deleteRule(ruleId) {
    const rule = (S.settingsRules || []).find((r) => Number(r.id) === Number(ruleId));
    const ok = await confirmDialog({
      title: '删除过滤规则？',
      message: '将删除规则「' + ((rule && rule.name) || '未命名规则') + '」。已经处理过的邮件不受影响。',
      confirmText: '删除规则',
      danger: true,
    });
    if (!ok) return;
    try {
      markLocalChange();
      await api('/api/rules/' + ruleId, { method: 'DELETE' });
      if (S.settingsRuleEdit && Number(S.settingsRuleEdit.id) === Number(ruleId)) S.settingsRuleEdit = null;
      toast('已删除规则', 'success', 2000);
      await loadRules();
    } catch (e) {
      if (e.status !== 401) toast(e.message || '删除失败', 'error', 4000);
    }
  }

  function editRule(ruleId) {
    const rule = (S.settingsRules || []).find((r) => Number(r.id) === Number(ruleId));
    if (!rule) return;
    S.settingsRuleEdit = {
      id: rule.id,
      name: rule.name || '',
      account_id: Number(rule.account_id) || 0,
      conditions: (Array.isArray(rule.conditions) ? rule.conditions : []).map((c) => Object.assign({}, c)),
      match: rule.match === 'any' ? 'any' : 'all',
      actions: (Array.isArray(rule.actions) ? rule.actions : []).map((a) => Object.assign({}, a)),
      stop_processing: rule.stop_processing !== false,
      enabled: !!rule.enabled,
    };
    if (!S.settingsRuleEdit.conditions.length) S.settingsRuleEdit.conditions = [defaultRuleCond()];
    if (!S.settingsRuleEdit.actions.length) S.settingsRuleEdit.actions = [defaultRuleAction()];
    renderSettings();
    setTimeout(() => {
      const el = $id('rule-name');
      if (el) { try { el.focus(); el.select(); } catch (e) { /* ignore */ } }
    }, 30);
  }

  function newRule() {
    S.settingsRuleEdit = {
      id: 0, name: '', account_id: S.accountId != null ? Number(S.accountId) : 0,
      conditions: [defaultRuleCond()], match: 'all', actions: [defaultRuleAction()], stop_processing: true,
    };
    renderSettings();
    setTimeout(() => {
      const el = $id('rule-name');
      if (el) { try { el.focus(); } catch (e) { /* ignore */ } }
    }, 30);
  }

  function onRuleAccountChange() {
    const accId = currentRuleAccountId();
    document.querySelectorAll('#rule-act-list [data-rule-act]').forEach((row) => {
      const typeSel = row.querySelector('.rule-act-type');
      const wrap = row.querySelector('.rule-act-value-wrap');
      if (!typeSel || !wrap || typeSel.value !== 'move') return;
      const cur = wrap.querySelector('.rule-act-value');
      wrap.innerHTML = ruleActValueHtml('move', accId, cur ? cur.value : '');
    });
    clearRulePreview();
  }

  async function moveRule(ruleId, delta) {
    if (S.settingsRuleProgress) return;
    const list = (S.settingsRules || []).slice();
    const idx = list.findIndex((r) => Number(r.id) === Number(ruleId));
    const swap = idx + delta;
    if (idx < 0 || swap < 0 || swap >= list.length) return;
    const tmp = list[idx];
    list[idx] = list[swap];
    list[swap] = tmp;
    try {
      markLocalChange();
      const res = await api('/api/rules/reorder', { method: 'POST', body: { ids: list.map((r) => r.id) } });
      S.settingsRules = (res && res.rules) || list;
      toast('规则顺序已更新', 'success', 1800);
      if (S.settingsOpen && S.settingsTab === 'rules') renderSettings();
    } catch (e) {
      if (e.status !== 401) toast(e.message || '调整规则顺序失败', 'error', 3500);
    }
  }

  async function applyRule(ruleId) {
    if (S.settingsRuleProgress) return;
    S.settingsRuleProgress = 'apply:' + ruleId;
    S.settingsRuleProgressText = '正在应用规则…';
    renderSettings();
    let updated = 0;
    let failed = 0;
    let complete = false;
    let errorMsg = '';
    try {
      for (let round = 0; round < 50; round++) {
        markLocalChange();
        const res = await api('/api/rules/' + ruleId + '/apply', { method: 'POST', body: {}, timeout: 120000 });
        const n = Number(res.updated) || 0;
        const f = Number(res.failed) || 0;
        updated += n;
        failed += f;
        const remaining = Number(res.remaining) || 0;
        S.settingsRuleProgressText = '已更新 ' + updated + ' 封' +
          (failed ? ('，' + failed + ' 封失败') : '') +
          (remaining > 0 ? ('，剩余 ' + remaining + ' 封…') : '');
        const el = document.querySelector('.rule-progress');
        if (el) el.textContent = S.settingsRuleProgressText;
        if (remaining <= 0) { complete = true; break; }
        if (n <= 0) break;
      }
    } catch (e) {
      errorMsg = e.message || '应用失败';
      if (e.status !== 401) toast(errorMsg, 'error', 5000);
    }
    markLocalChange();
    S.settingsRuleProgress = '';
    S.settingsRuleProgressText = '';
    if (updated || failed) {
      if (XM.refreshOverviewOnly) await XM.refreshOverviewOnly();
      if (XM.refreshLoaded) await XM.refreshLoaded();
    }
    if (S.settingsOpen && S.settingsTab === 'rules') renderSettings();
    if (!errorMsg) {
      if (updated || failed) {
        let msg;
        if (failed) msg = '已更新 ' + updated + ' 封，' + failed + ' 封因远端文件夹或网络问题失败';
        else msg = '已把规则应用到 ' + updated + ' 封现有邮件';
        if (!complete) msg += failed ? '（部分未完成）' : '（未全部完成）';
        toast(msg, failed ? 'info' : 'success', failed ? 4200 : 3000);
      } else {
        toast('没有需要更新的现有邮件', 'info', 2800);
      }
    }
  }

  async function addBlock(btn) {
    if (btn.disabled) return;
    const kindEl = $id('block-kind');
    const valEl = $id('block-value');
    const accEl = $id('block-account');
    const kind = kindEl ? kindEl.value : 'address';
    const value = valEl ? valEl.value.trim() : '';
    const accountId = Number(accEl ? accEl.value : 0) || 0;
    showBlockError('');
    if (!value) {
      showBlockError(kind === 'domain' ? '请输入要屏蔽的域名' : '请输入要屏蔽的邮箱地址');
      if (valEl) valEl.focus();
      return;
    }
    btn.disabled = true;
    try {
      markLocalChange();
      S.localBlocksAt = Date.now();
      await api('/api/blocks', { method: 'POST', body: { kind, value, account_id: accountId } });
      toast('已添加屏蔽：' + value, 'success', 2400);
      if (valEl) valEl.value = '';
      if (XM.loadBlocks) await XM.loadBlocks();
      refreshBlocksDom();
    } catch (e) {
      if (e.status !== 401) showBlockError(e.message || '添加屏蔽失败');
    } finally {
      btn.disabled = false;
    }
  }

  async function deleteBlock(btn, id) {
    const block = (S.settingsBlocks || []).find((b) => Number(b.id) === Number(id));
    if (!block) return;
    const ok = await confirmDialog({
      title: '解除屏蔽？',
      message: '将解除对「' + block.value + '」的屏蔽，之后到达的新邮件会恢复正常处理。已移入垃圾邮件的邮件不会自动移回。',
      confirmText: '解除屏蔽',
    });
    if (!ok) return;
    btn.disabled = true;
    try {
      markLocalChange();
      S.localBlocksAt = Date.now();
      await api('/api/blocks/' + Number(id), { method: 'DELETE' });
      toast('已解除屏蔽', 'success', 2000);
      if (XM.loadBlocks) await XM.loadBlocks();
      refreshBlocksDom();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '解除屏蔽失败', 'error', 3500);
    }
  }

  async function reloadBlocks() {
    if (XM.loadBlocks) await XM.loadBlocks();
    if (S.settingsOpen && S.settingsTab === 'rules') renderSettings();
  }

  /* ---------- 授权登录 ---------- */
  async function loadOAuth() {
    if (S.settingsData.loading) return;
    S.settingsData.loading = true;
    S.settingsData.error = '';
    if (!S.settingsData.oauth && S.settingsOpen && S.settingsTab === 'oauth') {
      const pane = document.querySelector('#settings-content .settings-pane');
      if (!(pane && pane.querySelector('.reader-loading'))) renderSettings();
    }
    try {
      const data = await api('/api/settings/oauth');
      S.settingsData.oauth = data;
      S.settingsData.loading = false;
      S.settingsData.error = '';
    } catch (e) {
      S.settingsData.loading = false;
      if (e.status !== 401) S.settingsData.error = e.message || '加载 OAuth 配置失败';
    }
    if (S.settingsOpen && S.settingsTab === 'oauth') renderSettings();
  }

  function renderOAuthPane() {
    const d = S.settingsData;
    if (d.error && !d.oauth) {
      return '<div class="settings-pane"><h4>授权登录</h4>' +
        '<div class="callout warn" style="margin-top:12px">' + I('alert-circle') + '<div>' + esc(d.error) + '</div></div>' +
        '<div class="settings-actions-row"><button type="button" class="btn btn-secondary btn-sm" data-settings-action="reload-oauth">' + I('rotate-ccw', 'ic-sm') + '重试</button></div></div>';
    }
    if (!d.oauth) {
      return '<div class="settings-pane"><h4>授权登录</h4><p class="lead">正在加载 OAuth 配置…</p>' +
        '<div class="reader-loading" style="padding:6px 0"><div class="skel skel-line"></div><div class="skel skel-line" style="width:70%"></div></div></div>';
    }
    const o = d.oauth;
    let provHtml = '';
    Object.keys((o && o.providers) || {}).forEach((key) => {
      const p = (o.providers || {})[key];
      if (!p) return;
      const status = p.from_env
        ? '<span class="pill-status ok">由环境变量提供</span>'
        : (p.configured ? '<span class="pill-status ok">已配置</span>' : '<span class="pill-status">未配置</span>');
      const dis = p.from_env ? ' disabled' : '';
      let foot;
      if (p.from_env) {
        const envHint = p.env_hint || (key === 'google' ? 'XMAIL_GOOGLE_*' : (key === 'microsoft' ? 'XMAIL_MICROSOFT_*' : 'XMAIL_' + String(key).toUpperCase() + '_*'));
        foot = '<p class="help" style="margin:10px 0 0">当前凭据来自服务器环境变量（' + esc(envHint) + '），界面中的修改不会生效。</p>';
      } else {
        foot = '<div class="settings-actions-row" style="justify-content:space-between;flex-wrap:wrap;gap:8px">' +
          '<label class="check-line"><input type="checkbox" id="oauth-' + key + '-clear"> 清除已保存的密钥</label>' +
          '<button type="button" class="btn btn-primary btn-sm" data-settings-action="save-oauth" data-provider="' + key + '">保存 ' + esc(p.label) + ' 配置</button>' +
          '</div>';
      }
      const idPlaceholder = key === 'google' ? 'xxxx.apps.googleusercontent.com' : '应用程序(客户端) ID';
      provHtml += '<div class="settings-oauth-section" data-oauth-provider="' + key + '">' +
        '<h5>' + esc(p.label) + ' ' + status + '</h5>' +
        '<p class="help">' + esc(p.help || '') + '</p>' +
        '<div class="form-grid-2">' +
        '<label class="field-stack"><span>Client ID</span><input class="input" id="oauth-' + key + '-client-id" type="text" placeholder="' + esc(idPlaceholder) + '" value="' + esc(p.client_id || '') + '" autocomplete="off" spellcheck="false"' + dis + '></label>' +
        '<label class="field-stack"><span>Client Secret</span><input class="input" id="oauth-' + key + '-client-secret" type="' + PW_TYPE + '" placeholder="' + (p.has_secret ? '已保存 · 留空则保持不变' : '填写客户端密钥') + '" value="" autocomplete="new-' + PW_TYPE + '"' + dis + '></label>' +
        '</div>' + foot + '</div>';
    });

    return '<div class="settings-pane">' +
      '<h4>授权登录（OAuth）</h4>' +
      '<p class="lead">Gmail 与 Outlook 支持 OAuth 授权登录：在服务商控制台创建「Web 应用」客户端，把回调地址填进「重定向 URI」，再把 Client ID 与 Client Secret 填到下方。保存后，在「添加邮箱」里选择对应服务商即可授权。</p>' +
      '<div class="settings-oauth-section">' +
      '<h5>' + I('link', 'ic-sm') + ' 回调地址（Redirect URI）</h5>' +
      '<p class="help">在 Google Cloud Console 的「已获授权的重定向 URI」或 Azure 应用注册的「重定向 URI」中添加下面这个地址。</p>' +
      '<div class="code-line"><code id="oauth-redirect-uri">' + esc(o.redirect_uri || '') + '</code>' +
      '<button type="button" data-settings-action="copy-redirect" aria-label="复制回调地址" title="复制">' + I('copy', 'ic-sm') + '</button></div>' +
      '<div class="settings-actions-row" style="justify-content:flex-start;align-items:flex-end;gap:8px;flex-wrap:wrap">' +
      '<label class="field-stack" style="flex:1;min-width:220px"><span>回调基地址（可选，反向代理或自定义域名时填写）</span>' +
      '<input class="input" id="oauth-public-url" type="url" placeholder="例如 https://mail.example.com" value="' + esc(o.public_url || '') + '" autocomplete="off" spellcheck="false"></label>' +
      '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="save-public-url">保存基地址</button>' +
      '</div></div>' +
      provHtml +
      '<div class="callout info" style="margin-top:2px">' + I('shield') + '<div>Client Secret 与获取到的刷新令牌都会加密后保存在本机数据库，不会回显到浏览器。</div></div>' +
      '</div>';
  }

  async function saveOAuthProvider(prov, btn) {
    const o = S.settingsData.oauth;
    if (!o) return;
    const info = (o.providers || {})[prov];
    if (!info || info.from_env) return;
    const cidEl = $id('oauth-' + prov + '-client-id');
    const secEl = $id('oauth-' + prov + '-client-secret');
    const clearEl = $id('oauth-' + prov + '-clear');
    const cid = cidEl ? cidEl.value.trim() : '';
    const sec = secEl ? secEl.value.trim() : '';
    const clear = !!(clearEl && clearEl.checked);
    if (clear && sec) { toast('不能同时填写新密钥和清除密钥', 'error', 3600); return; }
    if (!cid && !clear) { toast('请填写 Client ID', 'error', 3600); if (cidEl) cidEl.focus(); return; }
    const payload = {};
    payload[prov + '_client_id'] = cid;
    if (sec) payload[prov + '_client_secret'] = sec;
    if (clear) payload['clear_' + prov + '_secret'] = true;
    btn.disabled = true;
    try {
      const st = await api('/api/settings/oauth', { method: 'PUT', body: payload });
      S.settingsData.oauth = st;
      S.settingsData.error = '';
      toast(info.label + ' OAuth 配置已保存', 'success', 2600);
      await refreshProviders();
      if (S.settingsOpen && S.settingsTab === 'oauth') renderSettings();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '保存失败', 'error', 4500);
    }
  }

  async function savePublicUrl(btn) {
    const inp = $id('oauth-public-url');
    const val = inp ? inp.value.trim() : '';
    btn.disabled = true;
    try {
      const st = await api('/api/settings/oauth', { method: 'PUT', body: { public_url: val } });
      S.settingsData.oauth = st;
      toast(val ? '回调基地址已保存' : '已恢复使用当前访问地址', 'success', 2400);
      if (S.settingsOpen && S.settingsTab === 'oauth') renderSettings();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '保存失败', 'error', 4500);
    }
  }

  /* ---------- 邮件翻译 ---------- */
  function translationFormDirty() {
    const data = S.settingsTranslation;
    if (!data) return false;
    const providers = Array.isArray(data.providers) ? data.providers : [];
    const b = providers.find((p) => p && p.id === 'baidu') || {};
    const c = providers.find((p) => p && p.id === 'custom') || {};
    let extraDirty = false;
    const val = (id) => { const el = $id(id); return el ? String(el.value == null ? '' : el.value) : null; };
    const providerEl = $id('translation-provider');
    if (providerEl && providerEl.value !== String(data.provider || 'baidu')) return true;
    const langVal = val('translation-target-lang');
    if (langVal != null && langVal !== String(data.target_lang || '')) return true;
    const protoVal = val('translation-protocol');
    if (protoVal != null && protoVal !== String(data.protocol || 'openai')) return true;
    const appVal = val('translation-app-id');
    if (appVal != null && appVal.trim() !== String(b.app_id != null ? b.app_id : (data.app_id || ''))) return true;
    const urlVal = val('translation-base-url');
    if (urlVal != null && urlVal.trim() !== String(c.base_url != null ? c.base_url : (data.base_url || ''))) return true;
    const modelVal = val('translation-model');
    if (modelVal != null && modelVal.trim() !== String(c.model != null ? c.model : (data.model || ''))) return true;
    for (const id of ['translation-key', 'translation-custom-key']) {
      const el = $id(id);
      if (el && String(el.value || '').trim()) return true;
    }
    for (const id of ['translation-clear-key', 'translation-clear-key-custom']) {
      const el = $id(id);
      if (el && el.checked) return true;
    }
    const schemas = Array.isArray(data.schemas) ? data.schemas : [];
    const knownDomIds = { 'translation-app-id': 1, 'translation-base-url': 1, 'translation-model': 1, 'translation-key': 1, 'translation-custom-key': 1, 'translation-clear-key': 1, 'translation-clear-key-custom': 1 };
    schemas.forEach((sc) => {
      if (!sc || !sc.id) return;
      const info = providers.find((p) => p && p.id === sc.id) || {};
      (sc.fields || []).forEach((f) => {
        if (!f || !f.dom_id || knownDomIds[f.dom_id]) return;
        const el = $id(f.dom_id);
        if (el && f.input_type === 'password' && String(el.value || '').trim()) extraDirty = true;
        if (el && f.input_type !== 'password' && String(el.value == null ? '' : el.value).trim() !== String(info[f.name] != null ? info[f.name] : '').trim()) extraDirty = true;
        if (f.clear_dom_id && !knownDomIds[f.clear_dom_id]) {
          const c = $id(f.clear_dom_id);
          if (c && c.checked) extraDirty = true;
        }
      });
    });
    if (extraDirty) return true;
    return false;
  }

  async function loadTranslation(force, opts) {
    opts = opts || {};
    const discardDirty = !!opts.discardDirty;
    if (!force && S.settingsTranslation && !S.settingsTranslationError) return;
    const seq = ++translationLoadSeq;
    S.settingsTranslationLoading = true;
    S.settingsTranslationError = '';
    let shouldRender = true;
    if (S.settingsOpen && S.settingsTab === 'translation' && (!S.settingsTranslation || discardDirty)) renderSettings();
    try {
      const data = await api('/api/settings/translation');
      if (seq !== translationLoadSeq) return;
      if (!discardDirty && translationFormDirty()) {
        // 用户正在编辑表单：保留输入，不覆盖也不重绘
        shouldRender = false;
        return;
      }
      S.settingsTranslation = data;
      S.settingsTranslationError = '';
    } catch (e) {
      if (seq !== translationLoadSeq) return;
      if (e.status !== 401) S.settingsTranslationError = e.message || '加载翻译配置失败';
      if (!discardDirty && translationFormDirty()) shouldRender = false;
    } finally {
      if (seq !== translationLoadSeq) return;
      S.settingsTranslationLoading = false;
      if (shouldRender && S.settingsOpen && S.settingsTab === 'translation') renderSettings();
    }
  }

  function onTranslationEvent(msg) {
    const isSettings = !msg || msg.action === 'settings';
    if (isSettings) {
      // 平台/语言/凭据保存：阅读器旧配置下的译文与在途请求立即作废
      if (XM.resetReaderTranslation) {
        try { XM.resetReaderTranslation(); } catch (e) { /* ignore */ }
      }
      if (XM.renderReader) {
        try { XM.renderReader(); } catch (e) { /* ignore */ }
      }
      // 失效本地缓存的设置翻译快照，使下次打开设置页或 loadTranslation(true) 拿到最新配置
      if (!S.settingsOpen || S.settingsTab !== 'translation') {
        S.settingsTranslation = null;
      }
    }
    if (XM.loadCapabilities) {
      try { Promise.resolve(XM.loadCapabilities()).catch(() => {}); } catch (e) { /* ignore */ }
    }
    if (!isSettings) return;
    if (!S.settingsOpen || S.settingsTab !== 'translation') return;
    if (S.settingsTranslationLoading) return;
    if (translationFormDirty()) return;
    loadTranslation(true);
  }
  XM.events.on('translation:event', onTranslationEvent);
  XM.loadTranslation = loadTranslation;

  function renderTranslationPane() {
    const data = S.settingsTranslation;
    if (S.settingsTranslationError && !data) {
      return '<div class="settings-pane"><h4>邮件翻译</h4>' +
        '<div class="callout warn" style="margin-top:12px">' + I('alert-circle') + '<div>' + esc(S.settingsTranslationError) + '</div></div>' +
        '<div class="settings-actions-row"><button type="button" class="btn btn-secondary btn-sm" data-settings-action="translation-reload">' + I('rotate-ccw', 'ic-sm') + '重试</button></div></div>';
    }
    if (!data) {
      return '<div class="settings-pane"><h4>邮件翻译</h4><p class="lead">正在加载翻译配置…</p>' +
        '<div class="reader-loading" style="padding:6px 0"><div class="skel skel-line"></div><div class="skel skel-line" style="width:70%"></div></div></div>';
    }
    const activeProvider = String(data.provider || 'baidu');
    const providers = Array.isArray(data.providers) ? data.providers.filter((p) => p && p.id) : [];
    if (!providers.length) {
      providers.push(
        { id: 'baidu', label: '百度翻译', configured: false, has_key: false, from_env: false },
        { id: 'custom', label: '自选平台', configured: false, has_key: false, from_env: false }
      );
    }
    const providerById = {};
    providers.forEach((p) => { providerById[p.id] = p; });
    const schemas = Array.isArray(data.schemas) ? data.schemas : null;
    const schemaById = {};
    (schemas || []).forEach((sc) => { if (sc && sc.id) schemaById[sc.id] = sc; });
    const defaultLabelFor = (pid) => (
      pid === 'baidu' ? '百度翻译'
        : (pid === 'custom' ? '自选平台' : ((schemaById[pid] && schemaById[pid].label) || data.provider_label || pid))
    );
    const activeInfo = providerById[activeProvider] || {
      id: activeProvider,
      label: defaultLabelFor(activeProvider),
      configured: false, has_key: false, from_env: false,
    };
    const activeLabel = activeInfo.label || data.provider_label || defaultLabelFor(activeProvider);
    const statusOf = (info) => {
      const item = info || {};
      return item.from_env
        ? '<span class="pill-status ok">由环境变量提供</span>'
        : (item.configured ? '<span class="pill-status ok">已配置</span>' : '<span class="pill-status">未配置</span>');
    };
    const clearFoot = (info, inputId) => {
      if (!info || info.key_from_env) return '';
      return '<div class="settings-actions-row" style="justify-content:flex-start;margin-top:10px">' +
        (info.has_key ? '<label class="check-line"><input type="checkbox" id="' + esc(inputId) + '"> 清除已保存的密钥</label>' : '') +
        '</div>';
    };
    let providerOpts = '';
    providers.forEach((p) => {
      providerOpts += '<option value="' + esc(p.id) + '"' + (p.id === activeProvider ? ' selected' : '') + '>' + esc(p.label || p.id) + '</option>';
    });
    const providerSelectHtml = '<div class="settings-oauth-section">' +
      '<h5>' + I('languages', 'ic-sm') + ' 翻译平台</h5>' +
      '<p class="help">切换下拉立即热生效并记住选择（环境变量 XMAIL_TRANSLATE_PROVIDER 仅作未选择时的初始默认）。凭据与目标语言修改后点「保存翻译设置」。译文缓存按平台与目标语言分别保存。</p>' +
      '<label class="field-stack" style="max-width:320px"><span>平台</span><select class="input" id="translation-provider">' + providerOpts + '</select></label>' +
      '<p class="form-error" id="translation-provider-error" role="alert" hidden></p>' +
      '</div>';

    const sectionsHtml = (schemas && schemas.length)
      ? schemaProviderSectionsHtml(data, activeProvider, providerById, statusOf, clearFoot)
      : legacyProviderSectionsHtml(data, activeProvider, providerById, statusOf, clearFoot);

    let langOpts = '';
    (data.languages || []).forEach((l) => {
      const code = l && l.code ? String(l.code) : '';
      if (!code) return;
      langOpts += '<option value="' + esc(code) + '"' + (code === data.target_lang ? ' selected' : '') + '>' + esc((l && l.label) || code) + '</option>';
    });
    const usageHtml = '<div id="translation-usage-box">' + translationUsageInnerHtml(data) + '</div>';
    return '<div class="settings-pane">' +
      '<h4>邮件翻译</h4>' +
      '<p class="lead">按需使用当前选择的翻译平台翻译邮件主题与正文。仅在阅读器点击「翻译」时，才会把该邮件内容发送到所选平台；译文缓存保存在本机数据库。</p>' +
      providerSelectHtml +
      sectionsHtml +
      '<div class="settings-oauth-section">' +
      '<h5>' + I('languages', 'ic-sm') + ' 目标语言</h5>' +
      '<p class="help">在阅读器点击「翻译」时，邮件主题与正文会翻译为所选语言。</p>' +
      '<div class="settings-actions-row" style="align-items:flex-end;justify-content:flex-start;gap:10px;flex-wrap:wrap">' +
      '<label class="field-stack" style="max-width:280px;flex:1 1 200px"><span>翻译为</span><select class="input" id="translation-target-lang">' + langOpts + '</select></label>' +
      '<button type="button" class="btn btn-primary btn-sm" data-settings-action="save-translation">保存翻译设置</button>' +
      '</div>' +
      '</div>' +
      usageHtml +
      '<div class="callout info" style="margin-top:2px">' + I('shield') + '<div>邮件主题与正文属于敏感数据。只有在你点击「翻译」时才会发送给当前翻译平台 <span id="translation-active-label">' + esc(activeLabel) + '</span>；原文与译文缓存保存在本机数据库。也可通过环境变量提供配置，避免在界面中录入密钥。</div></div>' +
      '</div>';
  }

  function legacyProviderSectionsHtml(data, activeProvider, providerById, statusOf, clearFoot) {
    const b = providerById.baidu || {
      id: 'baidu', label: '百度翻译', configured: false, has_key: false, from_env: false, app_id: data.app_id || '',
    };
    const bAppLocked = !!b.app_id_from_env;
    const bKeyLocked = !!b.key_from_env;
    const bEnvVars = [];
    if (bAppLocked) bEnvVars.push('XMAIL_BAIDU_APP_ID');
    if (bKeyLocked) bEnvVars.push('XMAIL_BAIDU_KEY');
    const baiduSection = '<div class="settings-oauth-section translation-provider-fields" data-provider="baidu"' + (activeProvider === 'baidu' ? '' : ' hidden') + '>' +
      '<h5>' + I('languages', 'ic-sm') + ' 百度翻译 ' + statusOf(b) + '</h5>' +
      '<p class="help">在百度翻译开放平台创建「通用文本翻译」应用后，填写 APPID 与密钥。密钥加密保存，保存后不再回显。</p>' +
      '<div class="form-grid-2">' +
      '<label class="field-stack"><span>APPID</span><input class="input" id="translation-app-id" type="text" placeholder="例如 2026122600..." value="' + esc(b.app_id || '') + '" autocomplete="off" spellcheck="false"' + (bAppLocked ? ' disabled' : '') + '></label>' +
      '<label class="field-stack"><span>密钥</span><input class="input" id="translation-key" type="' + PW_TYPE + '" placeholder="' + (b.has_key ? '已保存 · 留空则保持不变' : '填写百度翻译密钥') + '" value="" autocomplete="new-' + PW_TYPE + '"' + (bKeyLocked ? ' disabled' : '') + '></label>' +
      '</div>' +
      (bEnvVars.length
        ? '<p class="help" style="margin:10px 0 0">' + esc(bEnvVars.join(' / ')) + ' 由服务器环境变量提供，对应输入框不可修改；其余字段仍可保存。</p>'
        : '') +
      clearFoot(b, 'translation-clear-key') +
      '</div>';

    const protocolFromEnv = !!data.protocol_from_env;
    const protocols = Array.isArray(data.protocols) && data.protocols.length
      ? data.protocols
      : [
          { id: 'openai', label: 'OpenAI 兼容' },
          { id: 'anthropic', label: 'Anthropic 兼容' },
        ];
    const activeProtocol = data.protocol || 'openai';
    let protocolOpts = '';
    protocols.forEach((p) => {
      const id = p && p.id ? String(p.id) : '';
      if (!id) return;
      protocolOpts += '<option value="' + esc(id) + '"' + (id === activeProtocol ? ' selected' : '') + '>' + esc((p && p.label) || id) + '</option>';
    });
    const c = providerById.custom || {
      id: 'custom', label: '自选平台', configured: false, has_key: false, from_env: false,
      base_url: data.base_url || '', model: data.model || '',
    };
    const cUrlLocked = !!c.base_url_from_env;
    const cModelLocked = !!c.model_from_env;
    const cKeyLocked = !!c.key_from_env;
    const cKeyDead = cUrlLocked && !cKeyLocked;
    const cEnvVars = [];
    if (cUrlLocked) cEnvVars.push('XMAIL_TRANSLATE_API_URL');
    if (cModelLocked) cEnvVars.push('XMAIL_TRANSLATE_MODEL');
    if (cKeyLocked) cEnvVars.push('XMAIL_TRANSLATE_API_KEY');
    const customSection = '<div class="settings-oauth-section translation-provider-fields" data-provider="custom"' + (activeProvider === 'custom' ? '' : ' hidden') + '>' +
      '<h5>' + I('languages', 'ic-sm') + ' 自选平台（OpenAI / Anthropic 兼容） ' + statusOf(c) + '</h5>' +
      '<p class="help">填写任意 OpenAI 或 Anthropic 兼容翻译接口，例如 DeepSeek、通义千问兼容模式、硅基流动、Anthropic 官方 API 或自建网关。OpenAI 兼容自动补全 /v1/chat/completions 并使用 Bearer 鉴权；Anthropic 兼容自动补全 /v1/messages 并使用 x-api-key 与 anthropic-version 请求头。公网接口建议使用 HTTPS 443；使用 HTTP 接口需由运维通过 XMAIL_NET_ALLOW_HOSTS / XMAIL_NET_ALLOW_CIDRS 显式放行并填写端口（API Key 将明文传输，仅建议可信内网）。密钥可留空用于无鉴权网关，加密保存且不再回显。</p>' +
      '<div class="form-grid-2">' +
      '<label class="field-stack"><span>接口协议</span><select class="input" id="translation-protocol"' + (protocolFromEnv ? ' disabled' : '') + '>' + protocolOpts + '</select></label>' +
      '<label class="field-stack"><span>接口地址</span><input class="input" id="translation-base-url" type="text" placeholder="https://api.deepseek.com/v1 或 https://api.anthropic.com" value="' + esc(c.base_url || '') + '" autocomplete="off" spellcheck="false"' + (cUrlLocked ? ' disabled' : '') + '></label>' +
      '</div>' +
      '<div class="form-grid-2">' +
      '<label class="field-stack"><span>模型</span><input class="input" id="translation-model" type="text" placeholder="deepseek-chat / claude-opus-5-5" value="' + esc(c.model || '') + '" autocomplete="off" spellcheck="false"' + (cModelLocked ? ' disabled' : '') + '></label>' +
      '<label class="field-stack"><span>API Key</span><input class="input" id="translation-custom-key" type="' + PW_TYPE + '" placeholder="' + (c.has_key ? '已保存 · 留空则保持不变' : '可选 · 填写 API Key') + '" value="" autocomplete="new-' + PW_TYPE + '"' + ((cKeyLocked || cKeyDead) ? ' disabled' : '') + '></label>' +
      '</div>' +
      (protocolFromEnv ? '<p class="help" style="margin:10px 0 0">接口协议由环境变量 XMAIL_TRANSLATE_PROTOCOL 指定，不能在此修改。</p>' : '') +
      (cEnvVars.length
        ? '<p class="help" style="margin:10px 0 0">' + esc(cEnvVars.join(' / ')) + ' 由服务器环境变量提供，对应输入框不可修改；其余字段仍可保存。接口协议仍可切换（除非由 XMAIL_TRANSLATE_PROTOCOL 指定）。</p>'
        : '') +
      (cKeyDead
        ? '<p class="help" style="margin:6px 0 0">接口地址由环境变量 XMAIL_TRANSLATE_API_URL 指定且未设置 XMAIL_TRANSLATE_API_KEY：本地保存的 API Key 不会发送到该地址。</p>'
        : '') +
      clearFoot(c, 'translation-clear-key-custom') +
      '</div>';

    return baiduSection + customSection;
  }

  function schemaProviderSectionsHtml(data, activeProvider, providerById, statusOf, clearFoot) {
    const schemas = Array.isArray(data.schemas) ? data.schemas : [];
    const protocols = Array.isArray(data.protocols) && data.protocols.length
      ? data.protocols
      : [{ id: 'openai', label: 'OpenAI 兼容' }, { id: 'anthropic', label: 'Anthropic 兼容' }];
    const activeProtocol = data.protocol || 'openai';
    let html = '';
    schemas.forEach((sc) => {
      if (!sc || !sc.id) return;
      const pid = String(sc.id);
      const info = providerById[pid] || { id: pid, configured: false, has_key: false, from_env: false };
      const title = sc.section_title || sc.label || pid;
      html += '<div class="settings-oauth-section translation-provider-fields" data-provider="' + esc(pid) + '"' +
        (activeProvider === pid ? '' : ' hidden') + '>' +
        '<h5>' + I('languages', 'ic-sm') + ' ' + esc(title) + ' ' + statusOf(info) + '</h5>' +
        (sc.help ? '<p class="help">' + esc(sc.help) + '</p>' : '');
      const fields = Array.isArray(sc.fields) ? sc.fields : [];
      const lockNotes = [];
      let clearFootHtml = '';
      const rows = [];
      if (sc.has_protocol_select) {
        let protocolOpts = '';
        protocols.forEach((p) => {
          const id = p && p.id ? String(p.id) : '';
          if (!id) return;
          protocolOpts += '<option value="' + esc(id) + '"' + (id === activeProtocol ? ' selected' : '') + '>' + esc((p && p.label) || id) + '</option>';
        });
        rows.push('<label class="field-stack"><span>接口协议</span><select class="input" id="translation-protocol"' + (data.protocol_from_env ? ' disabled' : '') + '>' + protocolOpts + '</select></label>');
      }
      fields.forEach((f) => {
        if (!f || !f.name) return;
        const domId = f.dom_id || ('translation-ext-' + f.name);
        const locked = !!(f.env_flag && info[f.env_flag]);
        const dead = !!(f.dead_env_flag && info[f.dead_env_flag]) && !locked;
        const fallbackVal = (pid === data.provider && data[f.name] != null) ? data[f.name] : '';
        const val = f.input_type === 'password' ? '' : (info[f.name] != null ? info[f.name] : fallbackVal);
        const ph = f.placeholder || (f.input_type === 'password' ? (info.has_key ? '已保存 · 留空则保持不变' : '填写' + (f.label || f.name)) : '');
        const inputHtml = f.input_type === 'password'
          ? '<input class="input" id="' + esc(domId) + '" type="' + PW_TYPE + '" placeholder="' + esc(ph) + '" value="" autocomplete="new-' + PW_TYPE + '"' + ((locked || dead) ? ' disabled' : '') + '>'
          : '<input class="input" id="' + esc(domId) + '" type="' + esc(f.input_type || 'text') + '" placeholder="' + esc(ph) + '" value="' + esc(val) + '" autocomplete="off" spellcheck="false"' + (locked ? ' disabled' : '') + '>';
        rows.push('<label class="field-stack"><span>' + esc(f.label || f.name) + '</span>' + inputHtml + '</label>');
        if (f.env_var && locked && lockNotes.indexOf(f.env_var) < 0) lockNotes.push(f.env_var);
        if (f.input_type === 'password' && f.clear_dom_id) {
          clearFootHtml += clearFoot(info, f.clear_dom_id);
        }
      });
      for (let i = 0; i < rows.length; i += 2) {
        html += '<div class="form-grid-2">' + rows[i] + (rows[i + 1] || '') + '</div>';
      }
      if (sc.has_protocol_select && data.protocol_from_env) {
        html += '<p class="help" style="margin:10px 0 0">接口协议由环境变量 XMAIL_TRANSLATE_PROTOCOL 指定，不能在此修改。</p>';
      }
      if (lockNotes.length) {
        html += '<p class="help" style="margin:10px 0 0">' + esc(lockNotes.join(' / ')) + ' 由服务器环境变量提供，对应输入框不可修改；其余字段仍可保存。</p>';
      }
      if (pid === 'custom' && info.base_url_from_env && !info.key_from_env) {
        html += '<p class="help" style="margin:6px 0 0">接口地址由环境变量 XMAIL_TRANSLATE_API_URL 指定且未设置 XMAIL_TRANSLATE_API_KEY：本地保存的 API Key 不会发送到该地址。</p>';
      }
      html += clearFootHtml + '</div>';
    });
    return html;
  }

  function translationUsageInnerHtml(data) {
    const activeProvider = String(data.provider || 'baidu');
    const providers = Array.isArray(data.providers) ? data.providers : [];
    const schemas = Array.isArray(data.schemas) ? data.schemas : [];
    const sc = schemas.find((x) => x && x.id === activeProvider) || {};
    const activeInfo = providers.find((p) => p && p.id === activeProvider) || {};
    const fallbackLabel = activeProvider === 'baidu' ? '百度翻译' : (activeProvider === 'custom' ? '自选平台' : (sc.label || activeProvider));
    const activeLabel = activeInfo.label || data.provider_label || fallbackLabel;
    const usage = data.usage || {};
    const fmtUsage = (value) => {
      const n = Number(value) || 0;
      try { return n.toLocaleString('zh-CN'); } catch (e) { return String(n); }
    };
    const usageQuotaRaw = Number(usage.month_quota);
    const usageHasQuota = isFinite(usageQuotaRaw) && usageQuotaRaw > 0;
    const usageQuota = usageHasQuota ? usageQuotaRaw : 0;
    const usageMonthChars = Math.max(0, Number(usage.month_chars) || 0);
    const usageNote = Number(usage.last_used_at) > 0
      ? '最近调用 ' + esc(fmtFull(Number(usage.last_used_at))) + '。'
      : '尚无调用记录。';
    let usageProgressHtml;
    if (usageHasQuota) {
      const usagePct = usageMonthChars / usageQuota * 100;
      const usageBarPct = Math.max(0, Math.min(100, usagePct));
      const usagePctLabel = (Math.round(usagePct * 10) / 10).toLocaleString('zh-CN') + '%';
      const usageFillClass = usageMonthChars >= usageQuota ? ' over' : (usagePct >= 80 ? ' warn' : '');
      const usageRemainText = usageMonthChars > usageQuota
        ? '已超出 ' + fmtUsage(usageMonthChars - usageQuota) + ' 字符'
        : '剩余 ' + fmtUsage(usageQuota - usageMonthChars) + ' 字符';
      const quotaEnvName = activeProvider === 'baidu' ? 'XMAIL_BAIDU_MONTHLY_QUOTA' : 'XMAIL_TRANSLATE_MONTHLY_QUOTA';
      usageProgressHtml = '<div class="translation-usage-progress">' +
        '<div class="translation-usage-progress-head"><span>本月额度进度</span><strong>' + fmtUsage(usageMonthChars) + ' / ' + fmtUsage(usageQuota) + ' 字符 · ' + esc(usagePctLabel) + '</strong></div>' +
        '<div class="translation-usage-track" role="progressbar" aria-label="本月翻译字符用量" aria-valuemin="0" aria-valuemax="' + usageQuota + '" aria-valuenow="' + Math.min(usageMonthChars, usageQuota) + '" aria-valuetext="' + esc(fmtUsage(usageMonthChars) + ' / ' + fmtUsage(usageQuota) + ' 字符') + '">' +
          '<div class="translation-usage-fill' + usageFillClass + '" style="width:' + usageBarPct.toFixed(1) + '%"></div>' +
        '</div>' +
        '<div class="translation-usage-progress-foot"><span>' + esc(usageRemainText) + '</span><span>额度基准 ' + fmtUsage(usageQuota) + ' 字符/月，可用 ' + quotaEnvName + ' 调整</span></div>' +
      '</div>';
    } else {
      usageProgressHtml = '<div class="translation-usage-progress">' +
        '<div class="translation-usage-progress-head"><span>本月额度进度</span><strong>' + fmtUsage(usageMonthChars) + ' 字符 · 未设置额度</strong></div>' +
        '<p class="help" style="margin:6px 0 0">当前平台未设置本地额度基准，可用 XMAIL_TRANSLATE_MONTHLY_QUOTA 设置每月参考字符数后显示进度条。</p>' +
      '</div>';
    }
    return '<div class="settings-oauth-section">' +
      '<h5>' + I('languages', 'ic-sm') + ' 本地字符用量 <span class="pill-status">' + esc(activeLabel) + ' · 本地统计</span></h5>' +
      '<p class="help">按本机实际成功发往' + esc(activeLabel) + '的源字符数累计，仅供额度参考，不代表该平台官方余额。</p>' +
      '<div class="translation-usage-grid">' +
        '<div class="translation-usage-item"><span>本月（' + esc(usage.month || '') + '）</span><strong>' + fmtUsage(usage.month_chars) + '</strong><small>字符 · ' + fmtUsage(usage.month_requests) + ' 次请求</small></div>' +
        '<div class="translation-usage-item"><span>今日</span><strong>' + fmtUsage(usage.today_chars) + '</strong><small>字符 · ' + fmtUsage(usage.today_requests) + ' 次请求</small></div>' +
        '<div class="translation-usage-item"><span>累计</span><strong>' + fmtUsage(usage.total_chars) + '</strong><small>字符 · ' + fmtUsage(usage.total_requests) + ' 次请求</small></div>' +
      '</div>' +
      usageProgressHtml +
      '<p class="help" style="margin:10px 0 0">成功请求的源文本才算一次；缓存命中不计入，HTML 标签不计入，批量请求包含换行符。按北京时间（UTC+8）划分今日与本月。切换平台并保存后显示该平台的独立用量。' + usageNote + '</p>' +
      '</div>';
  }

  function syncTranslationProviderFields() {
    const sel = $id('translation-provider');
    if (!sel) return;
    const provider = sel.value || '';
    const root = (sel.closest && sel.closest('.settings-pane')) || (typeof document !== 'undefined' ? document : null);
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('.translation-provider-fields').forEach((el) => {
      el.hidden = el.dataset.provider !== provider;
    });
  }

  function applyActiveTranslation(st, keepProviderView) {
    const prevProvider = S.settingsTranslation && S.settingsTranslation.provider;
    if (keepProviderView) {
      st = Object.assign({}, st, { provider: keepProviderView });
    }
    // 作废旧的在途 GET，避免晚到响应覆盖刚热切换的平台；同步复位 loading 防卡死
    translationLoadSeq += 1;
    S.settingsTranslationLoading = false;
    S.settingsTranslation = st;
    S.settingsTranslationError = '';
    if (prevProvider && st.provider !== prevProvider) {
      // 平台变更：阅读器旧平台的译文/请求立即作废，下次点翻译走新平台
      if (XM.resetReaderTranslation) XM.resetReaderTranslation();
    }
    if (S.capabilities) {
      S.capabilities = Object.assign({}, S.capabilities, { translation: st });
    }
    const usageBox = $id('translation-usage-box');
    if (usageBox) usageBox.innerHTML = translationUsageInnerHtml(st);
    const labelEl = $id('translation-active-label');
    if (labelEl) labelEl.textContent = st.provider_label || '';
    if (XM.loadCapabilities) {
      try { Promise.resolve(XM.loadCapabilities()).catch(() => {}); } catch (e) { /* ignore */ }
    }
    if (XM.renderReader) {
      try { XM.renderReader(); } catch (e) { /* ignore */ }
    }
  }

  async function switchTranslationProvider(sel) {
    const data = S.settingsTranslation;
    if (!data || !sel) return;
    const current = String(data.provider || 'baidu');
    const provider = String(sel.value || current);
    const errEl = $id('translation-provider-error');
    const showErr = (msg) => {
      if (errEl) { errEl.textContent = msg || ''; errEl.hidden = !msg; }
    };
    syncTranslationProviderFields();
    showErr('');
    if (provider === current) return;
    const token = (translationProviderSwitchSeq += 1);
    sel.disabled = true;
    try {
      const st = await api('/api/settings/translation', { method: 'PUT', body: { provider } });
      if (token !== translationProviderSwitchSeq) return;
      // 保留表单里尚未保存的输入，不整页重绘，只同步当前平台与用量来源
      applyActiveTranslation(st, String(sel.value || provider));
      toast('已切换翻译平台：' + (st.provider_label || provider), 'success', 2400);
    } catch (e) {
      if (token !== translationProviderSwitchSeq) return;
      const liveSel = $id('translation-provider');
      if (liveSel) liveSel.value = current;
      syncTranslationProviderFields();
      const msg = (e && e.message) || '切换翻译平台失败';
      showErr(msg);
      if (!e || e.status !== 401) toast(msg, 'error', 4200);
    } finally {
      if (token === translationProviderSwitchSeq) {
        const liveSel = $id('translation-provider');
        if (liveSel) liveSel.disabled = false;
      }
    }
  }
  XM.switchTranslationProvider = switchTranslationProvider;

  async function saveTranslationSettings(btn) {
    const data = S.settingsTranslation;
    if (!data) return;
    const prevProvider = String(data.provider || 'baidu');
    const providerEl = $id('translation-provider');
    const provider = providerEl && providerEl.value ? String(providerEl.value) : prevProvider;
    const providers = Array.isArray(data.providers) ? data.providers : [];
    const providerInfo = providers.find((p) => p && p.id === provider) || {};
    const langEl = $id('translation-target-lang');
    const lang = langEl ? langEl.value : data.target_lang;
    const protocolEl = $id('translation-protocol');
    const protocol = protocolEl && protocolEl.value ? protocolEl.value : (data.protocol || 'openai');
    const payload = { provider, target_lang: lang };
    if (provider === 'custom') payload.protocol = protocol;
    if (provider === 'baidu') {
      const appEl = $id('translation-app-id');
      const keyEl = $id('translation-key');
      const clearEl = $id('translation-clear-key');
      const appId = appEl ? appEl.value.trim() : '';
      const key = keyEl ? keyEl.value.trim() : '';
      const clear = !!(clearEl && clearEl.checked);
      const appLocked = !!providerInfo.app_id_from_env;
      const keyLocked = !!providerInfo.key_from_env;
      if (!appLocked) {
        if (!appId) {
          toast('请填写 APPID', 'error', 3600);
          if (appEl) appEl.focus();
          return;
        }
        payload.app_id = appId;
      }
      if (!keyLocked) {
        if (clear && key) {
          toast('不能同时填写新密钥和清除密钥', 'error', 3600);
          return;
        }
        if (!clear && !key && !providerInfo.has_key) {
          toast('请填写密钥', 'error', 3600);
          if (keyEl) keyEl.focus();
          return;
        }
        if (key) payload.key = key;
        if (clear) payload.clear_key = true;
      }
    } else if (provider === 'custom') {
      const urlEl = $id('translation-base-url');
      const modelEl = $id('translation-model');
      const keyEl = $id('translation-custom-key');
      const clearEl = $id('translation-clear-key-custom');
      const baseUrl = urlEl ? urlEl.value.trim() : '';
      const model = modelEl ? modelEl.value.trim() : '';
      const key = keyEl ? keyEl.value.trim() : '';
      const clear = !!(clearEl && clearEl.checked);
      const urlLocked = !!providerInfo.base_url_from_env;
      const modelLocked = !!providerInfo.model_from_env;
      const keyLocked = !!providerInfo.key_from_env;
      const keyDead = urlLocked && !keyLocked;
      if (!urlLocked) {
        if (!baseUrl) {
          toast('请填写接口地址', 'error', 3600);
          if (urlEl) urlEl.focus();
          return;
        }
        if (!/^https?:\/\//i.test(baseUrl)) {
          toast('接口地址需以 http:// 或 https:// 开头', 'error', 3600);
          if (urlEl) urlEl.focus();
          return;
        }
        payload.base_url = baseUrl;
      }
      if (!modelLocked) {
        if (!model) {
          toast('请填写模型名称', 'error', 3600);
          if (modelEl) modelEl.focus();
          return;
        }
        payload.model = model;
      }
      if (!keyLocked && !keyDead) {
        if (clear && key) {
          toast('不能同时填写新密钥和清除密钥', 'error', 3600);
          return;
        }
        if (key) payload.key = key;
        if (clear) payload.clear_key = true;
      }
    } else {
      const schema = (Array.isArray(data.schemas) ? data.schemas : []).find((sc) => sc && sc.id === provider);
      const built = buildPayloadFromSchema(schema, providerInfo, protocol);
      if (!built) return;
      Object.assign(payload, built);
    }
    btn.disabled = true;
    translationLoadSeq += 1;
    translationProviderSwitchSeq += 1;
    S.settingsTranslationLoading = false;
    try {
      const st = await api('/api/settings/translation', { method: 'PUT', body: payload });
      S.settingsTranslation = st;
      S.settingsTranslationError = '';
      const changedProvider = st.provider !== prevProvider;
      if (changedProvider) {
        if (XM.resetReaderTranslation) { try { XM.resetReaderTranslation(); } catch (e) { /* ignore */ } }
        if (XM.renderReader) { try { XM.renderReader(); } catch (e) { /* ignore */ } }
      }
      if (XM.loadCapabilities) { try { XM.loadCapabilities(); } catch (e) { /* ignore */ } }
      toast('翻译设置已保存', 'success', 2600);
      if (S.settingsOpen && S.settingsTab === 'translation') renderSettings();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '保存失败', 'error', 4500);
    }
  }
  XM.saveTranslationSettings = saveTranslationSettings;

  function buildPayloadFromSchema(schema, providerInfo, protocol) {
    const payload = {};
    if (!schema) return payload;
    if (schema.has_protocol_select && protocol) payload.protocol = protocol;
    const info = providerInfo || {};
    const fields = Array.isArray(schema.fields) ? schema.fields : [];
    for (const f of fields) {
      if (!f || !f.name) continue;
      const domId = f.dom_id || ('translation-ext-' + f.name);
      const locked = !!(f.env_flag && info[f.env_flag]);
      const dead = !!(f.dead_env_flag && info[f.dead_env_flag]) && !locked;
      const el = $id(domId);
      const rawVal = el ? String(el.value == null ? '' : el.value).trim() : '';
      if (f.input_type === 'password') {
        const clearEl = f.clear_dom_id ? $id(f.clear_dom_id) : null;
        const clear = !!(clearEl && clearEl.checked);
        if (locked || dead) continue;
        if (clear && rawVal) { toast('不能同时填写新密钥和清除密钥', 'error', 3600); return null; }
        if (rawVal) payload[f.name] = rawVal;
        if (clear) payload['clear_' + f.name] = true;
      } else {
        if (locked) continue;
        if (f.required && !rawVal) {
          toast('请填写' + (f.label || f.name), 'error', 3600);
          if (el && el.focus) el.focus();
          return null;
        }
        if (rawVal || el) payload[f.name] = rawVal;
      }
    }
    return payload;
  }


  /* ---------- 外观与偏好 ---------- */
  function privacyPolicyLabel(policy) {
    return policy === 'block' ? '全部阻止' : (policy === 'prompt' ? '询问' : '始终加载');
  }

  function renderPrivacyCardHtml() {
    if (XM.featureEnabled && !XM.featureEnabled('privacy_images')) return '';
    if (S.settingsPrefsError && !S.settingsPrefs) {
      return '<section class="pref-card" id="privacy-card">' +
        '<div class="pref-row"><div><div class="pref-title">远程图片隐私</div><div class="pref-desc">决定阅读邮件时是否自动加载外部图片。默认始终加载。</div></div><span class="pill-status err">加载失败</span></div>' +
        '<p class="form-error" role="alert">' + esc(S.settingsPrefsError) + '</p>' +
        '<div class="pref-actions"><button type="button" class="btn btn-secondary btn-sm" data-settings-action="privacy-reload">' + I('rotate-ccw', 'ic-sm') + '重试</button></div></section>';
    }
    if (!S.settingsPrefs) {
      return '<section class="pref-card" id="privacy-card">' +
        '<div class="pref-row"><div><div class="pref-title">远程图片隐私</div><div class="pref-desc">正在加载服务器端的图片加载策略…</div></div></div>' +
        '<div class="reader-loading" style="padding:2px 0"><div class="skel skel-line"></div><div class="skel skel-line" style="width:60%"></div></div></section>';
    }
    const prefs = S.settingsPrefs;
    const policy = prefs.privacy_images === 'prompt' || prefs.privacy_images === 'block' ? prefs.privacy_images : 'load';
    const allow = Array.isArray(prefs.image_allowlist) ? prefs.image_allowlist : [];
    const segs = [
      ['load', '始终加载', '图片自动加载，与旧版行为一致'],
      ['prompt', '询问', '阻止外部图片，并在邮件顶部提示选择是否显示'],
      ['block', '全部阻止', '始终阻止外部图片，可单次显示或加入发件人白名单'],
    ];
    let segHtml = '';
    segs.forEach((item) => {
      const on = policy === item[0];
      segHtml += '<button type="button" class="seg-btn' + (on ? ' active' : '') + '" data-settings-action="privacy-policy" data-policy="' + item[0] + '" aria-pressed="' + (on ? 'true' : 'false') + '" title="' + esc(item[2]) + '">' + esc(item[1]) + '</button>';
    });
    let chips;
    if (!allow.length) {
      chips = '<p class="help allowlist-empty">白名单为空。在阅读邮件时可将具体发件地址加入白名单。</p>';
    } else {
      chips = '<div class="allowlist-chips">' + allow.map((email) =>
        '<span class="allowlist-chip"><span>' + esc(email) + '</span>' +
        '<button type="button" data-settings-action="allowlist-remove" data-email="' + esc(email) + '" aria-label="将 ' + esc(email) + ' 移出图片白名单" title="移出白名单">' + I('x', 'ic-sm') + '</button></span>'
      ).join('') + '</div>';
    }
    return '<section class="pref-card" id="privacy-card">' +
      '<div class="pref-row"><div><div class="pref-title">远程图片隐私</div><div class="pref-desc">服务器在输出阅读与打印内容时执行此策略，所有设备共享。询问或阻止模式下，被拦截的图片不会留下自动加载地址。</div></div>' +
      '<span class="pill-status' + (policy === 'load' ? ' ok' : '') + '">' + privacyPolicyLabel(policy) + '</span></div>' +
      '<div class="seg pref-seg" role="group" aria-label="远程图片加载策略">' + segHtml + '</div>' +
      '<div class="allowlist-block"><div class="allowlist-head"><span>始终允许的发件地址</span><span class="help">精确匹配邮箱地址，不按域名或显示名匹配；修改后新打开的邮件生效。</span></div>' +
      chips +
      '<div class="allowlist-add-row"><input class="input" id="allowlist-email" type="email" maxlength="320" placeholder="name@example.com" autocomplete="off" spellcheck="false" aria-label="添加到图片白名单的邮箱地址">' +
      '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="allowlist-add">' + I('plus', 'ic-sm') + '添加</button></div>' +
      '<p class="form-error" id="allowlist-error" role="alert" hidden></p></div></section>';
  }

  function searchStatusMeta(cap) {
    const s = (cap && cap.search) || {};
    const status = s.status || (s.available ? 'ready' : 'unavailable');
    const map = {
      ready: { label: '就绪', cls: ' ok', desc: '' },
      building: { label: '正在建立索引', cls: ' warn', desc: '索引建立期间搜索会自动使用旧匹配逻辑，完成后恢复全文检索。' },
      unavailable: { label: '未启用 FTS5', cls: '', desc: '当前 SQLite 不支持 FTS5 或所需分词器，搜索仍可使用但会回退为较慢的 LIKE 匹配。' },
      error: { label: '索引异常', cls: ' err', desc: '全文索引不可用，搜索已回退为 LIKE 匹配；可尝试重建索引。' },
    };
    return Object.assign({}, s, map[status] || map.unavailable);
  }

  function renderSearchCardHtml() {
    if (S.settingsCapsError && !S.settingsCaps) {
      return '<section class="pref-card" id="search-index-card">' +
        '<div class="pref-row"><div><div class="pref-title">全文搜索索引</div><div class="pref-desc">索引保存在本机 SQLite 中，可由邮件数据随时重建。</div></div><span class="pill-status err">加载失败</span></div>' +
        '<p class="form-error" role="alert">' + esc(S.settingsCapsError) + '</p>' +
        '<div class="pref-actions"><button type="button" class="btn btn-secondary btn-sm" data-settings-action="search-reload">' + I('rotate-ccw', 'ic-sm') + '重试</button></div></section>';
    }
    if (!S.settingsCaps) {
      return '<section class="pref-card" id="search-index-card">' +
        '<div class="pref-row"><div><div class="pref-title">全文搜索索引</div><div class="pref-desc">正在读取搜索索引状态…</div></div></div>' +
        '<div class="reader-loading" style="padding:2px 0"><div class="skel skel-line"></div><div class="skel skel-line" style="width:60%"></div></div></section>';
    }
    const s = searchStatusMeta(S.settingsCaps);
    const modeText = s.mode === 'fts5' ? 'FTS5 全文索引' : 'LIKE 回退匹配';
    const tok = s.tokenizer ? (' · 分词器 ' + s.tokenizer) : '';
    const rebuilding = !!S.searchRebuilding;
    return '<section class="pref-card" id="search-index-card">' +
      '<div class="pref-row"><div><div class="pref-title">全文搜索索引</div><div class="pref-desc">索引保存在本机 SQLite 中，可由邮件数据随时重建；重建期间不影响收信与阅读。当前模式：' + esc(modeText) + esc(tok) + '。</div></div>' +
      '<span class="pill-status' + esc(s.cls) + '">' + esc(rebuilding ? '重建中' : s.label) + '</span></div>' +
      (s.desc ? '<p class="help search-status-desc">' + esc(s.desc) + '</p>' : '') +
      (s.error ? '<p class="form-error search-error" role="alert">' + esc(String(s.error)) + '</p>' : '') +
      '<div class="pref-actions"><span class="help">中文短词或索引不可用时会自动使用参数化 LIKE 搜索。</span>' +
      '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="search-rebuild"' + (rebuilding ? ' disabled' : '') + '>' + I('refresh', rebuilding ? 'spin' : 'ic-sm') + (rebuilding ? '正在重建…' : '重建索引') + '</button></div></section>';
  }

  function updatePrivacyCardDom() {
    const el = $id('privacy-card');
    if (el) el.outerHTML = renderPrivacyCardHtml();
  }

  function updateSearchCardDom() {
    const el = $id('search-index-card');
    if (el) el.outerHTML = renderSearchCardHtml();
  }

  function showAllowlistError(msg) {
    const el = $id('allowlist-error');
    if (!el) { toast(msg, 'error', 3600); return; }
    el.textContent = msg || '';
    el.hidden = !msg;
  }

  async function setPrivacyPolicy(btn, policy) {
    if (!['load', 'prompt', 'block'].includes(policy) || !XM.savePreferences) return;
    if (S.settingsPrefs && S.settingsPrefs.privacy_images === policy) return;
    btn.disabled = true;
    try {
      await XM.savePreferences({ privacy_images: policy });
      toast('远程图片策略已更新为「' + privacyPolicyLabel(policy) + '」', 'success', 2400);
      updatePrivacyCardDom();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '保存图片策略失败', 'error', 4000);
    }
  }

  async function addAllowlistEmail(btn) {
    if (!XM.savePreferences || btn.disabled) return;
    const inp = $id('allowlist-email');
    const raw = inp ? inp.value.trim().toLowerCase() : '';
    showAllowlistError('');
    if (!raw) {
      showAllowlistError('请输入要允许的邮箱地址');
      if (inp) inp.focus();
      return;
    }
    if (!/^[^@\s<>]+@[^@\s<>]+$/.test(raw)) {
      showAllowlistError('请输入完整的邮箱地址，例如 name@example.com');
      if (inp) inp.focus();
      return;
    }
    const cur = Array.isArray(S.settingsPrefs && S.settingsPrefs.image_allowlist) ? S.settingsPrefs.image_allowlist : [];
    if (cur.includes(raw)) {
      showAllowlistError('该地址已在白名单中');
      return;
    }
    btn.disabled = true;
    try {
      await XM.savePreferences({ image_allowlist: cur.concat([raw]) });
      toast('已将 ' + raw + ' 加入图片白名单', 'success', 2600);
      updatePrivacyCardDom();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) showAllowlistError(e.message || '添加白名单失败');
    }
  }

  async function removeAllowlistEmail(btn, email) {
    if (!XM.savePreferences) return;
    const cur = Array.isArray(S.settingsPrefs && S.settingsPrefs.image_allowlist) ? S.settingsPrefs.image_allowlist : [];
    const target = String(email || '').toLowerCase();
    if (!cur.includes(target)) return;
    btn.disabled = true;
    try {
      await XM.savePreferences({ image_allowlist: cur.filter((x) => x !== target) });
      toast('已移出图片白名单', 'success', 2200);
      updatePrivacyCardDom();
    } catch (e) {
      btn.disabled = false;
      if (e.status !== 401) toast(e.message || '移出白名单失败', 'error', 3500);
    }
  }

  async function reloadPrivacyCard() {
    if (XM.loadPreferences) await XM.loadPreferences();
    if (S.settingsOpen && S.settingsTab === 'appearance') updatePrivacyCardDom();
  }

  async function reloadSearchCard() {
    if (XM.loadCapabilities) await XM.loadCapabilities();
    if (S.settingsOpen && S.settingsTab === 'appearance') updateSearchCardDom();
  }

  async function rebuildIndex(btn) {
    if (S.searchRebuilding || !XM.rebuildSearchIndex) return;
    S.searchRebuilding = true;
    if (S.settingsOpen && S.settingsTab === 'appearance') updateSearchCardDom();
    try {
      const status = await XM.rebuildSearchIndex();
      const st = status && status.status;
      let msg = '搜索索引已重建';
      if (st === 'building') msg = '正在后台重建搜索索引';
      else if (!(status && status.available) && st !== 'ready') msg = '已请求重建搜索索引，当前仍使用回退搜索';
      toast(msg, status && status.available ? 'success' : 'info', 3200);
      if (XM.loadCapabilities) await XM.loadCapabilities();
    } catch (e) {
      if (e.status !== 401) toast(e.message || '重建搜索索引失败', 'error', 4000);
    } finally {
      S.searchRebuilding = false;
      if (S.settingsOpen && S.settingsTab === 'appearance') updateSearchCardDom();
    }
  }

  function renderAppearancePane() {
    const pref = XM.getThemePref();
    const themes = (XM.getThemeList && XM.getThemeList()) || [
      { id: 'auto', label: '跟随系统', desc: '随操作系统自动切换', swatch: ['#ece8dd', '#0c1210'], accent: '#1f5d4d' },
      { id: 'light', label: '米白', desc: '暖纸底色与森林绿', swatch: ['#ece8dd', '#fffdf8'], accent: '#1f5d4d' },
      { id: 'dark', label: '深林', desc: '深绿暗色', swatch: ['#0c1210', '#141c18'], accent: '#5cb598' },
    ];
    let themeHtml = '';
    themes.forEach((t) => {
      const sw = t.swatch || ['#ece8dd', '#fffdf8'];
      const on = pref === t.id;
      let preview;
      if (t.id === 'auto') {
        preview = '<span class="theme-preview" style="background:linear-gradient(135deg,' + sw[0] + ' 0 50%,' + sw[1] + ' 50% 100%)">' +
          '<span class="tp-card" style="background:#fffdf8"></span><span class="tp-accent" style="background:' + (t.accent || '#1f5d4d') + '"></span></span>';
      } else {
        preview = '<span class="theme-preview" style="background:' + sw[0] + '">' +
          '<span class="tp-card" style="background:' + sw[1] + '"></span><span class="tp-accent" style="background:' + (t.accent || '#1f5d4d') + '"></span></span>';
      }
      themeHtml += '<button type="button" class="theme-option' + (on ? ' active' : '') + '" data-settings-action="theme" data-pref="' + esc(t.id) + '" aria-pressed="' + (on ? 'true' : 'false') + '" aria-label="' + esc(t.label + (t.desc ? '：' + t.desc : '')) + '" title="' + esc(t.desc || t.label) + '">' +
        preview + '<span class="theme-option-name">' + esc(t.label) + '</span>' +
        '<span class="theme-option-check" aria-hidden="true">' + I('check', 'ic-sm') + '</span></button>';
    });
    const sig = XM.getSignature ? XM.getSignature() : '';
    const supported = typeof Notification !== 'undefined';
    const perm = supported ? Notification.permission : 'unsupported';
    const notifyOn = XM.notifyPref();
    let notifyHtml = '';
    if (!supported) {
      notifyHtml = '<div class="pref-row"><div><div class="pref-title">新邮件桌面通知</div><div class="pref-desc">当前浏览器不支持桌面通知。</div></div></div>';
    } else if (perm === 'granted') {
      notifyHtml = '<div class="pref-row"><div><div class="pref-title">新邮件桌面通知</div><div class="pref-desc">仅当页面在后台时提醒新邮件；点击通知会回到 X-Mail 并打开该邮件。浏览器标签页需保持打开。</div></div>' +
        '<label class="switch"><input type="checkbox" id="pref-notify"' + (notifyOn ? ' checked' : '') + '><span class="switch-track" aria-hidden="true"></span><span class="sr-only">开启新邮件桌面通知</span></label></div>';
    } else if (perm === 'denied') {
      notifyHtml = '<div class="pref-row"><div><div class="pref-title">新邮件桌面通知</div><div class="pref-desc">通知权限已被浏览器阻止。请在浏览器地址栏的网站设置中允许通知，然后刷新页面。</div></div><span class="pill-status">已阻止</span></div>';
    } else {
      notifyHtml = '<div class="pref-row"><div><div class="pref-title">新邮件桌面通知</div><div class="pref-desc">需要浏览器授权。开启后仅在页面处于后台时提醒新邮件，不会发送到任何第三方。</div></div>' +
        '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="notify-enable">' + I('bell', 'ic-sm') + '开启通知</button></div>';
    }
    const threadsOn = XM.threadsEnabled ? XM.threadsEnabled() : true;
    return '<div class="settings-pane">' +
      '<h4>外观与偏好</h4>' +
      '<p class="lead">主题、签名、通知与会话聚合保存在当前浏览器；远程图片隐私、全文搜索索引与翻译设置保存在服务器，所有设备共享。</p>' +
      '<section class="pref-card"><div class="pref-row"><div><div class="pref-title">主题</div><div class="pref-desc">选择界面配色；跟随系统会按操作系统的深浅色自动切换。主题保存在当前浏览器。</div></div></div>' +
      '<div class="theme-grid" role="group" aria-label="主题">' + themeHtml + '</div></section>' +
      '<section class="pref-card"><div class="pref-row"><div><div class="pref-title">邮件签名</div><div class="pref-desc">纯文本，最多 2000 字。写新邮件、回复或转发时自动插入到引用上方。</div></div></div>' +
      '<textarea class="input pref-textarea" id="pref-signature" rows="4" maxlength="2000" placeholder="例如：林见 · 产品设计&#10;studio-north.com" aria-label="邮件签名">' + esc(sig) + '</textarea>' +
      '<div class="pref-actions"><span class="field-hint" id="pref-sig-hint">' + sig.length + ' / 2000 · 输入后自动保存</span><button type="button" class="btn btn-primary btn-sm" data-settings-action="save-signature">保存签名</button></div></section>' +
      '<section class="pref-card">' + notifyHtml + '</section>' +
      '<section class="pref-card"><div class="pref-row"><div><div class="pref-title">会话聚合</div><div class="pref-desc">把同一主题的往来邮件合并为一个会话；关闭后按单封显示。也可在列表上方随时切换。</div></div>' +
      '<label class="switch"><input type="checkbox" id="pref-threads"' + (threadsOn ? ' checked' : '') + '><span class="switch-track" aria-hidden="true"></span><span class="sr-only">开启会话聚合</span></label></div></section>' +
      renderPrivacyCardHtml() +
      renderSearchCardHtml() +
      '</div>';
  }

  let sigTimer = null;
  let sigPending = null;
  function flushSignatureSave() {
    if (sigPending == null) return;
    const val = XM.setSignature(sigPending);
    sigPending = null;
    clearTimeout(sigTimer);
    sigTimer = null;
    const h = $id('pref-sig-hint');
    if (h) h.textContent = val.length + ' / 2000 · 已保存';
  }

  function updateThemeSeg() {
    if (!S.settingsOpen) return;
    const pref = XM.getThemePref();
    document.querySelectorAll('#modal-root [data-settings-action="theme"]').forEach((b) => {
      const on = b.dataset.pref === pref;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }
  XM.events.on('settings:theme-changed', function () { updateThemeSeg(); });
  XM.events.on('sse:rules', function () {
    if (S.settingsOpen && S.settingsTab === 'rules' && !S.settingsRuleEdit && !S.settingsRuleProgress && XM.reloadSettingsRules) {
      XM.reloadSettingsRules();
    }
  });
  XM.events.on('sse:translation', function (msg) {
    // 走默认槽属性（保持单槽测试或外部覆盖可生效），默认槽再同步派发到总线恰好一次
    if (XM.onTranslationEvent) XM.onTranslationEvent(msg);
  });

  async function enableNotify(btn) {
    if (typeof Notification === 'undefined') return;
    btn.disabled = true;
    try {
      const perm = await Notification.requestPermission();
      if (perm === 'granted') {
        XM.setNotifyPref(true);
        const latest = S.overview && S.overview.latest_inbox;
        if (latest) { try { localStorage.setItem('xmail.notifyLastId', String(latest.id)); localStorage.setItem('xmail.notifyLastTs', String(latest.date_ts || 0)); } catch (e) { /* ignore */ } }
        toast('已开启新邮件通知', 'success', 2400);
        XM.schedulePoll();
      } else if (perm === 'denied') {
        toast('通知权限被拒绝，可在浏览器网站设置中重新允许', 'info', 4500);
      } else {
        toast('未获得通知权限', 'info', 2600);
      }
    } catch (e) {
      toast('无法请求通知权限', 'error', 3000);
    }
    if (S.settingsOpen && S.settingsTab === 'appearance') renderSettings();
  }

  function saveSignature(btn) {
    const ta = $id('pref-signature');
    if (!ta) return;
    clearTimeout(sigTimer);
    sigTimer = null;
    sigPending = null;
    const val = XM.setSignature(ta.value);
    const hint = $id('pref-sig-hint');
    if (hint) hint.textContent = val.length + ' / 2000 · 已保存';
    if (btn) toast('签名已保存', 'success', 1800);
  }

  /* ---------- 帮助弹窗 ---------- */
  function openHelp() {
    flushSignatureSave();
    let kbd = '';
    SHORTCUTS.forEach((k) => { kbd += '<span class="kbd-item"><kbd class="key">' + esc(k[0]) + '</kbd><span>' + esc(k[1]) + '</span></span>'; });
    let syn = '';
    SEARCH_SYNTAX.forEach((s) => { syn += '<div class="syntax-item"><code>' + esc(s[0]) + '</code><span>' + esc(s[1]) + '</span></div>'; });
    const html = '<div class="modal-backdrop" data-help-backdrop>' +
      '<div class="modal help-modal" role="dialog" aria-modal="true" aria-labelledby="help-title">' +
      '<div class="modal-head"><div><h3 id="help-title">快捷键与搜索语法</h3><p class="sub">在邮件列表中直接按键即可；输入框内不触发快捷键。</p></div>' +
      '<button type="button" class="modal-close" data-help-action="close" aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="modal-body">' +
      '<h5 class="help-h">键盘快捷键</h5><div class="kbd-list">' + kbd + '</div>' +
      '<h5 class="help-h">高级搜索</h5><p class="help-p">在搜索框输入关键词，可组合多个条件（最多 8 个），例如 <code>from:github is:unread has:attachment</code>。未识别的操作符按普通关键词处理；点击搜索框右侧的筛选按钮可组合发件人、收件人、主题、正文、日期、大小、附件、标签、已读与星标等结构化条件，并保存为智能视图。</p>' +
      '<div class="syntax-list">' + syn + '</div>' +
      '<h5 class="help-h">使用提示</h5><ul class="help-tips">' +
      '<li>侧栏可在收件箱、已发送、归档、垃圾邮件、废纸篓、稍后提醒和自定义文件夹之间切换；移动端右滑加星标、左滑归档。</li>' +
      '<li>标签与智能视图在「设置 → 标签与视图」中管理；可在阅读器、批量操作栏为邮件添加或移除标签，保存的筛选条件会出现在侧栏。</li>' +
      '<li>过滤规则在「设置 → 过滤规则」中创建：支持全部/任一条件、多个动作、顺序调整、命中后停止、预览影响与批量应用；同页可管理发件人屏蔽名单。</li>' +
      '<li>阅读器菜单可屏蔽发件人、静音会话、稍后提醒与退订；带退订头的邮件会显示单独的退订入口，一键退订需确认后由服务器提交固定请求。</li>' +
      '<li>列表上方「全部已读」会按当前视图、搜索、分类、账户、文件夹或筛选条件范围标记全部未读；会话聚合默认开启，勾选后可「选择全部 N 封」跨页批量处理。</li>' +
      '<li>在废纸篓里再次删除会彻底清除邮件；阅读窗支持附件预览、打包下载 ZIP、导出 .eml 与打印。</li>' +
      '<li>写信后 5 秒内可撤销发送；关闭写信窗会自动保存草稿到本机浏览器。</li>' +
      '<li>远程图片策略在「设置 → 外观与偏好」中配置：始终加载、询问或全部阻止，并可维护按发件地址精确匹配的白名单。</li>' +
      '<li>页面在后台且开启通知时，新邮件到达会弹出桌面通知；被屏蔽或静音的会话不会提醒。</li>' +
      '</ul></div></div></div>';
    openModal(html, 'help');
  }
  function closeHelp() { closeModal(); }
  XM.openHelp = openHelp;
  XM.closeHelp = closeHelp;

  function openRuleForSender(email) {
    const addr = String(email || '').trim();
    if (!addr) return;
    if (XM.featureEnabled && !XM.featureEnabled('rules_v2')) return;
    const rulesReady = openSettings('rules');
    S.settingsRules = S.settingsRules || [];
    S.settingsRuleEdit = {
      id: 0, name: '来自 ' + addr, account_id: S.accountId != null ? Number(S.accountId) : 0,
      conditions: [{ field: 'from', op: 'contains', value: addr }],
      match: 'all',
      actions: [{ type: 'category', value: (CATS[0] && CATS[0].key) || 'important' }],
      stop_processing: true,
    };
    renderSettings();
    const focusField = () => {
      if (!S.settingsOpen || S.settingsTab !== 'rules' || !S.settingsRuleEdit || S.settingsRuleEdit.id) return;
      const el = document.querySelector('#rule-cond-list .rule-cond-value');
      if (el) { try { el.focus(); el.select(); } catch (e) { /* ignore */ } }
    };
    setTimeout(focusField, 30);
    if (rulesReady && typeof rulesReady.then === 'function') {
      rulesReady.then(() => setTimeout(focusField, 0)).catch(() => {});
    }
  }
  XM.openRuleForSender = openRuleForSender;

  /* ---------- 关于 ---------- */
  function renderAboutPane() {
    const brandSvg = '<svg viewBox="0 0 40 40" fill="none"><rect x="2" y="2" width="36" height="36" rx="11" fill="currentColor"/><path d="M12 14.5 20 21l8-6.5M12 26.5l5.4-4.6M28 26.5l-5.4-4.6" stroke="#16241f" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    let kbd = '';
    SHORTCUTS.forEach((k) => { kbd += '<span class="kbd-item"><kbd class="key">' + esc(k[0]) + '</kbd><span>' + esc(k[1]) + '</span></span>'; });
    return '<div class="settings-pane">' +
      '<div class="about-hero"><span class="brand-mark" aria-hidden="true">' + brandSvg + '</span>' +
      '<div><h4>X-Mail</h4><p>聚合邮箱 · 版本 1.0.0</p></div></div>' +
      '<p class="lead">把所有邮箱收进一个安静、清晰的收件箱。自动分类、验证码直达，邮件保存在你自己的服务器上。</p>' +
      '<div class="about-list">' +
      '<div class="about-item">' + I('inbox', 'ic-sm') + '<div><b>多账户统一收件箱</b> · 支持 QQ、163、126、Yeah、139、企业邮箱、Gmail、Outlook、iCloud、Yahoo、阿里邮箱、新浪邮箱以及任意自定义 IMAP/SMTP 服务器。</div></div>' +
      '<div class="about-item">' + I('sparkles', 'ic-sm') + '<div><b>智能整理</b> · 自动识别重要、验证码、账单、通知、推广与社交邮件，并提取验证码一键复制；同一主题的往来按会话聚合。</div></div>' +
      '<div class="about-item">' + I('languages', 'ic-sm') + '<div><b>邮件翻译</b> · 支持百度翻译与 OpenAI 兼容的自选翻译平台，阅读器可按需把邮件主题与正文译为所选语言，并一键在原文与译文之间切换；译文缓存于本机数据库，仅点击翻译时才发送内容。</div></div>' +
      '<div class="about-item">' + I('shield', 'ic-sm') + '<div><b>安全渲染</b> · 邮件正文经过白名单清洗后放在沙箱 iframe 中显示；远程图片可选始终加载、询问或全部阻止，并支持按发件地址精确白名单。</div></div>' +
      '<div class="about-item">' + I('lock', 'ic-sm') + '<div><b>本地优先</b> · 授权码与 OAuth 令牌使用 AES-256-GCM 加密保存；邮件缓存在本机 SQLite 与 .eml 文件中，除你主动点击翻译会调用当前翻译平台外，不经过任何第三方。草稿、签名与浏览器偏好只保存在当前浏览器；图片隐私、搜索索引与翻译设置由服务器保存，所有设备共享。</div></div>' +
      '<div class="about-item">' + I('send', 'ic-sm') + '<div><b>多账户发信</b> · 支持回复、回复全部、转发原附件与 5 秒撤销发送；发出的邮件会保存到已发送文件夹，并在下次同步时与服务器合并去重。</div></div>' +
      '<div class="about-item">' + I('folder', 'ic-sm') + '<div><b>文件夹与归档</b> · 同步已发送、归档、垃圾邮件、废纸篓与各账户自定义文件夹，支持归档、移动、标为垃圾/非垃圾；附件可在线预览、打包下载 ZIP，邮件可导出 .eml 或打印。</div></div>' +
      '<div class="about-item">' + I('filter', 'ic-sm') + '<div><b>过滤规则与收件箱治理</b> · 规则支持全部/任一条件、顺序匹配、多个动作、预览与批量应用；可屏蔽发件人、静音会话、稍后提醒、从退订头一键退订，并用标签与智能视图整理邮件。</div></div>' +
      '<div class="about-item">' + I('search', 'ic-sm') + '<div><b>高级检索与实时同步</b> · 结构化筛选与全文搜索索引（不可用时自动回退 LIKE）；同步完成时通过 SSE 即时刷新界面。</div></div>' +
      '</div>' +
      '<h5 style="margin:16px 0 6px;font-size:13px">键盘快捷键</h5>' +
      '<div class="kbd-list">' + kbd + '</div>' +
      '<div class="settings-actions-row" style="justify-content:flex-start"><button type="button" class="btn btn-secondary btn-sm" data-settings-action="open-help">' + I('help', 'ic-sm') + '搜索语法与使用提示</button></div>' +
      '</div>';
  }

  /* ---------- 事件 ---------- */
  function refreshSettingsTab(key) {
    if (key && key !== S.settingsTab) return false;
    if (!S.settingsOpen) return false;
    renderSettings();
    return true;
  }

  function delegateTabHandler(hookName, args, matchCurrentTab) {
    if (!XM.settingsTabs) return false;
    const list = XM.settingsTabs.list();
    for (const t of list) {
      if (matchCurrentTab && t.key !== S.settingsTab) continue;
      const fn = t[hookName];
      if (typeof fn !== 'function') continue;
      if (fn.apply(null, args) === true) return true;
    }
    return false;
  }

  let settingsBound = false;

  function registerBuiltinSettingsTabs() {
    if (!XM.settingsTabs) return;
    const reg = (key, extra) => {
      const meta = TAB_META[key];
      if (key === 'organize' && XM.settingsTabs.get('organize')) return;
      XM.settingsTabs.register(Object.assign({ key, label: meta.label, icon: meta.icon, order: meta.order }, extra || {}));
    };

    reg('accounts', {
      render: () => renderAccountsPane(),
      onAction: (action, btn, id) => {
        if (action === 'add') { S.settingsOpen = false; if (XM.openWizard) XM.openWizard(); return true; }
        if (action === 'sync') { settingsSync(btn, id); return true; }
        if (action === 'edit') { settingsEdit(id); return true; }
        if (action === 'toggle') { settingsToggle(btn, id); return true; }
        if (action === 'delete') { settingsDelete(btn, id); return true; }
        return false;
      },
    });

    reg('rules', {
      visible: () => !(XM.featureEnabled && !XM.featureEnabled('rules_v2')) || !(XM.featureEnabled && !XM.featureEnabled('sender_blocks')),
      render: () => renderRulesPane(),
      load: () => {
        const jobs = [];
        if (!XM.featureEnabled || XM.featureEnabled('rules_v2')) jobs.push(loadRules());
        if (!XM.featureEnabled || XM.featureEnabled('sender_blocks')) jobs.push(loadBlocksForPane());
        return Promise.all(jobs);
      },
      onAction: (action, btn, id) => {
        const ruleAction = typeof action === 'string' && action.indexOf('rule-') === 0;
        const blockAction = typeof action === 'string' && action.indexOf('block-') === 0 || action === 'blocks-reload';
        if (ruleAction && !( !XM.featureEnabled || XM.featureEnabled('rules_v2') )) return true;
        if (blockAction && !( !XM.featureEnabled || XM.featureEnabled('sender_blocks') )) return true;
        if (action === 'rule-toggle') return true;
        if (action === 'rule-new') { newRule(); return true; }
        if (action === 'rule-edit') { editRule(id); return true; }
        if (action === 'rule-cancel') { S.settingsRuleEdit = null; renderSettings(); return true; }
        if (action === 'rule-save') { saveRule(btn, id); return true; }
        if (action === 'rule-delete') { deleteRule(id); return true; }
        if (action === 'rule-apply') { applyRule(id); return true; }
        if (action === 'rule-cond-add') { addRuleCondRow(); return true; }
        if (action === 'rule-cond-remove') { removeRuleRow(btn, 'cond'); return true; }
        if (action === 'rule-act-add') { addRuleActRow(); return true; }
        if (action === 'rule-act-remove') { removeRuleRow(btn, 'act'); return true; }
        if (action === 'rule-preview') { previewRule(btn); return true; }
        if (action === 'rule-priority-up') { moveRule(id, -1); return true; }
        if (action === 'rule-priority-down') { moveRule(id, 1); return true; }
        if (action === 'block-add') { addBlock(btn); return true; }
        if (action === 'block-delete') { deleteBlock(btn, id); return true; }
        if (action === 'blocks-reload') { reloadBlocks(); return true; }
        return false;
      },
      onInput: (target) => {
        if (target.closest && target.closest('#rule-form')) {
          hideRuleError();
          clearRulePreview();
          return true;
        }
        if (target.closest && target.closest('#block-form')) { showBlockError(''); return true; }
        return false;
      },
      onChange: (target) => {
        if (target.closest && target.closest('#rule-form')) {
          hideRuleError();
          clearRulePreview();
        }
        if (target.dataset && target.dataset.settingsAction === 'rule-toggle') {
          toggleRule(Number(target.dataset.id), target.checked);
          return true;
        }
        if (target.id === 'rule-account') { onRuleAccountChange(); return true; }
        if (target.classList && target.classList.contains('rule-cond-field')) {
          refreshRuleCondRow(target.closest('[data-rule-cond]'));
          return true;
        }
        if (target.classList && target.classList.contains('rule-act-type')) {
          refreshRuleActRow(target.closest('[data-rule-act]'));
          return true;
        }
        if (target.id === 'block-kind') {
          const valEl = $id('block-value');
          if (valEl) valEl.placeholder = target.value === 'domain' ? 'example.com' : 'name@example.com';
          showBlockError('');
          return true;
        }
        return false;
      },
      onKeydown: (e, root) => {
        if (e.key !== 'Enter') return false;
        if (e.target.id === 'block-value') {
          e.preventDefault();
          const btn = root.querySelector('[data-settings-action="block-add"]');
          if (btn) addBlock(btn);
          return true;
        }
        return false;
      },
    });

    // 兜底 organize：未加载 labels.js 的环境仍保持该 Tab 存在与可点
    reg('organize', {
      render: () => (XM.renderOrganizePane ? XM.renderOrganizePane() : '<div class="settings-pane"><h4>标签与视图</h4></div>'),
      load: () => (XM.refreshLabelsViews ? Promise.resolve(XM.refreshLabelsViews()) : null),
      onAction: (action, btn) => {
        if (typeof action === 'string' && action.indexOf('org-') === 0) {
          if (XM.handleOrganizeAction) XM.handleOrganizeAction(btn);
          return true;
        }
        return false;
      },
    });

    reg('translation', {
      feature: 'translation',
      render: () => renderTranslationPane(),
      load: () => loadTranslation(),
      onAction: (action, btn) => {
        if (action === 'translation-reload') { loadTranslation(true, { discardDirty: true }); return true; }
        if (action === 'save-translation') { saveTranslationSettings(btn); return true; }
        return false;
      },
      onChange: (target) => {
        if (target.id === 'translation-provider') { switchTranslationProvider(target); return true; }
        return false;
      },
    });

    reg('appearance', {
      render: () => renderAppearancePane(),
      load: () => loadPrefsAndCapsForPane(),
      onAction: (action, btn) => {
        if ((action === 'privacy-policy' || action === 'allowlist-add' || action === 'allowlist-remove' || action === 'privacy-reload') && XM.featureEnabled && !XM.featureEnabled('privacy_images')) return true;
        if (action === 'privacy-policy') { setPrivacyPolicy(btn, btn.dataset.policy || ''); return true; }
        if (action === 'allowlist-add') { addAllowlistEmail(btn); return true; }
        if (action === 'allowlist-remove') { removeAllowlistEmail(btn, btn.dataset.email || ''); return true; }
        if (action === 'privacy-reload') { reloadPrivacyCard(); return true; }
        if (action === 'search-reload') { reloadSearchCard(); return true; }
        if (action === 'search-rebuild') { rebuildIndex(btn); return true; }
        if (action === 'theme') { XM.applyTheme(btn.dataset.pref || 'auto'); return true; }
        if (action === 'notify-enable') { enableNotify(btn); return true; }
        if (action === 'save-signature') { saveSignature(btn); return true; }
        return false;
      },
      onInput: (target) => {
        if (target.id === 'allowlist-email') { showAllowlistError(''); return true; }
        if (target.id !== 'pref-signature') return false;
        const val = target.value.slice(0, 2000);
        const hint = $id('pref-sig-hint');
        if (hint) hint.textContent = val.length + ' / 2000 · 正在保存…';
        sigPending = val;
        clearTimeout(sigTimer);
        sigTimer = setTimeout(flushSignatureSave, 450);
        return true;
      },
      onChange: (target) => {
        if (target.id === 'pref-notify') {
          const on = target.checked;
          XM.setNotifyPref(on);
          if (on) {
            const latest = S.overview && S.overview.latest_inbox;
            if (latest) { try { localStorage.setItem('xmail.notifyLastId', String(latest.id)); localStorage.setItem('xmail.notifyLastTs', String(latest.date_ts || 0)); } catch (ex) { /* ignore */ } }
          }
          XM.schedulePoll();
          toast(on ? '已开启新邮件通知' : '已关闭新邮件通知', 'success', 1800);
          return true;
        }
        if (target.id === 'pref-threads') {
          const on = target.checked;
          if (XM.applyThreadsPref) XM.applyThreadsPref(on);
          toast(on ? '已开启会话聚合' : '已切换为单封显示', 'info', 1800);
          return true;
        }
        return false;
      },
      onKeydown: (e, root) => {
        if (e.key !== 'Enter' || e.target.id !== 'allowlist-email') return false;
        e.preventDefault();
        const btn = root.querySelector('[data-settings-action="allowlist-add"]');
        if (btn) addAllowlistEmail(btn);
        return true;
      },
    });

    reg('oauth', {
      render: () => renderOAuthPane(),
      load: (opts) => {
        if (opts.initial || !S.settingsData.oauth) loadOAuth();
        return undefined;
      },
      onAction: (action, btn) => {
        if (action === 'reload-oauth') { S.settingsData.error = ''; loadOAuth(); return true; }
        if (action === 'copy-redirect') {
          const o = S.settingsData.oauth;
          if (o && o.redirect_uri) copyText(o.redirect_uri, '回调地址已复制');
          return true;
        }
        if (action === 'save-public-url') { savePublicUrl(btn); return true; }
        if (action === 'save-oauth') { saveOAuthProvider(btn.dataset.provider, btn); return true; }
        return false;
      },
    });

    reg('about', {
      render: () => renderAboutPane(),
      onAction: (action) => {
        if (action === 'open-help') { openHelp(); return true; }
        return false;
      },
    });
  }

  registerBuiltinSettingsTabs();

  function bindSettings() {
    const root = $id('modal-root');
    if (!root || settingsBound || (root.dataset && root.dataset.settingsBound === '1')) return;
    settingsBound = true;
    if (root.dataset) root.dataset.settingsBound = '1';
    root.addEventListener('click', (e) => {
      if (S.modalType === 'help') {
        if ((e.target.classList && e.target.classList.contains('modal-backdrop')) || e.target.closest('[data-help-action="close"]')) closeHelp();
        return;
      }
      if (S.modalType !== 'settings') return;
      if (e.target.classList && e.target.classList.contains('modal-backdrop')) { closeSettings(); return; }
      const tabBtn = e.target.closest('[data-settings-tab]');
      if (tabBtn) {
        const tab = tabBtn.dataset.settingsTab;
        if (tab === S.settingsTab || !settingsTabAvailable(tab)) return;
        flushSignatureSave();
        S.settingsTab = tab;
        S.settingsSig = '';
        S.settingsRuleEdit = null;
        S.settingsRulesError = '';
        S.settingsRuleProgressText = '';
        S.organizeError = '';
        renderSettings();
        if (tab === 'accounts') refreshSettingsAccounts();
        callTabLoad(XM.settingsTabs && XM.settingsTabs.get(S.settingsTab), false);
        return;
      }
      const btn = e.target.closest('[data-settings-action]');
      if (!btn) return;
      const action = btn.dataset.settingsAction;
      if (!action) return;
      if (action === 'close') { closeSettings(); return; }
      const id = Number(btn.dataset.id || 0);
      delegateTabHandler('onAction', [action, btn, id], false);
    });
    root.addEventListener('input', (e) => {
      if (S.modalType !== 'settings' || !e.target) return;
      delegateTabHandler('onInput', [e.target, e], true);
    });
    root.addEventListener('keydown', (e) => {
      if (S.modalType !== 'settings' || !e.target) return;
      delegateTabHandler('onKeydown', [e, root], true);
    });
    window.addEventListener('beforeunload', flushSignatureSave);
    root.addEventListener('change', (e) => {
      if (S.modalType !== 'settings' || !e.target) return;
      delegateTabHandler('onChange', [e.target, e], true);
    });
  }

  if (XM.events && typeof XM.events.on === 'function') {
    XM.events.on('capabilities:changed', () => {
      if (!S.settingsOpen) return;
      S.settingsTab = resolveSettingsTabKey(S.settingsTab);
      // 可见 Tab 集合或当前 Tab 可能变化：forceShell 重建左侧导航
      renderSettings({ forceShell: true });
    });
  }
  XM.renderSettings = renderSettings;
  XM.refreshSettingsTab = refreshSettingsTab;
  XM.renderTranslationPane = renderTranslationPane;
  XM.bindSettings = bindSettings;
})();
