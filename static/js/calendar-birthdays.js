(() => {
  let saving = false;
  const sync = () => {
    const checkbox = document.getElementById('birthday-visible');
    const main = document.getElementById('calendar-main');
    if (checkbox && main) {
      checkbox.checked = main.dataset.birthdayVisible === 'true';
      checkbox.disabled = saving;
    }
  };
  document.addEventListener('change', async (event) => {
    if (event.target.id !== 'birthday-visible') return;
    const main = document.getElementById('calendar-main');
    if (!main || saving) return;
    const visible = event.target.checked;
    saving = true;
    event.target.disabled = true;
    const status = document.getElementById('birthday-save-status');
    status.hidden = true;
    let failed = false;
    const observeResult = (result) => {
      if (result.detail.requestConfig?.path === '/calendar/birthdays/visibility') {
        failed = !result.detail.successful;
      }
    };
    document.addEventListener('htmx:afterRequest', observeResult);
    try {
      await htmx.ajax('POST', '/calendar/birthdays/visibility', {
        target: '#calendar-main', swap: 'outerHTML',
        values: {is_visible: String(visible), mode: main.dataset.viewMode, anchor_date: main.dataset.anchorDate},
      });
    } catch (_) {
      failed = true;
    } finally {
      document.removeEventListener('htmx:afterRequest', observeResult);
      saving = false;
      sync();
      if (failed) {
        const message = document.getElementById('birthday-save-status');
        if (message) {
          message.textContent = '表示設定を保存できませんでした。再読み込みして確認し、もう一度お試しください。';
          message.hidden = false;
        }
      }
    }
  });
  document.addEventListener('click', (event) => {
    if (!event.target.closest('[data-birthday-close]')) return;
    const modal = document.getElementById('event-modal');
    if (modal) { modal.innerHTML = ''; modal.classList.add('hidden'); }
  });
  document.addEventListener('htmx:afterSwap', sync);
  document.addEventListener('htmx:oobAfterSwap', sync);
  sync();
})();
