(() => {
  'use strict';
  const section = () => document.getElementById('attendance');
  const control = (node, scope) => node.querySelector('[data-attendance-scope="' + scope + '"]');
  if (!section()?.querySelector('[data-attendance-scope]')) return;

  // Keep the rest of the portal (including pending notifications) mounted.
  // The server still decides the allowed scope, classroom membership and total.
  let pending;
  const user = root => root.querySelector('#staff-sidebar')?.dataset.staffUser;
  const marker = 'staffHomeAttendance';
  const saved = (scope, top) => ({...history.state, [marker]: {scope, top}});
  if (!history.state?.[marker]) history.replaceState(saved(section().dataset.scope, null), '');

  async function load(scope, restoring, top) {
    const before = section();
    const link = control(before, scope);
    if (!link) return;
    pending?.abort();
    const request = new AbortController();
    pending = request;
    const timeout = setTimeout(() => request.abort(), 15000);
    const alert = before.querySelector('[data-scope-alert]');
    alert.hidden = true;
    before.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(link.href, {
        cache: 'no-store', credentials: 'same-origin', redirect: 'error', signal: request.signal
      });
      if (!response.ok) throw new Error();
      const template = document.createElement('template');
      template.innerHTML = await response.text();
      if (pending !== request) return;
      const next = template.content.querySelector('#attendance');
      const count = template.content.querySelector('[data-present-count]');
      if (!next || !count) throw new Error();
      // A new day or a different staff session also invalidates the other cards.
      if (user(template.content) !== user(document) ||
          next.dataset.attendanceDate !== before.dataset.attendanceDate ||
          !next.querySelector('[data-attendance-scope]')) {
        location.replace(link.href);
        return;
      }
      if (next.querySelector('[data-attendance-error]')) throw new Error();
      const selected = next.dataset.scope;
      const focus = control(next, selected);
      if (!focus) throw new Error();
      if (!restoring) {
        // Sample at response time so slow requests never undo subsequent scrolling.
        top = link.getBoundingClientRect().top;
        history.replaceState(saved(before.dataset.scope, top), '');
        if (selected !== before.dataset.scope) history.pushState(saved(selected, top), '', focus.href);
      }
      before.replaceWith(next);
      document.querySelector('[data-present-count]').textContent = count.textContent;
      if (top !== null && top >= 0 && top < innerHeight) {
        focus.focus({preventScroll:true});
        window.scrollBy(0, focus.getBoundingClientRect().top - top);
      }
    } catch {
      if (pending !== request) return;
      alert.hidden = false;
      alert.querySelector('button').onclick = () => load(scope, restoring, top);
    } finally {
      clearTimeout(timeout);
      before.removeAttribute('aria-busy');
      if (pending === request) pending = null;
    }
  }
  document.addEventListener('click', event => {
    const target = event.target.closest('#attendance [data-attendance-scope]');
    if (!target || event.defaultPrevented || event.ctrlKey || event.shiftKey || event.metaKey || event.altKey) return;
    event.preventDefault();
    load(target.dataset.attendanceScope, false, null);
  });
  window.addEventListener('popstate', event => {
    const state = event.state?.[marker];
    if (state) load(state.scope, true, state.top);
  });
  window.addEventListener('pagehide', () => { pending?.abort(); pending = null; });
})();
