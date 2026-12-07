import path from 'node:path';
import { pathToFileURL } from 'node:url';
const BROWSER_ROOT = process.env.AGENTHUB_BROWSER_ROOT
  || path.join(import.meta.dirname, '..', '..', 'browser');
const { chromium } = await import(
  pathToFileURL(path.join(BROWSER_ROOT, 'node_modules', 'playwright-core', 'index.mjs')).href);
import { createSiteServer } from '../fixtures/site/server.mjs';

const site = createSiteServer();
const base = await site.listen(0);
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext();
context.on('request', (r) => console.log('REQ', r.url(), 'nav=', r.isNavigationRequest(), 'from=', r.redirectedFrom()?.url()));
await context.route('**/*', async (route) => {
  const r = route.request();
  console.log('ROUTE', r.url(), 'nav=', r.isNavigationRequest(), 'from=', r.redirectedFrom()?.url(), 'type=', r.resourceType());
  await route.continue();
});
const page = await context.newPage();
page.on('framenavigated', (f) => { if (f === page.mainFrame()) console.log('NAV', page.url()); });
await page.goto(base + '/redirect.html');
await page.click('#redirect-blocked');
await new Promise((r) => setTimeout(r, 1500));
console.log('final', page.url());
await browser.close();
await site.close();
