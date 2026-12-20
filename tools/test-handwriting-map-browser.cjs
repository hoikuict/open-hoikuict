// node tools/test-handwriting-map-browser.cjs
// NODE_PATH may point at an external node_modules. MOCK_CHROMIUM_BIN overrides Playwright's browser.
// No application, DB, GSI server, or staff data. Playwright intercepts every request.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const executablePath = process.env.MOCK_CHROMIUM_BIN || undefined;
const root = path.resolve(__dirname, '..');
const source = path.join(root, 'static', 'handwriting');
const out = path.join(root, 'tmp', 'handwriting-map-browser');
fs.mkdirSync(out, { recursive:true });
const base = 'https://staff.example.invalid/';
const tiles = /^https:\/\/cyberjapandata\.gsi\.go\.jp\/xyz\/(pale|std)\/(\d+)\/(\d+)\/(\d+)\.png$/;
const report = { passed:[], problems:[] };
const requests = [];
let browser, page, missingCors = false, delayed = false;
const check = (name, condition) => {
  assert.ok(condition, name);
  report.passed.push(name);
};
const action = key => page.locator(`[data-gsi="${key}"]`).first().tap();
const style = key => page.locator(`[data-style="${key}"]`).tap();
const ready = () => page.waitForSelector('[data-gsi=pick]:enabled');
const shot = name => page.screenshot({ path:path.join(out, name + '.png') });
const center = () => page.inputValue('#gsi-location');
const output = () => page.evaluate(() => window.result);
async function coords(text) {
  await page.fill('#gsi-location', text);
  await action('move');
}
async function open() {
  await page.evaluate(() => MapPicker.open({
    onPick: ({ canvas, style, label, attribution }) => {
      window.result = {
        style, label, attribution, w:canvas.width, h:canvas.height,
        exportable:canvas.toDataURL().startsWith('data:image/png;base64,'),
        pixel:[...canvas.getContext('2d').getImageData(800,566,1,1).data],
      };
    },
    onCancel: () => window.cancelled = true,
  }));
}
async function makeTile(color) {
  const src = await page.evaluate(color => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 256;
    const p = canvas.getContext('2d');
    p.fillStyle = color; p.fillRect(0,0,256,256);
    p.strokeStyle = '#fff'; p.lineWidth = 5; p.strokeRect(4,4,248,248);
    return canvas.toDataURL();
  }, color);
  return Buffer.from(src.split(',')[1], 'base64');
}
async function setup() {
  browser = await chromium.launch({ headless:true, executablePath, args:['--no-proxy-server'] });
  const context = await browser.newContext({ locale:'ja-JP', hasTouch:true, viewport:{width:1024,height:768}, serviceWorkers:'block' });
  page = await context.newPage();
  page.setDefaultTimeout(5500);
  const pale = await makeTile('#c2dedb'), std = await makeTile('#9bc17c');
  page.on('pageerror', err => report.problems.push(err.message.slice(0,250)));
  await context.route('**/*', async route => {
    const req = route.request(), url = req.url(), match = url.match(tiles);
    if (req.method() === 'GET' && url === base) return route.fulfill({ contentType:'text/html',
      body:'<!doctype html><html lang="ja"><head><meta name="viewport" content="width=device-width,initial-scale=1"></head><body><main id="pages" data-user="mock-a"></main></body></html>' });
    if (req.method() === 'GET' && match) {
      requests.push({ style:match[1], z:+match[2], x:+match[3], y:+match[4], headers:req.headers() });
      if (delayed) await new Promise(resolve => setTimeout(resolve, 350));
      return route.fulfill({ contentType:'image/png', body:match[1] === 'pale' ? pale : std,
        headers:{ 'Access-Control-Allow-Origin':missingCors ? 'https://other.example.invalid' : '*' } });
    }
    report.problems.push('Unexpected request ' + req.method() + ' ' + url.slice(0,120));
    await route.abort();
  });
  await page.goto(base);
  await page.addStyleTag({ path:path.join(source,'map.css') });
  await page.addScriptTag({ path:path.join(source,'map.js') });
}
async function gestures() {
  const canvas = page.locator('.gsi-frame canvas'), box = await canvas.boundingBox();
  const x = box.x + box.width / 2, y = box.y + box.height / 2;
  const initial = await center(), count = requests.length;
  await page.mouse.move(x,y); await page.mouse.down(); await page.mouse.move(x+80,y-24,{steps:7});
  await page.waitForTimeout(230);
  check('Drag changes the center before issuing requests', await center() !== initial && requests.length === count);
  check('Cannot import a partial map', await page.isDisabled('[data-gsi=pick]'));
  await page.mouse.up(); await ready();
  check('Panning reuses overlapping tiles', requests.length > count && requests.length - count < count);
  const cdp = await page.context().newCDPSession(page);
  const startingZoom = await page.innerText('.gsi-size span');
  for (let i=0;i<10;i++) {
    const r = 50 + i * 3;
    await cdp.send('Input.dispatchTouchEvent', { type:i ? 'touchMove' : 'touchStart',
      touchPoints:[{x:x-r, y, id:1}, {x:x+r, y, id:2}] });
  }
  await cdp.send('Input.dispatchTouchEvent', { type:'touchEnd', touchPoints:[] });
  await cdp.detach(); await ready();
  check('Two fingers change the map scale', await page.innerText('.gsi-size span') !== startingZoom);
  await action('reset'); await ready();
  check('Reset restores the initial range', await center() === initial && await page.innerText('.gsi-size span') === startingZoom);
  await canvas.press('ArrowRight'); await ready();
  check('Keyboard pan', await center() !== initial);
}
async function test() {
  await setup();
  check('No tile requests before opening', requests.length === 0);
  await open(); await ready();
  const defaultCenter = await center();
  check('Visible pale tiles only', requests.length >= 35 && requests.length <= 48 &&
    requests.every(r => r.style === 'pale' && r.z === 17));
  check('GSI source link', await page.getAttribute('.gsi-info a', 'href') === 'https://maps.gsi.go.jp/development/ichiran.html');
  await gestures();
  const before = requests.length;
  for (const invalid of ['架空の住所','91,139','35,200','https://other.invalid/#16/35.123/139.456']) {
    await coords(invalid);
    check('Invalid destination ' + invalid, await page.getAttribute('#gsi-location','aria-invalid') === 'true' &&
      await page.isDisabled('[data-gsi=pick]'));
  }
  check('No geocoder or pasted URL requests', requests.length === before && !report.problems.length);
  await coords('３４．６９３７、１３５．５０２３'); await ready();
  check('Decimal coordinates including full-width characters', await center() === '34.693700, 135.502300');
  await coords('https://maps.gsi.go.jp/#16/35.7143/139.7747/&base=std&unused=fixture'); await ready();
  check('GSI URL maps to expected XYZ tiles', await center() === '35.714300, 139.774700' &&
    requests.some(r => r.z === 16 && r.x === 58213 && r.y === 25799));
  delayed = true;
  await coords('43.0618, 141.3545');
  await page.waitForTimeout(215);
  await coords('https://maps.gsi.go.jp/#17/35.7143/139.7747/');
  delayed = false; await style('std'); await ready();
  check('Latest map wins while earlier requests are pending', await center() === '35.714300, 139.774700' &&
    await page.getAttribute('[data-style=std]','aria-pressed') === 'true');
  for (const [width,height] of [[1366,900],[1024,768],[768,1024],[390,844],[320,568]]) {
    await page.setViewportSize({ width, height });
    check('No horizontal overflow ' + width, await page.locator('dialog.gsi-picker').evaluate(el => el.scrollWidth <= el.clientWidth+1));
    if (width === 1024 || width === 390) await shot('picker-'+width);
  }
  await action('pick');
  const result = await output();
  check('1600 by 1132, readable and exportable', result.w === 1600 && result.h === 1132 && result.exportable && result.pixel[3] === 255);
  check('Standard map credit and label', result.style === 'std' && result.label.includes('標準地図') &&
    result.attribution === '国土地理院の地理院タイル（標準地図）を加工して作成');
  await page.setViewportSize({width:1024,height:768});
  await open(); await ready();
  check('Last imported coordinates and map type remembered', await center() === '35.714300, 139.774700' &&
    await page.getAttribute('[data-style=std]','aria-pressed') === 'true');
  missingCors = true;
  await coords('35.1937, 136.8100'); await page.waitForSelector('[data-gsi=retry]:visible');
  check('Denied CORS blocks import and offers retry', await page.isDisabled('[data-gsi=pick]'));
  await shot('unavailable');
  missingCors = false;
  await action('retry'); await ready();
  check('Retry recovers the map', !await page.isVisible('[data-gsi=retry]'));
  missingCors = true;
  await style('pale'); await page.waitForSelector('[data-gsi=retry]:visible');
  const file = page.locator('.gsi-picker input[type=file]');
  await file.setInputFiles({ name:'empty.png', mimeType:'image/png', buffer:Buffer.from('invalid') });
  await page.waitForSelector('.gsi-error:has-text("PNG")');
  check('Rejects broken saved images', await page.isDisabled('[data-gsi=pick]'));
  const count = requests.length;
  await file.setInputFiles({ name:'synthetic.png', mimeType:'image/png', buffer:await makeTile('#fa4545') });
  await ready();
  await style('pale'); await ready();
  await action('in'); await ready(); await shot('file-import');
  await action('pick');
  const local = await output();
  check('Saved-image fallback stays local and contains the selected pixels',
    requests.length === count && local.pixel.join(',') === '250,69,69,255' && local.style === 'pale' && local.exportable);
  missingCors = false;
  await open(); await ready();
  check('Local fallback does not replace the saved online location', await center() === '35.714300, 139.774700' &&
    await page.getAttribute('[data-style=std]','aria-pressed') === 'true');
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => window.cancelled);
  check('Escape closes without replacing the selection', (await output()).style === 'pale' && !await page.locator('.gsi-picker').count());
  await page.locator('#pages').evaluate(el => { el.dataset.user = 'mock-b'; });
  await open(); await ready();
  check('Another staff account starts from the default area', await center() === defaultCenter &&
    await page.getAttribute('[data-style=pale]','aria-pressed') === 'true');
  await action('cancel');
  check('No credentials or referrers on tile requests', requests.every(r => !r.headers.referer && !r.headers.cookie &&
    !r.headers.authorization && r.headers.origin === base.slice(0,-1)));
  check('No unexpected requests or page errors', report.problems.length === 0);
}
test().catch(async error => {
  report.problems.push(error.message.slice(0,500));
  console.error(error, report.problems);
  process.exitCode = 1;
  if (page && !page.isClosed()) await shot('failure').catch(() => {});
}).finally(async () => {
  fs.writeFileSync(path.join(out,'report.json'),JSON.stringify(report,null,2));
  console.log(report.passed.length + ' checks successful. Last check: ' + report.passed.at(-1));
  await browser?.close();
});
