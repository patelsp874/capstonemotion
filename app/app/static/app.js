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

  document.querySelectorAll('[data-remember]').forEach(input => {
    const key = 'capstone-field-' + input.id;
    try { input.value = localStorage.getItem(key) || input.value; } catch (_) { /* Optional convenience only. */ }
    input.addEventListener('input', () => {
      try { localStorage.setItem(key, input.value); } catch (_) { /* Optional convenience only. */ }
    });
  });
}());
