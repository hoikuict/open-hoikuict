(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const page = $('.attendance-checks-page');
  if (!page) return;
  const filters = $('.compact-toolbar', page);
  const rosterLink = $('[data-roster-link]', page);
  const dialog = $('#verification-dialog');
  const reason = $('#verification-reason');
  const error = $('#checks-navigation-error');
  const fields = ['date', 'layout', 'filter', 'classroom_id'];
  const drafts = new Map();
  const board = () => $('#attendance-checks-board');
  const getRow = id => document.getElementById('attendance-check-row-' + id);
  const actor = board().dataset.staff;
  const keys = root => $$('.check-open[aria-expanded=true]', root)
    .map(button => button.closest('.check-row').dataset.checkChild);
  const linkClick = e => !e.defaultPrevented && e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey);
  const current = () => history.state?.checks;
  let pending = null, saving = false, getting = null, retry = null, editPosition = null;
  history.scrollRestoration = 'manual';

  function show(box, message, invalid = false) {
    box.setAttribute('role', invalid ? 'alert' : 'status');
    box.textContent = message || '';
    box.hidden = !message;
  }
  function visible(element) {
    const rect = element.getBoundingClientRect();
    if (rect.top < 96 || rect.bottom > innerHeight - 12) element.scrollIntoView({block:'center'});
  }
  function openRow(row, open) {
    const button = $('.check-open', row);
    document.getElementById(button.getAttribute('aria-controls')).classList.toggle('hidden', !open);
    button.setAttribute('aria-expanded', String(open));
    button.textContent = open ? '閉じる' : '詳細';
  }

  // Never include text, contact status or correction reasons in URLs, history
  // snapshots or browser storage. A revocation belongs to one specific receipt.
  function draftKey(form) {
    return [form.elements.date.value, form.closest('.check-row').dataset.checkChild,
            form.dataset.contact, form.elements.confirmation_id?.value].join('/');
  }
  function track(form) {
    const {note, status, method} = form.elements;
    if (note.value || status?.value || (method && method.value !== 'phone')) {
      drafts.set(draftKey(form), {note:note.value, status:status?.value, method:method?.value});
    } else drafts.delete(draftKey(form));
    const row = form.closest('.check-row');
    $('[data-check-draft]', row).hidden = !$$('[data-contact]', row).some(f => drafts.has(draftKey(f)));
  }
  function edited(event) {
    const form = event.target.closest('[data-contact]');
    if (!form) return;
    event.target.removeAttribute('aria-invalid');
    show($('[data-contact-result]', form.parentElement), '');
    track(form);
    // Capture the input before the user scrolls up to the roster link. Keep
    // keystrokes out of history and commit only this geometry on navigation.
    const input = event.target;
    // Text change can fire on blur after scrolling away to the link.
    if (event.type === 'change' && input.name === 'note') return;
    editPosition = {
      id:form.closest('.check-row').dataset.checkChild, contact:form.dataset.contact,
      field:input.name, top:input.getBoundingClientRect().top, width:innerWidth, height:innerHeight
    };
  }
  page.addEventListener('input', edited);
  page.addEventListener('change', edited);

  function sync(open) {
    editPosition = null;
    const params = new URLSearchParams(board().dataset.conditions);
    for (const field of fields) filters.elements[field].value = params.get(field);
    rosterLink.href = '/attendance-checks/roster?date=' + params.get('date');
    for (const id of open) if (getRow(id)) openRow(getRow(id), true);
    for (const form of $$('[data-contact]', page)) {
      const values = drafts.get(draftKey(form));
      if (!values) continue;
      for (const field of Object.keys(values)) {
        if (values[field] !== undefined) form.elements[field].value = values[field];
      }
      $('[data-check-draft]', form.closest('.check-row')).hidden = false;
    }
    show($('#verification-inline-error'), '');
  }
  function ready(form) {
    if (getting || saving || retry || page.hidden) return false;
    const params = new URLSearchParams(board().dataset.conditions);
    if (fields.every(key => params.get(key) === filters.elements[key].value &&
        (!form || form.elements[key].value === params.get(key)))) return true;
    show($('#verification-inline-error'), '条件が変更されています。「表示」を押してから操作してください。', true);
    filters.scrollIntoView({block:'center'});
    return false;
  }

  // Position only. On Back/Forward always refresh the records from the server.
  function remember(element) {
    if (page.hidden || getting || retry) return;
    const row = element?.closest('.check-row');
    const anchor = row ? {
      id:row.dataset.checkChild, top:row.getBoundingClientRect().top,
      width:innerWidth, height:innerHeight
    } : editPosition || current()?.anchor;
    if (row) editPosition = null;
    const checks = {query:board().dataset.conditions, open:keys(page), y:scrollY, anchor};
    history.replaceState({checks}, '');
  }
  function relocate(state) {
    const a = state.anchor, row = a && getRow(a.id);
    if (!row) { window.scrollTo(0, state.y || 0); return; }
    const field = a.field && $$('[data-contact]', row)
      .find(form => form.dataset.contact === a.contact)?.elements.namedItem(a.field);
    if (a.field && !field) {
      row.scrollIntoView({block:'start'});
    } else if (a.width === innerWidth && a.height === innerHeight) {
      const target = field || row;
      window.scrollBy(0, target.getBoundingClientRect().top - a.top);
      if (field) visible(field);
    } else {
      (field || row).scrollIntoView({block:field ? 'center' : 'start'});
    }
  }
  async function request(url, options, open) {
    const headers = {'HX-Request':'true', 'X-Checks-Open':open.join(',')};
    if (options.method === 'POST') {
      headers['X-CSRF-Token'] = $('meta[name=csrf-token]')?.content || '';
    }
    const response = await fetch(url, {...options, headers, cache:'no-store', mode:'same-origin', redirect:'error'});
    if (!response.ok) {
      const message = response.headers.get('content-type')?.includes('application/json')
        ? (await response.json()).detail : null;
      throw new Error(typeof message === 'string' ? message : '処理できませんでした。ログイン状態と入力内容を確認してください。');
    }
    const parsed = new DOMParser().parseFromString(await response.text(), 'text/html');
    const target = $('#attendance-checks-board, #checks-roster', parsed);
    if (!target || target.dataset.staff !== actor) throw new Error('表示を更新できません。ログイン状態を確認してください。');
    return target;
  }
  function busy() {
    page.inert = !!(getting || saving);
    const names = $('#checks-roster');
    if (names) names.inert = !!(getting || saving);
    for (const control of $$('button', dialog)) control.disabled = saving;
  }
  async function navigate(state, push) {
    getting?.abort();
    const controller = getting = new AbortController();
    retry = null;
    error.hidden = true;
    busy();
    const url = state.roster ? '/attendance-checks/roster?' + state.roster : '/attendance-checks/?' + state.query;
    try {
      const next = await request(url, {signal:controller.signal}, state.open);
      if (controller.signal.aborted) return;
      if (state.roster ? next.id !== 'checks-roster' : next.dataset.conditions !== state.query) {
        throw new Error('条件が一致しません。');
      }
      $('#checks-roster')?.remove();
      page.hidden = !!state.roster;
      if (state.roster) {
        page.after(next);
        $('[data-checks-return]', next).href = '/attendance-checks/?' + state.query;
      } else {
        board().replaceWith(next);
        sync(state.open);
      }
      if (push) history.pushState({checks:state}, '', url);
      document.title = state.roster ? '子どもの名前一覧 | open-hoikuict' : '出欠確認 | open-hoikuict';
      if (state.roster) window.scrollTo(0, 0);
      else relocate(state);
    } catch (ex) {
      if (controller.signal.aborted) return;
      retry = () => navigate(state, push);
      show(error, '一覧を更新できませんでした。条件とログイン状態を確認してください。 ', true);
      const button = document.createElement('button');
      button.textContent = '再試行';
      button.onclick = retry;
      error.append(button);
      error.scrollIntoView({block:'center'});
    } finally {
      if (getting === controller) { getting = null; busy(); }
    }
  }
  filters.addEventListener('submit', event => {
    event.preventDefault();
    if (saving || getting) return;
    remember();
    // Retire any old HTMX snapshots left by a previous version.
    try { localStorage.removeItem('htmx-history-cache'); } catch { /* disabled */ }
    navigate({query:new URLSearchParams(new FormData(filters)).toString(), open:[]}, true);
  });
  rosterLink.addEventListener('click', event => {
    if (!linkClick(event)) return;
    event.preventDefault();
    if (!ready()) return;
    remember();
    const params = new URLSearchParams({date:filters.elements.date.value, classroom_id:filters.elements.classroom_id.value});
    navigate({...current(), roster:params.toString(), rosterDepth:1}, true);
  });
  document.addEventListener('submit', event => {
    if (!event.target.matches('#checks-roster form')) return;
    event.preventDefault();
    if (getting || saving) return;
    navigate({...current(), roster:new URLSearchParams(new FormData(event.target)).toString(),
      rosterDepth:current().rosterDepth + 1}, true);
  });
  document.addEventListener('click', event => {
    const link = event.target.closest('[data-checks-return], #checks-roster [data-detail-link=checks]');
    if (!link || !linkClick(event)) return;
    event.preventDefault();
    if (getting || saving) return;
    let next = {...current(), roster:null, rosterDepth:0};
    if (link.dataset.detailLink === 'checks') {
      $('#roster-detail').close();
      const date = new URL(link.href).searchParams.get('date');
      const id = link.hash.slice('#attendance-check-row-'.length);
      if (date !== board().dataset.targetDate || !getRow(id)) {
        const params = new URLSearchParams({date, layout:'flat', filter:'all', classroom_id:''});
        next = {query:params.toString(), open:[]};
      }
      next.anchor = {id};
    }
    navigate(next, true);
  });
  window.addEventListener('popstate', () => {
    const state = current();
    if (!state) return;
    dialog.close();
    $('#roster-detail')?.close();
    pending = null;
    navigate(state, false);
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted && current()) navigate(current(), false);
  });
  async function save(form, fromDialog = false) {
    if (!ready(form)) return;
    const row = form.closest('.check-row');
    const id = row.dataset.checkChild;
    const contact = form.dataset.contact;
    const data = new FormData(form);
    const feedback = contact ? '[data-contact-result]' : '[data-check-result]';
    const action = contact ? '[data-contact=received] button' : '[data-status-key="' + data.get('status') + '"]';
    const anchor = $(action, row);
    const top = anchor.getBoundingClientRect().top;
    if (contact) {
      track(form);
      if (!data.get('note').trim()) {
        const input = form.elements.note;
        input.setAttribute('aria-invalid','true');
        show($(feedback, row), contact === 'revoked' ? '取消理由を入力してください。' : '連絡内容を入力してください。', true);
        input.focus({preventScroll:true});
        input.scrollIntoView({block:'center'});
        return;
      }
    } else if (fromDialog) {
      if (!reason.value.trim()) {
        show($('#verification-error'), '訂正理由を入力してください。', true);
        reason.focus();
        return;
      }
      data.set('reason',reason.value.trim());
      data.set('notify_parent',String($('#verification-notify').checked));
    }
    const open = keys(page);
    const query = board().dataset.conditions;
    saving = true;
    busy();
    try {
      // Revocations carry an input named "action" that shadows form.action.
      const next = await request(form.getAttribute('action'), {method:'POST', body:data}, open);
      if (next.dataset.conditions !== query) throw new Error('記録後の表示条件を確認できませんでした。');
      if (contact) drafts.delete(draftKey(form));
      if (getting || current()?.query !== query || page.hidden) return;
      const notice = $(':scope > [role=status]', next);
      const message = notice?.textContent.trim();
      const updated = next.querySelector('#' + row.id);
      if (updated) notice?.remove();
      board().replaceWith(next);
      sync(open);
      dialog.close();
      pending = null;
      page.inert = false;
      if (updated) {
        const button = $(action, updated);
        if (button) {
          window.scrollBy(0, button.getBoundingClientRect().top - top);
          button.focus({preventScroll:true});
        }
        const result = $(feedback, updated);
        if (result && message) {
          show(result, message);
          visible(result);
        }
        remember(updated);
      } else remember();
    } catch (ex) {
      if (getting || !row.isConnected || page.hidden) return;
      const box = fromDialog ? $('#verification-error') : $(feedback, row);
      show(box, ex instanceof TypeError ? '通信が中断されました。再送前に記録結果を確認してください。' : ex.message, true);
      visible(box);
    } finally {
      saving = false;
      busy();
    }
  }

  page.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || getting || saving) return;
    const row = button.closest('.check-row');
    if (button.matches('.check-open')) {
      const open = button.getAttribute('aria-expanded') !== 'true';
      openRow(row, open);
      remember(button);
      if (!open && $('[data-check-pinned]',row)) navigate(current(),false);
      return;
    }
    if (!button.dataset.statusKey || button.getAttribute('aria-pressed') === 'true' || !ready(button.form)) return;
    if (button.dataset.requiresReason !== 'true') { save(button.form); return; }
    pending = button.form;
    $('#verification-confirm').reset();
    $('#verification-title').textContent = button.dataset.childName + '：' + button.textContent.trim();
    reason.required = true;
    $('#verification-required').textContent = '（必須）';
    $('#verification-notify-label').hidden = button.dataset.statusKey !== 'unknown';
    show($('#verification-error'), '');
    dialog.showModal();
    reason.focus();
  });
  page.addEventListener('submit', event => {
    if (!event.target.matches('[data-contact], [data-verification-form]')) return;
    event.preventDefault();
    if (event.target.matches('[data-contact]')) save(event.target);
  });
  $('#verification-confirm').addEventListener('submit', event => {
    event.preventDefault();
    if (pending?.isConnected) save(pending,true);
  });
  for (const preset of $$('[data-reason-preset]')) preset.addEventListener('click', () => {
    reason.value = preset.dataset.reasonPreset;
    reason.focus();
  });
  dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
  dialog.addEventListener('close', () => { pending = null; });
  filters.elements.date.required = true;
  const previous = current();
  if (previous && previous.query === board().dataset.conditions) {
    sync(previous.open);
    if (previous.open.some(id => !getRow(id))) navigate(previous, false);
    else requestAnimationFrame(() => relocate(previous));
  } else {
    sync([]);
    remember();
  }
})();
