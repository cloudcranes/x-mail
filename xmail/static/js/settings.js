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

  const TABS = [
    { key: 'accounts', label: '邮箱账户', icon: 'user' },
    { key: 'rules', label: '过滤规则', icon: 'filter' },
    { key: 'appearance', label: '外观与偏好', icon: 'sun' },
    { key: 'oauth', label: '授权登录', icon: 'key' },
    { key: 'about', label: '关于', icon: 'info' },
  ];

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

  function openSettings(tab) {
    if (S.modalType === 'compose') {
      if (XM.saveComposeDraftNow) XM.saveComposeDraftNow();
      S.compose = null;
    }
    if (S.modalType === 'wizard') S.wizard = null;
    S.settingsOpen = true;
    S.settingsTab = tab || 'accounts';
    S.settingsAccounts = null;
    S.settingsSig = '';
    S.settingsData = { oauth: null, loading: false, error: '' };
    S.settingsRuleEdit = null;
    S.settingsRulesError = '';
    S.settingsRuleProgress = '';
    S.settingsRuleProgressText = '';
    if (S.settingsTab === 'rules') S.settingsRules = null;
    settingsPaneTab = '';
    renderSettings({ forceShell: true });
    refreshSettingsAccounts();
    let rulesReady = null;
    if (S.settingsTab === 'rules') rulesReady = loadRules();
    if (S.settingsTab === 'oauth') loadOAuth();
    return rulesReady;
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
    let body = '';
    if (S.settingsTab === 'accounts') body = renderAccountsPane();
    else if (S.settingsTab === 'rules') body = renderRulesPane();
    else if (S.settingsTab === 'appearance') body = renderAppearancePane();
    else if (S.settingsTab === 'oauth') body = renderOAuthPane();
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
    TABS.forEach((t) => {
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

  function ruleAccountLabel(accountId) {
    const id = Number(accountId) || 0;
    if (!id) return '全部账户';
    const a = accountById(id);
    return a ? (a.display_name || a.email) : ('账户 #' + id);
  }

  function ruleFolderOptions(accountId) {
    const names = [];
    (S.overview.folders || []).forEach((f) => {
      if (f.role !== 'custom') return;
      if (accountId && Number(f.account_id) !== Number(accountId)) return;
      if (!names.includes(f.name)) names.push(f.name);
    });
    return names;
  }

  function ruleMoveOptionsHtml(accountId, current) {
    const cur = String(current || '');
    const opt = (value, label) => '<option value="' + esc(value) + '"' + (cur === value ? ' selected' : '') + '>' + esc(label) + '</option>';
    let html = opt('', '不移动') + opt('archive', '归档') + opt('junk', '垃圾邮件') + opt('trash', '废纸篓');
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

  function ruleFormHtml(rule) {
    const r = Object.assign({
      id: 0, name: '', account_id: 0, match_from: '', match_subject: '', match_to: '',
      match_has_attachment: 0, match_category: '', action_category: '', action_star: 0, action_seen: 0, action_move: '',
    }, rule || {});
    const sel = (a, b) => (String(a) === String(b) ? ' selected' : '');
    const accId = Number(r.account_id) || 0;
    let accOpts = '<option value="0"' + sel(accId, 0) + '>全部账户</option>';
    (S.overview.accounts || []).forEach((a) => {
      accOpts += '<option value="' + a.id + '"' + sel(accId, a.id) + '>' + esc(a.display_name || a.email) + '（' + esc(a.email) + '）</option>';
    });
    let matchCat = '<option value=""' + sel(r.match_category, '') + '>不限</option>';
    let actCat = '<option value=""' + sel(r.action_category, '') + '>不修改</option>';
    CATS.forEach((c) => {
      matchCat += '<option value="' + c.key + '"' + sel(r.match_category, c.key) + '>' + esc(c.label) + '</option>';
      actCat += '<option value="' + c.key + '"' + sel(r.action_category, c.key) + '>' + esc(c.label) + '</option>';
    });
    return '<form class="rule-form" id="rule-form" novalidate>' +
      '<h5>' + (r.id ? '编辑规则' : '新建规则') + '</h5>' +
      '<div class="form-grid-2">' +
      '<label class="field-stack"><span>规则名称</span><input class="input" id="rule-name" type="text" maxlength="80" placeholder="例如：GitHub 通知归档" value="' + esc(r.name) + '" autocomplete="off"></label>' +
      '<label class="field-stack"><span>适用账户</span><select class="input" id="rule-account">' + accOpts + '</select></label>' +
      '</div>' +
      '<div class="rule-form-section">匹配条件（全部满足）</div>' +
      '<div class="rule-grid-3">' +
      '<label class="field-stack"><span>发件人包含</span><input class="input" id="rule-match-from" type="text" maxlength="200" placeholder="例如：github.com" value="' + esc(r.match_from) + '" autocomplete="off"></label>' +
      '<label class="field-stack"><span>主题包含</span><input class="input" id="rule-match-subject" type="text" maxlength="200" placeholder="例如：invoice" value="' + esc(r.match_subject) + '" autocomplete="off"></label>' +
      '<label class="field-stack"><span>收件人包含</span><input class="input" id="rule-match-to" type="text" maxlength="200" placeholder="例如：me@example.com" value="' + esc(r.match_to) + '" autocomplete="off"></label>' +
      '<label class="field-stack"><span>附件条件</span><select class="input" id="rule-match-has-attachment">' +
      '<option value="0"' + sel(r.match_has_attachment, 0) + '>不限</option><option value="1"' + sel(r.match_has_attachment, 1) + '>含附件</option><option value="2"' + sel(r.match_has_attachment, 2) + '>无附件</option></select></label>' +
      '<label class="field-stack"><span>当前分类</span><select class="input" id="rule-match-category">' + matchCat + '</select></label>' +
      '</div>' +
      '<div class="rule-form-section">执行动作（至少一项）</div>' +
      '<div class="rule-grid-3">' +
      '<label class="field-stack"><span>设置分类</span><select class="input" id="rule-action-category">' + actCat + '</select></label>' +
      '<label class="field-stack"><span>星标</span><select class="input" id="rule-action-star"><option value="0"' + sel(r.action_star, 0) + '>不修改</option><option value="1"' + sel(r.action_star, 1) + '>加星标</option><option value="2"' + sel(r.action_star, 2) + '>取消星标</option></select></label>' +
      '<label class="field-stack"><span>已读状态</span><select class="input" id="rule-action-seen"><option value="0"' + sel(r.action_seen, 0) + '>不修改</option><option value="1"' + sel(r.action_seen, 1) + '>标为已读</option><option value="2"' + sel(r.action_seen, 2) + '>标为未读</option></select></label>' +
      '<label class="field-stack"><span>移动到</span><select class="input" id="rule-action-move">' + ruleMoveOptionsHtml(accId, r.action_move) + '</select></label>' +
      '</div>' +
      '<p class="helper rule-form-hint">选中「移动到」的账户后，只会处理该账户里存在目标文件夹的邮件；归档在缺少归档文件夹时会自动创建。规则只对收件箱里的邮件生效。</p>' +
      '<p class="form-error" id="rule-form-error" role="alert" hidden></p>' +
      '<div class="settings-actions-row rule-form-actions">' +
      '<button type="button" class="btn btn-secondary btn-sm" data-settings-action="rule-cancel">取消</button>' +
      '<button type="button" class="btn btn-primary btn-sm" data-settings-action="rule-save" data-id="' + (r.id || 0) + '">' + I('check', 'ic-sm') + '保存规则</button>' +
      '</div></form>';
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
      if (isNew) html += ruleFormHtml(edit);
      if (!rules.length && !isNew) {
        html += '<div class="empty-state" style="padding:28px 10px"><h3>还没有过滤规则</h3><p>创建规则后，新到的收件箱邮件会按顺序自动应用第一条命中的规则；也可以一键应用到现有邮件。</p></div>';
      }
      rules.forEach((rule) => {
        const editing = !!(edit && Number(edit.id) === Number(rule.id));
        const applying = S.settingsRuleProgress === ('apply:' + rule.id);
        html += '<div class="rule-card' + (rule.enabled ? '' : ' disabled') + '" data-rule-id="' + rule.id + '">' +
          '<div class="rule-head">' +
          '<strong class="rule-name">' + esc(rule.name || '未命名规则') + '</strong>' +
          '<span class="pill-status' + (rule.enabled ? ' ok' : '') + '">' + (rule.enabled ? '启用' : '已停用') + '</span>' +
          '<span class="rule-account">' + esc(ruleAccountLabel(rule.account_id)) + '</span>' +
          '<label class="switch rule-switch" title="' + (rule.enabled ? '点击停用' : '点击启用') + '"><input type="checkbox" data-settings-action="rule-toggle" data-id="' + rule.id + '"' + (rule.enabled ? ' checked' : '') + '><span class="switch-track" aria-hidden="true"></span><span class="sr-only">启用规则</span></label>' +
          '</div>' +
          '<div class="rule-summary">' + esc(rule.summary || '') + '</div>' +
          '<div class="rule-actions">' +
          '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="rule-edit" data-id="' + rule.id + '"' + (S.settingsRuleProgress ? ' disabled' : '') + '>' + I('edit', 'ic-sm') + '编辑</button>' +
          '<button type="button" class="btn btn-ghost btn-sm" data-settings-action="rule-apply" data-id="' + rule.id + '"' + (S.settingsRuleProgress ? ' disabled' : '') + '>' + I('play', 'ic-sm') + (applying ? '正在应用…' : '应用到现有邮件') + '</button>' +
          '<button type="button" class="btn btn-danger-ghost btn-sm" data-settings-action="rule-delete" data-id="' + rule.id + '"' + (S.settingsRuleProgress ? ' disabled' : '') + '>' + I('trash', 'ic-sm') + '删除</button>' +
          '</div>' +
          (editing ? ruleFormHtml(rule) : '') +
          '</div>';
      });
      if (S.settingsRuleProgress) {
        html += '<p class="help rule-progress" role="status">' + esc(S.settingsRuleProgressText || '正在应用规则…') + '</p>';
      }
      body = html;
    }
    return '<div class="settings-pane">' +
      '<div class="settings-head-row"><div><h4>过滤规则</h4></div>' +
      '<button type="button" class="btn btn-primary btn-sm" data-settings-action="rule-new"' + (S.settingsRuleEdit || S.settingsRuleProgress ? ' disabled' : '') + '>' + I('plus', 'ic-sm') + '新建规则</button></div>' +
      '<p class="lead">新邮件进入收件箱时，按从上到下的顺序应用第一条命中的启用规则，可自动分类、加星标、标为已读或移动到文件夹。「应用到现有邮件」只处理收件箱里的邮件，每批最多 200 封，可重复执行直到完成。</p>' +
      (S.settingsRulesError && S.settingsRules ? '<div class="callout error" style="margin-bottom:10px">' + I('alert-circle') + '<div>' + esc(S.settingsRulesError) + '</div></div>' : '') +
      body + '</div>';
  }

  function ruleVal(id) {
    const el = $id(id);
    return el ? String(el.value || '').trim() : '';
  }

  function collectRuleForm() {
    return {
      name: ruleVal('rule-name'),
      account_id: Number(ruleVal('rule-account') || 0),
      match_from: ruleVal('rule-match-from'),
      match_subject: ruleVal('rule-match-subject'),
      match_to: ruleVal('rule-match-to'),
      match_has_attachment: Number(ruleVal('rule-match-has-attachment') || 0),
      match_category: ruleVal('rule-match-category'),
      action_category: ruleVal('rule-action-category'),
      action_star: Number(ruleVal('rule-action-star') || 0),
      action_seen: Number(ruleVal('rule-action-seen') || 0),
      action_move: ruleVal('rule-action-move'),
    };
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

  async function saveRule(btn, ruleId) {
    if (btn.disabled) return;
    const payload = collectRuleForm();
    btn.disabled = true;
    try {
      if (ruleId) await api('/api/rules/' + ruleId, { method: 'PATCH', body: payload });
      else await api('/api/rules', { method: 'POST', body: payload });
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
    S.settingsRuleEdit = Object.assign({}, rule);
    renderSettings();
    setTimeout(() => {
      const el = $id('rule-name');
      if (el) { try { el.focus(); el.select(); } catch (e) { /* ignore */ } }
    }, 30);
  }

  function newRule() {
    S.settingsRuleEdit = {
      id: 0, name: '', account_id: S.accountId != null ? Number(S.accountId) : 0,
      match_from: '', match_subject: '', match_to: '', match_has_attachment: 0, match_category: '',
      action_category: '', action_star: 0, action_seen: 0, action_move: '',
    };
    renderSettings();
    setTimeout(() => {
      const el = $id('rule-name');
      if (el) { try { el.focus(); } catch (e) { /* ignore */ } }
    }, 30);
  }

  function onRuleAccountChange() {
    const accEl = $id('rule-account');
    const moveEl = $id('rule-action-move');
    if (!accEl || !moveEl) return;
    const current = moveEl.value;
    moveEl.innerHTML = ruleMoveOptionsHtml(Number(accEl.value || 0), current);
    moveEl.value = current;
  }

  async function applyRule(ruleId) {
    if (S.settingsRuleProgress) return;
    S.settingsRuleProgress = 'apply:' + ruleId;
    S.settingsRuleProgressText = '正在应用规则…';
    renderSettings();
    let updated = 0;
    let complete = false;
    let failed = '';
    try {
      for (let round = 0; round < 50; round++) {
        markLocalChange();
        const res = await api('/api/rules/' + ruleId + '/apply', { method: 'POST', body: {}, timeout: 120000 });
        const n = Number(res.updated) || 0;
        updated += n;
        const remaining = Number(res.remaining) || 0;
        S.settingsRuleProgressText = '已更新 ' + updated + ' 封' + (remaining > 0 ? ('，剩余 ' + remaining + ' 封…') : '');
        const el = document.querySelector('.rule-progress');
        if (el) el.textContent = S.settingsRuleProgressText;
        if (remaining <= 0) { complete = true; break; }
        if (n <= 0) break;
      }
    } catch (e) {
      failed = e.message || '应用失败';
      if (e.status !== 401) toast(failed, 'error', 5000);
    }
    markLocalChange();
    S.settingsRuleProgress = '';
    S.settingsRuleProgressText = '';
    if (updated) {
      if (XM.refreshOverviewOnly) await XM.refreshOverviewOnly();
      if (XM.refreshLoaded) await XM.refreshLoaded();
    }
    if (S.settingsOpen && S.settingsTab === 'rules') renderSettings();
    if (!failed) {
      toast(updated
        ? ('已把规则应用到 ' + updated + ' 封现有邮件' + (complete ? '' : '（未全部完成）'))
        : '没有需要更新的现有邮件', updated ? 'success' : 'info', 3000);
    }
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
    ['google', 'microsoft'].forEach((key) => {
      const p = (o.providers || {})[key];
      if (!p) return;
      const status = p.from_env
        ? '<span class="pill-status ok">由环境变量提供</span>'
        : (p.configured ? '<span class="pill-status ok">已配置</span>' : '<span class="pill-status">未配置</span>');
      const dis = p.from_env ? ' disabled' : '';
      let foot;
      if (p.from_env) {
        foot = '<p class="help" style="margin:10px 0 0">当前凭据来自服务器环境变量（XMAIL_GOOGLE_* / XMAIL_MICROSOFT_*），界面中的修改不会生效。</p>';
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

  /* ---------- 外观与偏好 ---------- */
  function renderAppearancePane() {
    const pref = XM.getThemePref();
    const segs = [['auto', '跟随系统', 'monitor'], ['light', '浅色', 'sun'], ['dark', '深色', 'moon']];
    let segHtml = '';
    segs.forEach((item) => {
      const on = pref === item[0];
      segHtml += '<button type="button" class="seg-btn' + (on ? ' active' : '') + '" data-settings-action="theme" data-pref="' + item[0] + '" aria-pressed="' + (on ? 'true' : 'false') + '">' + I(item[2], 'ic-sm') + '<span>' + item[1] + '</span></button>';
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
      '<p class="lead">以下偏好保存在当前浏览器中，不会上传到服务器。</p>' +
      '<section class="pref-card"><div class="pref-row"><div><div class="pref-title">主题</div><div class="pref-desc">跟随系统会自动匹配操作系统的深浅色设置。</div></div>' +
      '<div class="seg" role="group" aria-label="主题">' + segHtml + '</div></div></section>' +
      '<section class="pref-card"><div class="pref-row"><div><div class="pref-title">邮件签名</div><div class="pref-desc">纯文本，最多 2000 字。写新邮件、回复或转发时自动插入到引用上方。</div></div></div>' +
      '<textarea class="input pref-textarea" id="pref-signature" rows="4" maxlength="2000" placeholder="例如：林见 · 产品设计&#10;studio-north.com" aria-label="邮件签名">' + esc(sig) + '</textarea>' +
      '<div class="pref-actions"><span class="field-hint" id="pref-sig-hint">' + sig.length + ' / 2000 · 输入后自动保存</span><button type="button" class="btn btn-primary btn-sm" data-settings-action="save-signature">保存签名</button></div></section>' +
      '<section class="pref-card">' + notifyHtml + '</section>' +
      '<section class="pref-card"><div class="pref-row"><div><div class="pref-title">会话聚合</div><div class="pref-desc">把同一主题的往来邮件合并为一个会话；关闭后按单封显示。也可在列表上方随时切换。</div></div>' +
      '<label class="switch"><input type="checkbox" id="pref-threads"' + (threadsOn ? ' checked' : '') + '><span class="switch-track" aria-hidden="true"></span><span class="sr-only">开启会话聚合</span></label></div></section>' +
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
    document.querySelectorAll('#modal-root .seg-btn').forEach((b) => {
      const on = b.dataset.pref === pref;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }
  XM.onSettingsThemeChanged = function () { updateThemeSeg(); };

  async function enableNotify(btn) {
    if (typeof Notification === 'undefined') return;
    btn.disabled = true;
    try {
      const perm = await Notification.requestPermission();
      if (perm === 'granted') {
        XM.setNotifyPref(true);
        const latest = S.overview && S.overview.latest_inbox;
        if (latest) { try { localStorage.setItem('xmail.notifyLastId', String(latest.id)); } catch (e) { /* ignore */ } }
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
      '<h5 class="help-h">高级搜索</h5><p class="help-p">在搜索框输入关键词，可组合多个条件（最多 8 个），例如 <code>from:github is:unread has:attachment</code>。未识别的操作符按普通关键词处理。</p>' +
      '<div class="syntax-list">' + syn + '</div>' +
      '<h5 class="help-h">使用提示</h5><ul class="help-tips">' +
      '<li>侧栏可在收件箱、已发送、归档、垃圾邮件、废纸篓和自定义文件夹之间切换；移动端右滑加星标、左滑归档。</li>' +
      '<li>过滤规则在「设置 → 过滤规则」中创建，自动分类、加星标、标为已读或移动到文件夹。</li>' +
      '<li>列表上方「全部已读」会按当前视图、搜索、分类、账户或文件夹范围标记全部未读；会话聚合默认开启，勾选后可「选择全部 N 封」跨页批量处理。</li>' +
      '<li>在废纸篓里再次删除会彻底清除邮件；阅读窗支持附件预览、打包下载 ZIP、导出 .eml 与打印。</li>' +
      '<li>写信后 5 秒内可撤销发送；关闭写信窗会自动保存草稿到本机浏览器。</li>' +
      '<li>页面在后台且开启通知时，新邮件到达会弹出桌面通知。</li>' +
      '</ul></div></div></div>';
    openModal(html, 'help');
  }
  function closeHelp() { closeModal(); }
  XM.openHelp = openHelp;
  XM.closeHelp = closeHelp;

  function openRuleForSender(email) {
    const addr = String(email || '').trim();
    if (!addr) return;
    const rulesReady = openSettings('rules');
    S.settingsRules = S.settingsRules || [];
    S.settingsRuleEdit = {
      id: 0, name: '来自 ' + addr, account_id: S.accountId != null ? Number(S.accountId) : 0,
      match_from: addr, match_subject: '', match_to: '', match_has_attachment: 0, match_category: '',
      action_category: '', action_star: 0, action_seen: 0, action_move: '',
    };
    renderSettings();
    const focusField = () => {
      if (!S.settingsOpen || S.settingsTab !== 'rules' || !S.settingsRuleEdit || S.settingsRuleEdit.id) return;
      const el = $id('rule-match-from');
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
      '<p class="lead">把所有邮箱收进一个安静、清晰的收件箱。自动分类、验证码直达，邮件只保存在你自己的服务器上。</p>' +
      '<div class="about-list">' +
      '<div class="about-item">' + I('inbox', 'ic-sm') + '<div><b>多账户统一收件箱</b> · 支持 QQ、163、126、Yeah、企业邮箱、Gmail、Outlook、iCloud、Yahoo、阿里邮箱、新浪邮箱以及任意自定义 IMAP/SMTP 服务器。</div></div>' +
      '<div class="about-item">' + I('sparkles', 'ic-sm') + '<div><b>智能整理</b> · 自动识别重要、验证码、账单、通知、推广与社交邮件，并提取验证码一键复制；同一主题的往来按会话聚合。</div></div>' +
      '<div class="about-item">' + I('shield', 'ic-sm') + '<div><b>安全渲染</b> · 邮件正文经过白名单清洗后放在沙箱 iframe 中显示；远程图片默认加载，支持浅色与深色主题。</div></div>' +
      '<div class="about-item">' + I('lock', 'ic-sm') + '<div><b>本地优先</b> · 授权码与 OAuth 令牌使用 AES-256-GCM 加密保存；邮件缓存在本机 SQLite 与 .eml 文件中，不经过任何第三方。草稿、签名与偏好只保存在当前浏览器。</div></div>' +
      '<div class="about-item">' + I('send', 'ic-sm') + '<div><b>多账户发信</b> · 支持回复、回复全部、转发原附件与 5 秒撤销发送；发出的邮件会保存到已发送文件夹，并在下次同步时与服务器合并去重。</div></div>' +
      '<div class="about-item">' + I('folder', 'ic-sm') + '<div><b>文件夹与归档</b> · 同步已发送、归档、垃圾邮件、废纸篓与各账户自定义文件夹，支持归档、移动、标为垃圾/非垃圾；附件可在线预览、打包下载 ZIP，邮件可导出 .eml 或打印。</div></div>' +
      '<div class="about-item">' + I('filter', 'ic-sm') + '<div><b>过滤规则与实时提醒</b> · 按发件人、主题、收件人、附件与分类自动整理新邮件，也可一键应用到现有邮件；同步完成时通过 SSE 即时刷新界面。</div></div>' +
      '</div>' +
      '<h5 style="margin:16px 0 6px;font-size:13px">键盘快捷键</h5>' +
      '<div class="kbd-list">' + kbd + '</div>' +
      '<div class="settings-actions-row" style="justify-content:flex-start"><button type="button" class="btn btn-secondary btn-sm" data-settings-action="open-help">' + I('help', 'ic-sm') + '搜索语法与使用提示</button></div>' +
      '</div>';
  }

  /* ---------- 事件 ---------- */
  function bindSettings() {
    const root = $id('modal-root');
    if (!root) return;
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
        if (tab === S.settingsTab) return;
        flushSignatureSave();
        S.settingsTab = tab;
        S.settingsSig = '';
        S.settingsRuleEdit = null;
        S.settingsRulesError = '';
        renderSettings();
        if (tab === 'oauth' && !S.settingsData.oauth) loadOAuth();
        if (tab === 'accounts') refreshSettingsAccounts();
        if (tab === 'rules') loadRules();
        return;
      }
      const btn = e.target.closest('[data-settings-action]');
      if (!btn) return;
      const action = btn.dataset.settingsAction;
      if (action === 'rule-toggle') return;
      const id = Number(btn.dataset.id || 0);
      if (action === 'rule-new') { newRule(); return; }
      if (action === 'rule-edit') { editRule(id); return; }
      if (action === 'rule-cancel') { S.settingsRuleEdit = null; renderSettings(); return; }
      if (action === 'rule-save') { saveRule(btn, id); return; }
      if (action === 'rule-delete') { deleteRule(id); return; }
      if (action === 'rule-apply') { applyRule(id); return; }
      if (action === 'close') { closeSettings(); return; }
      if (action === 'add') { S.settingsOpen = false; XM.openWizard(); return; }
      if (action === 'sync') { settingsSync(btn, id); return; }
      if (action === 'edit') { settingsEdit(id); return; }
      if (action === 'toggle') { settingsToggle(btn, id); return; }
      if (action === 'delete') { settingsDelete(btn, id); return; }
      if (action === 'reload-oauth') { S.settingsData.error = ''; loadOAuth(); return; }
      if (action === 'copy-redirect') {
        const o = S.settingsData.oauth;
        if (o && o.redirect_uri) copyText(o.redirect_uri, '回调地址已复制');
        return;
      }
      if (action === 'save-public-url') { savePublicUrl(btn); return; }
      if (action === 'save-oauth') { saveOAuthProvider(btn.dataset.provider, btn); return; }
      if (action === 'theme') { XM.applyTheme(btn.dataset.pref || 'auto'); return; }
      if (action === 'notify-enable') { enableNotify(btn); return; }
      if (action === 'save-signature') { saveSignature(btn); return; }
      if (action === 'open-help') { openHelp(); return; }
    });
    root.addEventListener('input', (e) => {
      if (S.modalType !== 'settings' || !e.target) return;
      if (S.settingsTab === 'rules' && e.target.closest && e.target.closest('#rule-form')) hideRuleError();
      if (e.target.id !== 'pref-signature') return;
      const val = e.target.value.slice(0, 2000);
      const hint = $id('pref-sig-hint');
      if (hint) hint.textContent = val.length + ' / 2000 · 正在保存…';
      sigPending = val;
      clearTimeout(sigTimer);
      sigTimer = setTimeout(flushSignatureSave, 450);
    });
    window.addEventListener('beforeunload', flushSignatureSave);
    root.addEventListener('change', (e) => {
      if (S.modalType !== 'settings' || !e.target) return;
      if (S.settingsTab === 'rules') {
        if (e.target.closest && e.target.closest('#rule-form')) hideRuleError();
        if (e.target.dataset && e.target.dataset.settingsAction === 'rule-toggle') {
          toggleRule(Number(e.target.dataset.id), e.target.checked);
          return;
        }
        if (e.target.id === 'rule-account') { onRuleAccountChange(); return; }
      }
      if (e.target.id === 'pref-notify') {
        const on = e.target.checked;
        XM.setNotifyPref(on);
        if (on) {
          const latest = S.overview && S.overview.latest_inbox;
          if (latest) { try { localStorage.setItem('xmail.notifyLastId', String(latest.id)); } catch (ex) { /* ignore */ } }
          XM.schedulePoll();
        }
        toast(on ? '已开启新邮件通知' : '已关闭新邮件通知', 'success', 1800);
        return;
      }
      if (e.target.id === 'pref-threads') {
        const on = e.target.checked;
        if (XM.applyThreadsPref) XM.applyThreadsPref(on);
        toast(on ? '已开启会话聚合' : '已切换为单封显示', 'info', 1800);
      }
    });
  }

  XM.renderSettings = renderSettings;
  XM.bindSettings = bindSettings;
})();
