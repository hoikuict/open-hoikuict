(() => {
  'use strict';

  // The fragment identifies the row even if session storage is unavailable.
  // Keep only the last link and its viewport position for each list in this tab.
  const key = link => 'health-return-' + link.dataset.healthReturn;
  document.addEventListener('click', event => {
    const link = event.target.closest('a[data-health-return]');
    if (!link || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey) return;
    try {
      sessionStorage.setItem(key(link), JSON.stringify({
        id: link.id, top: link.getBoundingClientRect().top, width: innerWidth, height: innerHeight
      }));
    } catch { /* Use the row anchor. */ }
  });

  const target = document.getElementById(location.hash.slice(1));
  if (target?.matches('a[data-health-return]')) {
    window.addEventListener('pageshow', () => {
      let position;
      try {
        position = JSON.parse(sessionStorage.getItem(key(target)));
        sessionStorage.removeItem(key(target));
      } catch { return; }
      if (position?.id !== target.id || position.width !== innerWidth || position.height !== innerHeight) return;
      requestAnimationFrame(() => {
        const rect = target.getBoundingClientRect();
        window.scrollBy(0, rect.top - Math.max(96, position.top));
      });
    }, {once: true});
  }

  const date = document.getElementById('checked-at');
  if (!date) return;
  const error = document.getElementById('checked-at-error');
  const focusDate = () => {
    date.focus({preventScroll: true});
    date.scrollIntoView({block: 'center'});
  };
  date.addEventListener('invalid', event => {
    event.preventDefault();
    error.textContent = '測定日を入力してください。';
    error.hidden = false;
    date.setAttribute('aria-invalid', 'true');
    date.setAttribute('aria-describedby', error.id);
    focusDate();
  });
  date.addEventListener('input', () => {
    if (date.validity.valid) {
      error.hidden = true;
      date.removeAttribute('aria-invalid');
      date.removeAttribute('aria-describedby');
    }
  });
  if (!error.hidden) window.addEventListener('load', focusDate);

  const form = document.getElementById('health-check-form');
  if (!form) return;
  const cancel = form.querySelector('[data-cancel-correction]');
  const hadError = !error.hidden;
  const modified = () => hadError || [...form.elements].some(input => {
    if (!input.name || input.type === 'hidden') return false;
    if (input.type === 'checkbox') return input.checked !== input.defaultChecked;
    if (input.tagName === 'SELECT') {
      return input.selectedIndex !== Math.max(0, [...input.options].findIndex(o => o.defaultSelected));
    }
    return input.value !== input.defaultValue;
  });
  cancel?.addEventListener('click', event => {
    if (modified() && !confirm('入力中の変更を破棄し、元の測定行に戻りますか？')) event.preventDefault();
  });
  document.querySelector('.health-check-page a[href^="/health"]')?.addEventListener('click', event => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (modified() && !confirm('入力中の変更を破棄し、健康一覧に戻りますか？')) event.preventDefault();
  });

  // Retain the actual inputs, including the original concurrency token. Only
  // the read-only graph and its server-computed summaries can be replaced.
  let lastField = null;
  form.addEventListener('focusin', e => {
    if (e.target.matches('input, select, textarea')) lastField = e.target;
  });
  let pending;
  form.addEventListener('submit', () => pending?.abort());
  window.addEventListener('pagehide', () => pending?.abort());
  const section = () => document.getElementById('growth-section');
  const chartData = () => document.getElementById('measurement-chart-data');

  async function changePeriod(link) {
    pending?.abort();
    pending = null;
    const current = section(), period = link.dataset.period;
    const message = current.querySelector('[data-range-error]');
    message.hidden = true;
    if (current.dataset.range === period) return;
    const request = new AbortController();
    pending = request;
    const timeout = setTimeout(() => request.abort(), 15000);
    current.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(link.href, {
        signal: request.signal, credentials: 'same-origin', cache: 'no-store', redirect: 'error'
      });
      if (!response.ok) throw new Error();
      const fragment = document.createElement('template');
      fragment.innerHTML = await response.text();
      if (request !== pending || request.signal.aborted) return;
      const graph = fragment.content.querySelector('#growth-section');
      const payload = fragment.content.querySelector('#measurement-chart-data');
      if (graph?.dataset.child !== current.dataset.child || graph.dataset.range !== period ||
          !payload || !Array.isArray(JSON.parse(payload.textContent).labels)) throw new Error();

      const updateRange = url => {
        const target = new URL(url);
        target.searchParams.set('range', period);
        return target;
      };
      const url = updateRange(location.href);
      if (cancel) url.searchParams.set('edit', form.elements.record_id.value);
      history.replaceState(history.state, '', url);
      form.elements.range_key.value = period;
      for (const a of document.querySelectorAll('[data-cancel-correction],[data-health-return="checks"]')) {
        a.href = updateRange(a.href);
      }
      const checked = current.querySelector('#growth-show-band').checked;
      current.querySelectorAll('canvas').forEach(c => window.Chart?.getChart(c)?.destroy());
      const refocus = current.contains(document.activeElement) || document.activeElement === document.body;
      chartData().textContent = payload.textContent;
      current.replaceWith(graph);
      document.getElementById('growth-show-band').checked = checked;
      window.renderHealthGrowth();
      if (refocus) graph.querySelector('[aria-current="true"]').focus({preventScroll: true});
    } catch {
      if (request !== pending) return;
      message.hidden = false;
      message.textContent = 'グラフを更新できませんでした。入力内容は残っています。期間を選び直してください。';
    } finally {
      clearTimeout(timeout);
      current.removeAttribute('aria-busy');
      if (request === pending) pending = null;
    }
  }
  document.addEventListener('click', event => {
    const action = event.target.closest('#growth-section [data-period], #growth-section [data-return-to-form]');
    if (!action || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (action.dataset.period) {
      changePeriod(action);
    } else {
      const input = lastField || form.elements.correction_reason || date;
      input.scrollIntoView({block:'center', inline:'nearest'});
      input.focus({preventScroll:true});
    }
  });
})();
