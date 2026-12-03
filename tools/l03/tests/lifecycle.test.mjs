import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createSiteServer } from '../fixtures/site/server.mjs';
import {
  tempDir, writePolicy, projectEntry, writeGatewayConfig, startGateway,
  payloadOf, closeGateway, readEvents, eventsOfType
} from './helpers.mjs';

test('task lifecycle, pause/resume, stop, screenshot evidence and explicit download through the unified entry', async () => {
  const site = createSiteServer();
  const base = await site.listen(0);
  const dir = tempDir();
  const project = path.join(dir, 'project');
  fs.mkdirSync(project, { recursive: true });
  const policy = path.join(dir, 'policy.json');
  const home = path.join(dir, 'home');
  writePolicy(policy, { revision: 'life-1', projects: [] });
  const config = path.join(dir, 'gateway.json');
  writeGatewayConfig(config, {
    capabilities: ['headless'],
    home,
    policyPath: policy,
    browserExtra: { loopbackPorts: [site.port] }
  });

  const gateway = await startGateway(config);
  try {
    const opened = payloadOf(await gateway.callTool('browser_open', { taskId: 't1', url: base + '/form.html' }));
    assert.equal(opened.ok, true);
    assert.equal(opened.taskId, 't1');
    const health = payloadOf(await gateway.callTool('browser_health', {}));
    assert.equal(health.activeTasks, 1);

    await gateway.callTool('browser_type', { taskId: 't1', selector: '#name', text: 'L03' });
    await gateway.callTool('browser_click', { taskId: 't1', selector: '#agree' });
    await gateway.callTool('browser_click', { taskId: 't1', selector: '#submit' });
    const waited = payloadOf(await gateway.callTool('browser_wait', { taskId: 't1', kind: 'text', text: '提交成功' }));
    assert.equal(waited.ok, true);

    const shot = payloadOf(await gateway.callTool('browser_screenshot', { taskId: 't1', label: 'form' }));
    assert.equal(shot.ok, true);
    assert.equal(fs.existsSync(shot.path), true);
    assert.ok(shot.path.startsWith(path.join(home, 'browser', 'evidence', 't1', 'screenshots')));

    const evidence = payloadOf(await gateway.callTool('browser_evidence', { taskId: 't1', includeEvents: true }));
    assert.ok(evidence.counters.screenshots >= 1);
    assert.ok(evidence.files.some((f) => f.path.endsWith('.png')));

    const paused = payloadOf(await gateway.callTool('browser_pause', { taskId: 't1' }));
    assert.equal(paused.paused, true);
    const clickWhilePaused = payloadOf(await gateway.callTool('browser_click', { taskId: 't1', selector: '#submit' }));
    assert.equal(clickWhilePaused.ok, false);
    assert.ok(['PAUSED', 'E_PAUSED', 'STOPPED'].includes(clickWhilePaused.error.code), clickWhilePaused.error.code);

    const resumed = payloadOf(await gateway.callTool('browser_resume', { taskId: 't1' }));
    assert.equal(resumed.paused, false);
    const stopped = payloadOf(await gateway.callTool('browser_stop', { taskId: 't1', reason: 'l03 test' }));
    assert.equal(stopped.ok, true);
    const state = payloadOf(await gateway.callTool('browser_state', { taskId: 't1' }));
    assert.equal(state.ok, false);
    assert.ok(['STOPPED', 'E_STOPPED', 'E_TASK_NOT_FOUND'].includes(state.error.code), state.error.code);

    // Explicit download honours the authorized root and records SHA-256.
    const dlTask = payloadOf(await gateway.callTool('browser_open', { taskId: 't4', url: base + '/download.html' }));
    assert.equal(dlTask.ok, true);
    const dl = payloadOf(await gateway.callTool('browser_download', { taskId: 't4', selector: '#dl-normal', saveAs: 'explicit.txt' }));
    assert.equal(dl.ok, true);
    assert.equal(dl.path, path.join(home, 'browser', 'downloads', 't4', 'explicit.txt'));
    assert.equal(fs.existsSync(dl.path), true);
    assert.match(dl.sha256, /^[a-f0-9]{64}$/);
    const dlEvents = eventsOfType(readEvents(path.join(home, 'browser'), 't4'), 'download_saved');
    assert.ok(dlEvents.some((e) => e.path === dl.path));

    // Devices are independent profiles inside the workspace, never the daily browser.
    for (const [taskId, profile] of [['p1', 'alpha'], ['p2', 'beta']]) {
      const r = payloadOf(await gateway.callTool('browser_open', { taskId, profile, url: base + '/index.html' }));
      assert.equal(r.ok, true);
    }
    assert.equal(fs.existsSync(path.join(home, 'browser', 'profiles', 'alpha')), true);
    assert.equal(fs.existsSync(path.join(home, 'browser', 'profiles', 'beta')), true);
    await gateway.callTool('browser_close', { taskId: 'p1' });
    await gateway.callTool('browser_close', { taskId: 'p2' });
    await gateway.callTool('browser_close', { taskId: 't4' });
    await gateway.callTool('browser_close', { taskId: 't1' });
  } finally {
    await closeGateway(gateway);
    await site.close();
  }
});
