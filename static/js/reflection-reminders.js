(() => {
  'use strict';
  let busy = false;
  async function refresh(force = false) {
    const region = document.getElementById('reflection-reminder-region');
    if (!region || busy || document.hidden) return;
    // Do not replace a link/summary while the keyboard user is operating it.
    const focused = region.contains(document.activeElement) ? document.activeElement : null;
    if (!force && focused && !focused.matches('[data-reminder-retry]')) return;
    busy = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(region.dataset.reflectionRemindersUrl, {
        credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: controller.signal
      });
      if (!response.ok) throw new Error('unavailable');
      const content = new DOMParser().parseFromString(await response.text(), 'text/html');
      const next = content.getElementById('reflection-reminder-region');
      if (!next) throw new Error('unavailable');
      if (region.querySelector('details[open]')) next.querySelector('details')?.setAttribute('open', '');
      if (next.innerHTML !== region.innerHTML) {
        region.replaceWith(next);
        if (focused) {
          const replacement = focused.matches('a')
            ? [...next.querySelectorAll('a')].find(link => link.getAttribute('href') === focused.getAttribute('href'))
            : focused.matches('summary') ? next.querySelector('summary') : next.querySelector('[data-reminder-retry]');
          if (replacement) replacement.focus({preventScroll:true});
          else { next.tabIndex = -1; next.focus({preventScroll:true}); }
        }
      }
    } catch (_) {
      if (!region.querySelector('[data-reminder-fetch-error]')) {
        const notice = document.createElement('p');
        notice.className = 'rem-fetch-error';
        notice.dataset.reminderFetchError = '';
        notice.setAttribute('role', 'alert');
        notice.textContent = '日案の反省の未提出情報を更新できませんでした。';
        const retry = document.createElement('button');
        retry.type = 'button'; retry.dataset.reminderRetry = '';
        retry.textContent = '再読み込み'; retry.className = 'rem-more';
        notice.append(retry); region.prepend(notice);
      }
    } finally { clearTimeout(timeout); busy = false; }
  }
  document.addEventListener('click', event => {
    if (event.target.closest('[data-reminder-retry]')) refresh();
  });
  window.addEventListener('pageshow', () => refresh(true));
  window.addEventListener('focus', () => refresh(true));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(true); });
  setInterval(refresh, 60000);
})();
