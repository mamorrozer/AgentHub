// Adapter acceptance tests against the local synthetic site.
import test, { after, before } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { BrowserWorkspace, loadConfig } from '../src/adapter.mjs';
import { createSiteServer } from '../fixtures/site/server.mjs';
import { hostPolicy, assertUrlAllowed, assertPathInside, sanitizeFilename } from '../src/policy.mjs';

let site;
let base;
let ws;
let home;
const created = [];

before(async () => {
  site = createSiteServer();
  base = await site.listen(0);
  home = fs.mkdtempSync(path.join(os.tmpdir(), 'ahbw-'));
  ws = new BrowserWorkspace(loadConfig({
    home,
    networkPolicy: 'local_only',
    loopbackPorts: [Number(new URL(base).port)],
    headless: true,
    opTimeoutMs: 8000,
    maxTasks: 6
  }));
  fs.writeFileSync(path.join(home, 'uploads', 'demo.txt'), 'upload fixture for K06\n', 'utf8');
});

after(async () => {
  try {
    if (ws) await ws.shutdown();
  } finally {
    try {
      if (site) {
        site.server.closeAllConnections();
        await site.close();
      }
    } finally {
      if (home) fs.rmSync(home, { recursive: true, force: true });
    }
  }
});

async function withTask(options, fn) {
  const opened = await ws.open(options);
  const taskId = opened.taskId;
  created.push(taskId);
  try {
    return await fn(ws.getTask(taskId), opened);
  } finally {
    try {
      if (ws.tasks.has(taskId)) await ws.close(taskId);
    } catch { /* ignore */ }
  }
}

function findRef(dom, predicate) {
  const el = dom.elements.find(predicate);
  assert.ok(el, 'expected element in DOM scan');
  return el.ref;
}

test('independent contexts do not share cookies', async () => {
  await withTask({ taskId: 'iso-a', url: base + '/index.html' }, async (taskA) => {
    await taskA.page.evaluate(() => { document.cookie = 'k06=alpha; path=/'; });
    await withTask({ taskId: 'iso-b', url: base + '/index.html' }, async (taskB) => {
      const cookieB = await taskB.page.evaluate(() => document.cookie);
      const cookieA = await taskA.page.evaluate(() => document.cookie);
      assert.match(cookieA, /k06=alpha/);
      assert.equal(cookieB, '', 'second task must start with a clean cookie jar');
    });
  });
});

test('form: structured fill, select, checkbox, submit and async result', async () => {
  await withTask({ taskId: 'form-1', url: base + '/form.html' }, async (task) => {
    const dom = await task.dom({ maxNodes: 100 });
    assert.ok(dom.count >= 5);
    const nameRef = findRef(dom, (e) => e.name === '姓名');
    const emailRef = findRef(dom, (e) => e.name === '邮箱');
    const planRef = findRef(dom, (e) => e.name === '套餐');
    const agreeRef = findRef(dom, (e) => e.name === '同意条款');
    const submitRef = findRef(dom, (e) => e.name === '提交');

    await task.type({ ref: nameRef }, { text: '张三' });
    await task.type({ ref: emailRef }, { text: 'zhangsan@example.com' });
    await task.type({ ref: planRef }, { text: '专业版' });
    await task.click({ ref: agreeRef });
    await task.click({ ref: submitRef });
    await task.wait({ kind: 'text', text: '提交成功' });
    const resultText = await task.page.innerText('#result');
    assert.match(resultText, /提交成功：AH-\d+/);
    const planValue = await task.page.inputValue('#plan');
    assert.equal(planValue, 'pro');
    assert.equal(site.state.formSubmissions.length, 1);
  });
});

test('form: client-side validation is observable', async () => {
  await withTask({ taskId: 'form-2', url: base + '/form.html' }, async (task) => {
    await task.type({ selector: '#name' }, { text: 'x' });
    await task.click({ selector: '#submit' });
    await task.wait({ kind: 'element', selector: '#name-error' });
    const errorVisible = await task.page.isVisible('#name-error');
    assert.equal(errorVisible, true);
    await task.screenshot({ label: 'validation' });
  });
});

test('dynamic page: wait for async element, text and list', async () => {
  await withTask({ taskId: 'dyn-1', url: base + '/dynamic.html' }, async (task) => {
    await task.click({ selector: '#load' });
    await task.wait({ kind: 'text', text: '加载完成' });
    const items = await task.page.locator('.item').count();
    assert.equal(items, 3);
    await task.wait({ kind: 'element', selector: '#async-panel' });
    assert.equal(await task.page.isVisible('#async-panel'), true);
  });
});

