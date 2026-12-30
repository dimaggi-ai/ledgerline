/* Sets the theme before first paint: the saved choice, else the system setting. */
(function () {
  try {
    var stored = localStorage.getItem('ledgerline-theme');
    var theme = (stored === 'light' || stored === 'dark') ? stored : (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
    document.documentElement.setAttribute('data-theme', theme);
  } catch (e) { document.documentElement.setAttribute('data-theme', 'light'); }
})();
