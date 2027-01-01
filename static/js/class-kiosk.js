'use strict';
(() => {
const $ = s => document.querySelector(s), esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const labels={present:'出席',private_absent:'私用休み',sick_absent:'病欠',unknown:'不明'};
const s={data:null,view:'today',stage:'input',draft:null,review:null,errors:{},detail:null,change:null,thread:null,origin:'today',body:'',files:[],replyTo:null,pending:null,busy:false,offline:false,history:null,historyScope:'class',historyError:'',historyRequest:0,changeOrigin:'today',historyScroll:0,composerOpen:false,timelinePaging:false,timelineQuery:'',timelineInput:'',timelineError:'',timelineRequest:0,timelineScroll:0,postDraft:null,replyDraft:null,timelinePeriod:'all',timelinePeriodInput:'all',timelineNew:false,threadNew:false,threadComposer:false,threadRequest:0,timelinePoint:null};
history.scrollRestoration='manual';
const threadPositions=new Map();
let timelinePolling=false,timelineDay=null;
let sw=null, busyAction='', focusAttendanceError=false, attendanceFeedback={text:'',kind:'info'};
const csrf=()=>$('meta[name="csrf-token"]').content;
const id=()=>crypto.randomUUID ? crypto.randomUUID() : '10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c=>(c^crypto.getRandomValues(new Uint8Array(1))[0]&15>>c/4).toString(16));
async function api(path, body, form=false, retryCsrf=true){
 const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),20000);
 try{
  const r=await fetch('/class-kiosk/'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',signal:controller.signal,headers:body===undefined?{}:form?{'X-CSRF-Token':csrf()}:{'X-CSRF-Token':csrf(),'Content-Type':'application/json'},body:body===undefined?undefined:form?body:JSON.stringify(body)});
  const value=await r.json();
  if(!r.ok&&r.status===403&&value.detail==='CSRFトークンが不正です'&&body!==undefined&&retryCsrf){
   // A long-open page can outlive its cookie, or another login can rotate it.
   // Retry only an explicit CSRF rejection, keeping the body and request ID.
   const renewed=await api('csrf');
   if(typeof renewed.csrf_token==='string'&&renewed.csrf_token){
    $('meta[name="csrf-token"]').content=renewed.csrf_token;
    return await api(path,body,form,false);
   }
  }
  if(!r.ok){const error=new Error(typeof value.detail==='string'?value.detail:value.detail?.message||'入力内容を確認してください。');error.status=r.status;error.detail=value.detail;if(r.status===401){clearSession();render();}throw error;}
  return value;
 } finally {clearTimeout(timer);}
}
function clearSession(){Object.assign(s,{data:null,draft:null,review:null,pending:null,detail:null,change:null,thread:null,body:'',files:[],history:null,historyScope:'class',historyError:'',view:'today',composerOpen:false,timelinePaging:false,timelineQuery:'',timelineInput:'',timelineError:'',postDraft:null,replyDraft:null,timelinePeriod:'all',timelinePeriodInput:'all',timelineNew:false,threadNew:false,threadComposer:false,timelinePoint:null});s.threadRequest++;threadPositions.clear();attendanceFeedback={text:'',kind:'info'};s.historyRequest++;s.timelineRequest++;}
async function loadHistory(){
 const scope=s.historyScope,request=++s.historyRequest;
 try{const history=await api('api/history?scope='+scope);if(request===s.historyRequest&&scope===s.historyScope){s.history=history;s.historyError='';}}
 catch(e){if(request===s.historyRequest&&s.data)s.historyError='変更履歴を取得できません。表示内容は最新ではありません。';throw e;}
}
function changeHistory(){
 const all=s.historyScope==='all',history=s.history,changes=history?.day===s.data.day?history.changes:[];
 return '<button class="text-btn" data-do="history-back">今日に戻る</button><div class="section-head"><h1>今日の変更履歴</h1><span class="tag">'+(history?changes.length+'件':'取得中')+'</span></div><p class="sub">'+esc(s.data.day)+' · '+esc(all?'全クラス':s.data.class_name)+'</p>'+
 '<div class="history-scope" role="group" aria-label="変更履歴の表示範囲"><button data-do="history-scope" data-scope="class" aria-pressed="'+!all+'">自クラス</button><button data-do="history-scope" data-scope="all" aria-pressed="'+all+'">全クラス</button></div><p class="meta history-scope-note">確認済みも、新しい順に表示します。'+(all?'他クラスは閲覧のみです。':'')+'</p>'+
 (s.historyError?'<p class="error" role="alert">'+esc(s.historyError)+'</p><button class="quiet full" data-do="history-retry">履歴を再取得</button>':'')+
 (!history?(s.historyError?'':'<p role="status">変更履歴を取得しています…</p>'):changes.length?'<div class="history-list">'+changes.map(c=>{const v=c.history.at(-1);return '<button class="history-row" data-do="change" data-id="'+c.id+'"><span class="history-row-top">'+(all?'<span class="history-class-name">'+esc(c.class_name)+'</span>':'<strong>'+esc(c.name)+'</strong>')+'<span class="tag '+(c.ack?'green':'amber')+'">'+(c.ack?'確認済み':'未確認')+'</span></span>'+(all?'<strong class="history-child-name">'+esc(c.name)+'</strong>':'')+'<span class="history-row-title">'+esc(v.title)+'</span><span class="history-row-change">'+esc((v.before?v.before+' → ':'')+v.after)+'</span><span class="history-row-bottom"><span>'+esc(v.time)+(c.history.length>1?' · 変更'+c.history.length+'回':'')+'</span><span>詳細を見る ›</span></span></button>';}).join('')+'</div>':'<div class="empty"><b>今日の変更履歴はありません</b>'+(all?'全クラスの':'自クラスの')+'変更が届くと、ここに残ります。</div>');
}
function busyUI(){
 document.querySelectorAll('[data-do],[data-nav],#content input,#content textarea,#content select').forEach(b=>b.disabled=s.busy||(!!s.pending&&!['resolve','refresh'].includes(b.dataset.do)));
 $('#content').setAttribute('aria-busy',String(s.busy&&s.view==='attendance'));
 for(const [action,label,waiting] of [['review','確認画面へ','確認中…'],['send','送信','送信中…'],['resolve','送信結果を確認','確認中…']]){
  const button=$('#action-controls [data-do="'+action+'"]');if(button)button.textContent=s.busy&&busyAction===action?waiting:label;
 }
 resizeAttendanceDock();
 if(!s.busy&&focusAttendanceError){focusAttendanceError=false;firstAttendanceError();}
}
function resizeAttendanceDock(){const content=$('#content');content.style.paddingBottom=s.view==='attendance'&&s.data?($('#dock').offsetHeight+35)+'px':'';}
function updateAttendanceFeedback(){
 const element=$('#attendance-feedback'),show=s.view==='attendance'&&!!s.data;
 element.hidden=!show||!attendanceFeedback.text;element.dataset.kind=attendanceFeedback.kind;
 element.setAttribute('role',attendanceFeedback.kind==='error'?'alert':'status');element.setAttribute('aria-live',attendanceFeedback.kind==='error'?'assertive':'polite');
 if(element.textContent!==attendanceFeedback.text)element.textContent=attendanceFeedback.text;
 $('#attendance-first-error').hidden=!show||s.stage!=='input'||!Object.keys(s.errors).length;
 $('#action-dock').hidden=!$('#action-controls').hasChildNodes()&&element.hidden;
 resizeAttendanceDock();
}
function notice(text,kind='info'){
 if(s.view==='attendance'&&s.data){attendanceFeedback={text,kind};$('#notice').hidden=true;updateAttendanceFeedback();return;}
 const scroll=$('#kiosk-thread-scroll'),y=scroll?.scrollTop||0,top=scroll?.getBoundingClientRect().top;
 $('#notice').textContent=text;$('#notice').hidden=!text;
 if(scroll&&y>0)scroll.scrollTop=y+scroll.getBoundingClientRect().top-top;
}
function firstAttendanceError(){
 if(s.busy){focusAttendanceError=true;return;}
 if(s.view!=='attendance')return;
 const childId=Number(Object.keys(s.errors)[0]),card=$('[data-attendance-child="'+childId+'"]');if(!card)return;
 card.scrollIntoView({block:'start'});card.querySelector(s.errors[childId].includes('理由')?'textarea':'input')?.focus({preventScroll:true});
}
function showAttendanceHeading(){const heading=$('#content h1');heading?.setAttribute('tabindex','-1');heading?.focus({preventScroll:true});$('#content').scrollIntoView({block:'start'});}
function row(childId){return s.data.rows.find(r=>r.id===childId);}
function freshDraft(){s.draft=s.data.rows.map(r=>({id:r.id,status:r.status,reason:'',version:r.version}));s.draftDay=s.data.day;s.errors={};s.stage='input';s.review=null;attendanceFeedback={text:'',kind:'info'};}
function dirty(){return s.draft?.some(d=>d.status!==row(d.id)?.status||d.reason)||s.body||s.files.length||s.postDraft?.body||s.postDraft?.files.length||s.replyDraft?.body||s.replyDraft?.files.length;}
function fields(items){return '<dl class="detail-list">'+items.map(([a,b])=>'<div><dt>'+esc(a)+'</dt><dd>'+esc(b||'未入力')+'</dd></div>').join('')+'</dl>';}
function changeCard(c){const v=c.history.at(-1);return '<article class="card update-row"><div class="card-top"><h3>'+esc(c.name)+' · '+esc(v.title)+'</h3><span class="tag '+(c.ack?'green':'amber')+'">'+(c.ack?'確認済み':'未確認')+'</span></div><p class="meta">'+esc(c.day)+' · '+esc(v.time)+'</p><p class="body-text">'+esc(v.after)+'</p><div class="card-footer"><button class="text-btn" data-do="change" data-id="'+c.id+'">変更の詳細を見る</button></div></article>';}
function messageAttachments(attachments){
 const photos=attachments.filter(f=>f.is_image).map(f=>{
  const url='/class-kiosk/api/attachments/'+f.id;
  return '<a class="timeline-photo" href="'+url+'" target="_blank" rel="noopener" aria-label="'+esc(f.name)+'を別タブで開く"><img data-timeline-photo src="'+url+'" alt="'+esc(f.name)+'" loading="lazy" decoding="async"><span data-timeline-photo-error hidden>画像を表示できません<br><u>画像を開く</u></span></a>';
 }).join('');
 const files=attachments.filter(f=>!f.is_image).map(f=>'<a class="file-chip" href="/class-kiosk/api/attachments/'+f.id+'">添付 · '+esc(f.name)+'</a>').join('');
 return (photos?'<div class="timeline-photos">'+photos+'</div>':'')+files;
}
function messageCard(m,thread=false){
 const ownDelete=m.own&&!m.deleted,replyAction=thread&&!m.deleted&&!s.thread?.parent.deleted;
 const query=(s.view==='timeline'||(thread&&s.threadOrigin==='timeline'))?s.timelineQuery:'',highlight=v=>window.TimelineSearch.highlight(v,query);
 const hits=!thread&&query?(m.search_replies||[]):[];
 return '<article class="card" id="timeline-message-'+m.id+'" tabindex="-1" data-message="'+m.id+'"><div class="post-heading"><div class="post-author-info"><strong>'+highlight(m.author)+'</strong><span class="meta">'+esc(m.time)+'</span></div>'+(!thread?'<button class="reply-count" data-do="thread" data-id="'+m.id+'" aria-label="返信'+m.replies+'件を開く">'+m.replies+'</button>':'')+'</div>'+(m.latest_reply_time?'<p class="meta latest-reply">最新返信 '+esc(m.latest_reply_time)+'</p>':'')+'<p class="body-text">'+(m.deleted?esc(m.body):highlight(m.body))+'</p>'+messageAttachments(m.attachments)+(ownDelete||replyAction?'<div class="post-actions">'+(replyAction?'<button class="text-btn" data-do="reply-to" data-id="'+m.id+'">この投稿に返信</button>':'')+(ownDelete?'<button class="text-btn danger" data-do="delete" data-id="'+m.id+'">削除</button>':'')+'</div>':'')+hits.map(r=>'<button class="timeline-search-hit" data-do="thread" data-id="'+m.id+'" data-hit="'+r.id+'"><b>返信に一致 · '+highlight(r.author)+' · '+esc(r.time)+'</b><span>'+highlight(r.snippet)+'</span><span>この返信を開く →</span></button>').join('')+(hits.length&&m.search_reply_count>2?'<p class="timeline-search-help">ほか '+(m.search_reply_count-2)+' 件の返信にも一致</p>':'')+'</article>';
}
function homeMessage(m){
 const time=m.activity_time||m.time,short=time.slice(0,10)===s.data.day?time.slice(11,16):time.slice(5,16),label=m.activity_is_reply?'返信':'投稿';
 return '<article class="home-row" data-message="'+m.id+'"><button class="home-open" data-do="thread" data-id="'+m.id+'"><span class="home-meta"><strong class="home-author">'+esc(m.author)+'</strong><time class="home-time '+(m.activity_is_reply?'is-reply':'')+'" title="'+(m.activity_is_reply?'最新返信':'投稿')+' '+esc(time)+'">'+label+' '+esc(short)+'</time>'+(m.attachments.length?'<span class="home-attachment">添付'+m.attachments.length+'</span>':'')+'</span><span class="home-body">'+esc(m.body)+'</span></button><button class="reply-count" data-do="thread" data-id="'+m.id+'" aria-label="返信'+m.replies+'件を開く">'+m.replies+'</button></article>';
}
function homeComposer(){return '<details id="home-compose" class="home-compose" '+(s.composerOpen||s.pending?'open':'')+'><summary>連絡を投稿'+(s.body.trim()||s.files.length?' · 入力中':'')+'</summary>'+compose()+'</details>';}
function compose(){return '<section class="card compose" data-composer-key="'+(s.thread?s.thread.parent.id:'post')+'"><h2>'+ (s.thread?'返信を書く':'連絡を投稿')+'</h2><p class="meta">'+esc(s.data.class_name)+'として職員全体に共有します。</p>'+(s.replyTo?'<p>返信先：'+esc(s.replyTo.author)+' <button data-do="clear-reply" class="text-btn">解除</button></p>':'')+'<label for="message-body">本文</label><textarea id="message-body" name="body" rows="3" maxlength="10000" placeholder="クラスから共有したいこと">'+esc(s.body)+'</textarea><label class="text-btn" for="message-files">添付（5個・各10MBまで）</label><input type="file" id="message-files" name="files" multiple><div id="file-list">'+s.files.map(f=>'<span class="file-chip">'+esc(f.name)+'</span>').join('')+'</div>'+'<button id="clear-message-files" class="text-btn" data-do="clear-files" '+(s.files.length?'':'hidden')+'>添付を外す</button>'+'<button data-do="post" class="primary full" '+(s.busy||s.pending?'disabled':'')+'>投稿する</button></section>';}
function threadScreen(){
 const back=s.threadOrigin==='timeline'?(s.timelineQuery?'検索結果に戻る':'一覧に戻る'):'今日に戻る';
 return '<section class="kiosk-thread-view"><header class="kiosk-thread-toolbar"><div class="kiosk-thread-title"><h1 id="kiosk-thread-title" tabindex="-1">連絡の返信</h1><button class="text-btn" data-do="thread-back">'+back+'</button></div><p class="meta">'+esc(s.thread.parent.author)+' · 返信 '+s.thread.replies.length+'件</p><div class="kiosk-thread-actions"><button class="quiet" data-do="thread-latest">最新の返信へ</button>'+(!s.thread.parent.deleted?'<button class="primary" data-do="thread-compose">返信を書く</button>':'')+'<span id="thread-draft-status">'+(s.body.trim()||s.files.length?'入力中':'')+'</span></div><button data-do="thread-update" class="timeline-arrival" '+(s.threadNew?'':'hidden')+'>新しい返信があります　表示する</button></header><div class="kiosk-thread-scroll" id="kiosk-thread-scroll">'+messageCard(s.thread.parent,true)+'<div class="section-head"><h2>返信一覧</h2><span class="meta">古い順</span></div>'+(s.thread.replies.length?s.thread.replies.map(m=>messageCard(m,true)).join(''):'<div class="empty">まだ返信はありません。</div>')+(s.thread.parent.deleted?'<p>削除済みの投稿には返信できません。</p>':'')+'<section id="kiosk-reply-composer" class="kiosk-reply-composer" '+(s.threadComposer&&!s.thread.parent.deleted?'':'hidden')+'><div class="composer-toolbar"><h2>返信を投稿</h2><button class="text-btn" data-do="thread-collapse">入力欄を閉じる</button></div>'+compose()+'<button class="text-btn" data-do="thread-discard">下書きを破棄</button></section></div></section>';
}
function timelinePoint(){
 const el=[...document.querySelectorAll('#timeline-section [data-message]')].find(e=>e.getBoundingClientRect().bottom>60);
 return {id:el?.dataset.message,top:el?.getBoundingClientRect().top,y:scrollY};
}
function restoreTimelinePoint(){
 const p=s.timelinePoint,el=p&&document.querySelector('#timeline-section [data-message="'+p.id+'"]');
 window.scrollTo(0,el?scrollY+el.getBoundingClientRect().top-p.top:s.timelineScroll);
}
function jumpThread(id){
 const el=$('#timeline-message-'+id),scroll=$('#kiosk-thread-scroll');if(!scroll)return;
 if(!el){scroll.scrollTop=0;if(id)notice('対象の返信が見つかりません。元の投稿を表示します。');return;}
 document.querySelectorAll('.timeline-hit').forEach(e=>e.classList.remove('timeline-hit'));el.classList.add('timeline-hit');
 scroll.scrollTop+=el.getBoundingClientRect().top-scroll.getBoundingClientRect().top-12;el.focus({preventScroll:true});
}
function focusReply(){setTimeout(()=>{const input=$('#message-body'),scroll=$('#kiosk-thread-scroll');if(input&&scroll){scroll.scrollTop+=input.getBoundingClientRect().top-scroll.getBoundingClientRect().top-40;input.focus({preventScroll:true});}},0);}
async function openKioskThread(childId,hit,fromHistory=false){
 const previous=s.thread?{parent:s.thread.parent.id,body:s.body,files:s.files}:s.replyDraft;
 if(previous&&previous.parent!==childId&&(previous.body||previous.files.length)&&!confirm('入力中の返信を破棄して、別のスレッドを開きますか？'))return;
 const request=++s.threadRequest,thread=await api('api/messages/'+childId);if(request!==s.threadRequest||!s.data)return;
 const origin=s.thread?s.threadOrigin:s.view;
 if(s.thread)leaveThread();else{s.timelineScroll=window.scrollY;s.timelinePoint=timelinePoint();}
 s.postDraft={body:s.body,files:s.files};
 const draft=s.replyDraft?.parent===childId?s.replyDraft:null,memory=threadPositions.get(childId);
 s.body=draft?.body||'';s.files=draft?.files||[];s.replyTo=draft?.replyTo||null;s.replyDraft=null;
 s.threadOrigin=origin;s.thread=thread;s.view='thread';s.threadNew=false;s.threadComposer=!!memory?.composer;render();window.scrollTo(0,0);
 $('#kiosk-thread-scroll').scrollTop=memory?.scroll||0;$('#kiosk-thread-title').focus({preventScroll:true});if(hit)jumpThread(Number(hit));
 if(!fromHistory)history.pushState({kioskThread:childId,origin,hit},'','#thread-'+childId);
}
function closeKioskThread(){const origin=s.threadOrigin||'timeline';leaveThread();s.view=origin;render();restoreTimelinePoint();document.querySelector('#timeline-section [data-message="'+s.replyDraft?.parent+'"] [data-do=thread]')?.focus({preventScroll:true});}
async function updateThread(latest=false){
 const parent=s.thread?.parent.id,request=s.threadRequest;if(!parent)return;
 const thread=await api('api/messages/'+parent);if(request!==s.threadRequest||s.thread?.parent.id!==parent)return;
 s.thread=thread;s.threadNew=false;render();if(latest)jumpThread(thread.replies.at(-1)?.id);
}
function updateTimelineBadges(){
 const point=timelinePoint(),scroll=$('#kiosk-thread-scroll'),y=scroll?.scrollTop||0,top=scroll?.getBoundingClientRect().top;
 const list=$('[data-do=timeline-apply]'),thread=$('[data-do=thread-update]');
 if(list)list.hidden=!s.timelineNew;if(thread)thread.hidden=!s.threadNew;
 if(s.view==='timeline'){const el=document.querySelector('#timeline-section [data-message="'+point.id+'"]');if(el)window.scrollTo(0,scrollY+el.getBoundingClientRect().top-point.top);}
 if(scroll&&y>0)scroll.scrollTop=y+scroll.getBoundingClientRect().top-top;
}
async function pollTimeline(){
 if(timelinePolling||s.busy||!s.data||document.hidden)return;
 timelinePolling=true;const parent=s.thread?.parent.id;
 try{const value=await api('api/messages/status'+(parent?'?parent_id='+parent:''));
  if(value.revision!==s.data.timeline_revision||(timelineDay&&value.day!==timelineDay))s.timelineNew=true;
  timelineDay=value.day;
  if(parent&&parent===s.thread?.parent.id&&value.thread_revision!==s.thread.revision){
   if(value.thread_deleted&&!s.thread.parent.deleted)await updateThread();else s.threadNew=true;
  }
  updateTimelineBadges();
 }catch{/* Keep reading the current content; explicit refresh reports errors. */}finally{timelinePolling=false;}
}
window.addEventListener('popstate',e=>{
 if(!s.data)return;
 if(s.pending||s.busy){history.pushState(s.thread?{kioskThread:s.thread.parent.id,origin:s.threadOrigin}:null,'',location.href);notice('処理が終わってから戻ってください。');return;}
 if(e.state?.kioskThread)openKioskThread(e.state.kioskThread,e.state.hit,true).catch(err=>notice(err.message));
 else if(s.thread)closeKioskThread();
});
function timelineSearch(){return '<section class="timeline-search-panel" aria-label="連絡の検索"><form id="timeline-search-form" role="search"><label for="timeline-search-input">連絡を検索</label><div class="timeline-search-row"><input id="timeline-search-input" name="q" type="search" maxlength="200" value="'+esc(s.timelineInput)+'" placeholder="本文・返信・投稿者から探す" autocomplete="off" aria-describedby="timeline-search-help"><button type="submit" data-do="timeline-search">検索する</button><button type="button" data-do="timeline-clear">条件をクリア</button></div><div class="timeline-period-row"><label for="timeline-period">最終更新の期間</label><select id="timeline-period">'+[['all','すべて'],['1','今日'],['7','直近7日'],['30','直近30日']].map(([v,t])=>'<option value="'+v+'" '+(v===s.timelinePeriodInput?'selected':'')+'>'+t+'</option>').join('')+'</select><span>投稿・返信のうち新しい日時が基準です</span></div><p id="timeline-search-help" class="timeline-search-help">スペースで区切ると、すべての言葉を含む連絡を検索します。</p>'+(s.timelineError?'<p class="timeline-search-error" role="alert">'+esc(s.timelineError)+'</p>':'')+'</form><p class="timeline-search-status" role="status">'+esc((s.timelineQuery?'「'+s.timelineQuery+'」の検索結果 · ':'')+s.data.messages.length+' / '+s.data.timeline_total+'件')+'</p><button data-do="timeline-apply" class="timeline-arrival" '+(s.timelineNew?'':'hidden')+'>新着・更新あり　表示を更新</button></section>';}
async function searchTimeline(query,period=s.timelinePeriodInput){
 const request=++s.timelineRequest;
 try{const page=await api('api/messages/page?q='+encodeURIComponent(query)+'&period='+period);if(!s.data||request!==s.timelineRequest)return;s.timelineQuery=page.query;s.timelinePeriod=page.period;s.timelineError='';s.timelinePaging=false;s.timelineNew=false;s.data.messages=page.messages;s.data.timeline_cursor=page.next_cursor;s.data.timeline_total=page.total;s.data.timeline_revision=page.revision;}
 catch(e){if(!s.data||request!==s.timelineRequest)return;s.timelineError='検索できませんでした。入力と前の結果を残しています。もう一度「検索する」を押してください。';}
 render();
}
function leaveThread(){
 if(!s.thread)return;
 threadPositions.set(s.thread.parent.id,{scroll:$('#kiosk-thread-scroll')?.scrollTop||0,composer:s.threadComposer});
 s.replyDraft={parent:s.thread.parent.id,body:s.body,files:s.files,replyTo:s.replyTo};
 s.thread=null;s.body=s.postDraft?.body||'';s.files=s.postDraft?.files||[];s.replyTo=null;s.postDraft=null;s.threadRequest++;s.threadNew=false;
}
function timeline(embedded=false){
 const preview=s.data.home_timeline||{messages:[],total:0},messages=embedded?preview.messages:s.data.messages,remaining=Math.max(0,preview.total-messages.length);
 return '<section id="timeline-section" class="'+(embedded?'embedded-timeline':'')+'">'+(!embedded?'<button class="text-btn" data-nav="today">今日に戻る</button>':'')+'<div class="section-head"><h2>連絡タイムライン</h2><span class="meta">職員全体</span></div><p class="meta timeline-range">'+(embedded?'投稿・返信から3時間 · 最新5件まで':'投稿・最新返信が新しい順です。新着は「更新」で表示します。')+'</p>'+(!embedded?timelineSearch():'')+(messages.length?(embedded?'<div class="home-list">'+messages.map(homeMessage).join('')+'</div>':messages.map(m=>messageCard(m)).join('')):'<div class="empty">'+(embedded?'直近3時間の投稿・返信はありません。':s.timelineQuery?'該当する連絡がありません。言葉を短くするか、条件をクリアしてください。':'まだ投稿はありません。')+'</div>')+(embedded?'<div class="timeline-more">'+(remaining?'<p class="meta">直近3時間に、ほか'+remaining+'件あります。</p>':'')+'<button class="quiet full" data-nav="timeline">タイムラインをすべて見る</button></div>':s.data.timeline_cursor?'<button class="quiet full" data-do="older">さらに30件表示</button>':'')+(embedded?homeComposer():compose())+'</section>';
}
function home(){const changes=s.data.changes.filter(c=>!c.ack),done=s.data.changes.filter(c=>c.ack);return '<section><div class="section-head"><h1>今日の変更・要確認</h1><span class="tag amber">'+changes.length+'件</span></div>'+(changes.map(changeCard).join('')||'<button class="empty history-entry" data-do="history"><span class="history-entry-main"><b>未確認の変更はありません</b><span>変更履歴を見る</span></span><span class="history-chevron" aria-hidden="true">›</span></button>')+(changes.length?'<button class="text-btn history-link" data-do="history">今日の変更履歴を見る ›</button>':'')+(done.length?'<details class="fold"><summary>確認済みの変更 '+done.length+'件</summary>'+done.map(changeCard).join('')+'</details>':'')+'</section>'+timeline(true)+'<div class="metrics"><div class="metric"><b>'+s.data.rows.filter(r=>r.in&&!r.out).length+'</b><span>打刻上の在園</span></div><div class="metric"><b>'+s.data.rows.filter(r=>['private_absent','sick_absent'].includes(r.status)).length+'</b><span>欠席確認</span></div><div class="metric"><b>'+s.data.rows.filter(r=>!r.status||r.status==='unknown').length+'</b><span>未確認・不明</span></div></div><button class="primary full" data-nav="attendance">クラスの出欠を入力</button><section id="parent-contacts"><div class="section-head spaced"><h2>保護者からの連絡</h2><span class="meta">'+s.data.rows.length+'人</span></div><div class="stack-list">'+s.data.rows.map(r=>'<button class="stack-row" data-do="child" data-id="'+r.id+'"><b>'+esc(r.name)+'</b><span class="contact-status">'+esc(r.parent)+'</span></button>').join('')+'</div></section>';}
function attendance(){
 if(!s.draft)freshDraft();
 const step=s.stage==='complete'?2:s.stage==='review'?1:0;
 const steps='<div class="steps">'+['1 入力','2 確認','3 送信完了'].map((label,i)=>'<span'+(i===step?' aria-current="step"':'')+'>'+label+'</span>').join('')+'</div>';
 if(s.stage==='complete')return steps+'<div class="complete"><div class="complete-mark">✓</div><h1>出欠を送信しました</h1><p>'+esc(s.result.day)+' · '+s.result.saved+'人を保存</p><p>'+esc(s.result.actor)+' · '+esc(s.result.time)+'</p><button class="primary full" data-do="edit-again">出欠一覧へ戻る</button></div>';
 if(s.stage==='review')return steps+'<h1>出欠の送信内容を確認</h1><p class="sub">'+esc(s.data.class_name)+' · '+esc(s.draftDay)+'</p><div class="intro">まだ保存されていません。全員の内容を確認して送信してください。</div><div class="card">'+s.review.rows.map(d=>{const before=s.review.before.find(r=>r.id===d.id);return '<div class="review-row"><div><strong>'+esc(before.name)+'</strong><small>'+(!before.status?'初回登録':before.status===d.status?'変更なし':'訂正')+'</small></div><div class="result">'+(before.status&&before.status!==d.status?'<small>'+labels[before.status]+' →</small>':'')+labels[d.status]+(d.reason?'<div class="reason">'+esc(d.reason)+'</div>':'')+'</div></div>';}).join('')+'</div><p class="meta">記録者：'+esc(s.data.class_name)+' · 保存対象 '+s.review.changed+'人</p><button class="quiet full" data-do="back-input">入力へ戻る</button>';
 return steps+'<div class="section-head"><h1>クラスの出欠入力</h1><span class="tag">'+s.draft.length+'人</span></div><p class="sub">'+esc(s.draftDay)+' · 記録者：'+esc(s.data.class_name)+'</p><div class="intro">全員分を選んでから確認・送信します。入力中は保存されません。</div>'+(s.draftDay!==s.data.day?'<div class="error">日付が変わったため送信できません。未送信の入力を取り消し、今日の出欠を開いてください。</div>':'')+s.draft.map(d=>{const r=row(d.id);if(!r)return '<div class="error">クラス名簿が変わりました。一覧を開き直してください。</div>';return '<article class="card roster-card'+(s.errors[r.id]?' has-error':'')+'" data-attendance-child="'+r.id+'"><div class="row-heading"><strong>'+esc(r.name)+'</strong><button class="text-btn" data-do="child" data-id="'+r.id+'">詳細</button></div><div class="context-line"><span>登園 '+esc(r.in||'未打刻')+' ／ 降園 '+esc(r.out||'未打刻')+'</span><span>家庭：'+esc(r.parent)+'</span></div><div class="choices" role="group" aria-label="'+esc(r.name)+'の出欠">'+Object.entries(labels).map(([v,l])=>'<label><input type="radio" name="status-'+r.id+'" data-status="'+r.id+'" value="'+v+'" '+(d.status===v?'checked':'')+'><span>'+l+'</span></label>').join('')+'</div><div id="reason-wrap-'+r.id+'" '+(r.status&&d.status!==r.status?'':'hidden')+'><label for="reason-'+r.id+'">訂正理由（必須）</label><textarea id="reason-'+r.id+'" name="reason" data-reason="'+r.id+'" rows="2" maxlength="500">'+esc(d.reason)+'</textarea></div><div class="row-status" id="row-state-'+r.id+'">保存済み：'+(labels[r.status]||'未記録')+'</div>'+(s.errors[r.id]?'<p class="error">'+esc(s.errors[r.id])+'</p>':'')+'</article>';}).join('')+'<button class="quiet full" data-do="cancel-attendance">未送信の入力を取り消す</button>';
}
function detail(){const c=s.detail,r=c.row;return '<button class="text-btn" data-do="back">一覧へ戻る</button><h1>'+esc(c.name)+'</h1><p class="sub">'+esc(c.day)+'</p><div class="card"><h2>お迎えと登降園</h2>'+fields([['お迎え予定',r?.pickup],['お迎えの人',r?.person],['補食',r?.snack?'必要':'不要'],['登園',r?.in||'未打刻'],['降園',r?.out||'未打刻']])+'<p class="meta">打刻や時刻の訂正は、通常画面で行います。</p></div><div class="card"><h2>この日の緊急連絡先</h2>'+fields(c.emergency)+'</div><div class="card"><h2>家庭からの連絡</h2>'+(c.fields.length?fields(c.fields):'<p>未提出です。</p>')+'</div><div class="card"><h2>出欠の確認と履歴</h2>'+fields([['保存済み',labels[r?.status]||'未記録'],['アラーム理由',c.alarm.join('、')||'なし']])+c.history.map(h=>'<div class="history-item"><strong>'+(labels[h.previous]||'未記録')+' → '+labels[h.status]+'</strong>'+esc(h.reason)+'<br><small>'+esc(h.actor)+' · '+esc(h.time)+'</small></div>').join('')+'</div>';}
function changeDetail(){const c=s.change,v=c.history.at(-1),own=c.can_ack===true;return '<button class="text-btn" data-do="change-back">'+(s.changeOrigin==='history'?'変更履歴に戻る':'今日に戻る')+'</button><h1>'+esc(c.name)+'の変更連絡</h1><p class="sub">'+esc(c.day)+' · '+esc(c.class_name)+' · '+esc(v.title)+'</p><div class="card highlight"><div class="card-top"><h2>最新の内容</h2><span class="tag '+(c.ack?'green':'amber')+'">'+(c.ack?'確認済み':'未確認')+'</span></div>'+fields([['変更前',v.before||'—'],['変更後',v.after],['連絡',v.detail],['更新',v.time]])+(own?'<button class="text-btn" data-do="child" data-id="'+c.child_id+'">この園児の連絡全文を見る</button>':'')+'</div><div class="intro">'+esc(c.class_name)+'で'+(c.ack?'確認済み':'未確認')+(c.ack&&c.ack_time?' · '+esc(c.ack_time):'')+'</div>'+(own?'<button class="primary full" data-do="ack">'+(c.ack?'未確認に戻す':'クラスで確認')+'</button>':'<p class="meta">他クラスの変更は閲覧のみです。</p>')+'<div class="card"><h2>変更の履歴</h2>'+c.history.slice().reverse().map(h=>'<div class="history-item"><strong>'+esc(h.before?h.before+' → '+h.after:h.after)+'</strong><small>'+esc(h.time)+'</small></div>').join('')+'</div>';}
function device(){const permission='Notification'in window?Notification.permission:'未対応';return '<h1>この端末</h1><div class="card">'+fields([['クラス',s.data.class_name],['端末名',s.data.device_name],['通知の許可',permission],['通知の登録',s.data.push_enabled?'登録済み':'未登録'],['直近の通知',({accepted:'通知サービスが受付済み（実機で到着を確認）',queued:'送信待ち',failed:'送信失敗',cancelled:'送信対象外'})[s.data.push_status]||'まだ送っていません']])+'</div><p>画面を閉じていても、新しい連絡に気づけるよう通知を有効にしてください。</p><button data-do="enable-push" class="primary full">通知を有効にする</button><button data-do="test-push" class="quiet full">テスト通知を送る</button><button data-do="disable-push" class="quiet full">この端末の通知を停止する</button><p class="meta">端末登録の停止は管理者画面で行います。</p>';}
function registration(){return '<h1>クラス端末を登録</h1><p>管理者が発行した登録コードを入力してください。</p><label for="enrollment-code">登録コード</label><input id="enrollment-code" autocomplete="off" autocapitalize="characters" maxlength="64"><button class="primary full spaced" data-do="enroll">この端末を登録</button>';}
function render(){
 const oldThreadScroll=$('#kiosk-thread-scroll')?.scrollTop||0;
 const noticeElement=$('#notice');if(noticeElement.closest('#content'))$('#content').before(noticeElement);
 const oldBody=$('#message-body'),oldFiles=$('#message-files'),oldKey=$('[data-composer-key]')?.dataset.composerKey,focused=document.activeElement;
 document.body.classList.toggle('kiosk-thread-open',s.view==='thread');
 $('#dock').hidden=!s.data;
 if(!s.data){$('#content').innerHTML=registration();$('#action-controls').innerHTML='';updateAttendanceFeedback();return;}
 $('#class-name').textContent=s.data.class_name;$('#class-mark').textContent=s.data.class_name.slice(0,1);$('#date-label').textContent=s.data.day;$('#news-count').textContent=s.data.changes.filter(c=>!c.ack).length||'';
 $('#connection').textContent=s.offline?'通信できません。最新情報を取得できていません。':'最終更新 '+s.data.time;
 $('#content').innerHTML=s.view==='today'?home():s.view==='history'?changeHistory():s.view==='attendance'?attendance():s.view==='timeline'?timeline():s.view==='detail'?detail():s.view==='change'?changeDetail():s.view==='thread'?threadScreen():device();
 const sameComposer=oldKey===$('[data-composer-key]')?.dataset.composerKey;
 if(s.view==='thread')$('.kiosk-thread-toolbar').after(noticeElement);
 if(sameComposer&&oldBody&&$('#message-body')&&oldBody.value===s.body)$('#message-body').replaceWith(oldBody);
 if($('#message-files')){
  if(sameComposer&&oldFiles&&oldFiles.files.length===s.files.length&&s.files.every((f,i)=>f===oldFiles.files[i]))$('#message-files').replaceWith(oldFiles);
  else if(s.files.length){try{const transfer=new DataTransfer();s.files.forEach(f=>transfer.items.add(f));$('#message-files').files=transfer.files;}catch{/* File objects remain available for submission even on older browsers. */}}
 }
 if(focused?.isConnected&&[oldBody,oldFiles].includes(focused))focused.focus({preventScroll:true});
 $('#action-controls').innerHTML=s.pending?'<button class="primary full" data-do="resolve" '+(s.busy?'disabled':'')+'>送信結果を確認</button>':s.view==='attendance'&&s.stage!=='complete'?'<div class="dock-line"><span>'+(s.stage==='review'?'まだ保存されていません':'記録者：'+esc(s.data.class_name))+'</span><button class="primary" data-do="'+(s.stage==='review'?'send':'review')+'" '+(s.busy?'disabled':'')+'>'+(s.stage==='review'?'送信':'確認画面へ')+'</button></div>':'';
 if(s.view==='attendance')$('#notice').hidden=true;
 updateAttendanceFeedback();
 document.querySelectorAll('[data-nav]').forEach(b=>b.classList.toggle('active',b.dataset.nav===(['history','change'].includes(s.view)?'today':s.view)));
 busyUI();
 if(s.view==='thread'){$('#kiosk-thread-scroll').scrollTop=oldThreadScroll;document.documentElement.style.setProperty('--kiosk-thread-dock',$('#dock').getBoundingClientRect().height+'px');}
}
async function refresh(show=true,resetTimeline=false){
 const request=resetTimeline?++s.timelineRequest:s.timelineRequest,query=s.timelineQuery;
 try{
  const data=await api('api/state');
  if(!s.data&&request!==s.timelineRequest)return data;
  if(resetTimeline&&(query||s.timelinePeriod!=='all')){const page=await api('api/messages/page?q='+encodeURIComponent(query)+'&period='+s.timelinePeriod);data.messages=page.messages;data.timeline_cursor=page.next_cursor;data.timeline_total=page.total;data.timeline_revision=page.revision;}
  if(s.data&&((!resetTimeline&&(s.view==='timeline'||s.view==='thread'||s.timelinePaging||s.timelineQuery||s.timelinePeriod!=='all'))||request!==s.timelineRequest)){data.messages=s.data.messages;data.timeline_cursor=s.data.timeline_cursor;data.timeline_total=s.data.timeline_total;data.timeline_revision=s.data.timeline_revision;}
  if(resetTimeline&&request===s.timelineRequest){s.timelinePaging=false;s.timelineError='';s.timelineNew=false;}
  s.data=data;s.offline=false;if(s.view==='history'){try{await loadHistory();}finally{render();}}else if(s.view==='change'&&show){const id=s.change.id;if(s.changeOrigin==='history'){await loadHistory();s.change=s.history.changes.find(c=>c.id===id);}else s.change=data.changes.find(c=>c.id===id);if(!s.change){s.view=s.changeOrigin;notice('変更の対象が変わりました。一覧を確認してください。');}}if(show)render();else{$('#connection').textContent='最終更新 '+data.time;$('#news-count').textContent=data.changes.filter(c=>!c.ack).length||'';}return data;
 }
 catch(e){s.offline=true;$('#connection').textContent='通信できません。表示内容は最新ではありません。';if(e.status===401){clearSession();render();notice(e.message);}else if(show)notice(e.message||'接続できません。');throw e;}
}
async function commitResult(result,kind){
 s.pending=null;
 if(kind==='attendance'){
  s.result=result;s.stage='complete';s.view='attendance';render();notice('出欠を保存しました。','success');showAttendanceHeading();
  // A failed follow-up read must not turn a confirmed save into an unknown send.
  try{await refresh(false);}catch(e){notice(s.data?'出欠を保存しました。一覧の最新情報は取得できませんでした。':e.message,s.data?'success':'error');}
  return;
 }
 s.body='';s.files=[];s.replyTo=null;s.composerOpen=false;s.threadComposer=false;s.timelineNew=true;
 try{await refresh(false);if(s.thread){s.thread=await api('api/messages/'+s.thread.parent.id);s.threadNew=false;}render();if(s.thread)jumpThread(s.thread.replies.at(-1)?.id);notice('投稿を保存しました。');}
 catch(e){render();notice('投稿を保存しましたが、最新表示を取得できませんでした。「更新」から確認してください。');}
}
async function resolve(){const pending=s.pending;if(!pending)return;if(pending.kind==='attendance')notice('送信結果を確認しています…','busy');const result=await api('api/operations/'+pending.requestId);if(result.saved){await commitResult(result.result,pending.kind);return;}notice('保存は確認できませんでした。同じ送信番号で再試行します。');await transmit(pending);}
async function transmit(pending){s.pending=pending;try{const result=await api(pending.path,pending.body,pending.form);await commitResult(result,pending.kind);}catch(e){if(e.status&&e.status<500){s.pending=null;if(e.detail?.rows){s.data.rows=e.detail.rows;s.errors=e.detail.errors||{};s.stage='input';s.review=null;s.draft.forEach(d=>{const r=row(d.id);if(r)d.version=r.version;});}render();if(pending.kind==='attendance')firstAttendanceError();throw e;}notice('送信の応答を確認できません。入力を残しています。「送信結果を確認」を押してください。','error');render();}}
async function act(action,el){
 const childId=Number(el?.dataset.id);
 if(action==='refresh'){if(s.view==='thread')await updateThread(true);else if(s.view==='timeline')await searchTimeline(s.timelineQuery,s.timelinePeriod);else await refresh(true,true);notice('最新情報を取得しました。');}
 if(action==='enroll'){await api('enroll',{code:$('#enrollment-code').value});await refresh();notice('端末を登録しました。');}
 if(action==='child'){s.origin=s.view;s.detail=await api('api/children/'+childId+(s.view==='change'?'?day='+s.change.day:''));s.view='detail';render();window.scrollTo(0,0);}
 if(action==='back'){s.view=s.origin;render();}
 if(action==='history'){s.historyScroll=window.scrollY;s.view='history';render();window.scrollTo(0,0);try{await loadHistory();}finally{render();}}
 if(action==='history-scope'){if(!['class','all'].includes(el.dataset.scope))return;s.historyScope=el.dataset.scope;s.history=null;s.historyError='';render();try{await loadHistory();}finally{render();}}
 if(action==='history-retry'){try{await loadHistory();}finally{render();}}
 if(action==='history-back'){s.view='today';render();window.scrollTo(0,s.historyScroll);}
 if(action==='change-back'){s.view=s.changeOrigin;render();window.scrollTo(0,0);if(s.view==='history'){try{await loadHistory();}finally{render();}}}
 if(action==='change'){const change=(s.view==='history'?s.history?.changes:s.data.changes)?.find(c=>c.id===childId);if(!change)return;s.changeOrigin=s.view;s.change=structuredClone(change);s.view='change';render();window.scrollTo(0,0);}
 if(action==='ack'){if(!s.change.can_ack)throw new Error('他クラスの変更は閲覧のみです。');const changeId=s.change.id;await api('api/changes/'+changeId+'/ack',{version:s.change.version,acknowledged:!s.change.ack});await refresh(false);s.change=structuredClone(s.data.changes.find(c=>c.id===changeId));if(!s.change)s.view=s.changeOrigin;render();}
 if(action==='review'){
  s.errors={};for(const d of s.draft){if(!d.status)s.errors[d.id]='出欠を選んでください。';else if(row(d.id)?.status&&d.status!==row(d.id).status&&!d.reason.trim())s.errors[d.id]='訂正理由を入力してください。';}
  const count=Object.keys(s.errors).length;
  if(count){render();const missing=s.draft.filter(d=>!d.status).length;notice(missing===count?'出欠が未入力の園児が'+count+'人います。':'確認が必要な入力が'+count+'人分あります。訂正理由も確認してください。','error');firstAttendanceError();return;}
  render();notice('入力内容を確認しています…','busy');
  try{s.review=await api('api/attendance/review',{day:s.draftDay,rows:s.draft});s.stage='review';render();notice('確認画面を表示しました。まだ保存されていません。','success');showAttendanceHeading();}
  catch(e){
   if(e.detail?.rows){s.data.rows=e.detail.rows;s.errors=e.detail.errors;s.draft.forEach(d=>{const r=row(d.id);if(r)d.version=r.version;});render();firstAttendanceError();}
   notice(!e.status||e.status>=500?'確認できませんでした。入力は残っています。もう一度「確認画面へ」を押してください。':e.message,e.status===400?'info':'error');
  }
 }
 if(action==='send'){notice('出欠を送信しています…','busy');const requestId=id();await transmit({requestId,kind:'attendance',path:'api/attendance/send',body:{request_id:requestId,token:s.review.token}});}
 if(action==='resolve')await resolve();
 if(action==='attendance-first-error')firstAttendanceError();
 if(action==='back-input'){s.stage='input';s.review=null;render();notice('入力内容を残して戻りました。まだ保存されていません。');showAttendanceHeading();}
 if(action==='edit-again'){freshDraft();render();notice('保存済みの出欠を表示しています。');showAttendanceHeading();}
 if(action==='cancel-attendance'&&confirm('未送信の出欠入力を取り消しますか？')){freshDraft();render();notice('未送信の入力を取り消しました。');showAttendanceHeading();}
 if(action==='timeline-search')await searchTimeline(s.timelineInput.trim());
 if(action==='timeline-clear'){s.timelineInput='';s.timelinePeriodInput='all';await searchTimeline('','all');}
 if(action==='timeline-apply')await searchTimeline(s.timelineQuery,s.timelinePeriod);
 if(action==='thread')await openKioskThread(childId,el.dataset.hit);
 if(action==='thread-back'){if(s.pending){notice('先に送信結果を確認してください。');return;}if(history.state?.kioskThread)history.back();else closeKioskThread();}
 if(action==='thread-latest')jumpThread(s.thread.replies.at(-1)?.id);
 if(action==='thread-update')await updateThread(true);
 if(action==='thread-compose'){s.threadComposer=true;render();focusReply();}
 if(action==='thread-collapse'){s.threadComposer=false;render();}
 if(action==='thread-discard'&&confirm('入力中の本文・添付・返信先を破棄しますか？')){s.body='';s.files=[];s.replyTo=null;s.threadComposer=false;render();}
 if(action==='reply-to'){s.replyTo=[s.thread.parent,...s.thread.replies].find(m=>m.id===childId);s.threadComposer=true;render();focusReply();}
 if(action==='clear-files'){s.files=[];render();}
 if(action==='clear-reply'){s.replyTo=null;render();}
 if(action==='post'){const requestId=id(),form=new FormData();form.set('request_id',requestId);form.set('body',s.body);if(s.thread)form.set('parent_id',s.thread.parent.id);if(s.replyTo)form.set('reply_to_id',s.replyTo.id);s.files.forEach(f=>form.append('files',f));await transmit({requestId,kind:'message',path:'api/messages',body:form,form:true});}
 if(action==='delete'&&confirm('この投稿を削除しますか？削除した表示が残ります。')){await api('api/messages/'+childId+'/delete',{});const parent=s.thread?s.thread.parent.id:childId,updated=await api('api/messages/'+parent);s.data.messages=s.data.messages.map(m=>m.id===parent?updated.parent:m);if(s.thread)s.thread=updated;s.timelineNew=true;const y=scrollY;render();window.scrollTo(0,y);}
 if(action==='older'){if(!s.data.timeline_cursor)return;const cursor=s.data.timeline_cursor,request=s.timelineRequest,page=await api('api/messages/page?cursor='+encodeURIComponent(cursor)+'&q='+encodeURIComponent(s.timelineQuery)+'&period='+s.timelinePeriod);if(!s.data||request!==s.timelineRequest)return;const seen=new Set(s.data.messages.map(m=>m.id));s.data.messages.push(...page.messages.filter(m=>!seen.has(m.id)));s.data.timeline_cursor=page.next_cursor;s.timelinePaging=true;render();if(!page.next_cursor)notice('これより前の投稿はありません。');}
 if(action==='enable-push'){
  if(!isSecureContext||!('Notification'in window)||!('serviceWorker'in navigator))throw new Error('通知にはHTTPSのテスト用URLで開いてください。');
  if(!s.data.push_key)throw new Error('通知の準備中です。');
  const permission=await Notification.requestPermission();if(permission!=='granted')throw new Error('Chromeのサイト設定から通知を許可してください。');
  sw=await navigator.serviceWorker.register('/class-kiosk/sw.js',{scope:'/class-kiosk/'});await navigator.serviceWorker.ready;
  const key=s.data.push_key.replace(/-/g,'+').replace(/_/g,'/');const bytes=Uint8Array.from(atob(key+'='.repeat((4-key.length%4)%4)),c=>c.charCodeAt(0));
  const sub=await sw.pushManager.getSubscription()||await sw.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:bytes});const json=sub.toJSON();
  await api('api/push/subscribe',{endpoint:json.endpoint,p256dh:json.keys.p256dh,auth:json.keys.auth});await refresh();notice('通知を有効にしました。テスト通知を送れます。');
 }
 if(action==='test-push'){await api('api/push/test',{});notice('テスト通知を送信待ちにしました。画面を閉じて到着を確認してください。');}
 if(action==='disable-push'){await api('api/push/disable',{});await refresh();notice('この端末への通知を停止しました。');}
}
document.addEventListener('click',async e=>{const el=e.target.closest('[data-do],[data-nav]');if(!el)return;e.preventDefault();if(s.busy)return;if(el.dataset.nav){if(s.pending){notice('先に送信結果を確認してください。');return;}if(s.thread&&history.state?.kioskThread)history.replaceState(null,'',location.pathname);s.threadRequest++;leaveThread();s.view=el.dataset.nav;render();window.scrollTo(0,0);return;}busyAction=el.dataset.do;s.busy=true;busyUI();try{await act(el.dataset.do,el);}catch(err){notice(err.message||'処理を完了できませんでした。','error');if(err.status===409&&s.view==='change'){await refresh(false).catch(()=>{});const latest=s.data?.changes.find(c=>c.id===s.change?.id);if(latest)s.change=structuredClone(latest);render();}}finally{s.busy=false;busyAction='';busyUI();}});
document.addEventListener('input',e=>{const el=e.target;if(el.id==='timeline-search-input')s.timelineInput=el.value;if(el.id==='message-body'){s.body=el.value;if($('#thread-draft-status'))$('#thread-draft-status').textContent=(s.body.trim()||s.files.length)?'入力中':'';}if(el.dataset.reason)s.draft.find(d=>d.id===Number(el.dataset.reason)).reason=el.value;});
document.addEventListener('submit',e=>{if(e.target.id!=='timeline-search-form')return;e.preventDefault();e.target.querySelector('[data-do=timeline-search]').click();});
document.addEventListener('click',e=>{const summary=e.target.closest('#home-compose>summary');if(!summary)return;e.preventDefault();if(s.busy||s.pending)return;const details=summary.parentElement;details.open=!details.open;s.composerOpen=details.open;summary.firstChild.textContent='連絡を投稿'+(s.body.trim()||s.files.length?' · 入力中':'');},true);
document.addEventListener('change',e=>{const el=e.target;if(el.id==='timeline-period'){s.timelinePeriodInput=el.value;if(!s.busy&&!s.pending)searchTimeline(s.timelineInput.trim()).catch(()=>{});}if(el.id==='reply-target')s.replyTo=[s.thread.parent,...s.thread.replies].find(m=>m.id===Number(el.value))||null;if(el.dataset.status){const childId=Number(el.dataset.status),d=s.draft.find(d=>d.id===childId);d.status=el.value;$('#reason-wrap-'+childId).hidden=!(row(childId).status&&d.status!==row(childId).status);$('#row-state-'+childId).textContent='保存済み：'+(labels[row(childId).status]||'未記録')+' ／ 入力中';}if(el.id==='message-files'){s.files=Array.from(el.files);$('#file-list').textContent=s.files.map(f=>f.name).join('、');$('#clear-message-files').hidden=!s.files.length;if($('#thread-draft-status'))$('#thread-draft-status').textContent=(s.body.trim()||s.files.length)?'入力中':'';}});
window.addEventListener('beforeunload',e=>{if(dirty()||s.pending){e.preventDefault();e.returnValue='';}});
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&s.data)refresh(false).catch(()=>{});});
if('serviceWorker'in navigator)navigator.serviceWorker.addEventListener('message',()=>refresh(!dirty()).catch(()=>{}));
const enrollmentCode=new URLSearchParams(location.hash.slice(1)).get('enroll');if(enrollmentCode)history.replaceState(null,'','/class-kiosk/');
window.addEventListener('resize',resizeAttendanceDock);
if('ResizeObserver'in window)new ResizeObserver(resizeAttendanceDock).observe($('#dock'));
render();if(enrollmentCode)$('#enrollment-code').value=enrollmentCode;refresh().catch(()=>{if(enrollmentCode&&$('#enrollment-code'))$('#enrollment-code').value=enrollmentCode;});
setInterval(pollTimeline,5000);
setInterval(()=>{if(!document.hidden&&s.data&&!s.busy)refresh(s.view==='today'&&!dirty()&&!document.activeElement?.closest('input,textarea,select,details')).catch(()=>{});},10000);
})();