test('dialogs: confirm accepted by default, dismiss policy works', async () => {
  await withTask({ taskId: 'dlg-1', url: base + '/dialog.html' }, async (task) => {
    await task.click({ selector: '#confirm-btn' });
    await task.wait({ kind: 'text', text: 'confirm:true' });
    assert.equal(task.lastDialog.type, 'confirm');

    await task.click({ selector: '#alert-btn' });
    await task.wait({ kind: 'text', text: 'alert:done' });

    const shot = await task.screenshot({ label: 'dialog', fullPage: true });
    assert.ok(fs.statSync(shot.path).size > 0);
  });

  await withTask({ taskId: 'dlg-2', url: base + '/dialog.html', dialogPolicy: 'dismiss' }, async (task) => {
    await task.click({ selector: '#confirm-btn' });
    await task.wait({ kind: 'text', text: 'confirm:false' });
  });
});

test('download: saved inside authorized directory with hash; traversal rejected', async () => {
  await withTask({ taskId: 'dl-1', url: base + '/download.html' }, async (task) => {
    const saved = await task.download({ selector: '#dl' }, { saveAs: 'invoice/test.txt' });
    assert.ok(saved.path.startsWith(path.join(home, 'downloads')));
    assert.equal(saved.bytes > 0, true);
    assert.match(saved.sha256, /^[a-f0-9]{64}$/);
    const content = fs.readFileSync(saved.path, 'utf8');
    assert.match(content, /invoice: K06-DEMO/);

    await assert.rejects(
      () => task.download({ selector: '#dl' }, { saveAs: '../../escape.txt' }),
      (err) => err.code === 'PATH_NOT_AUTHORIZED'
    );
  });
});

test('upload: authorized file accepted, outside path rejected', async () => {
  const allowed = path.join(home, 'uploads', 'demo.txt');
  const outside = path.join(home, 'secret.txt');
  fs.writeFileSync(outside, 'secret', 'utf8');

  await withTask({ taskId: 'up-1', url: base + '/upload.html' }, async (task) => {
    await task.upload({ selector: '#file' }, { paths: [allowed] });
    await task.click({ selector: '#upload' });
    await task.wait({ kind: 'text', text: '上传成功：demo.txt' });
    assert.equal(site.state.uploads.at(-1).filename, 'demo.txt');

    await assert.rejects(
      () => task.upload({ selector: '#file' }, { paths: [outside] }),
      (err) => err.code === 'PATH_NOT_AUTHORIZED'
    );
  });
});

test('network failure: 500 page recovers via retry; dead host leaves task usable', async () => {
  await fetch(base + '/api/reset');
  await withTask({ taskId: 'flaky-1', url: base + '/flaky.html' }, async (task) => {
    await task.wait({ kind: 'text', text: '加载失败 (500)' });
    await task.click({ selector: '#retry' });
    await task.wait({ kind: 'text', text: '加载成功 attempt 2' });

    await assert.rejects(
      () => task.goto('http://127.0.0.1:1/', { timeoutMs: 2000 }),
      (err) => ['NETWORK', 'TIMEOUT', 'POLICY_BLOCKED'].includes(err.code)
    );
    await task.goto(base + '/index.html');
    assert.equal((await task.getState()).state, 'active');
  });
});

test('timeout: slow endpoint surfaces TIMEOUT and browser recovers', async () => {
  await withTask({ taskId: 'slow-1', url: base + '/index.html' }, async (task) => {
    await assert.rejects(
      () => task.goto(base + '/api/slow?ms=5000', { timeoutMs: 1200 }),
      (err) => err.code === 'TIMEOUT'
    );
    await task.goto(base + '/index.html');
    const state = await task.getState();
    assert.equal(state.state, 'active');
    assert.match(state.url, /index\.html$/);
  });
});

test('pause and stop: ops rejected while paused, evidence kept after stop', async () => {
  await withTask({ taskId: 'ctl-1', url: base + '/index.html' }, async (task, opened) => {
    task.pause();
    await assert.rejects(() => task.click({ selector: 'a' }), (err) => err.code === 'PAUSED');
    task.resume();
    await task.click({ selector: 'a[href="/form.html"]' });
    assert.match(task.page.url(), /form\.html$/);

    const stopped = await task.stop('test');
    assert.equal(stopped.state, 'stopped');
    assert.ok(fs.existsSync(path.join(stopped.evidenceDir, 'events.jsonl')));
    assert.equal(stopped.summary.counters.dialogs, 0);
    await assert.rejects(() => task.getState(), (err) => err.code === 'STOPPED');

    const evidence = await task.evidenceInfo({ includeEvents: true, limit: 10 });
    assert.ok(evidence.files.some((f) => f.path.endsWith('summary.json')));
    assert.ok(evidence.eventsTail.length > 0);
    assert.equal(opened.state, 'active');
  });
});

