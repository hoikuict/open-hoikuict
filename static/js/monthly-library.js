(() => {
  'use strict';
  const root = document.getElementById('drive-monthly-plan');
  if (!root) return;
  const q = s => root.querySelector(s), all = s => [...root.querySelectorAll(s)];
  const clone = value => structuredClone(value);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
  const boot = JSON.parse(document.getElementById('monthly-library-boot').textContent);
  const cache = new Map();
  const scopeKey = c => `${c.classroom_id}/${c.target_month}/${c.age}`;
  const contents = c => JSON.stringify({fields:c.sheet.fields, owner:c.owner_name});
  function entry(context) {
    return {context, saved:clone(context), undo:[], saveFeedback:null, reviewFeedback:null, child:context.sheet.children[0]?.ref || '',
      field:context.sheet.children[0] ? `${context.sheet.children[0].ref}:life` : 'common:goal', page:0};
  }
  let current = entry(boot);
  cache.set(scopeKey(boot), current);
  let before = null, showHistory = false, mode = 'original', keyword = '', saving = false, switching = false, reviewing = false, reviewSubmitting = false;
  let searchSequence = 0, historySequence = 0, searchTimer, candidateRows = [], searchController;
  let historyData = null, candidateTarget = null;
  const aiCandidates = new Map();
  let aiJob = null;
  const aiKey = () => `${scopeKey(ctx())}/${current.field}`;
  const originKey = o => o.kind==='ai' ? `ai/${o.candidate_id}` : `${o.source_key}/${o.phrase_id}`;
  const ctx = () => current.context, individual = () => ctx().age < 3;
  const fields = () => ctx().sheet.fields;
  const dirty = item => contents(item.context) !== contents(item.saved);
  const editable = () => ctx().editable && !reviewSubmitting;
  const body = key => fields()[key]?.body || '';
  const label = key => ctx().definitions[key]?.label || '';
  const childName = ref => ctx().sheet.children.find(c => c.ref === ref)?.name || '';
  const selectedCell = () => all('[data-cell]').find(el => el.dataset.cell === current.field);
  const library = q('.library'), presence = q('#editing-presence');
  const searchToggle = q('#search-toggle'), presenceToggle = q('#presence-toggle');
  const editor = !!searchToggle;
  const childOf = key => key.startsWith('child:') ? key.split(':').slice(0,2).join(':') : '';
  const hasChild = ref => ctx().sheet.children.some(child=>child.ref===ref);
  let overlayMode = false, openTool = null;
  const announce = (text, error = false) => { q('#message').textContent = text; q('#message').dataset.error = String(error); };
  const params = extra => new URLSearchParams({classroom_id:ctx().classroom_id,
    target_month:ctx().target_month, age:ctx().age,
    ...(ctx().document_id ? {document_id:ctx().document_id} : {}), ...extra});

  async function api(path, options = {}) {
    const response = await fetch(`/plans/monthly-library/${path}`, {credentials:'same-origin',
      ...options, headers:{...options.headers, 'Accept':'application/json'}});
    if (response.redirected) throw new Error('職員のログインを確認してください。入力内容は保持しています。');
    let data;
    try { data = await response.json(); } catch { throw new Error('応答を読み込めません。入力内容は保持しています。'); }
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '入力内容を確認してください。保存は完了していません。');
    return data;
  }
  function remember(snapshot) {
    current.undo.push(snapshot || {fields:clone(fields()), owner:ctx().owner_name});
    if (current.undo.length > 30) current.undo.shift();
  }
  function commitEdit() {
    if (before && JSON.stringify(before) !== JSON.stringify({fields:fields(), owner:ctx().owner_name})) remember(before);
    before = null;
    status();
  }
  function status() {
    q('#undo').disabled = !editable() || !current.undo.length;
    q('#save').hidden = false;
    q('#save').disabled = saving || reviewing || !editable();
    const review=q('#request-review');
    if(review){review.disabled=reviewing || saving || !editable();review.textContent=reviewing?'依頼中…':'レビュー依頼';}
    q('#save').textContent = !editable() ? '閲覧のみ' : saving ? '保存中…' : '下書きを保存';
    q('#permission-banner').textContent = ctx().edit_reason || (!editable() ? '閲覧中です。修正は月案の編集画面から行います。' : '');
    q('.export-note').textContent = '対象の月・年齢の全園児を出力。' + (editable() ? '保存前の入力も含みます。' : '保存済みの内容を出力します。');
    q('#revert').hidden = !editable() || !dirty(current);
    q('#save-state').textContent = dirty(current) ? '未保存の変更があります' : ctx().document_id ? '保存済み' : '未保存';
    q('#count').textContent = `${Object.entries(fields()).filter(([key,f]) => ctx().definitions[key] && f.body?.trim()).length}欄に入力済み`;
    q('#document-status').textContent = ctx().status;
    q('#document-link').hidden = !editor || !ctx().document_id;
    q('#document-link').href = `/plans/documents/${ctx().document_id}#from-monthly`;
    renderSaveFeedback();renderReviewFeedback();
  }
  function renderSaveFeedback() {
    const box=q('#monthly-save-feedback'), feedback=current.saveFeedback;
    const owner=q('[data-owner]');
    const missing=feedback?.kind==='owner' && !ctx().owner_name.trim();
    if(owner) {
      owner.setAttribute('aria-invalid',String(missing));
      if(missing)owner.setAttribute('aria-describedby','monthly-save-feedback');
      else owner.removeAttribute('aria-describedby');
    }
    box.hidden=!feedback || !editable();
    if(box.hidden)return;
    const error=feedback.kind==='error' || missing;
    box.dataset.error=String(error);box.setAttribute('role',error?'alert':'status');
    const html=missing ? '<strong>まだ保存できません（確認が必要な項目 1件）</strong><ul><li><a href="#monthly-owner">担任名を入力してください。</a></li></ul>'
      : feedback.kind==='owner' ? '入力がそろいました。もう一度「下書きを保存」を押してください。'
      : '<strong>保存を完了できませんでした</strong><p>'+esc(feedback.message)+'</p>';
    if(box.innerHTML!==html)box.innerHTML=html;
  }
  function showSaveFeedback(feedback) {
    current.saveFeedback=feedback;renderSaveFeedback();
    const box=q('#monthly-save-feedback');
    box.focus({preventScroll:true});q('.actions').scrollIntoView({block:'center'});
  }
  q('#monthly-save-feedback').addEventListener('click',event=>{
    if(!event.target.closest('a'))return;
    event.preventDefault();const owner=q('[data-owner]');
    owner?.scrollIntoView({block:'center'});owner?.focus({preventScroll:true});
  });
  const reviewUI=window.MonthlyReview;
  function renderReviewFeedback() {
    const box=q('#monthly-review-feedback');if(!box)return;
    const feedback=current.reviewFeedback;
    box.hidden=!feedback || !ctx().editable;
    const items=feedback?.kind==='missing' ? reviewUI.missing(ctx()) : [];
    const keys=new Set(items.map(item=>item.key));
    all('[data-cell],[data-owner]').forEach(el=>{
      const key=el.dataset.cell || '@owner', invalid=keys.has(key);
      el.classList.toggle('review-missing',invalid);
      if(invalid){el.setAttribute('aria-invalid','true');el.setAttribute('aria-describedby','monthly-review-feedback');}
      else if(el.getAttribute('aria-describedby')==='monthly-review-feedback'){el.removeAttribute('aria-describedby');el.removeAttribute('aria-invalid');}
    });
    if(box.hidden)return;
    if(feedback.kind==='missing')reviewUI.renderMissing(box,items);
    else reviewUI.message(box,'レビュー依頼を完了できませんでした',feedback.message);
  }
  function showReviewFeedback(feedback) {
    current.reviewFeedback=feedback;renderReviewFeedback();
    q('#monthly-review-feedback').focus({preventScroll:true});q('.actions').scrollIntoView({block:'center'});
  }
  function focusReviewField(key) {
    if(key!=='@owner' && !Object.hasOwn(ctx().definitions,key)){
      clearTarget();render();q('#monthly-selection-warning').scrollIntoView({block:'center'});return;
    }
    if(key.startsWith('child:'))selectChild(key.split(':').slice(0,2).join(':'));
    if(key!=='@owner'){current.field=key;highlight();panel();}
    renderReviewFeedback();
    const target=key==='@owner' ? q('[data-owner]') : selectedCell();
    target?.scrollIntoView({block:'center'});target?.focus({preventScroll:true});
  }
  q('#monthly-review-feedback')?.addEventListener('click',event=>{
    const link=event.target.closest('[data-review-field]');if(!link)return;
    event.preventDefault();focusReviewField(link.dataset.reviewField);
  });
  async function requestReview() {
    if(reviewing || saving || !editable())return;
    commitEdit();current.saveFeedback=null;
    if(reviewUI.missing(ctx()).length){showReviewFeedback({kind:'missing'});return;}
    current.reviewFeedback=null;reviewing=true;status();
    try {
      const saved=await save();if(!saved)return;
      if(dirty(current)) {
        showReviewFeedback({kind:'error',message:'下書きは保存しましたが、保存中に追加された入力はまだ未保存です。内容を確認し、もう一度「レビュー依頼」を押してください。'});return;
      }
      if(reviewUI.missing(ctx()).length){showReviewFeedback({kind:'missing'});return;}
      // Keep the revision being submitted stable; typing during the draft save remains supported.
      reviewSubmitting=true;
      all('[data-cell],[data-owner]').forEach(el=>el.readOnly=true);
      status();
      await reviewUI.request(saved.document_id,'in_review',saved.lock_version);
      ctx().editable=false;ctx().status='レビュー待ち';reviewing=false;
      reviewUI.openDetail(saved.document_id);
    } catch(error) {
      if(error.detail?.kind==='monthly_review_incomplete') {
        if(error.detail.latest)adoptMerged(current,error.detail.latest,current.saved);
        showReviewFeedback({kind:'missing'});
      } else showReviewFeedback({kind:'error',message:'下書きは保存しましたが、レビュー依頼の完了を確認できませんでした。'+(error instanceof TypeError ? '通信状態を確認し、承認・文書情報で依頼の状態を確認してください。' : error.message)});
    } finally {
      reviewing=false;reviewSubmitting=false;
      all('[data-cell],[data-owner]').forEach(el=>el.readOnly=!editable());
      status();
    }
  }
  function autosize(el) { el.style.height = 'auto'; el.style.height = `${Math.max(el.scrollHeight, parseFloat(getComputedStyle(el).minHeight) || 0)}px`; }
  function cell(key) {
    const target = key.startsWith('child:') ? childName(key.split(':').slice(0,2).join(':')) : ctx().classroom_name;
    return `<textarea rows="1" class="cell" data-cell="${esc(key)}" aria-label="${esc(target+' / '+label(key))}" data-active="${key === current.field}" ${editable() ? '' : 'readonly'} autocomplete="off" spellcheck="false">${esc(body(key))}</textarea>`;
  }
  function common(keys) { return `<table class="common" aria-label="クラス共通欄"><thead><tr>${keys.map(k=>`<th>${esc(label(k))}</th>`).join('')}</tr></thead><tbody><tr>${keys.map(k=>`<td>${cell(k)}</td>`).join('')}</tr></tbody></table>`; }
  const monthLabel = () => `${ctx().target_month.slice(0,4)}年${Number(ctx().target_month.slice(5))}月`;
  function head() {
    const owner = `<textarea id="monthly-owner" class="meta" data-owner aria-label="担任名" autocomplete="off" rows="1" maxlength="100" ${editable() ? '' : 'readonly'}>${esc(ctx().owner_name)}</textarea>`;
    return `<table class="head" aria-label="基本情報"><tbody><tr><td rowspan="2" class="title" style="width:30%"><small>${esc(monthLabel())}</small>${individual() ? '乳児指導計画' : '月 指導計画'}</td><th>クラス</th><th>担任</th><th>園長印</th><th>主任印</th>${individual()?'<th>行事</th>':''}</tr><tr><td>${esc(ctx().classroom_name)}</td><td>${owner}</td><td></td><td></td>${individual()?`<td>${cell('common:events')}</td>`:''}</tr></tbody></table>`;
  }
  function personalHead(first) { return `<colgroup><col style="width:12%"><col style="width:23%"><col style="width:21%"><col style="width:22%"><col style="width:22%"></colgroup><thead><tr><th rowspan="2">${first}</th><th colspan="2">個人別保育計画</th><th rowspan="2">環境構成・<br>援助活動</th><th rowspan="2">評価・反省</th></tr><tr><th>生活・健康<small>食事・睡眠・排泄・清潔</small></th><th>あそび<small>あそび・ことば</small></th></tr></thead>`; }
  function pages() {
    const total = ctx().sheet.children.length, sizes = [], pattern = ctx().age === 0 ? [6] : ctx().age === 1 ? [7,8] : [7,8,7];
    let left = total, index = 0;
    while (left > 0) { const size = Math.min(left, pattern[index % pattern.length]); sizes.push(size); left -= size; index++; }
    return sizes.length ? sizes : [0];
  }
  function pageFor(ref) {
    const index = ctx().sheet.children.findIndex(c=>c.ref === ref);
    let n = 0;
    for (const [page,size] of pages().entries()) { n += size; if (index < n) return page; }
    return 0;
  }
  function roster() {
    const start = pages().slice(0,current.page).reduce((a,b)=>a+b,0);
    const children = ctx().sheet.children.slice(start,start+pages()[current.page]);
    return `<table class="roster" aria-label="個人別保育計画">${personalHead('名前')}<tbody>${children.map(c=>{
      const [y,m] = ctx().target_month.split('-').map(Number), birthday = c.birth_date.split('-').map(Number);
      const months = (y-birthday[0])*12 + m-birthday[1] - (birthday[2]>1 ? 1 : 0);
      return `<tr data-child-row="${esc(c.ref)}"><th class="name"><button type="button" data-child="${esc(c.ref)}">${esc(c.name)}<small>${Math.floor(Math.max(0,months)/12)}歳${Math.max(0,months)%12}か月</small></button></th>${ctx().personal.map(([k])=>`<td>${cell(c.ref+':'+k)}</td>`).join('')}</tr>`;
    }).join('') || '<tr><td colspan="5">このクラス・対象月に該当する園児がいません。</td></tr>'}</tbody></table>`;
  }
  function group() {
    const cols = ctx().columns;
    const rows = ctx().domains.map(([domain,title],i)=>`<tr>${i===0?'<th>養護</th>':i===1?'<th rowspan="5">教育</th>':''}<th>${esc(title)}</th>${cols.map(([col])=>`<td>${cell('group:'+domain+':'+col)}</td>`).join('')}</tr>`).join('');
    const [year,month] = ctx().target_month.split('-').map(Number), days = new Date(year,month,0).getDate();
    return `<div class="group-layout"><div class="group-main">${head()}${common(['common:goal','common:home'])}<table class="group-grid" aria-label="養護・教育・食育"><colgroup><col style="width:5%"><col style="width:9%">${cols.map(()=>'<col style="width:21.5%">').join('')}</colgroup><thead><tr><th colspan="2"></th>${cols.map(([,title])=>`<th>${esc(title)}</th>`).join('')}</tr></thead><tbody>${rows}<tr><th colspan="2">食育</th><td colspan="4">${cell('group:food')}</td></tr></tbody></table>${common(['common:review'])}</div><table class="calendar" aria-label="行事・活動"><colgroup><col style="width:20px"><col style="width:20px"><col></colgroup><thead><tr><th>日</th><th>曜日</th><th>行事・活動</th></tr></thead><tbody>${Array.from({length:days},(_,i)=>{const day=i+1,week=new Date(year,month-1,day).getDay();return `<tr><td>${day}</td><td>${'日月火水木金土'[week]}</td><td>${cell('event:'+day)}</td></tr>`;}).join('')}</tbody></table></div>`;
  }
  function highlight() {
    all('[data-cell]').forEach(el=>el.dataset.active=String(el.dataset.cell===current.field));
    all('[data-child]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.child===current.child)));
    all('[data-past-field]').forEach(el=>el.dataset.active=String(current.field===`${current.child}:${el.dataset.pastField}`));
  }
  function sizeSheetFields() { all('textarea.cell, textarea[data-owner]').forEach(autosize); }
  function paper() {
    if (searchToggle?.disabled) setOwnerTarget(false);
    q('#form').innerHTML = individual() ? head()+common(['common:goal','common:home','common:review'])+'<section id="past-plans" class="past-plans" hidden></section><div id="current-month" class="current-month" hidden></div>'+roster() : group();
    q('#template').textContent = '様式：'+ctx().template[1];
    q('#template').href = 'https://docs.google.com/spreadsheets/d/'+ctx().template[2]+'/edit';
    sizeSheetFields();
    renderHistory(); highlight();renderReviewFeedback();renderWithdrawn();
  }
  function renderWithdrawn() {
    const box=q('#monthly-withdrawn');if(!box)return;
    const children=ctx().sheet.withdrawn_children || [], expanded=box.querySelector('details')?.open;
    box.hidden=!children.length;
    if(!children.length){box.replaceChildren();return;}
    box.innerHTML=`<p>退園した月を過ぎた園児 ${children.length}名は、今月の入力・レビューの確認対象から外しています。</p>
      <details ${expanded?'open':''}><summary>対象外の園児と保持した文章を確認する</summary>
      <p>入力済みの文章は保持しています。この欄は閲覧用です。通常の月案の出力には含めません。</p>
      ${children.map(child=>`<article><h4>${esc(child.name)} ／ 退園日 ${esc(child.withdrawal_date)}</h4><dl>
        ${ctx().personal.map(([suffix,title])=>`<dt>${esc(title)}</dt><dd>${esc(body(child.ref+':'+suffix)||'（未入力）')}</dd>`).join('')}
      </dl></article>`).join('')}</details>`;
  }
  function clearTarget() {
    current.child=''; current.field=''; current.position=null;
    showHistory=false; historyData=null; historySequence++;
  }
  function pickers() {
    // Recompute the page by stable ID. A removed child must never turn into the first child.
    const ref=childOf(current.field) || current.child;
    if ((ref && !hasChild(ref)) || !Object.hasOwn(ctx().definitions,current.field)) clearTarget();
    else if(ref) {current.child=ref;current.page=pageFor(ref);}
    current.page=Math.min(current.page,pages().length-1);
    q('#classroom').value=ctx().classroom_id; q('#month').value=ctx().target_month; q('#age').value=ctx().age;
    q('#scope').textContent=individual()?'個人別の様式':'集団の様式';
    q('#child-wrap').hidden=!individual();
    q('#child').innerHTML=(!current.child?'<option value="" disabled>園児を選択</option>':'')+
      ctx().sheet.children.map(c=>`<option value="${esc(c.ref)}">${esc(c.name)}</option>`).join('');
    q('#child').value=current.child;
    q('#page').innerHTML=pages().map((_,i)=>`<option value="${i}">${i+1} / ${pages().length}ページ</option>`).join('');
    q('#page').value=current.page;
  }
  function originHtml(o) {
    if(o.kind==='ai')return `<p>AI提案 · ${esc(o.model)}<br>${esc(o.created_at)}<br>${esc(o.age)}歳児 ${esc(o.month)}月 / ${esc(o.item)}<br>年齢・月・対象欄から生成（参考原文なし）<br>${esc(o.text)}</p>`;
    return `<p>原文 · ${esc(o.year)}年 ${esc(o.age)}歳児 ${esc(o.month)}月<br>${esc(o.relative_path)} / ${esc(o.sheet)}<br>${esc(o.section)} / ${esc(o.ryoiki || '')} / ${esc(o.item)}<br>文例 ${o.phrase_id}・元セルID ${o.cell_id}<br>${esc(o.text)}</p>`;
  }
  function origins() { const origins=fields()[current.field]?.origins || []; q('#origins').hidden=!origins.length; q('#origin-list').innerHTML=origins.map(originHtml).join(''); }
  function candidateMarks() {
    all('[data-candidate]').forEach(b=>{
      const suggestion=candidateRows[Number(b.dataset.candidate)];
      if(!suggestion || candidateTarget!==aiKey())return;
      const used=body(current.field).includes(suggestion.text);
      b.classList.toggle('is-added',used); b.setAttribute('aria-disabled',String(used)); b.querySelector('.used').hidden=!used;
    });
  }
  function displayCandidates() {
    candidateTarget=aiKey();
    q('#candidates').innerHTML=candidateRows.map((row,i)=>`<button type="button" class="candidate" data-candidate="${i}">${esc(row.text)}<span class="used" hidden>✓ 反映済み</span></button>`).join('') || '<p class="no-results">該当する候補がありません。</p>';
    q('#candidate-count').textContent=`${candidateRows.length}件表示`;
    q('#candidate-source-list').innerHTML=candidateRows.map(originHtml).join(''); candidateMarks();
  }
  function aiPanel() {
    const enabled=ctx().ai?.enabled && editable() && !!ctx().definitions[current.field]?.section;
    q('#generate').disabled=!enabled || !!aiJob;
    q('#generate').textContent=aiCandidates.has(aiKey())?'候補を再生成':'候補を生成';
    q('#ai-info').textContent=ctx().ai?.enabled
      ? `実機のOllama（${ctx().ai.model}）で生成します。送る情報は年齢・月・対象欄のみです。園児名・入力本文・過去の個人記録・原文は送りません。提案内容を確認して選んでください。評価・反省は振り返りの観点を提案します。`
      : 'AI提案は未接続です。';
    const cached=aiCandidates.get(aiKey());
    q('#ai-progress').textContent=aiJob ? (aiJob.key===aiKey()
      ? '候補を生成中です。初回はモデルの読み込みに1〜2分かかることがあります。入力は続けられます。'
      : '別の欄の候補を生成中です。') : cached?.error || '';
    const words=keyword.normalize('NFKC').toLowerCase().trim().split(/\s+/).filter(Boolean);
    candidateRows=(cached?.items || []).filter(row=>words.every(word=>row.text.normalize('NFKC').toLowerCase().includes(word)));
    if(cached?.items?.length)displayCandidates();
    else q('#candidates').textContent=enabled?'「候補を生成」を押すと、この欄の提案を作成します。':'';
  }
  async function generateAI() {
    if(aiJob || !editable() || !ctx().ai?.enabled)return;
    const key=aiKey(), controller=new AbortController();
    const payload={classroom_id:ctx().classroom_id,target_month:ctx().target_month,
      age:ctx().age,field:current.field,document_id:ctx().document_id};
    aiJob={key,controller}; aiPanel();
    const timeout=setTimeout(()=>controller.abort(),160000);
    try {
      const token=document.querySelector('meta[name="csrf-token"]')?.content || '';
      const data=await api('generate',{method:'POST',signal:controller.signal,
        headers:{'Content-Type':'application/json','X-CSRF-Token':token},body:JSON.stringify(payload)});
      aiCandidates.set(key,{items:data.items});
    } catch(error) {
      const previous=aiCandidates.get(key)?.items || [];
      aiCandidates.set(key,{items:previous,error:error.name==='AbortError'
        ? 'AI生成が時間切れになりました。入力は保持されています。しばらくして再試行してください。' : error.message});
    } finally {
      clearTimeout(timeout); aiJob=null;
      // Results remain with the requested field, even after a scope/tab change.
      if(mode==='ai')search();
    }
  }
  async function search(more=false) {
    clearTimeout(searchTimer);
    const sequence=++searchSequence, target=aiKey();
    searchController?.abort(); searchController=new AbortController();
    q('#more').hidden=true;
    if (!more) { candidateTarget=null;candidateRows=[]; q('#candidate-count').textContent=''; q('#candidate-source-list').textContent=''; }
    all('[data-mode]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.mode===mode)));
    q('#ai-controls').hidden=mode!=='ai' || !editable() || !ctx().definitions[current.field]?.section;
    q('#candidates').removeAttribute('aria-busy');
    if(!current.field){q('#candidates').textContent='入力先を選び直してください。';return;}
    if (!editable()) { q('#candidates').innerHTML=`<p class="no-results">${esc(ctx().edit_reason || '閲覧中です。修正は月案の編集画面から行います。')}</p>`; return; }
    if (!ctx().definitions[current.field]?.section) { q('#candidates').innerHTML='<p class="no-results">この欄は直接入力してください。</p>'; return; }
    if (mode==='ai') { aiPanel(); return; }
    q('#candidates').setAttribute('aria-busy','true');
    if (!more) q('#candidates').innerHTML='<p class="no-results">文例を検索しています…</p>';
    try {
      const data=await api('candidates?'+params({field:current.field,keyword,offset:more?candidateRows.length:0}),{signal:searchController.signal});
      if(sequence!==searchSequence || target!==aiKey())return;
      candidateRows=more?candidateRows.concat(data.items):data.items;
      displayCandidates(); q('#more').hidden=!data.has_more;
    } catch(error) {
      if(sequence!==searchSequence || error.name==='AbortError')return;
      q('#candidates').innerHTML=`<p class="no-results">${esc(error.message)}</p>`;
    } finally { if(sequence===searchSequence)q('#candidates').removeAttribute('aria-busy'); }
  }
  function panel(load=true) {
    q('#monthly-selection-warning').hidden=!!current.field;
    q('#target').textContent=!current.field?'入力先を選択':childOf(current.field)?childName(current.child):ctx().classroom_name+'・クラス共通';
    q('#field-label').textContent=label(current.field); origins(); highlight();
    if(load || !current.field)search();
    status();
  }
  function renderHistory() {
    const visible=individual() && showHistory && !!current.child, section=q('#past-plans');
    root.dataset.history=String(visible);
    q('#history-toggle').hidden=!individual() || !current.child;
    q('#history-toggle').setAttribute('aria-expanded',String(visible));
    q('#history-toggle').textContent=visible?'過去3か月を閉じる':'過去3か月を表示';
    q('#page-wrap').hidden=!individual() || visible || pages().length===1;
    all('[data-child-row]').forEach(row=>row.hidden=visible && row.dataset.childRow!==current.child);
    if(!section)return;
    section.hidden=!visible; q('#current-month').hidden=!visible;
    if(!visible)return;
    q('#current-month').textContent=monthLabel()+'の入力 · '+childName(current.child);
    if(!historyData) { section.textContent='過去の記録を読み込んでいます…'; return; }
    if(historyData.error) { section.textContent=historyData.error; return; }
    const rows=historyData.months.map(month=>{
      const name=esc(month.month), records=month.records;
      let html=records.length?records.map(record=>`<tr><th>${name}<small class="record-meta">${esc(record.classroom)} / ${record.age}歳児 / ${esc(record.status)}<br>最新保存版 <a href="/plans/documents/${record.document_id}" target="_blank" rel="noopener">文書</a></small></th>${ctx().personal.map(([key])=>`<td data-past-field="${key}"><p class="past-body">${esc(record.fields[key].body)}</p></td>`).join('')}</tr>`).join(''):`<tr><th>${name}</th><td colspan="4" class="past-empty">${month.legacy.length?'旧様式の記録があります（下に原文を表示）':'この月の記録はありません'}</td></tr>`;
      html+=month.legacy.map(record=>`<tr><th>${name}<small>旧様式</small></th><td colspan="4"><details class="past-legacy"><summary>${esc(record.title)} / ${esc(record.status)}</summary>${record.sections.map(s=>`<p><strong>${esc(s.title)}</strong><br>${esc(s.body)}</p>`).join('')}<a href="/plans/documents/${record.document_id}" target="_blank" rel="noopener">元の文書</a></details></td></tr>`).join('');
      return html;
    }).join('');
    section.innerHTML=`<div class="past-heading"><h3>${esc(childName(current.child))} · 過去3か月</h3><small>各文書の最新保存版（下書きを含む）・閲覧専用</small></div><table class="past-table" aria-label="過去3か月の個人計画と反省">${personalHead('月')}<tbody>${rows}</tbody></table>`;
    highlight();
  }
  async function loadHistory() {
    const sequence=++historySequence, item=current, child=current.child;
    historyData=null; renderHistory();
    if(!individual() || !showHistory || !current.child)return;
    const obsolete=()=>sequence!==historySequence || item!==current || child!==current.child;
    try { const data=await api('history?'+params({child_ref:child})); if(obsolete())return; historyData=data; }
    catch(error) { if(obsolete())return; historyData={error:error.message}; }
    renderHistory();
  }
  function render() { pickers(); paper(); panel(); status(); }
  function selectChild(ref) {
    if(!hasChild(ref)){clearTarget();render();return;}
    commitEdit(); current.child=ref; current.field=ref+':'+(current.field.startsWith('child:')?current.field.split(':')[2]:'life');
    current.position=null;
    pickers(); paper(); panel();
    const target=selectedCell();
    target?.focus({preventScroll:true});
    revealField(target);
    if(showHistory)loadHistory().then(()=>{if(document.activeElement===target)revealField(target);});
  }
  async function switchScope() {
    if(saving || reviewing || switching) { pickers(); return; }
    commitEdit();
    const desired={classroom_id:Number(q('#classroom').value),target_month:q('#month').value,age:Number(q('#age').value)};
    if(!/^\d{4}-\d{2}$/.test(desired.target_month)){pickers();return;}
    switching=true;
    all('#classroom,#month,#age').forEach(el=>el.disabled=true);
    searchSequence++; searchController?.abort(); historySequence++;
    try {
      const key=scopeKey(desired);
      let next=cache.get(key);
      if(!next) { next=entry(await api('context?'+new URLSearchParams(desired))); cache.set(key,next); }
      current=next; before=null; historyData=null;
      render(); loadHistory(); queuePresence(); rememberEditor();
      announce([...cache.values()].some(dirty)?'未保存の入力は、この画面で対象を戻すと再表示できます。画面を閉じる前に保存してください。':'対象を切り替えました。');
    } catch(error) { pickers(); announce(error.message,true); panel(); }
    finally { switching=false; all('#classroom,#month,#age').forEach(el=>el.disabled=false); }
  }
  // Rebase cells against the saved revision; preserve edits made during requests.
  const wireCell = cell => ({body:cell?.body || '',origins:(cell?.origins || []).map(o=>o.kind==='ai'
    ? {kind:'ai',token:o.token} : {source_key:o.source_key,phrase_id:o.phrase_id})});
  const sameCell = (a,b) => JSON.stringify(wireCell(a)) === JSON.stringify(wireCell(b));
  const valueFor = (context,key) => key==='@owner' ? context.owner_name : context.sheet.fields[key] || {body:'',origins:[]};
  const bodyFor = (context,key) => key==='@owner' ? context.owner_name : context.sheet.fields[key]?.body || '';
  function putValue(context,key,value) {
    if(key==='@owner') context.owner_name=value;
    else if(value?.body || value?.origins?.length) context.sheet.fields[key]=clone(value);
    else delete context.sheet.fields[key];
  }
  function keepLocalChanges(latest,base,working) {
    const result=clone(latest);
    for(const key of new Set([...Object.keys(base.sheet.fields),...Object.keys(working.sheet.fields)])) {
      if(!sameCell(base.sheet.fields[key],working.sheet.fields[key]))putValue(result,key,valueFor(working,key));
    }
    if(working.owner_name!==base.owner_name)result.owner_name=working.owner_name;
    return result;
  }
  function adoptMerged(item,latest,relativeTo,choices={}) {
    const active=document.activeElement, focusedKey=active?.dataset.cell, ownerFocus=active?.hasAttribute('data-owner');
    const selection=focusedKey || ownerFocus ? [active.selectionStart,active.selectionEnd] : null;
    const result=keepLocalChanges(latest,relativeTo,item.context);
    for(const [key,value] of Object.entries(choices))putValue(result,key,value);
    const importedChanges=JSON.stringify(latest.sheet.children)!==JSON.stringify(relativeTo.sheet.children) || latest.owner_name!==relativeTo.owner_name ||
      [...new Set([...Object.keys(latest.sheet.fields),...Object.keys(relativeTo.sheet.fields)])].some(key=>!sameCell(latest.sheet.fields[key],relativeTo.sheet.fields[key]));
    item.saved=clone(latest);item.context=result;if(importedChanges)item.undo=[];before=null;
    if(item===current) {
      pickers();paper();panel();status();
      const target=ownerFocus ? q('[data-owner]') : all('[data-cell]').find(el=>el.dataset.cell===focusedKey);
      if(target && selection){target.focus({preventScroll:true});target.setSelectionRange(...selection);}
    }
  }
  async function mergeRequest(path,payload) {
    const token=document.querySelector('meta[name="csrf-token"]')?.content || '';
    const response=await fetch('/plans/monthly-library/'+path,{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json','X-CSRF-Token':token},body:JSON.stringify(payload)});
    if(response.redirected)throw new Error('職員のログインを確認してください。入力内容は保持しています。');
    let data;
    try {data=await response.json();} catch {throw new Error('応答を読み込めません。入力内容は保持しています。');}
    if(!response.ok){const error=new Error(typeof data.detail==='string' ? data.detail : data.detail?.kind==='cell_conflict' ? '同じ欄の変更を確認してください。' : '入力内容を確認してください。保存は完了していません。');error.detail=data.detail;throw error;}
    return data;
  }
  function showCellConflicts(item,detail) {
    document.querySelector('#cell-conflict-dialog')?.remove();
    const dialog=document.createElement('dialog');dialog.id='cell-conflict-dialog';dialog.setAttribute('aria-labelledby','conflict-heading');
    dialog.innerHTML='<h2 id="conflict-heading">同じ欄の変更を確認</h2><p>同じ欄をほかの担当者が先に保存しました。今回は保存していません。ほかの欄の入力も残っています。</p><div id="conflict-fields"></div><div class="conflict-actions"><button type="button" data-conflict-cancel>入力に戻る</button><button type="button" data-conflict-save disabled>選んだ内容で保存する</button></div>';
    const choices={}, accept=dialog.querySelector('[data-conflict-save]');
    for(const entry of detail.conflicts) {
      const row=document.createElement('section');row.className='conflict-field';
      row.innerHTML='<h3></h3><div class="conflict-columns"><div><strong>保存済みの内容</strong><pre></pre><button type="button" data-choice="theirs" aria-pressed="false">保存済みの内容を使う</button></div><div><strong>自分の入力（修正もできます）</strong><textarea rows="4"></textarea><button type="button" data-choice="mine" aria-pressed="false">自分の入力を使う</button></div></div>';
      row.querySelector('h3').textContent=entry.label;
      row.querySelector('pre').textContent=bodyFor(detail.latest,entry.key) || '（空欄）';
      const input=row.querySelector('textarea');input.value=bodyFor(item.context,entry.key);input.setAttribute('aria-label',entry.label+' / 保存する入力');
      const choose=side=>{
        if(side==='theirs')choices[entry.key]=clone(valueFor(detail.latest,entry.key));
        else choices[entry.key]=entry.key==='@owner' ? input.value : {...clone(valueFor(item.context,entry.key)),body:input.value,origins:input.value ? valueFor(item.context,entry.key).origins || [] : []};
        row.querySelectorAll('[data-choice]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.choice===side)));
        accept.disabled=Object.keys(choices).length!==detail.conflicts.length;
      };
      row.querySelectorAll('[data-choice]').forEach(button=>button.onclick=()=>choose(button.dataset.choice));
      input.addEventListener('input',()=>choose('mine'));
      dialog.querySelector('#conflict-fields').append(row);
    }
    dialog.querySelector('[data-conflict-cancel]').onclick=()=>dialog.close();
    accept.onclick=async()=>{
      // Rebase only after an explicit choice. A newer same-cell write is checked again.
      adoptMerged(item,detail.latest,item.saved,choices);dialog.close();await save();
    };
    document.body.append(dialog);dialog.showModal();
  }
  async function save() {
    if(saving || !editable())return null;
    commitEdit();
    if(!ctx().owner_name.trim()){showSaveFeedback({kind:'owner'});return null;}
    current.saveFeedback=null;
    const item=current,snapshot=clone(ctx());
    const payload={document_id:item.saved.document_id,lock_version:item.saved.lock_version,
      base_token:item.saved.base_token,classroom_id:snapshot.classroom_id,
      target_month:snapshot.target_month,age:snapshot.age,owner_name:snapshot.owner_name,
      fields:Object.fromEntries(Object.entries(snapshot.sheet.fields).map(([key,value])=>[key,wireCell(value)]))};
    saving=true;status();
    try {
      const data=await mergeRequest('save',payload);
      adoptMerged(item,data,snapshot);
      const remote=data.merged_remote_fields || [];
      announce((remote.length ? `保存しました。ほかの担当者の${remote.length}欄の変更も取り込みました。` : '下書きを保存しました。')+
        (dirty(item) ? ' 保存中に入力した変更はまだ未保存です。' : ''));
      return data;
    } catch(error) {
      const message=(error instanceof TypeError ? '通信結果を確認できませんでした。接続を確認して、もう一度保存してください。' : error.message)+' この画面の入力は残っています。';
      showSaveFeedback({kind:'error',message});
      if(error.detail?.kind==='cell_conflict')showCellConflicts(item,error.detail);
      return null;
    } finally {saving=false;status();}
  }
  const presenceTab=crypto.randomUUID();
  let presenceScope='', presencePeers=[], presenceOk=false, presenceChecked=null;
  let presenceBusy=false, presenceLast=null, presenceTimer=null, typedAt=0;
  function presenceField(){const el=document.activeElement;return el?.dataset.cell || (el?.hasAttribute('data-owner') ? '@owner' : null);}
  function peerLabel(key){
    if(key==='@owner')return '担任名';
    if(!key)return '画面を開いています';
    const child=key.startsWith('child:') ? childName(key.split(':').slice(0,2).join(':'))+' / ' : '';
    return child+label(key);
  }
  function drawPresence(){
    if(presenceScope!==scopeKey(ctx())){presenceScope=scopeKey(ctx());presencePeers=[];presenceOk=false;presenceChecked=null;}
    // Moving focus to a wide-screen tool must not clear the selected field's warning.
    // The heartbeat still reports only the field that actually has focus.
    const mine=presenceField() || (overlayMode ? (searchToggle.disabled ? '@owner' : current.field) : null);
    let same=null;const active=new Set();
    q('#presence-people').innerHTML=presencePeers.map(peer=>{
      const words=peer.fields.map(f=>{
        if(f.key){active.add(f.key);if(f.key===mine && !same)same=peer;}
        return peerLabel(f.key)+(f.key ? (f.state==='typing' ? '（入力中）' : '（選択中）') : '');
      });
      return `<span class="presence-person"><strong>${esc(peer.name)}${peer.self?'（別の画面）':''}</strong><span>${esc([...new Set(words)].join('、'))}</span></span>`;
    }).join('') || (presenceOk ? 'ほかの担当者はこの帳票を開いていません。' : '状況を確認できていません。');
    all('[data-cell],[data-owner]').forEach(el=>el.dataset.peerEditing=String(active.has(el.dataset.cell || '@owner')));
    presence.dataset.state=!presenceOk ? 'offline' : same ? 'same' : 'online';
    q('#presence-warning').textContent=same && presenceOk ? '同じ欄をほかの画面でも選択しています。保存時に変更を確認します。' : '';
    q('#presence-status').textContent=(presenceOk ? '15秒ごとに確認。応答がなくなった職員は約1分で表示から外れます。' : '接続状況を確認できません。表示がある場合は最後に確認した情報です。')+(presenceChecked ? ' 最終確認 '+presenceChecked.toLocaleTimeString('ja-JP') : '');
    if (overlayMode) drawPresenceSummary(same);
  }
  function drawPresenceSummary(same) {
    const others = presencePeers.filter(peer => !peer.self).length;
    const otherTab = presencePeers.length > others;
    const checked = presenceChecked?.toLocaleTimeString('ja-JP',{hour:'2-digit',minute:'2-digit'});
    const text = !presenceOk ? '状況不明' + (checked ? '・最終 ' + checked : '')
      : same ? '同じ欄・' + (same.self ? '自分の別画面' : same.name)
      : !others && otherTab ? '自分の別画面あり'
      : 'ほかの担当者 ' + others + '人' + (otherTab ? '・別画面あり' : '');
    presenceToggle.dataset.state = presenceOk && !presencePeers.length ? 'alone' : presence.dataset.state;
    const summary = presenceToggle.querySelector('span');
    if (summary.textContent !== text) {
      summary.textContent = text;
      presenceToggle.setAttribute('aria-label','ほかの担当者の状況　' + text);
    }
  }
  function presencePayload(state){return {classroom_id:ctx().classroom_id,target_month:ctx().target_month,age:ctx().age,document_id:ctx().document_id,tab_id:presenceTab,field:presenceField(),state};}
  function leavePresence(payload){
    if(!payload)return;
    const token=document.querySelector('meta[name="csrf-token"]')?.content || '';
    fetch('/plans/monthly-library/presence',{method:'POST',credentials:'same-origin',keepalive:true,
      headers:{'Content-Type':'application/json','X-CSRF-Token':token},body:JSON.stringify({...payload,state:'leave'})}).catch(()=>{});
  }
  async function refreshPresence(){
    if(presenceBusy)return;
    if(document.hidden){leavePresence(presenceLast);presenceLast=null;return;}
    const scope=scopeKey(ctx());
    const field=presenceField(), payload=presencePayload(!editable() ? 'leave' : !field ? 'open' : Date.now()-typedAt<30000 ? 'typing' : 'selected');
    if(presenceLast && scopeKey(presenceLast)!==scope)leavePresence(presenceLast);
    presenceLast=payload;presenceBusy=true;drawPresence();
    const controller=new AbortController(), timeout=setTimeout(()=>controller.abort(),8000);
    try{
      const data=await api('presence',{method:'POST',signal:controller.signal,headers:{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name="csrf-token"]')?.content || ''},body:JSON.stringify(payload)});
      if(scope!==scopeKey(ctx()))return;
      presencePeers=data.peers;presenceOk=true;presenceChecked=new Date();
      if(!data.editable && ctx().editable){
        commitEdit();ctx().editable=false;ctx().edit_reason=data.edit_reason;paper();panel();
        announce('編集権限または月案の状態が変わりました。未保存の入力はこの画面に残っています。',true);
      }
    }catch(error){if(scope===scopeKey(ctx()))presenceOk=false;}
    finally{clearTimeout(timeout);presenceBusy=false;drawPresence();}
  }
  function queuePresence(){clearTimeout(presenceTimer);drawPresence();presenceTimer=setTimeout(refreshPresence,400);}
  root.addEventListener('focusin',queuePresence);
  root.addEventListener('focusout',queuePresence);
  root.addEventListener('input',event=>{if(event.target.dataset.cell || event.target.hasAttribute('data-owner')){typedAt=Date.now();queuePresence();}});
  root.addEventListener('change',queuePresence);
  document.addEventListener('visibilitychange',refreshPresence);
  window.addEventListener('pagehide',()=>leavePresence(presenceLast));
  setInterval(refreshPresence,15000);

  // In the editor the two tools share the existing sticky staff bar. Keep the
  // original panels in place so switches never replace the sheet or its inputs.
  function setOwnerTarget(owner) {
    searchToggle.disabled = owner;
    searchToggle.querySelector('span').textContent = owner ? '担任名は直接入力' : '文例検索';
  }
  function positionLibrary() {
    if (openTool !== library) return;
    const rect = selectedCell()?.getBoundingClientRect();
    if (!rect) return;
    const left = rect.left - 32, right = innerWidth - rect.right - 32;
    const room = Math.max(left, right);
    library.dataset.edge = room < 252 ? 'bottom' : right >= 342 || right >= left ? 'right' : 'left';
    library.style.setProperty('--library-width', (room < 252 ? 342 : Math.min(342, room)) + 'px');
  }
  function fieldTop() {
    const bar=innerWidth>=1024 ? document.querySelector('.sb-viewbar') :
      document.querySelector('[data-sidebar-open]')?.closest('header');
    return Math.ceil(bar?.getBoundingClientRect().height||0)+16;
  }
  function capturePosition(el) {
    if(!editor || !el?.matches('[data-cell],[data-owner]') || !el.isConnected)return;
    const rect=el.getBoundingClientRect();
    // Going up to the toolbar can blur the old field after it is already off-screen.
    if(rect.bottom<=fieldTop() || rect.top>=innerHeight)return;
    current.position={key:el.dataset.cell||'@owner',top:rect.top,left:q('.sheet-scroll').scrollLeft,
      start:el.selectionStart,end:el.selectionEnd,inner:el.scrollTop,width:innerWidth,height:innerHeight};
  }
  function revealField(el, position=null, atEnd=false) {
    if(!el?.isConnected || !editor)return;
    const box=q('.sheet-scroll'), viewport=box.getBoundingClientRect();
    if(position?.width===innerWidth)box.scrollLeft=position.left;
    const rect=el.getBoundingClientRect();
    if(rect.left<viewport.left || rect.right>viewport.right)
      box.scrollLeft+=rect.left-viewport.left-(viewport.width-rect.width)/2;
    const top=fieldTop();
    const bottom = openTool === library && library.dataset.edge === 'bottom'
      ? library.getBoundingClientRect().top - 10 : innerHeight - (q('#monthly-saved').hidden ? 15 : 68);
    const sameScreen=position?.width===innerWidth && position.height===innerHeight;
    if (sameScreen || rect.top<top || rect.bottom>bottom) {
      const y=sameScreen?position.top:(bottom+top-rect.height)/2;
      const goal=rect.height>bottom-top ? (atEnd?bottom-rect.height:Math.max(bottom-rect.height,Math.min(top,sameScreen?y:top))) :
        Math.min(bottom-rect.height,Math.max(top,y));
      // Shortening the last row can remove a few pixels of scroll range. Add only the
      // missing space below the paper, never to the height of the sticky controls.
      if(sameScreen){
        const shortfall=Math.ceil(rect.top-goal+scrollY+innerHeight-document.documentElement.scrollHeight);
        if(shortfall>0)root.style.paddingBottom=Math.min(innerHeight,shortfall+(parseInt(root.style.paddingBottom)||0))+'px';
      }
      window.scrollBy(0,rect.top-goal);
    }
    capturePosition(el);
  }
  function revealSelection() {
    if(overlayMode)revealField(selectedCell());
  }
  function resumeEditing(position) {
    const el=position?.key==='@owner'?q('[data-owner]'):selectedCell();
    if(!el || !current.field)return;
    if(position && position.key!==(el.dataset.cell||'@owner'))position=null;
    el.focus({preventScroll:true});
    if(position){
      el.setSelectionRange(position.start,position.end);
      el.scrollTop=position.inner;
    }
    revealField(el,position);
  }
  let savedTimer;
  async function saveAndResume() {
    const item=current, position=current.position;
    if(!await save() || item!==current)return;
    rememberEditor();
    if(!position || dirty(item) || current.position!==position || !current.field)return;
    // A newer edit or a change of target during the request always wins.
    const notice=q('#monthly-saved');
    notice.textContent='下書きを保存しました。';notice.hidden=false;
    clearTimeout(savedTimer);savedTimer=setTimeout(()=>notice.hidden=true,3000);
    resumeEditing(position);
  }

  // Navigation data consists only of IDs and coordinates. Reload the actual record under
  // the current staff permissions instead of copying any names or text into history.
  function rememberEditor() {
    if(!editor || !ctx().document_id)return;
    const monthly={documentId:ctx().document_id,scope:scopeKey(ctx()),child:current.child,
      field:current.field,position:current.position,showHistory};
    const url=location.pathname+'?document_id='+ctx().document_id;
    history.replaceState({...history.state,monthly},'',url);
  }
  function matchesPickers() {
    return q('#child').value===current.child && q('#page').value===String(current.page) &&
      q('#classroom').value===String(ctx().classroom_id) && q('#age').value===String(ctx().age) &&
      q('#month').value===ctx().target_month;
  }
  function installEditorReturn() {
    if(!editor) {
      const back=q('#monthly-return');
      if(back && location.hash==='#from-monthly'){
        back.hidden=false;
        const referrer=document.referrer && new URL(document.referrer);
        if(history.length>1 && (!referrer || (referrer.origin===location.origin && referrer.pathname==='/plans/monthly-library')))
          back.addEventListener('click',event=>{event.preventDefault();history.back();});
      }
      return;
    }
    q('#document-link').addEventListener('click',rememberEditor);
    const saved=history.state?.monthly;
    if(saved && saved.documentId===ctx().document_id && saved.scope===scopeKey(ctx())){
      current.child=saved.child; current.field=saved.field; current.position=saved.position;
      showHistory=!!saved.showHistory;
    }
    window.addEventListener('pageshow',event=>{
      if(!event.persisted && !saved)return;
      // Browsers may restore select values after pageshow. Rebind to IDs after that step.
      requestAnimationFrame(async()=>{
        const item=current;
        pickers(); highlight(); panel();
        if(!current.field){q('#monthly-selection-warning').scrollIntoView({block:'center'});return;}
        if(showHistory)await loadHistory();
        if(item===current)resumeEditing(current.position);
      });
    });
  }
  function showTool(tool) {
    openTool = tool;
    presence.hidden = overlayMode && tool !== presence;
    library.hidden = overlayMode && tool !== library;
    presenceToggle.setAttribute('aria-expanded', String(tool === presence));
    searchToggle.setAttribute('aria-expanded', String(tool === library));
    if (!searchToggle.disabled) searchToggle.querySelector('span').textContent = tool === library ? '文例を閉じる' : '文例検索';
    if (tool) {
      tool.scrollTop = 0;
      if (tool === library) {
        positionLibrary();
        requestAnimationFrame(revealSelection);
      }
      tool.querySelector(tool === presence ? '#presence-close' : '#search-close').focus({preventScroll:true});
    }
  }
  function closeTool() {
    const search = openTool === library;
    showTool(null);
    const target = search ? selectedCell() || searchToggle : presenceToggle;
    target.focus({preventScroll:true});
    if (search) requestAnimationFrame(revealSelection);
  }
  function installEditorTools() {
    const bar = root.closest('main')?.querySelector('.sb-viewbar');
    if (!bar || !searchToggle || !presenceToggle) return;
    const wide = matchMedia('(min-width:640px)'), desktop = matchMedia('(min-width:1024px)');
    const header=document.querySelector('[data-sidebar-open]')?.closest('header');
    const tabletBar=header?.querySelector(':scope > div');
    const searchClose = q('#search-close'), presenceClose = q('#presence-close');
    function updateBarHeight(){
      if(!desktop.matches && wide.matches && header)
        root.style.setProperty('--sb-bar-height',header.offsetHeight+'px');
      else root.style.removeProperty('--sb-bar-height');
    }
    function updateLayout() {
      const tablet=wide.matches && !desktop.matches && !!tabletBar;
      header?.classList.toggle('monthly-staff-header',tablet);
      (tablet?tabletBar:bar).append(presenceToggle, searchToggle);
      overlayMode = desktop.matches || tablet;
      if (overlayMode) root.dataset.layout = 'overlay';
      else delete root.dataset.layout;
      presence.toggleAttribute('data-popup', overlayMode);
      searchToggle.hidden = presenceToggle.hidden = searchClose.hidden = presenceClose.hidden = !overlayMode;
      showTool(null);
      drawPresence();
      updateBarHeight();
    }
    updateLayout();
    wide.addEventListener('change', updateLayout);
    desktop.addEventListener('change',updateLayout);
    if(header)new ResizeObserver(updateBarHeight).observe(header);
    new ResizeObserver(positionLibrary).observe(q('.sheet-scroll'));
    presenceToggle.addEventListener('click', () => openTool === presence ? closeTool() : showTool(presence));
    searchToggle.addEventListener('click', () => openTool === library ? closeTool() : showTool(library));
    presenceClose.addEventListener('click', closeTool);
    searchClose.addEventListener('click', closeTool);
    document.addEventListener('keydown', event => {
      if (openTool && event.key === 'Escape' && !event.isComposing) {
        event.preventDefault();
        closeTool();
      }
    });
    function dismissOutside(event) {
      if (openTool && !openTool.contains(event.target) && !searchToggle.contains(event.target)
          && !presenceToggle.contains(event.target)) showTool(null);
    }
    document.addEventListener('click', dismissOutside, true);
    document.addEventListener('focusin', dismissOutside, true);
  }

  function exportMonthly(kind) {
    commitEdit();
    const snapshot=clone(ctx()), mode=snapshot.editable?'current':'saved';
    const payload={kind,mode,document_id:snapshot.document_id,lock_version:snapshot.lock_version,
      classroom_id:snapshot.classroom_id,target_month:snapshot.target_month,age:snapshot.age};
    if(mode==='current')Object.assign(payload,{owner_name:snapshot.owner_name,
      fields:Object.fromEntries(Object.entries(snapshot.sheet.fields).map(([k,v])=>[k,{body:v.body||''}]))});
    const token=document.querySelector('meta[name="csrf-token"]')?.content || document.querySelector('input[name="csrf_token"]')?.value || '';
    const form=document.createElement('form');
    form.method='POST';form.action='/plans/monthly-library/export-file';form.target='_blank';form.hidden=true;
    for(const [name,value] of Object.entries({csrf_token:token,snapshot:JSON.stringify(payload)})){
      const input=document.createElement('input');input.type='hidden';input.name=name;input.value=value;form.append(input);
    }
    document.body.append(form);form.submit();form.remove();
    announce(kind==='pdf'?'印刷確認を開いています。帳票の保存はしていません。':'Excelのダウンロードを開始しました。帳票の保存はしていません。');
  }
  document.querySelector('[data-monthly-print]')?.addEventListener('click',()=>exportMonthly('pdf'));
  root.addEventListener('click',event=>{
    const button=event.target.closest('button');
    if(!button)return;
    if(button.id==='print-monthly'){exportMonthly('pdf');return;}
    if(button.id==='excel-monthly'){exportMonthly('xlsx');return;}
    // A browser can restore its own form values independently of our navigation entry.
    // Do not proceed with any target-dependent action until the user explicitly reselects.
    if(editor && (['save','request-review','history-toggle'].includes(button.id) || button.dataset.candidate!==undefined) &&
        (switching || !matchesPickers())){
      if(!switching){commitEdit();clearTarget();render();showTool(null);
        q('#monthly-selection-warning').scrollIntoView({block:'center'});}
      return;
    }
    if(button.id==='save'){if(!reviewing)saveAndResume();return;}
    if(button.id==='request-review'){requestReview();return;}
    if(button.id==='generate'){generateAI();return;}
    if(button.id==='history-toggle'){commitEdit();pickers();showHistory=!showHistory;loadHistory();return;}
    if(button.dataset.child){selectChild(button.dataset.child);return;}
    if(button.dataset.mode){mode=button.dataset.mode;search();return;}
    if(button.id==='more'){search(true);return;}
    if(button.dataset.candidate!==undefined && editable()){
      if(candidateTarget!==aiKey()){
        pickers();panel();
        announce('入力先を確認できませんでした。対象欄を選び直してから文例を追加してください。',true);
        return;
      }
      commitEdit(); const row=candidateRows[Number(button.dataset.candidate)],key=current.field;
      if(!row || body(key).includes(row.text))return;
      const ta=selectedCell(); if(!ta)return;
      remember(); const old=fields()[key] || {body:'',origins:[]};
      fields()[key]={body:(old.body.trim()?old.body.replace(/\s+$/,'')+'\n':'')+'○'+row.text,
        origins:[...old.origins.filter(o=>originKey(o)!==originKey(row)),clone(row)]};
      ta.value=body(key); autosize(ta); origins(); candidateMarks(); status();
      if (openTool === library) {
        showTool(null);
        requestAnimationFrame(revealSelection);
      }
      ta.focus({preventScroll:true});ta.setSelectionRange(ta.value.length,ta.value.length);
      requestAnimationFrame(()=>{if(selectedCell()===ta)revealField(ta,null,true);});
      announce('セルに反映しました。セル内で修正・削除できます。');return;
    }
    if(button.id==='undo' && editable()){
      commitEdit();const previous=current.undo.pop();if(!previous)return;
      ctx().sheet.fields=previous.fields;ctx().owner_name=previous.owner;paper();panel(false);candidateMarks();status();return;
    }
    if(button.id==='revert' && editable()){
      commitEdit();remember();ctx().sheet.fields=clone(current.saved.sheet.fields);ctx().owner_name=current.saved.owner_name;
      paper();panel(false);candidateMarks();status();announce('最後に保存した内容に戻しました。「ひとつ戻す」で取り消せます。');
    }
  });
  root.addEventListener('change',event=>{
    const el=event.target;
    if(['classroom','month','age'].includes(el.id))switchScope();
    else if(el.id==='child')selectChild(el.value);
    else if(el.id==='page'){
      const start=pages().slice(0,Number(el.value)).reduce((a,b)=>a+b,0);
      if(ctx().sheet.children[start])selectChild(ctx().sheet.children[start].ref);
    }
  });
  root.addEventListener('focusin',event=>{
    const el=event.target;
    if (searchToggle && el.matches('[data-cell],[data-owner]')) setOwnerTarget(el.hasAttribute('data-owner'));
    if(el.dataset.cell){
      const previous=current.field, previousChild=current.child;
      current.field=el.dataset.cell;
      if(current.field.startsWith('child:')){current.child=current.field.split(':').slice(0,2).join(':');q('#child').value=current.child;}
      panel(previous!==current.field);
      if(previousChild!==current.child && showHistory)loadHistory();
      else highlight();
    }
    if(editable() && (el.dataset.cell || el.hasAttribute('data-owner')))before={fields:clone(fields()),owner:ctx().owner_name};
  });
  for(const event of ['focusin','focusout','select','input'])
    root.addEventListener(event,e=>capturePosition(e.target));
  root.addEventListener('focusout',event=>{if(event.target.dataset.cell || event.target.hasAttribute('data-owner'))commitEdit();});
  // Keep the single-line name value even though the field now wraps visually.
  root.addEventListener('beforeinput',event=>{
    if(event.target.hasAttribute('data-owner') && ['insertLineBreak','insertParagraph'].includes(event.inputType)) {
      event.preventDefault();
    }
  });
  root.addEventListener('input',event=>{
    const el=event.target;
    if(el.id==='keyword'){
      keyword=el.value; clearTimeout(searchTimer); searchSequence++; searchController?.abort();
      candidateRows=[];q('#candidates').textContent='検索しています…';q('#more').hidden=true;
      searchTimer=setTimeout(()=>search(),250);return;
    }
    if(!editable())return;
    if(el.dataset.cell){
      const key=el.dataset.cell,old=fields()[key] || {origins:[]};
      // Retain provenance after edits; remove it only when the entire cell is cleared.
      if(el.value)fields()[key]={...old,body:el.value};else delete fields()[key];
      autosize(el);candidateMarks();origins();status();
    }else if(el.hasAttribute('data-owner')){
      if(el.value.includes('\n')){
        const caret=el.value.slice(0,el.selectionStart).replace(/\n/g,'').length;
        el.value=el.value.replace(/\n/g,'');
        el.setSelectionRange(caret,caret);
      }
      ctx().owner_name=el.value;
      autosize(el);status();
    }
  });
  window.addEventListener('beforeunload',event=>{
    if(saving || reviewing || [...cache.values()].some(dirty)){event.preventDefault();event.returnValue='';}
  });
  // Direct browser printing also uses plain text, all roster pages and no application chrome.
  window.addEventListener('beforeprint',()=>{
    commitEdit();document.querySelector('#monthly-print-root')?.remove();
    const printRoot=document.createElement('div');printRoot.id='monthly-print-root';
    const oldPage=current.page;
    const paperPages=[];
    if(individual()) {
      for(let i=0;i<pages().length;i++) {
        current.page=i;
        paperPages.push(head()+common(['common:goal','common:home','common:review'])+roster());
      }
    } else paperPages.push(group());
    current.page=oldPage;
    printRoot.innerHTML=paperPages.map((html,i)=>`<section class="print-sheet">${html}<p class="print-footer">${i+1} / ${paperPages.length}</p></section>`).join('');
    printRoot.querySelectorAll('textarea').forEach(el=>{
      const text=document.createElement('div');text.className='print-text';
      text.textContent=el.hasAttribute('data-owner') ? ctx().owner_name : body(el.dataset.cell);
      el.replaceWith(text);
    });
    document.body.append(printRoot);
  });
  window.addEventListener('afterprint',()=>document.querySelector('#monthly-print-root')?.remove());

  installEditorReturn();
  render();
  const initialField=new URLSearchParams(location.search).get('field');
  if(editor && initialField && !history.state?.monthly)focusReviewField(initialField);
  refreshPresence();
  new ResizeObserver(sizeSheetFields).observe(q('.paper'));
  // sidebar-preferences.js is deferred after this script and creates the bar.
  if (document.readyState === 'complete') installEditorTools();
  else document.addEventListener('DOMContentLoaded', installEditorTools, {once:true});
})();
