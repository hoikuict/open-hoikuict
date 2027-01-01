(() => {
  'use strict';
  const table = document.getElementById('billing-entry');
  if (!table) return;
  const form = document.getElementById('child-charge-table');
  const pane = table.querySelector('[data-charge-scroll]');
  const key = 'billing-position:' + table.dataset.cycle;
  const cell = '.charge-cell input[type=number]';
  const firstError = pane.querySelector(cell + '[aria-invalid=true]');
  let lastEdit;

  // A one-use control key and coordinates, never a child name or amount.
  function savePlace(target, kind) {
    const rect = target.getBoundingClientRect();
    return {kind, at: Date.now(), control: target.name || target.id,
      top: rect.top, left: pane.scrollLeft};
  }
  function remember(record) {
    try { sessionStorage.setItem(key, JSON.stringify(record)); } catch { /* storage disabled */ }
  }
  function takePlace() {
    try {
      const record = JSON.parse(sessionStorage.getItem(key));
      sessionStorage.removeItem(key);
      if (record && Date.now() - record.at < 3600000) return record;
    } catch { /* storage disabled */ }
  }
  for (const event of ['input', 'focusin']) {
    pane.addEventListener(event, e => {
      if (e.target.matches(cell)) lastEdit = savePlace(e.target, 'save');
    });
  }
  document.addEventListener('submit', e => {
    if (!e.defaultPrevented && e.target === form && lastEdit) remember(lastEdit);
  });
  document.addEventListener('click', e => {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const link = e.target.closest('a');
    if (link && pane.contains(link)) remember(savePlace(link.closest('tr'), 'detail'));
  });
  pane.addEventListener('click', e => {
    const restore = e.target.closest('[data-use-latest]');
    if (!restore) return;
    const group = restore.closest('.charge-cell');
    const field = group.querySelector('input[type=number]');
    field.value = Number(restore.dataset.useLatest) ? restore.dataset.useLatest : '';
    field.dispatchEvent(new Event('input', {bubbles: true}));
    field.focus({preventScroll: true});
    group.querySelector('.charge-error').hidden = true;
    group.querySelector('[type=checkbox]').checked = false;
    field.removeAttribute('aria-invalid');
  });
  const record = takePlace();
  const row = location.hash.match(/^#billing-child-\d+$/) && document.getElementById(location.hash.slice(1));
  const saved = record?.kind === 'save' && form?.elements.namedItem(record.control);
  const restored = saved && saved.matches?.(cell) && !saved.disabled && !saved.readOnly ? saved : null;
  const target = firstError || (row && record?.kind === 'detail' && record.control === row.id ? row : restored);
  if (!target) return;
  // Wait until the browser has finished its own fragment navigation.
  window.addEventListener('load', () => requestAnimationFrame(() => {
    const top = target === firstError && target !== restored ? innerHeight * .32 : record?.top;
    const room = Math.max(16, innerHeight - target.offsetHeight - 32);
    const y = Math.min(room, Math.max(36, top ?? innerHeight * .32));
    window.scrollBy(0, target.getBoundingClientRect().top - y);
    pane.scrollLeft = record?.left || 0;
    if (target === row) return;
    const active = target.closest('td');
    const box = active.getBoundingClientRect();
    const min = active.parentElement.cells[0].getBoundingClientRect().right;
    const max = pane.getBoundingClientRect().right;
    if (box.left < min) pane.scrollLeft += box.left - min;
    else if (box.right > max) pane.scrollLeft += box.right - max;
    target.focus({preventScroll: true});
    if (!firstError && new URLSearchParams(location.search).has('message')) {
      const hint = active.querySelector('.charge-hint');
      const label = hint.textContent;
      hint.textContent = '保存しました';
      setTimeout(() => { hint.textContent = label; }, 2200);
    }
  }));
})();
