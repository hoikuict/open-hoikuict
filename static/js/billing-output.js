(() => {
  const dialog = document.getElementById('bank-confirm');
  const messages = {
    '作成': ['全銀データの作成', 'この内容で出力履歴を追加します。銀行への送信は行いません。', '作成する'],
    '提出記録': ['銀行提出済みにしますか', '銀行へ提出した場合にのみ記録してください。記録後は取消できません。', '銀行提出済みにする'],
    '差し替え': ['全銀データの差し替え', '銀行側の受付は取り消せません。新旧の二重提出にご注意ください。', '差し替える'],
    '取込': ['全件を振替済みにしますか', '銀行の結果ファイルを読み込まず、全件を入金済みにします。振替結果を確認してください。', '全件振替済みで取込']
  };
  for (const table of document.querySelectorAll('.billing-list table')) {
    const headers = table.tHead.rows[0].cells;
    for (const row of table.tBodies[0].rows) {
      Array.from(row.cells).forEach((cell, i) => { cell.dataset.label = headers[i].textContent; });
    }
  }
  let pending;
  for (const form of document.querySelectorAll('form[data-bank-action]')) {
    form.addEventListener('submit', event => {
      event.preventDefault();
      if (dialog.open || form.querySelector('button[type=submit]').disabled) return;
      const [title, notice, label] = messages[form.dataset.bankAction];
      const reason = form.elements.namedItem('reason');
      if (reason && !reason.value.trim()) {
        reason.value = '';
        reason.reportValidity();
        return;
      }
      document.getElementById('bank-confirm-title').textContent = title;
      document.getElementById('bank-confirm-summary').textContent = form.dataset.summary
        + (reason ? '\n差し替え理由　' + reason.value.trim() : '');
      document.getElementById('bank-confirm-notice').textContent = notice;
      document.getElementById('bank-continue').textContent = label;
      pending = form;
      dialog.showModal();
    });
  }
  document.getElementById('bank-back').onclick = () => dialog.close();
  dialog.onclose = () => { pending = null; };
  document.getElementById('bank-continue').onclick = () => {
    const form = pending;
    if (!form || !form.reportValidity()) return;
    pending = null;
    dialog.close();
    form.submit();
  };
})();
