(function () {
  'use strict';
  const pages = new Map(Array.from(document.querySelectorAll('.tab-page')).map(page => ['/' + page.dataset.tab, page]));
  const scrolled = new Map();

  function show(path) {
    const current = pages.get(path);
    if (!current) return;
    document.querySelectorAll('dialog[open]').forEach(dialog => { if (!dialog.dataset.busy) dialog.close(); });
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
  const nav = document.querySelector('.workflow-nav');
  const navHeight = () => document.documentElement.style.setProperty('--nav-height', (nav ? nav.offsetHeight : 0) + 'px');
  navHeight(); window.addEventListener('resize', navHeight);

  window.confirmAction = (message, confirmLabel) => new Promise(resolve => {
    const holder = document.createElement('div'); holder.className = 'management';
    const dialog = document.createElement('dialog'); dialog.className = 'step-dialog confirm-dialog';
    const text = document.createElement('p'); text.textContent = message;
    const actions = document.createElement('div'); actions.className = 'dialog-actions';
    const cancel = document.createElement('button'); cancel.type = 'button'; cancel.textContent = 'Cancel';
    const ok = document.createElement('button'); ok.type = 'button'; ok.className = 'primary'; ok.textContent = confirmLabel || 'Continue';
    let answer = false;
    cancel.addEventListener('click', () => dialog.close());
    ok.addEventListener('click', () => { answer = true; dialog.close(); });
    dialog.addEventListener('close', () => { holder.remove(); resolve(answer); });
    actions.append(cancel, ok); dialog.append(text, actions); holder.append(dialog);
    (document.querySelector('main') || document.body).append(holder);
    dialog.showModal(); cancel.focus();
  });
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

  document.querySelectorAll('input[type=file][data-clearable]').forEach(input => {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'link-button clear-file'; button.textContent = 'Remove file'; button.hidden = true;
    button.setAttribute('aria-label', 'Remove the chosen file' + (input.labels && input.labels[0] ? ': ' + input.labels[0].textContent.trim() : ''));
    input.after(button);
    const sync = () => { button.hidden = !input.files.length; };
    input.addEventListener('change', sync);
    button.addEventListener('click', () => { input.value = ''; input.dispatchEvent(new Event('change', {bubbles: true})); input.focus(); });
    if (input.form) input.form.addEventListener('reset', () => setTimeout(sync));
  });

  document.querySelectorAll('[data-remember]').forEach(input => {
    const key = 'capstone-field-' + input.id;
    try { input.value = localStorage.getItem(key) || input.value; } catch (_) { /* Optional convenience only. */ }
    input.addEventListener('input', () => {
      try { localStorage.setItem(key, input.value); } catch (_) { /* Optional convenience only. */ }
    });
  });
}());
