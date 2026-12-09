#!/usr/bin/env node
// L03 unified MCP entry (stdio only). stdout carries JSON-RPC exclusively.
import readline from 'node:readline';
import { loadConfig } from '../src/config.mjs';
import { UnifiedGateway } from '../src/gateway.mjs';

const args = process.argv.slice(2);
let configPath = null;
for (let i = 0; i < args.length; i += 1) {
  if (args[i] === '--config' && args[i + 1]) configPath = args[i + 1];
}

let gateway;
try {
  gateway = new UnifiedGateway(loadConfig({ configPath }));
  await gateway.start();
} catch (err) {
  process.stderr.write(`[l03] startup failed: ${err.message}\n`);
  process.exit(1);
}

const SERVER_INFO = { name: 'agenthub-l03-unified-tools', version: '0.1.0' };

function send(message) {
  process.stdout.write(JSON.stringify(message) + '\n');
}

function reply(id, result) {
  send({ jsonrpc: '2.0', id, result });
}

function replyError(id, code, message, data) {
  send({ jsonrpc: '2.0', id, error: { code, message, ...(data ? { data } : {}) } });
}

async function handle(message) {
  const id = message.id;
  const method = message.method;
  const params = message.params || {};

  if (method === 'initialize') {
    const requested = typeof params.protocolVersion === 'string' ? params.protocolVersion : '2025-06-18';
    reply(id, {
      protocolVersion: requested,
      capabilities: { tools: { listChanged: false }, logging: {} },
      serverInfo: SERVER_INFO,
      instructions: 'L03 unified entry: browser/headless tools and K07 read-only file tools. Call tools_capabilities first; file access is authorized only by the local K07 policy file.'
    });
    return;
  }
  if (method === 'ping') { reply(id, {}); return; }
  if (method === 'tools/list') { reply(id, { tools: gateway.tools() }); return; }
  if (method === 'tools/call') {
    const name = params.name;
    try {
      const result = await gateway.callTool(name, params.arguments || {});
      reply(id, result);
    } catch (err) {
      const payload = { ok: false, error: { code: 'E_GATEWAY', message: err.message, retriable: false } };
      reply(id, { content: [{ type: 'text', text: JSON.stringify(payload) }], structuredContent: payload, isError: true });
    }
    return;
  }
  if (method === 'shutdown') {
    await gateway.stop();
    reply(id, null);
    setTimeout(() => process.exit(0), 50);
    return;
  }
  if (typeof method === 'string' && method.startsWith('notifications/')) return;
  if (id !== undefined) replyError(id, -32601, `Method not found: ${method}`);
}

let queue = Promise.resolve();
function enqueue(message) {
  queue = queue.then(async () => {
    try {
      await handle(message);
    } catch (err) {
      process.stderr.write(`[l03] request failed: ${err.stack || err}\n`);
      if (message && message.id !== undefined) replyError(message.id, -32603, 'Internal error', { message: err.message });
    }
  });
  return queue;
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on('line', (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let message;
  try {
    message = JSON.parse(trimmed);
  } catch {
    send({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } });
    return;
  }
  enqueue(message);
});

async function shutdown(signal) {
  process.stderr.write(`[l03] ${signal}, stopping upstreams\n`);
  try { await gateway.stop(); } catch { /* ignore */ }
  process.exit(0);
}
rl.on('close', () => { queue.finally(() => shutdown('stdin closed')); });
process.on('SIGINT', () => shutdown('SIGINT'));
process.on('SIGTERM', () => shutdown('SIGTERM'));
process.stdout.on('error', (err) => { if (err.code === 'EPIPE') process.exit(0); });
