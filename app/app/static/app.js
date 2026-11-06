(function () {
  'use strict';
  const pages = new Map(Array.from(document.querySelectorAll('.tab-page')).map(page => ['/' + page.dataset.tab, page]));
  const scrolled = new Map();

  function show(path) {
    const current = pages.get(path);
    if (!current) return;
    scrolled.set(document.body.dataset.page, window.scrollY);
    pages.forEach(page => { page.hidden = page !== current; });
    document.querySelectorAll('.workflow-nav a').forEach(link => {
      if (link.pathname === path) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
    const tab = current.dataset.tab;
    document.title = current.dataset.title + ' · Query attribute extractor';
    document.body.dataset.page = tab;
    document.getElementById('feedback-area').hidden = tab === 'demo';
    const feedback = document.getElementById('feedback');
    feedback.textContent = ''; feedback.className = 'feedback'; feedback.hidden = true;
    window.scrollTo(0, scrolled.get(tab) || 0);
    document.dispatchEvent(new CustomEvent('tabshown', {detail: {tab}}));
  }

  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || link.origin !== location.origin || !pages.has(link.pathname)) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button) return;
    event.preventDefault();
    if (link.href !== location.href) history.pushState(null, '', link.href);
    show(link.pathname);
  });
  window.addEventListener('popstate', () => show(location.pathname));
  window.showTab = path => { if (location.pathname !== path) history.pushState(null, '', path); show(path); };

  const bar = document.createElement('div');
  bar.className = 'loading-bar'; bar.hidden = true; bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', 'Loading');
  document.body.prepend(bar);
  let active = 0, barTimer = null, trigger = null, triggeredAt = 0;
  const busy = new Map();
  document.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (button) { trigger = button; triggeredAt = performance.now(); }
  }, true);
  document.addEventListener('submit', event => {
    trigger = event.submitter || event.target.querySelector('[type=submit]'); triggeredAt = performance.now();
  }, true);
  function markBusy(button, change) {
    const count = (busy.get(button) || {count: 0}).count + change;
    const entry = busy.get(button) || {};
    if (count > 0 && !entry.timer) entry.timer = setTimeout(() => { button.classList.add('busy'); button.setAttribute('aria-busy', 'true'); }, 150);
    if (count > 0) { busy.set(button, {...entry, count}); return; }
    clearTimeout(entry.timer); busy.delete(button);
    button.classList.remove('busy'); button.removeAttribute('aria-busy');
  }
  const nativeFetch = window.fetch.bind(window);
  window.fetch = function (...args) {
    const button = trigger && performance.now() - triggeredAt < 1000 ? trigger : null;
    if (button) markBusy(button, 1);
    if (active++ === 0) barTimer = setTimeout(() => { bar.hidden = false; document.body.setAttribute('aria-busy', 'true'); }, 250);
    return nativeFetch(...args).finally(() => {
      if (--active === 0) { clearTimeout(barTimer); bar.hidden = true; document.body.removeAttribute('aria-busy'); }
      if (button) markBusy(button, -1);
    });
  };

  document.querySelectorAll('[data-remember]').forEach(input => {
    const key = 'capstone-field-' + input.id;
    try { input.value = localStorage.getItem(key) || input.value; } catch (_) { /* Optional convenience only. */ }
    input.addEventListener('input', () => {
      try { localStorage.setItem(key, input.value); } catch (_) { /* Optional convenience only. */ }
    });
  });
}());
