function initFamilyOrderEditor(editor) {
  const list = editor.querySelector('ol');
  // A failed submission repopulates the visible inputs with unsaved values.
  const registered = editor.querySelector('template[data-registered-order]');
  if (registered) {
    editor.addEventListener('resetorder', () => {
      list.replaceChildren(registered.content.cloneNode(true));
      update();
    });
  }
  function update() {
    Array.from(list.children).forEach((row, i) => {
      row.querySelector('[data-move="up"]').disabled = i === 0;
      row.querySelector('[data-move="down"]').disabled = i === list.children.length - 1;
    });
  }
  editor.closest('form')?.querySelector('[data-use-usual]')?.addEventListener('click', event => {
    event.preventDefault();
    list.replaceChildren();
    editor.querySelectorAll('button[data-label][data-phone]').forEach(button => button.click());
  });
  editor.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    const row = button.closest('li');
    if (button.hasAttribute('data-add')) {
      const copy = editor.querySelector('template').content.firstElementChild.cloneNode(true);
      copy.querySelector('[name=emergency_label]').value = button.dataset.label || '';
      copy.querySelector('[name=emergency_phone]').value = button.dataset.phone || '';
      list.append(copy);
      copy.querySelector('input').focus();
    } else if (button.hasAttribute('data-remove')) row.remove();
    else if (button.dataset.move === 'up' && row.previousElementSibling) row.previousElementSibling.before(row);
    else if (button.dataset.move === 'down' && row.nextElementSibling) row.nextElementSibling.after(row);
    update();
  });
  update();
}

document.querySelectorAll('[data-order-editor]').forEach(initFamilyOrderEditor);

document.querySelectorAll('[data-day-emergency]').forEach(section => {
  const editor = section.querySelector('[data-order-editor]');
  const error = document.getElementById('daily-emergency-error');
  function focusHere(target) {
    target.focus({preventScroll: true});
    target.scrollIntoView({block: 'center', behavior: 'instant'});
  }
  function clearError() {
    if (!error?.isConnected) return;
    error.remove();
    const field = editor.querySelector('[aria-describedby="daily-emergency-error"]');
    field?.removeAttribute('aria-invalid');
    field?.removeAttribute('aria-describedby');
  }
  function sync() {
    editor.hidden = section.querySelector('[name=emergency_mode]:checked')?.value !== 'change';
    editor.querySelectorAll('input').forEach(input => { input.disabled = editor.hidden; });
    if (editor.hidden) clearError();
  }
  section.addEventListener('change', sync);
  section.querySelector('[data-cancel-emergency]')?.addEventListener('click', () => {
    section.querySelectorAll('[name=emergency_mode]').forEach(radio => { radio.checked = false; });
    section.querySelector('details').open = false;
    editor.dispatchEvent(new Event('resetorder'));
    sync();
    focusHere(section.querySelector('summary'));
  });
  sync();
  if (error?.isConnected) {
    const row = editor.querySelector('ol').children[Number(error.dataset.position) - 1];
    const field = row?.querySelector('[name="' + error.dataset.field + '"]') ||
      editor.querySelector('button[data-add]:not([data-label])');
    field.after(error);
    field.setAttribute('aria-describedby', error.id);
    if (row) field.setAttribute('aria-invalid', 'true');
    field.addEventListener('input', clearError, {once: true});
    editor.addEventListener('click', event => {
      if (event.target.closest('button')) clearError();
    });
    requestAnimationFrame(() => { if (error.isConnected) focusHere(field); });
  }
});
