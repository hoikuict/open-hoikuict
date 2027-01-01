/* Preserve the current form (including browser-held Files) on any rejected save. */
(() => {
  'use strict';
  const form = document.getElementById('notice-form');
  const preview = document.getElementById('notice-preview');
  if (!form && !preview) return;
  let dirty = false, busy = false, allowLeave = false, destination = '';
  const field = (f, name) => name === 'body' ? document.getElementById('notice-editor') : f.elements.namedItem(name);
  function clearErrors(f) {
    f.querySelectorAll('.notice-field-error,.notice-validation-summary').forEach(e=>e.remove());
    f.querySelectorAll('.notice-field-invalid').forEach(e=>{e.classList.remove('notice-field-invalid');e.removeAttribute('aria-invalid');e.removeAttribute('aria-describedby');});
  }
  function errors(f, list, heading) {
    clearErrors(f);
    const box=document.createElement('div');box.className='notice-validation-summary';box.role='alert';box.tabIndex=-1;
    const title=document.createElement('strong');title.textContent=heading||(f===form?'まだ保存できません。入力内容は残っています。':'処理できませんでした。入力内容は残っています。');box.append(title);
    list.forEach((err,i)=>{
      const input=field(f,err.field), button=document.createElement('button');button.type='button';button.textContent=err.message;box.append(button);
      button.addEventListener('click',()=>{if(input?.focus){input.scrollIntoView({block:'center'});input.focus({preventScroll:true});}});
      if(input?.classList){input.classList.add('notice-field-invalid');input.setAttribute('aria-invalid','true');const p=document.createElement('p');p.id=`notice-error-${f===form?'editor':f.action.split('/').pop()}-${i}`;p.className='notice-field-error';p.textContent=err.message;input.setAttribute('aria-describedby',p.id);input.insertAdjacentElement('afterend',p);}
    });
    if(f===form)document.getElementById('notice-save-actions').before(box);else f.append(box);
    box.scrollIntoView({block:'center'});box.focus({preventScroll:true});return box;
  }
  function targetError() {
    const type=field(form,'target_type').value;
    if(!['all','classroom','child'].includes(type))return {field:'target_type',message:'配信対象を選択してください。'};
    if(type==='all')return null;
    const name=type==='classroom'?'target_classroom_id':'target_child_id',label=type==='classroom'?'クラス':'園児',input=field(form,name);
    if(!input.value)return {field:name,message:`配信する${label}を選択してください。`};
    if(input.selectedOptions[0]?.dataset.unavailable==='true')return {field:name,message:`選んだ${label}は現在選択できません。別の対象を選び直してください。`};
    return null;
  }
  function refreshTarget(reset=false) {
    const type=field(form,'target_type').value,cl=field(form,'target_classroom_id'),ch=field(form,'target_child_id');
    if(reset){cl.value='';ch.value='';clearErrors(form);}
    cl.parentElement.hidden=type!=='classroom';cl.disabled=type!=='classroom';ch.parentElement.hidden=type!=='child';ch.disabled=type!=='child';
    const box=document.createElement('div');box.className='notice-target-summary';
    const lead=document.createElement('p');lead.textContent='配信対象の確認';box.append(lead);
    const label=document.createElement('strong'),note=document.createElement('p'),error=targetError();
    if(error){box.classList.add('is-invalid');label.textContent=type?'配信対象が未確定です':'配信対象が未選択です';note.textContent=error.message+' 全保護者への自動変更は行いません。';}
    else if(type==='all'){box.classList.add('is-all');label.textContent='全保護者';note.textContent='全保護者へのお知らせです。クラス・園児の限定はありません。';}
    else {label.textContent=type==='classroom'?`クラス：${cl.selectedOptions[0].textContent}`:`園児：${ch.selectedOptions[0].textContent}`;note.textContent=type==='classroom'?'このクラスの園児に紐づく保護者が対象です。':'この園児に紐づく保護者が対象です。';}
    box.append(label,note);
    if(type==='all'&&field(form,'expected_revision')){const p=document.createElement('p');p.textContent='保存済みのお知らせです。作成時に意図した対象か、申請前に確認してください。';box.append(p);}
    document.getElementById('notice-live-target').replaceChildren(box);
  }
  function validateEditor() {
    const list=[],get=name=>field(form,name).value;
    if(!get('title').trim())list.push({field:'title',message:'タイトルを入力してください。'});
    const files=[...field(form,'attachments').files];
    const removed=form.querySelectorAll('[name=remove_attachment_ids]:checked').length;
    const kept=form.querySelectorAll('[name=remove_attachment_ids]').length-removed;
    if(!document.getElementById('notice-editor').innerText.trim()&&!files.length&&!kept)list.push({field:'body',message:'本文または添付ファイルを入力してください。'});
    if(get('publish_start_at')&&get('publish_end_at')&&get('publish_end_at')<get('publish_start_at'))list.push({field:'publish_end_at',message:'公開終了は公開開始以降を指定してください。'});
    const target=targetError();if(target)list.push(target);
    if(files.length+kept>5)list.push({field:'attachments',message:'添付は既存のファイルと合わせて5件以内にしてください。'});
    if(files.some(f=>f.size>10*1024*1024))list.push({field:'attachments',message:'1件10MB以下のファイルを選んでください。'});
    return list;
  }
  async function send(f) {
    if(busy)return;
    const isEditor=f===form;
    const list=isEditor?validateEditor():f.action.endsWith('/reject')&&!field(f,'reason').value.trim()?[{field:'reason',message:'差戻し理由を入力してください。'}]:[];
    if(list.length){errors(f,list);return;}
    clearErrors(f);
    const data=new FormData(f);
    if(isEditor){data.set('body_html',document.getElementById('notice-editor').innerHTML);data.set('body',document.getElementById('notice-editor').innerText.trim());}
    busy=true;const root=form||preview;root.setAttribute('aria-busy','true');
    const disabled=[...f.querySelectorAll('input,select,textarea,button'),...root.querySelectorAll('button[type=submit]')].filter((e,i,a)=>a.indexOf(e)===i).map(e=>[e,e.disabled]);
    disabled.forEach(([e])=>{e.disabled=true;});
    const editor=document.getElementById('notice-editor');if(editor)editor.contentEditable='false';
    try {
      const response=await fetch(f.action,{method:'POST',body:data,credentials:'same-origin',headers:{'Accept':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf-token]')?.content||''}});
      const url=new URL(response.url);
      if(response.ok&&response.redirected&&url.origin===location.origin&&/^\/notices\/\d+\/preview$/.test(url.pathname)){allowLeave=true;dirty=false;location.assign(url.href);return;}
      let detail;try{detail=(await response.json()).detail;}catch{detail=null;}
      const fallback=response.status===401||response.status===403||url.pathname.includes('login')?'ログイン状態または操作権限を確認してください。入力内容は残っています。':'処理結果を確認できませんでした。入力内容は残っています。';
      const messages=Array.isArray(detail?.errors)?detail.errors:Array.isArray(detail)?detail.map(e=>({field:e.loc?.at(-1)||'',message:'入力内容を確認してください。'})):[{field:'',message:typeof detail==='string'?detail:detail?.message||fallback}];
      messages.forEach(err=>{
        if(!err.field?.startsWith('target_'))return;
        if(isEditor&&err.message.startsWith('選んだ')){const option=field(f,err.field)?.selectedOptions?.[0];if(option)option.dataset.unavailable='true';refreshTarget();}
        if(preview){const box=document.getElementById('notice-saved-target');box.classList.add('is-invalid');box.querySelector('[data-target-description]').textContent=err.message;err.message+=f.action.endsWith('/approve')?' 理由を付けて差戻し、配信対象の修正を依頼してください。':' 下書きを編集して配信対象を修正してください。';}
      });
      const box=errors(f,messages);
      if(response.status===409||response.status>=500){const a=document.createElement('a');const existing=!!field(f,'expected_revision');a.href=existing?(isEditor?f.action.replace(/\/edit$/,'/preview'):location.href):'/notices/';a.target='_blank';a.rel='noopener';a.textContent=existing?'最新の確認画面を別タブで開く':'一覧を別タブで開く';box.append(a);}
    } catch {
      const box=errors(f,[{field:'',message:'通信結果を確認できません。入力は残っています。再操作の前に、一覧を別タブで開いて保存結果を確認してください。'}]);
      const a=document.createElement('a');a.href='/notices/';a.target='_blank';a.rel='noopener';a.textContent='一覧を別タブで開く';box.append(a);
    } finally {
      busy=false;root.removeAttribute('aria-busy');disabled.forEach(([e,was])=>{e.disabled=was;});if(editor)editor.contentEditable='true';
    }
  }
  const forms=form?[form]:[...preview.querySelectorAll('form[method=post]')];
  forms.forEach(f=>{f.noValidate=true;f.addEventListener('submit',e=>{e.preventDefault();send(f);});});
  if(!form)return;
  form.querySelectorAll('input[name],select[name]').forEach((input,i)=>{if(!input.id)input.id=`notice-field-${i}`;if(input.previousElementSibling?.tagName==='LABEL')input.previousElementSibling.htmlFor=input.id;});
  document.getElementById('notice-editor').setAttribute('aria-label','本文');
  field(form,'target_type').addEventListener('change',()=>refreshTarget(true));
  ['target_classroom_id','target_child_id'].forEach(name=>field(form,name).addEventListener('change',()=>refreshTarget()));
  refreshTarget();
  form.addEventListener('input',()=>{dirty=true;});form.addEventListener('change',()=>{dirty=true;});
  window.addEventListener('beforeunload',e=>{if(dirty&&!allowLeave){e.preventDefault();e.returnValue='';}});
  const dialog=document.getElementById('notice-leave-dialog');
  document.addEventListener('click',e=>{
    const link=e.target.closest('a[href]');
    if(!link||!dirty||allowLeave||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey||e.button!==0||link.target==='_blank'||link.hasAttribute('download')||link.getAttribute('href').startsWith('#'))return;
    e.preventDefault();destination=link.href;dialog.showModal();
  });
  document.getElementById('notice-stay').addEventListener('click',()=>{dialog.close();destination='';});
  document.getElementById('notice-leave').addEventListener('click',()=>{allowLeave=true;dirty=false;dialog.close();location.assign(destination);});
})();
