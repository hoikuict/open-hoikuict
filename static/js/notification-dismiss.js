// Only enhance the confirmation forms. Opening a document still navigates normally.
(() => {
  if (!window.fetch || !window.FormData || !window.AbortController) return;

  const status = document.createElement('div');
  status.setAttribute('role', 'status');
  status.className = 'pointer-events-none fixed bottom-4 left-1/2 z-50 -translate-x-1/2 rounded-xl bg-slate-900 px-4 py-2 text-sm text-white shadow-lg empty:hidden';
  document.body.append(status);
  let hideStatus;

  function updateReturnedTile(total) {
    const tile = document.querySelector('[data-returned-tile]');
    if (!tile) return;
    if (total) {
      tile.querySelector('strong').textContent = total + '件';
      return;
    }
    const grid = tile.parentElement;
    tile.remove();
    grid.lastElementChild.classList.toggle('col-span-2', grid.childElementCount % 2 === 1);
  }

  function removeCard(card, list, restoreFocus) {
    // Use the current position, including any scrolling while the save was pending.
    const y = window.scrollY;
    const neighbor = card.nextElementSibling || card.previousElementSibling;
    card.remove();
    const total = list.querySelectorAll('[data-notification-card]').length;
    const type = list.dataset.notificationList;
    const count = list.querySelector('[data-notification-count]');
    if (count) {
      const n = type === 'unread' ? list.querySelectorAll('[data-notification-unread]').length : total;
      if (!n) count.remove();
      else count.textContent = (type === 'unread' ? '未読 ' : '') + n + (type === 'profiles' ? ' 件' : '件');
    }
    if (type === 'returned') updateReturnedTile(total);

    let focus = neighbor?.querySelector('[data-notification-dismiss] button:not(:disabled)')
      || neighbor?.querySelector('button:not(:disabled), a[href]');
    if (!total) {
      const empty = list.querySelector('[data-notification-empty]');
      const error = list.querySelector('[data-notification-load-error]');
      if (empty || error) {
        list.querySelectorAll('[data-notification-nonempty]').forEach(node => node.remove());
        if (empty) empty.hidden = false;
        if (error) list.querySelector('h2').textContent = '差し戻し';
        focus = list;
      } else {
        focus = list.nextElementSibling;
        while (focus && !focus.getClientRects().length) focus = focus.nextElementSibling;
        list.remove();
      }
    }
    if (restoreFocus && focus) {
      if (!focus.matches('button,a')) focus.tabIndex = -1;
      focus.focus({preventScroll: true});
    }
    window.scrollTo(0, y);
    clearTimeout(hideStatus);
    status.textContent = total ? '確認済みにしました。残り' + total + '件です。' : 'この欄の通知をすべて確認しました。';
    hideStatus = setTimeout(() => { status.textContent = ''; }, 2600);
  }

  async function dismiss(event) {
    const form = event.currentTarget;
    const card = form.closest('[data-notification-card]');
    const list = form.closest('[data-notification-list]');
    const button = form.querySelector('button[type="submit"]');
    if (!card || !list || !button) return;
    event.preventDefault();
    if (button.disabled) return;
    const focused = document.activeElement === button;
    button.disabled = true;
    form.setAttribute('aria-busy', 'true');
    card.querySelector('[data-notification-error]')?.remove();
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: new FormData(form), mode: 'same-origin', redirect: 'error',
        signal: controller.signal,
        headers: {
          'Prefer': 'return=minimal',
          'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.content || ''
        }
      });
      if (response.status !== 204) throw new Error('Unexpected confirmation response');
    } catch {
      const message = document.createElement('p');
      message.dataset.notificationError = '';
      message.setAttribute('role', 'alert');
      message.className = 'mt-2 text-sm font-bold text-rose-700';
      message.textContent = '保存結果を確認できませんでした。通信とログイン状態を確認して、もう一度お試しください。';
      card.append(message);
      button.disabled = false;
      form.removeAttribute('aria-busy');
      if (focused && document.activeElement === document.body) button.focus({preventScroll: true});
      return;
    } finally {
      clearTimeout(timeout);
    }
    removeCard(card, list, focused && document.activeElement === document.body);
  }

  document.querySelectorAll('form[data-notification-dismiss]').forEach(form => {
    form.addEventListener('submit', dismiss);
  });
})();
