import fsp from 'node:fs/promises';
import path from 'node:path';
import process from 'node:process';

const root = path.resolve(import.meta.dirname, '..');
const fixture = path.join(root, 'fixtures', 'demo-project');
const target = path.join(root, 'config', 'demo.json');
const force = process.argv.includes('--force');

try { await fsp.access(target); if (!force) { process.stderr.write(`Refusing to overwrite ${target}; pass --force.\n`); process.exitCode = 1; } }
catch { /* absent */ }

if (!process.exitCode) {
  const config = {
    schema: 'ah-lb.config/2',
    revision: 'demo',
    projects: [{
      id: 'demo',
      displayName: 'Synthetic demo project',
      roots: [{ alias: 'demo', path: fixture }],
      limits: {},
      index: { enabled: true },
      readOnly: true
    }],
    defaults: {},
    agentHub: { enabled: false }
  };
  await fsp.mkdir(path.dirname(target), { recursive: true });
  await fsp.writeFile(target, JSON.stringify(config, null, 2), 'utf8');
  process.stdout.write(JSON.stringify({ created: target, root: fixture, next: 'node src/server.mjs stdio (with AH_LB_CONFIG=config/demo.json)' }, null, 2) + '\n');
}
