/* X-Mail · 写邮件与添加邮箱向导 */
(function () {
  'use strict';

  const XM = window.XM;
  const {
    S, I, esc, $id, api, toast, confirmDialog, openModal, closeModal, AUTH_PW,
    fmtFull, fmtRelative, fmtSize, accountById, formatAddr, senderAddr, ensurePrefix,
    refreshOverviewOnly, refreshProviders, schedulePoll, loadMessages,
  } = XM;

  const MAX_FILE = 20 * 1024 * 1024;
  const MAX_TOTAL = 25 * 1024 * 1024;
  const UNDO_MS = 5000;
  const MAX_DRAFTS = 5;
  const MAX_UPLOADS = 2;
  const DRAFTS_KEY = 'xmail.drafts.v1';

  function realAccounts() {
    return (S.overview.accounts || []).filter((a) => !a.is_demo);
  }

  /* ============================================================
     草稿（localStorage，仅本机）
     ============================================================ */
  function readDrafts() {
    try {
      const obj = JSON.parse(localStorage.getItem(DRAFTS_KEY) || '{}');
      return obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : {};
    } catch (e) { return {}; }
  }
  function writeDrafts(all) {
    try { localStorage.setItem(DRAFTS_KEY, JSON.stringify(all)); } catch (e) { /* ignore */ }
  }
  function composeKey(c) {
    return c.mode === 'new' ? 'new' : (c.mode + ':' + (c.sourceId == null ? '' : c.sourceId));
  }
  function deleteDraft(key) {
    const all = readDrafts();
    if (Object.prototype.hasOwnProperty.call(all, key)) {
      delete all[key];
      writeDrafts(all);
    }
  }
  function snapshotCompose(c) {
    const editor = $id('compose-editor');
    if (!editor) return null;
    const val = (id) => { const el = $id(id); return el ? el.value : ''; };
    const html = String(editor.innerHTML || '');
    const text = String(editor.innerText || '').replace(/ /g, ' ').trim();
    const uploads = c.uploads.filter((u) => u.status === 'done' && u.id).map((u) => ({ id: u.id, name: u.name, size: u.size }));
    const fields = {
      fromId: Number(val('compose-from') || c.fromId) || null,
      to: val('compose-to'), cc: val('compose-cc'), bcc: val('compose-bcc'), subject: val('compose-subject'),
    };
    const hasContent = !!(fields.to.trim() || fields.cc.trim() || fields.bcc.trim() || fields.subject.trim() || text || uploads.length);
    return Object.assign({
      key: composeKey(c), mode: c.mode, sourceId: c.sourceId || null, replyToId: c.replyToId || null,
      title: c.title, forwardOf: c.forwardOf || null, fwdAttach: c.fwdAttach !== false,
      fwdCount: c.fwdCount || 0, fwdSize: c.fwdSize || 0,
      html, uploads, updatedAt: Date.now(), hasContent,
    }, fields);
  }
  function persistDraft(c) {
    if (!c || c.sent || c.sending || S.compose !== c) return false;
    const snap = snapshotCompose(c);
    if (!snap) return false;
    const hasContent = snap.hasContent;
    delete snap.hasContent;
    const all = readDrafts();
    const key = snap.key;
    if (!hasContent) {
      if (Object.prototype.hasOwnProperty.call(all, key)) { delete all[key]; writeDrafts(all); }
      return false;
    }
    all[key] = snap;
    const keys = Object.keys(all);
    if (keys.length > MAX_DRAFTS) {
      keys.sort((a, b) => ((all[a] && all[a].updatedAt) || 0) - ((all[b] && all[b].updatedAt) || 0));
      while (keys.length > MAX_DRAFTS) delete all[keys.shift()];
    }
    writeDrafts(all);
    return true;
  }
  function scheduleDraftSave() {
    const c = S.compose;
    if (!c) return;
    clearTimeout(c.draftTimer);
    c.draftTimer = setTimeout(() => {
      c.draftTimer = null;
      if (S.compose === c) persistDraft(c);
    }, 600);
  }
  function saveComposeDraftNow() {
    const c = S.compose;
    if (!c) return;
    clearTimeout(c.draftTimer);
    c.draftTimer = null;
    persistDraft(c);
  }
  XM.saveComposeDraftNow = saveComposeDraftNow;

  /* ============================================================
     写邮件
     ============================================================ */
  function quoteBlock(source, kind) {
    const plain = String(source.plain_text || source.snippet || '').slice(0, 6000);
    const toLine = (source.to || []).map(senderAddr).join('，') || '我';
    const ccLine = (source.cc || []).length ? ('<br>抄送：' + esc((source.cc || []).map(senderAddr).join('，'))) : '';
    const heading = kind === 'forward' ? '转发的邮件' : '原始邮件';
    const lines = esc(plain).replace(/\r\n/g, '\n').replace(/\n/g, '<br>');
    return '<blockquote><p><strong>—— ' + heading + ' ——</strong></p>' +
      '<p>发件人：' + esc(senderAddr({ name: source.sender_name, email: source.sender_email })) +
      '<br>时间：' + esc(fmtFull(source.date_ts)) +
      '<br>收件人：' + esc(toLine) + ccLine +
      '<br>主题：' + esc(source.subject || '（无主题）') + '</p>' +
      '<p>' + lines + '</p></blockquote>';
  }

  function signatureHtml() {
    const sig = String(XM.getSignature ? XM.getSignature() : '').trim();
    if (!sig) return '';
    return '<p>' + esc(sig).replace(/\r?\n/g, '<br>') + '</p>';
  }

  function composeInitialHtml(quoteHtml) {
    const sig = signatureHtml();
    if (quoteHtml) return (sig ? sig + '<p><br></p>' : '<p><br></p>') + quoteHtml;
    return sig;
  }

  const COMPOSE_MODES = { reply: 1, reply_all: 1, forward: 1 };

  function openCompose(mode, source, opts) {
    const mailto = opts && opts.mailto;
    const effMode = mailto ? 'mailto' : ((source && COMPOSE_MODES[mode]) ? mode : 'new');
    const accounts = S.overview.accounts || [];
    if (!accounts.length) { XM.openWizard(); return; }
    const reals = realAccounts();
    const demoOnly = reals.length === 0;
    const fromAccounts = demoOnly ? accounts : reals;
    let fromId = fromAccounts[0] ? fromAccounts[0].id : null;
    if (source && reals.some((a) => Number(a.id) === Number(source.account_id))) fromId = source.account_id;
    const fromAcc = fromAccounts.find((a) => Number(a.id) === Number(fromId)) || fromAccounts[0];

    let to = '', cc = '', bcc = '', subject = '', quoteHtml = '', replyToId = null, title = '新邮件';
    let forwardOf = null, fwdCount = 0, fwdSize = 0;
    if (effMode === 'mailto' && mailto) {
      title = '退订邮件';
      to = String(mailto.to || '');
      cc = String(mailto.cc || '');
      subject = String(mailto.subject || '');
      const bodyText = String(mailto.body || '');
      quoteHtml = bodyText ? esc(bodyText).replace(/\r\n/g, '\n').replace(/\n/g, '<br>') : '';
    } else if (effMode !== 'new') {
      if (effMode === 'reply') {
        title = '回复';
        to = formatAddr(source.sender_name, source.sender_email);
        subject = ensurePrefix(source.subject, 'Re:');
        replyToId = source.id;
      } else if (effMode === 'reply_all') {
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
        const atts = (source.attachments || []).filter((a) => a && !a.inline);
        if (atts.length) {
          forwardOf = source.id;
          fwdCount = atts.length;
          fwdSize = atts.reduce((n, a) => n + (Number(a.size) || 0), 0);
        }
      }
      quoteHtml = quoteBlock(source, effMode);
    }

    const fresh = { to, cc, bcc, subject, quoteHtml };
    const c = {
      mode: effMode, title, replyToId, demoOnly, sourceId: source ? source.id : null,
      fromId, fresh, freshFromId: fromId, freshTitle: title, freshReplyToId: replyToId,
      initial: fresh, uploads: [], busy: false, dirty: false, sent: false, savedRange: null,
      forwardOf, fwdCount, fwdSize, fwdAttach: true,
      pending: null, pendingPayload: null, sending: false, lockedEls: [],
      queue: [], activeUploads: 0, draftTimer: null, draftRestored: false, draftAt: 0,
      ac: { field: '', items: [], index: -1, timer: null, seq: 0, abort: null, cache: {} },
    };

    const key = composeKey(c);
    const draft = readDrafts()[key];
    if (draft && typeof draft === 'object') {
      c.initial = {
        to: String(draft.to || ''), cc: String(draft.cc || ''), bcc: String(draft.bcc || ''),
        subject: String(draft.subject || ''), quoteHtml,
        restoredHtml: typeof draft.html === 'string' ? draft.html : '',
      };
      const did = Number(draft.fromId);
      if (did && fromAccounts.some((a) => Number(a.id) === did)) c.fromId = did;
      if (draft.title) c.title = String(draft.title);
      if (draft.replyToId) c.replyToId = draft.replyToId;
      if (draft.forwardOf != null) c.forwardOf = draft.forwardOf;
      if (draft.fwdAttach === false) c.fwdAttach = false;
      if (draft.fwdCount) c.fwdCount = Number(draft.fwdCount) || c.fwdCount;
      if (draft.fwdSize) c.fwdSize = Number(draft.fwdSize) || c.fwdSize;
      c.uploads = (Array.isArray(draft.uploads) ? draft.uploads : []).filter((u) => u && u.id).map((u) => ({
        key: 'd' + u.id, id: u.id, name: String(u.name || '附件'), size: Number(u.size) || 0, status: 'done', message: '',
      }));
      c.draftRestored = true;
      c.draftAt = Number(draft.updatedAt) || 0;
    }

    S.compose = c;
    renderCompose();
  }
  XM.openCompose = openCompose;

  function renderCompose() {
    const c = S.compose;
    if (!c) return;
    if (c.ac) {
      clearTimeout(c.ac.timer);
      if (c.ac.abort) { try { c.ac.abort.abort(); } catch (e) { /* ignore */ } c.ac.abort = null; }
      c.ac.field = ''; c.ac.items = []; c.ac.index = -1; c.ac.timer = null; c.ac.seq++;
    }
    const accounts = S.overview.accounts || [];
    const fromAccounts = c.demoOnly ? accounts : realAccounts();
    let opts = '';
    fromAccounts.forEach((a) => {
      opts += '<option value="' + a.id + '"' + (Number(a.id) === Number(c.fromId) ? ' selected' : '') + '>' +
        esc((a.display_name || a.email) + ' · ' + a.email) + '</option>';
    });
    const showCc = !!(c.initial.cc || c.initial.bcc);
    const draftNote = c.draftRestored
      ? '<div class="compose-draft-note" id="compose-draft-note">' + I('file-text', 'ic-sm') +
        '<span>已恢复上次未发送的草稿' + (c.draftAt ? '（' + esc(fmtRelative(Math.floor(c.draftAt / 1000))) + '）' : '') + '</span>' +
        '<button type="button" class="btn btn-ghost btn-sm" data-compose-action="discard-draft">丢弃草稿</button></div>'
      : '';
    const fwdNote = (c.forwardOf && c.fwdCount)
      ? '<label class="fwd-attach-note"><input type="checkbox" id="fwd-attach"' + (c.fwdAttach !== false ? ' checked' : '') + '>' +
        '<span>附带原邮件 ' + c.fwdCount + ' 个附件' + (c.fwdSize ? '（' + esc(fmtSize(c.fwdSize)) + '）' : '') + '</span></label>'
      : '';
    const mailtoNote = c.mode === 'mailto'
      ? '<div class="callout callout-info compose-mailto-note">' + I('info', 'ic-sm') +
        '<div>这封邮件由退订链接预填，X-Mail 不会自动发送；请确认收件人和内容后手动点击「发送」。</div></div>'
      : '';
    const initialHtml = (c.draftRestored && typeof c.initial.restoredHtml === 'string')
      ? c.initial.restoredHtml : composeInitialHtml(c.initial.quoteHtml);
    const acInput = (id, label, placeholder, value, extra) =>
      '<div class="compose-row"><label for="' + id + '">' + label + '</label>' +
      '<div class="ac-wrap"><input id="' + id + '" type="text" placeholder="' + placeholder + '" value="' + esc(value) + '" autocomplete="off" spellcheck="false"' +
      ' role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="ac-list"' + (extra || '') + '></div></div>';
    const html =
      '<div class="modal-backdrop" data-compose-backdrop>' +
      '<div class="modal compose-modal" role="dialog" aria-modal="true" aria-label="' + esc(c.title) + '">' +
      '<div class="modal-head"><div><h3>' + esc(c.title) + '</h3></div>' +
      '<button type="button" class="modal-close" data-compose-close aria-label="关闭">' + I('x') + '</button></div>' +
      '<div class="compose-body">' +
      (c.demoOnly ? '<div class="callout warn compose-demo-warn">' + I('alert-circle') + '<div>当前只有演示账户，演示账户不能发信。请先添加一个真实邮箱。<br><button type="button" class="btn-link" data-compose-goto-add style="margin-top:4px">去添加邮箱 →</button></div></div>' : '') +
      mailtoNote +
      draftNote +
      '<div class="compose-row"><label for="compose-from">发件人</label><select id="compose-from"' + (c.demoOnly ? ' disabled' : '') + '>' + opts + '</select></div>' +
      acInput('compose-to', '收件人', '多个地址用逗号分隔', c.initial.to) +
      '<div class="compose-cc-toggle-row"><button type="button" class="btn-link" id="toggle-cc">' + (showCc ? '收起抄送 / 密送' : '添加抄送 / 密送') + '</button></div>' +
      '<div class="cc-bcc-rows' + (showCc ? ' open' : '') + '">' +
      acInput('compose-cc', '抄送', '抄送地址，用逗号分隔', c.initial.cc) +
      acInput('compose-bcc', '密送', '密送地址，用逗号分隔', c.initial.bcc) +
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
      fwdNote +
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
      editor.innerHTML = initialHtml;
      if (c.initial.quoteHtml || c.draftRestored) {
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
    c.queue = [];
    c.uploads.forEach((u) => {
      u.removed = true;
      if (u.status === 'done' && u.id) {
        api('/api/uploads/' + u.id, { method: 'DELETE' }).catch(() => {});
      }
    });
  }

  function discardComposeState() {
    XM.clearComposeTimers();
    closeModal();
    S.compose = null;
  }

  XM.clearComposeTimers = function () {
    const c = S.compose;
    if (!c) return;
    if (c.pending) {
      clearInterval(c.pending.interval);
      clearTimeout(c.pending.timer);
      c.pending = null;
      c.pendingPayload = null;
    }
    if (c.draftTimer) { clearTimeout(c.draftTimer); c.draftTimer = null; }
    if (c.ac) {
      clearTimeout(c.ac.timer);
      c.ac.timer = null;
      if (c.ac.abort) { try { c.ac.abort.abort(); } catch (e) { /* ignore */ } c.ac.abort = null; }
    }
  };

  function requestCloseCompose() {
    const c = S.compose;
    if (!c) return;
    if (c.sending) { toast('邮件正在发送中，请稍候…', 'info', 2400); return; }
    if (c.pending) {
      /* 关闭即撤销：取消发送，保留草稿 */
      cancelPendingSend(c);
      persistDraft(c);
      discardComposeState();
      toast('已取消发送，草稿已保存到本机', 'info', 3000);
      return;
    }
    if (c.sent) { discardComposeState(); return; }
    clearTimeout(c.draftTimer);
    c.draftTimer = null;
    const saved = persistDraft(c);
    discardComposeState();
    if (saved) toast('草稿已保存到本机', 'info', 2600);
  }
  XM.requestCloseCompose = requestCloseCompose;

  function discardDraft() {
    const c = S.compose;
    if (!c) return;
    clearTimeout(c.draftTimer);
    c.draftTimer = null;
    deleteDraft(composeKey(c));
    cleanupComposeUploads();
    c.uploads = [];
    c.activeUploads = 0;
    c.initial = c.fresh;
    c.fromId = c.freshFromId;
    c.title = c.freshTitle;
    c.replyToId = c.freshReplyToId || null;
    c.fwdAttach = true;
    c.draftRestored = false;
    c.draftAt = 0;
    c.dirty = false;
    renderCompose();
    toast('草稿已丢弃', 'info', 2200);
  }

  function handleComposeFiles(files) {
    const c = S.compose;
    if (!c || c.demoOnly) return;
    const list = Array.from(files || []);
    if (!list.length) return;
    let total = c.uploads.reduce((n, u) => n + (u.size || 0), 0);
    let added = 0;
    for (const file of list) {
      if (file.size > MAX_FILE) { toast('「' + file.name + '」超过 20 MB，无法上传', 'error', 4000); continue; }
      if (total + file.size > MAX_TOTAL) { toast('附件总大小不能超过 25 MB', 'error', 4000); continue; }
      total += file.size;
      const key = 'u' + Date.now().toString(36) + Math.random().toString(36).slice(2, 7);
      const entry = { key, name: file.name, size: file.size, status: 'uploading', id: null, message: '' };
      c.uploads.push(entry);
      c.queue.push({ file, entry });
      added++;
    }
    if (!added) return;
    c.dirty = true;
    renderComposeAttachments();
    pumpUploadQueue(c);
  }

  function pumpUploadQueue(c) {
    if (!c || S.compose !== c) return;
    while (c.activeUploads < MAX_UPLOADS && c.queue.length) {
      const job = c.queue.shift();
      c.activeUploads++;
      uploadOne(c, job.file, job.entry).then(() => {
        c.activeUploads = Math.max(0, c.activeUploads - 1);
        if (S.compose === c) pumpUploadQueue(c);
      });
    }
  }

  async function uploadOne(owner, file, entry) {
    try {
      const res = await api('/api/uploads?filename=' + encodeURIComponent(file.name) + '&type=' + encodeURIComponent(file.type || ''), {
        method: 'POST',
        raw: file,
        headers: { 'Content-Type': file.type || 'application/octet-stream' },
        timeout: 120000,
      });
      if (entry.removed || S.compose !== owner) {
        api('/api/uploads/' + res.id, { method: 'DELETE' }).catch(() => {});
        return;
      }
      entry.id = res.id;
      entry.name = res.filename || file.name;
      entry.size = res.size;
      entry.status = 'done';
    } catch (e) {
      if (entry.removed || S.compose !== owner) return;
      entry.status = 'error';
      entry.message = e.message || '上传失败';
      if (e.status !== 401) toast('「' + file.name + '」上传失败：' + entry.message, 'error', 4500);
    }
    if (S.compose === owner) {
      renderComposeAttachments();
      scheduleDraftSave();
    }
  }

  function removeComposeUpload(key) {
    const c = S.compose;
    if (!c) return;
    const idx = c.uploads.findIndex((u) => u.key === key);
    if (idx === -1) return;
    const u = c.uploads[idx];
    c.queue = c.queue.filter((job) => job.entry !== u);
    u.removed = true;
    if (u.status === 'done' && u.id) api('/api/uploads/' + u.id, { method: 'DELETE' }).catch(() => {});
    c.uploads.splice(idx, 1);
    c.dirty = true;
    renderComposeAttachments();
    scheduleDraftSave();
  }

  /* ---------- 撤销发送 ---------- */
  function setComposeLocked(c, locked) {
    const modal = document.querySelector('.compose-modal');
    if (!modal) return;
    modal.classList.toggle('compose-locked', locked);
    const editor = $id('compose-editor');
    if (locked) {
      const els = [];
      modal.querySelectorAll('.compose-body input, .compose-body select, .compose-body button, .compose-foot button').forEach((el) => {
        if (!el.disabled) { el.disabled = true; els.push(el); }
      });
      if (editor) { editor.setAttribute('contenteditable', 'false'); els.push(editor); }
      c.lockedEls = els;
    } else {
      (c.lockedEls || []).forEach((el) => {
        if (el === editor) el.setAttribute('contenteditable', 'true');
        else el.disabled = false;
      });
      c.lockedEls = [];
    }
  }

  function startUndoSend(c, payload) {
    c.pendingPayload = payload;
    c.pending = { until: Date.now() + UNDO_MS, timer: null, interval: null };
    setComposeLocked(c, true);
    const btn = $id('send-btn');
    if (btn) btn.disabled = true;
    const modal = document.querySelector('.compose-modal');
    const foot = modal ? modal.querySelector('.compose-foot') : null;
    if (modal && foot && !$id('compose-undo')) {
      const bar = document.createElement('div');
      bar.className = 'compose-undo';
      bar.id = 'compose-undo';
      bar.setAttribute('role', 'status');
      bar.innerHTML = '<span id="compose-undo-text">将在 ' + (UNDO_MS / 1000) + ' 秒后发送</span>' +
        '<div class="undo-bar" aria-hidden="true"><div class="undo-fill" id="compose-undo-fill" style="width:100%"></div></div>' +
        '<button type="button" class="btn btn-secondary btn-sm" id="compose-undo-btn">' + I('rotate-ccw', 'ic-sm') + '撤销</button>';
      modal.insertBefore(bar, foot);
    }
    const text = $id('compose-undo-text');
    const fill = $id('compose-undo-fill');
    let lastSec = -1;
    const tick = () => {
      if (!c.pending || S.compose !== c) return;
      const remain = Math.max(0, c.pending.until - Date.now());
      if (fill) fill.style.width = (remain / UNDO_MS * 100).toFixed(1) + '%';
      const sec = Math.max(1, Math.ceil(remain / 1000));
      if (sec !== lastSec) {
        lastSec = sec;
        if (text) text.textContent = '将在 ' + sec + ' 秒后发送';
      }
    };
    tick();
    c.pending.interval = setInterval(tick, 100);
    c.pending.timer = setTimeout(() => { finishPendingSend(c); }, UNDO_MS);
    XM.announce('邮件将在 ' + (UNDO_MS / 1000) + ' 秒后发送，可撤销');
  }

  function cancelPendingSend(c) {
    if (!c || !c.pending) return false;
    clearInterval(c.pending.interval);
    clearTimeout(c.pending.timer);
    c.pending = null;
    c.pendingPayload = null;
    const bar = $id('compose-undo');
    if (bar) bar.remove();
    setComposeLocked(c, false);
    const btn = $id('send-btn');
    if (btn) { btn.disabled = !!c.demoOnly; btn.innerHTML = I('send') + '发送'; }
    return true;
  }

  async function finishPendingSend(c) {
    if (!c || !c.pending || S.compose !== c) return;
    const payload = c.pendingPayload;
    clearInterval(c.pending.interval);
    clearTimeout(c.pending.timer);
    c.pending = null;
    c.pendingPayload = null;
    c.sending = true;
    const btn = $id('send-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = I('loader', 'spin') + '发送中…'; }
    const text = $id('compose-undo-text');
    if (text) text.textContent = '正在发送…';
    const fill = $id('compose-undo-fill');
    if (fill) fill.style.width = '100%';
    const undoBtn = $id('compose-undo-btn');
    if (undoBtn) undoBtn.hidden = true;
    try {
      await api('/api/send', { method: 'POST', body: payload, timeout: 120000 });
      c.sent = true;
      deleteDraft(composeKey(c));
      closeModal();
      S.compose = null;
      toast('邮件已发送', 'success', 3000);
      XM.announce('邮件已发送');
      await refreshOverviewOnly();
    } catch (e) {
      if (S.compose !== c) return;
      c.sending = false;
      const bar = $id('compose-undo');
      if (bar) bar.remove();
      setComposeLocked(c, false);
      if (btn) { btn.disabled = !!c.demoOnly; btn.innerHTML = I('send') + '发送'; }
      if (e.status === 401) return;
      if (e.timeout) {
        showComposeError('发送超时，结果未知：请先检查「已发送」文件夹，确认未发出后再重试。');
      } else {
        showComposeError(e.message || '发送失败，请重试');
      }
      scheduleDraftSave();
    }
  }

  /* ---------- 收件人自动补全 ---------- */
  const AC_FIELDS = ['compose-to', 'compose-cc', 'compose-bcc'];

  function acState() {
    const c = S.compose;
    if (!c.ac) c.ac = { field: '', items: [], index: -1, timer: null, seq: 0, abort: null, cache: {} };
    if (!c.ac.cache) c.ac.cache = {};
    return c.ac;
  }

  function acCurrentSegment(input) {
    const val = input.value || '';
    const m = val.match(/^(.*[,;，；]\s*)?([^,;，；]*)$/);
    const prefix = m && m[1] ? m[1] : '';
    const raw = m && m[2] != null ? m[2] : '';
    return { prefix, seg: raw.trim() };
  }

  function acHide() {
    const c = S.compose;
    if (!c) return;
    const ac = acState();
    clearTimeout(ac.timer);
    ac.timer = null;
    if (ac.abort) { try { ac.abort.abort(); } catch (e) { /* ignore */ } ac.abort = null; }
    ac.field = '';
    ac.items = [];
    ac.index = -1;
    ac.seq++;
    const list = $id('ac-list');
    if (list) { list.hidden = true; list.innerHTML = ''; }
    document.querySelectorAll('.ac-wrap input[role="combobox"]').forEach((inp) => {
      inp.setAttribute('aria-expanded', 'false');
      inp.removeAttribute('aria-activedescendant');
    });
  }

  function acSetActive(index, scroll) {
    const c = S.compose;
    if (!c) return;
    const ac = acState();
    if (!ac.items.length) return;
    const n = ac.items.length;
    ac.index = ((index % n) + n) % n;
    const list = $id('ac-list');
    if (list) {
      list.querySelectorAll('.ac-item').forEach((el, i) => {
        const on = i === ac.index;
        el.classList.toggle('active', on);
        el.setAttribute('aria-selected', on ? 'true' : 'false');
      });
    }
    const input = $id(ac.field);
    if (input) input.setAttribute('aria-activedescendant', 'ac-opt-' + ac.index);
    if (scroll) {
      const active = $id('ac-opt-' + ac.index);
      if (active && active.scrollIntoView) {
        try { active.scrollIntoView({ block: 'nearest' }); } catch (e) { /* ignore */ }
      }
    }
  }

  function acShow(input, items, index) {
    const wrap = input.closest('.ac-wrap');
    if (!wrap) return;
    let list = $id('ac-list');
    if (!list) {
      list = document.createElement('div');
      list.id = 'ac-list';
      list.className = 'ac-list';
      list.setAttribute('role', 'listbox');
    }
    if (list.parentNode !== wrap) wrap.appendChild(list);
    let html = '';
    items.forEach((it, i) => {
      html += '<button type="button" class="ac-item' + (i === index ? ' active' : '') + '" role="option" id="ac-opt-' + i +
        '" data-ac-index="' + i + '" aria-selected="' + (i === index ? 'true' : 'false') + '">' +
        (it.name ? '<span class="ac-name">' + esc(it.name) + '</span>' : '') +
        '<span class="ac-mail">' + esc(it.email) + '</span></button>';
    });
    list.innerHTML = html;
    list.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    input.setAttribute('aria-controls', 'ac-list');
    acSetActive(index, true);
  }

  function acPick(input, index) {
    const c = S.compose;
    if (!c) return;
    const ac = acState();
    const item = ac.items[index];
    if (!item) return;
    const prefix = acCurrentSegment(input).prefix;
    const text = item.name ? (item.name + ' <' + item.email + '>') : item.email;
    const next = prefix + text + ', ';
    input.value = next;
    c.dirty = true;
    const err = $id('compose-error');
    if (err && !err.hidden) err.hidden = true;
    acHide();
    try {
      input.focus();
      input.setSelectionRange(next.length, next.length);
    } catch (e) { /* ignore */ }
    scheduleDraftSave();
  }

  function onAcInput(input) {
    const c = S.compose;
    if (!c) return;
    const ac = acState();
    clearTimeout(ac.timer);
    ac.timer = null;
    if (ac.abort) { try { ac.abort.abort(); } catch (e) { /* ignore */ } ac.abort = null; }
    const seq = ++ac.seq;
    const seg = acCurrentSegment(input).seg;
    if (!seg || seg.length > 80 || seg.indexOf('<') >= 0 || /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(seg)) {
      if (ac.field === input.id) acHide();
      return;
    }
    const cacheKey = seg.toLowerCase();
    if (Object.prototype.hasOwnProperty.call(ac.cache, cacheKey)) {
      const cached = ac.cache[cacheKey];
      if (!Array.isArray(cached) || !cached.length) { acHide(); return; }
      ac.field = input.id;
      ac.items = cached;
      ac.index = 0;
      acShow(input, cached, 0);
      return;
    }
    ac.timer = setTimeout(async () => {
      ac.timer = null;
      if (S.compose !== c || seq !== ac.seq) return;
      const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
      ac.abort = ctrl;
      try {
        const res = await api('/api/contacts?q=' + encodeURIComponent(seg) + '&limit=8', { timeout: 6000, signal: ctrl ? ctrl.signal : undefined });
        if (ac.abort === ctrl) ac.abort = null;
        if (S.compose !== c || seq !== ac.seq) return;
        const items = (res && Array.isArray(res.items)) ? res.items : [];
        ac.cache[cacheKey] = items;
        const keys = Object.keys(ac.cache);
        if (keys.length > 40) delete ac.cache[keys[0]];
        if (!items.length) { acHide(); return; }
        ac.field = input.id;
        ac.items = items;
        ac.index = 0;
        acShow(input, items, 0);
      } catch (e) {
        if (ac.abort === ctrl) ac.abort = null;
        if (S.compose === c && seq === ac.seq && !(e && e.canceled)) acHide();
      }
    }, 160);
  }

  function handleAcKey(e, input) {
    const c = S.compose;
    if (!c) return false;
    const ac = acState();
    const list = $id('ac-list');
    const open = ac.field === input.id && ac.items.length > 0 && list && !list.hidden;
    if (!open) return false;
    if (e.key === 'ArrowDown') { e.preventDefault(); acSetActive(ac.index + 1, true); return true; }
    if (e.key === 'ArrowUp') { e.preventDefault(); acSetActive(ac.index - 1, true); return true; }
    if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); acPick(input, ac.index); return true; }
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); acHide(); return true; }
    return false;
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

  function sendCompose() {
    const c = S.compose;
    if (!c || c.pending || c.sending) return;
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
    if (c.forwardOf && c.fwdAttach) payload.forward_of_id = c.forwardOf;
    const err = $id('compose-error');
    if (err) err.hidden = true;
    c.dirty = true;
    acHide();
    persistDraft(c);
    startUndoSend(c, payload);
  }

  function bindCompose() {
    const root = $id('modal-root');
    if (!root) return;
    window.addEventListener('beforeunload', (e) => {
      const c = S.compose;
      if (c && (c.pending || c.sending)) {
        e.preventDefault();
        e.returnValue = '';
      }
    });
    window.addEventListener('pagehide', () => {
      if (S.compose) saveComposeDraftNow();
    });
    root.addEventListener('mousedown', (e) => {
      if (S.modalType === 'compose' && e.target.closest('.editor-toolbar button, .ac-item')) e.preventDefault();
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
        scheduleDraftSave();
        if (e.target.id && AC_FIELDS.includes(e.target.id)) onAcInput(e.target);
      }
    });
    root.addEventListener('focusout', (e) => {
      if (S.modalType !== 'compose' || !S.compose) return;
      if (e.target && e.target.id && AC_FIELDS.includes(e.target.id)) {
        const list = $id('ac-list');
        if (e.relatedTarget && list && list.contains(e.relatedTarget)) return;
        acHide();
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
        scheduleDraftSave();
      } else if (e.target && e.target.id === 'fwd-attach' && S.compose) {
        S.compose.fwdAttach = !!e.target.checked;
        S.compose.dirty = true;
        scheduleDraftSave();
      }
    });
    root.addEventListener('keydown', (e) => {
      if (S.modalType !== 'compose' || !S.compose) return;
      if (e.target && e.target.id && AC_FIELDS.includes(e.target.id)) {
        if (handleAcKey(e, e.target)) return;
      }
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
      const acItem = e.target.closest('.ac-item');
      if (acItem) {
        const ac = acState();
        const input = $id(ac.field);
        if (input) acPick(input, Number(acItem.dataset.acIndex));
        return;
      }
      if (e.target.closest('#compose-undo-btn')) {
        if (cancelPendingSend(c)) {
          toast('已撤销发送，可继续编辑', 'info', 2400);
          XM.announce('已撤销发送');
          const ed = $id('compose-editor');
          if (ed) { try { ed.focus(); } catch (err) { /* ignore */ } }
        }
        return;
      }
      if (e.target.closest('[data-compose-action="discard-draft"]')) { discardDraft(); return; }
      if (e.target.closest('[data-compose-goto-add]')) {
        persistDraft(c);
        discardComposeState();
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
    const w = {
      step: key ? 2 : 1,
      provider: key,
      editing: editing || null,
      form: key ? wizardDefaults(key, editing) : null,
      testResult: null, testing: false, saving: false, oauthBusy: false, error: '',
    };
    S.wizard = w;
    renderWizard();
    if (w.step === 1 && !(S.providers || []).length && XM.refreshProviders) {
      XM.refreshProviders().then(() => {
        if (S.wizard === w && w.step === 1) renderWizard();
      });
    }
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
      if (!(S.providers || []).length) {
        cards = '<p class="help" style="grid-column:1/-1;margin:10px 0">正在加载邮箱服务商…</p>';
      }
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
        '<div class="callout info" style="margin-top:14px">' + I('shield') + '<div>授权码与邮件内容只保存在这台服务器上；仅在你主动使用邮件翻译时会发送给当前翻译平台。凭据使用 AES-256-GCM 加密后写入本地数据库。</div></div>' +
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
      const oauthLabelMap = { google: 'Google', microsoft: 'Microsoft' };
      const label = oauthLabelMap[oauthProvider] || (p.oauth_label || oauthProvider);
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
