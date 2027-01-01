/* X-Mail · 入口：全局快捷键、弹窗焦点管理、启动 */
(function () {
  'use strict';

  const XM = window.XM;
  const { S } = XM;

  function modalOpen() {
    if (S.modalType) return true;
    // 临时邮箱二维码弹窗不走 #modal-root（不能用 S.modalType，否则 #app 会被 inert）
    return !!(S.view === 'temp-mail' && S.tempMail && S.tempMail.qrOpen);
  }

  function isTyping(target) {
    if (!target || !target.tagName) return false;
    const tag = target.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable === true;
  }

  function activeModal() {
    return document.querySelector('#modal-root .modal');
  }

  function trapTab(e) {
    const modal = activeModal();
    if (!modal) return;
    const selector = 'button:not([disabled]), [href], input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"]), [contenteditable="true"]';
    const nodes = Array.from(modal.querySelectorAll(selector)).filter((el) => {
      if (el.hasAttribute('hidden')) return false;
      const rects = el.getClientRects();
      return rects.length > 0;
    });
    if (!nodes.length) return;
    const first = nodes[0];
    const last = nodes[nodes.length - 1];
    const active = document.activeElement;
    const inside = active && modal.contains(active);
    if (e.shiftKey) {
      if (!inside || active === first) { e.preventDefault(); last.focus(); }
    } else if (!inside || active === last) {
      e.preventDefault(); first.focus();
    }
  }

  function selectedIndex() {
    return S.items.findIndex((i) => i.id === S.selectedId);
  }

  function moveSelection(delta) {
    if (S.attachViewer && S.attachViewer.key && XM.stepAttachmentPreview) {
      XM.stepAttachmentPreview(delta);
      return;
    }
    const moveDef = (XM.views && XM.views.resolve(S.view)) || null;
    if (moveDef && moveDef.caps && moveDef.caps.keyboardMail === false) return;
    if (XM.stepMessage) { XM.stepMessage(delta); return; }
    if (!S.items.length) return;
    const cur = selectedIndex();
    let next;
    if (cur === -1) next = delta > 0 ? 0 : S.items.length - 1;
    else next = Math.max(0, Math.min(S.items.length - 1, cur + delta));
    const item = S.items[next];
    if (!item) return;
    if (item.id === S.selectedId) {
      const row = document.querySelector('.msg-row.active');
      if (row) row.scrollIntoView({ block: 'nearest' });
      return;
    }
    XM.selectMessage(item.id);
    requestAnimationFrame(() => {
      const row = document.querySelector('.msg-row.active');
      if (row) row.scrollIntoView({ block: 'nearest' });
    });
  }

  function onKeydown(e) {
    if (e.defaultPrevented) return;

    /* 确认框自行处理按键 */
    if (document.querySelector('.confirm-modal')) return;

    if (e.key === 'Escape') {
      if (S.view === 'temp-mail' && S.tempMail && S.tempMail.qrOpen) {
        e.preventDefault();
        if (XM.TempMail && XM.TempMail.closeQr) XM.TempMail.closeQr();
        return;
      }
      const readerMenu = document.querySelector('#reader-pane .reader-menu:not([hidden])');
      if (readerMenu) {
        e.preventDefault();
        if (XM.closeReaderMenu) XM.closeReaderMenu();
        const trigger = document.querySelector('#reader-pane [data-reader-action="toggle-more"]');
        if (trigger) { try { trigger.focus(); } catch (err) { /* ignore */ } }
        return;
      }
      const bulkMenu = document.querySelector('#bulk-bar .bulk-menu:not([hidden])');
      if (bulkMenu) {
        e.preventDefault();
        if (XM.hideBulkMenu) XM.hideBulkMenu();
        const trigger = document.querySelector('#bulk-bar [data-bulk-menu]');
        if (trigger) { try { trigger.focus(); } catch (err) { /* ignore */ } }
        return;
      }
      if (S.modalType === 'compose') { e.preventDefault(); XM.requestCloseCompose(); return; }
      if (S.modalType === 'wizard') { e.preventDefault(); XM.closeWizard(); return; }
      if (S.modalType === 'settings') { e.preventDefault(); XM.closeSettings(); return; }
      if (S.modalType === 'help') { e.preventDefault(); XM.closeHelp(); return; }
      if (S.modalType === 'preview') { e.preventDefault(); XM.closeAttachmentPreview(); return; }
      if (['snooze', 'labels', 'view', 'block'].includes(S.modalType)) {
        e.preventDefault();
        if (XM.closeModal) XM.closeModal();
        if (S.settingsOpen && S.settingsTab === 'organize' && XM.renderSettings) XM.renderSettings();
        return;
      }
      if (S.filterPanelOpen && XM.closeFilterPanel) {
        e.preventDefault();
        XM.closeFilterPanel();
        const filterBtn = document.getElementById('search-filter-btn');
        if (filterBtn) { try { filterBtn.focus(); } catch (err) { /* ignore */ } }
        return;
      }
      if (S.sidebarOpen) { e.preventDefault(); XM.closeSidebar(); return; }
      if (S.attachViewer && S.attachViewer.key && XM.closeAttachmentPreview) {
        e.preventDefault();
        XM.closeAttachmentPreview();
        return;
      }
      if (document.body.classList.contains('reading')) { e.preventDefault(); XM.closeReader(); return; }
      return;
    }

    if (e.key === 'Tab' && modalOpen()) {
      trapTab(e);
      return;
    }

    if (modalOpen()) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (S.auth && S.auth.required && !S.auth.authenticated) return;
    if (isTyping(e.target)) return;

    const key = e.key;
    const onControl = e.target && e.target.closest && e.target.closest('button, a, [role="button"], [role="tab"]');
    if (onControl && (key === 'Enter' || key === ' ')) return;

    const viewDef = (XM.views && XM.views.resolve(S.view)) || null;
    const mailKeys = !viewDef || !viewDef.caps || viewDef.caps.keyboardMail !== false;
    if (!mailKeys) {
      if (key === '?') { e.preventDefault(); if (XM.openHelp) XM.openHelp(); }
      else if (key === 'c') { e.preventDefault(); XM.openCompose('new'); }
      return;
    }

    if (key === 'j') { e.preventDefault(); moveSelection(1); return; }
    if (key === 'k') { e.preventDefault(); moveSelection(-1); return; }
    if (key === 'Enter') {
      if (S.selectedId == null) { e.preventDefault(); moveSelection(1); }
      return;
    }
    if (key === '?') {
      e.preventDefault();
      if (XM.openHelp) XM.openHelp();
      return;
    }
    if (key === 's') {
      if (S.selectedId != null) { e.preventDefault(); XM.toggleFlag(S.selectedId, 'star'); }
      return;
    }
    if (key === 'u') {
      if (S.selectedId != null) { e.preventDefault(); XM.toggleFlag(S.selectedId, 'read'); }
      return;
    }
    if (key === 'e') {
      if (S.selectedId != null) { e.preventDefault(); if (XM.archiveCurrent) XM.archiveCurrent(); }
      return;
    }
    if (key === 'x') {
      if (S.selectedId != null) { e.preventDefault(); if (XM.toggleSelectCurrent) XM.toggleSelectCurrent(); }
      return;
    }
    if (key === '#' || key === 'Delete') {
      if (S.selectedId != null) { e.preventDefault(); if (XM.deleteCurrent) XM.deleteCurrent(); }
      return;
    }
    if (key === 'a') {
      if (S.detail) { e.preventDefault(); XM.openCompose('reply_all', S.detail); }
      return;
    }
    if (key === 'r') {
      if (S.detail) { e.preventDefault(); XM.openCompose('reply', S.detail); }
      return;
    }
    if (key === 'f') {
      if (S.detail) { e.preventDefault(); XM.openCompose('forward', S.detail); }
      return;
    }
    if (key === 'c') { e.preventDefault(); XM.openCompose('new'); return; }
    if (key === '/') {
      if (XM.expandListHeader) XM.expandListHeader();
      const inp = document.getElementById('search-input');
      if (inp) { e.preventDefault(); inp.focus(); inp.select(); }
      return;
    }
  }

  function init() {
    document.addEventListener('keydown', onKeydown);
    if (XM.bindSettings) XM.bindSettings();
    if (XM.bindCompose) XM.bindCompose();
    XM.boot();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
