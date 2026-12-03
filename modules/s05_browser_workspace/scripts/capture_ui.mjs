// Screenshot the S05 workspace page with a throwaway Playwright context.
// Uses the run's pair token header (never a URL credential) and its own
// temporary profile - it is not the user's browser and not the AI's browser.
import { createRequire } from 'node:module';
import process from 'node:process';

function arg(name, fallback) {
  const index = process.argv.indexOf('--' + name);
  return index >= 0 && process.argv[index + 1] !== undefined ? process.argv[index + 1] : fallback;
}

const url = arg('url', 'http://127.0.0.1:8799/');
const pairToken = arg('pair-token', '');
const moduleRoot = arg('module-root', '');
const out = arg('out', 'panel.png');
const waitMs = Number(arg('wait-ms', '2800'));
const selectWs = arg('ws', '');
const width = Number(arg('width', '1600'));
const height = Number(arg('height', '1000'));

const require = createRequire(moduleRoot.replace(/\\/g, '/') + '/package.json');
const { chromium } = require('playwright-core');

const browser = await chromium.launch({ headless: true, args: ['--no-first-run', '--no-default-browser-check'] });
const context = await browser.newContext({
  viewport: { width, height },
  extraHTTPHeaders: pairToken ? { 'X-S05-Pair': pairToken } : {},
  locale: 'zh-CN'
});
const page = await context.newPage();
const errors = [];
page.on('pageerror', (err) => errors.push(String(err).slice(0, 200)));
try {
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 25000 });
  await page.waitForTimeout(waitMs);
  if (selectWs) {
    const card = page.locator('.ws').filter({ hasText: selectWs }).first();
    if (await card.count()) {
      await card.click();
      await page.waitForTimeout(2200);
    }
  }
  await page.screenshot({ path: out, fullPage: false });
  console.log(JSON.stringify({ ok: true, out, url: page.url(), errors }));
} catch (err) {
  console.log(JSON.stringify({ ok: false, out, error: String(err && err.message ? err.message : err).slice(0, 300), errors }));
  process.exitCode = 1;
} finally {
  await context.close().catch(() => {});
  await browser.close().catch(() => {});
}
