'use strict';
// Explicit reply targeting opens the composer; merely reading a thread never does.
document.addEventListener('click', event => {
  const target = event.target.closest('[data-reply-to], [data-clear-reply]');
  if (!target) return;
  const form = document.querySelector('#thread-panel [data-reply-form]');
  if (!form) return;
  event.preventDefault();
  const id = target.dataset.replyTo || '';
  form.querySelector('[name=reply_to_message_id]').value = id;
  const note = document.getElementById('thread-reply-target-note');
  note.hidden = !id;
  note.querySelector('[data-reply-author]').textContent = id ? target.dataset.replyAuthor + ' への返信として入力します。' : '';
  if (id) window.StaffTimeline?.composer();
  window.StaffTimeline?.draftUI();
});
