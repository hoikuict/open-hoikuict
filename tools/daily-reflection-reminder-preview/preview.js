(() => {
  'use strict';
  const KEY='daily-reflection-reminder-preview-r1';
  const $=(s,root=document)=>root.querySelector(s);
  const $$=(s,root=document)=>[...root.querySelectorAll(s)];
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const names={a:'見本 はなこ',b:'見本 あおい',c:'見本 たろう',support:'見本 さき',admin:'見本 みどり'};
  const labels={draft:'下書き・未提出',pending:'承認待ち',approved:'承認済み',returned:'差戻し・再提出が必要',withdrawn:'取下げ・再提出が必要'};
  const example='落ち葉や木の実の違いに気づき、友だちと見せ合う姿が見られた。小さな容器を増やすと、それぞれの遊びが広がった。次回も選べる素材を用意したい。';
  const dateLabel=d=>{const [y,m,day]=d.split('-').map(Number);return `${y}年${m}月${day}日（${'日月火水木金土'[new Date(d+'T12:00:00+09:00').getUTCDay()]}）`;};
  const shift=(d,n)=>{const x=new Date(d+'T12:00:00Z');x.setUTCDate(x.getUTCDate()+n);return x.toISOString().slice(0,10);};
  const record=(id,date,group='さくら組',body='')=>({id,date,group,body,status:'draft',requester:'a',reviewBody:'',comment:'',history:[],archived:false,needsResubmit:false});
  function initial(){return {version:1,role:'a',view:'home',selected:201,now:'2026-12-08T16:40',scene:'due',
    schedules:[{from:'0001-01-01',time:'16:30'}],assignment:'primary',assignmentDate:'document',effective:'tomorrow',fail:false,loadError:false,
    records:[record(201,'2026-12-08'),record(202,'2026-12-07','さくら組','室内で落ち葉や木の実を使って遊んだ。'),record(203,'2026-12-08','ひまわり組')]};}
  let state;try{state=JSON.parse(sessionStorage.getItem(KEY));}catch{}
  if(!state||state.version!==1)state=initial();
  let dirty=false,autoTimer=null,noticeTimer=null,pendingMove=null,allShown=false;
  const screen=$('#screen');
  const persist=()=>sessionStorage.setItem(KEY,JSON.stringify(state));
  const current=()=>state.records.find(r=>r.id===state.selected)||state.records[0];
  const deadline=d=>[...state.schedules].sort((a,b)=>a.from.localeCompare(b.from)).filter(x=>x.from<=d).at(-1).time;
  function assigned(r){
    if(state.role==='admin')return true;
    const day=state.assignmentDate==='document'?r.date:state.now.slice(0,10);
    if(state.role==='c')return r.group==='ひまわり組';
    if(r.group!=='さくら組')return false;
    if(state.role==='b'&&day>'2026-12-08')return false;
    return state.role!=='support'||state.assignment==='all';
  }
  function outstanding(){return state.records.filter(r=>assigned(r)&&!r.archived&&r.date<=state.now.slice(0,10)&&
    !['pending','approved'].includes(r.status)&&(r.needsResubmit||state.now>=r.date+'T'+deadline(r.date))).sort((a,b)=>a.date.localeCompare(b.date)||a.id-b.id);}
  const statusText=r=>r.status==='draft'?(r.body.trim()?'下書き・未提出':'未入力'):labels[r.status];
  function toast(message){clearTimeout(noticeTimer);$('#toast').textContent=message;$('#toast').hidden=false;noticeTimer=setTimeout(()=>$('#toast').hidden=true,5000);}
  function syncControls(){
    $('#mock-role').value=state.role;$('#mock-scenario').value=state.scene;
    $('#mock-date').value=state.now.slice(0,10);$('#mock-time').value=state.now.slice(11);
    $('#mock-assignment').value=state.assignment;$('#mock-assignment-date').value=state.assignmentDate;
    $('#mock-effective').value=state.effective;$('#mock-fail').checked=state.fail;
    $('#mock-context').textContent=`見本の現在：${dateLabel(state.now.slice(0,10))} ${state.now.slice(11)} JST ｜ 園共通の締切：${deadline(state.now.slice(0,10))} ｜ ${names[state.role]}`;
  }
  function go(fn){
    if(!dirty){clearTimeout(autoTimer);fn();return;}
    pendingMove=fn;$('#leave-dialog').showModal();
  }
  $('#stay').onclick=()=>{$('#leave-dialog').close();pendingMove=null;syncControls();};
  $('#discard').onclick=()=>{clearTimeout(autoTimer);dirty=false;$('#leave-dialog').close();const fn=pendingMove;pendingMove=null;if(fn)fn();};
  $('#leave-dialog').addEventListener('cancel',()=>{pendingMove=null;syncControls();});
  function navigate(view,id,anchor){go(()=>{if(id)state.selected=Number(id);state.view=view;dirty=false;render();
    if(anchor)requestAnimationFrame(()=>{const el=$('#'+anchor,screen);if(el){el.setAttribute('tabindex','-1');el.scrollIntoView({block:'start'});el.focus({preventScroll:true});}});
    else screen.scrollIntoView({block:'start'});
  });}
  function template(key){const t=$('#view-'+key);if(!t)throw Error('Missing preview template '+key);screen.replaceChildren(t.content.cloneNode(true));}
  function remPanel(){
    const rows=outstanding();
    if(!rows.length&&!state.loadError)return '';
    const heading=state.role==='admin'?'園全体の日案の反省が未提出です':'日案の反省が未提出です';
    const head=`<div class="rem-heading"><div><p class="rem-eyebrow">${state.role==='admin'?'提出状況の確認':'提出忘れ防止'}</p><h2 id="reflection-reminders-heading">${heading}</h2></div>${state.loadError?'':`<strong class="rem-count">${rows.length}件</strong>`}</div>`;
    if(state.loadError)return `<section class="rem-panel" id="reflection-reminders" aria-labelledby="reflection-reminders-heading">${head}<p role="alert">未提出の情報を取得できませんでした。再読み込みしてください。</p><button class="mock-button" data-action="retry">再読み込み</button></section>`;
    return `<section class="rem-panel" id="reflection-reminders" aria-labelledby="reflection-reminders-heading">${head}<p class="rem-explain">${state.role==='admin'?'各クラスの未提出です。':'担当クラスの未提出です。'}下書き保存後も、承認依頼が完了するまで表示されます。</p><ul class="rem-list">${(allShown?rows:rows.slice(0,3)).map(r=>`<li><div class="rem-info"><div class="rem-meta"><strong>${esc(dateLabel(r.date))}</strong><span>${esc(r.group)}</span></div><p><span class="rem-state ${r.needsResubmit?'rem-returned':''}">${esc(statusText(r))}</span><span class="rem-deadline">締切 ${esc(r.date)} ${deadline(r.date)}</span></p>${r.comment?`<p class="rem-reason">差戻し理由：${esc(r.comment)}</p>`:''}</div><button type="button" class="rem-open" data-action="input" data-id="${r.id}">反省を入力する <span aria-hidden="true">›</span></button></li>`).join('')}</ul>${rows.length>3?`<button class="rem-more" data-action="all">${allShown?'3件に戻す':`未提出${rows.length}件をすべて見る`}</button>`:''}</section>`;
  }
  function home(){
    template('home-'+state.role);
    const wrapper=screen.firstElementChild;
    const hero=$('section.bg-gradient-to-br',screen);
    if(hero){$('p',hero).textContent=dateLabel(state.now.slice(0,10));const stamp=$('.mt-5 > span',hero);if(stamp)stamp.textContent='最終更新 '+state.now.slice(11);hero.insertAdjacentHTML('afterend',remPanel());}
    else wrapper.insertAdjacentHTML('afterbegin',remPanel());
    const pending=state.records.filter(r=>r.status==='pending');
    if(state.role==='admin'){
      const queue=$('#pending-approvals',screen);
      if(queue)queue.innerHTML=`<h2 class="text-xl font-bold">すべての承認待ち</h2>${pending.length?pending.map(r=>`<article class="mock-queue"><div><strong>日案の振り返り（${esc(r.group)}・${r.date}）</strong><p>${esc(names[r.requester])}からの依頼</p></div><button class="mock-button" data-action="review" data-id="${r.id}">反省を確認する</button></article>`).join(''):'<p class="mt-4">現在、承認待ちの依頼はありません。</p>'}`;
      const count=$('a[href="#pending-approvals"] strong',screen);if(count)count.textContent=pending.length+'件';
    }
  }
  function patchDocument(r){
    const walker=document.createTreeWalker(screen,NodeFilter.SHOW_TEXT);let n;
    while((n=walker.nextNode()))n.textContent=n.textContent.replaceAll('2026年12月8日',dateLabel(r.date).replace(/（.）/,''))
      .replaceAll('2026-12-08',r.date).replaceAll('さくら組',r.group).replace('見本 はなこ ·',names[r.requester]+' ·');
    $$('[name="changed_at"]',screen).forEach(el=>el.value=r.date+'T10:00');
    const note=$('.daily-reflection-panel .field-note',screen);if(note)note.textContent=`${r.date} ${deadline(r.date)}までに提出してください。`;
    const reviewBody=$('.reflection-review-values .reflection-body',screen);if(reviewBody)reviewBody.textContent=state.view==='confirm'?r.body:r.reviewBody||r.body;
    $$('.daily-reflection-screen,.daily-print-reflection',screen).forEach(el=>el.textContent=r.body||'未入力');
    const input=$('[name="reflection_body"]',screen);if(input)input.value=r.body;
    const badge=$('#daily-reflection-status span',screen);if(badge)badge.textContent=statusText(r);
    const reviewTitle=$('.reflection-review-page h1',screen);if(reviewTitle)reviewTitle.textContent=`日案の振り返り（${r.group}・${r.date}）`;
    const withdraw=$('button[value="withdraw"]',screen);if(withdraw&&state.role!=='admin'&&r.requester!==state.role)withdraw.remove();
    if(r.comment){const el=$('.daily-reflection-panel',screen)||$('.reflection-review-values',screen);el?.insertAdjacentHTML('afterbegin',`<p class="rem-return-note">差戻し理由：${esc(r.comment)}</p>`);}
    screen.insertAdjacentHTML('afterbegin','<div class="mock-return"><button class="mock-link" data-action="home">‹ 職員ホームに戻る</button></div>');
    const form=$('#daily-reflection-form',screen);if(form){form.insertAdjacentHTML('beforeend','<p id="draft-feedback" class="mock-feedback" role="status"></p>');}
  }
  function detail(){const r=current();if(!assigned(r)&&state.role!=='admin'){screen.innerHTML='<div class="mock-card"><h1>この日案は担当クラスの対象外です</h1><button class="mock-button" data-action="home">職員ホームへ</button></div>';return;}
    template(`detail-${state.role==='admin'?'admin':'a'}-${r.status}`);patchDocument(r);
  }
  function review(){const r=current(),status=state.view==='confirm'?'confirm':r.status;
    template(`review-${state.role==='admin'?'admin':'a'}-${status}`);patchDocument(r);
    const history=r.history;if(history.length){screen.insertAdjacentHTML('beforeend',`<details class="mock-card"><summary>これまでの承認依頼（${history.length}件）</summary>${history.map(h=>`<article class="mock-history"><strong>${esc(h.at)} · ${esc(labels[h.status])}</strong><p>${esc(h.body)}</p>${h.comment?`<p>コメント：${esc(h.comment)}</p>`:''}</article>`).join('')}</details>`);}
  }
  function settings(){template('settings-'+(state.role==='admin'?'admin':'a'));
    if(state.role==='admin')$('#nursery-settings',screen).parentElement.insertAdjacentHTML('beforeend','<a href="#" data-action="deadline" class="settings-item flex items-center justify-between gap-4 border-t border-slate-100 px-5 py-4 hover:bg-indigo-50"><span><span class="block font-semibold text-slate-800">日案の反省の提出締切</span><span class="mt-1 block text-sm text-slate-500">園共通の締切時刻を設定します。</span></span><span aria-hidden="true">›</span></a>');
  }
  function deadlinePage(){
    if(state.role!=='admin'){screen.innerHTML='<div class="mock-card"><h1>締切時刻の変更は管理者が行います</h1><button class="mock-button" data-action="home">職員ホームへ</button></div>';return;}
    const today=state.now.slice(0,10),applies=state.effective==='tomorrow'?shift(today,1):today;
    const future=state.schedules.filter(s=>s.from>today);
    screen.innerHTML=`<div class="mock-settings"><button class="mock-link" data-action="settings">‹ 設定に戻る</button><h1>日案の反省の提出締切</h1><p class="mock-lead">園全体で共通の締切時刻を設定します。土日・祝日も同じ時刻です。</p><section class="mock-card"><h2>現在の設定</h2><p class="mock-current-deadline">毎日 <strong>${deadline(today)}</strong><span>日本時間</span></p>${future.map(s=>`<p class="mock-pending-setting">${dateLabel(s.from)}から ${s.time} に変更予定</p>`).join('')}</section><form id="deadline-form" class="mock-card" novalidate><h2>締切時刻を変更</h2><label for="deadline-time">提出締切時刻<span class="mock-required">必須</span></label><input id="deadline-time" name="deadline_time" type="time" step="60" required value="${deadline(applies)}"><p class="mock-help">保存すると、${dateLabel(applies)}の日案から適用されます。それより前の日案の締切は変更しません。</p><p class="mock-help">締切を過ぎて反省が未提出の場合、対象クラスの担任の職員ホームに表示されます。</p><p id="setting-feedback" class="mock-feedback" role="alert"></p><div class="mock-actions"><button type="button" class="mock-button" data-action="cancel-setting">取消</button><button type="submit" class="mock-primary">保存</button></div></form></div>`;
  }
  function list(){screen.innerHTML=`<section class="mock-card"><h1>保存済みの日案</h1><p class="mock-help">確認用の架空日案です。</p>${state.records.filter(assigned).map(r=>`<article class="mock-queue"><div><strong>${esc(r.group)}・${r.date}</strong><p>${esc(statusText(r))}</p></div><button class="mock-button" data-action="input" data-id="${r.id}">日案を開く</button></article>`).join('')}</section>`;}
  function render(){
    dirty=false;clearTimeout(autoTimer);syncControls();
    screen.closest('main').classList.toggle('plan-docs-content',['detail','review','confirm'].includes(state.view));
    ({home,detail,review,confirm:review,settings,deadline:deadlinePage,list}[state.view]||home)();
    const identity=$$('#sidebar-scroll > div:first-child > p');
    if(identity.length>=3){identity[0].textContent='ログイン中';identity[1].textContent=names[state.role];identity[2].textContent=state.role==='admin'?'管理者':'編集可';}
    const mobile=$$('header.lg\\:hidden .text-right > p');if(mobile.length>=2){mobile[0].textContent=names[state.role];mobile[1].textContent=state.role==='admin'?'管理者':'編集可';}
    $$('[data-menu-id]').forEach(a=>{a.removeAttribute('aria-current');a.classList.remove('bg-indigo-50','text-indigo-700');a.classList.add('text-slate-700');});
    const active=$(`[data-menu-id="${['settings','deadline'].includes(state.view)?'settings':state.view==='home'?'home':'plans'}"]`);if(active){active.setAttribute('aria-current','page');active.classList.remove('text-slate-700');active.classList.add('bg-indigo-50','text-indigo-700');}
    persist();
  }
  function feedback(form,message){let el=$('.mock-feedback',form);if(!el){el=document.createElement('p');el.className='mock-feedback';el.setAttribute('role','alert');form.append(el);}el.textContent=message;el.classList.add('is-error');return el;}
  function saveDraft(quiet=false){const form=$('#daily-reflection-form',screen);if(!form)return false;const input=$('[name="reflection_body"]',form),r=current();
    if(state.fail){feedback(form,'下書きを保存できませんでした。入力は保持されています。もう一度「下書き保存」を押してください。');dirty=true;return false;}
    r.body=input.value;dirty=false;persist();const el=$('#draft-feedback');if(el){el.classList.remove('is-error');el.textContent='下書き保存済みです。まだ提出されていません。';}
    const badge=$('#daily-reflection-status span');if(badge)badge.textContent=statusText(r);
    if(!quiet)toast('下書きを保存しました。承認依頼はまだ行っていません。');return true;
  }
  document.addEventListener('submit',e=>{
    e.preventDefault();const form=e.target,action=e.submitter?.value||'',r=current();clearTimeout(autoTimer);
    if(form.id==='deadline-form'){
      const time=$('#deadline-time').value;
      if(!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)){feedback(form,'提出締切時刻を入力してください。');$('#deadline-time').focus();return;}
      if(state.fail){feedback(form,'設定を保存できませんでした。入力した時刻を保持しています。再度保存してください。');return;}
      const from=state.effective==='tomorrow'?shift(state.now.slice(0,10),1):state.now.slice(0,10);
      state.schedules=state.schedules.filter(s=>s.from!==from);state.schedules.push({from,time});dirty=false;render();toast(`${dateLabel(from)}からの締切を${time}に保存しました。`);return;
    }
    if(form.id==='daily-reflection-form'){
      if(action==='submit'&&!$('[name="reflection_body"]',form).value.trim()){feedback(form,'振り返りを入力してください。');$('[name="reflection_body"]',form).focus();return;}
      if(!saveDraft(action==='submit'))return;if(action==='submit')navigate('confirm');return;
    }
    const original=form.dataset.originalAction||'';
    if(original.includes('/reflections/-1/request')){
      if(!r.body.trim()){feedback(form,'振り返りが未入力です。入力へ戻って記入してください。');return;}
      if(state.fail){feedback(form,'承認依頼を送信できませんでした。下書きは保存されています。もう一度お試しください。');return;}
      r.status='pending';r.reviewBody=r.body;r.requester=state.role;r.comment='';r.needsResubmit=false;dirty=false;state.view='review';render();toast('管理者へ承認を依頼しました。担任の未提出表示を解除しました。');return;
    }
    if(original.includes('/reflection-reviews/')){
      if(['approve','return'].includes(action)&&state.role!=='admin')return;
      if(action==='withdraw'&&state.role!=='admin'&&r.requester!==state.role)return;
      const comment=$('[name="comment"]',form)?.value||'';
      if(action==='return'&&!comment.trim()){feedback(form,'差戻し理由を入力してください。');$('[name="comment"]',form).focus();return;}
      if(state.fail){feedback(form,'操作を保存できませんでした。入力と現在の状態を保持しています。再度お試しください。');return;}
      if(!['approve','return','withdraw','revise'].includes(action))return;
      r.status={approve:'approved',return:'returned',withdraw:'withdrawn',revise:'draft'}[action];
      r.comment=action==='return'?comment.trim():'';r.needsResubmit=action!=='approve';
      if(action!=='revise')r.history.push({at:state.now.replace('T',' '),status:r.status,body:r.reviewBody,comment:r.comment});
      dirty=false;state.view=action==='withdraw'||action==='revise'?'detail':'review';render();toast(action==='approve'?'反省を承認しました。':'再提出が必要な状態になりました。');return;
    }
    feedback(form,'この操作は今回の試用対象外です。入力項目は現行画面どおり残しています。入力内容は保持されます。');
  });
  screen.addEventListener('input',e=>{if(e.target.matches('input,textarea,select'))dirty=true;
    if(e.target.name==='reflection_body'){clearTimeout(autoTimer);const note=$('#draft-feedback');if(note)note.textContent='下書きを保存中…';autoTimer=setTimeout(()=>saveDraft(true),650);}
  });
  document.addEventListener('click',e=>{
    const el=e.target.closest('a,button');if(!el)return;
    if(el.matches('[data-sidebar-open]')){$('#staff-sidebar').classList.remove('-translate-x-full');$('#staff-sidebar-backdrop').classList.remove('hidden');return;}
    if(el.matches('[data-sidebar-close]')){closeSidebar();return;}
    const act=el.dataset.action;
    if(act){e.preventDefault();
      if(act==='input')navigate('detail',el.dataset.id,'daily-reflection-heading');
      else if(act==='review')navigate('review',el.dataset.id);
      else if(['home','settings','deadline'].includes(act))navigate(act);
      else if(act==='cancel-setting')go(()=>{state.view='settings';render();});
      else if(act==='retry'){state.loadError=false;render();}
      else if(act==='all'){allShown=!allShown;render();$('#reflection-reminders').scrollIntoView({block:'start'});}
      return;
    }
    const url=el.dataset.originalHref;
    if(url){e.preventDefault();closeSidebar();
      if(url==='/'||url.startsWith('/?'))navigate('home');
      else if(url==='/settings')navigate('settings');
      else if(url==='/plans/'||url==='/plans/documents/'||url.startsWith('/plans/daily-plans'))navigate('list');
      else if(/^\/plans\/documents\/\d+(#.*)?$/.test(url))navigate('detail',current().id,url.includes('#')?'daily-reflection-heading':null);
      else if(url.startsWith('/plans/reflection-reviews/'))navigate('review');
      else if(url.startsWith('/#pending'))navigate('home');
      else toast('このリンクは今回の確認対象外です。反省の未提出表示・入力・承認・締切設定を試せます。');
    }
  });
  function closeSidebar(){$('#staff-sidebar').classList.add('-translate-x-full');$('#staff-sidebar-backdrop').classList.add('hidden');}
  $('#staff-sidebar-backdrop').onclick=closeSidebar;
  $('#mock-role').onchange=e=>{const role=e.target.value;go(()=>{state.role=role;state.view='home';render();});};
  $('#mock-home').onclick=()=>navigate('home');
  $('#mock-settings').onclick=()=>go(()=>{state.role='admin';state.view='settings';render();});
  $('#mock-reset').onclick=()=>go(()=>{state=initial();allShown=false;render();toast('架空データを初期状態に戻しました。');});
  $('#mock-fail').onchange=e=>{state.fail=e.target.checked;persist();};
  for(const [id,key] of [['mock-assignment','assignment'],['mock-assignment-date','assignmentDate'],['mock-effective','effective']])$('#'+id).onchange=e=>{const value=e.target.value;go(()=>{state[key]=value;render();});};
  $('#mock-clock').onclick=()=>{const day=$('#mock-date').value,time=$('#mock-time').value;if(!day||!time){toast('見本の日付と時刻を入力してください。');return;}go(()=>{state.now=day+'T'+time;render();});};
  $('#mock-scenario').onchange=e=>{const scene=e.target.value;go(()=>{
    const fresh=initial();state.records=fresh.records;state.selected=201;state.scene=scene;state.view='home';state.loadError=false;state.fail=false;allShown=false;
    state.now='2026-12-08T16:40';const r=current();
    if(scene==='before'){state.records=[r];state.now='2026-12-08T16:29';}
    if(scene==='next')state.now='2026-12-09T09:00';
    if(scene==='saturday'||scene==='sunday'){r.date=scene==='saturday'?'2026-12-12':'2026-12-13';state.records=[r];state.now=r.date+'T16:40';}
    if(['filled','pending','approved','returned'].includes(scene)){state.records=[r];r.body=example;r.reviewBody=example;if(scene!=='filled')r.status=scene;}
    if(scene==='returned'){r.comment='次回の環境の工夫を追記してください。';r.needsResubmit=true;}
    if(scene==='error')state.loadError=true;
    if(scene==='many')state.records=Array.from({length:12},(_,i)=>record(201+i,shift('2026-12-08',-i),'さくら組',i%2?'途中まで記入した反省です。':''));
    render();
  });};
  window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
  window.__previewSnapshot=()=>JSON.parse(JSON.stringify(state));
  render();
})();
