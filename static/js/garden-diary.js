(() => {
  'use strict';
  const $=(s,r=document)=>r.querySelector(s),$$=(s,r=document)=>[...r.querySelectorAll(s)];
  const boot=JSON.parse($('#garden-diary-bootstrap').textContent),clone=x=>JSON.parse(JSON.stringify(x)),TODAY=boot.today;
  const F={clone,
    verdict(c){const kind=['present','sick','private'].includes(c.staff)?c.staff:c.punch?'present':['sick','private'].includes(c.contact)?c.contact:'unknown';return {kind,label:{present:'出席',sick:'欠席（病気）',private:'欠席（私用）',unknown:'未確認'}[kind],basis:c.staff!=='unknown'?'職員確認':c.punch?'登園打刻':c.contact!=='none'?'欠席連絡':'根拠なし'};},
    values:s=>({title:s.title||'',time:s.time||'',location:s.location||'',body:s.body||''}),
    entry(s){return {id:s.id,source:clone(s),values:this.values(s),excluded:false};},
    sick(c){return {id:c.id,className:c.className,name:c.name,diagnosis:c.diagnosis||'',sourceDiagnosis:c.diagnosis||'',sourceLabel:c.sourceLabel,basis:F.verdict(c).basis};},
    counts(data,classes=[]){return [...new Set([...classes,...(data||[]).map(c=>c.className)])].map(className=>{const rows=(data||[]).filter(c=>c.className===className),kinds=rows.map(c=>this.verdict(c).kind);return {className,enrolled:rows.length,present:kinds.filter(x=>x==='present').length,sick:kinds.filter(x=>x==='sick').length,private:kinds.filter(x=>x==='private').length,unknown:kinds.filter(x=>x==='unknown').length};});}
  };
  const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const labels={draft:'下書き',pending:'確認待ち',returned:'差戻し',approved:'確定済み',revising:'改訂中',cancelled:'取消済み'};
  const app=$('#diary-app'),dialog=$('#dialog');
  let store={records:boot.records},date=boot.date,draft=clone(boot.document),lastSaved=clone(draft),source={roster:[],plans:[],messages:[]},view=boot.view,dirty=false,errors=[],toastTimer=null,oldRecord=null,busy=false,weatherLoading=false;
  let weatherError='',listContext=readListContext(),listFilter=listContext?.filter||'all';
  const active=(d=draft)=>boot.user.canEdit&&['draft','returned','revising'].includes(d.status);
  const actor=()=>boot.user.name,role=boot.user.canApprove?'approver':'writer',transfer='select';
  const time=()=>new Date().toLocaleString('ja-JP',{timeZone:'Asia/Tokyo',hour12:false});
  const bodyKeys=['facility','writer','weather','weatherSource','weatherManual','open','closedReason','attendance','attendanceSource','attendanceAt','sick','staff','plans','messages','plansChecked','messagesChecked'];
  async function api(url,options={}){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
    try{
      const response=await fetch(url,{credentials:'same-origin',cache:'no-store',...options,signal:controller.signal,headers:{'Accept':'application/json','Content-Type':'application/json','X-CSRF-Token':$('meta[name="csrf-token"]')?.content||'',...(options.headers||{})}});
      let value;try{value=await response.json();}catch{throw new Error('応答を確認できません。ログイン状態と接続を確認してください。入力内容は保持しています。');}
      if(!response.ok)throw new Error(typeof value.detail==='string'?value.detail:'処理できませんでした。入力内容を確認してください。');
      return value;
    }catch(error){if(error.name==='AbortError'||error instanceof TypeError)throw new Error('通信できませんでした。入力内容は保持しています。保存結果が不明な場合は、内容を控えてから再読込してください。');throw error;}finally{clearTimeout(timer);}
  }
  async function sendMutation(action,reason='',nextView=view){
    if(busy)return false;busy=true;app.inert=true;app.setAttribute('aria-busy','true');
    const payload={action,reason,version:draft.version};
    if(['save','submit'].includes(action))payload.body=Object.fromEntries(bodyKeys.map(k=>[k,draft[k]??null]));
    try{
      const next=await api('/garden-diary/api/'+date,{method:'POST',body:JSON.stringify(payload)});
      draft=next;lastSaved=clone(next);store.records[date]=clone(next);dirty=false;errors=[];view=nextView;render();
      if(action==='save')restoreEditor();
      toast('保存しました。');return true;
    }catch(error){if(dialog.open&&$('#reason-error'))$('#reason-error').textContent=error.message;else setError([error.message]);return false;}
    finally{busy=false;app.inert=false;app.removeAttribute('aria-busy');}
  }
  const stamp=d=>d?`${d.replace(/-/g,'/')}（${'日月火水木金土'[new Date(d+'T12:00:00Z').getUTCDay()]}）`:'';
  const badge=(s,kind='')=>`<span class="badge ${kind}">${esc(s)}</span>`;
  const btn=(action,text,extra='',cls='')=>`<button type="button" data-action="${action}" ${extra} class="${cls}">${text}</button>`;
  const stateBadge=d=>badge(labels[d.status],d.status==='approved'?'success':d.status==='pending'?'purple':d.status==='cancelled'?'danger':'');
  const totals=(data=draft.attendance)=>F.counts(data).reduce((a,c)=>{for(const k of ['enrolled','present','sick','private','unknown'])a[k]+=c[k];return a;},{enrolled:0,present:0,sick:0,private:0,unknown:0});
  const changed=e=>e.source&&['title','time','location','body'].some(key=>(e.values[key]||'')!==(e.source[key]||''));
  const sourceContent=s=>Object.fromEntries(Object.entries(s||{}).filter(([key])=>!['signature','fetchedAt','fetchedBy','fetchedById'].includes(key)).sort(([a],[b])=>a.localeCompare(b)));
  function toast(s){clearTimeout(toastTimer);$('#toast').textContent=s;$('#toast').hidden=false;toastTimer=setTimeout(()=>$('#toast').hidden=true,4300);}
  function autosize(){for(const e of $$('textarea',app)){e.style.height='auto';e.style.height=Math.max(e.scrollHeight,76)+'px';}}
  function touch(){dirty=true;$('#toast').hidden=true;for(const e of $$('.save-state'))e.textContent='未保存の変更があります';}
  // Keep the last edited control, not the footer button that took focus.
  // Entry IDs remain stable even when rows are inserted, removed or reordered.
  const editFields='[data-field],[data-staff-text],[data-staff-none],[data-sick],[data-entry]';
  let lastField=null,editorPoint=null,previewOrigin='edit';
  function trackField(el){
    if(!el.matches(editFields))return;
    lastField=['data-field','data-staff-text','data-staff-none','data-sick','data-sick-field','data-entry','data-kind','data-id']
      .filter(key=>el.hasAttribute(key))
      .map(key=>'['+key+'="'+CSS.escape(el.getAttribute(key))+'"]').join('');
  }
  app.addEventListener('focusin',event=>trackField(event.target));
  function viewport(){
    const vv=window.visualViewport;
    const top=Math.max(vv?.offsetTop||0,...$$('header.sticky,.sb-viewbar').map(el=>el.offsetHeight))+10;
    const footerTop=innerHeight-($('.footer-bar',app)?.offsetHeight||0);
    const bottom=Math.min(footerTop,vv?vv.height+vv.offsetTop:innerHeight)-12;
    return {top,bottom};
  }
  function focusInView(el,preferred){
    if(!el||el.disabled)return;
    el.focus({preventScroll:true});
    const {top,bottom}=viewport(),box=el.getBoundingClientRect();
    const center=(top+bottom-box.height)/2;
    const fits=box.height<=bottom-top;
    const y=fits?Math.max(top,Math.min(preferred??center,bottom-box.height))
      :Math.min(top,Math.max(preferred??top,bottom-box.height));
    window.scrollBy(0,box.top-y);
  }
  let previousWidth=innerWidth,resizeFrame=0;
  function fitEditor(){
    cancelAnimationFrame(resizeFrame);
    resizeFrame=requestAnimationFrame(()=>{
      const el=document.activeElement;
      if(view!=='edit'||dialog.open||busy)return;
      if(previousWidth!==innerWidth){previousWidth=innerWidth;autosize();}
      if(app.contains(el)&&el.matches(editFields))focusInView(el,el.getBoundingClientRect().top);
    });
  }
  window.addEventListener('resize',fitEditor);
  window.visualViewport?.addEventListener('resize',fitEditor);
  function rememberEditor(){
    const el=lastField&&$(lastField,app);
    editorPoint={y:window.scrollY};
    if(!el||el.disabled)return;
    const box=el.getBoundingClientRect(),{top,bottom}=viewport();
    if(box.bottom<=top||box.top>=bottom)return;
    Object.assign(editorPoint,{field:lastField,top:box.top,start:el.selectionStart,end:el.selectionEnd,
      direction:el.selectionDirection,inner:el.scrollTop,left:el.scrollLeft});
  }
  function restoreEditor(){
    const point=editorPoint;
    // Save temporarily marks the editor inert. Focus once it is interactive.
    requestAnimationFrame(()=>{
      if(!point||view!=='edit'||point!==editorPoint)return;
      const el=point.field&&$(point.field,app);
      if(!el||el.disabled){window.scrollTo(0,point.y);return;}
      if(point.start!=null&&el.setSelectionRange){
        el.setSelectionRange(point.start,point.end,point.direction);
        el.scrollTop=point.inner;el.scrollLeft=point.left;
      }
      focusInView(el,point.top);
      const notice=$('#toast');
      if(!notice.hidden&&notice.getBoundingClientRect().bottom>el.getBoundingClientRect().top){
        notice.hidden=true; // The footer also displays the latest save time.
      }
    });
  }
  function errorLink(issue,i){
    if(typeof issue==='string')return '<li>'+esc(issue)+'</li>';
    return '<li>'+btn('visit-error',esc(issue.message),'data-error-index="'+i+'"','text-button')+'</li>';
  }
  function paintErrors(){
    const summary=$('#errors',app);
    if(!summary)return;
    for(const note of $$('[data-diary-error]',app))note.remove();
    for(const el of $$('[data-diary-invalid]',app)){
      delete el.dataset.diaryInvalid;
      el.removeAttribute('aria-invalid');el.removeAttribute('aria-errormessage');
    }
    if(!errors.length){summary.remove();return;}
    $('ul',summary).innerHTML=errors.map(errorLink).join('');
    errors.forEach(({target,message},i)=>{
      const el=target&&$(target,app);
      if(!el)return;
      const note=document.createElement('div');
      note.id='diary-error-'+i;note.dataset.diaryError='';
      note.innerHTML='<span>'+esc(message)+'</span>';
      if(errors.length>1)note.innerHTML+=btn('visit-error','次の項目へ（'+(i+1)+' / '+errors.length+'）',
        'data-error-index="'+((i+1)%errors.length)+'"','text-button');
      el.dataset.diaryInvalid='';el.setAttribute('aria-invalid','true');
      el.setAttribute('aria-errormessage',note.id);
      (el.closest('.section-head')||el.closest('label')||el).after(note);
    });
  }
  function visitError(i){
    const target=errors[i]?.target;
    focusInView((target&&$(target,app))||$('#errors'));
  }
  function setError(items){
    errors=items;render();
    requestAnimationFrame(()=>{if(errors.length)visitError(0);});
  }
  function updateErrors(el){
    if(!errors[0]?.target)return; // Preserve server and conflict messages.
    const next=validate();
    if(next.length===errors.length&&next.every((issue,i)=>issue.target===errors[i].target))return;
    const y=el.getBoundingClientRect().top;
    errors=next;paintErrors();
    window.scrollBy(0,el.getBoundingClientRect().top-y);
  }
  function modal(title,content,buttons){
    if(dialog.open)dialog.close();
    dialog.innerHTML=`<div class="dialog-head"><h2 id="dialog-title">${esc(title)}</h2><button type="button" id="dialog-close" aria-label="閉じる">×</button></div><div class="dialog-body">${content}</div><div class="dialog-foot">${buttons.map((b,i)=>`<button type="button" id="dialog-btn-${i}" class="${b.cls||''}">${b.text}</button>`).join('')}</div>`;
    $('#dialog-close').onclick=()=>dialog.close();buttons.forEach((b,i)=>$('#dialog-btn-'+i).onclick=b.fn);dialog.showModal();
  }
  function ask(title,body,yes,options={}){
    modal(title,`<p>${esc(body)}</p>${options.reason?'<label class="field" style="margin-top:14px">理由<textarea id="reason" rows="3"></textarea></label><p id="reason-error" class="field-error" role="alert"></p>':''}`,[
      {text:'取り消す',fn:()=>dialog.close()},
      {text:options.text||'変更する',cls:options.danger?'danger':'primary',fn:async()=>{const reason=options.reason?$('#reason').value.trim():'';if(options.reason&&!reason){$('#reason-error').textContent='理由を記入してください。';$('#reason').focus();return;}const saved=await yes(reason);if(saved!==false)dialog.close();}}
    ]);
  }
  function go(fn){
    if(!dirty){fn();return;}
    modal('未保存の変更があります','<p>保存せずに移動すると、変更した内容は破棄されます。</p>',[
      {text:'入力を続ける',fn:()=>dialog.close()},
      {text:'破棄して移動',cls:'danger',fn:()=>{dialog.close();dirty=false;draft=clone(lastSaved);fn();}}
    ]);
  }
  // Only navigation context crosses documents. Diary values never enter the
  // URL, history state or web storage. A fresh server-rendered month's records
  // determine which dates still match after a save or status change.
  function readListContext(){
    const params=new URLSearchParams(location.hash.slice(1));
    const month=params.get('diaryMonth'),filter=params.get('filter');
    if(!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)||+month.slice(0,4)<1940||+month.slice(0,4)>2100)return null;
    if(view==='list'&&month!==boot.month)return null;
    const row=params.get('row'),top=Number(params.get('top'));
    const ctx={month,filter:['all','missing',...Object.keys(labels)].includes(filter)?filter:'all'};
    if(/^\d{4}-\d\d-\d\d$/.test(row)&&row.startsWith(month+'-')&&Number.isFinite(top)){
      ctx.row=row;ctx.top=top;
    }
    return ctx;
  }
  function listHash(ctx){
    if(!ctx)return '';
    const params=new URLSearchParams({diaryMonth:ctx.month,filter:ctx.filter});
    if(ctx.row){params.set('row',ctx.row);params.set('top',Math.round(ctx.top));}
    return '#'+params;
  }
  function listURL(month,ctx){
    return '/garden-diary/?month='+encodeURIComponent(month)+listHash(ctx);
  }
  function rememberList(row){
    listContext={month:boot.month,filter:listFilter};
    if(row){
      listContext.row=row.dataset.date;
      listContext.top=row.getBoundingClientRect().top;
    }
    window.history.replaceState(window.history.state,'',listURL(boot.month,listContext));
  }
  function restoreList(){
    // Browser form restoration can run after script startup. Rebuild the
    // select and rows together, then place the matching button in view.
    render();
    const row=listContext?.row&&$('[data-date="'+listContext.row+'"]',app);
    if(row)focusInView(row,listContext.top);
    else if(listContext?.row)window.scrollTo(0,0);
  }
  function navigateDate(next){
    if(!/^\d{4}-\d{2}-\d{2}$/.test(next)||(next===date&&view!=='list'))return;
    if(view==='list')rememberList($('[data-date="'+next+'"]',app));
    go(()=>{dirty=false;window.location.assign('/garden-diary/?date='+encodeURIComponent(next)+listHash(listContext));});
    const input=$('#target-date');if(input)input.value=date;
  }
  function validate(){
    const list=[];
    const add=(message,target)=>list.push({message,target});
    if(!draft.writer.trim())add('記録者を記入してください。','[data-field="writer"]');
    if(!draft.facility.trim())add('園名を記入してください。','[data-field="facility"]');
    if(date>TODAY)add('未来日の園日誌は下書きまで保存できます。確認依頼・確定はできません。','#target-date');
    if(!draft.open&&!draft.closedReason.trim())add('休園理由を記入してください。','[data-field="closedReason"]');
    if(draft.open){
      if(draft.attendance===null)add('園児の出欠を取得してください。','[data-action="attendance"]');
      if(totals().sick!==draft.sick.length)add('病気欠席の人数と一覧が一致していません。出欠を再取得してください。','[data-action="attendance"]');
    }else if(draft.attendance&&totals().present)add('出席の記録があるため休園として確定できません。出欠と開園区分を確認してください。','[data-field="open"]');
    draft.staff.forEach((s,i)=>{
      if(!s.none&&!s.text.trim())add(`職員の「${s.type}」を記入するか「該当なし」にしてください。`,'[data-staff-text="'+i+'"]');
    });
    if(!draft.plansChecked)add('カレンダー予定を取得するか「該当なし」を確認してください。','[data-action="import"][data-kind="plans"]');
    if(!draft.messagesChecked)add('伝達事項を取得するか「該当なし」を確認してください。','[data-action="import"][data-kind="messages"]');
    for(const e of draft.plans)if(!e.excluded&&!e.values.title.trim())add('予定名が空欄の行があります。','[data-entry="title"][data-kind="plans"][data-id="'+CSS.escape(e.id)+'"]');
    for(const e of draft.messages)if(!e.excluded&&!e.values.body.trim())add('伝達事項の本文が空欄の行があります。','[data-entry="body"][data-kind="messages"][data-id="'+CSS.escape(e.id)+'"]');
    return list;
  }
  function section(n,title,body,actions='',note=''){
    return `<section class="gd-section" id="section-${n}"><div class="section-head"><div class="section-title"><span class="section-number">${n}</span><h2>${title}</h2></div><div class="actions">${actions}</div></div><div class="section-body">${note?`<p class="muted section-note">${note}</p>`:''}${body}</div></section>`;
  }
  function field(label,key,value,type='text',extra=''){
    return `<label class="field">${label}<input type="${type}" data-field="${key}" value="${esc(value)}" ${extra}></label>`;
  }
  function weatherStatus(d=draft){return d.weatherSource?(d.weatherManual?'手修正':'API取得'):(d.weather?'手入力':d.weatherManual?'手修正（空欄）':'未取得');}
  function weatherDetails(d=draft){
    const s=d.weatherSource;
    return s?`<p>取得値：${esc(s.label)} · <a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer">${esc(s.provider)}</a> · <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noopener noreferrer">CC BY 4.0</a></p><p>対象：${esc(s.targetAt)}<br>取得：${esc(s.fetchedAt)}</p>`:'<p>天気を取得するか、手入力してください。</p>';
  }
  function weatherField(){
    return `<div class="weather-field">${field('天候','weather',draft.weather,'text','placeholder="晴れのち雨 など" aria-describedby="weather-description weather-error"')}<div class="actions weather-actions"><span id="weather-status">${badge(weatherStatus(),draft.weatherManual?'purple':'')}</span>${btn('weather-fetch',draft.weatherSource?'天気を再取得':'天気を取得','','small')}<span id="weather-reset" ${draft.weatherSource&&draft.weatherManual?'':'hidden'}>${btn('weather-reset','取得値に戻す','','small')}</span></div><div id="weather-description" class="muted weather-info">${weatherDetails()}<p>取得値は気象モデルによる参考値です。実際の天候に合わせて修正できます。</p></div><p id="weather-error" class="field-error" role="alert" ${weatherError?'':'hidden'}>${esc(weatherError)}</p></div>`;
  }
  async function fetchWeather(){
    if(!active()||view!=='edit')return;
    if(weatherLoading)return;weatherLoading=true;
    const control=$('[data-action="weather-fetch"]');if(control)control.disabled=true;
    let latest;
    try{latest=await api('/garden-diary/api/'+date+'/weather');weatherError='';}
    catch(error){weatherError=error.message;render();return;}
    finally{weatherLoading=false;const button=$('[data-action="weather-fetch"]');if(button)button.disabled=false;}
    const apply=()=>{draft.weather=latest.label;draft.weatherSource=clone(latest);draft.weatherManual=false;touch();render();toast('天気を反映しました。下書き保存で保存します。');};
    // Never replace manual text, including an intentional blank, without a choice.
    if(draft.weatherManual||(draft.weather&&draft.weather!==latest.label)){
      render();modal('取得した天気を反映しますか',`<div class="diff"><div><strong>現在の日誌</strong><p>${esc(draft.weather||'空欄')}</p></div><div><strong>今回取得した天気</strong><p>${esc(latest.label)}</p></div></div><p class="muted weather-info">${esc(latest.provider)} · 対象 ${esc(latest.targetAt)}</p><p>置き換えた後も手修正できます。下書き保存までは保存されません。</p>`,[
        {text:'現在の記載を保持',fn:()=>dialog.close()},
        {text:'取得した天気に置き換える',cls:'primary',fn:()=>{dialog.close();apply();}}
      ]);
    }else apply();
  }
  function attendanceTable(d=draft){
    if(d.attendance===null)return '<div class="empty"><p>出欠はまだ取得していません。</p>'+btn('attendance','出欠を取得','','primary')+'</div>';
    const rows=F.counts(d.attendance,d.attendanceSource?.classes||[]),sum=totals(d.attendance);
    const tr=(r,footer=false)=>`<tr><${footer?'td':'th'} scope="row">${esc(r.className||'合計')}</${footer?'td':'th'}><td class="num">${r.enrolled}</td><td class="num">${r.present}</td><td class="num">${r.sick+r.private}</td><td class="num">${r.unknown?badge(r.unknown+'','warn'):0}</td></tr>`;
    return `<div class="table-wrap"><table class="attendance-table"><thead><tr><th>クラス</th><th class="num">在籍</th><th class="num">出席</th><th class="num">欠席</th><th class="num">未確認</th></tr></thead><tbody>${rows.map(r=>tr(r)).join('')}</tbody><tfoot>${tr(sum,true)}</tfoot></table></div><div class="roster-notes"><span>欠席内訳：病気 ${sum.sick}人／私用 ${sum.private}人</span><span>取得：${esc(d.attendanceAt||'未取得')}</span></div>${d.attendanceSource?.warnings?.length?`<details class="notice warn"><summary>在籍・所属の確認事項（${d.attendanceSource.warnings.length}件）</summary>${d.attendanceSource.warnings.map(w=>`<p>${esc(w)}</p>`).join('')}</details>`:''}`;
  }
  function sickTable(){
    if(draft.attendance===null)return '<div class="empty">出欠を取得すると、病気欠席の子どもが表示されます。</div>';
    if(!draft.sick.length)return '<div class="empty">病気欠席の子どもはいません。</div>';
    return `<table class="sick-table"><thead><tr><th class="class-col">クラス</th><th class="name-col">氏名</th><th class="diagnosis-col">病名</th></tr></thead><tbody>${draft.sick.map(c=>`<tr><td data-label="クラス"><input aria-label="${esc(c.name)}のクラス" data-sick="${c.id}" data-sick-field="className" value="${esc(c.className)}"></td><td data-label="氏名"><input aria-label="${esc(c.name)}の氏名" data-sick="${c.id}" data-sick-field="name" value="${esc(c.name)}"></td><td data-label="病名"><input aria-label="${esc(c.name)}の病名" data-sick="${c.id}" data-sick-field="diagnosis" value="${esc(c.diagnosis)}" placeholder="未確認（後から記入できます）"><p class="muted" style="margin-top:5px">${esc(c.sourceLabel)} · ${esc(c.basis)}${c.diagnosis!==c.sourceDiagnosis?' · 日誌で修正':''}</p></td></tr>`).join('')}</tbody></table>`;
  }
  function entryHtml(e,kind,i){
    const v=e.values,s=e.source,attrs=`data-kind="${kind}" data-id="${esc(e.id)}"`;
    const input=(label,key)=>`<label class="field">${label}<input ${attrs} data-entry="${key}" value="${esc(v[key])}"></label>`;
    return `<article class="entry" data-row="${esc(e.id)}"><div class="row-head"><div>${badge(s?(kind==='plans'?'予定から転記':'タイムラインから転記'):'日誌で追加')}${s?.at==='中止'?' '+badge('中止','warn'):''} <span data-edited="${esc(e.id)}">${changed(e)?badge('日誌で修正','purple'):''}</span></div><div class="entry-controls">${s?btn('original','転記元を見る',attrs,'small')+btn('reset-entry','転記時に戻す',attrs,'small'):''}${btn('exclude','除外',attrs,'small')}</div></div>${s?`<p class="entry-source">${esc(s.origin)}${s.author?' · '+esc(s.author):''} · ${esc(s.at)}${s.parentId?' · 返信':''}</p>`:''}${kind==='plans'?`<div class="grid two">${input('予定名','title')}${input('時間／終日','time')}${input('場所','location')}</div>`:''}<label class="field">${kind==='plans'?'内容・実施結果':'伝達内容'}<textarea ${attrs} data-entry="body" rows="3">${esc(v.body)}</textarea></label>${s?.parent?`<details class="muted" style="margin-top:8px"><summary>返信元の文脈</summary><p>${esc(s.parent)}</p></details>`:''}</article>`;
  }
  function entries(kind){
    const list=draft[kind],visible=list.filter(e=>!e.excluded),checked=draft[kind+'Checked'];
    const empty=`<div class="empty"><p>${checked?'記載する'+(kind==='plans'?'予定':'伝達事項')+'はありません。':'まだ'+(kind==='plans'?'予定':'伝達事項')+'を取り込んでいません。'}</p>${btn('import',kind==='plans'?'カレンダーから転記':'タイムラインから転記',`data-kind="${kind}"`,'primary')} ${btn('none','該当なしにする',`data-kind="${kind}"`)}</div>`;
    const removed=list.filter(e=>e.excluded);
    return (visible.length?visible.map((e,i)=>entryHtml(e,kind,i)).join(''):empty)+(removed.length?`<details class="removed"><summary>除外した${removed.length}件を表示</summary>${removed.map(e=>`<div class="removed-row"><span>${esc(e.values.title||e.values.body.slice(0,65))}</span>${btn('restore','復元',`data-kind="${kind}" data-id="${esc(e.id)}"`,'small')}</div>`).join('')}</details>`:'');
  }
  function history(d=draft){return (d.history.length?`<ul class="history">${d.history.slice().reverse().map(h=>`<li><strong>${esc(h.action)}</strong>${esc(h.actor)}<span>${esc(h.at)}</span>${h.reason?`<p>${esc(h.reason)}</p>`:''}</li>`).join('')}</ul>`:'<p class="muted">まだ保存・確認の履歴はありません。</p>')+(d.previousVersions?.length?`<div class="actions" style="margin-top:12px">${d.previousVersions.map(v=>btn('old-version',`旧確定版（第${v.revision}版）を見る`,`data-revision="${v.revision}"`,'small')).join('')}</div>`:'');}
  function editForm(){
    const basics=`<div class="grid three">${field('園名','facility',draft.facility)}${weatherField()}${field('記録者（記載者印に対応）','writer',draft.writer)}<label class="field">開園区分<select data-field="open"><option value="true" ${draft.open?'selected':''}>開園</option><option value="false" ${!draft.open?'selected':''}>休園</option></select></label><div class="signature"><span class="muted">園長確認（園長認印に対応）</span><strong>未確認</strong><span class="muted">確認者が確定したときに記録</span></div></div>${!draft.open?`<div style="margin-top:16px">${field('休園理由','closedReason',draft.closedReason)}</div>`:''}`;
    const staff=`<div class="staff-grid">${draft.staff.map((s,i)=>`<div class="staff-field"><div><strong>${esc(s.type)}</strong><label class="check muted"><input type="checkbox" data-staff-none="${i}" ${s.none?'checked':''}>該当なし</label></div><textarea aria-label="${esc(s.type)}の職員・時間など" data-staff-text="${i}" ${s.none?'disabled':''} placeholder="対象者・必要な時間など">${esc(s.text)}</textarea></div>`).join('')}</div>`;
    return section(1,'基本情報',basics)+section(2,'園児の出欠',attendanceTable(),btn('attendance',draft.attendance===null?'出欠を取得':'出欠を再取得')+btn('attendance-detail','判定の内訳を見る'),'職員確認 → 登園打刻 → 欠席連絡の順で判定します。未確認の子どもがいても、その人数を残して確認を依頼できます。')+section(3,'病気欠席者',sickTable(),'','病名が分からない子どもも表示します。病名の記入・訂正は、この園日誌に保存します。')+section(4,'職員の勤務',staff,'','勤務表等を確認して記入してください。')+section(5,'行事・子育てひろば',entries('plans'),btn('import','カレンダーから転記','data-kind="plans"')+btn('manual','手入力で追加','data-kind="plans"'),'予定を転記した後、内容・実施結果を修正できます。')+section(6,'伝達事項',entries('messages'),btn('import','タイムラインから転記','data-kind="messages"')+btn('manual','手入力で追加','data-kind="messages"'),'朝礼の時間帯に限らず、その日に共有された連絡を記録します。')+section(7,'記録・確認の履歴',history(),draft.savedAt&&draft.status!=='revising'?btn('cancel-record','日誌を取り消す','','small danger'):'');
  }
  function printSheet(d=draft){
    const roster=d.attendance===null?'<p>未取得</p>':attendanceTable(d);
    const sick=d.sick.length?`<table><thead><tr><th>クラス</th><th>氏名</th><th>病名</th></tr></thead><tbody>${d.sick.map(c=>`<tr><td>${esc(c.className)}</td><td>${esc(c.name)}</td><td>${esc(c.diagnosis||'未確認')}</td></tr>`).join('')}</tbody></table>`:'<p>該当なし</p>';
    const body=kind=>{const rows=d[kind].filter(e=>!e.excluded);return rows.length?rows.map(e=>`<div class="print-row">${kind==='plans'?`<strong>${esc(e.values.title)}</strong><p class="muted">${esc(e.values.time)}${e.values.location?' ／ '+esc(e.values.location):''} · ${esc(e.source?.at||'日誌で追加')}</p>`:`<p class="muted">${e.source?esc(e.source.at+' '+(e.source.author||'')+' '+e.source.origin):'日誌で追加'}</p>`}<p class="print-text">${esc(e.values.body)}</p>${e.source?.parent?`<p class="muted print-text">${esc(e.source.parent)}</p>`:''}</div>`).join(''):`<p>${d[kind+'Checked']?'該当なし':'未確認'}</p>`;};
    return `<article class="print-sheet"><div class="print-title"><h2>園日誌</h2><span>${esc(d.facility)}</span></div><div class="print-meta"><strong>${stamp(d.date)}</strong><span>天候：${esc(d.weather||'未記入')}</span><span>${d.open?'開園':'休園'}</span><span>${labels[d.status]} · 第${d.revision}版</span></div>${d.weatherSource?`<div class="muted print-weather">${weatherDetails(d)}<p>${d.weatherManual?'職員が天候を修正 · ':''}気象モデルによる参考値</p></div>`:''}${!d.open?`<p class="print-text">休園理由：${esc(d.closedReason)}</p>`:''}<div class="print-signs"><div>記録者（記載者印）<br><strong>${esc(d.writer||'未記入')}</strong></div><div>確認者（園長認印）<br><strong>${esc(d.approver||'未確認')}</strong>${d.approvedAt?'<br>'+esc(d.approvedAt):''}</div></div><section class="print-section"><h3>園児の出欠</h3>${roster}</section><section class="print-section"><h3>病気欠席者</h3>${sick}</section><section class="print-section"><h3>職員の勤務</h3><table><tbody>${d.staff.map(s=>`<tr><th>${esc(s.type)}</th><td class="print-text">${esc(s.none?'該当なし':s.text||'未記入')}</td></tr>`).join('')}</tbody></table></section><section class="print-section"><h3>行事・子育てひろば</h3>${body('plans')}</section><section class="print-section"><h3>伝達事項</h3>${body('messages')}</section><p class="muted" style="margin-top:25px">${esc(d.savedAt||'未保存')} · 出力：${esc(time())}</p></article>`;
  }
  function footer(){
    let actions='';
    if(view==='print'||view==='old')actions=btn('back','戻る')+btn('print','印刷する');
    else if(!boot.user.canEdit)actions='<span class="muted">閲覧専用</span>';
    else if(view==='edit')actions=btn('save','下書き保存')+btn('review','確認へ進む','','primary');
    else if(view==='review')actions=btn('edit','入力に戻る')+btn('submit','確認を依頼','','primary');
    else if(draft.status==='pending')actions=(draft.canWithdraw?btn('withdraw','依頼を取り下げる'):'')+(boot.user.canApprove?btn('return','差し戻す')+btn('approve','確定する','','primary'):'');
    else if(draft.status==='approved')actions=btn('revise','訂正する','','primary')+(boot.user.canApprove?btn('cancel-record','日誌を取り消す','','danger'):'');
    else if(draft.status==='cancelled')actions=btn('recreate','同じ日の日誌を作り直す');
    else actions=btn('edit','編集する','','primary');
    return `<div class="footer-bar"><div class="save-state">${dirty?'未保存の変更があります':draft.savedAt?'最終保存：'+esc(draft.savedAt):'まだ保存していません'}</div><div class="actions">${actions}</div></div>`;
  }
  function listView(){
    const days=boot.days.filter(day=>listFilter==='all'||(store.records[day]?.status||'missing')===listFilter);
    return `<div class="page-head"><div><p class="eyebrow">日々の園の記録</p><h1>園日誌</h1><p class="muted">${esc(boot.month)} · 未作成の日も表示します</p></div><div class="actions">${btn('today','今日の園日誌','','primary')}${boot.user.canApprove?'<a href="/garden-diary/settings">園日誌の設定</a>':''}</div></div><div class="notice no-print"><div class="actions"><a href="${esc(listURL(boot.previousMonth,{month:boot.previousMonth,filter:listFilter}))}">前月</a><label class="field">対象月<input type="month" autocomplete="off" id="list-month" value="${boot.month}"></label><a href="${esc(listURL(boot.nextMonth,{month:boot.nextMonth,filter:listFilter}))}">翌月</a><label class="field">状態<select autocomplete="off" id="list-filter">${Object.entries({all:'すべて',missing:'未作成',...labels}).map(([v,l])=>`<option value="${v}" ${listFilter===v?'selected':''}>${l}</option>`).join('')}</select></label></div></div><div class="gd-section"><div class="table-wrap"><table class="list-table"><thead><tr><th>対象日</th><th>状態</th><th>記録者</th><th></th></tr></thead><tbody>${days.map(day=>{const d=store.records[day];return `<tr><td>${stamp(day)}${d&&!d.open?'<br>休園':''}</td><td>${d?stateBadge(d):badge('未作成')}</td><td>${esc(d?.writer||'—')}</td><td>${btn('open-date',d?'開く':boot.user.canEdit?'作成する':'見る',`data-date="${day}"`,'small')}</td></tr>`;}).join('')}</tbody></table>${days.length?'':'<p class="empty">該当する日誌はありません。</p>'}</div></div>`;
  }
  function render(){
    app.dataset.printPreview=String(view==='print'||view==='old');
    if(view==='list'){app.innerHTML=listView();return;}
    if(errors[0]?.target)errors=validate();
    const isRevision=draft.confirmed&&['revising','returned','pending'].includes(draft.status);
    const heading=view==='review'?'園日誌の確認':view==='print'?'印刷プレビュー':view==='old'?'旧確定版':'園日誌';
    app.innerHTML=`<div class="page-head no-print"><div><p class="eyebrow">園全体の一日の記録</p><h1>${heading} ${stateBadge(draft)}</h1><p class="muted">${stamp(date)} · 第${draft.revision}版</p></div><div class="actions">${btn('list','日付一覧')}<label class="field">別の日を開く<input type="date" id="target-date" autocomplete="off" value="${date}" aria-label="対象日を開く"></label>${view==='print'?'':btn('preview','印刷プレビュー')}</div></div>${errors.length?`<div id="errors" class="notice error no-print" role="alert" tabindex="-1"><strong>内容を確認してください</strong><ul></ul></div>`:''}${isRevision?`<div class="notice warn no-print">確定済みの第${draft.confirmed?.revision||1}版を残して訂正中です。 ${btn('old','旧確定版を見る','','small')} ${boot.user.canEdit&&['revising','returned'].includes(draft.status)?btn('cancel-revision','改訂を中止','','small'):''}</div>`:''}${draft.status==='cancelled'?'<div class="notice error no-print">この園日誌は取り消されています。履歴と記載内容は保持しています。</div>':''}${view==='review'?'<div class="notice no-print">全項目を確認してください。ここを開いただけでは保存・確認依頼は完了しません。</div>':''}${view==='read'&&draft.status==='pending'?`<div class="notice no-print">${role==='approver'?'内容を確認し、確定または差戻しを選択してください。':'園長・確認者の確認待ちです。編集する場合は依頼を取り下げます。'}</div>`:''}${view==='edit'?editForm():printSheet(view==='old'&&oldRecord?oldRecord:draft)}${view==='read'?section(7,'記録・確認の履歴',history()):''}${footer()}`;
    autosize();paintErrors();
  }
  async function importEntries(kind){
    const latest=await api('/garden-diary/api/'+date+'/sources/'+kind);
    source[kind]=latest;
    for(const old of draft[kind])if(old.source&&!latest.some(s=>s.id===old.id))source[kind].push({...clone(old.source),deleted:true});
    let range='today',query='';const isPlans=kind==='plans';
    const collection=()=>source[isPlans?'plans':'messages'].filter(s=>!s.deleted&&(range==='all'||s.date===date)&&(!query||[s.title,s.body,s.author,s.origin].join(' ').includes(query)));
    const choices=new Map();
    function initialize(s){if(choices.has(s.id))return;const e=draft[kind].find(x=>x.id===s.id);choices.set(s.id,{selected:e?!e.excluded:isPlans||transfer==='all',mode:e?'keep':'latest'});}
    function draw(){
      const records=collection();records.forEach(initialize);
      const deleted=draft[kind].filter(e=>e.source&&source[isPlans?'plans':'messages'].some(s=>s.id===e.id&&s.deleted));
      for(const e of deleted)if(!choices.has(e.id))choices.set(e.id,{selected:!e.excluded,mode:'keep'});
      const row=s=>{const e=draft[kind].find(x=>x.id===s.id),c=choices.get(s.id),updated=e&&JSON.stringify(sourceContent(e.source))!==JSON.stringify(sourceContent(s));
        return `<div class="candidate"><div class="candidate-head"><label class="check"><input type="checkbox" data-candidate="${esc(s.id)}" ${c.selected?'checked':''}><strong>${esc(isPlans?s.title:s.at+' '+s.author)}</strong></label>${badge(e?(e.excluded?'日誌から除外済み':changed(e)?'日誌で修正済み':'転記済み'):'新規',changed(e||{})?'purple':'')}${updated?badge('元の内容が変更','warn'):''}${s.at==='中止'?badge('中止','warn'):''}</div><p class="muted">${esc(s.origin)}${isPlans?' · '+esc(s.time)+' · '+esc(s.location):''}</p><p class="candidate-body">${esc(s.body)}</p>${s.parent?`<details class="muted"><summary>返信元の投稿を確認する</summary><p>${esc(s.parent)}</p></details>`:''}${s.attachment?`<p class="muted">${esc(s.attachment)}</p>`:''}${e?`<label class="field">再取得時の扱い<select data-choice="${esc(s.id)}"><option value="keep" ${c.mode==='keep'?'selected':''}>日誌の編集内容を保持する</option><option value="latest" ${c.mode==='latest'?'selected':''}>元の最新内容を採用する</option></select></label>${updated||changed(e)?`<div class="diff"><div><strong>現在の日誌</strong><br>${esc(e.values.title||'')}${e.values.title?'\n':''}${esc(e.values.time||'')}${e.values.time?'\n':''}${esc(e.values.body)}</div><div><strong>元の最新内容</strong><br>${esc(s.title||'')}${s.title?'\n':''}${esc(s.time||'')}${s.time?'\n':''}${esc(s.body)}</div></div>`:''}`:''}</div>`;};
      const content=`<p class="muted" style="margin-bottom:12px">${stamp(date)} · 取得 ${esc(source[kind][0]?.fetchedAt||time())} · 候補 ${records.length}件 · ${isPlans?'全職員で共有している施設共用カレンダー':transfer==='all'?'新規候補を選択済みにしています':'必要な投稿・返信を選んでください'}</p><div class="dialog-tools">${!isPlans?`<label class="field">期間<select id="candidate-range"><option value="today" ${range==='today'?'selected':''}>対象日の投稿・返信</option><option value="all" ${range==='all'?'selected':''}>前日の投稿も含める</option></select></label>`:''}<label class="field">候補内を検索<input id="candidate-query" value="${esc(query)}" placeholder="本文・投稿者・予定名"></label><button id="candidate-search" type="button">検索</button><button id="candidate-all" type="button">表示中をすべて選ぶ</button></div><div id="candidates">${records.length?records.map(row).join(''):'<p class="empty">対象となる候補はありません。</p>'}${deleted.map(e=>`<div class="candidate"><label class="check"><input type="checkbox" data-candidate="${esc(e.id)}" ${choices.get(e.id).selected?'checked':''}>${badge('元は削除・対象外','warn')}日誌の記載を保持する</label><p class="candidate-body">${esc(e.values.title||e.values.body)}</p><p class="muted">チェックを外すと日誌から除外します。</p></div>`).join('')}</div>`;
      modal(isPlans?'カレンダー予定を転記':'タイムラインの伝達事項を転記',content,[{text:'取り消す',fn:()=>dialog.close()},{text:'選択内容を日誌に反映',cls:'primary',fn:()=>{
        for(const [id,c] of choices){const s=source[isPlans?'plans':'messages'].find(x=>x.id===id),e=draft[kind].find(x=>x.id===id);
          if(e){if(!c.selected)e.excluded=true;else{e.excluded=false;if(c.mode==='latest'&&s&&!s.deleted){e.source=clone(s);e.values=F.values(s);}}}
          else if(c.selected&&s&&!s.deleted)draft[kind].push(F.entry(s));
        }
        draft[kind+'Checked']=true;dialog.close();touch();errors=[];render();toast('編集中の日誌に反映しました。下書き保存で保存します。');
      }}]);
      for(const cb of $$('[data-candidate]',dialog))cb.onchange=()=>choices.get(cb.dataset.candidate).selected=cb.checked;
      for(const select of $$('[data-choice]',dialog))select.onchange=()=>choices.get(select.dataset.choice).mode=select.value;
      const rangeEl=$('#candidate-range');if(rangeEl)rangeEl.onchange=()=>{query=$('#candidate-query').value.trim();range=rangeEl.value;draw();};
      $('#candidate-search').onclick=()=>{query=$('#candidate-query').value.trim();draw();};
      $('#candidate-query').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();query=e.target.value.trim();draw();}};
      $('#candidate-all').onclick=()=>{for(const s of records)choices.get(s.id).selected=true;draw();};
    }
    draw();
  }
  async function attendance(){
    const receipt=await api('/garden-diary/api/'+date+'/sources/attendance');source.roster=receipt.rows;
    const before=totals(),after=totals(source.roster),latestSick=source.roster.filter(c=>F.verdict(c).kind==='sick').map(F.sick);
    const modified=latestSick.filter(c=>draft.sick.some(o=>o.id===c.id&&(o.diagnosis!==o.sourceDiagnosis||o.diagnosis!==c.diagnosis)));
    modal(draft.attendance===null?'出欠を取得':'出欠の再取得を確認',`<p>職員確認を優先した最新の出欠データです。出欠と病気欠席者を一緒に反映します。</p><div class="diff"><div><strong>日誌の取得済み人数</strong><br>出席 ${before.present}／欠席 ${before.sick+before.private}／未確認 ${before.unknown}</div><div><strong>最新の人数</strong><br>出席 ${after.present}／欠席 ${after.sick+after.private}／未確認 ${after.unknown}</div></div>${modified.map(c=>{const old=draft.sick.find(o=>o.id===c.id);return `<div class="candidate"><strong>${esc(c.className+' '+c.name)}</strong><div class="diff"><div>日誌の病名：${esc(old.diagnosis||'未確認')}</div><div>元の病名：${esc(c.diagnosis||'未確認')}</div></div><label class="field">病名の扱い<select data-diagnosis-choice="${c.id}"><option value="keep">日誌の病名を保持する</option><option value="latest">最新の病名を採用する</option></select></label></div>`;}).join('')}<p class="muted" style="margin-top:15px">病気欠席でなくなった子どもは一覧から外れます。確定済みの旧版は変更しません。</p>`,[{text:'取り消す',fn:()=>dialog.close()},{text:'日誌に反映',cls:'primary',fn:()=>{
      draft.sick=latestSick.map(c=>{const old=draft.sick.find(x=>x.id===c.id),choice=$(`[data-diagnosis-choice="${c.id}"]`);return old?{...c,className:old.className,name:old.name,diagnosis:choice?.value==='latest'?c.diagnosis:old.diagnosis}:c;});
      draft.attendance=clone(source.roster);draft.attendanceSource=clone(receipt);draft.attendanceAt=receipt.at;dialog.close();touch();errors=[];render();toast('出欠を反映しました。下書き保存で保存します。');
    }}]);
  }
  function sourceModal(){
    const data=draft.attendance||[];
    modal('出欠の判定内訳',`<p class="notice">日誌へ取得した時点の内訳です。職員確認、登園打刻、欠席連絡の順で判定します。<a href="/attendance-checks/?date=${date}" target="_blank" rel="noopener noreferrer">出欠確認を開く</a></p><div class="table-wrap"><table class="source-table"><thead><tr><th>園児</th><th>職員確認</th><th>打刻</th><th>欠席連絡</th><th>採用した出欠</th></tr></thead><tbody>${data.map(c=>{const v=F.verdict(c);return `<tr><td>${esc(c.className)}<br>${esc(c.name)}</td><td>${esc({unknown:'未確認',present:'出席',private:'私用休み',sick:'病気休み'}[c.staff])}<br>${esc(c.verifier||'')} ${esc(c.verifiedAt||'')}</td><td>${c.punch?'あり':'なし'}</td><td>${esc({none:'なし',private:'私用',sick:'病欠'}[c.contact])}</td><td>${esc(v.label)}<br>${esc(v.basis)}</td></tr>`;}).join('')}</tbody></table></div>`,[{text:'閉じる',fn:()=>dialog.close()}]);
  }
  const actions={
    'weather-fetch':fetchWeather,
    'weather-reset':()=>{if(!active()||!draft.weatherSource)return;ask('取得値に戻しますか',`現在の「${draft.weather||'空欄'}」を、前回取得した「${draft.weatherSource.label}」に戻します。`,()=>{draft.weather=draft.weatherSource.label;draft.weatherManual=false;weatherError='';touch();render();},{text:'取得値に戻す'});},
    save:()=>{rememberEditor();return sendMutation('save');},
    'visit-error':el=>visitError(Number(el.dataset.errorIndex)),
    list:()=>go(()=>{dirty=false;window.location.assign(listURL(listContext?.month||date.slice(0,7),listContext));}),
    today:()=>navigateDate(TODAY),
    'open-date':el=>navigateDate(el.dataset.date),
    attendance, 'attendance-detail':()=>sourceModal(),
    import:el=>importEntries(el.dataset.kind),
    manual:el=>{const k=el.dataset.kind,id='manual-'+crypto.randomUUID();draft[k].push({id,source:null,values:{title:'',time:'',location:'',body:''},excluded:false});draft[k+'Checked']=true;touch();render();const row=$(`[data-row="${id}"]`);row.scrollIntoView({block:'center'});$('input,textarea',row).focus();},
    exclude:el=>{const e=draft[el.dataset.kind].find(x=>x.id===el.dataset.id);e.excluded=true;touch();render();toast('日誌から除外しました。「除外した項目」から復元できます。');},
    restore:el=>{draft[el.dataset.kind].find(x=>x.id===el.dataset.id).excluded=false;touch();render();},
    none:el=>{const k=el.dataset.kind,apply=()=>{draft[k].forEach(e=>e.excluded=true);draft[k+'Checked']=true;touch();render();};if(draft[k].some(e=>!e.excluded))ask('該当なしにする','記入済みの行を日誌から除外します。除外した項目から復元できます。',apply);else apply();},
    original:el=>{const e=draft[el.dataset.kind].find(x=>x.id===el.dataset.id),s=e.source;modal('転記元の内容',`<p class="muted">${esc(s.origin+' · '+s.at)} ${esc(s.author||'')}</p>${s.title?`<h3>${esc(s.title)}</h3><p>${esc(s.time+' '+s.location)}</p>`:''}<p class="candidate-body">${esc(s.body)}</p>${s.parent?`<p class="notice">${esc(s.parent)}</p>`:''}${s.url?.startsWith('/')?`<p><a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">元の画面を開く</a></p>`:''}${s.fetchedAt?`<p class="muted">取得：${esc(s.fetchedAt)} · ${esc(s.fetchedBy||'')}</p>`:''}<p class="muted">転記した時点の写しです。日誌の修正では元の記録を変更しません。</p>`,[{text:'閉じる',fn:()=>dialog.close()}]);},
    'reset-entry':el=>{const e=draft[el.dataset.kind].find(x=>x.id===el.dataset.id);ask('転記時の内容に戻す','この行の編集内容を取り消し、日誌に転記した時点の内容へ戻します。最新の元データの取得とは異なります。',()=>{e.values=F.values(e.source);touch();render();},{text:'転記時に戻す'});},
    review:()=>{rememberEditor();const e=validate();if(e.length){setError(e);return;}errors=[];view='review';render();window.scrollTo(0,0);},
    edit:()=>{if(!active())return;view='edit';errors=[];render();restoreEditor();},
    submit:()=>{const e=validate();if(e.length){setError(e);return;}return sendMutation('submit','','read');},
    withdraw:()=>sendMutation('withdraw','','edit'),
    approve:()=>sendMutation('approve','','read'),
    return:()=>ask('記録担当者へ差し戻す','修正してほしい内容を記入してください。',reason=>sendMutation('return',reason,'read'),{reason:true,text:'差し戻す'}),
    revise:()=>ask('確定済みの園日誌を訂正する','旧確定版を保持し、新しい版で修正します。',reason=>sendMutation('revise',reason,'edit'),{reason:true,text:'改訂を開始'}),
    'cancel-revision':()=>ask('改訂を中止する','今回の改訂内容を破棄し、旧確定版を有効に戻します。',()=>sendMutation('cancel-revision','','read'),{text:'改訂を中止',danger:true}),
    'cancel-record':()=>ask('園日誌を取り消す','誤作成などで日誌全体を無効にします。記載内容と履歴は残ります。',reason=>sendMutation('cancel',reason,'read'),{reason:true,text:'日誌を取り消す',danger:true}),
    recreate:()=>ask('同じ日の日誌を作り直す','取消履歴を残し、新しい版の下書きを作ります。',reason=>sendMutation('recreate',reason,'edit'),{reason:true,text:'下書きを作成'}),
    preview:()=>{if(view==='edit')rememberEditor();previewOrigin=view;view='print';render();window.scrollTo(0,0);},
    old:()=>{oldRecord=clone(draft.confirmed);view='old';render();window.scrollTo(0,0);},
    'old-version':el=>{oldRecord=clone(draft.previousVersions.find(v=>v.revision===Number(el.dataset.revision)));view='old';render();window.scrollTo(0,0);},
    back:()=>{view=view==='print'?previewOrigin:active()?'edit':'read';render();if(view==='edit')restoreEditor();},
    print:()=>window.print()
  };
  app.addEventListener('click',async event=>{
    const action=event.target.closest('[data-action]');if(!action||busy)return;
    $('#toast').hidden=true;
    event.preventDefault();try{await actions[action.dataset.action]?.(action);}catch(error){setError([error.message]);}
  });
  app.addEventListener('input',event=>{
    const el=event.target;if(!active())return;
    trackField(el);
    if(el.dataset.field&&el.dataset.field!=='open'){draft[el.dataset.field]=el.value;touch();if(el.dataset.field==='weather'){draft.weatherManual=true;$('#weather-status').innerHTML=badge(weatherStatus(),'purple');$('#weather-reset').hidden=!draft.weatherSource;}}
    if(el.dataset.staffText!==undefined){draft.staff[Number(el.dataset.staffText)].text=el.value;touch();}
    if(el.dataset.sick){const c=draft.sick.find(x=>x.id===el.dataset.sick);c[el.dataset.sickField]=el.value;touch();}
    if(el.dataset.entry){const e=draft[el.dataset.kind].find(x=>x.id===el.dataset.id);e.values[el.dataset.entry]=el.value;touch();const mark=$(`[data-edited="${e.id}"]`);if(mark)mark.innerHTML=changed(e)?badge('日誌で修正','purple'):'';}
    if(el.tagName==='TEXTAREA'){el.style.height='auto';el.style.height=Math.max(el.scrollHeight,76)+'px';}
    updateErrors(el);
  });
  app.addEventListener('change',event=>{
    const el=event.target;
    if(el.id==='target-date'){navigateDate(el.value);return;}
    if(el.id==='list-month'){
      if(el.value)window.location.assign(listURL(el.value,{month:el.value,filter:listFilter}));
      else el.value=boot.month;
      return;
    }
    if(el.id==='list-filter'){listFilter=el.value;rememberList();render();return;}
    if(!active())return;
    if(el.dataset.field==='open'){draft.open=el.value==='true';touch();render();}
    if(el.dataset.staffNone!==undefined){const i=Number(el.dataset.staffNone),s=draft.staff[i],next=el.checked;
      const apply=()=>{s.none=next;if(next)s.text='';touch();render();};
      if(next&&s.text.trim()){el.checked=s.none;ask(s.type+'を該当なしにする','入力した職員・時間を消去します。取消なら内容を保持します。',apply);}else apply();
    }
  });
  window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
  if(view!=='list'&&!active())view='read';
  render();
  if(view==='list'){
    window.history.scrollRestoration='manual';
    window.addEventListener('pageshow',event=>{
      if(event.persisted){window.location.reload();return;}
      requestAnimationFrame(restoreList);
    });
  }
  if(view==='edit'&&draft.version===0&&boot.weatherConfigured)fetchWeather();
  // Source retrieval and preview never save the record.
})();
