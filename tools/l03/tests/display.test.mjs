import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createSiteServer } from '../fixtures/site/server.mjs';
import { tempDir } from './helpers.mjs';

const BROWSER_ROOT = process.env.AGENTHUB_BROWSER_ROOT
  || path.join(import.meta.dirname, '..', '..', 'browser');
const adapter = await import(pathToFileURL(path.join(BROWSER_ROOT, 'src', 'adapter.mjs')).href);
const { BrowserWorkspace, loadConfig } = adapter;

test('window placement distinguishes a real dual-display move from single-screen simulation', async () => {
  const site = createSiteServer();
  const base = await site.listen(0);
  const home = tempDir('l03-display-');
  const workspace = new BrowserWorkspace(loadConfig({
    home,
    networkPolicy: 'local_only',
    headless: false,
    opTimeoutMs: 8000,
    loopbackPorts: [site.port]
  }));
  try {
    const { taskId } = await workspace.open({ taskId: 'display', url: base + '/index.html' });
    const task = workspace.getTask(taskId);
    const info = await task.display({ action: 'info' });
    assert.equal(Array.isArray(info.monitors), true);
    assert.ok(info.monitors.length >= 1);

    const secondary = info.monitors.find((m) => !m.primary);
    if (secondary) {
      const moved = await task.display({
        action: 'move',
        x: secondary.bounds.x + 60,
        y: secondary.bounds.y + 60,
        width: 900,
        height: 700
      });
      assert.equal(moved.displayMode, 'real_dual_verified');
      assert.equal(moved.placement.simulated, false);
      assert.equal(moved.placement.placedOn.startsWith('secondary'), true);
      assert.ok(Math.abs(moved.bounds.left - (secondary.bounds.x + 60)) <= 120, `left=${moved.bounds.left}`);
    } else {
      assert.equal(info.displayMode, 'single_screen_simulated');
      assert.equal(info.placement.simulated, true);
    }
  } finally {
    await workspace.shutdown();
    await site.close();
  }
});

test('single-screen simulation is labelled, never claimed as a real dual-screen test', async () => {
  const site = createSiteServer();
  const base = await site.listen(0);
  const home = tempDir('l03-display-sim-');
  const override = JSON.stringify([{ index: 0, primary: true, bounds: { x: 0, y: 0, width: 1280, height: 800 }, workArea: { x: 0, y: 0, width: 1280, height: 800 } }]);
  const workspace = new BrowserWorkspace(loadConfig({
    home,
    networkPolicy: 'local_only',
    headless: false,
    opTimeoutMs: 8000,
    loopbackPorts: [site.port],
    monitorsOverride: override
  }));
  try {
    const { taskId } = await workspace.open({ taskId: 'sim', url: base + '/index.html' });
    const task = workspace.getTask(taskId);
    const info = await task.display({ action: 'info' });
    assert.equal(info.monitorSource, 'override');
    assert.equal(info.displayMode, 'single_screen_simulated');
    assert.equal(info.placement.simulated, true);

    const moved = await task.display({ action: 'move', x: 500, y: 300, width: 900, height: 700 });
    assert.equal(moved.displayMode, 'single_screen_simulated');
    assert.equal(moved.placement.simulated, true);
    assert.equal(moved.monitorSource, 'override');
  } finally {
    await workspace.shutdown();
    await site.close();
  }
});
