(() => {
  const dialog = document.querySelector('#emergency-editor');
  const status = document.querySelector('#emergency-status');
  let panel = document.querySelector('#family-emergency');
  let busy = false;

  function report(message, error = true) {
    const target = dialog.open ? dialog.querySelector('#problem') : status;
    target.classList.toggle('error', error);
    target.textContent = message;
    target.hidden = false;
    if (dialog.open) target.scrollIntoView({block: 'center'});
  }

  async function fragment(url, selector, options = {}) {
    const response = await fetch(url, {redirect: 'error', cache: 'no-store', ...options});
    if (!response.ok) {
      const payload = await response.json().catch(() => null);
      throw new Error(typeof payload?.detail === 'string' ? payload.detail : '権限、入力内容とログイン状態を確認してください。');
    }
    const template = document.createElement('template');
    template.innerHTML = await response.text();
    const result = template.content.querySelector(selector);
    if (!result) throw new Error('画面を開き直してログイン状態を確認してください。');
    return result;
  }

  async function run(task) {
    if (busy) return;
    busy = true;
    status.hidden = true;
    dialog.inert = true;
    try {
      await task();
    } catch (error) {
      report(error instanceof TypeError ? '通信またはログイン状態を確認し、連絡順を開き直してください。' : error.message);
    } finally {
      busy = false;
      dialog.inert = false;
    }
  }

  function openEditor(scope, day) {
    if (!day) return report('対象日を指定してください。');
    run(async () => {
      const by = dialog.querySelector('[name=informant]')?.value || '';
      const url = new URL(panel.dataset.url, location.origin);
      url.search = new URLSearchParams({scope, day});
      const form = await fragment(url, 'form#edit-order');
      dialog.replaceChildren(form);
      if (form.elements.informant) form.elements.informant.value = by;
      initFamilyOrderEditor(form.querySelector('[data-order-editor]'));
      dialog.inert = false;
      if (!dialog.open) dialog.showModal();
      dialog.scrollTop = 0;
    });
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('#family-emergency [data-order-open]');
    if (button) openEditor(button.dataset.orderOpen, panel.dataset.day);
  });
  dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  dialog.addEventListener('close', () => dialog.replaceChildren());
  dialog.addEventListener('input', () => { dialog.querySelector('#problem').hidden = true; });
  dialog.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || busy) return;
    const form = button.form;
    if (button.hasAttribute('data-close')) return dialog.close();
    if (button.dataset.scope || button.hasAttribute('data-load-day')) {
      const day = dialog.querySelector('#oral-day')?.value ?? form.dataset.day;
      openEditor(button.dataset.scope || 'day', day);
    } else if (button.hasAttribute('data-withdraw')) {
      form.querySelector('[data-order-editor] ol').replaceChildren();
      form.dataset.withdraw = '1';
      report('下の保存ボタンを押すと、この日の変更を取り消します。', false);
    } else if (button.hasAttribute('data-use-usual')) {
      report('下の保存ボタンを押すと、変更が反映されます。', false);
    } else if (button.closest('[data-order-editor]')) {
      delete form.dataset.withdraw;
      dialog.querySelector('#problem').hidden = true;
    }
  });

  dialog.addEventListener('submit', event => {
    event.preventDefault();
    const form = event.target;
    const date = form.querySelector('#oral-day');
    if (date && date.value !== form.dataset.day) {
      return report('対象日を確認し、「表示」で連絡順を読み込んでください。');
    }
    run(async () => {
      const data = new FormData(form);
      if (panel.dataset.panelDay) data.set('panel_day', panel.dataset.panelDay);
      if (form.dataset.withdraw) data.set('withdraw', '1');
      const token = document.querySelector('meta[name="csrf-token"]').content;
      const updated = await fragment(form.action, '#family-emergency', {
        method: 'POST', headers: {'X-CSRF-Token': token}, body: data
      });
      panel.replaceWith(updated);
      panel = updated;
      dialog.close();
      const message = date ? date.value + (form.dataset.withdraw ? ' の変更を取り消しました。' : ' の連絡順を保存しました。')
        : 'いつもの連絡順を保存しました。' + (panel.querySelector('.changed') ? 'この日だけの変更はそのままです。' : '');
      report(message, false);
      // Use the daily page's own navigation so its unsaved-reply check still runs.
      if (date && panel.dataset.panelDay && date.value !== panel.dataset.panelDay) {
        const nav = document.querySelector('.reply-date-nav form');
        nav.elements.date.value = date.value;
        nav.requestSubmit();
        nav.elements.date.value = panel.dataset.panelDay;
      }
    });
  });
})();
