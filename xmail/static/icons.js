/* X-Mail 图标集（内联 SVG，无外部依赖） */
(function () {
  const P = {
    inbox: '<polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
    mail: '<rect x="2.5" y="4.5" width="19" height="15" rx="3"/><path d="m3.5 7 7.1 5.4a2.4 2.4 0 0 0 2.8 0L20.5 7"/>',
    'mail-open': '<path d="M21.2 8.5v9.6a2 2 0 0 1-2 2H4.8a2 2 0 0 1-2-2V8.5"/><path d="m2.8 8.5 8.3-5.3a2 2 0 0 1 2.1 0l8.3 5.3"/><path d="m2.8 8.5 8 5.6a2.3 2.3 0 0 0 2.4 0l8-5.6"/>',
    'mail-plus': '<path d="M21.5 12.5V19a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9"/><path d="m3.5 7 7.1 5.4a2.4 2.4 0 0 0 2.8 0L20 8"/><path d="M19 2v6M16 5h6"/>',
    star: '<polygon points="12 2.8 15 8.8 21.6 9.8 16.8 14.5 17.9 21.1 12 18 6.1 21.1 7.2 14.5 2.4 9.8 9 8.8 12 2.8"/>',
    'star-filled': '<polygon fill="currentColor" stroke="none" points="12 2.8 15 8.8 21.6 9.8 16.8 14.5 17.9 21.1 12 18 6.1 21.1 7.2 14.5 2.4 9.8 9 8.8 12 2.8"/>',
    paperclip: '<path d="m21.4 11.1-8.9 8.9a5.6 5.6 0 0 1-7.9-7.9l9.2-9.2a3.7 3.7 0 0 1 5.3 5.3l-9.2 9.2a1.9 1.9 0 0 1-2.6-2.6l8.4-8.4"/>',
    sliders: '<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    compose: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4Z"/>',
    refresh: '<path d="M21 12a9 9 0 0 1-15.5 6.2L3 15.8"/><path d="M3 21v-5.2h5.2"/><path d="M3 12a9 9 0 0 1 15.5-6.2L21 8.2"/><path d="M21 3v5.2h-5.2"/>',
    search: '<circle cx="11" cy="11" r="7.2"/><path d="m20.5 20.5-4.2-4.2"/>',
    x: '<path d="M18 6 6 18M6 6l12 12"/>',
    menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
    'arrow-left': '<path d="M19 12H5M11.5 5.5 5 12l6.5 6.5"/>',
    reply: '<polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/>',
    'reply-all': '<polyline points="7 17 2 12 7 7"/><polyline points="12 17 7 12 12 7"/><path d="M22 18v-2a4 4 0 0 0-4-4H7"/>',
    forward: '<polyline points="15 17 20 12 15 7"/><path d="M4 18v-2a4 4 0 0 1 4-4h12"/>',
    trash: '<path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6M10 11v6M14 11v6"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    'check-circle': '<circle cx="12" cy="12" r="9.2"/><path d="m8.2 12.2 2.6 2.6 5-5.2"/>',
    'alert-circle': '<circle cx="12" cy="12" r="9.2"/><path d="M12 7.5v5M12 16.2h.01"/>',
    'alert-triangle': '<path d="M10.3 3.8 2.2 17.5A2 2 0 0 0 3.9 20.5h16.2a2 2 0 0 0 1.7-3L13.7 3.8a2 2 0 0 0-3.4 0Z"/><path d="M12 9v4M12 16.8h.01"/>',
    copy: '<rect x="9" y="9" width="11.5" height="11.5" rx="2.2"/><path d="M5.5 15H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v.5"/>',
    download: '<path d="M12 3v12M7.5 10.5 12 15l4.5-4.5M4 20h16"/>',
    file: '<path d="M14 2.5H6.5a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8Z"/><path d="M14 2.5V8h5.5"/>',
    'file-text': '<path d="M14 2.5H6.5a2 2 0 0 0-2 2v15a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2V8Z"/><path d="M14 2.5V8h5.5M8.5 13h7M8.5 17h5"/>',
    image: '<rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="8.5" cy="9.5" r="1.6"/><path d="m21 15-4.8-4.8L6.5 20"/>',
    'chevron-down': '<path d="m6 9 6 6 6-6"/>',
    'chevron-right': '<path d="m9 6 6 6-6 6"/>',
    link: '<path d="M10 13a5 5 0 0 0 7.1.1l2.3-2.3a5 5 0 0 0-7.1-7.1L11 5"/><path d="M14 11a5 5 0 0 0-7.1-.1L4.6 13.2a5 5 0 0 0 7.1 7.1L13 19"/>',
    languages: '<path d="M4 5.5h8M8 3.5v2M6.1 5.5c0 3.3-1.3 5.5-3.2 7.2M5.3 8.2c1.2 1.9 2.7 3.3 4.6 4.2"/><path d="M12.5 20.5 16.4 10l3.9 10.5M13.8 17.2h5.2"/>',
    bold: '<path d="M7 4.5h6a3.8 3.8 0 0 1 0 7.5H7Z"/><path d="M7 12h7a4 4 0 0 1 0 8H7Z"/>',
    italic: '<path d="M19 4h-9M14 20H5M15 4 9 20"/>',
    underline: '<path d="M6 4v6a6 6 0 0 0 12 0V4M4 20h16"/>',
    list: '<path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01"/>',
    'list-ordered': '<path d="M10 6h11M10 12h11M10 18h11M4 6h1v4M4 10h2M6 18H4c0-1 2-2 2-3s-1-1.5-2-1"/>',
    quote: '<path d="M10 11H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v5c0 2.5-1.5 4.2-4 5"/><path d="M20 11h-4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v5c0 2.5-1.5 4.2-4 5"/>',
    send: '<path d="M21.5 2.5 11 13"/><path d="m21.5 2.5-6.8 19-3.7-8.5-8.5-3.7Z"/>',
    lock: '<rect x="4.5" y="10.5" width="15" height="10.5" rx="2.5"/><path d="M8 10.5V7.2a4 4 0 0 1 8 0v3.3"/>',
    eye: '<path d="M2.2 12S5.8 5.2 12 5.2 21.8 12 21.8 12 18.2 18.8 12 18.8 2.2 12 2.2 12Z"/><circle cx="12" cy="12" r="3"/>',
    'eye-off': '<path d="M3 3l18 18M10.6 5.4A10.4 10.4 0 0 1 12 5.2c6.2 0 9.8 6.8 9.8 6.8a17.6 17.6 0 0 1-3.3 4.1M6.2 6.9A17.5 17.5 0 0 0 2.2 12s3.6 6.8 9.8 6.8a9.9 9.9 0 0 0 4.3-1M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
    shield: '<path d="M12 22s8-3.8 8-10.2V5.3L12 2.2 4 5.3v6.5C4 18.2 12 22 12 22Z"/><path d="m8.8 11.8 2.3 2.3 4.2-4.4"/>',
    external: '<path d="M14 3h7v7M21 3l-9 9M18 13.5V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h5.5"/>',
    pause: '<rect x="6.5" y="4.5" width="3.6" height="15" rx="1.2" fill="currentColor" stroke="none"/><rect x="13.9" y="4.5" width="3.6" height="15" rx="1.2" fill="currentColor" stroke="none"/>',
    play: '<path d="M7 4.8v14.4a1 1 0 0 0 1.5.9l11.2-7.2a1 1 0 0 0 0-1.7L8.5 3.9A1 1 0 0 0 7 4.8Z" fill="currentColor" stroke="none"/>',
    logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',
    info: '<circle cx="12" cy="12" r="9.2"/><path d="M12 11v5M12 7.8h.01"/>',
    clock: '<circle cx="12" cy="12" r="9.2"/><path d="M12 7v5.3l3.3 2"/>',
    edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4Z"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4.5 21a7.5 7.5 0 0 1 15 0"/>',
    server: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/>',
    key: '<circle cx="8" cy="15" r="4.5"/><path d="m11.3 11.8 8.2-8.2M16.5 6.5l2.5 2.5M14 9l2 2"/>',
    sparkles: '<path d="m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8Z"/><path d="m19 15 .8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8Z"/>',
    loader: '<path d="M12 3a9 9 0 1 0 9 9" />',
    'rotate-ccw': '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
    'arrow-right': '<path d="M5 12h14M12.5 5.5 19 12l-6.5 6.5"/>',
    'corner-down-left': '<polyline points="9 10 4 15 9 20"/><path d="M20 4v7a4 4 0 0 1-4 4H4"/>',
    'chevron-up': '<path d="m6 15 6-6 6 6"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.2M12 19.3v2.2M4.6 4.6l1.6 1.6M17.8 17.8l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.6 19.4l1.6-1.6M17.8 6.2l1.6-1.6"/>',
    moon: '<path d="M20.5 14.2A8.6 8.6 0 0 1 9.8 3.5a8.6 8.6 0 1 0 10.7 10.7Z"/>',
    monitor: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
    help: '<circle cx="12" cy="12" r="9.2"/><path d="M9.4 9.3a2.7 2.7 0 0 1 5.2 1c0 1.8-2.6 2.2-2.6 3.7M12 17h.01"/>',
    layers: '<path d="m12 3 9 5-9 5-9-5Z"/><path d="m3 13 9 5 9-5"/>',
    bell: '<path d="M6 9a6 6 0 0 1 12 0c0 5 2 6.5 2 6.5H4S6 14 6 9Z"/><path d="M10 19.5a2.2 2.2 0 0 0 4 0"/>',
    folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 3h8a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    archive: '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8M10 12h4"/>',
    'more-horizontal': '<circle cx="5" cy="12" r="1.4" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.4" fill="currentColor" stroke="none"/>',
    printer: '<path d="M6 9V3h12v6M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="7" rx="1"/>',
    filter: '<path d="M3 5h18l-7 8v6l-4-2v-4Z"/>',
    tag: '<path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8Z"/><circle cx="7.8" cy="7.8" r="1.4"/>',
    chart: '<path d="M3 20h18"/><rect x="5" y="11" width="3.5" height="6" rx="1"/><rect x="10.2" y="6" width="3.5" height="11" rx="1"/><rect x="15.4" y="9" width="3.5" height="8" rx="1"/>',
  };

  window.xmIcon = function (name, cls) {
    const body = P[name] || P.info;
    return '<svg class="ic ' + (cls || '') + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + '</svg>';
  };
  window.xmIcon.register = function (name, svgInner) {
    if (!name || typeof svgInner !== 'string') return false;
    P[name] = svgInner;
    return true;
  };
  window.xmIcon.has = function (name) {
    return Object.prototype.hasOwnProperty.call(P, name);
  };
  window.XM = window.XM || {};
  window.XM.registerIcon = window.xmIcon.register;
})();
