(() => {
  const monthly = document.getElementById('billing-debits');
  if (!monthly) return;
  // Each path joins one family to its own contract, including on wrapped mobile rows.
  const draw = () => {
    for (const svg of monthly.querySelectorAll('.bd-wires svg')) {
      const box = svg.getBoundingClientRect();
      const end = box.height / 2;
      const w = box.width;
      const paths = [];
      for (const source of svg.closest('.bd-flow').querySelectorAll('.bd-person')) {
        const r = source.getBoundingClientRect();
        const y = r.top - box.top + r.height / 2;
        paths.push('M0 ' + y + ' C' + w*.46 + ' ' + y + ' ' + w*.54 + ' ' + end + ' ' + w + ' ' + end);
      }
      const line = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      line.setAttribute('d', paths.join(' '));
      line.setAttribute('stroke', 'currentColor');
      line.setAttribute('fill', 'none');
      line.setAttribute('opacity', '.62');
      line.setAttribute('stroke-width', '1.8');
      svg.replaceChildren(line);
    }
  };
  const resize = new ResizeObserver(draw);
  monthly.querySelectorAll('.bd-flow,.bd-person').forEach(el => resize.observe(el));

  const form = document.getElementById('bd-result');
  if (!form) return;
  const {file, preview} = form.elements;
  const feedback = document.getElementById('bd-feedback');
  const check = document.getElementById('bd-check');
  const apply = document.getElementById('bd-import');
  const reset = () => {
    preview.value = '';
    apply.disabled = true;
    feedback.textContent = '';
    feedback.className = '';
  };
  file.addEventListener('change', reset);
  window.addEventListener('pageshow', reset);
  form.addEventListener('submit', event => {
    if (!preview.value || apply.disabled) event.preventDefault();
  });
  check.addEventListener('click', async () => {
    reset();
    if (!form.reportValidity()) return;
    const chosen = file.files[0];
    check.disabled = true;
    try {
      const response = await fetch(form.action, {method:'POST', body:new FormData(form), cache:'no-store'});
      const data = await response.json();
      if (file.files[0] !== chosen) return;
      if (!response.ok || !data.preview) {
        feedback.className = 'bd-alert';
        feedback.textContent = data.error || '結果を確認できません。再度お試しください。';
        return;
      }
      preview.value = data.preview;
      feedback.className = data.failed ? 'bd-alert' : 'bd-info';
      feedback.textContent = '振替済み ' + (data.count - data.failed) + '件　' +
        (data.amount - data.failed_amount).toLocaleString('ja-JP') + '円　／　振替不能 ' + data.failed +
        '件　' + data.failed_amount.toLocaleString('ja-JP') + '円';
      apply.disabled = false;
    } catch {
      feedback.className = 'bd-alert';
      feedback.textContent = '照合できませんでした。接続とログイン状態を確認してください。';
    } finally {
      check.disabled = false;
    }
  });
})();
