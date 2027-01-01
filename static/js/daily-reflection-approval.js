(() => {
  'use strict';

  const details = document.querySelector('[data-reflection-cancel]');
  if (!details) return;
  const dialog = document.createElement('dialog');
  if (typeof dialog.showModal !== 'function') return;

  const summary = details.querySelector('summary');
  const form = details.querySelector('form');
  const reason = form.elements.reason;
  const back = form.querySelector('[data-reflection-cancel-back]');
  const error = form.querySelector('[role="alert"]');
  const trigger = document.createElement('button');
  const reopenAfterError = details.open;

  dialog.className = 'daily-reflection-cancel-dialog no-print';
  dialog.setAttribute('aria-labelledby', 'daily-reflection-cancel-heading');
  trigger.type = 'button';
  trigger.className = summary.className;
  trigger.textContent = summary.textContent;
  trigger.setAttribute('aria-haspopup', 'dialog');

  function open() {
    dialog.showModal();
    reason.focus();
  }

  trigger.addEventListener('click', open);
  back.addEventListener('click', (event) => {
    event.preventDefault();
    dialog.close();
  });
  reason.addEventListener('input', () => reason.setCustomValidity(''));
  form.addEventListener('submit', (event) => {
    if (reason.value.trim()) return;
    event.preventDefault();
    reason.setCustomValidity('取り消す理由を入力してください。');
    reason.reportValidity();
  });
  dialog.addEventListener('close', () => {
    reason.value = '';
    reason.setCustomValidity('');
    if (error) {
      error.hidden = true;
      reason.removeAttribute('aria-describedby');
    }
    trigger.focus();
  });

  dialog.append(form);
  details.replaceWith(trigger, dialog);
  if (reopenAfterError) open();
})();
