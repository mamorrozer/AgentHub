// Prints adapter health without opening a browser window.
import { BrowserWorkspace, loadConfig } from '../src/adapter.mjs';

const ws = new BrowserWorkspace(loadConfig());
try {
  const health = ws.health();
  console.log(JSON.stringify({
    ok: health.ok,
    playwrightCore: health.playwrightCore,
    executablePath: health.executablePath,
    activeTasks: health.activeTasks,
    maxTasks: health.maxTasks,
    config: {
      home: health.config.home,
      downloadRoot: health.config.downloadRoot,
      uploadRoots: health.config.uploadRoots,
      networkPolicy: health.config.networkPolicy,
      headless: health.config.headless
    }
  }, null, 2));
} finally {
  await ws.shutdown();
}
