import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { StdioMcpClient } from '../src/upstream.mjs';

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const BROWSER_HOME = path.resolve(ROOT, '..', 'browser');
export const BRIDGE_HOME = path.resolve(ROOT, '..', 'local_bridge');
export const FIXTURE_PROJECT = path.join(ROOT, 'fixtures', 'project');

export function tempDir(prefix = 'l03-test-') {
  return fs.mkdtempSync(path.join(os.tmpdir(), prefix));
}

export function copyProject(destination) {
  fs.cpSync(FIXTURE_PROJECT, destination, { recursive: true });
  return destination;
}

export function writePolicy(file, { revision, projects, defaults = {}, agentHub = { enabled: false } }) {
  const doc = {
    schema: 'ah-lb.config/2',
    revision,
    projects,
    defaults,
    agentHub
  };
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify(doc, null, 2), 'utf8');
  return doc;
}

export function projectEntry(id, projectPath) {
  return {
    id,
    displayName: id,
    roots: [{ alias: 'src', path: projectPath }],
    limits: {},
    index: { enabled: true },
    readOnly: true
  };
}

export function writeGatewayConfig(file, {
  capabilities = ['file_read'],
  home,
  policyPath,
  headless = true,
  browserExtra = {}
}) {
  const doc = {
    schema: 'ah-l03-tools/1',
    capabilities,
    home,
    browser: {
      command: 'node',
      args: [path.join(BROWSER_HOME, 'mcp', 'server.mjs')],
      cwd: BROWSER_HOME,
      home: path.join(home, 'browser'),
      headless,
      networkPolicy: 'local_only',
      resolveGuard: true,
      allowLoopback: true,
      loopbackPorts: [8765, 8767, 8770, 8799, 8877, 8910],
      allowPrivateNetwork: false,
      allowedHosts: [],
      ...browserExtra
    },
    fileBridge: {
      command: 'node',
      args: [path.join(BRIDGE_HOME, 'src', 'server.mjs'), 'stdio'],
      cwd: BRIDGE_HOME,
      policy: policyPath
    },
    output: {
      maxStringChars: 200,
      maxArrayItems: 30,
      maxDepth: 6,
      maxBytes: 12000,
      rawTtlMinutes: 30
    }
  };
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify(doc, null, 2), 'utf8');
  return doc;
}

export async function startGateway(configPath, extraEnv = {}) {
  const client = new StdioMcpClient({
    name: 'l03-gateway',
    command: process.execPath,
    args: [path.join(ROOT, 'mcp', 'server.mjs'), '--config', configPath],
    cwd: ROOT,
    env: extraEnv,
    requestTimeoutMs: 60000
  });
  await client.start();
  return client;
}

export function payloadOf(result) {
  if (result && result.structuredContent) return result.structuredContent;
  const text = (result?.content || []).find((p) => p && p.type === 'text')?.text;
  try { return text ? JSON.parse(text) : null; } catch { return null; }
}

export function readEvents(home, taskId) {
  const file = path.join(home, 'evidence', taskId, 'events.jsonl');
  if (!fs.existsSync(file)) return [];
  return fs.readFileSync(file, 'utf8').trim().split('\n').filter(Boolean).map((line) => {
    try { return JSON.parse(line); } catch { return { raw: line }; }
  });
}

export function eventsOfType(events, type) {
  return events.filter((e) => e.type === type);
}

export function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function closeGateway(client) {
  if (!client) return;
  try { await client.close(); } catch { /* ignore */ }
}
