(() => {
  'use strict';
  let page = document.querySelector('.parent-health[data-list]');
  if (!page || page.dataset.step === 'choose') return;
  const list = page.dataset.list;
  const owner = page.dataset.owner;
  const at = selector => page.querySelector(selector);
  const form = () => at('#record-form');
  const belongs = url => url.origin === location.origin &&
    (url.pathname === list || url.pathname.startsWith(list + '/'));
  const record = href => new URL(href, location.href).pathname.slice(list.length + 1).split('/')[0];
  const viewport = el => ({top: el.getBoundingClientRect().top, w: innerWidth, h: innerHeight});
  const rows = () => [...page.querySelectorAll('.record')];

  // Only the current document knows the positions. Never save form data,
  // private text, confirmation tokens or page snapshots in browser history.
  const positions = new Map();
  let field, busy = false, dirty = false, shown = location.href;
  history.scrollRestoration = 'manual';

  function rememberRow(link) {
    const links = rows(), index = links.indexOf(link);
    const neighbour = links[index + 1] || links[index - 1];
    positions.set(page.dataset.filter, {
      id: record(link.href), next: neighbour && record(neighbour.href), ...viewport(link)
    });
  }

  function rememberField(event) {
    const input = event.target;
    if (!input.matches('#record-form input:not([type=hidden]), #record-form textarea, #record-form select')) return;
    // A late select event after blur must not replace the position from before
    // the user scrolled to the confirmation button.
    // A dose suggestion edits its input while the button has focus.
    if (event.type !== 'input' && input !== document.activeElement) return;
    field = {
      name: input.name, ...viewport(input), start: input.selectionStart, end: input.selectionEnd,
      direction: input.selectionDirection, scroll: input.scrollTop, left: input.scrollLeft
    };
  }

  function restore(el, point, editing = false) {
    const height = el.getBoundingClientRect().height;
    const visible = point.w === innerWidth && point.h === innerHeight &&
      point.top >= 0 && point.top + height <= innerHeight + 1;
    const top = visible ? point.top : Math.max(8, (innerHeight - height) / 2);
    const align = () => {
      if (!el.isConnected) return;
      const delta = el.getBoundingClientRect().top - top;
      // At the end of a shortened list the document may need a little extra
      // space to put the replacement row at the original height.
      const missing = Math.ceil(scrollY + delta + innerHeight - document.documentElement.scrollHeight);
      if (missing > 0 && !editing) {
        page.style.paddingBottom = (parseFloat(getComputedStyle(page).paddingBottom) + missing) + 'px';
      }
      window.scrollBy(0, delta);
      if (editing) {
        el.scrollTop = point.scroll;
        el.scrollLeft = point.left;
      }
    };
    el.focus({preventScroll: true});
    if (editing && point.start != null) el.setSelectionRange(point.start, point.end, point.direction);
    align();
    requestAnimationFrame(align);
  }

  function restoreList() {
    const point = positions.get(page.dataset.filter);
    if (!point) return;
    const links = rows();
    const find = id => links.find(link => record(link.href) === id);
    const target = find(point.id) || find(point.next);
    if (!target) return;
    target.dataset.resumed = '';
    const notice = at('.notice[role="status"]');
    if (notice) {
      if (point.top < 90) target.after(notice);
      else target.before(notice);
    }
    restore(target, point);
    rememberRow(target);
  }

  function clearError(input) {
    if (!input.hasAttribute('aria-invalid')) return;
    document.getElementById(input.getAttribute('aria-describedby')).hidden = true;
    input.removeAttribute('aria-invalid');
    input.removeAttribute('aria-describedby');
  }

  function mount(rewrite = false) {
    const editor = form();
    const first = at('[role="alert"], [aria-invalid="true"]');
    dirty = !!(editor && (first || rewrite || editor.elements.confirmation));
    if (editor) {
      at('#discard button').addEventListener('click', () => at('#discard').close());
      editor.addEventListener('input', event => { dirty = true; clearError(event.target); });
    }
    if (editor?.querySelector('select[name="kind"]')) {
      const fields = editor.elements;
      const other = at('#wrap-other'), unshare = at('#unshare');
      const update = () => {
        other.hidden = fields.kind.value !== 'other';
        fields.other.disabled = other.hidden;
        fields.other.required = !other.hidden;
        if (other.hidden) clearError(fields.other);
        if (unshare) unshare.hidden = fields.share.checked;
      };
      editor.addEventListener('change', update);
      update();
      const suggestions = at('.suggest');
      if (suggestions) {
        suggestions.hidden = false;
        suggestions.querySelectorAll('[data-dose]').forEach(button => {
          button.addEventListener('click', () => {
            fields.dose.value = button.dataset.dose;
            fields.dose.dispatchEvent(new Event('input', {bubbles: true}));
          });
        });
      }
      for (const name of ['focusin', 'input', 'keyup', 'pointerup', 'select', 'scroll']) {
        editor.addEventListener(name, rememberField, true);
      }
    }
    if (first) {
      first.focus({preventScroll: true});
      first.scrollIntoView({block: 'center'});
    } else if (rewrite && field && editor) {
      const input = editor.elements.namedItem(field.name);
      if (input && !input.disabled) restore(input, field, true);
    } else if (page.dataset.step === 'list') {
      restoreList();
    }
  }

  function showFailure(saving) {
    at('[data-load-error]')?.remove();
    const alert = document.createElement('p');
    alert.className = 'notice error';
    alert.dataset.loadError = '';
    alert.setAttribute('role', 'alert');
    alert.textContent = saving
      ? '処理結果を確認できませんでした。再送する前に一覧で記録を確認してください。'
      : '画面を更新できませんでした。通信状態を確認してもう一度お試しください。';
    const link = document.createElement('a');
    link.className = 'link';
    link.href = list + '?filter=' + page.dataset.filter;
    link.textContent = '一覧へ';
    alert.append(' ', link);
    page.prepend(alert);
    alert.scrollIntoView({block: 'center'});
  }

  // Fetch the normal authenticated views. Only a list selection adds an entry;
  // detail, review and cancellation share one entry, replaced after a write.
  // Back/Forward therefore never replays a POST or opens a cancelled record.
  async function navigate(url, {push = false, action, body, restoring = false} = {}) {
    if (busy) return;
    busy = true;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    page.inert = true;
    page.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(url, {
        method: body ? 'POST' : 'GET', body, mode: 'same-origin', credentials: 'same-origin',
        cache: 'no-store', signal: controller.signal
      });
      const destination = new URL(response.url);
      if (!belongs(destination) || [401, 403, 404].includes(response.status)) {
        // Let the server handle sign-in, revoked access and invalid direct URLs.
        dirty = false;
        location.replace(belongs(destination) ? destination : list);
        return;
      }
      const fragment = document.createElement('template');
      fragment.innerHTML = await response.text();
      const next = fragment.content.querySelector('main .parent-health[data-list]');
      if (!next) throw new Error('Missing record view');
      if (next.dataset.owner !== owner || next.dataset.list !== list) {
        dirty = false;
        location.replace(list);
        return;
      }
      if (next.dataset.step === 'detail') {
        const id = record(destination.href);
        if (positions.get(next.dataset.filter)?.id !== id) positions.set(next.dataset.filter, {id});
      }
      if (action !== 'review' && action !== 'edit') field = null;
      const state = next.dataset.step === 'list' ? null : push ? {fromList: true} : history.state;
      history[push ? 'pushState' : 'replaceState'](state, '', destination);
      shown = destination.href;
      page.replaceWith(next);
      page = next;
      window.scrollTo(0, 0);
      mount(action === 'edit');
    } catch {
      if (restoring) history.replaceState(null, '', shown);
      showFailure(action === 'save' || action === 'cancel');
    } finally {
      clearTimeout(timer);
      busy = false;
      page.inert = false;
      page.removeAttribute('aria-busy');
    }
  }

  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey || link.target === '_blank') return;
    if (form()) {
      const dialog = at('#discard'), discard = dialog.querySelector('a');
      if (link !== discard) {
        event.preventDefault();
        discard.href = link.href;
        dialog.showModal();
        return;
      }
      dialog.close();
      dirty = false;
    }
    const url = new URL(link.href);
    if (!belongs(url) || !page.contains(link)) return;
    event.preventDefault();
    // Reuse the originating list entry for an explicit return. Direct links
    // have no such entry, and must never navigate out of the portal.
    if (url.pathname === list && page.dataset.step !== 'list' && history.state?.fromList) {
      history.back();
      return;
    }
    if (link.matches('.record')) rememberRow(link);
    navigate(url, {push: page.dataset.step === 'list' && !link.hasAttribute('aria-current')});
  });

  document.addEventListener('submit', event => {
    const target = event.target;
    if (!page.contains(target)) return;
    const url = new URL(target.getAttribute('action'), location.href);
    if (!belongs(url)) return;
    event.preventDefault();
    if (busy) return;
    const values = new FormData(target);
    const action = event.submitter?.value || 'review';
    values.set('action', action);
    navigate(url, {action, body: new URLSearchParams(values)});
  });

  window.addEventListener('beforeunload', event => {
    if (dirty) { event.preventDefault(); event.returnValue = true; }
  });
  window.addEventListener('popstate', () => {
    if (busy || (dirty && !window.confirm('入力をやめますか？ 保存していない内容は消えます。'))) {
      history.pushState(null, '', shown);
      return;
    }
    const url = new URL(location.href);
    if (belongs(url)) navigate(url, {restoring: true});
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
  });
  // Direct links have a record but no previous viewport coordinates.
  const initial = record(location.href);
  if (/^\d+$/.test(initial)) positions.set(page.dataset.filter, {id: initial});
  mount();
})();
