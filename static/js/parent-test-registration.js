document.querySelectorAll('#test-registration button[aria-controls]').forEach((openButton) => {
  const dialog = document.getElementById(openButton.getAttribute('aria-controls'));
  const form = dialog.querySelector('form');
  const confirmation = form.elements.namedItem('confirmed');
  const submit = form.querySelector('button[type="submit"]');

  function clearConfirmation() {
    confirmation.checked = false;
    submit.disabled = true;
  }

  openButton.addEventListener('click', () => {
    clearConfirmation();
    dialog.showModal();
  });
  window.addEventListener('pageshow', clearConfirmation);
  dialog.querySelector('[data-op="cancel"]').addEventListener('click', () => dialog.close());
  confirmation.addEventListener('change', () => {
    submit.disabled = !confirmation.checked;
  });
  form.addEventListener('submit', (event) => {
    if (!dialog.open || !confirmation.checked || submit.disabled) {
      event.preventDefault();
      return;
    }
    submit.disabled = true;
  });
});
