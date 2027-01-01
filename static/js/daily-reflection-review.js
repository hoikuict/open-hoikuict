(() => {
  'use strict';
  const form=document.getElementById('daily-reflection-form');if(!form)return;
  const body=form.elements.reflection_body,version=form.elements.reflection_version,status=document.getElementById('daily-reflection-status');
  const reviewButton = form.querySelector('button[value="submit"]');
  const guidance = document.getElementById('daily-reflection-date-guidance');
  const availableAt = Date.parse(guidance?.dataset.availableAt || '');
  let submissionBlocked = Boolean(reviewButton?.disabled);
  let saved=body.defaultValue,timer=null,queue=Promise.resolve(),leaving=false,submitting=false;
  let checkingDate = false, refreshNeeded = false, dateChanged = false, otherInput = false;
  let availabilityTimer;
  const buttons = form.querySelectorAll('button');
  function updateButtons() {
    buttons.forEach((button) => {
      button.disabled = submitting || dateChanged || (button === reviewButton && submissionBlocked);
    });
  }
  function updateAvailability() {
    if (refreshNeeded || !submissionBlocked || !Number.isFinite(availableAt)) return;
    clearTimeout(availabilityTimer);
    const delay = availableAt - Date.now();
    if (delay > 0) {
      availabilityTimer = setTimeout(updateAvailability, Math.min(delay, 2147483647));
      return;
    }
    submissionBlocked = false;
    guidance.textContent = '振り返りの承認を依頼できます。';
    reviewButton.removeAttribute('aria-describedby');
    updateButtons();
  }
  updateAvailability();
  // Another staff member can decide a date change while this tab is open.
  // Never reload over edits to the reflection, an execution record or another form.
  document.addEventListener('input', event => {
    if (!form.contains(event.target)) otherInput = true;
  });
  async function checkDate() {
    if (checkingDate || leaving || submitting || document.hidden || dateChanged) return;
    checkingDate = true;
    try {
      const response = await fetch(form.getAttribute('action') + '/date', { cache: 'no-store', credentials: 'same-origin' });
      if (!response.ok || response.redirected) return;
      const current = await response.json();
      if (leaving || submitting) return;
      const moved = current.archived || (current.target_date || '') !== form.elements.expected_target_date.value;
      if (!refreshNeeded && !moved && String(current.pending_change || '') === form.dataset.pendingChange) return;
      if (!otherInput && body.value === saved) {
        location.reload();
        return;
      }
      clearTimeout(availabilityTimer);
      refreshNeeded = true;
      submissionBlocked = true;
      dateChanged = moved;
      if (moved) clearTimeout(timer);
      updateButtons();
      const notice = guidance || document.getElementById('reflection-date-update') || document.createElement('p');
      if (!notice.isConnected) {
        notice.id = 'reflection-date-update';
        notice.className = 'daily-reflection-date-guidance no-print';
        notice.setAttribute('role', 'alert');
        form.before(notice);
      }
      const link = document.createElement('a');
      link.href = '/plans/documents/' + form.dataset.documentId + '#daily-reflection-heading';
      link.target = '_blank';
      link.rel = 'noopener';
      link.className = 'text-link';
      link.textContent = '最新の日案を別タブで開く';
      const message = current.archived ? 'この日案は取り消されました。'
        : moved ? '対象日が' + current.target_date + 'に変わりました。この画面では保存できません。'
        : '日付変更の状況が変わりました。';
      notice.replaceChildren(message + '入力中の内容はこの画面に残しています。', link);
    } catch {
      // Offline or logged out. The server rechecks the date on every save and submission.
    } finally {
      checkingDate = false;
    }
  }
  window.addEventListener('focus', checkDate);
  // Remember coordinates only. The draft itself always comes from the server.
  const positionKey = 'daily-reflection-position';
  function position() {
    return {
      documentId: form.dataset.documentId, date: form.elements.expected_target_date.value,
      top: body.getBoundingClientRect().top, inner: body.scrollTop,
      start: body.selectionStart, end: body.selectionEnd, direction: body.selectionDirection,
    };
  }
  let lastEdit;
  body.addEventListener('blur', () => { lastEdit = position(); });
  function rememberPosition(place) {
    place.version = version.value;
    place.at = Date.now();
    history.replaceState({ ...history.state, dailyReflection: place }, '');
    try { sessionStorage.setItem(positionKey, JSON.stringify(place)); } catch { /* Browser Back still works. */ }
  }
  window.addEventListener('pageshow', event => {
    leaving = false;
    if (event.persisted) checkDate();
    let place = history.state?.dailyReflection;
    try {
      const pending = JSON.parse(sessionStorage.getItem(positionKey));
      if (pending?.documentId === form.dataset.documentId) {
        if (!place && location.hash === '#daily-reflection-heading' &&
            Date.now() - pending.at < 30 * 60 * 1000) place = pending;
        sessionStorage.removeItem(positionKey);
      }
    } catch { /* No tab storage. */ }
    if (history.state?.dailyReflection) {
      const state = { ...history.state };
      delete state.dailyReflection;
      history.replaceState(state, '');
    }
    if (!place || place.documentId !== form.dataset.documentId ||
        place.date !== form.elements.expected_target_date.value || place.version !== version.value) return;
    requestAnimationFrame(() => {
      const box = body.getBoundingClientRect();
      const header = Math.max(document.querySelector('.sb-viewbar')?.offsetHeight || 0,
        document.querySelector('header.sticky')?.offsetHeight || 0);
      const top = place.top >= header && place.top + box.height <= innerHeight
        ? place.top : Math.max(header, (innerHeight - box.height) / 2);
      body.focus({ preventScroll: true });
      body.setSelectionRange(place.start, place.end, place.direction);
      body.scrollTop = place.inner;
      window.scrollBy({ top: box.top - top, behavior: 'instant' });
    });
  });
  body.addEventListener('focus', checkDate);
  if (form.dataset.pendingChange) setInterval(checkDate, 30000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) { updateAvailability(); checkDate(); }
  });
  const report=(text,error=false)=>{status.textContent=text;status.setAttribute('role',error?'alert':'status');};
  async function save(){
    if (dateChanged) return;
    const text=body.value;
    const response=await fetch(`/plans/documents/${form.dataset.documentId}/reflections`,{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf-token]')?.content||''},
      body:JSON.stringify({expected_target_date:form.elements.expected_target_date?.value,
        entries:[{period:-1,version:Number(version.value),values:[text]}]})});
    if(response.redirected||!response.headers.get('content-type')?.includes('application/json'))throw new Error('ログイン状態を確認してください。入力内容は保持しています。');
    const data=await response.json();
    if(!response.ok){
      // Let an explicit save release the form before checking for a changed date.
      if(response.status===409) setTimeout(checkDate, 0);
      throw new Error(typeof data.detail==='string'?data.detail:'保存できませんでした。入力内容は保持しています。');
    }
    version.value=data['-1'].version;saved=text;report('振り返りの下書きを保存しました。');
    if (refreshNeeded) void checkDate();
  }
  function enqueue(){queue=queue.catch(()=>{}).then(save);return queue;}
  body.addEventListener('input',()=>{
    clearTimeout(timer);report('未保存の変更があります。');
    timer=setTimeout(()=>{if(!submitting&&!dateChanged)enqueue().catch(e=>report(e.message,true));},1200);
  });
  form.addEventListener('submit',async e=>{
    e.preventDefault();if(submitting||dateChanged)return;submitting=true;clearTimeout(timer);
    const review=e.submitter?.value==='submit';
    if(review&&submissionBlocked){submitting=false;return;}
    if(review&&!body.value.trim()){report('振り返りを入力してください。',true);submitting=false;return;}
    const place = document.activeElement === body || !lastEdit ? position() : lastEdit;
    updateButtons();body.readOnly=true;
    try {
      await enqueue();
      if (review) {
        rememberPosition(place);
        leaving = true;
        location.assign(`/plans/documents/${form.dataset.documentId}/reflections/-1/confirm`);
      }
    }
    catch(error){report(error.message,true);}
    finally{body.readOnly=false;submitting=false;updateButtons();if(refreshNeeded)void checkDate();}
  });
  window.addEventListener('beforeunload',e=>{if(!leaving&&body.value!==saved){e.preventDefault();e.returnValue='';}});
})();
