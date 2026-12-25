// Build a local Tailwind subset so no third-party scripts run on the billing screens.
// From the project root with Playwright and Chromium installed: node tools/build-billing-layout.cjs
const { chromium } = require('playwright');
const fs = require('node:fs');

async function build() {
  const templates = ['base.html',
    ...fs.readdirSync('templates/billing').filter(name => name.endsWith('.html')).sort()
      .map(name => 'billing/' + name)];
  const classes = templates.flatMap(name => {
    const source = fs.readFileSync('templates/' + name, 'utf8');
    return Array.from(source.matchAll(/class="([^"]*)"/g), m => m[1].replace(/{%.*?%}/g, ' '));
  }).join(' ');
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_EXECUTABLE_PATH || undefined});
  try {
    const page = await browser.newPage({offline: true});
    await page.setContent('<!doctype html><html><head></head><body><div></div></body></html>');
    await page.addScriptTag({path: 'tools/billing-reopen-preview/tailwind.js'});
    await page.locator('div').evaluate((el, names) => {
      el.className = names + ' overflow-hidden hidden';
    }, classes);
    await page.waitForFunction(() => [...document.querySelectorAll('style')].some(
      style => style.textContent.includes('.bg-indigo-600') && style.textContent.includes('.overflow-hidden')
    ));
    const css = await page.evaluate(() => Array.from(document.querySelectorAll('style'), s => s.textContent).join('\n'));
    fs.writeFileSync('static/css/billing-layout.css',
      '/* Generated locally with node tools/build-billing-layout.cjs */\n' + css.trim() + '\n');
  } finally {
    await browser.close();
  }
}
build().catch(error => { console.error(error); process.exitCode = 1; });
