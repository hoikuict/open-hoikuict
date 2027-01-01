(() => {
  'use strict';

  // Keep only the row key and its viewport position in this tab. The URL
  // carries the validated filters and serves as a fallback without storage.
  const positionKey = 'staff-edit-position';
  document.addEventListener('click', event => {
    const link = event.target.closest('[data-staff-edit]');
    if (!link) return;
    const row = link.closest('tr');
    try {
      sessionStorage.setItem(positionKey, JSON.stringify({
        id: row.id, top: row.getBoundingClientRect().top, left: row.closest('table').parentNode.scrollLeft
      }));
    } catch { /* A blocked storage area still leaves a working anchor. */ }
  });
  window.addEventListener('load', () => {
    const row = document.getElementById(location.hash.slice(1));
    const link = row?.querySelector('[data-staff-edit]');
    if (!link) return;
    let saved;
    try {
      saved = JSON.parse(sessionStorage.getItem(positionKey));
      sessionStorage.removeItem(positionKey);
    } catch { /* Use the anchor. */ }
    requestAnimationFrame(() => {
      if (saved?.id === row.id) {
        row.closest('table').parentNode.scrollLeft = saved.left;
        window.scrollBy(0, row.getBoundingClientRect().top - saved.top);
      }
      link.focus({preventScroll: true});
      const box = link.getBoundingClientRect();
      if (box.top < 64 || box.bottom > innerHeight) link.scrollIntoView({block: 'center'});
    });
  });

  // Optional facility modules have their own rules and row-save handler.
  document.addEventListener('change', event => {
    const field = event.target;
    const form = field.closest('form[data-staff-permissions]');
    if (!form || field.name !== 'staff_role') return;
    const admin = field.value === 'admin';
    const demoting = field.querySelector('option[selected]').value === 'admin';
    const note = admin ? '管理者には常に付与' : field.value === 'view_only'
      ? '閲覧のみでは業務別管理権限を付与できません'
      : demoting ? '編集可に変更・保存後に設定できます' : '';
    for (const box of form.querySelectorAll('input[type=checkbox]')) {
      if (!box.disabled) box.dataset.choice = String(box.checked);
      box.disabled = !!note;
      box.checked = admin || (!box.disabled && box.dataset.choice === 'true');
      const label = box.closest('label');
      label.classList.toggle('bg-slate-50', box.disabled);
      const description = label.querySelector('span');
      const hint = description.children[1] || description.appendChild(document.createElement('span'));
      hint.className = 'block text-xs text-slate-500';
      hint.textContent = note;
    }
  });

  // Replace just the submitted row from the server's filtered result. Other
  // unsaved rows, the filter form and the user's scroll position stay put.
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('form[data-staff-permissions]')) return;
    event.preventDefault();
    if (form.inert) return;
    const body = new FormData(form);
    const button = form.querySelector('button[type=submit]');
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    let current = form;
    form.inert = true;
    button.textContent = '保存中…';
    let message, ok = false;
    try {
      const response = await fetch(form.action, {
        method: 'POST', mode: 'same-origin', credentials: 'same-origin', cache: 'no-store',
        headers: {'X-CSRF-Token': body.get('csrf_token') || ''}, body, signal: controller.signal
      });
      const url = new URL(response.url);
      if (!response.ok || url.pathname !== '/staff/permissions') throw new Error();
      if (url.searchParams.has('error')) {
        message = url.searchParams.get('error');
      } else if (url.searchParams.has('message')) {
        const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
        const row = doc.getElementById(form.id);
        if (!row && !form.elements.return_role?.value) throw new Error();
        current = row || document.createElement('div');
        form.replaceWith(current);
        message = url.searchParams.get('message') + (row ? '' : ' 現在の絞り込み条件から外れました。');
        ok = true;
      } else throw new Error();
    } catch {
      message = '保存結果を確認できません。接続とログイン状態を確認し、画面を開き直してください。';
    } finally {
      clearTimeout(timer);
      form.inert = false;
      button.textContent = 'この職員の権限を保存';
    }
    const feedback = current.querySelector('[data-staff-feedback]') || current.appendChild(document.createElement('p'));
    feedback.dataset.staffFeedback = '';
    feedback.setAttribute('role', ok ? 'status' : 'alert');
    feedback.className = ok ? 'mt-2 text-sm text-emerald-800' : 'mt-2 text-sm text-rose-800';
    feedback.textContent = message;
    feedback.tabIndex = -1;
    (current.querySelector('button[type=submit]') || feedback).focus({preventScroll: true});
    if (feedback.getBoundingClientRect().bottom > innerHeight) feedback.scrollIntoView({block: 'nearest'});
  });
})();
