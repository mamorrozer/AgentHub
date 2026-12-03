import test from 'node:test';
import assert from 'node:assert/strict';
import fsp from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import crypto from 'node:crypto';
import { PolicyStore } from '../src/policy.mjs';
import { AuditLog } from '../src/audit.mjs';
import { dispatch, makeContext } from '../src/mcp.mjs';
import { MODERN_VERSION, LEGACY_VERSIONS } from '../src/util.mjs';

export { test, assert, fsp, os, path, crypto };

export async function makeWorkspace() {
  const base = await fsp.mkdtemp(path.join(os.tmpdir(), 'ah-lb-v2-'));
  const project = path.join(base, 'project');
  const outside = path.join(base, 'outside');
  await fsp.mkdir(path.join(project, 'docs', 'nested'), { recursive: true });
  await fsp.mkdir(path.join(project, 'empty-dir'), { recursive: true });
  await fsp.mkdir(path.join(project, 'keys'), { recursive: true });
  await fsp.mkdir(outside, { recursive: true });
  await fsp.writeFile(path.join(project, 'docs', '指南.md'), '第一行\nneedle 第二行\n第三行\n', 'utf8');
  await fsp.writeFile(path.join(project, 'docs', 'nested', 'note.txt'), 'nested needle\n', 'utf8');
  await fsp.writeFile(path.join(project, 'src.js'), 'const needle = 1;\n// needle\n', 'utf8');
  await fsp.writeFile(path.join(project, 'empty.txt'), '', 'utf8');
  await fsp.writeFile(path.join(project, '.env'), 'SYNTHETIC_TOKEN=not-real\n', 'utf8');
  await fsp.writeFile(path.join(project, 'keys', 'credentials.json'), '{"synthetic":"placeholder"}\n', 'utf8');
  await fsp.writeFile(path.join(project, 'keys', 'synthetic.pem'), 'synthetic private key placeholder\n', 'utf8');
  await fsp.writeFile(path.join(project, 'fake-secret.txt'), 'aws_access_key_id = AKIA' + 'SYNTHETIC' + 'EXAMPLE\n', 'utf8');
  await fsp.writeFile(path.join(project, 'content.txt'), 'placeholder line\nAKIA' + 'SYNTHETIC' + 'EXAMPLE\n', 'utf8');
  await fsp.writeFile(path.join(project, 'binary.bin'), Buffer.from([0, 1, 2, 3]));
  await fsp.writeFile(path.join(project, 'large.txt'), 'A'.repeat(600_000), 'utf8');
  await fsp.writeFile(path.join(outside, 'private.txt'), 'outside synthetic\n', 'utf8');
  return { base, project, outside, configPath: path.join(base, 'config.json'), auditPath: path.join(base, 'audit.jsonl'), indexDir: path.join(base, 'index') };
}

export async function writeConfig(workspace, overrides = {}) {
  const config = {
    schema: 'ah-lb.config/2',
    revision: 'test',
    projects: [{
      id: 'p1',
      displayName: 'Synthetic Project',
      roots: [{ alias: 'work', path: workspace.project }],
      limits: {},
      index: { enabled: true },
      readOnly: true
    }],
    defaults: {},
    agentHub: { enabled: false },
    ...overrides
  };
  await fsp.writeFile(workspace.configPath, JSON.stringify(config, null, 2), 'utf8');
  return config;
}

export function makeCtx(workspace, extra = {}) {
  const store = new PolicyStore({ configPath: workspace.configPath, auditPath: workspace.auditPath, indexDir: workspace.indexDir });
  const audit = new AuditLog(workspace.auditPath, 1_000_000);
  return { store, audit, indexDir: workspace.indexDir, storeDir: workspace.indexDir, transport: 'test', env: {}, ...extra };
}

export function modern(method, params = {}, id = 1) {
  return {
    jsonrpc: '2.0', id, method,
    params: {
      ...params,
      _meta: {
        'io.modelcontextprotocol/protocolVersion': MODERN_VERSION,
        'io.modelcontextprotocol/clientInfo': { name: 'synthetic-test-client', version: '1.0' },
        'io.modelcontextprotocol/clientCapabilities': {}
      }
    }
  };
}

export function legacy(method, params = {}, id = 1, version = LEGACY_VERSIONS[0]) {
  return { jsonrpc: '2.0', id, method: method === 'initialize' ? 'initialize' : method, params: method === 'initialize' ? { protocolVersion: version, capabilities: {}, clientInfo: { name: 'synthetic-test-client', version: '1.0' } } : params };
}

export async function tool(ctx, name, args = {}, id = 1) {
  return dispatch(modern('tools/call', { name, arguments: args }, id), ctx);
}

export function errorCode(response) {
  if (response?.error) return `RPC_${response.error.code}`;
  const text = response?.result?.content?.[0]?.text ?? '';
  return text.split(':')[0];
}

export function assertToolError(response, code) {
  assert.equal(response.result?.isError, true, `expected error ${code}, got ${JSON.stringify(response.result?.structuredContent ?? response)}`);
  assert.equal(errorCode(response), code);
}

export function assertToolOk(response) {
  assert.equal(response.result?.isError, false, JSON.stringify(response.result?.content));
  return response.result.structuredContent;
}

export async function expectGone(dir) {
  try { await fsp.rm(dir, { recursive: true, force: true }); } catch { /* ignore */ }
}

export function sha256File(file) {
  return fsp.readFile(file).then(b => crypto.createHash('sha256').update(b).digest('hex'));
}
