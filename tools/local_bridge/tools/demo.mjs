import fsp from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import process from 'node:process';
import { runSession, legacyInit } from './stdio-session.mjs';

const root = path.resolve(import.meta.dirname, '..');
const fixture = path.join(root, 'fixtures', 'demo-project');
const base = await fsp.mkdtemp(path.join(os.tmpdir(), 'ah-lb-demo-'));
const configPath = path.join(base, 'config.json');
const auditPath = path.join(base, 'audit.jsonl');
const indexDir = path.join(base, 'index');
const env = { AH_LB_AUDIT: auditPath, AH_LB_INDEX_DIR: indexDir };

async function writeConfig(projects) {
  await fsp.writeFile(configPath, JSON.stringify({
    schema: 'ah-lb.config/2',
    revision: `demo-${Date.now()}`,
    projects,
    defaults: {},
    agentHub: { enabled: false }
  }, null, 2), 'utf8');
}

const project = { id: 'demo', displayName: 'Synthetic demo project', roots: [{ alias: 'demo', path: fixture }], limits: {}, index: { enabled: true }, readOnly: true };
await writeConfig([project]);

const steps = [];
function record(name, ok, detail) { steps.push({ name, ok, detail }); }

const first = await runSession(configPath, [
  legacyInit(1, '2025-11-25'),
  { jsonrpc: '2.0', method: 'notifications/initialized' },
  { jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} },
  { jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: 'read_file', arguments: { project: 'demo', path: 'notes/中文.md' } } },
  { jsonrpc: '2.0', id: 4, method: 'tools/call', params: { name: 'index_project', arguments: { project: 'demo' } } },
  { jsonrpc: '2.0', id: 5, method: 'tools/call', params: { name: 'list_changes', arguments: { project: 'demo' } } }
], { env });

record('initialize', first.responses[0]?.result?.protocolVersion === '2025-11-25', first.responses[0]);
record('tools/list count', first.responses[1]?.result?.tools?.length === 15, first.responses[1]?.result?.tools?.length);
record('read Chinese text', first.responses[2]?.result?.isError === false && first.responses[2]?.result?.structuredContent?.content?.includes('needle'), first.responses[2]?.result?.structuredContent);
record('index build', first.responses[3]?.result?.isError === false, first.responses[3]?.result?.structuredContent?.stats);
record('change scan', first.responses[4]?.result?.isError === false, first.responses[4]?.result?.structuredContent?.counts);

await writeConfig([]);
const revoked = await runSession(configPath, [
  legacyInit(10, '2025-11-25'),
  { jsonrpc: '2.0', method: 'notifications/initialized' },
  { jsonrpc: '2.0', id: 11, method: 'tools/call', params: { name: 'read_file', arguments: { project: 'demo', path: 'notes/中文.md' } } }
], { env });
const revokedText = revoked.responses[1]?.result?.content?.[0]?.text || '';
record('revocation is immediate', revoked.responses[1]?.result?.isError === true && revokedText.startsWith('E_PROJECT'), revokedText);

const ok = steps.every(s => s.ok);
process.stdout.write(JSON.stringify({ ok, demoRoot: fixture, config: configPath, steps }, null, 2) + '\n');
if (!process.argv.includes('--keep')) await fsp.rm(base, { recursive: true, force: true });
process.exitCode = ok ? 0 : 1;
