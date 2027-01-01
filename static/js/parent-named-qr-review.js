for (const panel of document.querySelectorAll('[data-named-qr-review]')) {
  const open = panel.querySelector('[data-open-rejection]');
  const cancel = panel.querySelector('[data-cancel-rejection]');
  const approval = open.form;
  const rejection = cancel.form;
  const confirmed = approval.elements.enrollment_confirmed || approval.elements.confirmed;
  const approve = approval.querySelector('[type="submit"]');
  const reason = rejection.elements.reason;

  function clearConfirmation() {
    confirmed.checked = false;
    approve.disabled = true;
  }

  function showRejection(show) {
    clearConfirmation();
    approval.hidden = show;
    rejection.hidden = !show;
    reason.value = '';
    reason.setCustomValidity('');
    (show ? reason : confirmed).focus();
  }

  confirmed.addEventListener('change', () => { approve.disabled = !confirmed.checked; });
  open.addEventListener('click', () => showRejection(true));
  cancel.addEventListener('click', () => showRejection(false));
  reason.addEventListener('input', () => {
    reason.setCustomValidity(reason.value.trim() ? '' : '却下理由を入力してください。');
  });
  // A deferred application must be checked again, including on history traversal.
  window.addEventListener('pageshow', clearConfirmation);
}
