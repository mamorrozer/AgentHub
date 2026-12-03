import fsp from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import process from 'node:process';
import crypto from 'node:crypto';
import { runSession, legacyInit, modernRequest } from './stdio-session.mjs';
import { PolicyStore } from '../src/policy.mjs';
import { AuditLog } from '../src/audit.mjs';
import { startHttpServer } from '../src/server.mjs';
import { SUPPORTED_VERSIONS } from '../src/util.mjs';

const root = path.resolve(import.meta.dirname, '..');
const fixture = path.join(root, 'fixtures', 'demo-project');
const base = await fsp.mkdtemp(path.join(os.tmpdir(), 'ah-lb-probe-'));
const configPath = path.join(base, 'config.json');
const auditPath = path.join(base, 'audit.jsonl');
const indexDir = path.join(base, 'index');
await fsp.writeFile(configPath, JSON.stringify({
  schema: 'ah-lb.config/2',
  projects: [{ id: 'demo', roots: [{ alias: 'demo', path: fixture }], index: { enabled: true } }],
  defaults: {},
  agentHub: { enabled: false }
}), 'utf8');
const env = { AH_LB_AUDIT: auditPath, AH_LB_INDEX_DIR: indexDir };

const profiles = [];
function check(name, ok, detail) { profiles.push({ name, ok: Boolean(ok), detail }); }

const legacy2024 = await runSession(configPath, [
  legacyInit(1, '2024-11-05'),
  { jsonrpc: '2.0', method: 'notifications/initialized' },
  { jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} },
  { jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: 'read_file', arguments: { project: 'demo', path: 'notes/中文.md' } } }
], { env });
check('stdio legacy 2024-11-05', legacy2024.code === 0 && legacy2024.responses[0]?.result?.protocolVersion === '2024-11-05' && legacy2024.responses[1]?.result?.tools?.length === 15 && legacy2024.responses[2]?.result?.isError === false, legacy2024.responses.map(r => r.error?.code ?? r.result?.isError ?? 'ok'));

const legacy2025 = await runSession(configPath, [
  legacyInit(10, '2025-06-18'),
  { jsonrpc: '2.0', method: 'notifications/initialized' },
  { jsonrpc: '2.0', id: 11, method: 'ping', params: {} },
  { jsonrpc: '2.0', id: 12, method: 'tools/list', params: {} }
], { env, crlf: true });
check('stdio legacy 2025-06-18 CRLF', legacy2025.code === 0 && legacy2025.responses[0]?.result?.protocolVersion === '2025-06-18' && legacy2025.responses[2]?.result?.tools?.length === 15, legacy2025.responses.map(r => r.error?.code ?? 'ok'));

const modern = await runSession(configPath, [
  modernRequest('server/discover', {}, 20),
  modernRequest('tools/list', {}, 21),
  modernRequest('tools/call', { name: 'read_file', arguments: { project: 'demo', path: 'src/app.js' } }, 22)
], { env });
check('stdio modern 2026-07-28', modern.code === 0 && Array.isArray(modern.responses[0]?.result?.supportedVersions) && modern.responses[1]?.result?.tools?.length === 15 && modern.responses[2]?.result?.isError === false, modern.responses.map(r => r.error?.code ?? 'ok'));

const beforeInit = await runSession(configPath, [
  { jsonrpc: '2.0', id: 30, method: 'tools/list', params: {} },
  legacyInit(31, '2025-11-25'),
  { jsonrpc: '2.0', method: 'notifications/initialized' },
  { jsonrpc: '2.0', id: 32, method: 'tools/list', params: {} }
], { env });
check('stdio initialize gate', beforeInit.responses[0]?.error?.code === -32002 && beforeInit.responses[2]?.result?.tools?.length === 15, beforeInit.responses.map(r => r.error?.code ?? 'ok'));

const token = crypto.randomBytes(32).toString('hex');
const store = new PolicyStore({ configPath, auditPath, indexDir });
const audit = new AuditLog(auditPath, 1_000_000);
const server = await startHttpServer({ store, indexDir, audit, token, port: 0 });
const url = `http://127.0.0.1:${server.address().port}/mcp`;
try {
  const unauth = await fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(modernRequest('server/discover', {}, 40)) });
  check('http rejects missing bearer', unauth.status === 401, unauth.status);
  const discover = await fetch(url, {
    method: 'POST',
    headers: { authorization: `Bearer ${token}`, accept: 'application/json, text/event-stream', 'content-type': 'application/json', 'mcp-protocol-version': '2026-07-28', 'mcp-method': 'server/discover' },
    body: JSON.stringify(modernRequest('server/discover', {}, 41))
  });
  const discoverJson = await discover.json();
  check('http modern discovery', discover.status === 200 && discoverJson.result?.supportedVersions?.length === SUPPORTED_VERSIONS.length, discover.status);
  const init = await fetch(url, { method: 'POST', headers: { authorization: `Bearer ${token}`, accept: 'application/json, text/event-stream', 'content-type': 'application/json' }, body: JSON.stringify(legacyInit(42, '2025-11-25')) });
  const sid = init.headers.get('mcp-session-id');
  check('http legacy initialize without version header', init.status === 200 && Boolean(sid), init.status);
  const list = await fetch(url, { method: 'POST', headers: { authorization: `Bearer ${token}`, accept: 'application/json, text/event-stream', 'content-type': 'application/json', 'mcp-session-id': sid }, body: JSON.stringify({ jsonrpc: '2.0', id: 43, method: 'tools/list', params: {} }) });
  const listJson = await list.json();
  check('http legacy tools/list', list.status === 200 && listJson.result?.tools?.length === 15, list.status);
  await fetch(url, { method: 'DELETE', headers: { authorization: `Bearer ${token}`, 'mcp-session-id': sid } });
} finally {
  await new Promise(resolve => server.close(resolve));
}

const ok = profiles.every(p => p.ok);
process.stdout.write(JSON.stringify({ ok, protocolVersions: SUPPORTED_VERSIONS, profiles }, null, 2) + '\n');
await fsp.rm(base, { recursive: true, force: true });
process.exitCode = ok ? 0 : 1;
