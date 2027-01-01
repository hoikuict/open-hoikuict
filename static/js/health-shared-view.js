(() => {
  'use strict';
  const form = document.getElementById('health-check-form');
  const modal = document.getElementById('shared-health');
  const link = document.querySelector('a[data-open-shared-health]');
  if (!form || !link || !modal?.showModal) return;

  const status = modal.querySelector('[role=status]');
  const retry = modal.querySelector('[data-retry]');
  const records = modal.querySelector('[data-records]');
  const staff = root => root.querySelector('#staff-sidebar')?.dataset.staffUser;
  let pending, field, opener, leaving = false;

  // Keep the actual form and its revision in place. No draft content in history or storage.
  function remember({target: el}) {
    if (modal.open || !el.matches('input,select,textarea')) return;
    const rect = el.getBoundingClientRect();
    const top = rect.top >= 64 && rect.bottom <= innerHeight
      ? rect.top : field?.el === el ? field.top : null;
    field = {el, top, start: el.selectionStart, end: el.selectionEnd,
      direction: el.selectionDirection, scroll: el.scrollTop, left: el.scrollLeft};
  }
  for (const type of ['focusin','input','focusout','select','scroll']) {
    form.addEventListener(type, remember, true);
  }
  function restore() {
    const saved = field;
    const el = saved?.el || opener;
    if (!el?.isConnected || modal.open) return;
    el.focus({preventScroll: true});
    if (!saved) return;
    if (saved.start != null) el.setSelectionRange(saved.start, saved.end, saved.direction);
    el.scrollTop = saved.scroll;
    el.scrollLeft = saved.left;
    const rect = el.getBoundingClientRect();
    if (saved.top != null && saved.top + rect.height <= innerHeight) {
      window.scrollBy(0, rect.top - saved.top);
    } else {
      el.scrollIntoView({block: 'center', inline: 'nearest'});
    }
  }

  function clear() {
    pending?.abort();
    pending = null;
    records.replaceChildren();
    status.textContent = '';
    retry.hidden = true;
  }
  async function load() {
    clear();
    modal.scrollTop = 0;
    status.textContent = '共有記録を読み込んでいます。';
    const request = new AbortController();
    pending = request;
    const timer = setTimeout(() => request.abort(), 15000);
    try {
      const response = await fetch(link.href, {
        mode: 'same-origin', credentials: 'same-origin', cache: 'no-store',
        redirect: 'error', referrerPolicy: 'no-referrer', signal: request.signal
      });
      if (!response.ok) throw new Error();
      const template = document.createElement('template');
      template.innerHTML = await response.text();
      if (pending !== request) return;
      const view = template.content.querySelector('[data-shared-health-child]');
      if (view?.dataset.sharedHealthChild !== modal.dataset.child ||
          staff(template.content) !== staff(document)) throw new Error();
      view.querySelector('[data-standalone-links]')?.remove();
      status.textContent = '';
      records.replaceChildren(view);
    } catch {
      if (pending !== request) return;
      status.textContent = '共有記録を表示できませんでした。園の入力内容は残っています。';
      retry.hidden = false;
    } finally {
      clearTimeout(timer);
      if (pending === request) pending = null;
    }
  }

  function open() {
    leaving = false;
    if (!modal.open) modal.showModal();
    load();
  }
  function dismiss(event) {
    event.preventDefault();
    if (!leaving) {
      leaving = true;
      history.back();
    }
  }
  modal.querySelector('[data-dismiss]').addEventListener('click', dismiss);
  modal.addEventListener('cancel', dismiss);
  retry.addEventListener('click', load);
  for (const action of document.querySelectorAll('[data-open-shared-health]')) {
    action.hidden = false;
    action.addEventListener('click', event => {
      if (event.defaultPrevented || (action === link &&
          (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey))) return;
      event.preventDefault();
      opener = action;
      history.pushState({...history.state, sharedHealth: true}, '');
      open();
    });
  }
  window.addEventListener('popstate', event => {
    if (event.state?.sharedHealth) open();
    else if (modal.open) {
      clear();
      modal.close();
      // Wait for browser history scroll restoration before positioning the field.
      requestAnimationFrame(restore);
    }
  });
  window.addEventListener('pagehide', clear);
  window.addEventListener('pageshow', () => {
    if (history.state?.sharedHealth) open();
  });
})();
