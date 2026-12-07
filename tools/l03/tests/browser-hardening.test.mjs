import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createSiteServer } from '../fixtures/site/server.mjs';
import { tempDir, sleep, readEvents, eventsOfType } from './helpers.mjs';

const BROWSER_ROOT = process.env.AGENTHUB_BROWSER_ROOT
  || path.join(import.meta.dirname, '..', '..', 'browser');
const adapter = await import(pathToFileURL(path.join(BROWSER_ROOT, 'src', 'adapter.mjs')).href);
const policy = await import(pathToFileURL(path.join(BROWSER_ROOT, 'src', 'policy.mjs')).href);
const { BrowserWorkspace, loadConfig } = adapter;

async function withBrowser(port, run, extra = {}) {
  const home = tempDir('l03-browser-');
  const workspace = new BrowserWorkspace(loadConfig({
    home,
    networkPolicy: 'local_only',
    headless: true,
    opTimeoutMs: 8000,
    loopbackPorts: [port],
    allowPrivateNetwork: false,
    ...extra
  }));
  try {
    return await run(workspace, home);
  } finally {
    await workspace.shutdown();
  }
}

test('redirect hop to a blocked host is denied and recorded', async () => {
  const site = createSiteServer();
  const base = await site.listen(0);
  try {
    await withBrowser(site.port, async (ws, home) => {
      const { taskId } = await ws.open({ taskId: 'redirect', url: base + '/redirect.html' });
      const task = ws.getTask(taskId);
      await task.click({ selector: '#redirect-blocked' }).catch(() => null);
      await sleep(700);
      const events = readEvents(home, taskId);
      const blocks = eventsOfType(events, 'policy_block').filter((e) => e.kind === 'redirect');
      assert.equal(blocks.length >= 1, true, 'redirect hop must produce a policy_block');
      assert.equal(blocks[0].host, 'example.com');
      assert.ok(blocks[0].redirectedFrom.includes('/api/redirect'));

      const proxyLog = path.join(home, 'logs', 'proxy.jsonl');
      assert.equal(fs.existsSync(proxyLog), true);
      const records = fs.readFileSync(proxyLog, 'utf8').trim().split('\n').map((line) => JSON.parse(line));
      assert.ok(records.some((r) => r.host === 'example.com' && r.kind === 'proxy:http'));

      const body = await task.page.evaluate(() => document.body.innerText).catch(() => '');
      assert.equal(body.includes('policy blocked'), true, 'renderer must receive the proxy refusal, not remote content');
    });
  } finally {
    await site.close();
  }
});

test('sub-resource host is denied while the synthetic image still loads', async () => {
  const site = createSiteServer();
  const base = await site.listen(0);
  try {
    await withBrowser(site.port, async (ws, home) => {
      const { taskId } = await ws.open({ taskId: 'sub', url: base + '/subresource.html' });
      const task = ws.getTask(taskId);
      await sleep(600);
      assert.equal(await task.page.innerText('#status'), 'ok-loaded');
      const blocks = eventsOfType(readEvents(home, taskId), 'policy_block');
      assert.ok(blocks.some((e) => e.kind === 'subresource:image' && e.host === 'example.com'));
    });
  } finally {
    await site.close();
  }
});

test('popup navigation is classified and blocked before remote content loads', async () => {
  const site = createSiteServer();
  const base = await site.listen(0);
  try {
    await withBrowser(site.port, async (ws, home) => {
      const { taskId } = await ws.open({ taskId: 'popup', url: base + '/popup.html' });
      const task = ws.getTask(taskId);
      await task.click({ selector: '#popup-blocked' }).catch(() => null);
      await sleep(700);
      const events = readEvents(home, taskId);
      const blocked = eventsOfType(events, 'popup_blocked');
      assert.equal(blocked.length >= 1, true, 'confirmed popup must be linked to its blocked navigation');
      assert.equal(blocked[0].host, 'example.com');
      assert.ok(eventsOfType(events, 'popup_page').length >= 1);
    });
  } finally {
    await site.close();
  }
});

test('WebSocket is routed: local echo works, external socket is closed by policy', async () => {
  const site = createSiteServer();
  const base = await site.listen(0);
  try {
    await withBrowser(site.port, async (ws, home) => {
      const { taskId } = await ws.open({ taskId: 'ws', url: base + '/ws.html' });
      const task = ws.getTask(taskId);
      await task.click({ selector: '#ws-ok' });
      await task.wait({ kind: 'text', text: 'ok-message' });
      assert.equal(await task.page.innerText('#status'), 'ok-message:echo:hello');

      await task.click({ selector: '#ws-blocked' });
      await sleep(500);
      const events = readEvents(home, taskId);
      assert.ok(eventsOfType(events, 'websocket_allow').some((e) => e.host === '127.0.0.1'));
      assert.ok(eventsOfType(events, 'policy_block').some((e) => e.kind === 'websocket' && e.host === 'example.com'));
    });
  } finally {
    await site.close();
  }
});

test('downloads that are not requested through browser_download stay inside the authorized directory', async () => {
  const site = createSiteServer();
  const base = await site.listen(0);
  try {
    await withBrowser(site.port, async (ws, home) => {
      const { taskId } = await ws.open({ taskId: 'dl', url: base + '/download.html' });
      const task = ws.getTask(taskId);
      await task.click({ selector: '#dl-evil' });
      await sleep(500);
      await task.click({ selector: '#dl-abs' });
      await sleep(800);

      const events = readEvents(home, taskId);
      const saved = eventsOfType(events, 'download_saved');
      assert.equal(saved.length, 2, 'both auto downloads must be saved');
      for (const item of saved) {
        const normalized = path.resolve(item.path);
        assert.ok(normalized.startsWith(path.resolve(path.join(home, 'downloads', 'dl'))), item.path);
        assert.equal(fs.existsSync(item.path), true);
      }
      assert.equal(fs.existsSync(path.join(home, 'escape.txt')), false);
      assert.equal(fs.existsSync(path.join(home, 'evil.txt')), false);
    });
  } finally {
    await site.close();
  }
});

test('loopback ports and private ranges are policy-controlled', () => {
  const base = { allowedHosts: [], loopbackPorts: [8123], allowLoopback: true, allowPrivateNetwork: false, networkPolicy: 'local_only' };
  assert.equal(policy.hostPolicy('127.0.0.1', base, { port: 8123 }).allowed, true);
  assert.equal(policy.hostPolicy('127.0.0.1', base, { port: 9999 }).allowed, false);
  assert.equal(policy.hostPolicy('192.168.1.10', base).allowed, false);
  assert.equal(policy.hostPolicy('10.1.2.3', base).allowed, false);
  assert.equal(policy.hostPolicy('169.254.1.1', base).allowed, false);
  assert.equal(policy.hostPolicy('127.0.0.1', { ...base, allowLoopback: false }, { port: 8123 }).allowed, false);
  assert.equal(policy.hostPolicy('192.168.1.10', { ...base, allowPrivateNetwork: true }).allowed, true);
  assert.equal(policy.hostPolicy('example.com', base).allowed, false);
});
