(() => {
  'use strict';
  for (const details of document.querySelectorAll('[data-child-review-confirm]')) {
    const dialog = document.createElement('dialog');
    if (typeof dialog.showModal !== 'function') continue;
    const summary = details.querySelector('summary');
    const form = details.querySelector('form');
    const close = form.querySelector('[data-child-review-close]');
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = summary.className;
    trigger.textContent = summary.textContent;
    trigger.setAttribute('aria-haspopup', 'dialog');
    dialog.className = 'child-review-dialog';
    dialog.setAttribute('aria-labelledby', form.querySelector('h2').id);
    dialog.append(form);
    close.hidden = false;
    close.addEventListener('click', () => dialog.close());
    trigger.addEventListener('click', () => {
      form.reset();
      form.querySelector('[data-child-review-error]').hidden = true;
      form.elements.reason?.setCustomValidity('');
      dialog.showModal();
      (form.elements.reason || close).focus();
    });
    details.replaceWith(trigger, dialog);
  }
  for (const form of document.querySelectorAll('[data-child-review-form]')) {
    const error = form.querySelector('[data-child-review-error]');
    const reason = form.elements.reason;
    reason?.addEventListener('input', () => reason.setCustomValidity(''));
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (form.getAttribute('aria-busy') === 'true') return;
      const button = event.submitter;
      if (reason && !reason.value.trim()) {
        reason.setCustomValidity('承認を取り消す理由を入力してください。');
        reason.reportValidity();
        return;
      }
      if (button?.value === 'rejected' && !form.elements.comment.value.trim()) {
        error.textContent = '差戻し理由を入力してください。';
        error.hidden = false;
        form.elements.comment.focus();
        return;
      }
      const data = new FormData(form);
      if (button?.name) data.set(button.name, button.value);
      form.setAttribute('aria-busy', 'true');
      const controls = [...form.querySelectorAll('button:not(:disabled)')];
      controls.forEach(control => { control.disabled = true; });
      const dialog = form.closest('dialog');
      const preventCancel = event => event.preventDefault();
      dialog?.addEventListener('cancel', preventCancel);
      error.hidden = true;
      try {
        const response = await fetch(form.action, {
          method: 'POST', body: data, credentials: 'same-origin',
          headers: {Accept: 'application/json', 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.content || ''}
        });
        const result = await response.json().catch(() => null);
        if (!response.ok && typeof result?.detail === 'string') throw new Error(result.detail);
        if (!response.ok || result?.document_id !== Number(form.dataset.childReviewForm)) {
          throw new Error('処理結果を確認できませんでした。別のタブで児童票を開いて状態を確認してください。');
        }
        history.replaceState(history.state, '', '/plans/documents/' + result.document_id + '#review-status');
        location.reload();
      } catch (exception) {
        error.textContent = exception instanceof TypeError
          ? '通信結果を確認できませんでした。入力は残っています。接続を確認し、別のタブで児童票の状態を確認してください。'
          : exception.message;
        error.hidden = false;
        error.focus();
      } finally {
        dialog?.removeEventListener('cancel', preventCancel);
        form.removeAttribute('aria-busy');
        controls.forEach(control => { control.disabled = false; });
      }
    });
  }
})();
