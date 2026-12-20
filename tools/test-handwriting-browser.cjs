// Run from the repository root: node tools/test-handwriting-browser.cjs (Playwright, Chromium and pdfjs-dist)
// NODE_PATH may point at an external node_modules. Override the binaries with
// HANDWRITING_PYTHON and MOCK_CHROMIUM_BIN if they are not installed locally.
// The fixture owns its random loopback socket, database and uploads. Closing stdin stops it.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {once} = require('node:events');
const root = path.resolve(__dirname,'..');
const {chromium} = require('playwright');
const pdfjs=pathToFileURL(require.resolve('pdfjs-dist/legacy/build/pdf.mjs'));
const executablePath = process.env.MOCK_CHROMIUM_BIN || undefined;
const tailwind = process.env.HANDWRITING_TAILWIND_JS || path.join(__dirname,'billing-reopen-preview/tailwind.js');
const htmx = process.env.HANDWRITING_HTMX_JS;
assert.ok(fs.existsSync(tailwind),'Set HANDWRITING_TAILWIND_JS to a local Tailwind browser script');
if(htmx)assert.ok(fs.existsSync(htmx),'HANDWRITING_HTMX_JS must be a local file');
const tmp = path.join(root,'tmp');
fs.mkdirSync(tmp,{recursive:true});
const output = fs.mkdtempSync(path.join(tmp,'handwriting-browser-'));
const errors = [],checks = [],tiles = new Set(),pages = [];
const check=(name,ok)=>{assert.ok(ok,name);checks.push(name);console.log('PASS',name);};
let base,browser,server,exited;

