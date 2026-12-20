const Paper = (() => {
  function canvas(w,h) {
    const c=document.createElement('canvas');
    c.width=w; c.height=h; return c;
  }
  function layer(name,image) {
    return {name,image,isVisible:true,opacity:1,mixModeStr:'source-over',hasClipping:false};
  }
  function grid(w,h,mm) {
    const sheet=canvas(w,h),p=sheet.getContext('2d'),unit=Math.min(w,h)/210;
    p.lineWidth=1.4;
    for (const axis of ['x','y']) {
      const len=axis==='x'?w:h;
      for(let i=0;i<=Math.ceil(len/unit/mm);i++){
        const step=unit*mm;
        const v=i*step+(len-Math.floor(len/step+1e-6)*step)/2;
        p.strokeStyle=i%5?'#b7d5e8':'#99bfd8';
        p.beginPath();
        if(axis==='x'){p.moveTo(v,0);p.lineTo(v,h);}
        else {p.moveTo(0,v);p.lineTo(w,v);}
        p.stroke();
      }
    }
    return sheet;
  }
  function letter({mm=10,landscape=false}={}) {
    const width=landscape?1600:1132,height=landscape?1132:1600;
    const sheet=()=>canvas(width,height),paper=sheet(),art=sheet(),caption=sheet(),writing=sheet();
    const base=paper.getContext('2d');base.fillStyle='white';base.fillRect(0,0,width,height);
    return {width,height,layers:[layer('用紙',paper),layer('方眼',grid(width,height,mm)),
      layer('イラスト',art),layer('見出し',caption),layer('本文',writing)]};
  }
  function map(src) {
    const {width,height}=src.canvas;
    const lines=canvas(width,height),notes=canvas(width,height);
    return {width,height,layers:[layer('地理院地図',src.canvas),layer('注意点・目印',notes),layer('経路',lines)]};
  }
  return {letter,map,canvas};
})();
