/* X-Mail · 首屏主题初始化（同步执行，避免深浅色闪烁） */
(function () {
  try {
    // 与 core.js 的 THEME_LIST 及 styles.css 的 data-theme-variant 块保持同步（见 tests/test_core.py）。
    var categories = { light: 'light', sepia: 'light', mist: 'light', dark: 'dark', midnight: 'dark' };
    var colors = { light: '#ece8dd', sepia: '#e7d7b9', mist: '#e4ebec', dark: '#0c1210', midnight: '#000000' };
    var owns = Object.prototype.hasOwnProperty;
    var pref = localStorage.getItem('xmail.theme') || 'auto';
    if (pref !== 'auto' && !owns.call(categories, pref)) pref = 'auto';
    var id = pref === 'auto'
      ? ((window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light')
      : pref;
    var eff = owns.call(categories, id) ? categories[id] : 'light';
    var root = document.documentElement;
    root.setAttribute('data-theme', eff);
    root.setAttribute('data-theme-variant', id);
    root.style.colorScheme = eff;
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', owns.call(colors, id) ? colors[id] : colors.light);
  } catch (e) { /* ignore */ }
})();
