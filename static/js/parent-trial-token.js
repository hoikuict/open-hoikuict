(() => {
  'use strict';
  // Trial links carry the secret only in the fragment. Clear it before a POST.
  const fragment = location.hash;
  if (fragment) history.replaceState(null, '', location.pathname);
  const tokenFrom = hash => new URLSearchParams(hash.slice(1)).get('token') || '';
  const token = tokenFrom(fragment);
  const valid = value => /^[A-Za-z0-9_-]{43}$/.test(value);
  const form = document.querySelector('[data-trial-code]');
  if (form) {
    const input = form.elements.code;
    const verify = form.querySelector('[value=verify]');
    const resend = form.querySelector('[value=resend]');
    if (fragment) form.elements.token.value = token;
    if (!valid(form.elements.token.value)) {
      input.disabled = true;
      document.getElementById('code-message').hidden = false;
      return;
    }
    resend.disabled = false;
    function refresh() { verify.disabled = !/^[0-9]{6}$/.test(input.value); }
    input.addEventListener('input', refresh);
    refresh();
    form.addEventListener('submit', event => {
      if (event.submitter === resend) {
        if (!window.confirm('6桁のコードを再送しますか？ 前のコードが無効になります。用紙の期限は変わりません。')) {
          event.preventDefault();
        } else {
          input.value = '';
        }
      }
    });
    return;
  }

  const exchange = document.querySelector('[data-trial-exchange]');
  if (!exchange) return;
  const field = exchange.elements.token;
  const message = document.getElementById('message');
  if (fragment && valid(token)) {
    exchange.hidden = true;
    if (message) message.textContent = 'テスト用のリンクを確認しています。';
    field.value = token;
    exchange.submit();
    return;
  }
  if (fragment && message) message.textContent = '最新のテスト用メールにある登録コードを貼り付けてください。';
  field.addEventListener('input', () => field.setCustomValidity(''));
  exchange.addEventListener('submit', event => {
    const value = field.value.trim();
    const index = value.indexOf('#');
    const code = index >= 0 ? tokenFrom(value.slice(index)) : value;
    if (!valid(code)) {
      event.preventDefault();
      field.setCustomValidity('テスト用の登録コードまたはメールのリンクを確認してください。');
      field.reportValidity();
      return;
    }
    // Keep a pasted link intact so the server checks its origin and path.
    field.value = value;
  });
})();
