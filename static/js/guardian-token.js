(() => {
  'use strict';
  // A dialog takes focus away from the monitor fields. Check their values too.
  const byId = id => document.getElementById(id);
  function edited(device) {
    return Array.from(device.querySelectorAll('input:not([type=hidden])')).some(field =>
      field.type === 'checkbox' ? field.checked !== field.defaultChecked : field.value !== field.defaultValue
    );
  }
  setInterval(() => {
    if (document.querySelector('dialog[open], form:focus-within')) return;
    if (Array.from(document.querySelectorAll('form.device')).some(edited)) return;
    location.reload();
  }, 30000);

  function setupRemoval() {
    const confirm = byId('confirm');
    const accept = byId('accept');
    const cancel = byId('cancel-remove');
    const failed = byId('failed');
    const result = byId('result');
    const message = result.querySelector('span');
    let selected;

    for (const button of document.querySelectorAll('form.device .remove')) {
      button.addEventListener('click', () => {
        selected = button;
        const device = button.form;
        byId('name').textContent = device.elements.label.defaultValue;
        byId('number').textContent = device.querySelector('.device-number').textContent;
        byId('seen').textContent = device.querySelector('.device-seen').textContent;
        byId('recent').hidden = button.dataset.recent !== 'true';
        byId('dirty').hidden = !edited(device);
        failed.hidden = true;
        confirm.showModal();
        confirm.scrollTop = 0;
      });
    }
    result.querySelector('button').addEventListener('click', () => { result.hidden = true; });
    cancel.addEventListener('click', () => confirm.close());
    confirm.addEventListener('cancel', event => {
      if (accept.disabled) event.preventDefault();
    });
    confirm.addEventListener('close', () => { if (!confirm.open) selected = null; });

    accept.addEventListener('click', async () => {
      if (!confirm.open || !selected || accept.disabled) return;
      const device = selected.form;
      accept.disabled = cancel.disabled = true;
      accept.textContent = '削除中…';
      failed.hidden = true;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 20000);
      try {
        // Never submit pending changes to the monitor settings as part of removal.
        const response = await fetch(selected.dataset.url, {
          method: 'POST', credentials: 'same-origin', mode: 'same-origin', cache: 'no-store',
          redirect: 'error', signal: controller.signal,
          headers: {
            'Accept': 'application/json',
            'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.content || ''
          },
          body: new URLSearchParams()
        });
        if (!response.ok || (await response.json()).removed !== true) {
          failed.textContent = response.status === 401 || response.status === 403
            ? '管理者権限とログイン状態を確認し、画面を開き直してください。'
            : '一覧から削除できませんでした。設定や入力内容はそのままです。もう一度お試しください。';
          failed.hidden = false;
          return;
        }
        confirm.close();
        message.textContent = '「' + device.elements.label.defaultValue + '」を監視一覧から削除しました。再接続すると一覧に戻ります。';
        device.replaceWith(result);
        result.hidden = false;
        byId('empty').hidden = !!document.querySelector('form.device');
        message.focus({ preventScroll: true });
        result.scrollIntoView({ block: 'nearest' });
      } catch {
        failed.textContent = '削除結果を確認できませんでした。通信と監視一覧を確認してください。';
        failed.hidden = false;
      } finally {
        clearTimeout(timeout);
        accept.disabled = cancel.disabled = false;
        accept.textContent = '一覧から削除';
        if (!failed.hidden) failed.scrollIntoView({ block: 'nearest' });
      }
    });
  }
  setupRemoval();

  const dialog = byId('token-dialog');
  if (!dialog) return;

  const form = byId('reauth');
  const password = byId('admin-password');
  const submit = byId('reveal');
  const error = byId('auth-error');
  const revealed = byId('revealed');
  const token = byId('token-value');
  const timeLeft = byId('time-left');
  const extensionNote = byId('extension-note');
  const notice = byId('token-notice');
  const displayDuration = 5 * 60 * 1000;
  let pending, deadline, ticker, noteTimer, noticeTimer;

  function setBusy(busy) {
    password.disabled = submit.disabled = busy;
    submit.textContent = busy ? '確認中…' : '確認して表示';
  }

  function dismiss() {
    pending?.abort();
    pending = null;
    clearInterval(ticker);
    clearTimeout(noteTimer);
    token.textContent = timeLeft.textContent = extensionNote.textContent = '';
    password.value = error.textContent = '';
    error.hidden = revealed.hidden = true;
    form.hidden = false;
    setBusy(false);
    if (dialog.open) dialog.close();
  }

  function tick() {
    const remaining = Math.ceil((deadline - Date.now()) / 1000);
    if (remaining <= 0) {
      dismiss();
      notice.textContent = '表示時間が終了したためトークンを非表示にしました。';
      noticeTimer = setTimeout(() => { notice.textContent = ''; }, 3200);
      return;
    }
    timeLeft.textContent = '残り ' + Math.floor(remaining / 60) + ':' + String(remaining % 60).padStart(2, '0');
    timeLeft.classList.toggle('soon', remaining <= 60);
  }

  function startTimer() {
    clearInterval(ticker);
    deadline = Date.now() + displayDuration;
    tick();
    ticker = setInterval(tick, 1000);
  }

  byId('extend-token').addEventListener('click', () => {
    if (!dialog.open || revealed.hidden) return;
    if (Date.now() >= deadline) return tick();
    startTimer();
    clearTimeout(noteTimer);
    extensionNote.textContent = '表示時間を5分に戻しました。';
    noteTimer = setTimeout(() => { extensionNote.textContent = ''; }, 3500);
  });

  byId('check-token').addEventListener('click', () => {
    clearTimeout(noticeTimer);
    notice.textContent = '';
    dialog.showModal();
    password.focus();
  });

  const errors = {
    400: '本人確認ができませんでした。パスワードをもう一度入力してください。',
    401: 'ログインの有効期限が切れました。もう一度ログインしてください。',
    403: '管理者権限とログイン状態を確認し、画面を開き直してください。',
    404: 'デバイストークンを確認できません。園のシステム管理者に設定を依頼してください。',
    429: '本人確認の試行回数が上限に達しました。時間をおいてお試しください。'
  };
  function showError(message) {
    error.textContent = message;
    error.hidden = false;
    setBusy(false);
    password.focus();
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!dialog.open || pending || form.hidden) return;
    if (!password.value) return showError('パスワードを入力してください。');
    error.hidden = true;
    setBusy(true);
    const controller = new AbortController();
    pending = controller;
    const timeout = setTimeout(() => controller.abort(), 20000);
    try {
      const request = fetch('/settings/guardian-terminals/token/reveal', {
        method: 'POST', credentials: 'same-origin', mode: 'same-origin', cache: 'no-store',
        redirect: 'error', signal: controller.signal,
        headers: {
          'Accept': 'application/json',
          'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.content || ''
        },
        body: new URLSearchParams({ password: password.value })
      });
      password.value = '';
      const response = await request;
      const result = response.ok ? await response.json() : null;
      // A cancelled request must never reveal its result in a reopened dialog.
      if (pending !== controller || !dialog.open || document.hidden) return;
      if (typeof result?.token !== 'string' || !result.token) {
        return showError(errors[response.status] || 'トークンを表示できませんでした。もう一度お試しください。');
      }
      form.hidden = true;
      token.textContent = result.token;
      revealed.hidden = false;
      startTimer();
      byId('hide-token').focus();
    } catch {
      if (pending === controller && dialog.open) {
        showError('通信とログイン状態を確認し、もう一度お試しください。');
      }
    } finally {
      clearTimeout(timeout);
      if (pending === controller) {
        password.value = '';
        pending = null;
      }
    }
  });

  byId('cancel').addEventListener('click', dismiss);
  byId('hide-token').addEventListener('click', dismiss);
  dialog.addEventListener('cancel', event => { event.preventDefault(); dismiss(); });
  dialog.addEventListener('close', () => { if (!dialog.open) dismiss(); });
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const r = dialog.getBoundingClientRect();
    if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) dismiss();
  });
  document.addEventListener('visibilitychange', () => { if (document.hidden) dismiss(); });
  for (const name of ['beforeprint', 'pagehide', 'blur']) window.addEventListener(name, dismiss);
})();
