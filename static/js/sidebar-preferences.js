(() => {
  'use strict';
  const sidebar=document.getElementById('staff-sidebar'), nav=document.getElementById('staff-navigation');
  if(!sidebar || !nav || !sidebar.dataset.staffUser)return;
  const $=id=>document.getElementById(id), expectedUser=sidebar.dataset.staffUser;

  // Remember just one staff member's choice in this tab, independently of menu personalization.
  const collapsedKey='hoikuict.sidebar.collapsedBy';
  function rememberCollapsed(hidden) {
    try {
      if(hidden)sessionStorage.setItem(collapsedKey,expectedUser);
      else sessionStorage.removeItem(collapsedKey);
    } catch { /* Keep the control usable when browser storage is disabled. */ }
  }
  function readCollapsed(fallback=false) {
    try {
      const owner=sessionStorage.getItem(collapsedKey);
      if(owner && owner!==expectedUser)rememberCollapsed(false);
      return owner===expectedUser;
    } catch { return fallback; }
  }
  document.querySelector('form[action="/staff/logout"]')?.addEventListener('submit',()=>rememberCollapsed(false));

  function installSidebarToggle() {
    let collapsed=readCollapsed();
    const shell=sidebar.parentElement, main=shell.querySelector(':scope > div > main');
    if(!main || $('contact-wide'))return; // The contact list already restores its own wide view.
    const wide=window.matchMedia('(min-width:1024px)');
    const bar=create('div','sb-viewbar no-print');
    const toggle=button('','toggle-sidebar');
    toggle.setAttribute('aria-controls',sidebar.id);
    toggle.innerHTML=`<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
      <rect x="2" y="4" width="20" height="16" rx="2"/><path d="M9 4v16"/><path class="sb-arrow" d="m17 9-3 3 3 3"/>
    </svg>`;
    const label=document.createElement('span');
    toggle.append(label);
    bar.append(toggle);
    const crumbs=main.querySelector(':scope > .plan-breadcrumb');
    if(crumbs)bar.append(crumbs);
    const name=sidebar.querySelector('.sb-identity-name');
    if(name)bar.append(name.cloneNode(true));
    main.prepend(bar);
    shell.classList.add('sb-layout');

    function update() {
      const hidden=wide.matches && collapsed;
      shell.classList.toggle('sb-collapsed',hidden);
      toggle.setAttribute('aria-expanded',String(!hidden));
      label.textContent=hidden?'メニューを表示':'メニューを隠す';
    }
    toggle.addEventListener('click',()=>{
      collapsed=!collapsed;
      rememberCollapsed(collapsed);
      update();
    });
    // A page restored from the back/forward cache may predate a toggle on another page.
    window.addEventListener('pageshow',event=>{
      if(!event.persisted)return;
      collapsed=readCollapsed(collapsed);
      update();
    });
    wide.addEventListener('change',()=>{
      // Clear an open mobile drawer before switching layouts, including its backdrop.
      if(!sidebar.classList.contains('-translate-x-full'))closeMobileSidebar();
      update();
    });
    update();
    new ResizeObserver(()=>{
      shell.style.setProperty('--sb-bar-height',bar.offsetHeight+'px');
    }).observe(bar);
  }
  installSidebarToggle();

  const endpoint='/api/staff/sidebar-preferences';
  const originals=[...nav.querySelectorAll('a[data-menu-id]')];
  const entries=originals.map(anchor=>({id:anchor.dataset.menuId,label:anchor.firstChild.textContent.trim(),category:anchor.parentElement.parentElement.querySelector(':scope > p')?.textContent.trim()||'設定',anchor}));
  const byId=new Map(entries.map(item=>[item.id,item]));
  let allowed=new Set(entries.map(item=>item.id)), saved={order:entries.filter(item=>item.id!=='home').map(item=>item.id),hidden:[],custom:false,version:0};
  let loaded=false, draft=null, editingVersion=0, busy=false, lastFocus=null, dragged=null, toastTimer, loadRequest=null;
  const clone=value=>JSON.parse(JSON.stringify(value));
  const standard=()=>({order:entries.filter(item=>item.id!=='home'&&allowed.has(item.id)).map(item=>item.id),hidden:[],custom:false,version:saved.version});
  const visible=settings=>settings.order.filter(id=>allowed.has(id)&&byId.has(id)&&!settings.hidden.includes(id));
  const signature=settings=>JSON.stringify({order:settings.order,hidden:[...settings.hidden].sort(),custom:settings.custom});
  const dirty=()=>draft && signature(draft)!==signature(saved);
  function create(tag,className,text){const e=document.createElement(tag);if(className)e.className=className;if(text!==undefined)e.textContent=text;return e;}
  function button(text,id){const e=create('button','',text);e.type='button';if(id)e.id=id;return e;}
  function toast(message){$('sidebar-toast').textContent=message;$('sidebar-toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('sidebar-toast').hidden=true,5000);}
  function menuLink(id,{extra=false,preview=false}={}){
    const item=byId.get(id), link=preview?create('div','sb-menu-link',item.label):item.anchor.cloneNode(true);
    link.classList.add('sb-menu-link');link.dataset.menuId=id;
    if(!preview && extra && saved.hidden.includes(id))link.append(create('small','','非表示中'));
    if(preview && item.anchor.classList.contains('bg-indigo-50'))link.classList.add('sb-active');
    return link;
  }
  function grouped(container,{preview=false,all=false,settings=saved}={}){
    for(const category of [...new Set(entries.map(item=>item.category))]){
      const items=entries.filter(item=>item.category===category && allowed.has(item.id) && (all||item.id==='home'||!settings.hidden.includes(item.id)));
      if(!items.length)continue;
      const group=create('div',all?'sb-all-group':'');group.append(create(all?'h3':'p',all?'':'sb-menu-group',category));
      items.forEach(item=>group.append(menuLink(item.id,{extra:all,preview})));container.append(group);
    }
  }
  const controls=create('div','sb-personal-actions');
  const editButton=button('メニューを編集','sidebar-edit-button'),allButton=button('すべてのメニュー','sidebar-all-button');
  editButton.disabled=true;controls.append(allButton);
  const loadStatus=create('div','sb-load-status');loadStatus.setAttribute('role','status');loadStatus.textContent='メニュー設定を読み込み中…';controls.append(loadStatus);nav.before(controls);
  const bottomActions=create('div','sb-bottom-actions');bottomActions.append(editButton);nav.after(bottomActions);
  function renderSidebar(){
    nav.replaceChildren();
    if(!saved.custom){nav.append(create('p','sb-personal-label','標準のメニュー'));grouped(nav);}
    else {const caption=create('p','sb-personal-label','自分のメニュー');caption.append(create('span','',`${visible(saved).length+1}項目`));nav.append(caption);const list=create('div','sb-personal-list');list.append(menuLink('home'));visible(saved).forEach(id=>list.append(menuLink(id)));nav.append(list);}
  }
  function accept(value){
    if(value.user_id!==expectedUser)throw Object.assign(Error('ログイン中の職員が切り替わりました。入力内容を控え、画面を再読み込みしてください。'),{code:'user_changed'});
    if(!Array.isArray(value.allowed_ids)||!Array.isArray(value.order)||!Array.isArray(value.hidden)||!Number.isInteger(value.version))throw Error('メニュー設定を読み込めませんでした。');
    if(value.allowed_ids.some(id=>!byId.has(id)))throw Object.assign(Error('メニューの一覧が変更されました。入力内容を控え、画面を再読み込みしてください。'),{code:'catalog_changed'});
    allowed=new Set(['home',...value.allowed_ids]);saved={order:value.order.filter(id=>allowed.has(id)&&id!=='home'),hidden:value.hidden.filter(id=>allowed.has(id)&&id!=='home'),custom:value.custom===true,version:value.version};
    loaded=true;editButton.disabled=false;loadStatus.hidden=true;renderSidebar();
  }
  async function request(method='GET',body){
    const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),15000);
    try{
      const response=await fetch(endpoint,{method,credentials:'same-origin',cache:'no-store',headers:{Accept:'application/json',...(body?{'Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name="csrf-token"]')?.content||''}:{})},body:body?JSON.stringify(body):undefined,signal:controller.signal,redirect:'error'});
      const data=await response.json();
      if(!response.ok){
        if(response.status===401||response.status===403)throw Object.assign(Error('ログイン状態が変わったか、有効期限が切れました。編集内容を控え、画面を再読み込みしてください。'),{code:'auth_changed',status:response.status});
        const detail=data.detail;throw Object.assign(Error(typeof detail==='string'?detail:detail?.message||'メニュー設定を処理できませんでした。'),{code:detail?.code,status:response.status});
      }
      return data;
    }catch(error){if(error.name==='AbortError')throw Error('応答を確認できませんでした。編集内容は残っています。もう一度お試しください。');throw error;}
    finally{clearTimeout(timer);}
  }
  async function load(){
    if(loadRequest)return loadRequest;
    loadRequest=(async()=>{
      try{accept(await request());return true;}
      catch(error){loaded=false;editButton.disabled=true;loadStatus.hidden=false;loadStatus.replaceChildren(create('p','',error.message||'メニュー設定を読み込めませんでした。'));const retry=button('再読み込み');retry.onclick=()=>load();loadStatus.append(retry);return false;}
      finally{loadRequest=null;}
    })();return loadRequest;
  }
  function closeMobileSidebar(){sidebar.querySelector('[data-sidebar-close]')?.click();}
  function openDialog(id){lastFocus=document.activeElement;closeMobileSidebar();$(id).showModal();document.body.classList.add('sidebar-modal-open');}
  function closeDialog(id){$(id).close();document.body.classList.remove('sidebar-modal-open');if(innerWidth<1024&&lastFocus&&sidebar.contains(lastFocus))document.querySelector('[data-sidebar-open]')?.focus();else if(lastFocus?.isConnected)lastFocus.focus();}
  function preview(){
    const target=$('sb-menu-preview');target.replaceChildren();
    if(!draft.custom)grouped(target,{preview:true,settings:draft});
    else {target.append(menuLink('home',{preview:true}));visible(draft).forEach(id=>target.append(menuLink(id,{preview:true})));}
    if(!visible(draft).length)target.append(create('p','sb-preview-empty','「すべてのメニュー」から各項目を開けます。'));
    $('sb-edit-count').textContent=`${visible(draft).length+1}項目を表示 / ${allowed.size}項目`;
    $('sb-dirty-label').textContent=dirty()?'変更はまだ保存していません':'保存済みの内容と同じです';
  }
  function renderEditor(focusId,control){
    const list=$('sb-edit-list');list.replaceChildren();
    draft.order.forEach((id,index)=>{
      const item=byId.get(id),row=create('li',`sb-edit-row${draft.hidden.includes(id)?' sb-is-hidden':''}`);row.dataset.id=id;
      const handle=create('span','sb-drag-handle','⠿');handle.draggable=true;handle.dataset.drag=id;handle.setAttribute('aria-hidden','true');row.append(handle);
      const label=create('label'),input=create('input');input.type='checkbox';input.checked=!draft.hidden.includes(id);input.dataset.toggle=id;input.setAttribute('aria-label',`${item.label}を表示`);
      const title=create('span','sb-item-title',item.label);title.append(create('span','sb-item-category',item.category));label.append(input,title);row.append(label);
      const moves=create('div','sb-move-buttons');for(const [direction,text] of [['up','上へ'],['down','下へ']]){const b=button(text);b.dataset.move=direction;b.dataset.id=id;b.disabled=direction==='up'?index===0:index===draft.order.length-1;b.setAttribute('aria-label',`${item.label}を${text}`);moves.append(b);}row.append(moves);list.append(row);
    });preview();
    if(focusId){const target=list.querySelector(control==='toggle'?`[data-toggle="${focusId}"]`:`[data-id="${focusId}"][data-move="${control}"]`);(target&&!target.disabled?target:list.querySelector(`[data-toggle="${focusId}"]`))?.focus({preventScroll:true});}
  }
  function clearError(){$('sb-editor-error').hidden=true;$('sb-editor-error').replaceChildren();}
  function showError(error){
    const box=$('sb-editor-error');box.replaceChildren(create('p','',error.message||'保存できませんでした。編集内容は残っています。'));box.hidden=false;
    if(['conflict','catalog_changed'].includes(error.code)){
      const retry=button('最新の設定を読み込む','sb-reload-latest');retry.onclick=async()=>{
        if(!window.confirm('編集中の変更を破棄して、最新の設定を読み込みますか？'))return;
        setBusy(true);try{accept(await request());draft=clone(saved);editingVersion=saved.version;clearError();renderEditor();}catch(e){showError(e);}finally{setBusy(false);}
      };box.append(retry);
    }
  }
  function setBusy(value){busy=value;$('sidebar-editor').setAttribute('aria-busy',String(value));$('sb-save-edit').textContent=value?'保存中…':'保存';$('sb-save-edit').disabled=value;$('sb-edit-list').inert=value;for(const id of ['sb-reset-default','sb-cancel-edit','sb-editor-close','sb-discard-editing','sb-keep-editing','sb-reload-latest'])if($(id))$(id).disabled=value;}
  async function startEdit(){
    if(busy)return;editButton.disabled=true;
    if(!await load())return;
    draft=clone(saved);editingVersion=saved.version;clearError();$('sb-discard-confirm').hidden=true;$('sb-preview-details').open=innerWidth>700;renderEditor();openDialog('sidebar-editor');
  }
  function finishEdit(){draft=null;closeDialog('sidebar-editor');}
  function requestClose(){if(busy)return;if(dirty()){$('sb-discard-confirm').hidden=false;$('sb-keep-editing').focus();}else finishEdit();}
  async function save(){
    if(busy||!draft)return;clearError();setBusy(true);
    try{const value=await request('PUT',{user_id:expectedUser,version:editingVersion,order:draft.order,hidden:draft.hidden,custom:draft.custom});accept(value);finishEdit();toast('自分のメニューを保存しました。');}
    catch(error){showError(error);}finally{setBusy(false);}
  }
  editButton.onclick=startEdit;
  allButton.onclick=()=>{$('sb-all-menu-list').replaceChildren();grouped($('sb-all-menu-list'),{all:true});openDialog('sidebar-all-menu');};
  $('sb-edit-list').addEventListener('change',event=>{const id=event.target.dataset.toggle;if(!id||busy)return;draft.hidden=event.target.checked?draft.hidden.filter(value=>value!==id):[...new Set([...draft.hidden,id])];draft.custom=true;clearError();renderEditor(id,'toggle');});
  $('sb-edit-list').addEventListener('click',event=>{const b=event.target.closest('[data-move]');if(!b||busy)return;const index=draft.order.indexOf(b.dataset.id),next=index+(b.dataset.move==='up'?-1:1);if(next<0||next>=draft.order.length)return;[draft.order[index],draft.order[next]]=[draft.order[next],draft.order[index]];draft.custom=true;clearError();renderEditor(b.dataset.id,b.dataset.move);});
  const list=$('sb-edit-list');
  list.addEventListener('dragstart',event=>{dragged=event.target.dataset.drag;if(!dragged||busy){event.preventDefault();return;}event.dataTransfer.setData('text/plain',dragged);event.dataTransfer.effectAllowed='move';});
  list.addEventListener('dragover',event=>{const row=event.target.closest('.sb-edit-row');if(row&&dragged){event.preventDefault();row.classList.add('sb-drag-over');const box=$('sidebar-editor').querySelector('.sb-editor-body'),rect=box.getBoundingClientRect();if(event.clientY<rect.top+55)box.scrollTop-=18;else if(event.clientY>rect.bottom-55)box.scrollTop+=18;}});
  list.addEventListener('dragleave',event=>event.target.closest('.sb-edit-row')?.classList.remove('sb-drag-over'));
  function endDrag(){dragged=null;list.querySelectorAll('.sb-drag-over').forEach(e=>e.classList.remove('sb-drag-over'));}
  list.addEventListener('drop',event=>{event.preventDefault();const target=event.target.closest('.sb-edit-row')?.dataset.id;if(dragged&&target&&target!==dragged&&!busy){const moved=dragged;draft.order=draft.order.filter(id=>id!==moved);draft.order.splice(draft.order.indexOf(target),0,moved);draft.custom=true;clearError();renderEditor(moved,'toggle');}endDrag();});list.addEventListener('dragend',endDrag);
  $('sb-reset-default').onclick=()=>{draft=standard();clearError();renderEditor();$('sb-dirty-label').textContent='標準に戻す変更は、保存すると反映されます。';};
  $('sb-cancel-edit').onclick=requestClose;$('sb-editor-close').onclick=requestClose;$('sb-save-edit').onclick=save;
  $('sb-keep-editing').onclick=()=>{$('sb-discard-confirm').hidden=true;$('sb-cancel-edit').focus();};$('sb-discard-editing').onclick=finishEdit;
  $('sidebar-editor').addEventListener('cancel',event=>{event.preventDefault();requestClose();});
  $('sidebar-all-menu').addEventListener('cancel',event=>{event.preventDefault();closeDialog('sidebar-all-menu');});
  $('sidebar-all-menu').querySelectorAll('[data-sb-close-all]').forEach(b=>b.onclick=()=>closeDialog('sidebar-all-menu'));
  window.addEventListener('pageshow',event=>{if(event.persisted&&!draft)load();});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!draft&&loaded)load();});
  load();
})();
