import path from 'node:path';
import { tempDir, writePolicy, projectEntry, writeGatewayConfig, startGateway, payloadOf, closeGateway, ROOT } from '../tests/helpers.mjs';

const project = 'D:\\AgentHub\\lab\\next_integration\\L03_tools\\evidence\\demo-202612021312483\\project';
const dir = tempDir();
const policy = path.join(dir, 'p.json');
writePolicy(policy, { revision: 'r', projects: [projectEntry('synthetic', project)] });
const config = path.join(dir, 'g.json');
writeGatewayConfig(config, { capabilities: ['file_read'], home: path.join(dir, 'h'), policyPath: policy });
const g = await startGateway(config);
try {
  for (const p of ['calc.py', 'src/calc.py', 'src/src/calc.py']) {
    const r = payloadOf(await g.callTool('read_file', { project: 'synthetic', path: p }));
    console.log(p, r.ok, r.error?.code, r.data?.path);
  }
} finally { await closeGateway(g); }
