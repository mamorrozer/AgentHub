import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createSiteServer } from '../fixtures/site/server.mjs';
import { tempDir } from '../tests/helpers.mjs';

const BROWSER_ROOT = process.env.AGENTHUB_BROWSER_ROOT
  || path.join(import.meta.dirname, '..', '..', 'browser');
const adapter = await import(pathToFileURL(path.join(BROWSER_ROOT, 'src', 'adapter.mjs')).href);
const site = createSiteServer();
const base = await site.listen(0);
const home = tempDir('l03-disp-probe-');
const ws = new adapter.BrowserWorkspace(adapter.loadConfig({ home, networkPolicy: 'local_only', headless: false, loopbackPorts: [site.port] }));
try {
  const { taskId } = await ws.open({ taskId: 'd', url: base + '/index.html' });
  const t = ws.getTask(taskId);
  console.log('info', JSON.stringify(await t.display({ action: 'info' }), null, 2));
  const sec = (await t.display({ action: 'info' })).monitors.find((m) => !m.primary);
  const moved = await t.display({ action: 'move', x: sec.bounds.x + 60, y: sec.bounds.y + 60, width: 900, height: 700 });
  console.log('moved', JSON.stringify(moved, null, 2));
} finally {
  await ws.shutdown();
  await site.close();
}