async function start() {
  const local = path.join(root,'venv',process.platform==='win32'?'Scripts/python.exe':'bin/python');
  const python = process.env.HANDWRITING_PYTHON || (fs.existsSync(local)?local:'python');
  server = spawn(python,['-B','tests/handwriting_browser_fixture.py'],{
    cwd:root,stdio:['pipe','pipe','inherit'],windowsHide:true,
  });
  exited=once(server,'exit');
  const [raw]=await Promise.race([
    once(server.stdout,'data'),exited.then(()=>{throw Error('Fixture stopped during startup');}),
    new Promise((_,fail)=>setTimeout(()=>fail(Error('Fixture timeout')),30000).unref()),
  ]);
  base=raw.toString().trim();
  assert.match(base,/^http:\/\/127\.0\.0\.1:\d+$/);
  browser=await chromium.launch({executablePath,headless:true,args:['--no-proxy-server']});
}
async function stop() {
  try { await browser?.close(); }
  finally {
    if(server && server.exitCode===null){
      server.stdin.end();
      const timer=setTimeout(()=>server.kill(),10000);
      try { const [code]=await exited; assert.equal(code,0,'Fixture did not shut down cleanly'); }
      finally { clearTimeout(timer); }
    }
  }
}
// Generate both test images in an empty browser document. No photos or real map data are used.
async function imageBytes(page,photo=false) {
  const b64 = await page.evaluate(photo=>{
    const canvas=document.createElement('canvas');
    canvas.width=256;canvas.height=photo?132:256;
    const ctx=canvas.getContext('2d');
    ctx.fillStyle=photo?'#dd2164':'#e3f1e8';ctx.fillRect(0,0,256,256);
    ctx.fillStyle=photo?'#fbd216':'#c9dcec';ctx.fillRect(16,16,110,90);
    ctx.fillStyle='#fff';ctx.fillRect(0,114,256,14);ctx.fillRect(138,0,10,256);
    return canvas.toDataURL().split(',')[1];
  },photo);
  return Buffer.from(b64,'base64');
}
async function staff(key) {
  const context=await browser.newContext({hasTouch:true,locale:'ja-JP',viewport:{width:1024,height:768},serviceWorkers:'block'});
  const page=await context.newPage();
  pages.push(page);
  page.setDefaultTimeout(9000);
  page.on('pageerror',e=>errors.push(key+' '+e.message));
  page.on('response',res=>{if(res.status()>=500)errors.push(res.url()+' '+res.status());});
  const tile=await imageBytes(page);
  await context.route('**/*',route=>{
    const req=route.request(),url=new URL(req.url());
    if(url.origin===base)return route.continue({headers:{...req.headers(),'x-fixture-actor':key}});
    if(url.href.startsWith('https://cyberjapandata.gsi.go.jp/xyz/')){
      tiles.add(url.pathname);
      return route.fulfill({contentType:'image/png',headers:{'Access-Control-Allow-Origin':'*'},body:tile});
    }
    if(url.href==='https://cdn.tailwindcss.com/')return route.fulfill({contentType:'text/javascript',path:tailwind});
    // This feature does not need HTMX. Use the cache when present, never contact the CDN.
    if(url.href==='https://unpkg.com/htmx.org@1.9.10')return route.fulfill({
      contentType:'text/javascript',...(htmx?{path:htmx}:{body:''}),
    });
    errors.push('Unexpected URL: '+url.href.slice(0,100));
    return route.abort();
  });
  return page;
}
const action=(page,id)=>page.locator('[data-act="'+id+'"]:visible').first().tap();
const row=(page,title)=>page.locator('#rows .kg-row').filter({hasText:title});
const reviews=page=>page.locator('#drawing-review');
const shot=(page,name)=>page.screenshot({path:path.join(output,name+'.png')});
const ready=page=>page.waitForSelector('[data-act=save]:enabled');
const rows=page=>page.waitForSelector('#rows');
const folder=(page,name)=>page.locator('[data-folder="'+name+'"]').tap();
const closeProof=page=>page.locator('#inspect .kg-dhead [data-act=close]').tap();
const closeReview=page=>reviews(page).locator('[data-review=cancel]').tap();
const request=(page,url)=>page.evaluate(async url=>(await fetch(url)).status,url);
const state=page=>page.evaluate(async()=> (await fetch('/handwriting/library')).json());
async function library(page) {
  await page.goto(base+'/handwriting/');
  await rows(page);
}
async function view(page,width,height,label) {
  await page.setViewportSize({width,height});
  await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done()))));
  if(width<1024)await page.waitForFunction(()=>document.getElementById('staff-sidebar').getBoundingClientRect().right<=1);
  const fits=await page.evaluate(()=>[document.documentElement,...document.querySelectorAll('dialog[open],.kg-tools,.kg-bottom')]
    .every(el=>el.scrollWidth<=el.clientWidth+1));
  check(label+' fits '+width,fits);
}
async function ink(page,dy=0) {
  const f=await page.locator('#klecks').boundingBox();
  const x=f.x+(f.width-271)/2,y=f.y+f.height/2+dy;
  await page.mouse.move(x-50,y+10);await page.mouse.down();
  await page.mouse.move(x,y-21,{steps:7});
  await page.mouse.move(x+50,y+20,{steps:7});await page.mouse.up();
}
async function pixels(locator) {
  await locator.waitFor({state:'visible'});
  return locator.evaluate(async img=>{
    await img.decode();
    const c=document.createElement('canvas'),ctx=c.getContext('2d');
    c.width=img.naturalWidth;c.height=img.naturalHeight;ctx.drawImage(img,0,0);
    const data=ctx.getImageData(0,0,c.width,c.height).data;
    let pink=0,dark=0,red=0,grid=0,tile=0;
    for(let i=0;i<data.length;i+=4){
      if(data[i]>190&&data[i+1]<65&&data[i+2]>70&&data[i+2]<130)pink++;
      if(data[i]<80&&data[i+1]<80&&data[i+2]<80)dark++;
      if(data[i]>180&&data[i+1]<90&&data[i+2]<80)red++;
      if(data[i+2]>data[i]+8&&data[i+2]>220)grid++;
      if(data[i]===227&&data[i+1]===241&&data[i+2]===232)tile++;
    }
    const digest=await crypto.subtle.digest('SHA-256',data);
    return {width:c.width,height:c.height,pink,dark,red,grid,tile,hash:Array.from(new Uint8Array(digest)).join('.')};
  });
}
async function printPdf(page,name,proofImage) {
  // Let the real print button finish preparing the image. Replace just the native dialog.
  await page.evaluate(()=>{window.printRequested=false;window.print=()=>{window.printRequested=true;};});
  await action(page,'print');
  await page.waitForFunction(()=>window.printRequested);
  await page.emulateMedia({media:'print'});
  try {
    const bytes=await page.pdf({path:path.join(output,name+'.pdf'),preferCSSPageSize:true});
    const {getDocument,OPS}=await import(pdfjs);
    const pdf=await getDocument({data:new Uint8Array(bytes),verbosity:0}).promise;
    try {
      const first=await pdf.getPage(1),{width,height}=first.getViewport({scale:1});
      const contents=(await first.getTextContent()).items.map(item=>item.str).join('').replace(/\s/g,'');
      const drawings=await first.getOperatorList();
      const map=name.startsWith('map');
      check(name+' prints as one A4 '+(map?'landscape':'portrait')+' page',pdf.numPages===1&&
        Math.abs(width-(map?842:595))<2&&Math.abs(height-(map?595:842))<2);
      check(name+' prints only the proof image',drawings.fnArray.filter(n=>n===OPS.paintImageXObject).length===1&&
        (await pixels(page.locator('#paper-output img'))).hash===proofImage.hash);
      check(name+' hides the navigation, header and editor',!await page.locator(
        '#staff-sidebar:visible, body header:visible, #pages:visible, dialog:visible, #toast:visible'
      ).count());
      const credit='国土地理院の地理院タイル（標準地図）を加工して作成https://maps.gsi.go.jp/development/ichiran.html';
      // Chromium can encode e.g. 土 as its compatibility form ⼟ in embedded fonts.
      check(name+' PDF text contains '+(map?'only the map attribution':'no UI text'),
        contents.normalize('NFKC')===(map?credit:'').normalize('NFKC'));
    } finally {await pdf.destroy();}
  } finally {await page.emulateMedia({media:'screen'});}
}
async function proof(page,print) {
  await action(page,'preview');
  await page.waitForSelector('#inspect [data-act=print]:enabled');
  const result=await pixels(page.locator('#proof'));
  if(print)await printPdf(page,print,result);
  if(print==='letter'){
    await page.check('#print-grid');
    await page.waitForSelector('#inspect [data-act=print]:enabled');
    const gridded=await pixels(page.locator('#proof'));
    check('Grid appears only when selected for print',gridded.grid>result.grid+1000);
    await printPdf(page,'letter-grid',gridded);
  }
  await closeProof(page);
  return result;
}
async function reopen(page,title) {
  await row(page,title).locator('.kg-actions [data-act=edit]').tap();
  await ready(page);
}
async function save(page) {
  const [res]=await Promise.all([page.waitForResponse(r=>r.url()===base+'/handwriting/save'),action(page,'save')]);
  assert.equal(res.status(),200,await res.text());
  await page.waitForFunction(()=>document.querySelector('#edit-status')?.textContent.includes('保存済'));
  return res.json();
}
async function submit(page,title,extra=false) {
  await action(page,'submit');
  const d=reviews(page);
  await d.locator('[name=title]').fill(title);
  if(extra){
    await d.locator('[name=body]').fill('日付の確認をお願いします。');
    await d.locator('[name=attachments]').setInputFiles({name:'test.txt',mimeType:'text/plain',buffer:Buffer.from('test')});
  }
  const preview=await pixels(d.locator('[data-review=proof]'));
  await shot(page,extra?'letter-form':'map-form');
  await d.locator('[type=submit]').tap();
  await row(page,title).waitFor({state:'visible'});
  return preview;
}
async function detail(page,title) {
  await row(page,title).locator('.kg-actions [data-act=review-detail]').tap();
  return pixels(reviews(page).locator('[data-review=proof]'));
}
async function run() {
  await start();
  const a=await staff('edit1'),b=await staff('edit2'),admin=await staff('admin');
  const letter='４月のクラスだより',map='公園までの散歩',subject='お便りの確認',trip='コースの確認';
  await library(a);
  check('No preview-only controls or seeded drafts',await a.locator('#actor,#scene,#rows .kg-row').count()===0);
  check('Staff menu points to the editor',await a.locator('#staff-sidebar nav a[href="/handwriting/"]').count()===1);
  await view(a,390,844,'Library');
  await view(a,820,1180,'Library');await shot(a,'library-portrait');
  await view(a,1024,768,'Library');
  await action(a,'new-letter');await action(a,'start-letter');await ready(a);
  await a.fill('#doc-title',letter);
  await view(a,1024,768,'Letter editor');
  await a.locator('.kg-palette [data-side=hidden]').tap();
  await view(a,768,1024,'Letter editor');
  await a.locator('[data-act=restore-palette]').waitFor({state:'visible'});
  check('Palette stays hidden across rotation',await a.frameLocator('#klecks').locator('.kl-toolspace').isHidden());
  await shot(a,'hidden-portrait');
  await action(a,'restore-palette');
  await view(a,1024,768,'Restored palette');
  await a.uncheck('#show-grid');await a.check('#show-grid');
  await ink(a,-90);
  const inkOnly=await proof(a);
  check('Ink on gridded paper survives in grid-free proof',inkOnly.dark>50&&inkOnly.grid===0);
  const [chooser]=await Promise.all([a.waitForEvent('filechooser'),action(a,'image')]);
  await chooser.setFiles({name:'shape.png',mimeType:'image/png',buffer:await imageBytes(a,true)});
  await a.locator('#photo-dialog [data-photo=insert]:enabled').tap();
  await a.waitForFunction(()=>document.querySelector('#count')?.textContent==='6層');
  const image=await proof(a,'letter');
  check('Imported image belongs to an additional layer',image.pink>200);
  await shot(a,'letter-editor');
  const saved=await save(a);
  await library(a);await reopen(a,letter);
  check('Letter layers and pixels survive reopening',await a.locator('#count').textContent()==='6層'&&
    image.hash===(await proof(a)).hash);
  const submitted=await submit(a,subject,true);
  check('Submission matches the grid-free paper',submitted.hash===image.hash);
  const id=(await state(a)).reviews[0].id;
  await library(b);
  check('Colleague has no private drafts or requests',!(await state(b)).drafts.length&&!(await state(b)).reviews.length);
  for(const [name,url] of Object.entries({
    draft:'/handwriting/drafts/'+saved.id,thumbnail:'/handwriting/drafts/'+saved.id+'/thumbnail',
    proof:'/handwriting/reviews/'+id+'/image',detail:'/document-reviews/'+id,attachment:'/document-reviews/'+id+'/attachments/1',
  })){
    check('Private '+name+' access denied',await request(b,url)===404);
  }
  await action(b,'new-map');
  await b.locator('[data-gsi=pick]:enabled').waitFor();
  await view(b,820,1180,'Map picker');await shot(b,'picker-portrait');
  await view(b,1024,768,'Map picker');
  await b.locator('.gsi-picker [data-style=std]').tap();
  await b.locator('[data-gsi=pick]:enabled').tap();
  check('Both tile styles were replaced locally', ['std','pale'].every(style=>[...tiles].some(t=>t.startsWith('/xyz/'+style+'/'))));
  await ready(b);await b.fill('#doc-title',map);await ink(b);
  const mapImage=await proof(b,'map');
  check('Red route visible on landscape map',mapImage.red>50&&mapImage.tile>10000&&mapImage.width>mapImage.height);
  await shot(b,'map-editor');
  const mapSaved=await save(b);
  await library(b);await reopen(b,map);
  check('Map reopens unchanged',mapImage.hash===(await proof(b)).hash);
  const mapProof=await submit(b,trip);
  check('Submitted map includes credit strip',mapProof.height===mapImage.height+44);
  check('Submitting never shares a map',!(await state(b)).shared.length);
  await library(admin);
  check('Admin only sees submitted copies',!(await state(admin)).drafts.length&&(await state(admin)).reviews.length===2&&
    await request(admin,'/handwriting/drafts/'+mapSaved.id)===404);
  await folder(admin,'reviews');
  const d=reviews(admin);
  check('Manager sees submitted proof and extra attachment',(await detail(admin,subject)).hash===submitted.hash&&
    (await d.innerText()).includes('test.txt')&&!await d.locator('[data-review=edit]').count());
  await view(admin,390,844,'Admin review');
  await view(admin,820,1180,'Admin review');await shot(admin,'review');
  await d.locator('[value=returned]').tap();
  check('A return requires a comment',await d.locator('[role=alert]').isVisible());
  await d.locator('[name=note]').fill('題名に日付を追加してください。');
  await d.locator('[value=returned]').tap();await d.waitFor({state:'hidden'});
  check('Review appears as returned',(await state(admin)).reviews.find(r=>r.id===id).status==='returned');
  check('Admin sees map copy',(await detail(admin,trip)).hash===mapProof.hash);
  await d.locator('[value=approved]').tap();await d.waitFor({state:'hidden'});
  check('Map author sees approval',(await state(b)).reviews[0].status==='approved');
  await admin.goto(base+'/document-reviews/'+id);
  check('Review detail hides the private editor link',!await admin.locator('a[href*="?draft="]').count()&&
    (await pixels(admin.locator('img[src$="/image"]'))).hash===image.hash);
  await a.goto(base+'/document-reviews/'+id);
  await a.locator('a[href*="?draft="]').tap();await ready(a);
  await ink(a,115);await save(a);
  check('Editing the draft changes the paper',(await proof(a)).hash!==image.hash);
  await library(a);await folder(a,'reviews');
  check('Submitted image and decision are kept',(await detail(a,subject)).hash===image.hash&&
    (await reviews(a).innerText()).includes('題名に日付')&&!await reviews(a).locator('[name=decision]').count());
  await closeReview(a);
  await library(b);await reopen(b,map);
  await action(b,'preview');await b.locator('#inspect [data-act=share]:enabled').tap();
  await rows(b);await library(a);await folder(a,'shared');
  await row(a,map).locator('.kg-actions [data-act=shared]').tap();
  check('Colleague may read but not withdraw', (await pixels(a.locator('#proof'))).hash===mapImage.hash&&
    !await a.locator('#inspect [data-act=withdraw]').count());
  await printPdf(a,'map-shared',mapImage);
  await closeProof(a);
  await folder(b,'shared');await row(b,map).locator('.kg-actions [data-act=shared]').tap();
  await action(b,'withdraw');await action(b,'confirm-withdraw');
  await b.locator('#inspect').waitFor({state:'hidden'});
  check('Withdrawal leaves the review intact',await request(a,'/handwriting/shared/'+mapSaved.id+'/image')===404&&
    (await state(b)).reviews[0].status==='approved');

  // A second device may still have the old original. A conflict must not publish it.
  const other=await staff('edit2');
  await library(other);await reopen(other,map);
  await library(b);await reopen(b,map);await b.fill('#doc-title','更新済みの地図');await save(b);
  await other.fill('#doc-title','別端末の地図');
  await action(other,'preview');await other.locator('#inspect [data-act=share]:enabled').tap();
  await other.locator('#edit-error [data-act=save-copy]').waitFor({state:'visible'});
  check('Stale map is never shared',!(await state(b)).shared.length&&!await other.locator('#inspect').isVisible());
  await action(other,'save-copy');
  await other.waitForFunction(()=>document.querySelector('#edit-status')?.textContent==='保存済み');
  const titles=(await state(b)).drafts.map(d=>d.title);
  check('Both devices keep their changes',titles.length===2&&titles.includes('更新済みの地図')&&titles.includes('別端末の地図 のコピー'));
  await library(a);await reopen(a,letter);
  await submit(a,'お便りの再確認');
  const history=(await state(a)).reviews;
  check('Resubmission preserves the original and decision',history.length===2&&history[0].status==='pending'&&
    history[0].draftId===saved.id&&history[1].id===id&&history[1].status==='returned');
  assert.deepEqual(errors,[]);
}
run().catch(async err=>{
  console.error(err,errors);process.exitCode=1;
  for(const [i,page] of pages.entries())await shot(page,'failure-'+i).catch(()=>{});
}).finally(async()=>{
  await stop();
  fs.writeFileSync(path.join(output,'summary.json'),JSON.stringify({checks,errors},null,2));
  console.log(checks.length,'checks',output);
});
