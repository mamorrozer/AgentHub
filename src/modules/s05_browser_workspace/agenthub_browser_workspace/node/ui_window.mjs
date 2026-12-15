// S05 workspace window: an isolated Playwright window that shows the S05 page.
//
// Adapted from L02's deploy/workspace/panel_window.mjs technique (same idea:
// launch a persistent Playwright context, place it on a display by window
// position/size). One deliberate difference: the S05 panel requires a pairing
// header, so the token is passed via extraHTTPHeaders instead of the URL.
//
// This window is NOT the AI's browser and NOT the user's browser: it uses its
// own profile directory under the S05 workspace root.
import { createRequire } from 'node:module';
import process from 'node:process';

function arg(name, fallback) {
  const index = process.argv.indexOf('--' + name);
  return index >= 0 && process.argv[index + 1] !== undefined ? process.argv[index + 1] : fallback;
}

const url = arg('url', 'http://127.0.0.1:8799/');
const profile = arg('profile', 'ui-profile');
const moduleRoot = arg('module-root', '');
const pairToken = process.env.S05_PAIR_TOKEN || '';
delete process.env.S05_PAIR_TOKEN;
const serviceOrigin = new URL(url).origin;
if (!['127.0.0.1', 'localhost', '[::1]'].includes(new URL(url).hostname)) throw new Error('S05 requires loopback service');
const x = Number(arg('x', '0'));
const y = Number(arg('y', '0'));
const width = Number(arg('width', '720'));
const height = Number(arg('height', '1000'));
const allowEdge = arg('allow-edge-fallback', '0') === '1';

const require = createRequire(moduleRoot.replace(/\\/g, '/') + '/package.json');
const { chromium } = require('playwright-core');

const launchOptions = {
  headless: false,
  viewport: null,
  acceptDownloads: false,
  args: [
    `--window-position=${x},${y}`,
    `--window-size=${width},${height}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-extensions',
    '--disable-features=Translate,MediaRouter',
    '--force-device-scale-factor=1',
  ],
};

async function launch() {
  try {
    return await chromium.launchPersistentContext(profile, launchOptions);
  } catch (err) {
    if (!allowEdge) throw err;
    console.error('chromium launch failed: ' + err.message + '; isolated msedge profile');
    return await chromium.launchPersistentContext(profile, { ...launchOptions, channel: 'msedge' });
  }
}

const context = await launch();
await context.route('**/*', async (route) => {
  const headers = {...route.request().headers()};
  delete headers['x-s05-pair'];
  if (new URL(route.request().url()).origin === serviceOrigin && pairToken) headers['X-S05-Pair'] = pairToken;
  await route.continue({headers});
});
const pages = context.pages();
const page = pages[0] || (await context.newPage());
await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 20000 });
try { await page.bringToFront(); } catch { /* ignore */ }
console.log(JSON.stringify({ event: 'window_open', pid: process.pid, url, profile, pairTokenSent: Boolean(pairToken) }));

const shutdown = async () => {
  try { await context.close(); } catch { /* ignore */ }
  process.exit(0);
};
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);

await new Promise(() => {});
