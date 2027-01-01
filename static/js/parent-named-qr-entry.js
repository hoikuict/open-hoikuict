(() => {
  'use strict';
  // Keep the paper secret out of request URLs, browsing history and form markup.
  const token = location.hash.slice(1);
  history.replaceState(null, '', location.pathname);
  const form = document.getElementById('named-code');
  const field = form.elements.code;
  const message = document.getElementById('code-message');
  const busy = value => form.querySelectorAll('button').forEach(b => b.disabled = value);
  function show(text, success = false) {
    message.className = success ? 'success' : 'error';
    message.textContent = text;
    message.hidden = false;
    message.focus();
  }
  if (!/^[A-Za-z0-9_-]{43}$/.test(token)) {
    field.disabled = true;
    show('お名前入りの用紙のQRコードをもう一度読み取ってください。');
    return;
  }
  busy(false);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const action = event.submitter?.value || 'verify';
    if (action === 'resend' && !window.confirm('新しいコードを送りますか？ 前のコードは使えなくなります。用紙の有効期限は変わりません。')) return;
    const data = new FormData(form);
    data.set('action', action);
    data.set('token', token);
    if (action === 'resend') data.delete('code');
    busy(true);
    try {
      const response = await fetch(form.action, {method: 'POST', body: data, cache: 'no-store', redirect: 'error'});
      const result = await response.json();
      if (!response.ok) {
        show(typeof result.detail === 'string' ? result.detail : '用紙を読み取り直してください。');
        field.select();
      } else if (result.verified) {
        field.value = '';
        location.replace('/parent-portal/register/identity');
        return;
      } else {
        field.value = '';
        show('新しいコードの送信を受け付けました。最新のメールに届く6桁を入力してください。', true);
      }
    } catch {
      show('通信できませんでした。接続を確認し、もう一度お試しください。');
    }
    busy(false);
  });
})();
