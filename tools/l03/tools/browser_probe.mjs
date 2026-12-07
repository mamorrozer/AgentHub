import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createSiteServer } from '../fixtures/site/server.mjs';

const BROWSER_ROOT = process.env.AGENTHUB_BROWSER_ROOT
  || path.join(import.meta.dirname, '..', '..', 'browser');
const BROWSER = path.join(BROWSER_ROOT, 'src', 'adapter.mjs');
const mod = await import(pathToFileURL(BROWSER).href);
const { BrowserWorkspace, loadConfig } = mod;

const site = createSiteServer();
const base = await site.listen(0);
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'l03-probe-'));
const ws = new BrowserWorkspace(loadConfig({
  home, networkPolicy: 'local_only', headless: true, opTimeoutMs: 8000,
  loopbackPorts: [site.port], allowPrivateNetwork: false
}));

const events = (task) => fs.readFileSync(path.join(home, 'evidence', task.taskId, 'events.jsonl'), 'utf8')
  .trim().split('\n').map((l) => JSON.parse(l));

try {
  const t1 = ws.getTask((await ws.open({ taskId: 'redirect', url: base + '/redirect.html' })).taskId);
  await t1.click({ selector: '#redirect-blocked' }).catch((e) => console.log('redirect click err', e.code));
  await new Promise((r) => setTimeout(r, 500));
  console.log('redirect events', events(t1).filter((e) => ['policy_block', 'redirect_chain', 'navigation'].includes(e.kind)).slice(-6));
  await ws.close('redirect');

  const t2 = ws.getTask((await ws.open({ taskId: 'sub', url: base + '/subresource.html' })).taskId);
  await new Promise((r) => setTimeout(r, 800));
  console.log('sub status', await t2.page.innerText('#status').catch(() => '?'));
  console.log('sub blocks', events(t2).filter((e) => e.kind === 'policy_block'));
  await ws.close('sub');

  const t3 = ws.getTask((await ws.open({ taskId: 'popup', url: base + '/popup.html' })).taskId);
  await t3.click({ selector: '#popup-blocked' }).catch((e) => console.log('popup err', e.code));
  await new Promise((r) => setTimeout(r, 800));
  console.log('popup events', events(t3).filter((e) => ['policy_block', 'popup_page', 'navigation'].includes(e.kind)));
  await ws.close('popup');

  const t4 = ws.getTask((await ws.open({ taskId: 'ws', url: base + '/ws.html' })).taskId);
  await t4.click({ selector: '#ws-ok' });
  await t4.wait({ kind: 'text', text: 'ok-message' });
  console.log('ws ok', await t4.page.innerText('#status'));
  await t4.click({ selector: '#ws-blocked' });
  await new Promise((r) => setTimeout(r, 600));
  console.log('ws blocked status', await t4.page.innerText('#status'));
  console.log('ws events', events(t4).filter((e) => String(e.kind).startsWith('websocket') || e.kind === 'policy_block'));
  await ws.close('ws');

  const t5 = ws.getTask((await ws.open({ taskId: 'dl', url: base + '/download.html' })).taskId);
  await t5.click({ selector: '#dl-evil' });
  await new Promise((r) => setTimeout(r, 800));
  const dlEvents = events(t5).filter((e) => String(e.kind).startsWith('download'));
  console.log('download events', dlEvents);
  const files = fs.readdirSync(path.join(home, 'downloads', 'dl'));
  console.log('download files', files);
  console.log('escaped?', fs.existsSync(path.join(home, 'escape.txt')));
  await ws.close('dl');
} finally {
  console.log('shutdown browser...');
  await ws.shutdown();
  console.log('browser closed');
  await site.close();
  console.log('site closed');
  console.log('home', home);
}
