// From the project root, with test dependencies and Playwright Chromium installed:
// node tools/capture_billing_guide.cjs
// The browser is offline. Route requests through stdin to a fresh FastAPI TestClient.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const { chromium } = require('playwright');

const target = 'docs/manual-guide-preview/billing-transfer-20261213/images/debit-';
const origin = 'https://testserver';

async function capture() {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_EXECUTABLE_PATH || undefined});
  const server = spawn(process.env.PYTHON || 'python', ['-B', '-u', 'tools/billing_guide_fixture.py'],
    {stdio: ['pipe', 'pipe', 'inherit']});
  const pending = [];
  createInterface({input: server.stdout}).on('line', line => pending.shift()(JSON.parse(line)));
  server.on('exit', () => pending.splice(0).forEach(resolve => resolve(null)));
  const call = data => new Promise(resolve => {
    pending.push(resolve);
    server.stdin.write(JSON.stringify(data) + '\n');
  });
  try {
    const page = await browser.newPage({offline: true, acceptDownloads: false, serviceWorkers: 'block',
      locale: 'ja-JP', viewport: {width: 1366, height: 1000}});
    const errors = [];
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const req = route.request();
      if (new URL(req.url()).origin !== origin) {
        errors.push('Unexpected origin');
        return route.abort();
      }
      const res = await call({url: req.url(), headers: await req.allHeaders(), method: req.method(),
        content: req.postDataBuffer()?.toString('base64') || ''});
      if (!res) return route.abort();
      if (res.status >= 400) errors.push(req.url() + ' ' + res.status);
      await route.fulfill({status: res.status, headers: res.headers, body: Buffer.from(res.content, 'base64')});
    });
    const snap = async (name, selector = '#billing-debits', mask = []) => {
      const part = page.locator(selector);
      await part.waitFor();
      await page.evaluate(() => document.fonts.ready);
      const path = target + name + '.jpg';
      const image = await part.screenshot({path, type: 'jpeg', quality: 90, animations: 'disabled',
        mask: mask.map(s => page.locator(s)), maskColor: '#64748b'});
      console.log(name, image.length);
    };
    const action = value => page.locator('button[name=action][value=' + value + ']');
    const open = id => page.locator('a.bd-button[href*="contract_id=' + id + '"]').first().click();
    const home = () => page.goto(origin + '/billing/debits/1');
    await page.goto(origin + '/billing/bank-setting/contracts?year_month=2027-01', {timeout: 30000});
    await snap('contracts', '#billing-bank');
    await page.locator('a[href*="contracts/1?year_month"]').click();
    // Keep the sticky action bar below all fields in the tall contract form.
    await page.setViewportSize({width: 1366, height: 2800});
    await snap('settings', '#billing-bank', ['#f-collector_code', '#f-collector_account_number']);
    await page.setViewportSize({width: 1366, height: 1000});
    await page.click('button[data-action=review]');
    await page.check('#verified');
    await snap('verify', '#billing-bank', [
      '.bb-list td:text-is("0781450971")', '.bb-list td:text-is("0063579")',
    ]);
    await page.click('button[data-action=save]');
    await page.locator('.contract-row').first().waitFor();
    await page.goto(origin + '/billing/accounts?cycle_id=1');
    await snap('accounts', '.ba-family');
    await page.locator('a[href*="child-charges/1#account-profile"]').first().click();
    await page.locator('#mf-contract_id').waitFor();
    await snap('assign', '#account-profile', ['#mf-account_number', '#mf-customer_number']);
    await page.fill('#mf-account_holder_kana', 'ｻｸﾗｲ ｼｮｳ');
    const candidate = page.getByRole('button', {name: '候補を使う', exact: true});
    await candidate.waitFor();
    await snap('kana', '#account-profile', ['#mf-account_number', '#mf-customer_number']);
    await candidate.click();
    assert.equal(await page.inputValue('#mf-account_holder_kana'), 'ｻｸﾗｲ ｼﾖｳ');
    await page.locator('#family-mandate button[type=submit]').click();
    await page.locator('#mf-verified').waitFor();
    await snap('family-review', '#account-profile', [
      '.mf-compare :text-is("04200000000000000001")', '.mf-compare :text-is("0102911")',
    ]);
    await page.check('#mf-verified');
    await page.click('#mf-save');
    await page.locator('.ba-family').waitFor();
    await home();
    await snap('month');
    await open(1);
    await snap('detail');
    await action('create').click();
    await action('submit').waitFor();
    await snap('created');
    const cancel = page.locator('details').filter({has: action('cancel')});
    await cancel.locator('summary').click();
    await cancel.locator('textarea').fill('請求額の再確認のため');
    await cancel.locator('input[name=confirmed]').check();
    await snap('cancel');
    await action('cancel').click();
    await page.locator('a.bd-button').first().waitFor();
    await snap('cancelled');
    await open(1);
    await action('review').waitFor();
    await snap('review');
    await action('review').click();
    await action('create').waitFor();
    await snap('reviewed');
    await action('create').click();
    await action('submit').waitFor();
    await snap('recreated');
    await page.goto(origin + '/billing/debits/1?history=1');
    await snap('history');
    await home();
    await open(1);
    await page.locator('form').filter({has: action('submit')}).locator('input[name=confirmed]').check();
    await action('submit').click();
    await page.locator('#bd-check').waitFor();
    const mock = await call({op: 'result'});
    await page.locator('#bd-result [type=file]').setInputFiles({
      name: 'sample-result.txt', mimeType: 'text/plain', buffer: Buffer.from(mock.content, 'base64'),
    });
    await page.click('#bd-check');
    await page.locator('#bd-import:enabled').waitFor();
    await snap('result');
    await page.click('#bd-import');
    await page.getByText('資金不足', {exact: true}).first().waitFor();
    await snap('imported');
    await home();
    assert((await page.locator('#billing-debits').innerText()).includes('1 / 2'));
    await snap('partial');
    await page.goto(origin + '/billing/debits/1/retry');
    await page.check('[name=checked]');
    await snap('retry');
    await page.locator('form').filter({has: page.locator('[name=checked]')}).locator('button').click();
    await page.locator('button[value=save]').waitFor();
    await snap('retry-review');
    await page.click('button[value=save]');
    await page.locator('textarea[name=reason]').waitFor();
    await snap('retry-added');
    await page.goto(origin + '/billing/debits/1/trial');
    await page.locator('a[href$="/trial/1"]').click();
    await page.fill('textarea[name=reason]', '操作練習で提出済みにしたため');
    await page.check('#trial-form [name=confirmed]');
    await snap('trial');
    await page.click('#trial-review');
    await page.locator('.trial-danger').waitFor();
    await snap('trial-review');
    await page.click('.trial-danger');
    await page.getByText('無効化済み', {exact:true}).waitFor();
    await snap('trial-voided');
    assert.deepEqual(errors, []);
  } finally {
    server.stdin.end();
    await browser.close();
  }
}

capture().catch(error => { console.error(error); process.exitCode = 1; });
