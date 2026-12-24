/* X-Mail · 写邮件与添加邮箱向导 */
(function () {
  'use strict';

  const XM = window.XM;
  const {
    S, I, esc, $id, api, toast, confirmDialog, openModal, closeModal, AUTH_PW,
    fmtFull, fmtSize, accountById, formatAddr, senderAddr, ensurePrefix,
    refreshOverviewOnly, refreshProviders, schedulePoll, loadMessages,
  } = XM;

  const MAX_FILE = 20 * 1024 * 1024;
  const MAX_TOTAL = 25 * 1024 * 1024;

  function realAccounts() {
    return (S.overview.accounts || []).filter((a) => !a.is_demo);
  }

  /* ============================================================
     写邮件
     ============================================================ */
  function quoteBlock(source, kind) {
    const plain = String(source.plain_text || source.snippet || '').slice(0, 6000);
    const toLine = (source.to || []).map(senderAddr).join('，') || '我';
    const ccLine = (source.cc || []).length ? ('<br>抄送：' + esc((source.cc || []).map(senderAddr).join('，'))) : '';
    const heading = kind === 'forward' ? '转发的邮件' : '原始邮件';
    const lines = esc(plain).replace(/\r\n/g, '\n').replace(/\n/g, '<br>');
    return '<p><br></p><blockquote><p><strong>—— ' + heading + ' ——</strong></p>' +
      '<p>发件人：' + esc(senderAddr({ name: source.sender_name, email: source.sender_email })) +
      '<br>时间：' + esc(fmtFull(source.date_ts)) +
      '<br>收件人：' + esc(toLine) + ccLine +
      '<br>主题：' + esc(source.subject || '（无主题）') + '</p>' +
      '<p>' + lines + '</p></blockquote>';
  }

  function openCompose(mode, source) {
    mode = mode || 'new';
    const accounts = S.overview.accounts || [];
    if (!accounts.length) { XM.openWizard(); return; }
    const reals = realAccounts();
    const demoOnly = reals.length === 0;
    const fromAccounts = demoOnly ? accounts : reals;
    let fromId = fromAccounts[0] ? fromAccounts[0].id : null;
    if (source && reals.some((a) => Number(a.id) === Number(source.account_id))) fromId = source.account_id;
    const fromAcc = fromAccounts.find((a) => Number(a.id) === Number(fromId)) || fromAccounts[0];

    let to = '', cc = '', bcc = '', subject = '', quoteHtml = '', replyToId = null, title = '新邮件';
    if (source && (mode === 'reply' || mode === 'reply_all' || mode === 'forward')) {
      if (mode === 'reply') {
        title = '回复';
        to = formatAddr(source.sender_name, source.sender_email);
        subject = ensurePrefix(source.subject, 'Re:');
        replyToId = source.id;
      } else if (mode === 'reply_all') {
        title = '回复全部';
        to = formatAddr(source.sender_name, source.sender_email);
        subject = ensurePrefix(source.subject, 'Re:');
        replyToId = source.id;
        const skip = new Set([String(source.sender_email || '').toLowerCase(), String(fromAcc && fromAcc.email || '').toLowerCase()]);
        const ccSeen = new Set();
        const ccList = [];
        (source.to || []).concat(source.cc || []).forEach((a) => {
          const em = String(a.email || '').toLowerCase();
          if (!em || skip.has(em) || ccSeen.has(em)) return;
          ccSeen.add(em);
          ccList.push(formatAddr(a.name, a.email));
        });
        cc = ccList.join(', ');
      } else {
        title = '转发';
        subject = ensurePrefix(source.subject, 'Fwd:');
      }
      quoteHtml = quoteBlock(source, mode);
    }

    S.compose = {
      mode, title, replyToId, demoOnly, sourceId: source ? source.id : null,
      fromId, initial: { to, cc, bcc, subject, quoteHtml },
      uploads: [], busy: false, dirty: false, sent: false, savedRange: null,
    };
    renderCompose();
  }
  XM.openCompose = openCompose;

  function renderCompose() {
    const c = S.compose;
    if (!c) return;
    const accounts = S.overview.accounts || [];
    const fromAccounts = c.demoOnly ? accounts : realAccounts();
    let opts = '';
    fromAccounts.forEach((a) => {
      opts += '<option value="' + a.id + '"' + (Number(a.id) === Number(c.fromId) ? ' selected' : '') + '>' +
        esc((a.display_name || a.email) + ' · ' + a.email) + '</option>';
    });
    const showCc = !!(c.initial.cc || c.initial.bcc);
    const html =
      '<div class="modal-backdrop" data-compose-backdrop>' +
      '<div class="modal compose-modal" role="dialog" aria-modal="true" aria-label="' + esc(c.title) + '">' +
      '<div class="modal-head"><div><h3>' + esc(c.title) + '</h3></div>' +
      '<button type="button" class="modal-close" data-compose-close aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="compose-body">' +
      (c.demoOnly ? '<div class="callout warn compose-demo-warn">' + I('alert-circle') + '<div>当前只有演示账户，演示账户不能发信。请先添加一个真实邮箱。<br><button type="button" class="btn-link" data-compose-goto-add style="margin-top:4px">去添加邮箱 →</button></div></div>' : '') +
      '<div class="compose-row"><label for="compose-from">发件人</label><select id="compose-from"' + (c.demoOnly ? ' disabled' : '') + '>' + opts + '</select></div>' +
      '<div class="compose-row"><label for="compose-to">收件人</label><input id="compose-to" type="text" placeholder="多个地址用逗号分隔" value="' + esc(c.initial.to) + '" autocomplete="off" spellcheck="false"></div>' +
      '<div class="compose-cc-toggle-row"><button type="button" class="btn-link" id="toggle-cc">' + (showCc ? '收起抄送 / 密送' : '添加抄送 / 密送') + '</button></div>' +
      '<div class="cc-bcc-rows' + (showCc ? ' open' : '') + '">' +
      '<div class="compose-row"><label for="compose-cc">抄送</label><input id="compose-cc" type="text" placeholder="抄送地址，用逗号分隔" value="' + esc(c.initial.cc) + '" autocomplete="off" spellcheck="false"></div>' +
      '<div class="compose-row"><label for="compose-bcc">密送</label><input id="compose-bcc" type="text" placeholder="密送地址，用逗号分隔" value="' + esc(c.initial.bcc) + '" autocomplete="off" spellcheck="false"></div>' +
      '</div>' +
      '<div class="compose-row compose-subject-row"><label for="compose-subject">主题</label><input id="compose-subject" type="text" placeholder="邮件主题" value="' + esc(c.initial.subject) + '" autocomplete="off"></div>' +
      '<div class="editor-wrap">' +
      '<div class="editor-toolbar" role="toolbar" aria-label="正文格式">' +
      '<button type="button" data-cmd="bold" title="加粗" aria-label="加粗">' + I('bold', 'ic-sm') + '</button>' +
      '<button type="button" data-cmd="italic" title="斜体" aria-label="斜体">' + I('italic', 'ic-sm') + '</button>' +
      '<button type="button" data-cmd="underline" title="下划线" aria-label="下划线">' + I('underline', 'ic-sm') + '</button>' +
      '<span class="sep"></span>' +
      '<button type="button" data-cmd="insertUnorderedList" title="无序列表" aria-label="无序列表">' + I('list', 'ic-sm') + '</button>' +
      '<button type="button" data-cmd="insertOrderedList" title="有序列表" aria-label="有序列表">' + I('list-ordered', 'ic-sm') + '</button>' +
      '<button type="button" data-cmd="blockquote" title="引用" aria-label="引用">' + I('quote', 'ic-sm') + '</button>' +
      '<button type="button" data-cmd="link" title="插入链接" aria-label="插入链接">' + I('link', 'ic-sm') + '</button>' +
      '</div>' +
      '<div class="link-bar" id="link-bar" hidden>' +
      '<input id="link-url" type="text" placeholder="https://… 或 mailto:…" aria-label="链接地址" autocomplete="off" spellcheck="false">' +
      '<button type="button" class="btn btn-primary btn-sm" data-link-action="apply">插入</button>' +
      '<button type="button" class="btn btn-ghost btn-sm" data-link-action="cancel">取消</button>' +
      '</div>' +
      '<div class="editor" id="compose-editor" contenteditable="true" role="textbox" aria-multiline="true" aria-label="邮件正文" data-placeholder="写点什么…"></div>' +
      '</div>' +
      '<p id="compose-error" class="form-error" role="alert" hidden></p>' +
      '<div id="compose-attachments" class="compose-attachments"></div>' +
      '</div>' +
      '<div class="compose-foot">' +
      '<div class="compose-foot-left">' +
      '<button type="button" class="btn btn-secondary btn-sm" id="attach-btn"' + (c.demoOnly ? ' disabled' : '') + '>' + I('paperclip', 'ic-sm') + '添加附件</button>' +
      '<input type="file" id="attach-input" multiple hidden>' +
      '</div>' +
      '<div class="compose-foot-right"><span class="hint">Ctrl / ⌘ + Enter 发送</span>' +
      '<button type="button" class="btn btn-primary" id="send-btn"' + (c.demoOnly ? ' disabled' : '') + '>' + I('send') + '发送</button></div>' +
      '</div></div></div>';
    openModal(html, 'compose');
    const editor = $id('compose-editor');
    if (editor) {
      editor.innerHTML = c.initial.quoteHtml || '';
      if (c.initial.quoteHtml) {
        try {
          const range = document.createRange();
          range.setStart(editor, 0);
          range.collapse(true);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
        } catch (e) { /* ignore */ }
        setTimeout(() => { try { editor.focus(); } catch (e) { /* ignore */ } }, 30);
      } else {
        setTimeout(() => { const to = $id('compose-to'); if (to) to.focus(); }, 30);
      }
    }
    renderComposeAttachments();
  }

  function showComposeError(msg) {
    const el = $id('compose-error');
    if (!el) { toast(msg, 'error', 4500); return; }
    el.textContent = msg;
    el.hidden = false;
  }

  function renderComposeAttachments() {
    const c = S.compose;
    const box = $id('compose-attachments');
    if (!c || !box) return;
    if (!c.uploads.length) { box.innerHTML = ''; return; }
    let html = '';
    c.uploads.forEach((u) => {
      if (u.status === 'uploading') {
        html += '<span class="att-chip uploading">' + I('loader', 'ic-sm spin') + '<span class="name">' + esc(u.name) + '</span><span class="sz">上传中…</span></span>';
      } else if (u.status === 'error') {
        html += '<span class="att-chip error" title="' + esc(u.message || '上传失败') + '">' + I('alert-circle', 'ic-sm') + '<span class="name">' + esc(u.name) + '</span><button type="button" data-remove-upload="' + esc(u.key) + '" aria-label="移除附件">' + I('x', 'ic-sm') + '</button></span>';
      } else {
        html += '<span class="att-chip">' + I('paperclip', 'ic-sm') + '<span class="name" title="' + esc(u.name) + '">' + esc(u.name) + '</span><span class="sz">' + esc(fmtSize(u.size)) + '</span><button type="button" data-remove-upload="' + esc(u.key) + '" aria-label="移除附件">' + I('x', 'ic-sm') + '</button></span>';
      }
    });
    box.innerHTML = html;
  }

  function cleanupComposeUploads() {
    const c = S.compose;
    if (!c) return;
    c.uploads.forEach((u) => {
      if (u.status === 'done' && u.id) {
        api('/api/uploads/' + u.id, { method: 'DELETE' }).catch(() => {});
      }
    });
  }

  async function requestCloseCompose() {
    const c = S.compose;
    if (!c || c.busy) return;
    if (!c.sent && (c.dirty || c.uploads.length)) {
      const ok = await confirmDialog({
        title: '放弃这封邮件？',
        message: '已填写的内容和上传的附件不会保存。',
        confirmText: '放弃',
        cancelText: '继续编辑',
        danger: true,
      });
      if (!ok) return;
    }
    if (c.sent) { closeModal(); S.compose = null; return; }
    cleanupComposeUploads();
    closeModal();
    S.compose = null;
  }
  XM.requestCloseCompose = requestCloseCompose;

  async function handleComposeFiles(files) {
    const c = S.compose;
    if (!c || c.demoOnly) return;
    const list = Array.from(files || []);
    if (!list.length) return;
    const existing = c.uploads.reduce((n, u) => n + (u.size || 0), 0);
    let total = existing;
    for (const file of list) {
      if (file.size > MAX_FILE) { toast('「' + file.name + '」超过 20 MB，无法上传', 'error', 4000); continue; }
      if (total + file.size > MAX_TOTAL) { toast('附件总大小不能超过 25 MB', 'error', 4000); continue; }
      total += file.size;
      const key = 'u' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
      const entry = { key, name: file.name, size: file.size, status: 'uploading', id: null, message: '' };
      c.uploads.push(entry);
      c.dirty = true;
      renderComposeAttachments();
      uploadOne(file, entry);
    }
  }

  async function uploadOne(file, entry) {
    const owner = S.compose;
    try {
      const res = await api('/api/uploads?filename=' + encodeURIComponent(file.name) + '&type=' + encodeURIComponent(file.type || ''), {
        method: 'POST',
        raw: file,
        headers: { 'Content-Type': file.type || 'application/octet-stream' },
      });
      if (!S.compose || S.compose !== owner) {
        api('/api/uploads/' + res.id, { method: 'DELETE' }).catch(() => {});
        return;
      }
      entry.id = res.id;
      entry.name = res.filename || file.name;
      entry.size = res.size;
      entry.status = 'done';
    } catch (e) {
      entry.status = 'error';
      entry.message = e.message || '上传失败';
      if (e.status !== 401) toast('「' + file.name + '」上传失败：' + entry.message, 'error', 4500);
    }
    if (S.compose === owner) renderComposeAttachments();
  }

  function removeComposeUpload(key) {
    const c = S.compose;
    if (!c) return;
    const idx = c.uploads.findIndex((u) => u.key === key);
    if (idx === -1) return;
    const u = c.uploads[idx];
    if (u.status === 'done' && u.id) api('/api/uploads/' + u.id, { method: 'DELETE' }).catch(() => {});
    c.uploads.splice(idx, 1);
    c.dirty = true;
    renderComposeAttachments();
  }

  function editorCommand(cmd) {
    const c = S.compose;
    const editor = $id('compose-editor');
    if (!c || !editor) return;
    if (cmd === 'link') {
      const bar = $id('link-bar');
      if (!bar) return;
      const show = bar.hidden;
      bar.hidden = !show;
      if (show) {
        try {
          const sel = window.getSelection();
          if (sel && sel.rangeCount && editor.contains(sel.getRangeAt(0).commonAncestorContainer)) {
            c.savedRange = sel.getRangeAt(0).cloneRange();
          } else {
            c.savedRange = null;
          }
        } catch (e) { c.savedRange = null; }
        const inp = $id('link-url');
        if (inp) { inp.value = ''; inp.focus(); }
      }
      return;
    }
    editor.focus();
    if (cmd === 'blockquote') {
      document.execCommand('formatBlock', false, 'blockquote');
    } else {
      document.execCommand(cmd, false, null);
    }
    c.dirty = true;
  }

  function applyLink() {
    const c = S.compose;
    const editor = $id('compose-editor');
    const bar = $id('link-bar');
    const inp = $id('link-url');
    if (!c || !editor || !inp) return;
    let url = inp.value.trim();
    if (!/^(https?:\/\/|mailto:)/i.test(url)) {
      showComposeError('链接需以 http://、https:// 或 mailto: 开头');
      inp.focus();
      return;
    }
    const err = $id('compose-error');
    if (err) err.hidden = true;
    editor.focus();
    let restored = false;
    try {
      if (c.savedRange) {
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(c.savedRange);
        restored = true;
      }
    } catch (e) { restored = false; }
    let collapsed = true;
    try {
      const sel = window.getSelection();
      collapsed = !sel || sel.rangeCount === 0 || sel.getRangeAt(0).collapsed;
    } catch (e) { collapsed = true; }
    if (restored && !collapsed) {
      document.execCommand('createLink', false, url);
    } else {
      document.execCommand('insertHTML', false, '<a href="' + esc(url) + '">' + esc(url) + '</a>');
    }
    if (bar) bar.hidden = true;
    c.savedRange = null;
    c.dirty = true;
  }

  async function sendCompose() {
    const c = S.compose;
    if (!c || c.busy) return;
    if (c.demoOnly) { showComposeError('当前只有演示账户，无法发信。请先添加真实邮箱。'); return; }
    const editor = $id('compose-editor');
    const fromEl = $id('compose-from');
    const toEl = $id('compose-to');
    const ccEl = $id('compose-cc');
    const bccEl = $id('compose-bcc');
    const subjEl = $id('compose-subject');
    const accountId = Number(fromEl && fromEl.value ? fromEl.value : c.fromId);
    const to = toEl ? toEl.value.trim() : '';
    const cc = ccEl ? ccEl.value.trim() : '';
    const bcc = bccEl ? bccEl.value.trim() : '';
    const subject = subjEl ? subjEl.value.trim() : '';
    if (!accountId) { showComposeError('请选择发件邮箱'); return; }
    if (!to && !cc && !bcc) { showComposeError('请至少填写一个收件人'); if (toEl) toEl.focus(); return; }
    if (c.uploads.some((u) => u.status === 'uploading')) { showComposeError('附件仍在上传，请稍候再发送'); return; }
    if (c.uploads.some((u) => u.status === 'error')) { showComposeError('有附件上传失败，请移除后重试'); return; }
    const text = editor ? String(editor.innerText || '').replace(/ /g, ' ').trim() : '';
    const html = editor ? String(editor.innerHTML || '').trim() : '';
    const attachments = c.uploads.filter((u) => u.status === 'done' && u.id).map((u) => u.id);
    if (!text && !attachments.length) { showComposeError('邮件内容不能为空'); if (editor) editor.focus(); return; }
    const payload = {
      account_id: accountId, to, cc, bcc, subject, text, html,
      reply_to_id: c.replyToId || null, attachments,
    };
    const err = $id('compose-error');
    if (err) err.hidden = true;
    c.busy = true;
    const btn = $id('send-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = I('loader', 'spin') + '发送中…'; }
    try {
      await api('/api/send', { method: 'POST', body: payload });
      c.sent = true;
      closeModal();
      S.compose = null;
      toast('邮件已发送', 'success', 3000);
      await refreshOverviewOnly();
    } catch (e) {
      if (S.compose === c) {
        c.busy = false;
        if (btn) { btn.disabled = false; btn.innerHTML = I('send') + '发送'; }
        if (e.status !== 401) showComposeError(e.message || '发送失败，请重试');
      }
    }
  }

  function bindCompose() {
    const root = $id('modal-root');
    if (!root) return;
    root.addEventListener('mousedown', (e) => {
      if (S.modalType === 'compose' && e.target.closest('.editor-toolbar button')) e.preventDefault();
    });
    root.addEventListener('paste', (e) => {
      if (S.modalType !== 'compose') return;
      if (e.target && e.target.id === 'compose-editor') {
        e.preventDefault();
        const text = (e.clipboardData || window.clipboardData).getData('text/plain') || '';
        document.execCommand('insertText', false, text);
        if (S.compose) S.compose.dirty = true;
      }
    });
    root.addEventListener('input', (e) => {
      if (S.modalType !== 'compose' || !S.compose) return;
      if (e.target && e.target.closest && e.target.closest('.compose-modal')) {
        S.compose.dirty = true;
        const err = $id('compose-error');
        if (err && !err.hidden) err.hidden = true;
      }
    });
    root.addEventListener('change', (e) => {
      if (S.modalType !== 'compose') return;
      if (e.target && e.target.id === 'attach-input') {
        handleComposeFiles(e.target.files);
        e.target.value = '';
      } else if (e.target && e.target.id === 'compose-from' && S.compose) {
        S.compose.fromId = Number(e.target.value);
        S.compose.dirty = true;
      }
    });
    root.addEventListener('keydown', (e) => {
      if (S.modalType !== 'compose') return;
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
        e.preventDefault();
        sendCompose();
        return;
      }
      if (e.target && e.target.id === 'link-url' && e.key === 'Enter') {
        e.preventDefault();
        applyLink();
      }
    });
    root.addEventListener('click', (e) => {
      if (S.modalType !== 'compose' || !S.compose) return;
      const c = S.compose;
      if (e.target.classList && e.target.classList.contains('modal-backdrop')) { requestCloseCompose(); return; }
      if (e.target.closest('[data-compose-close]')) { requestCloseCompose(); return; }
      if (e.target.closest('[data-compose-goto-add]')) {
        c.dirty = false;
        cleanupComposeUploads();
        closeModal();
        S.compose = null;
        XM.openWizard();
        return;
      }
      if (e.target.closest('#toggle-cc')) {
        const rows = root.querySelector('.cc-bcc-rows');
        if (!rows) return;
        const open = !rows.classList.contains('open');
        rows.classList.toggle('open', open);
        e.target.closest('#toggle-cc').textContent = open ? '收起抄送 / 密送' : '添加抄送 / 密送';
        return;
      }
      const cmdBtn = e.target.closest('[data-cmd]');
      if (cmdBtn) { editorCommand(cmdBtn.dataset.cmd); return; }
      const linkBtn = e.target.closest('[data-link-action]');
      if (linkBtn) {
        if (linkBtn.dataset.linkAction === 'apply') applyLink();
        else {
          const bar = $id('link-bar');
          if (bar) bar.hidden = true;
          const ed = $id('compose-editor');
          if (ed) ed.focus();
        }
        return;
      }
      if (e.target.closest('#attach-btn')) {
        const inp = $id('attach-input');
        if (inp) inp.click();
        return;
      }
      if (e.target.closest('#send-btn')) { sendCompose(); return; }
      const rm = e.target.closest('[data-remove-upload]');
      if (rm) { removeComposeUpload(rm.dataset.removeUpload); return; }
    });
  }

  /* ============================================================
     添加邮箱向导
     ============================================================ */
  function providerByKey(key) {
    return (S.providers || []).find((p) => p.key === key) || null;
  }

  function wizardDefaults(key, editing) {
    const p = providerByKey(key) || { imap_host: '', imap_port: 993, imap_security: 'ssl', smtp_host: '', smtp_port: 465, smtp_security: 'ssl' };
    if (editing) {
      return {
        email: editing.email || '', display_name: editing.display_name || '', secret: '',
        username: editing.username || editing.email || '',
        imap_host: editing.imap_host || '', imap_port: editing.imap_port || 993, imap_security: editing.imap_security || 'ssl',
        smtp_host: editing.smtp_host || '', smtp_port: editing.smtp_port || 465, smtp_security: editing.smtp_security || 'ssl',
      };
    }
    return {
      email: '', display_name: '', secret: '', username: '',
      imap_host: p.imap_host || '', imap_port: p.imap_port || 993, imap_security: p.imap_security || 'ssl',
      smtp_host: p.smtp_host || '', smtp_port: p.smtp_port || 465, smtp_security: p.smtp_security || 'ssl',
    };
  }

  function openWizard(providerKey, editing) {
    if (S.settingsOpen) S.settingsOpen = false;
    const key = providerKey || null;
    S.wizard = {
      step: key ? 2 : 1,
      provider: key,
      editing: editing || null,
      form: key ? wizardDefaults(key, editing) : null,
      testResult: null, testing: false, saving: false, oauthBusy: false, error: '',
    };
    renderWizard();
  }
  XM.openWizard = openWizard;

  function closeWizard() {
    if (S.wizard && (S.wizard.saving || S.wizard.testing)) return;
    S.wizard = null;
    closeModal();
  }
  XM.closeWizard = closeWizard;

  function captureWizardForm() {
    const w = S.wizard;
    if (!w || w.step !== 2) return;
    const emailEl = $id('wiz-email');
    if (!emailEl) return;
    const get = (id) => { const el = $id(id); return el ? el.value : ''; };
    w.form = {
      email: get('wiz-email').trim(),
      display_name: get('wiz-name').trim(),
      secret: get('wiz-secret').trim(),
      username: get('wiz-username').trim(),
      imap_host: get('wiz-imap-host').trim(),
      imap_port: get('wiz-imap-port').trim(),
      imap_security: get('wiz-imap-sec') || 'ssl',
      smtp_host: get('wiz-smtp-host').trim(),
      smtp_port: get('wiz-smtp-port').trim(),
      smtp_security: get('wiz-smtp-sec') || 'ssl',
    };
  }

  function validateWizardForm(form, editing) {
    if (!form.email || !/^[^@\s]+@[^@\s]+$/.test(form.email)) return '请输入有效的邮箱地址';
    if (!editing && !form.secret) return '请填写授权码/密码';
    if (!form.imap_host) return '请填写 IMAP 服务器地址';
    if (!form.smtp_host) return '请填写 SMTP 服务器地址';
    const ip = Number(form.imap_port), sp = Number(form.smtp_port);
    if (!Number.isInteger(ip) || ip < 1 || ip > 65535) return 'IMAP 端口应为 1-65535 的数字';
    if (!Number.isInteger(sp) || sp < 1 || sp > 65535) return 'SMTP 端口应为 1-65535 的数字';
    return '';
  }

  function providerMark(p, cls) {
    return '<span class="provider-mark ' + (cls || '') + '" style="background:' + esc(p.color || '#5b6472') + '">' + esc(p.short || '') + '</span>';
  }

  function renderWizard() {
    const w = S.wizard;
    if (!w) return;
    if (w.step === 1) {
      let cards = '';
      (S.providers || []).forEach((p) => {
        let sub = 'IMAP / SMTP 授权码';
        if (p.oauth_provider) {
          if (p.oauth_configured) sub = 'OAuth 授权登录' + ((p.auth_modes || []).includes(AUTH_PW) ? ' / 授权码' : '');
          else sub = ((p.auth_modes || []).includes(AUTH_PW) ? '授权码（OAuth 未配置）' : '需先配置 OAuth');
        }
        cards += '<button type="button" class="provider-card" data-provider="' + esc(p.key) + '">' +
          providerMark(p) +
          '<span class="provider-info"><strong>' + esc(p.label) + '</strong><small>' + esc(sub) + '</small></span></button>';
      });
      const html =
        '<div class="modal-backdrop" data-wizard-backdrop>' +
        '<div class="modal wizard-modal" role="dialog" aria-modal="true" aria-label="添加邮箱账户">' +
        '<div class="modal-head"><div><h3>添加邮箱账户</h3><p class="sub">选择你的邮箱服务商，几步就能接入统一收件箱。</p></div>' +
        '<button type="button" class="modal-close" data-wizard-action="close" aria-label="关闭">' + I('x') + '</button></div>' +
        '<div class="modal-body"><div class="provider-grid">' + cards + '</div>' +
        '<div class="callout info" style="margin-top:14px">' + I('shield') + '<div>授权码与邮件内容只保存在这台服务器上；凭据使用 AES-256-GCM 加密后写入本地数据库。</div></div>' +
        '</div></div></div>';
      openModal(html, 'wizard');
      return;
    }

    const p = providerByKey(w.provider) || { key: w.provider, label: '邮箱', short: '@', color: '#5b6472', auth_modes: [AUTH_PW], hint: '', oauth_provider: null, oauth_configured: false };
    const form = w.form || wizardDefaults(w.provider, w.editing);
    const editing = !!w.editing;
    const oauthProvider = p.oauth_provider && !editing ? p.oauth_provider : null;
    const oauthConfigured = !!p.oauth_configured;
    const canPw = editing || (p.auth_modes || []).includes(AUTH_PW);
    const busy = w.testing || w.saving || w.oauthBusy;

    let body = '';
    body += '<div class="wizard-provider-head">' + providerMark(p) +
      '<span class="provider-info"><strong>' + esc(editing ? ('编辑 ' + p.label + ' 连接') : ('连接 ' + p.label)) + '</strong><small>' + esc(editing ? (w.editing.email || '') : '添加后会自动同步最近邮件') + '</small></span>' +
      (!editing ? '<button type="button" class="btn-link" data-wizard-action="change-provider">更换服务商</button>' : '') +
      '</div>';

    if (oauthProvider) {
      const label = oauthProvider === 'google' ? 'Google' : 'Microsoft';
      if (oauthConfigured) {
        body += '<div class="oauth-box"><h4>使用 ' + label + ' 授权登录</h4>' +
          '<p>点击后跳转到 ' + label + ' 完成授权，成功后自动返回 X-Mail 并开始同步。无需手动填写授权码或应用密码。</p>' +
          '<div class="oauth-actions"><button type="button" class="btn btn-oauth" data-wizard-action="oauth"' + (busy ? ' disabled' : '') + '>' +
          (w.oauthBusy ? I('loader', 'spin') + '正在跳转…' : I('external') + '使用 ' + label + ' 继续') + '</button></div></div>';
      } else {
        body += '<div class="oauth-box"><h4>需要先配置 ' + label + ' OAuth 应用</h4>' +
          '<p>' + esc(p.hint || '请先在设置中配置 OAuth 应用凭据。') + '</p>' +
          '<div class="oauth-actions"><button type="button" class="btn btn-secondary" data-wizard-action="goto-oauth">' + I('key') + '去配置 OAuth 应用</button></div></div>';
      }
      if (canPw) body += '<div class="oauth-divider">或者使用' + (w.provider === 'gmail' ? '应用专用密码' : '授权码 / 密码') + '</div>';
    }

    if (canPw) {
      if (p.hint) body += '<div class="callout warn" style="margin-bottom:12px">' + I('info') + '<div>' + esc(p.hint) + '</div></div>';
      const secOpts = (cur) => ['ssl', 'starttls', 'none'].map((v) => '<option value="' + v + '"' + (cur === v ? ' selected' : '') + '>' + (v === 'ssl' ? 'SSL/TLS' : (v === 'starttls' ? 'STARTTLS' : '不加密')) + '</option>').join('');
      body += '<div class="wizard-form">' +
        '<div class="form-grid-2">' +
        '<label class="field-stack"><span>邮箱地址</span><input class="input" id="wiz-email" type="email" placeholder="name@example.com" value="' + esc(form.email) + '"' + (editing ? ' disabled' : '') + ' autocomplete="off" spellcheck="false"></label>' +
        '<label class="field-stack"><span>显示名称（可选）</span><input class="input" id="wiz-name" type="text" placeholder="例如：林间 · 工作" value="' + esc(form.display_name) + '" autocomplete="off"></label>' +
        '</div>' +
        '<label class="field-stack"><span>' + (editing ? '新的授权码 / 密码（留空则不修改）' : (w.provider === 'gmail' ? '应用专用密码' : '授权码 / 密码')) + '</span>' +
        '<input class="input" id="wiz-secret" type="' + 'pass' + 'word' + '" placeholder="' + (editing ? '留空表示保留原凭据' : '不是邮箱登录密码；多数邮箱需填写授权码') + '" value="' + esc(form.secret) + '" autocomplete="new-' + 'pass' + 'word' + '"></label>' +
        '</div>';
      body += '<details class="adv-box"' + (editing || w.provider === 'custom' ? ' open' : '') + '><summary>高级设置 · 服务器与端口</summary><div class="adv-content">' +
        '<label class="field-stack"><span>登录用户名（默认与邮箱地址相同）</span><input class="input" id="wiz-username" type="text" placeholder="name@example.com" value="' + esc(form.username) + '" autocomplete="off" spellcheck="false"></label>' +
        '<div class="form-grid-3">' +
        '<label class="field-stack"><span>IMAP 服务器</span><input class="input" id="wiz-imap-host" type="text" placeholder="imap.example.com" value="' + esc(form.imap_host) + '" autocomplete="off" spellcheck="false"></label>' +
        '<label class="field-stack"><span>端口</span><input class="input" id="wiz-imap-port" type="text" inputmode="numeric" value="' + esc(form.imap_port) + '"></label>' +
        '<label class="field-stack"><span>加密</span><select class="input" id="wiz-imap-sec">' + secOpts(form.imap_security) + '</select></label>' +
        '</div>' +
        '<div class="form-grid-3">' +
        '<label class="field-stack"><span>SMTP 服务器</span><input class="input" id="wiz-smtp-host" type="text" placeholder="smtp.example.com" value="' + esc(form.smtp_host) + '" autocomplete="off" spellcheck="false"></label>' +
        '<label class="field-stack"><span>端口</span><input class="input" id="wiz-smtp-port" type="text" inputmode="numeric" value="' + esc(form.smtp_port) + '"></label>' +
        '<label class="field-stack"><span>加密</span><select class="input" id="wiz-smtp-sec">' + secOpts(form.smtp_security) + '</select></label>' +
        '</div></div></details>';
    }

    if (w.testResult) {
      const r = w.testResult;
      body += '<div class="test-result ' + (r.ok ? 'ok' : 'bad') + '">' +
        '<div class="test-row">' + I(r.imap_ok ? 'check-circle' : 'alert-circle', 'ic-sm') + '<span><strong>IMAP 收信：</strong>' + (r.imap_ok ? ('连接成功，发现 ' + (r.folders || 0) + ' 个文件夹') : esc(r.imap_error || '连接失败')) + '</span></div>' +
        (r.imap_ok ? '<div class="test-row">' + I(r.smtp_ok ? 'check-circle' : 'alert-circle', 'ic-sm') + '<span><strong>SMTP 发信：</strong>' + (r.smtp_ok ? '连接成功' : esc(r.smtp_error || '连接失败')) + '</span></div>' : '') +
        '</div>';
    }
    if (w.error) body += '<p class="form-error wizard-error" role="alert">' + esc(w.error) + '</p>';

    let foot = '';
    if (!canPw && !oauthConfigured) {
      foot = '<button type="button" class="btn btn-secondary" data-wizard-action="cancel">取消</button>' +
        '<button type="button" class="btn btn-primary" data-wizard-action="goto-oauth">去配置 OAuth 应用</button>';
    } else {
      foot = '<button type="button" class="btn btn-secondary" data-wizard-action="cancel">取消</button>';
      if (canPw) {
        foot += '<button type="button" class="btn btn-secondary" data-wizard-action="test"' + (busy ? ' disabled' : '') + '>' +
          (w.testing ? I('loader', 'spin') + '测试中…' : '测试连接') + '</button>';
        foot += '<button type="button" class="btn btn-primary" data-wizard-action="save"' + (busy ? ' disabled' : '') + '>' +
          (w.saving ? I('loader', 'spin') + '保存中…' : (editing ? '保存修改' : '保存并同步')) + '</button>';
      }
    }

    const html =
      '<div class="modal-backdrop" data-wizard-backdrop>' +
      '<div class="modal wizard-modal" role="dialog" aria-modal="true" aria-label="' + esc(editing ? '编辑邮箱' : '添加邮箱账户') + '">' +
      '<div class="modal-head"><div class="wizard-title-wrap">' +
      (!editing ? '<button type="button" class="wizard-back" data-wizard-action="back" aria-label="返回选择服务商" title="返回">' + I('arrow-left') + '</button>' : '') +
      '<h3>' + esc(editing ? '编辑邮箱连接' : '添加邮箱账户') + '</h3></div>' +
      '<button type="button" class="modal-close" data-wizard-action="close" aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="modal-body">' + body + '</div>' +
      '<div class="modal-foot">' + foot + '</div>' +
      '</div></div>';
    openModal(html, 'wizard');
  }

  async function wizardTest(w) {
    captureWizardForm();
    const form = w.form;
    const err = validateWizardForm(form, !!w.editing);
    if (err) { w.error = err; w.testResult = null; renderWizard(); return; }
    w.testing = true; w.error = ''; w.testResult = null;
    renderWizard();
    try {
      const res = await api('/api/accounts/test', {
        method: 'POST',
        body: {
          email: form.email, username: form.username || form.email, secret: form.secret,
          imap_host: form.imap_host, imap_port: Number(form.imap_port), imap_security: form.imap_security,
          smtp_host: form.smtp_host, smtp_port: Number(form.smtp_port), smtp_security: form.smtp_security,
        },
      });
      if (S.wizard !== w) return;
      w.testing = false;
      w.testResult = res;
      if (!res.ok) w.error = '';
      renderWizard();
    } catch (e) {
      if (S.wizard !== w) return;
      w.testing = false;
      if (e.status !== 401) w.error = e.message || '测试失败';
      renderWizard();
    }
  }

  async function wizardSave(w) {
    captureWizardForm();
    const form = w.form;
    const editing = !!w.editing;
    const err = validateWizardForm(form, editing);
    if (err) { w.error = err; renderWizard(); return; }
    w.saving = true; w.error = '';
    renderWizard();
    try {
      if (editing) {
        const patch = {
          display_name: form.display_name, username: form.username || form.email,
          imap_host: form.imap_host, imap_port: Number(form.imap_port), imap_security: form.imap_security,
          smtp_host: form.smtp_host, smtp_port: Number(form.smtp_port), smtp_security: form.smtp_security,
        };
        if (form.secret) patch.secret = form.secret;
        await api('/api/accounts/' + w.editing.id, { method: 'PATCH', body: patch });
        if (S.wizard !== w) return;
        S.wizard = null;
        closeModal();
        toast('邮箱设置已更新', 'success', 2600);
        await refreshOverviewOnly();
        await loadMessages({ silent: true, preserveScroll: true, keepDetail: true });
        try {
          await api('/api/accounts/' + w.editing.id + '/sync', { method: 'POST', body: {} });
          XM.schedulePoll(800);
        } catch (e) { /* ignore */ }
      } else {
        const payload = {
          provider: w.provider, email: form.email, display_name: form.display_name, secret: form.secret,
          username: form.username || form.email,
          imap_host: form.imap_host, imap_port: Number(form.imap_port), imap_security: form.imap_security,
          smtp_host: form.smtp_host, smtp_port: Number(form.smtp_port), smtp_security: form.smtp_security,
        };
        const created = await api('/api/accounts', { method: 'POST', body: payload });
        if (S.wizard !== w) return;
        S.wizard = null;
        closeModal();
        toast('邮箱已添加，正在同步邮件…', 'success', 3200);
        await refreshOverviewOnly();
        await loadMessages({ silent: true, preserveScroll: true, keepDetail: true });
        try {
          await api('/api/accounts/' + created.id + '/sync', { method: 'POST', body: {} });
          XM.schedulePoll(800);
        } catch (e) { /* ignore */ }
      }
    } catch (e) {
      if (S.wizard !== w) return;
      w.saving = false;
      if (e.status !== 401) w.error = e.message || '保存失败，请重试';
      renderWizard();
    }
  }

  async function wizardOAuth(w) {
    if (w.oauthBusy) return;
    captureWizardForm();
    const hint = w.form && w.form.email ? w.form.email : '';
    const p = providerByKey(w.provider);
    const provider = (p && p.oauth_provider) || w.provider;
    w.oauthBusy = true; w.error = '';
    renderWizard();
    try {
      const res = await api('/api/oauth/' + provider + '/start', { method: 'POST', body: { login_hint: hint } });
      if (res && res.url) {
        window.location.href = res.url;
        return;
      }
      throw new Error('未获取到授权地址');
    } catch (e) {
      if (S.wizard !== w) return;
      w.oauthBusy = false;
      if (e.status !== 401) w.error = e.message || '无法发起授权';
      renderWizard();
    }
  }

  function bindWizard() {
    const root = $id('modal-root');
    if (!root) return;
    root.addEventListener('click', (e) => {
      if (S.modalType !== 'wizard' || !S.wizard) return;
      const w = S.wizard;
      if (e.target.classList && e.target.classList.contains('modal-backdrop')) { closeWizard(); return; }
      const provCard = e.target.closest('[data-provider]');
      if (provCard) {
        const key = provCard.dataset.provider;
        w.provider = key; w.step = 2; w.form = wizardDefaults(key, null);
        w.testResult = null; w.error = ''; w.testing = false; w.saving = false; w.oauthBusy = false;
        renderWizard();
        return;
      }
      const btn = e.target.closest('[data-wizard-action]');
      if (!btn) return;
      const action = btn.dataset.wizardAction;
      if (action === 'close' || action === 'cancel') { closeWizard(); return; }
      if (action === 'back' || action === 'change-provider') {
        w.step = 1; w.provider = null; w.form = null; w.testResult = null; w.error = '';
        renderWizard();
        return;
      }
      if (action === 'goto-oauth') {
        S.wizard = null;
        closeModal();
        XM.openSettings('oauth');
        return;
      }
      if (action === 'oauth') { wizardOAuth(w); return; }
      if (action === 'test') { if (!w.testing && !w.saving) wizardTest(w); return; }
      if (action === 'save') { if (!w.saving && !w.testing) wizardSave(w); return; }
    });
  }

  XM.bindCompose = function () { bindCompose(); bindWizard(); };
  XM.renderCompose = renderCompose;
})();
