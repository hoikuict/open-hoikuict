// All originals are fetched from the signed-in staff member's workspace.
const DrawingDesk=(()=>{
  'use strict';
  const base='/handwriting';
  const staff=document.getElementById('pages').dataset.user;
  const csrf=document.querySelector('meta[name=csrf-token]').content;
  let person,drafts=[],maps=[],requests=[];
  const asUrl=blob=>new Promise((resolve,reject)=>{
    const file=new FileReader();
    file.onload=()=>resolve(file.result);file.onerror=reject;file.readAsDataURL(blob);
  });
  function attribution(style){
    return style?'国土地理院の地理院タイル（'+(style==='pale'?'淡色地図':'標準地図')+'）を加工して作成':'';
  }
  async function request(url,body){
    const headers={'X-Handwriting-User':staff,Accept:'application/json'};
    if(body){headers['X-CSRF-Token']=csrf;headers.Prefer='return=minimal';}
    let response;
    try{
      response=await fetch(url,{method:body?'POST':'GET',body,headers,cache:'no-store',redirect:'error'});
    }catch{
      throw Error('通信できませんでした。ネットワークとログイン状態を確認してください。');
    }
    if(!response.ok){
      const err=await response.json().catch(()=>({}));
      const message=typeof err.detail==='string'?err.detail:
        response.status===413?'原稿または添付の容量が大きすぎます。':'処理できませんでした。ログイン状態と入力内容をご確認ください。';
      const error=Error(message);
      error.status=response.status;
      throw error;
    }
    if(response.status===204)return;
    if(response.headers.get('Content-Type')?.startsWith('image/png'))return asUrl(await response.blob());
    return response.json();
  }
  function decorate(d){
    return {...d,attribution:attribution(d.style),
      label:d.kind==='map'?'地理院地図・'+(d.style==='pale'?'淡色地図':'標準地図'):d.landscape?'A4 横':'A4 縦',
      thumb:base+'/drafts/'+d.id+'/thumbnail?v='+d.version,
      shared:maps.find(m=>m.id===d.id)?.shared};
  }
  async function refresh(){
    const data=await request(base+'/library');
    if((data.user.id||'')!==staff)throw Error('ログイン職員が変わりました。画面を開き直してください。');
    person=data.user;
    maps=data.shared.map(m=>({id:m.id,kind:'map',ownerName:m.ownerName,
      attribution:attribution(m.style),shared:{...m,src:base+'/shared/'+m.id+'/image?v='+m.version,
        date:new Date(m.at).toLocaleString('ja-JP')}}));
    drafts=data.drafts.map(decorate);
    requests=data.reviews.map(r=>({...r,src:base+'/reviews/'+r.id+'/image',attribution:attribution(r.style)}));
  }
  async function draft(id){
    return decorate(await request(base+'/drafts/'+encodeURIComponent(id)));
  }
  async function review(id){
    const item=requests.find(r=>String(r.id)===String(id));
    if(!item)return;
    return {...item,src:await request(item.src),draftTitle:item.attachments[0].name.replace(/\.png$/i,''),
      attachments:item.attachments.slice(1).map((f,i)=>({...f,url:'/document-reviews/'+item.id+'/attachments/'+(i+1)}))};
  }
  function encode(canvas){
    return new Promise((resolve,reject)=>canvas.toBlob(blob=>{
      if(blob)resolve(blob);else reject(Error('画像を保存できません。使用中のアプリを減らして再度お試しください。'));
    },'image/png'));
  }
  async function save(e,title,action,submission){
    const project=e.tool.getProject();
    const payload=new FormData();
    const meta={
      id:e.id||null,version:e.version||0,action,title,kind:e.kind,mm:e.mm||null,style:e.style||null,
      width:project.width,height:project.height,
      layers:project.layers.map(({name,opacity,isVisible,mixModeStr,hasClipping})=>
        ({name,opacity,isVisible,mixModeStr,hasClipping})),
    };
    payload.append('metadata',JSON.stringify(meta));
    for(const layer of project.layers)payload.append('layers',await encode(layer.image),'layer.png');
    if(submission){
      payload.append('title',submission.title);
      payload.append('body',submission.body);
      for(const file of submission.attachments)payload.append('attachments',file);
    }
    const flat=submission?submission.image:await e.tool.getPNG();
    payload.append('preview',flat,'preview.png');
    return request(base+'/save',payload);
  }
  async function decide(id,{status,note}){
    await request('/document-reviews/'+id+'/decision',new URLSearchParams({decision:status,note}));
  }
  function withdraw(r){
    return request(base+'/shared/'+r.id+'/withdraw',new URLSearchParams({version:r.shared.version}));
  }
  return {
    refresh,draft,review,save,withdraw,decide,encode,
    get person(){return person;},
    own:id=>drafts.find(d=>d.id===id),mine:()=>drafts,shared:()=>maps,requests:()=>requests,
  };
})();
