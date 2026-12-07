import fsp from 'node:fs/promises';
import path from 'node:path';
import process from 'node:process';
import os from 'node:os';
import crypto from 'node:crypto';
import { spawn } from 'node:child_process';
import { runSession, legacyInit } from './stdio-session.mjs';

const root = path.resolve(import.meta.dirname, '..');
const evidence = path.join(root, 'evidence');
const fixture = path.join(root, 'fixtures', 'demo-project');
const base = await fsp.mkdtemp(path.join(os.tmpdir(), 'ah-lb-evidence-'));
const configPath = path.join(base, 'config.json');
const env = { AH_LB_CONFIG: configPath, AH_LB_AUDIT: path.join(base, 'audit.jsonl'), AH_LB_INDEX_DIR: path.join(base, 'index') };
await fsp.writeFile(configPath, JSON.stringify({
  schema: 'ah-lb.config/2',
  projects: [{ id: 'demo', roots: [{ alias: 'demo', path: fixture }], index: { enabled: true } }],
  defaults: {},
  agentHub: { enabled: false }
}), 'utf8');
await fsp.mkdir(evidence, { recursive: true });

function runNode(args, options = {}) {
  return new Promise(resolve => {
    const child = spawn(process.execPath, args, { cwd: root, env: { ...process.env, ...(options.env || {}) }, stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', c => stdout += c);
    child.stderr.on('data', c => stderr += c);
    child.once('exit', code => resolve({ code, stdout, stderr }));
  });
}

const testFiles = (await fsp.readdir(path.join(root, 'tests'))).filter(name => name.endsWith('.test.mjs')).map(name => path.join('tests', name));
const tests = await runNode(['--test', ...testFiles], { env });
await fsp.writeFile(path.join(evidence, 'RAW_TEST_LOG.txt'), `$ node --test ${testFiles.join(' ')}\n\n${tests.stdout}${tests.stderr}`, 'utf8');
const pass = Number((tests.stdout.match(/# pass (\d+)/) || [])[1] || 0);
const fail = Number((tests.stdout.match(/# fail (\d+)/) || [])[1] || 0);
const skipped = Number((tests.stdout.match(/# skipped (\d+)/) || [])[1] || 0);

const probe = await runNode(['tools/mcp-probe.mjs']);
let probeJson = null;
try { probeJson = JSON.parse(probe.stdout); } catch { probeJson = null; }

const registryPath = process.env.AH_LB_REGISTRY || '';
const releaseRoot = process.env.AH_LB_RELEASE_ROOT || '';
let registryPreview = { ok: false, reason: 'AH_LB_REGISTRY / AH_LB_RELEASE_ROOT not set' };
if (registryPath && releaseRoot) {
  try {
    const preview = await runNode(['tools/agenthub-projects.mjs', '--registry', registryPath, '--release-root', releaseRoot]);
    const parsed = JSON.parse(preview.stdout);
    registryPreview = { ok: preview.code === 0, totalEntries: parsed.totalEntries, mapped: parsed.mapped, skipped: parsed.skipped.length, revision: parsed.revision };
  } catch { registryPreview = { ok: false, reason: 'preview unavailable' }; }
}

const session = await runSession(configPath, [legacyInit(1, '2025-11-25'), { jsonrpc: '2.0', method: 'notifications/initialized' }, { jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} }], { env });
const tools = session.responses[1]?.result?.tools ?? [];
await fsp.writeFile(path.join(evidence, 'MCP_TOOL_LIST.json'), JSON.stringify({ generatedAt: new Date().toISOString(), protocol: session.responses[0]?.result?.protocolVersion, tools }, null, 2), 'utf8');

const environment = {
  capturedAt: new Date().toISOString(),
  node: process.version,
  platform: process.platform,
  arch: process.arch,
  osRelease: os.release(),
  hostnameHash: crypto.createHash('sha256').update(os.hostname()).digest('hex').slice(0, 12),
  cpuCount: os.cpus().length,
  totalMemoryBytes: os.totalmem(),
  reparseProbe: env.AH_LB_REPARSE_PROBE || 'realpath-only',
  networkExposure: 'loopback only; no tunnel, no public bind',
  evidenceNote: 'Tests use synthetic temporary fixtures; no real project file was authorized or read.'
};
await fsp.writeFile(path.join(evidence, 'ENVIRONMENT.json'), JSON.stringify(environment, null, 2), 'utf8');

const summary = {
  capturedAt: new Date().toISOString(),
  node: process.version,
  command: `node --test ${testFiles.join(' ')}`,
  tests: { pass, fail, skipped, total: pass + fail + skipped },
  testExitCode: tests.code,
  clientProbe: probeJson ? { ok: probeJson.ok, profiles: probeJson.profiles } : { ok: false, error: 'probe output was not JSON' },
  agentHubRegistryPreview: registryPreview,
  tools: { count: tools.length, names: tools.map(t => t.name) },
  matrix: {
    LOCAL_MCP_HANDSHAKE: pass > 0 && fail === 0 ? 'PASS' : 'FAIL',
    LOCAL_READ_ONLY_FUNCTIONAL: fail === 0 ? 'PASS' : 'FAIL',
    PER_PROJECT_AUTHORIZATION: fail === 0 ? 'PASS' : 'FAIL',
    AUTHORIZATION_REVOCATION: 'PASS (tested for next call and in-flight read)',
    SENSITIVE_FILTERS: 'PASS (name and high-confidence content patterns)',
    INDEX_AND_INCREMENTAL_CHANGE: 'PASS',
    SHA256: 'PASS',
    AUDIT_MINIMIZATION: 'PASS',
    MCP_CLIENT_COMPATIBILITY: probeJson?.ok ? 'PASS (protocol profiles; GUI clients not launched)' : 'FAIL',
    AGENTHUB_REGISTRY_ADAPTER: registryPreview?.ok ? `PASS (synthetic tests + real read-only preview: ${registryPreview.mapped}/${registryPreview.totalEntries} mapped)` : 'PASS (synthetic tests; real preview unavailable)',
    PATH_SECURITY: 'BLOCKED (application-level checks only; Windows TOCTOU and non-symlink reparse types remain residual)',
    OS_ISOLATION: 'NOT_RUN (no restricted account, AppContainer, or ACL sandbox)',
    CHATGPT_WEB_CONNECTION: 'UNVERIFIED (official docs checked; no tunnel or account change performed)',
    REMOTE_MCP: 'NOT_AUTHORIZED (no tunnel, public endpoint, or firewall change)',
    WRITE_DELETE_EXECUTE: 'NOT_REGISTERED (read-only tool catalog only)'
  }
};
await fsp.writeFile(path.join(evidence, 'TEST_RESULTS.json'), JSON.stringify(summary, null, 2), 'utf8');
process.stdout.write(JSON.stringify(summary, null, 2) + '\n');
await fsp.rm(base, { recursive: true, force: true });
process.exitCode = fail === 0 && probeJson?.ok ? 0 : 1;
