// Compose on a temporary canvas. Only the accepted pixels go into Klecks.
const PhotoPlacement=(()=>{
  const dialog=document.getElementById('photo-dialog');
  const pick=document.getElementById('photo-file');
  const clamp=(value,min,max)=>Math.max(min,Math.min(value,max));
  let active;
  function close(){
    active?.disconnect();active=null;
    if(dialog.open)dialog.close();
    dialog.replaceChildren();
  }
  dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
  async function decode(blob){
    const url=URL.createObjectURL(blob);
    try{
      const image=new Image();image.src=url;
      await image.decode();
      if(!image.naturalWidth||!image.naturalHeight)throw Error('Empty image');
      return image;
    }finally{URL.revokeObjectURL(url);}
  }
  async function open(file,tool,onDone){
    active?.disconnect();
    const project=tool.getProject(),w=project.width,h=project.height;
    dialog.innerHTML=`
      <div class="kg-dhead"><h2 id="photo-heading">画像の位置と大きさ</h2>
        <button type="button" class="kg-btn plain" data-photo="close" aria-label="閉じる">✕</button></div>
      <p id="photo-error" role="alert" class="kg-error" hidden></p>
      <div class="photo-main">
        <div id="photo-stage">
          <div id="photo-loading" role="status">画像を読み込んでいます…</div>
          <canvas id="photo-placement" width="${w}" height="${h}" tabindex="0" hidden
            aria-label="画像の配置を確認。ドラッグまたは矢印キーで移動。2本指で拡大・縮小"></canvas>
        </div>
        <div class="photo-controls">
          <div id="photo-name"></div>
          <button type="button" class="kg-btn plain photo-repick" data-photo="choose">別の画像を選ぶ</button>
          <div id="photo-tools" hidden>
            <label for="photo-size">大きさ<output for="photo-size">50%</output></label>
            <input id="photo-size" data-photo="zoom" type="range" min="5" max="100" value="50">
            <div class="photo-buttons">
              <button type="button" class="kg-btn" data-photo="rotate">↻ 90°回転</button>
              <button type="button" class="kg-btn" data-photo="reset">初期位置</button>
            </div>
            <p>画像をドラッグして移動します。2本指でも大きさを変えられます。</p>
          </div>
          <p class="photo-note">画像は配置後に原稿の一部として保存されます。提出・共有の前に写っている内容をご確認ください。</p>
        </div>
      </div>
      <div class="kg-dfoot">
        <span>一番上に画像レイヤーを追加</span>
        <button type="button" data-photo="cancel" class="kg-btn">キャンセル</button>
        <button type="button" data-photo="insert" disabled class="kg-btn primary">画像を配置</button>
      </div>`;
    const find=s=>dialog.querySelector(s);
    const button=k=>find(`[data-photo="${k}"]`);
    const stage=find('#photo-stage'),canvas=find('canvas'),size=button('zoom'),output=find('output');
    const pen=canvas.getContext('2d'),fingers=new Map();
    const observer=active=new ResizeObserver(()=>{
      const factor=Math.min((stage.clientWidth-22)/w,(stage.clientHeight-22)/h);
      if(factor>0)canvas.style.width=Math.floor(w*factor)+'px';
      if(!canvas.hidden)render();
    });
    function message(s){
      const note=find('#photo-error');note.hidden=false;note.textContent=s;
    }
    function isActive(){return active===observer&&dialog.open;}
    find('#photo-name').textContent=file.name;
    button('close').onclick=button('cancel').onclick=close;
    button('choose').onclick=()=>pick.click();
    if(!dialog.open)dialog.showModal();
    observer.observe(stage);

    let photo,background;
    let x=w/2,y=h/2,turn=0,z=50;
    try{
      if(!/\.(?:jpe?g|png|webp|avif|heic|heif|gif)$/i.test(file.name)&&
          !/^image\/(?:jpeg|png|webp|avif|heic|heif|gif)$/i.test(file.type))throw Error('Unsupported type');
      const head=new Uint8Array(await file.slice(0,12).arrayBuffer());
      // Allow raster photo formats only, regardless of the file name.
      const tag=String.fromCharCode(...head);
      if(!(tag.startsWith('\xff\xd8\xff')||tag.startsWith('\x89PNG')||tag.startsWith('GIF8')||
           tag.startsWith('RIFF')&&tag.endsWith('WEBP')||tag.slice(4,8)==='ftyp'))throw Error('Not raster data');
      const image=await decode(file);
      if(!isActive())return;
      // Bound working memory while resizing phone photographs. Never retain the original file or its metadata.
      const scale=Math.min(1,Math.max(w,h)/Math.max(image.naturalWidth,image.naturalHeight));
      photo=document.createElement('canvas');
      photo.width=Math.max(1,Math.round(image.naturalWidth*scale));
      photo.height=Math.max(1,Math.round(image.naturalHeight*scale));
      const p=photo.getContext('2d');p.imageSmoothingQuality='high';p.drawImage(image,0,0,photo.width,photo.height);
      background=await decode(await tool.getPNG());
    }catch{
      if(!isActive())return;
      find('#photo-loading').textContent='画像を表示できません';
      message('この画像を読み込めませんでした。JPEG・PNG・WebPなど、ブラウザーで開ける画像を選んでください。');
      return;
    }
    if(!isActive())return;
    function bounds(){
      const bw=turn%2?photo.height:photo.width,bh=turn%2?photo.width:photo.height;
      const ratio=Math.min(w/bw,h/bh)*z/100;
      return {width:bw*ratio,height:bh*ratio,ratio};
    }
    function paint(ctx){
      const {ratio}=bounds();
      ctx.save();ctx.translate(x,y);ctx.rotate(turn*Math.PI/2);
      ctx.imageSmoothingQuality='high';
      ctx.drawImage(photo,-photo.width*ratio/2,-photo.height*ratio/2,photo.width*ratio,photo.height*ratio);
      ctx.restore();
    }
    function render(){
      const {width,height}=bounds();
      x=clamp(x,width/2,w-width/2);y=clamp(y,height/2,h-height/2);
      pen.clearRect(0,0,w,h);pen.drawImage(background,0,0);paint(pen);
      const px=w/Math.max(canvas.clientWidth,1);
      pen.save();pen.lineWidth=px*2;pen.strokeStyle='#fff';
      pen.strokeRect(x-width/2,y-height/2,width,height);
      pen.setLineDash([6*px,4*px]);pen.strokeStyle='#00796e';
      pen.strokeRect(x-width/2,y-height/2,width,height);pen.restore();
      size.value=Math.round(z);output.textContent=size.value+'%';
    }
    function point(e){
      const rect=canvas.getBoundingClientRect();
      return {x:(e.clientX-rect.left)*w/rect.width,y:(e.clientY-rect.top)*h/rect.height};
    }
    function center(){
      const [a,b]=fingers.values();
      if(!b)return {...a,d:1};
      return {x:(a.x+b.x)/2,y:(a.y+b.y)/2,d:Math.max(1,Math.hypot(a.x-b.x,a.y-b.y))};
    }
    canvas.onpointerdown=e=>{
      if(e.button!==0||fingers.size>=2)return;
      canvas.setPointerCapture(e.pointerId);fingers.set(e.pointerId,point(e));
    };
    canvas.onpointermove=e=>{
      if(!fingers.has(e.pointerId))return;
      const a=center();fingers.set(e.pointerId,point(e));const b=center();
      const next=clamp(z*b.d/a.d,5,100);
      x=b.x+(x-a.x)*next/z;y=b.y+(y-a.y)*next/z;z=next;render();
    };
    canvas.onpointerup=canvas.onpointercancel=canvas.onlostpointercapture=e=>fingers.delete(e.pointerId);
    canvas.onkeydown=e=>{
      const delta={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];
      if(!delta)return;
      e.preventDefault();const step=e.shiftKey?30:5;x+=delta[0]*step;y+=delta[1]*step;render();
    };
    size.oninput=()=>{z=Number(size.value);render();};
    button('reset').onclick=()=>{x=w/2;y=h/2;z=50;turn=0;render();};
    button('rotate').onclick=()=>{turn=(turn+1)%4;render();};
    button('insert').onclick=()=>{
      const result=document.createElement('canvas');result.width=w;result.height=h;
      paint(result.getContext('2d'));
      let n=1;
      while(project.layers.some(l=>l.name===`画像 ${n}`))n++;
      if(!tool.addImageLayer(result,`画像 ${n}`)){
        message('画像を追加できませんでした。編集中の操作を確定し、レイヤーが16層未満か確認してください。');return;
      }
      close();onDone();
    };
    find('#photo-loading').hidden=true;canvas.hidden=false;find('#photo-tools').hidden=false;
    button('insert').disabled=false;
    render();
  }
  return {open};
})();
