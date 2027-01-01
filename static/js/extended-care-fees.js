(() => {
  'use strict';
  const queue = 'extended-care-review-queue';
  const summaryIds = ['extended-care-monthly-totals', 'extended-care-billing-transfer-card', 'extended-care-review-link'];
  const fields = 'input:not([type=hidden])';
  let saving = false;

  function showError(form, text, field, conflict = false) {
    const cell = form.closest('td');
    cell.querySelector('[role=alert]')?.remove();
    cell.querySelectorAll('[aria-invalid]').forEach(input => input.removeAttribute('aria-invalid'));
    const error = document.createElement('div');
    error.setAttribute('role', 'alert');
    error.className = 'mt-1 max-w-xs whitespace-normal text-xs text-red-700';
    error.textContent = text;
    if (conflict) {
      const reload = document.createElement('button');
      reload.type = 'button';
      reload.className = 'ml-2 underline';
      reload.textContent = '最新の一覧を開く';
      reload.addEventListener('click', () => {
        if (confirm('未保存の入力を破棄して一覧を読み直しますか？')) location.reload();
      });
      error.append(reload);
    }
    cell.append(error);
    if (field) {
      field.setAttribute('aria-invalid', 'true');
      field.focus({preventScroll:true});
    }
    error.scrollIntoView({block:'nearest', inline:'nearest'});
  }

  function validate(form) {
    if (form.dataset.feeAction !== 'adjust') return true;
    const amount = form.elements.adjustment_amount;
    const reason = form.elements.adjustment_reason;
    if (amount.validity.badInput || (amount.value && !/^[+-]?[0-9]+$/.test(amount.value))) {
      showError(form, '調整額は整数で入力してください。', amount);
    } else if (Math.abs(Number(amount.value)) > 2147483647) {
      showError(form, '調整額は2,147,483,647円以内で入力してください。', amount);
    } else if (Number(amount.value) && !reason.value.trim()) {
      showError(form, '調整額を入力する場合は理由を入力してください。', reason);
    } else {
      return true;
    }
    return false;
  }

  function updateScreen(form, html) {
    const next = new DOMParser().parseFromString(html, 'text/html');
    const row = form.closest('tr');
    const reviewing = Boolean(form.closest('#' + queue));
    const replacementId = reviewing ? queue : row.id;
    const ids = [...summaryIds, replacementId];
    if (!reviewing) ids.push('extended-care-child-' + form.dataset.childId);
    if (ids.some(id => !next.getElementById(id))) {
      throw new Error('保存結果を表示できません。再送信の前に最新の一覧を確認してください。');
    }
    const focus = document.activeElement;
    const follow = row.contains(focus) || focus === document.body;
    const anchor = follow ? row : focus;
    const top = anchor.getBoundingClientRect().top;
    const pane = row.closest('.overflow-x-auto');
    const left = pane.scrollLeft;
    const parent = pane.parentElement.closest('.overflow-x-auto');
    const outerLeft = parent?.scrollLeft;
    const index = row.sectionRowIndex;

    // Update just this day in a monthly detail. Neighbouring edits and their
    // original revisions must stay together, including during a slow response.
    for (const id of ids) {
      document.getElementById(id).replaceWith(document.importNode(next.getElementById(id), true));
    }
    const replacement = document.getElementById(replacementId);
    const newPane = reviewing ? replacement.querySelector('.overflow-x-auto') : pane;
    const rows = reviewing ? replacement.querySelectorAll('tbody tr') : [];
    const nextRow = reviewing ? rows[Math.min(index, rows.length - 1)] : replacement;
    const target = nextRow || replacement;
    if (follow) {
      const control = target.querySelector('button[type=submit]') || target;
      if (control === target) target.tabIndex = -1;
      control.focus({preventScroll:true});
    }
    const marker = follow || !focus.isConnected ? target : focus;
    function restore() {
      if (!marker.isConnected) return;
      if (parent) parent.scrollLeft = outerLeft;
      if (newPane) newPane.scrollLeft = left;
      window.scrollBy(0, marker.getBoundingClientRect().top - top);
    }
    restore();
    requestAnimationFrame(restore);
  }

  document.addEventListener('submit', async event => {
    const form = event.target.closest('form[data-fee-action]');
    if (!form) return;
    event.preventDefault();
    if (saving || !validate(form)) return;
    const row = form.closest('tr');
    const inputs = [...row.querySelectorAll(fields)];
    const dirty = inputs.some(input => input.form !== form &&
      (input.validity.badInput || input.value !== input.defaultValue));
    if (dirty && !confirm('同じ日の別の入力が未保存です。その入力を破棄して操作を続けますか？')) return;
    const data = new FormData(form);
    const buttons = row.querySelectorAll('button[type=submit]');
    saving = true;
    inputs.forEach(input => input.readOnly = true);
    buttons.forEach(button => button.disabled = true);
    try {
      const response = await fetch(form.action, {
        method:'POST', body:data, credentials:'same-origin',
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        const message = typeof body.detail === 'string' ? body.detail : '保存できませんでした。内容を確認してください。';
        showError(form, message, response.status === 400 ? form.elements.adjustment_amount : null,
          response.status === 409 || response.status === 404);
        return;
      }
      updateScreen(form, await response.text());
    } catch (error) {
      showError(form, error instanceof TypeError ? '通信できません。保存結果を確認してください。' : error.message, null, true);
    } finally {
      inputs.forEach(input => input.readOnly = false);
      buttons.forEach(button => button.disabled = false);
      saving = false;
    }
  });
})();