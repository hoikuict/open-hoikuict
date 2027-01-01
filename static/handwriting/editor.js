'use strict';
(() => {
const $=s=>document.querySelector(s);
const area=$('#pages'), popup=$('#modal'), inspector=$('#inspect');
const escapeHtml=t=>String(t).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const gsiUrl='https://maps.gsi.go.jp/development/ichiran.html';
const credit=t=>`<a href="${gsiUrl}" target="_blank" rel="noreferrer">${escapeHtml(t)}</a>`;
const glyphs={
  submit:'M21 3 3 10l7 3 3 8 8-18zM10 13 21 3',
  lock:'M6 10h12a1 1 0 011 1v9a1 1 0 01-1 1H6a1 1 0 01-1-1v-9a1 1 0 011-1zM8 10V7a4 4 0 018 0v3M12 14v3',
  palette:'M12 3a9 9 0 1 0 0 18c2 0 2.45-1.7 1.38-3.12C12.3 16.4 13.14 15 15 15h2.4c2.21 0 3.6-1.63 3.6-3.8C21 6.6 17 3 12 3z M7.1 12h.2 M9.1 8h.2 M13.8 7.2h.2 M17 10.5h.2',
  image:'M5 4h14a2 2 0 012 2v12a2 2 0 01-2 2H5a2 2 0 01-2-2V6a2 2 0 012-2zM3 17l6-6 4 4 3-3 5 5M17 8a1 1 0 11-2 0 1 1 0 012 0',
  fit:'M3 9V3h6M15 3h6v6M3 15v6h6M21 15v6h-6M7 8h10v8H7z',
  pen:'M13 6l5 5m-14 9 5-1 12-12a2 2 0 000-3l-1-1a2 2 0 00-3 0L5 15zM3 21h18',
  map:'M3 5l6-2 6 2 6-2v16l-6 2-6-2-6 2z M9 3v16 M15 5v16',
  back:'M20 12H4m7-7-7 7 7 7',arrow:'M4 12h16m-7-7 7 7-7 7',
  close:'M5 5l14 14M19 5 5 19',check:'M4 12l5 5L20 6',
  copy:'M8 9a1 1 0 011-1h10a1 1 0 011 1v10a1 1 0 01-1 1H9a1 1 0 01-1-1zM4 16V5a1 1 0 011-1h11',
  save:'M5 3h12l4 4v13H3V3zM8 3v6h8V3M8 20v-7h8v7',
  eye:'M1 12Q12 -3 23 12 12 27 1 12zM15 12a3 3 0 11-6 0 3 3 0 016 0',
  grid:'M3 3h18v18H3zM9 3v18m6-18v18M3 9h18M3 15h18',
  print:'M6 9V3h12v6M6 18H3V9h18v9h-3M6 14h12v7H6z',
  users:'M15 21v-3a4 4 0 00-4-4H6a4 4 0 00-4 4v3M12 7a4 4 0 11-8 0 4 4 0 018 0M16 4a4 4 0 010 7m2 4q4 0 4 5',
  help:'M22 12a10 10 0 11-20 0 10 10 0 0120 0M9 9a3 3 0 116 0c0 3-3 2-3 5M12 17v.3',
  layers:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
};
const icon=k=>`<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${glyphs[k]}"/></svg>`;
const btn=(act,txt,cls='',extra='')=>`<button type="button" data-act="${act}" class="kg-btn ${cls}" ${extra}>${txt}</button>`;
const closeBtn=btn('close',icon('close'),'plain','aria-label="閉じる"');
const desk=DrawingDesk;
let current=null,busy=false,folder='drafts',tab='all',toastTimer;
// Shared by both editors on this browser. A layout preference never changes a draft.
const paletteKey='handwriting-side-'+area.dataset.user;
let paletteSide='right';
try {
  if(localStorage.getItem(paletteKey)==='left')paletteSide='left';
} catch { /* Private storage can be unavailable. */ }
function palettePicker(){
  const choice=(side,label)=>btn('palette',label,'',
    `disabled data-side="${side}" aria-label="パレットを${side==='hidden'?'隠す':label+'に表示'}" aria-pressed="${paletteSide===side}"`);
  return `<div class="kg-palette" role="group" aria-label="パレットの表示">
    <span>パレット</span>${choice('left','左')}${choice('right','右')}${choice('hidden','隠す')}</div>`;
}
function syncPalette(){
  const {paletteHidden,hasEdgeControl}=current;
  for(const button of area.querySelectorAll('.kg-palette button')){
    button.setAttribute('aria-pressed',String(button.dataset.side===(paletteHidden?'hidden':paletteSide)));
  }
  const restore=$('[data-act="restore-palette"]');
  restore.dataset.edge=paletteSide;
  restore.hidden=!paletteHidden||hasEdgeControl;
}
function rememberSide(side){
  paletteSide=side;
  syncPalette();
  try { localStorage.setItem(paletteKey,side); } catch { /* Retain for this page only. */ }
}
function feedback(msg,bad=false) {
  clearTimeout(toastTimer);
  const t=$('#toast');
  t.textContent=msg;t.classList.toggle('bad',bad);t.hidden=false;
  toastTimer=setTimeout(()=>{t.hidden=true;},3800);
}
function modal(title,body,footer,style=''){
  popup.className='kg-dialog '+style;
  popup.innerHTML=`<div class="kg-dhead"><h2 id="modal-title">${title}</h2>${closeBtn}</div>
    <section class="kg-dbody">${body}</section><div class="kg-dfoot">${footer}</div>`;
  popup.setAttribute('aria-labelledby','modal-title');
  if(!popup.open)popup.showModal();
}
function fail(message) {
  if(popup.open||inspector.open){
    const d=popup.open?popup:inspector;
    let note=d.querySelector('.kg-error');
    if(!note){note=document.createElement('p');note.className='kg-error';note.role='alert';d.querySelector('.kg-dhead').after(note);}
    note.textContent=message;return;
  }
  if(current){
    $('#edit-error').hidden=false;
    $('#edit-error span').textContent=message;
  }else feedback(message,true);
}

async function unpack(project) {
  const {width,height}=project;
  const layers=await Promise.all(project.layers.map(async l=>{
    const src=new Image();src.src=l.image;await src.decode();
    const image=Paper.canvas(width,height);image.getContext('2d').drawImage(src,0,0);
    return {...l,image};
  }));
  return {width,height,layers};
}
const kindName=k=>k==='map'?'散歩マップ':'手書きお便り';
const reviewLabels={pending:'確認待ち',approved:'確認済み',returned:'差し戻し'};
const timeText=t=>new Date(t).toLocaleString('ja-JP',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
const reviewBadge=r=>`<span class="kg-result kg-${r.status}">${reviewLabels[r.status]}</span>`;
// Keep the source row, including a submission row that opens a different draft ID.
function libraryPosition(button){
  const row=button?.closest('.kg-row');
  return {folder,tab,y:window.scrollY,id:row?.dataset.id,top:row?.getBoundingClientRect().top,
    action:button?.dataset.act,thumb:button?.classList.contains('kg-thumb')};
}
function restoreLibrary(origin){
  const row=origin?.id&&Array.from($('#rows').children).find(el=>el.dataset.id===origin.id);
  if(!row){window.scrollTo(0,origin?.y||0);return;}
  const control=row.querySelector(origin.thumb?'.kg-thumb':`.kg-actions [data-act="${origin.action}"]`);
  control?.focus({preventScroll:true});
  const top=Math.min(origin.top,window.innerHeight-row.offsetHeight-8);
  window.scrollBy(0,row.getBoundingClientRect().top-top);
}
async function library(destination,origin=destination?null:current?.origin){
  if(current?.id && location.search)history.replaceState(null,'','/handwriting/');
  if(current)clearInterval(current.watch);
  current=null;document.body.classList.remove('immersive');
  area.replaceChildren();
  area.textContent='手書き文書を読み込んでいます…';
  try{await desk.refresh();}
  catch(error){
    area.innerHTML='<div class="kg-error">'+escapeHtml(error.message)+btn('retry','再読込')+'</div>';
    area.querySelector('[data-act=retry]').onclick=()=>library(destination,origin);
    return;
  }
  folder=desk.person.canEdit?(destination||origin?.folder||'drafts'):desk.person.admin?'reviews':'shared';
  tab=folder===origin?.folder?origin.tab:'all';
  document.title='手書き文書｜open-hoikuict';
  area.innerHTML=`<div class="kg-library">
    <header class="kg-header"><h1>手書き文書</h1>${btn('guide',icon('help')+'使い方','plain')}</header>
    <div class="kg-create">
      ${['map','letter'].map((k,i)=>`<button type="button" class="kg-start kg-${k}" data-act="new-${k}">
        <span class="kg-card-art"><img src="/static/handwriting/${k}.svg" alt=""></span>
        <span class="kg-intro"><strong>${kindName(k)}</strong>
        <span>${i?'方眼の上に文字や絵を重ねて手書き':'地理院地図に経路や注意点を書き込む'}</span>
        <span class="kg-cta">${icon(i?'pen':'map')}${i?'用紙を選ぶ':'地図を選ぶ'}${icon('arrow')}</span></span>
      </button>`).join('')}
    </div>
    <nav class="kg-folders" aria-label="手書き文書の一覧">
      ${[['drafts','lock','自分の下書き',desk.mine().length],['reviews','submit','文書の確認依頼',desk.requests().length],['shared','users','職員共有',desk.shared().length]].filter(([id])=>id!=='drafts'||desk.person.canEdit).map(([id,g,label,n])=>
        btn('folder',icon(g)+label+'<span>'+n+'</span>','',`data-folder="${id}"`)).join('')}
    </nav>
    <div class="kg-heading"><h2 id="folder-name"></h2><div id="filters" role="group" aria-label="原稿の絞り込み"></div></div>
    <p id="folder-description"></p>
    <div id="rows"></div>
    <p class="kg-footnote">${credit('地図の出典　国土地理院「地理院タイル」')}　・　<a href="/document-reviews/">すべての文書の確認依頼へ</a></p>
    </div>`;
  renderRows();restoreLibrary(folder===origin?.folder?origin:null);
}
function renderRows(){
  const reviewing=folder==='reviews',sharing=folder==='shared';

  for(const el of area.querySelectorAll('[data-folder]'))el.setAttribute('aria-pressed',String(folder===el.dataset.folder));
  $('.kg-create').hidden=reviewing||sharing||!desk.person.canEdit;
  $('#folder-name').textContent=reviewing?(desk.person.admin?'届いた確認依頼':'自分の提出履歴'):sharing?'共有中の散歩マップ':desk.person.name+' さんの下書き';
  $('#folder-description').textContent=reviewing?
    (desk.person.admin?'手書き文書の提出版だけが届きます。個人の下書きは表示されません。':'提出時の画像は本人と管理者が確認できます。修正時は下書きから新しい依頼を出してください。'):
    sharing?'職員向けに共有された地図だけが表示されます。':'下書きを開けるのは本人だけです。管理者への提出と職員への共有は別々に行います。';
  const filters=sharing?[]:reviewing?[['all','すべて'],...Object.entries(reviewLabels)]:[['all','すべて'],['map','散歩マップ'],['letter','お便り'],['shared','共有中']];
  $('#filters').innerHTML=filters.map(([k,label])=>btn('filter',label,'',`data-tab="${k}" aria-pressed="${k===tab}"`)).join('');
  if(reviewing){
    $('#rows').innerHTML=desk.requests().filter(r=>tab==='all'||tab===r.status).map(r=>`
      <article data-id="${r.id}" class="kg-row">
        <button type="button" class="kg-thumb" data-act="review-detail" aria-label="${escapeHtml(r.title)}の提出版を見る"><img loading="lazy" src="${r.src}" alt=""></button>
        <div class="kg-info"><div class="kg-meta"><span>${kindName(r.kind)}</span>${reviewBadge(r)}</div>
        <h3>${escapeHtml(r.title)}</h3><div class="kg-caption">${escapeHtml(r.ownerName)}　${timeText(r.created)} 提出</div></div>
        <div class="kg-actions">${btn('review-detail',desk.person.admin&&r.status==='pending'?'確認する':'提出版を見る')}</div>
      </article>`).join('')||'<p class="kg-empty">該当する確認依頼はありません。</p>';
    return;
  }
  if(sharing){
    $('#rows').innerHTML=desk.shared().sort((a,b)=>(b.shared.at||0)-(a.shared.at||0)).map(r=>`
      <article data-id="${r.id}" class="kg-row">
        <button type="button" class="kg-thumb" data-act="shared" aria-label="${escapeHtml(r.shared.title)}の共有版を見る"><img loading="lazy" src="${r.shared.src}" alt=""></button>
        <div class="kg-info"><div class="kg-meta"><span>散歩マップ</span><span class="kg-shared">職員に共有中</span></div>
        <h3>${escapeHtml(r.shared.title)}</h3><div class="kg-caption">${escapeHtml(r.ownerName)}　${escapeHtml(r.shared.date)}</div></div>
        <div class="kg-actions">${btn('shared','共有版を見る')}</div>
      </article>`).join('')||'<p class="kg-empty">共有中の散歩マップはありません。</p>';
    return;
  }
  const filtered=desk.mine().filter(r=>tab==='all'||tab===r.kind||tab==='shared'&&r.shared).sort((a,b)=>b.updated-a.updated);
  const mine=desk.requests().filter(r=>r.mine);
  $('#rows').innerHTML=filtered.map(r=>{
    const updated=timeText(r.updated),last=mine.find(req=>req.draftId===r.id);
    const shared=r.shared?`<span class="kg-shared">${icon('users')}職員に共有中</span>${r.version!==r.shared.version?'<span>共有後に保存</span>':''}`:'';
    const status=last?reviewBadge(last)+(last.version!==r.version?'<span>提出後に保存</span>':''):'<span>未提出</span>';
    return `<article data-id="${r.id}" class="kg-row">
      <button type="button" class="kg-thumb" data-act="edit" aria-label="${escapeHtml(r.title)}を開く"><img loading="lazy" src="${r.thumb}" alt=""></button>
      <div class="kg-info"><div class="kg-meta"><span>${kindName(r.kind)}</span>${status}${shared}</div>
      <h3>${escapeHtml(r.title)}</h3><div class="kg-caption">${updated}　${r.label}${r.mm?' ・ 方眼 '+r.mm+' mm':''}</div></div>
      <div class="kg-actions">${r.shared?btn('shared','共有版を見る','plain'):''}${btn('edit',icon('pen')+'編集') }${btn('copy',icon('copy')+'複製')}</div>
    </article>`;
  }).join('')||'<p class="kg-empty">該当する原稿はありません。</p>';
}
function paperDialog(){
  modal('お便りの用紙を選ぶ',`<div class="paper-choice"><div class="sheet-sample"><div></div></div>
    <div><fieldset><legend>A4用紙の向き</legend><div class="kg-options">${['縦','横'].map((s,i)=>`<label><input type="radio" name="dir" value="${i}" ${i?'':'checked'}><span>${s}</span></label>`).join('')}</div></fieldset>
    <fieldset><legend>方眼の大きさ</legend><div class="kg-options">${[5,10,15].map(n=>`<label><input type="radio" name="mm" value="${n}" ${n===10?'checked':''}><span>${n} mm</span></label>`).join('')}</div></fieldset>
    <p>方眼は書きながら表示・非表示を切り替えられます。仕上がりは初めに方眼なしで表示します。</p></div></div>
    <div class="kg-layer-hint">${icon('layers')}「本文」「見出し」「イラスト」の3層から始めます。あとから追加できます。</div>`,
    btn('close','キャンセル')+btn('start-letter','書き始める'+icon('arrow'),'primary'),'paper-dialog');
  updatePaper();
}
function paperOptions(){
  return {landscape:$('[name=dir]:checked').value==='1',mm:Number($('[name=mm]:checked').value)};
}
function updatePaper(){
  const {mm,landscape}=paperOptions(),s=$('.sheet-sample div');
  s.style.width=(landscape?194:137)+'px';s.style.height=(landscape?137:194)+'px';s.style.backgroundSize=`${mm*137/210}px ${mm*137/210}px`;
}
function guide(){
  modal('手書き文書の使い方',`<div class="kg-help">
    <h3>1　下絵を選ぶ</h3><p>散歩マップは地図を動かして範囲を選びます。お便りはA4の向きと方眼の大きさを選びます。</p>
    <p class="kg-layer-hint">画面下の「左」「右」でパレットを移動できます。「隠す」で描画面が広がります。画面端の「表示」（小さい画面では矢印）で元の側に戻せます。「レイヤー」を押しても開きます。左右の位置は地図とお便りで共通です。初回は右側で、次に原稿を開くときは前回選んだ側に表示します。スマートフォンなど狭い画面では折りたたんで始めます。</p>
    <h3>2　レイヤーを選んで書く</h3><p>初めは一番上の層が選択されています。ペンか指で書き、2本指で拡大・移動できます。「全体表示」で用紙全体に戻ります。ツール欄の紙が重なったマークからレイヤーを開き、名前を押して書く層を選びます。チェックで表示を切り替え、＋で層を追加できます。ツール欄が隠れているときは端のタブから開きます。</p>
    <h3>3　写真やイラストを入れる</h3><p>「画像を追加」で端末のファイルを選びます。ドラッグで位置を動かし、大きさや向きを調整して「画像を配置」を押します。1枚ずつ独立したレイヤーになるので、上から書く場合は「レイヤー」の＋で手書き用の層を追加してください。</p>
    <h3>4　自分の下書きに保存する</h3><p>原稿名を付け「下書き保存」を押します。本人だけが方眼と各レイヤーを再編集できます。</p>
    <h3>5　管理者に提出する</h3><p>「提出」で完成画像と件名を確認して「管理者に確認を依頼する」を押すと、自分の下書きも保存されます。お便りの方眼は提出画像に入りません。「文書の確認依頼」から提出した画像と結果を確認できます。修正時は自分の下書きを開き、新しい依頼として提出します。</p>
    <h3>6　散歩マップを職員に共有する</h3><p>提出しても職員には共有されません。「共有の確認」から完成図を確認して共有します。自分の下書きを更新しても、共有版は変わりません。共有を取り消しても提出履歴は残ります。</p>
    <p class="kg-layer-hint">画像や文字を提出・共有する前に、写っている人と内容をご確認ください。</p></div>`,btn('close','閉じる','primary'),'help-dialog');
}

// A fresh iframe gives each document a separate Klecks undo history.
function edited(){
  return current&&(!current.id||current.savedRevision!==current.tool?.getRevision()||current.title!==$('#doc-title').value.trim());
}
function describe(){
  if(!current?.ready)return;
  const map=current.kind==='map', layers=current.tool.getProject().layers;
  $('#edit-status').textContent=busy?'処理中…':edited()?'未保存':'保存済み';
  $('#edit-status').classList.toggle('pending',!!edited());
  $('#count').textContent=layers.length+'層';
  if(!map)$('#show-grid').checked=layers[1].isVisible;
}
function edit(doc,origin=libraryPosition()) {
  if(!desk.person.canEdit)return;
  clearTimeout(toastTimer);$('#toast').hidden=true;
  const map=doc.kind==='map';
  const e=current={...doc,ready:false,origin};
  document.body.classList.add('immersive');
  document.title=kindName(doc.kind)+'の編集｜open-hoikuict';
  window.scrollTo(0,0);
  area.innerHTML=`<div class="kg-editor">
    <header class="kg-tools">
      ${btn('back',icon('back')+'<span>一覧</span>','plain','aria-label="原稿一覧に戻る"')}
      <div class="kg-title"><div class="kg-caption">${kindName(doc.kind)}　<span id="edit-status">準備中</span> <span class="kg-author">${escapeHtml(desk.person.name)} の下書き</span></div>
      <input id="doc-title" value="${escapeHtml(doc.title)}" aria-label="原稿名" placeholder="原稿名を入力" maxlength="60"></div>
      <div class="kg-edit-actions">
        ${map?'':`<label class="kg-checkbox"><input type="checkbox" id="show-grid" checked disabled>${icon('grid')} 方眼<span> ${doc.mm} mm</span></label>`}
        ${btn('image',icon('image')+'<span>画像<span class="kg-add-label">を追加</span></span>','','disabled aria-label="画像を追加" title="写真やイラストを追加"')}
        ${btn('preview',icon('eye')+(map?'共有の確認':'仕上がり'),'','disabled')}
        ${btn('save',icon('save')+'下書き保存','','disabled title="自分の下書きに保存"')}
        ${btn('submit',icon('submit')+'提出','primary','disabled title="文書の確認依頼へ進む"')}
      </div>
    </header>
    <div class="kg-error" id="edit-error" role="alert" hidden><span></span>${btn('dismiss',icon('close'),'plain','aria-label="エラーを閉じる"')}</div>
    <div class="kg-stage"><iframe id="klecks" title="Klecks 手書き編集"></iframe>
      ${btn('restore-palette',icon('palette')+'<span>表示</span>','primary kg-restore','hidden disabled aria-label="パレットを再表示" title="パレットを再表示"')}
      <div id="boot" role="status">Klecksを準備しています…</div></div>
    <footer class="kg-bottom">
      ${btn('layers',icon('layers')+'<span>レイヤー</span><span id="count"></span>','plain kg-layer-count','disabled aria-label="レイヤーを開く"')}
      ${palettePicker()}
      <span class="kg-bottom-info">${map?credit(doc.attribution):doc.label+' ・ 最初の2層は用紙と方眼です'}</span>
      ${btn('fit',icon('fit')+'全体表示','plain','disabled')}
      ${btn('guide',icon('help')+'使い方','plain')}</footer>
    </div>`;

  const frame=$('#klecks');
  function startFailed(){
    if(current!==e||e.ready)return;
    $('#boot').textContent='描画画面を開けませんでした。一覧に戻って再度お試しください。';
    fail('Klecksの読み込みに失敗しました。');
  }
  frame.onload=()=>{
    if(current!==e||e.tool)return;
    const root=frame.contentWindow;
    try{
      const project={width:doc.project.width,height:doc.project.height,layers:doc.project.layers.map(l=>{
        const image=root.document.createElement('canvas');
        image.width=l.image.width;image.height=l.image.height;image.getContext('2d').drawImage(l.image,0,0);
        return {...l,image};
      })};
      e.tool=new root.Klecks({
        project,protectedBottomLayers:map?1:2,onHelp:guide,
        paletteSide,onPaletteSideChange:side=>{if(current===e)rememberSide(side);},
        onPaletteVisibility:(hidden,hasEdgeControl)=>{
          if(current!==e||(e.paletteHidden===hidden&&e.hasEdgeControl===hasEdgeControl))return;
          e.paletteHidden=hidden;e.hasEdgeControl=hasEdgeControl;
          syncPalette();
        },
        embedUrl:new URL('/static/handwriting/klecks/',document.baseURI).href,
        onReady:()=>{
          if(current!==e)return;
          e.ready=true;e.savedRevision=e.tool.getRevision();
          document.querySelectorAll('.kg-editor [disabled]').forEach(b=>b.disabled=false);
          $('#boot').remove();e.watch=setInterval(describe,450);describe();
        },
        onSubmit:async(ok,err)=>{if(await save())ok();else err();}
      });
      setTimeout(startFailed,15000);
    }catch(ex){console.error(ex);startFailed();}
  };
  frame.srcdoc='<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"></head><body><script src="'+area.dataset.embed+'"></script></body></html>';
}
async function reOpen(id,copy=false,origin=null){
  if(busy||!desk.person.canEdit)return;
  busy=true;
  try{
    const r=await desk.draft(id);
    const project=await unpack(r.project);
    edit(copy?{kind:r.kind,style:r.style,attribution:r.attribution,label:r.label,mm:r.mm,title:copyTitle(r.title),project}:{...r,project},origin);
  }finally{busy=false;}
}
const toUrl=blob=>new Promise((resolve,reject)=>{
  const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(blob);
});
function resetError(){
  if($('#edit-error'))$('#edit-error').hidden=true;
  $('#edit-error [data-act=save-copy]')?.remove();
  document.querySelectorAll('#inspect .kg-error,#modal .kg-error').forEach(el=>el.remove());
}
const copyTitle=title=>[...title].slice(0,55).join('')+' のコピー';
async function save(quiet=false,submission=null,action=submission?'submit':'draft'){
  if(!current?.ready||busy)return false;
  resetError();
  const e=current,copy=action==='copy',name=$('#doc-title').value.trim();
  const title=copy?copyTitle(name):name;
  if(!title){
    fail('原稿名を入力してから保存してください。');
    if(!popup.open&&!inspector.open)$('#doc-title').focus();
    return false;
  }
  if(action==='draft'&&!edited()){
    if(!quiet)feedback('自分の下書きに保存済みです');
    return true;
  }
  busy=true;$('#klecks').inert=true;
  const controls=document.querySelectorAll('.kg-editor :is(input,button),#inspect button');
  controls.forEach(b=>b.disabled=true);describe();
  try{
    const rev=e.tool.getRevision();
    // A failed copy must leave the current original and its version intact for retry.
    const result=copy?await desk.save({...e,id:null,version:0},title,'draft'):await desk.save(e,title,action,submission);
    if(copy){e.shared=null;$('#doc-title').value=title;}
    Object.assign(e,{id:result.id,title,version:result.version,savedRevision:rev});
    if(!quiet)feedback('自分の下書きに保存しました');
    return true;
  }catch(error){
    if(submission||(copy&&quiet))throw error;
    if(error.status===409||copy){
      if(inspector.open)inspector.close();
      const errorBox=$('#edit-error');
      fail(error.message);
      errorBox.insertAdjacentHTML('beforeend',btn('save-copy','別の原稿として保存'));
      return false;
    }
    fail(error.message||'原稿を保存できませんでした。もう一度お試しください。');return false;
  }finally{busy=false;$('#klecks').inert=false;controls.forEach(b=>b.disabled=false);describe();}
}
async function finalImage(e){
  if(e.kind==='letter')return e.tool.getPNG(1);
  // Keep map attribution attached even if the PNG is viewed by itself.
  const img=new Image();
  img.src=await toUrl(await e.tool.getPNG());
  await img.decode();
  const c=Paper.canvas(img.naturalWidth,img.naturalHeight+44),ctx=c.getContext('2d');
  ctx.drawImage(img,0,0);
  ctx.fillStyle='#fff';ctx.fillRect(0,img.naturalHeight,c.width,44);
  ctx.fillStyle='#283d54';ctx.font='20px sans-serif';
  ctx.fillText(e.attribution,14,img.naturalHeight+29,c.width-28);
  return desk.encode(c);
}
async function submitDialog(){
  const e=current,title=$('#doc-title').value.trim();
  if(!e?.ready||busy)return;
  resetError();
  if(!title){fail('原稿名を入力してから提出してください。');$('#doc-title').focus();return;}
  busy=true;$('.kg-editor').inert=true;describe();
  try{
    const image=await finalImage(e);
    const src=await toUrl(image);
    if(current!==e)return;
    window.DrawingReview.compose({
      title,kind:e.kind,src,attribution:e.attribution,ownerName:desk.person.name,
      onSaveCopy:async()=>{
        if(current!==e||!await save(true,null,'copy'))throw Error('原稿を確認してもう一度お試しください。');
        return e.title;
      },
      onSubmit:async fields=>{
        if(current!==e||!await save(true,{...fields,image}))throw new Error('原稿を確認してもう一度お試しください。');
        await library('reviews');feedback('管理者に確認を依頼しました');
      },
    });
  }finally{
    busy=false;
    if(current===e){$('.kg-editor').inert=false;describe();}
  }
}
async function reviewDetail(id,origin){
  const item=await desk.review(id);
  if(!item)return;
  const draft=desk.own(item.draftId);
  window.DrawingReview.detail({
    item,isAdmin:!!desk.person.admin,isOwner:item.mine,
    onEdit:draft&&desk.person.canEdit?()=>reOpen(draft.id,false,origin).catch(()=>fail('下書きを開けませんでした。')):undefined,
    onDecide:async result=>{
      await desk.decide(id,result);await library('reviews');
      feedback(result.status==='approved'?'確認済みにしました':'差し戻しました');
    }
  });
}
function back(){
  if(!current?.ready||!edited()){library();return;}
  modal('自分の下書きに保存しますか？','<p>保存せずに一覧に戻ると、最後の保存からの変更が失われます。保存しても管理者には提出されません。</p>',
    btn('discard','保存せずに戻る','plain danger')+btn('close','編集を続ける')+btn('save-exit','保存して戻る','primary'));
}
function previewFrame(info,content,buttons){
  inspector.innerHTML=`<div class="kg-dhead"><div><h2 id="inspect-title">${info}</h2></div>${closeBtn}</div>
    <div class="kg-view">${content}</div><div class="kg-dfoot">${buttons}</div>`;
  inspector.className='kg-dialog review';
  inspector.setAttribute('aria-labelledby','inspect-title');
  inspector.showModal();
}
let imageTicket=0;
async function preview(){
  const e=current,map=e.kind==='map',title=$('#doc-title').value.trim()||'名称未入力';
  const label=map?(e.shared?'共有版を更新':'職員に共有'):'印刷する';
  previewFrame(map?'職員への共有を確認':'お便りの仕上がり',
    `<div class="kg-review-title">${escapeHtml(title)}</div>
    <div class="kg-sheet"><img alt="仕上がり" id="proof"></div>
    ${map?`<div class="kg-caption">${credit(e.attribution)}</div>
    <p>自分の下書きを保存し、表示中の地図を園内の職員に共有します。管理者への提出は別の操作です。</p>`:
    `<p>印刷では下の設定を使います。編集画面の方眼はそのまま残ります。</p>`}`,
    (map?'':'<label class="kg-checkbox"><input type="checkbox" id="print-grid">方眼も印刷する</label>')+
    btn('close','編集に戻る')+(map?btn('print',icon('print')+'印刷','','disabled'):'')+
    btn(map?'share':'print',icon(map?'users':'print')+label,'primary','disabled'));
  await showImage();
}
async function showImage(){
  const e=current,tool=e.tool,ticket=++imageTicket,map=e.kind==='map';
  const withGrid=!map&&$('#print-grid').checked;
  for(const b of inspector.querySelectorAll('.kg-dfoot [data-act]:not([data-act=close])'))b.disabled=true;
  const blob=await tool.getPNG(!map&&!withGrid?1:undefined,withGrid?1:undefined);
  const url=await toUrl(blob);
  if(ticket!==imageTicket||!inspector.open||current!==e)return;
  const proof=$('#proof');
  proof.src=url;
  try{await proof.decode();}catch(ex){if(ticket===imageTicket)throw ex;return;}
  if(ticket!==imageTicket||!inspector.open)return;
  for(const b of inspector.querySelectorAll('.kg-dfoot [data-act]:not([data-act=close])'))b.disabled=false;
}
async function share(){
  if(busy)return;
  if(!$('#doc-title').value.trim()){
    inspector.close();fail('原稿名を入力してから共有してください。');$('#doc-title').focus();return;
  }
  if(!await save(true,null,'share'))return;
  inspector.close();
  await library();feedback('散歩マップを職員に共有しました');
}
function viewShared(r){
  if(!r?.shared)return;
  const own=desk.person.canEdit&&!!desk.own(r.id);
  previewFrame('職員に共有中の地図',`<div class="kg-review-title">${escapeHtml(r.shared.title)}</div>
    <div class="kg-sheet"><img id="proof" alt="職員用の共有版" src="${r.shared.src}"></div>
    <div class="kg-caption">${credit(r.attribution)} ・ ${r.shared.date}</div>
    <p>${own&&r.shared.version!==r.version?'この地図には保存後の変更がまだ反映されていません。':'職員に共有している地図です。'}</p>`,
    (own?btn('withdraw','共有を取り消す','plain danger',`data-id="${r.id}"`):'')+btn('close','閉じる')+btn('print',icon('print')+'印刷','primary'));
}
function printSheet(){
  const img=$('#proof');
  const landscape=img.naturalWidth>img.naturalHeight,src=inspector.querySelector('.kg-caption a');
  $('#paper-output').innerHTML=`<style>@page{size:A4 ${landscape?'landscape':'portrait'};margin:8mm}</style>
    <img src="${img.src}" alt="印刷用原稿" style="max-height:${landscape?182:280}mm;max-width:${landscape?280:193}mm">
    ${src?`<div>${src.textContent}　${gsiUrl}</div>`:''}`;
  $('#paper-output img').decode().then(()=>window.print());
}
document.addEventListener('change',async event=>{
  const el=event.target;
  if(el.name==='dir'||el.name==='mm')updatePaper();
  else if(el.id==='show-grid'&&current.ready){current.tool.setLayerVisibility(1,el.checked);describe();}
  else if(el.id==='print-grid')await showImage();
});
document.addEventListener('input',event=>{if(event.target.id==='doc-title'){describe();resetError();}});
document.addEventListener('click',async event=>{
  const b=event.target.closest('[data-act]');
  if(!b||busy||b.disabled)return;
  const id=b.closest('[data-id]')?.dataset.id,r=desk.own(id);
  try{
    switch(b.dataset.act) {
      case 'guide':guide();break;
      case 'save-copy':await save(false,null,'copy');break;
      case 'image':
        resetError();
        if(current.tool.getProject().layers.length>=16){fail('レイヤーは16層までです。不要な層を整理してから画像を追加してください。');break;}
        $('#photo-file').click();break;
      case 'palette':
        if(b.dataset.side!=='hidden')current.tool.setPaletteSide(b.dataset.side);
        current.tool.setPaletteHidden(b.dataset.side==='hidden');
        break;
      case 'restore-palette':
        current.tool.setPaletteHidden(false);
        if(event.detail===0)area.querySelector('.kg-palette [aria-pressed="true"]').focus();
        break;
      case 'fit':current.tool.fitView();break;
      case 'layers':{
        current.tool.setPaletteHidden(false);
        $('#klecks').contentDocument.querySelector('[title="レイヤー"]')?.click();break;
      }
      case 'close':b.closest('dialog').close();break;
      case 'dismiss':resetError();break;
      case 'new-map':MapPicker.open({onPick:source=>edit({title:'',kind:'map',style:source.style,attribution:source.attribution,label:source.label,project:Paper.map(source)})});break;
      case 'new-letter':paperDialog();break;
      case 'start-letter':{
        const opts=paperOptions();popup.close();
        edit({title:'',kind:'letter',label:opts.landscape?'A4 横':'A4 縦',mm:opts.mm,project:Paper.letter(opts)});break;
      }
      case 'folder':folder=b.dataset.folder;tab='all';renderRows();break;
      case 'filter':tab=b.dataset.tab;renderRows();break;
      case 'edit':case 'copy':if(r)await reOpen(r.id,b.dataset.act==='copy',libraryPosition(b));break;
      case 'submit':await submitDialog();break;
      case 'review-detail':await reviewDetail(id,libraryPosition(b));break;
      case 'back':back();break;
      case 'discard':popup.close();library();break;
      case 'save':await save();break;
      case 'save-exit':
        popup.close();if(await save())library();break;
      case 'preview':await preview();break;
      case 'share':await share();break;
      case 'shared':viewShared(r||desk.shared().find(s=>s.id===id));break;
      case 'withdraw':if(r?.shared)modal('職員への共有を取り消しますか？','<p>職員共有の一覧から外します。自分の下書きと提出履歴は残ります。</p>',btn('close','戻る')+btn('confirm-withdraw','共有を取り消す','primary',`data-id="${id}"`));break;
      case 'confirm-withdraw':if(r?.shared){await desk.withdraw(r);popup.close();inspector.close();await library(folder);feedback('共有を取り消しました');}break;
      case 'print':printSheet();break;
    }
  }catch(ex){fail(ex.message||'操作を完了できませんでした。原稿を確認してもう一度お試しください。');}
});
$('#photo-file').addEventListener('change',event=>{
  const file=event.target.files?.[0];
  event.target.value='';
  if(!current?.ready||!file)return;
  PhotoPlacement.open(file,current.tool,()=>{
    describe();
    feedback('画像を新しいレイヤーに配置しました。');
  });
});
inspector.addEventListener('close',()=>{imageTicket++;inspector.replaceChildren();$('#paper-output').replaceChildren();});
window.addEventListener('beforeunload',event=>{if(current?.ready&&edited()){event.preventDefault();event.returnValue='';}});
(async()=>{
  await library();
  const id=new URLSearchParams(location.search).get('draft');
  if(id&&desk.person?.canEdit){
    try{await reOpen(id);}catch(error){fail(error.message);}
  }
})();
})();
