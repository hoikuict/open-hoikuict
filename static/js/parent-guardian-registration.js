(() => {
  'use strict';
  const button = document.querySelector('#cancel-guardian-registration');
  const form = document.querySelector('#guardian-registration-form');
  if (!button || !form) return;
  const next = document.getElementById('named-registration-next');
  if (next) {
    const original = JSON.parse(next.dataset.original);
    const submit = form.querySelector('button[type="submit"]');
    const identity = ['last_name', 'first_name', 'last_name_kana', 'first_name_kana', 'relationship'];
    const contacts = ['phone', 'workplace', 'workplace_address', 'workplace_phone'];
    function changed(key, required) {
      const name = 'g1_' + key;
      const value = form.elements.namedItem(name).value.trim();
      return value ? value !== (original[name] || '').trim() : required;
    }
    function refresh() {
      const review = identity.some(key => changed(key, true));
      let message;
      if (form.hasAttribute('data-trial')) {
        message = review
          ? '氏名・カナ・続柄の変更は、園が承認すると設定メールが届きます。テストの内容は台帳に反映されません。'
          : '園の承認を待たず、テスト用の設定メールが届きます。連絡先を変更しても台帳への反映や変更申請はありません。';
      } else if (next.dataset.testMode === 'yes') {
        message = 'テスト登録です。提出内容は台帳に反映されません。' +
          (review ? '園の確認後に案内が届きます。' : '提出するとパスワード設定メールが届きます。');
      } else if (review) {
        message = '氏名・カナ・続柄に変更がある場合は、園の承認後にパスワード設定メールが届きます。';
      } else if (contacts.some(key => changed(key, false))) {
        message = 'パスワード設定メールが届きます。変更した連絡先は、利用開始後に園が確認してから台帳に反映します。';
      } else {
        message = '園の承認を待たずに、パスワード設定メールが届きます。';
      }
      next.classList.toggle('wait', review);
      if (next.textContent !== message) next.textContent = message;
      submit.textContent = review ? '園に確認を依頼する' : 'この内容で登録を進める';
    }
    form.addEventListener('input', refresh);
    form.addEventListener('change', refresh);
    window.addEventListener('pageshow', refresh);
    refresh();
  }
  button.hidden = false;
  button.addEventListener('click', () => {
    if (!window.confirm('入力をやめますか？ 入力中の内容は保存されません。')) return;
    const quit = document.getElementById('named-qr-quit');
    if (quit) {
      quit.submit();
      return;
    }
    const card = form.closest('.card');
    if (!card) return;
    const heading = document.createElement('h1');
    heading.textContent = '入力を終了しました';
    heading.tabIndex = -1;
    const message = document.createElement('p');
    message.textContent = '園への提出は行っていません。再開する場合は招待リンクからお進みください。';
    card.replaceChildren(heading, message);
    heading.focus();
  });
})();
