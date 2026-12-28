/* X-Mail · 治理：稍后提醒、屏蔽发件人、退订、图片隐私、偏好与能力 */
(function () {
  'use strict';

  const XM = window.XM;
  const { S, I, esc, $id, api, toast, confirmDialog, openModal, closeModal, markLocalChange, refreshOverviewOnly } = XM;

  function pad2(n) { return String(n).padStart(2, '0'); }
  function fmtLocal(d) {
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + 'T' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  function fmtShort(d) {
    const now = new Date();
    if (d.toDateString() === now.toDateString()) return '今天 ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    return (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }

  /* ---------- 偏好 / 能力 / 屏蔽列表 ---------- */
  async function loadPreferences() {
    try {
      const data = await api('/api/settings/preferences', { timeout: 8000 });
      S.preferences = data;
      S.settingsPrefs = data;
      S.settingsPrefsError = '';
      return data;
    } catch (e) {
      S.settingsPrefsError = e.message || '加载偏好设置失败';
      return null;
    }
  }
  XM.loadPreferences = loadPreferences;

  async function savePreferences(patch) {
    markLocalChange();
    S.localPrefsAt = Date.now();
    const data = await api('/api/settings/preferences', { method: 'PUT', body: patch });
    S.preferences = data;
    S.settingsPrefs = data;
    S.settingsPrefsError = '';
    return data;
  }
  XM.savePreferences = savePreferences;

  async function loadCapabilities() {
    try {
      const prevFeatures = JSON.stringify((S.capabilities && S.capabilities.features) || null);
      const data = await api('/api/capabilities', { timeout: 8000 });
      S.capabilities = data;
      S.settingsCaps = data;
      S.settingsCapsError = '';
      const nextFeatures = JSON.stringify((data && data.features) || null);
      if (prevFeatures !== nextFeatures && XM.events) XM.events.emit('capabilities:changed', data);
      return data;
    } catch (e) {
      S.settingsCapsError = e.message || '加载能力信息失败';
      return null;
    }
  }
  XM.loadCapabilities = loadCapabilities;

  async function rebuildSearchIndex() {
    markLocalChange();
    const status = await api('/api/search/rebuild', { method: 'POST', body: {} });
    S.capabilities = Object.assign({}, S.capabilities || {}, { search: status });
    S.settingsCaps = Object.assign({}, S.settingsCaps || {}, { search: status });
    return status;
  }
  XM.rebuildSearchIndex = rebuildSearchIndex;

  async function loadBlocks() {
    try {
      const data = await api('/api/blocks', { timeout: 8000 });
      S.settingsBlocks = (data && data.blocks) || [];
      S.settingsBlocksError = '';
      return S.settingsBlocks;
    } catch (e) {
      S.settingsBlocksError = e.message || '加载屏蔽列表失败';
      if (!S.settingsBlocks) S.settingsBlocks = [];
      return null;
    }
  }
  XM.loadBlocks = loadBlocks;

  const _onPreferencesEventImpl = async function (msg) {
    const capsJob = loadCapabilities();
    // 功能开关写入仅发布 scope=preferences（无本地回声时间戳）；其余本地偏好回声仍保持 1200ms 抑制
    const isFeatureFlagChange = !!(msg && msg.scope === 'preferences' && S.capabilities);
    if (S.localPrefsAt && Date.now() - S.localPrefsAt < 1200 && !isFeatureFlagChange) { await capsJob; return; }
    const data = await loadPreferences();
    await capsJob;
    if (data && S.settingsOpen && S.settingsTab === 'appearance' && XM.renderSettings) XM.renderSettings();
  };

  const _onSearchEventImpl = async function () {
    await loadCapabilities();
    if (S.settingsOpen && S.settingsTab === 'appearance' && XM.renderSettings) XM.renderSettings();
  };

  const _onBlocksEventImpl = async function () {
    if (S.localBlocksAt && Date.now() - S.localBlocksAt < 1200) return;
    await loadBlocks();
    if (S.settingsOpen && S.settingsTab === 'rules' && !S.settingsRuleEdit && XM.renderSettings) XM.renderSettings();
  };

  // SSE 事件只由 sse:<scope> 驱动（core.js 广播），避免经默认槽重复触发；
  // 同时订阅 blocks:event/preferences:event/search:event 供外部直接调用默认槽（向后兼容）。
  let lastSseBlocksAt = 0;
  let lastSsePrefsAt = 0;
  let lastSseSearchAt = 0;
  XM.events.on('sse:rules', function (msg) {
    lastSseBlocksAt = Date.now();
    _onBlocksEventImpl();
  });
  XM.events.on('sse:blocks', function (msg) {
    lastSseBlocksAt = Date.now();
    _onBlocksEventImpl();
  });
  XM.events.on('sse:preferences', function (msg) {
    lastSsePrefsAt = Date.now();
    _onPreferencesEventImpl(msg);
  });
  XM.events.on('sse:search', function (msg) {
    lastSseSearchAt = Date.now();
    _onSearchEventImpl();
  });
  XM.events.on('blocks:event', function () {
    if (Date.now() - lastSseBlocksAt < 50) return;
    _onBlocksEventImpl();
  });
  XM.events.on('preferences:event', function () {
    if (Date.now() - lastSsePrefsAt < 50) return;
    _onPreferencesEventImpl();
  });
  XM.events.on('search:event', function () {
    if (Date.now() - lastSseSearchAt < 50) return;
    _onSearchEventImpl();
  });

  /* ---------- 稍后提醒 ---------- */
  function snoozePreset(key) {
    const now = new Date();
    const base = new Date(now.getTime());
    base.setSeconds(0, 0);
    if (key === 'later') {
      const d = new Date(base.getTime());
      d.setHours(18, 0, 0, 0);
      if (d.getTime() <= now.getTime() + 10 * 60000) {
        d.setTime(now.getTime() + 3 * 3600000);
        d.setSeconds(0, 0);
      }
      return { key, label: '今天晚些时候', time: fmtShort(d), date: d };
    }
    if (key === 'tomorrow') {
      const d = new Date(base.getTime());
      d.setDate(d.getDate() + 1);
      d.setHours(9, 0, 0, 0);
      return { key, label: '明天', time: fmtShort(d), date: d };
    }
    if (key === 'weekend') {
      const day = now.getDay();
      const d = new Date(base.getTime());
      d.setHours(9, 0, 0, 0);
      let add = (6 - day + 7) % 7;
      if (add === 0 && d.getTime() <= now.getTime()) add = 1;
      d.setDate(d.getDate() + add);
      return { key, label: '周末', time: fmtShort(d), date: d };
    }
    // nextweek
    const day = now.getDay();
    const d = new Date(base.getTime());
    d.setHours(9, 0, 0, 0);
    let add;
    if (day === 1) add = 7;
    else {
      add = (1 - day + 7) % 7;
      if (add === 0) add = 7;
    }
    d.setDate(d.getDate() + add);
    return { key, label: '下周', time: fmtShort(d), date: d };
  }

  function openSnoozePicker(ids, opts) {
    if (XM.featureEnabled && !XM.featureEnabled('snooze')) return;
    opts = opts || {};
    ids = (ids || []).map(Number).filter((n) => Number.isInteger(n) && n > 0);
    if (!ids.length) { toast('请先选择邮件', 'info', 2200); return; }
    const presets = ['later', 'tomorrow', 'weekend', 'nextweek'].map(snoozePreset);
    const presetHtml = presets.map((p) =>
      '<button type="button" class="snooze-preset" data-snooze-key="' + p.key + '">' +
      '<span class="snooze-preset-label">' + esc(p.label) + '</span>' +
      '<span class="snooze-preset-time">' + esc(p.time) + '</span></button>'
    ).join('');
    const html = '<div class="modal-backdrop" data-snooze-backdrop>' +
      '<div class="modal snooze-modal" role="dialog" aria-modal="true" aria-labelledby="snooze-title">' +
      '<div class="modal-head"><div><h3 id="snooze-title">稍后提醒' + (ids.length > 1 ? '（' + ids.length + ' 封）' : '') + '</h3>' +
      '<p class="sub">提醒期间邮件会从收件箱隐藏，到点后自动回到收件箱；不会修改邮箱服务端的已读或文件夹状态。</p></div>' +
      '<button type="button" class="modal-close" data-snooze-action="close" aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="modal-body">' +
      '<div class="snooze-presets">' + presetHtml + '</div>' +
      '<div class="snooze-custom">' +
      '<label class="field-stack"><span>自定义时间（本地时区）</span><input class="input" id="snooze-custom" type="datetime-local" step="60" aria-label="自定义稍后提醒时间"></label>' +
      '<button type="button" class="btn btn-secondary btn-sm" data-snooze-action="custom">使用此时间</button>' +
      '</div>' +
      '<p class="form-error" id="snooze-error" role="alert" hidden></p>' +
      '</div>' +
      '<div class="confirm-actions modal-foot-actions">' +
      '<button type="button" class="btn btn-secondary" data-snooze-action="close">取消</button>' +
      '</div></div></div>';
    openModal(html, 'snooze');
    const root = document.querySelector('#modal-root .snooze-modal');
    if (!root) return;
    const errEl = root.querySelector('#snooze-error');
    let busy = false;
    const showErr = (msg) => { if (!errEl) return; errEl.textContent = msg || ''; errEl.hidden = !msg; };
    const customInput = root.querySelector('#snooze-custom');
    if (customInput) {
      const min = new Date(Date.now() + 60000);
      customInput.min = fmtLocal(min);
      customInput.value = fmtLocal(presets[1].date);
    }
    async function submit(date) {
      if (busy) return;
      const ts = Math.floor(date.getTime() / 1000);
      if (!Number.isFinite(ts)) { showErr('请选择有效时间'); return; }
      if (ts <= Math.floor(Date.now() / 1000)) { showErr('稍后提醒时间必须晚于当前时间'); return; }
      if (ts > Math.floor(Date.now() / 1000) + 10 * 366 * 86400) { showErr('稍后提醒时间过于遥远'); return; }
      showErr('');
      busy = true;
      root.querySelectorAll('button').forEach((b) => { b.disabled = true; });
      try {
        markLocalChange();
        const res = await api('/api/messages/snooze', { method: 'POST', body: { ids, until: ts } });
        const until = Number(res && res.until) || ts;
        const updated = Number(res && res.updated) || ids.length;
        closeModal();
        toast('已设置稍后提醒：' + XM.fmtFull(until) + '（' + updated + ' 封）', 'success', 3200);
        if (opts.onDone) {
          await opts.onDone(until, res);
        } else {
          const ov = await refreshOverviewOnly();
          if (ov && XM.syncLabelsFromOverview) XM.syncLabelsFromOverview(ov);
          if (XM.refreshLoaded) await XM.refreshLoaded();
        }
      } catch (e) {
        busy = false;
        root.querySelectorAll('button').forEach((b) => { b.disabled = false; });
        if (e.status !== 401) showErr(e.message || '设置稍后提醒失败');
      }
    }
    root.addEventListener('click', (e) => {
      if (e.target.closest('[data-snooze-action="close"]')) { closeModal(); return; }
      const presetBtn = e.target.closest('[data-snooze-key]');
      if (presetBtn) {
        const p = snoozePreset(presetBtn.dataset.snoozeKey);
        submit(p.date);
        return;
      }
      if (e.target.closest('[data-snooze-action="custom"]')) {
        const val = customInput ? customInput.value : '';
        if (!val) { showErr('请选择自定义时间'); if (customInput) customInput.focus(); return; }
        const d = new Date(val);
        if (isNaN(d.getTime())) { showErr('自定义时间格式无效'); return; }
        submit(d);
      }
    });
    root.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target && e.target.id === 'snooze-custom') {
        e.preventDefault();
        const btn = root.querySelector('[data-snooze-action="custom"]');
        if (btn) btn.click();
      }
    });
    const backdrop = root.closest('.modal-backdrop');
    if (backdrop) backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeModal(); });
  }
  XM.openSnoozePicker = openSnoozePicker;

  function snoozeBannerHtml(d) {
    if (!d || !d.snoozed_until) return '';
    if (XM.featureEnabled && !XM.featureEnabled('snooze')) {
      return '<div class="snooze-banner" role="status">' + I('clock', 'ic-sm') +
        '<div class="snooze-banner-text"><strong>稍后提醒中</strong><span>将于 ' + esc(XM.fmtFull(d.snoozed_until)) + ' 回到收件箱</span></div></div>';
    }
    return '<div class="snooze-banner" role="status">' + I('clock', 'ic-sm') +
      '<div class="snooze-banner-text"><strong>稍后提醒中</strong><span>将于 ' + esc(XM.fmtFull(d.snoozed_until)) + ' 回到收件箱</span></div>' +
      '<div class="snooze-banner-actions">' +
      '<button type="button" class="btn btn-secondary btn-sm" data-reader-action="snooze-one">改时间</button>' +
      '<button type="button" class="btn btn-ghost btn-sm" data-reader-action="unsnooze">取消提醒</button>' +
      '</div></div>';
  }
  XM.snoozeBannerHtml = snoozeBannerHtml;

  /* ---------- 屏蔽发件人 ---------- */
  function openBlockSenderModal(d) {
    if (!d) return;
    if (XM.featureEnabled && !XM.featureEnabled('sender_blocks')) return;
    const email = String(d.sender_email || '').trim().toLowerCase();
    if (!email || email.indexOf('@') < 1) { toast('该邮件没有有效的发件地址', 'info', 2400); return; }
    const domain = email.split('@').pop();
    const acc = XM.accountById ? XM.accountById(d.account_id) : null;
    const accName = acc ? (acc.display_name || acc.email) : ('账户 #' + d.account_id);
    const html = '<div class="modal-backdrop" data-block-backdrop>' +
      '<div class="modal block-modal" role="dialog" aria-modal="true" aria-labelledby="block-title">' +
      '<div class="modal-head"><div><h3 id="block-title">屏蔽发件人</h3>' +
      '<p class="sub">屏蔽仅在本机生效，不会修改邮箱服务商的阻止名单。被屏蔽的发件人之后到达的新邮件会直接进入垃圾邮件，且不提醒；历史邮件不会被移动。</p></div>' +
      '<button type="button" class="modal-close" data-block-action="close" aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="modal-body">' +
      '<div class="block-options" role="radiogroup" aria-label="屏蔽范围">' +
      '<label class="block-option"><input type="radio" name="block-kind" value="address" checked>' +
      '<span><strong>只屏蔽这个地址</strong><small>' + esc(email) + '</small></span></label>' +
      '<label class="block-option"><input type="radio" name="block-kind" value="domain">' +
      '<span><strong>屏蔽整个域名</strong><small>@' + esc(domain) + '（该域名下的所有发件人）</small></span></label>' +
      '</div>' +
      '<label class="field-stack"><span>生效范围</span><select class="input" id="block-scope">' +
      '<option value="0" selected>全部账户</option><option value="' + Number(d.account_id) + '">仅当前账户（' + esc(accName) + '）</option>' +
      '</select></label>' +
      '<p class="form-error" id="block-error" role="alert" hidden></p>' +
      '</div>' +
      '<div class="confirm-actions modal-foot-actions">' +
      '<button type="button" class="btn btn-secondary" data-block-action="close">取消</button>' +
      '<button type="button" class="btn btn-danger" data-block-action="confirm">' + I('shield', 'ic-sm') + '确认屏蔽</button>' +
      '</div></div></div>';
    openModal(html, 'block');
    const root = document.querySelector('#modal-root .block-modal');
    if (!root) return;
    const errEl = root.querySelector('#block-error');
    const showErr = (msg) => { if (!errEl) return; errEl.textContent = msg || ''; errEl.hidden = !msg; };
    let busy = false;
    root.addEventListener('click', async (e) => {
      if (e.target.closest('[data-block-action="close"]')) { closeModal(); return; }
      const btn = e.target.closest('[data-block-action="confirm"]');
      if (!btn || busy) return;
      const checked = root.querySelector('input[name="block-kind"]:checked');
      const kind = checked ? checked.value : 'address';
      const value = kind === 'domain' ? domain : email;
      const scopeEl = root.querySelector('#block-scope');
      const accountId = Number(scopeEl ? scopeEl.value : 0) || 0;
      busy = true;
      btn.disabled = true;
      showErr('');
      try {
        markLocalChange();
        S.localBlocksAt = Date.now();
        await api('/api/blocks', { method: 'POST', body: { kind, value, account_id: accountId } });
        closeModal();
        toast('已屏蔽 ' + (kind === 'domain' ? ('@' + domain) : email) + '，新邮件将直接进入垃圾邮件', 'success', 3600);
      } catch (ex) {
        busy = false;
        btn.disabled = false;
        if (ex.status !== 401) showErr(ex.message || '添加屏蔽失败');
      }
    });
    const backdrop = root.closest('.modal-backdrop');
    if (backdrop) backdrop.addEventListener('click', (e) => { if (e.target === backdrop) closeModal(); });
  }
  XM.openBlockSenderModal = openBlockSenderModal;

  /* ---------- 退订 ---------- */
  function parseMailtoUrl(url) {
    const raw = String(url || '').trim();
    if (!/^mailto:/i.test(raw)) return null;
    const rest = raw.slice(7);
    let addr = '';
    let query = '';
    const qi = rest.indexOf('?');
    if (qi >= 0) { addr = rest.slice(0, qi); query = rest.slice(qi + 1); } else { addr = rest; }
    const decode = (s) => { try { return decodeURIComponent(String(s || '')); } catch (e) { return String(s || ''); } };
    let subject = '';
    let body = '';
    let cc = '';
    if (query) {
      query.split('&').forEach((pair) => {
        if (!pair) return;
        const idx = pair.indexOf('=');
        const k = decode(idx >= 0 ? pair.slice(0, idx) : pair).toLowerCase();
        const v = decode(idx >= 0 ? pair.slice(idx + 1) : '');
        if (k === 'subject') subject = v;
        else if (k === 'body') body = v;
        else if (k === 'cc') cc = v;
      });
    }
    return {
      address: decode(addr).split(',')[0].trim(),
      subject: subject.slice(0, 300),
      body: body.slice(0, 12000),
      cc: cc.slice(0, 1000),
    };
  }

  function unsubscribeBarHtml(d) {
    if (XM.featureEnabled && !XM.featureEnabled('unsubscribe')) return '';
    const u = d && d.unsubscribe;
    if (!u) return '';
    let oneClickHost = '';
    let oneClick = false;
    if (u.one_click && u.one_click_url) {
      try {
        const parsed = new URL(String(u.one_click_url));
        if (parsed.protocol === 'https:') { oneClick = true; oneClickHost = parsed.host; }
      } catch (e) { oneClick = false; }
    }
    const links = (Array.isArray(u.links) ? u.links : []).filter((item) => /^https?:\/\//i.test(String(item || '')));
    let linkHost = '';
    if (links.length) { try { linkHost = new URL(links[0]).host; } catch (e) { linkHost = ''; } }
    const mailtos = (Array.isArray(u.mailto) ? u.mailto : []).filter((m) => m && m.address && /^mailto:/i.test(String(m.url || '')));
    if (!oneClick && !links.length && !mailtos.length) return '';
    const sent = d._unsubscribeSent || null;
    let note = '';
    if (oneClick && !sent) note = '一键退订会由服务器代你向 ' + oneClickHost + ' 发送固定的 List-Unsubscribe=One-Click 请求，点击后会先确认。';
    else if (links.length) note = '退订页面将在新窗口打开' + (linkHost ? '（' + linkHost + '）' : '') + '，请留意页面上的确认步骤。';
    else if (mailtos.length) note = '将打开发往 ' + mailtos[0].address + ' 的预填草稿，由你确认后手动发送。';
    let actions = '';
    if (sent) {
      actions += '<span class="unsub-sent">' + I('check-circle', 'ic-sm') + '已发送退订请求' + (sent.host ? '（' + esc(sent.host) + '）' : '') + '</span>';
    } else if (oneClick) {
      actions += '<button type="button" class="btn btn-primary btn-sm" data-reader-action="unsubscribe-oneclick">' + I('send', 'ic-sm') + '一键退订</button>';
    }
    if (links.length) {
      actions += '<a class="btn btn-secondary btn-sm unsub-link" href="' + esc(links[0]) + '" target="_blank" rel="noopener noreferrer">' + I('external', 'ic-sm') + '退订页面</a>';
    }
    if (mailtos.length) {
      actions += '<button type="button" class="btn btn-secondary btn-sm" data-reader-action="unsubscribe-mailto">' + I('mail', 'ic-sm') + '写邮件退订</button>';
    }
    return '<div class="unsub-bar" role="group" aria-label="退订选项">' +
      '<div class="unsub-text"><strong>不想再收到这类邮件？</strong>' + (note ? '<span>' + esc(note) + '</span>' : '') + '</div>' +
      '<div class="unsub-actions">' + actions + '</div></div>';
  }
  XM.unsubscribeBarHtml = unsubscribeBarHtml;

  async function handleUnsubscribeAction(d, method) {
    if (XM.featureEnabled && !XM.featureEnabled('unsubscribe')) return;
    if (!d) return;
    if (method === 'mailto') {
      const items = (d.unsubscribe && Array.isArray(d.unsubscribe.mailto)) ? d.unsubscribe.mailto : [];
      const item = items[0];
      if (!item) { toast('该邮件没有可用的退订邮箱', 'info', 2800); return; }
      const parsed = parseMailtoUrl(item.url) || { address: item.address || '', subject: '', body: '', cc: '' };
      const to = parsed.address || String(item.address || '').trim();
      if (!to || to.indexOf('@') < 1) { toast('退订邮箱地址无效', 'error', 3000); return; }
      if (!XM.openCompose) { toast('写信功能暂不可用', 'error', 3000); return; }
      XM.openCompose('mailto', d, {
        mailto: {
          to,
          cc: parsed.cc,
          subject: parsed.subject || ('退订：' + (d.subject || '')),
          body: parsed.body,
        },
      });
      return;
    }
    if (method === 'one_click') {
      const u = d.unsubscribe || {};
      let host = '';
      try { host = new URL(String(u.one_click_url || '')).host; } catch (e) { host = ''; }
      if (!u.one_click || !u.one_click_url) { toast('该邮件不支持一键退订', 'info', 2800); return; }
      const ok = await confirmDialog({
        title: '确认一键退订？',
        message: '将由 X-Mail 服务器代你向 ' + (host || '退订服务') + ' 发送一个固定的 HTTPS POST 请求（List-Unsubscribe=One-Click）。\n\n请求不会携带你的登录态，也不会删除邮件或屏蔽发件人；若退订失败，外部退订链接仍会保留。',
        confirmText: '发送退订请求',
      });
      if (!ok) return;
      try {
        markLocalChange();
        const res = await api('/api/messages/' + d.id + '/unsubscribe', { method: 'POST', body: { method: 'one_click' } });
        const usedHost = (res && res.host) || host;
        d._unsubscribeSent = { method: 'one_click', host: usedHost, status: res && res.status };
        const box = document.querySelector('#reader-pane .unsub-bar');
        if (box) {
          const tmp = document.createElement('div');
          tmp.innerHTML = unsubscribeBarHtml(d);
          if (tmp.firstElementChild) box.replaceWith(tmp.firstElementChild);
        }
        toast('已向 ' + usedHost + ' 发送退订请求', 'success', 3600);
      } catch (e) {
        if (e.status !== 401) toast(e.message || '一键退订失败，请尝试退订页面或写邮件退订', 'error', 5000);
      }
    }
  }
  XM.handleUnsubscribeAction = handleUnsubscribeAction;

  /* ---------- 远程图片隐私 ---------- */
  function privacyBannerHtml(d) {
    if (!d) return '';
    const wlOn = !(XM.featureEnabled && !XM.featureEnabled('privacy_images'));
    const policy = (d.image_loading && d.image_loading.policy) || 'load';
    const sender = String((d.image_loading && d.image_loading.sender_email) || d.sender_email || '').trim().toLowerCase();
    const allowed = !!(d.image_loading && d.image_loading.sender_allowed);
    if (d.remote_images_blocked) {
      const count = Number(d.remote_image_count) || 0;
      return '<div class="privacy-banner" role="status">' + I('shield', 'ic-sm') +
        '<div class="privacy-text"><strong>已阻止 ' + count + ' 个远程资源</strong>' +
        '<span>' + (policy === 'prompt' ? '当前为「询问」模式' : '当前为「全部阻止」模式') +
        '，邮件不会自动连接外部服务器。' + (sender ? ('「始终允许」只针对完整邮箱地址 ' + esc(sender) + '，不针对显示名或整个域名。') : '') + '</span></div>' +
        '<div class="privacy-actions">' +
        '<button type="button" class="btn btn-primary btn-sm" data-reader-action="show-images-once">' + I('image', 'ic-sm') + '本次显示</button>' +
        (wlOn && sender && !allowed ? '<button type="button" class="btn btn-secondary btn-sm" data-reader-action="allow-sender-images" title="始终允许 ' + esc(sender) + ' 的远程图片">始终允许此发件地址</button>' : '') +
        (wlOn && allowed ? '<button type="button" class="btn btn-secondary btn-sm" data-reader-action="block-sender-images">移出图片白名单</button>' : '') +
        '<button type="button" class="btn btn-ghost btn-sm" data-reader-action="open-privacy-settings">隐私设置</button>' +
        '</div></div>';
    }
    if (d.images_loaded && policy !== 'load' && sender && (allowed || (S.sessionImages && S.sessionImages.has(Number(d.id))))) {
      if (allowed) {
        return '<div class="privacy-banner loaded" role="status">' + I('shield', 'ic-sm') +
          '<div class="privacy-text"><strong>已始终允许此发件地址的远程图片</strong><span>白名单只针对完整邮箱地址 ' + esc(sender) + '，不针对显示名或整个域名。</span></div>' +
          '<div class="privacy-actions">' +
          (wlOn ? '<button type="button" class="btn btn-secondary btn-sm" data-reader-action="block-sender-images">移出图片白名单</button>' : '') +
          '<button type="button" class="btn btn-ghost btn-sm" data-reader-action="open-privacy-settings">隐私设置</button>' +
          '</div></div>';
      }
      return '<div class="privacy-banner loaded" role="status">' + I('eye', 'ic-sm') +
        '<div class="privacy-text"><strong>本次已显示远程图片</strong><span>此选择只保留在当前浏览器会话，不会写入永久白名单。</span></div>' +
        '<div class="privacy-actions">' +
        (wlOn ? '<button type="button" class="btn btn-secondary btn-sm" data-reader-action="allow-sender-images" title="始终允许 ' + esc(sender) + ' 的远程图片">始终允许此发件地址</button>' : '') +
        '<button type="button" class="btn btn-ghost btn-sm" data-reader-action="open-privacy-settings">隐私设置</button>' +
        '</div></div>';
    }
    return '';
  }
  XM.privacyBannerHtml = privacyBannerHtml;

  async function setSenderImagesAllowed(d, allow) {
    if (!d) return null;
    markLocalChange();
    const res = await api('/api/messages/' + d.id + '/allow-images', { method: 'POST', body: { allow: !!allow } });
    const list = (res && Array.isArray(res.image_allowlist)) ? res.image_allowlist : [];
    if (!S.preferences) {
      S.preferences = { privacy_images: (d.image_loading && d.image_loading.policy) || 'load', image_allowlist: list };
    } else {
      S.preferences.image_allowlist = list;
    }
    if (S.settingsPrefs) S.settingsPrefs.image_allowlist = list;
    if (d.image_loading) d.image_loading.sender_allowed = !!allow;
    return res;
  }
  XM.setSenderImagesAllowed = setSenderImagesAllowed;
})();