test('DOM, accessibility tree and screenshot evidence', async () => {
  await withTask({ taskId: 'inspect-1', url: base + '/index.html' }, async (task) => {
    const dom = await task.dom({ maxNodes: 200, includeOutline: true });
    assert.ok(dom.count >= 8, `expected nav links, got ${dom.count}`);
    assert.ok(Array.isArray(dom.outline) && dom.outline.length > 0);
    const ax = await task.ax({ maxNodes: 300 });
    assert.equal(ax.ok, true);
    assert.ok(ax.nodes.length > 0, 'accessibility tree should not be empty');
    assert.ok(ax.nodes.some((n) => n.role === 'link' || n.role === 'button'));

    const shot = await task.screenshot({ label: 'inspect', fullPage: true });
    assert.ok(fs.statSync(shot.path).size > 100);
  });
});

test('tabs: new target, list, switch and close', async () => {
  await withTask({ taskId: 'tab-1', url: base + '/tabs.html' }, async (task) => {
    await task.click({ selector: '#open-tab' });
    await task.wait({ kind: 'sleep', ms: 400 });
    const listed = await task.tabs({ action: 'list' });
    assert.ok(listed.tabs.length >= 2);
    const target = listed.tabs.find((t) => t.url.includes('/form.html'));
    assert.ok(target, 'new tab should point to form.html');
    const switched = await task.tabs({ action: 'switch', index: target.index });
    assert.match(switched.url, /form\.html$/);
    const newTab = await task.tabs({ action: 'new', url: base + '/index.html' });
    assert.equal(newTab.action, 'new');
    const closed = await task.tabs({ action: 'close' });
    assert.ok(closed.remaining >= 2);
  });
});

test('scroll: wheel and scrollIntoView', async () => {
  await withTask({ taskId: 'scroll-1', url: base + '/scroll.html' }, async (task) => {
    const wheel = await task.scroll({ deltaY: 1200 });
    assert.ok(wheel.scrollY > 0);
    await task.scroll({ selector: '#bottom-btn' });
    await task.click({ selector: '#bottom-btn' });
    await task.wait({ kind: 'text', text: '底部按钮已点击' });
  });
});

test('policy: host blocklist, local-only mode, path traversal and filename sanitize', async () => {
  const port = Number(new URL(base).port);
  const blockConfig = loadConfig({ home, networkPolicy: 'sensitive_blocklist', loopbackPorts: [port] });
  assert.equal(hostPolicy('www.alipay.com', blockConfig).allowed, false);
  assert.equal(hostPolicy('bank.example.com', blockConfig).allowed, false);
  assert.equal(hostPolicy('example.com', blockConfig).allowed, true);
  assert.equal(hostPolicy('127.0.0.1', blockConfig, { port }).allowed, true);
  assert.equal(hostPolicy('127.0.0.1', blockConfig).allowed, false);
  assert.equal(hostPolicy('127.0.0.1', blockConfig, { port: port === 65535 ? 65534 : port + 1 }).allowed, false);

  const localConfig = loadConfig({ home, networkPolicy: 'local_only', loopbackPorts: [Number(new URL(base).port)] });
  assert.equal(hostPolicy('example.com', localConfig).allowed, false);
  assert.throws(() => assertUrlAllowed('https://example.com/', localConfig), (e) => e.code === 'POLICY_BLOCKED');
  assert.equal(assertUrlAllowed(base + '/index.html', localConfig).allowed, true);

  assert.throws(
    () => assertPathInside([path.join(home, 'uploads')], path.join(home, 'secret.txt'), 'test'),
    (e) => e.code === 'PATH_NOT_AUTHORIZED'
  );
  assert.equal(sanitizeFilename('../../evil.txt'), 'evil.txt');
  assert.equal(sanitizeFilename('CON'), '_CON');
});

test('persistent profile is isolated and reusable across tasks', async () => {
  await withTask({ taskId: 'prof-1', profile: 'alpha', url: base + '/index.html' }, async (task, opened) => {
    assert.equal(opened.persistent, true);
    await task.page.evaluate(() => { document.cookie = 'profile=alpha; path=/; max-age=3600'; });
  });

  await withTask({ taskId: 'prof-2', profile: 'alpha', url: base + '/index.html' }, async (task) => {
    const cookie = await task.page.evaluate(() => document.cookie);
    assert.match(cookie, /profile=alpha/);
  });

  await withTask({ taskId: 'prof-3', profile: 'beta', url: base + '/index.html' }, async (task) => {
    const cookie = await task.page.evaluate(() => document.cookie);
    assert.equal(cookie, '');
  });
});
