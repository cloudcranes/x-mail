/* X-Mail · 首屏主题初始化（同步执行，避免深浅色闪烁） */
(function () {
  try {
    var pref = localStorage.getItem('xmail.theme') || 'auto';
    var dark = pref === 'dark' || (pref !== 'light' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
    var root = document.documentElement;
    root.setAttribute('data-theme', dark ? 'dark' : 'light');
    root.style.colorScheme = dark ? 'dark' : 'light';
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', dark ? '#121815' : '#ece8dd');
  } catch (e) { /* ignore */ }
})();
