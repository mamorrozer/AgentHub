import fs from 'node:fs';
import path from 'node:path';
import { createSiteServer } from '../fixtures/site/server.mjs';
import { tempDir, writePolicy, writeGatewayConfig, startGateway, payloadOf, closeGateway } from '../tests/helpers.mjs';

const site = createSiteServer();
const base = await site.listen(0);
const dir = tempDir();
const policy = path.join(dir, 'p.json');
writePolicy(policy, { revision: 'x', projects: [] });
const config = path.join(dir, 'g.json');
writeGatewayConfig(config, { capabilities: ['headless'], home: path.join(dir, 'h'), policyPath: policy, browserExtra: { loopbackPorts: [site.port] } });
const g = await startGateway(config);
try {
  await g.callTool('browser_open', { taskId: 'x', url: base + '/index.html' });
  for (const [name, args] of [['browser_pause', { taskId: 'x' }], ['browser_resume', { taskId: 'x' }], ['browser_stop', { taskId: 'x' }]]) {
    const r = await g.callTool(name, args);
    console.log(name, JSON.stringify(r.structuredContent));
  }
} finally {
  await closeGateway(g);
  await site.close();
}
