'use strict';
(() => {
  const $=q=>document.querySelector(q), $$=q=>[...document.querySelectorAll(q)];
  const root=$('#timeline-root');if(!root)return;
  const standalone=root.hasAttribute('data-timeline-standalone');
  const search=window.TimelineSearch;
  const state={query:new URLSearchParams(location.search).get('q')||'',period:new URLSearchParams(location.search).get('period')||'all',
    cursor:null,revision:null,day:null,open:standalone,current:Number($('[data-thread-parent]')?.dataset.threadParent)||null,
    threadRevision:null,listRequest:0,threadRequest:0,listController:null,threadController:null,
    sending:false,listing:false,polling:false,point:null,trigger:null,lockedY:null,memory:new Map()};
  history.scrollRestoration='manual';
  const replyForm=()=>$('#thread-panel [data-reply-form]');
  const dirty=form=>!!form&&(!!form.querySelector('textarea')?.value.trim()||!!form.querySelector('input[type=file]')?.files.length);
  const mobile=()=>!standalone&&matchMedia('(max-width:1099px)').matches;
  const params=(query=state.query,period=state.period)=>new URLSearchParams({q:query,period});
  function showError(selector,message){const e=$(selector);if(e){e.textContent=message;e.hidden=!message;}}
  function point(){const card=$$('#message-list > article').find(el=>el.getBoundingClientRect().bottom>70);return {id:card?.dataset.message,top:card?.getBoundingClientRect().top,y:scrollY};}
  function restore(p){if(!p)return;const el=$('#list-message-'+p.id);window.scrollTo(0,el?scrollY+el.getBoundingClientRect().top-p.top:p.y);}
  function badge(selector,visible){
    const e=$(selector);if(!e||e.hidden===!visible)return;
    const p=state.lockedY===null&&!standalone?point():null,scroller=$('#thread-scroll'),y=scroller?.scrollTop||0,top=scroller?.getBoundingClientRect().top;
    e.hidden=!visible;
    if(p)restore(p);if(scroller&&y>0)scroller.scrollTop=y+scroller.getBoundingClientRect().top-top;
  }
  function controls(){ $$('#timeline-search-form button,#timeline-more,[data-message-form] [type=submit]').forEach(b=>b.disabled=state.listing||state.sending);if(replyForm())replyForm().querySelector('[type=submit]').disabled=state.sending; }
  async function request(url,{body,signal,json=false}={}){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
    const abort=()=>controller.abort();signal?.addEventListener('abort',abort,{once:true});
    try{
      const response=await fetch(url,{method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',signal:controller.signal,
        headers:{'HX-Request':'true','X-Timeline-Client':'1',...(body===undefined?{}:{'X-CSRF-Token':$('meta[name="csrf-token"]')?.content||''})},body});
      if(!response.ok){let message='読み込めませんでした。もう一度お試しください。';try{const value=await response.json();if(typeof value.detail==='string')message=value.detail;}catch{}const error=new Error(message);error.status=response.status;throw error;}
      return json?response.json():response.text();
    }catch(e){
      if(e.name==='AbortError'&&!signal?.aborted)throw new Error('通信が時間切れになりました。もう一度お試しください。');
      throw e;
    }finally{clearTimeout(timer);signal?.removeEventListener('abort',abort);}
  }
  function parse(html){const t=document.createElement('template');t.innerHTML=html;return t.content;}
  function draftUI(){
    for(const [kind,form] of [['post',$('[data-message-form]')],['reply',replyForm()]]){
      const label=$(kind==='post'?'[data-post-draft]':'[data-reply-draft]');if(label)label.textContent=dirty(form)?'入力中':'';
      const clear=$('[data-clear-files="'+kind+'"]');if(clear)clear.hidden=!form?.querySelector('input[type=file]')?.files.length;
    }
  }
  function listMeta(meta,append){
    state.cursor=meta.dataset.cursor||null;
    if(!append){state.query=meta.dataset.query;state.period=meta.dataset.period;state.revision=meta.dataset.revision;badge('#timeline-arrival',false);}
    $('#timeline-applied-query').value=state.query;
    $('#timeline-total').textContent=meta.dataset.total;
    $('#timeline-search-status').textContent=(state.query?'「'+state.query+'」の検索結果 · ':'')+$$('#message-list > article').length+' / '+meta.dataset.matched+'件';
    $('#timeline-more').hidden=!state.cursor;
    const url=new URL(location.href);url.search=String(params());
    history.replaceState(history.state,'',url.pathname+url.search+url.hash);
    search.decorate($('#message-list'),state.query);
    if(state.current)$('#list-message-'+state.current)?.classList.toggle('timeline-selected',state.open);
  }
  async function loadList({append=false,query=state.query,period=state.period}={}){
    if(standalone||state.sending||(append&&!state.cursor))return;
    const generation=++state.listRequest;state.listController?.abort();state.listController=new AbortController();
    state.listing=true;controls();
    const p=params(query,period);if(append)p.set('cursor',state.cursor);
    try{
      const html=await request('/staff-rooms/partials/timeline?'+p,{signal:state.listController.signal});
      if(generation!==state.listRequest)return;
      const fragment=parse(html),meta=fragment.querySelector('[data-timeline-result]');
      if(!meta)throw new Error('連絡の表示を取得できませんでした。');
      if(append){
        const ids=new Set($$('#message-list > article').map(el=>el.dataset.message));
        fragment.querySelectorAll('article').forEach(el=>{if(!ids.has(el.dataset.message))$('#message-list').append(el);});
      }else $('#message-list').replaceChildren(fragment);
      listMeta(meta,append);showError('#timeline-search-error','');showError('#timeline-more-error','');
      if(!append)$('#message-list').scrollIntoView({block:'start'});
    }catch(e){if(generation===state.listRequest&&e.name!=='AbortError')showError(append?'#timeline-more-error':'#timeline-search-error',e.message+' 入力と表示中の連絡は残っています。');}
    finally{if(generation===state.listRequest){state.listing=false;controls();}}
  }
  function remember(){if(state.open&&state.current&&$('#thread-scroll'))state.memory.set(state.current,{scroll:$('#thread-scroll').scrollTop,composer:!$('#reply-composer')?.hidden});}
  function lock(){
    if(mobile()&&state.lockedY===null){state.lockedY=scrollY;document.body.style.position='fixed';document.body.style.top=-state.lockedY+'px';document.body.style.width='100%';}
    if(mobile()){$('#timeline-list-column').inert=true;$('#thread-panel').setAttribute('role','dialog');$('#thread-panel').setAttribute('aria-modal','true');}
  }
  function unlock(){
    if($('#timeline-list-column'))$('#timeline-list-column').inert=false;
    $('#thread-panel').removeAttribute('role');$('#thread-panel').removeAttribute('aria-modal');
    if(state.lockedY!==null){const y=state.lockedY;state.lockedY=null;document.body.style.position='';document.body.style.top='';document.body.style.width='';window.scrollTo(0,y);}
  }
  function openView(trigger){
    if(!state.open){state.point=point();state.trigger=trigger;state.open=true;}
    document.body.classList.add('timeline-detail-open');$('#thread-panel').hidden=false;if($('#thread-placeholder'))$('#thread-placeholder').hidden=true;lock();
  }
  function close(){
    remember();state.threadController?.abort();state.threadRequest++;state.open=false;$('#thread-panel').hidden=true;
    document.body.classList.remove('timeline-detail-open');unlock();if($('#thread-placeholder'))$('#thread-placeholder').hidden=false;
    restore(state.point);(state.trigger?.isConnected?state.trigger:$('#list-message-'+state.current+' [data-thread-id]')||$('#timeline-search-input'))?.focus({preventScroll:true});
    $$('.timeline-selected').forEach(el=>el.classList.remove('timeline-selected'));
  }
  function back(){if(standalone){location.href='/staff-rooms/?'+params();return;}if(history.state?.timelineThread)history.back();else close();}
  function threadMeta(){
    const meta=$('#thread-content [data-thread-revision]');if(!meta)return;
    state.threadRevision=meta.dataset.threadRevision;
    const deleted=meta.dataset.threadDeleted==='true';
    $('[data-thread-count-label]').textContent='返信 '+meta.dataset.threadCount+'件';
    if($('[data-thread-compose]'))$('[data-thread-compose]').disabled=deleted;
    $('[data-thread-latest]').disabled=Number(meta.dataset.threadCount)===0;
    if(deleted&&$('#reply-composer'))$('#reply-composer').hidden=true;
    search.decorate($('#thread-content'),state.query);draftUI();badge('[data-thread-arrival]',false);
    $('[data-timeline-back]').textContent=standalone?'連絡タイムラインに戻る':state.query?'検索結果に戻る':'一覧に戻る';
  }
  function jump(id){
    const el=$('#thread-message-'+id),scroll=$('#thread-scroll');
    if(!el){scroll.scrollTop=0;showError('[data-thread-error]','対象の返信が見つかりません。元の投稿を表示します。');return;}
    $$('#thread-content .timeline-hit').forEach(e=>e.classList.remove('timeline-hit'));el.classList.add('timeline-hit');
    scroll.scrollTop+=el.getBoundingClientRect().top-scroll.getBoundingClientRect().top-12;el.focus({preventScroll:true});
  }
  function latest(){const all=$$('#thread-content [id^="thread-message-"]');if(all.length>1)jump(all.at(-1).id.replace('thread-message-',''));}
  function composer(){
    if(!replyForm()||$('#thread-content [data-thread-deleted]')?.dataset.threadDeleted==='true')return;
    $('#reply-composer').hidden=false;const input=$('#thread-reply-body'),scroll=$('#thread-scroll');
    scroll.scrollTop+=input.getBoundingClientRect().top-scroll.getBoundingClientRect().top-40;input.focus({preventScroll:true});
  }
  async function openThread(id,hit,trigger,fromHistory=false){
    if(state.sending)return;
    id=Number(id);
    if(state.current!==id&&dirty(replyForm())&&!confirm('入力中の返信を破棄して、別のスレッドを開きますか？'))return;
    remember();const wasOpen=state.open;openView(trigger);
    if(!fromHistory&&!standalone){const h={...(history.state||{}),timelineThread:id,hit};if(wasOpen)history.replaceState(h,'','#thread-'+id);else history.pushState(h,'','#thread-'+id);}
    if(state.current===id&&$('[data-thread-parent]')){
      $('#list-message-'+id)?.classList.add('timeline-selected');
      const memory=state.memory.get(id);$('#thread-scroll').scrollTop=memory?.scroll||0;$('#thread-heading')?.focus({preventScroll:true});if(hit)jump(hit);return;
    }
    const generation=++state.threadRequest;state.threadController?.abort();state.threadController=new AbortController();
    if(!state.current)$('#thread-panel').innerHTML='<div class="timeline-thread-loading" role="status">読み込み中… <button class="timeline-search-back" data-timeline-back>一覧に戻る</button></div>';
    try{
      const html=await request('/staff-rooms/threads/'+id+'?'+params(),{signal:state.threadController.signal});
      if(generation!==state.threadRequest||!state.open)return;
      const fragment=parse(html);if(!fragment.querySelector('[data-thread-parent]'))throw new Error('返信を読み込めませんでした。');
      $('#thread-panel').replaceChildren(fragment);state.current=id;threadMeta();
      const memory=state.memory.get(id);$('#thread-scroll').scrollTop=memory?.scroll||0;
      if($('#reply-composer'))$('#reply-composer').hidden=!memory?.composer;
      $('#thread-heading').focus({preventScroll:true});if(hit)jump(hit);
      $$('#message-list > article').forEach(el=>el.classList.toggle('timeline-selected',Number(el.dataset.message)===id));
    }catch(e){
      if(generation!==state.threadRequest||e.name==='AbortError')return;
      if(!state.current)$('#thread-panel').innerHTML='<div class="timeline-thread-loading"><p role="alert">返信を読み込めませんでした。一覧は残っています。</p><button class="timeline-search-back" data-thread-retry="'+id+'">もう一度読み込む</button><button class="timeline-search-back" data-timeline-back>一覧に戻る</button></div>';
      else showError('[data-thread-error]',e.message+' 現在の返信と入力は残っています。');
    }
  }
  async function refreshThread(focusId=null){
    const id=state.current,generation=state.threadRequest,scroll=$('#thread-scroll'),y=scroll?.scrollTop||0;
    const html=await request('/staff-rooms/threads/'+id+'?messages_only=1&'+params());
    if(id!==state.current||generation!==state.threadRequest)return;
    $('#thread-content').replaceChildren(parse(html));threadMeta();scroll.scrollTop=y;
    if(focusId==='latest')latest();else if(focusId)jump(focusId);
  }
  async function poll(){
    if(document.hidden||state.polling||state.sending)return;
    state.polling=true;const id=state.current;
    try{
      const status=await request('/staff-rooms/status'+(id?'?parent_id='+id:''),{json:true});
      if(!standalone&&state.revision&&(status.revision!==state.revision||(state.day&&state.day!==status.day)))badge('#timeline-arrival',true);
      state.day=status.day;
      if(id&&id===state.current&&state.threadRevision&&status.thread_revision!==state.threadRevision){
        if(status.thread_deleted&&$('#thread-content [data-thread-deleted]')?.dataset.threadDeleted!=='true')await refreshThread();
        else badge('[data-thread-arrival]',true);
      }
    }catch{/* Keep the visible content; explicit refresh reports errors. */}
    finally{state.polling=false;}
  }
  async function submit(form){
    if(state.sending||state.listing)return;
    const isReply=form.matches('[data-reply-form]'),error=isReply?'#thread-post-error':'#message-post-error';
    const data=new FormData(form);showError(error,'');state.sending=true;controls();
    try{
      const saved=await request(form.action+(form.action.includes('?')?'&':'?')+params(),{body:data,json:true});
      form.reset();if(isReply){$('#thread-reply-target-note').hidden=true;$('#reply-composer').hidden=true;}else $('[data-message-composer]').open=false;
      draftUI();badge('#timeline-arrival',true);
      if(isReply)try{await refreshThread(saved.message_id);}catch{showError('[data-thread-error]','返信を保存しましたが、一覧を更新できませんでした。「新しい返信があります」から読み直してください。');badge('[data-thread-arrival]',true);}
      else showError(error,'投稿を保存しました。「新着・更新あり」から表示を更新できます。');
    }catch(e){showError(error,(e.status&&e.status<500?e.message:'送信を確認できませんでした。一覧で投稿結果を確認してください。')+' 入力は残っています。');}
    finally{state.sending=false;controls();}
  }
  async function remove(form){
    if(state.sending||!confirm('この投稿を削除します。返信は残ります。よろしいですか？'))return;
    state.sending=true;controls();const p=point(),parent=Number(form.dataset.parentId);
    try{
      await request(form.action,{body:new FormData(form),json:true});
      if($('#list-message-'+parent)){const html=await request('/staff-rooms/partials/message/'+parent+'?'+params());$('#list-message-'+parent).replaceWith(parse(html));restore(p);}
      if(state.current===parent)await refreshThread();badge('#timeline-arrival',true);
    }catch(e){showError(state.open?'[data-thread-error]':'#timeline-search-error',e.message);}
    finally{state.sending=false;controls();}
  }
  document.addEventListener('submit',e=>{
    const form=e.target;
    if(form.id==='timeline-search-form'){e.preventDefault();loadList({query:$('#timeline-search-input').value.trim(),period:$('#timeline-period').value});}
    else if(form.matches('[data-message-form],[data-reply-form]')){e.preventDefault();submit(form);}
    else if(form.matches('[data-delete-message]')){e.preventDefault();remove(form);}
  });
  document.addEventListener('click',e=>{
    const b=e.target.closest('button,a');if(!b)return;
    if(b.hasAttribute('data-thread-id')){e.preventDefault();openThread(b.dataset.threadId,b.dataset.searchHit,b);}
    else if(b.hasAttribute('data-timeline-back')){e.preventDefault();if(!state.sending)back();}
    else if(b.dataset.threadRetry)openThread(b.dataset.threadRetry,null,state.trigger,true);
    else if(b.hasAttribute('data-thread-latest'))latest();
    else if(b.hasAttribute('data-thread-compose'))composer();
    else if(b.hasAttribute('data-thread-collapse')){$('#reply-composer').hidden=true;draftUI();$('[data-thread-compose]').focus({preventScroll:true});}
    else if(b.hasAttribute('data-thread-discard')&&confirm('入力中の本文・添付・返信先を破棄しますか？')){replyForm().reset();$('#thread-reply-target-note').hidden=true;$('#reply-composer').hidden=true;draftUI();}
    else if(b.hasAttribute('data-thread-arrival'))refreshThread('latest').catch(err=>showError('[data-thread-error]',err.message));
    else if(b.id==='timeline-more')loadList({append:true});
    else if(b.id==='timeline-arrival')loadList();
    else if(b.hasAttribute('data-clear-timeline-search')){$('#timeline-search-input').value='';$('#timeline-period').value='all';loadList({query:'',period:'all'});}
    else if(b.hasAttribute('data-clear-files')){const form=b.dataset.clearFiles==='reply'?replyForm():$('[data-message-form]');form.querySelector('input[type=file]').value='';draftUI();}
  });
  document.addEventListener('change',e=>{if(e.target.id==='timeline-period')loadList({query:$('#timeline-search-input').value.trim(),period:e.target.value});if(e.target.type==='file')draftUI();});
  document.addEventListener('input',e=>{if(e.target.closest('[data-message-form],[data-reply-form]'))draftUI();});
  document.addEventListener('keydown',e=>{
    if(!state.open||standalone)return;
    if(e.key==='Escape'&&!state.sending){e.preventDefault();back();}
    if(e.key==='Tab'&&mobile()){
      const nodes=$$('#thread-panel a,#thread-panel button,#thread-panel input,#thread-panel textarea').filter(el=>!el.disabled&&el.getClientRects().length);
      const first=nodes[0],last=nodes.at(-1);if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
    }
  });
  window.addEventListener('popstate',e=>{
    if(standalone)return;
    if(state.sending){history.pushState(state.open?{timelineThread:state.current}:null,'',location.pathname+location.search+(state.open?'#thread-'+state.current:''));showError(state.open?'[data-thread-error]':'#message-post-error','送信結果を確認しています。処理が終わってから戻ってください。');return;}
    if(e.state?.timelineThread)openThread(e.state.timelineThread,e.state.hit,null,true);else if(state.open)close();
  });
  window.addEventListener('resize',()=>{if(state.open){if(mobile())lock();else unlock();}});
  window.StaffTimeline={composer,draftUI};
  if(!standalone){const initial=$('[data-timeline-result]');if(initial)listMeta(initial,false);const direct=location.hash.match(/^#thread-(\d+)$/);if(direct){history.replaceState(null,'',location.pathname+location.search);openThread(Number(direct[1]));}}
  else threadMeta();
  setInterval(poll,5000);document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll();});
})();
