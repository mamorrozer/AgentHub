#!/usr/bin/env node
// MCP stdio server: newline-delimited JSON-RPC 2.0, tools only.
// stdout carries protocol messages exclusively; diagnostics go to stderr.
import readline from 'node:readline';
import fs from 'node:fs';
import { BrowserWorkspace, loadConfig } from '../src/adapter.mjs';
import { WorkspaceError, ErrorCode, asWorkspaceError } from '../src/errors.mjs';
import { TOOL_DEFINITIONS, TOOL_NAMES, validateArgs } from './tools.mjs';

const SERVER_INFO = {
  name: 'agenthub-browser-workspace',
  title: 'AgentHub Browser Workspace',
  version: '0.1.0'
};

const workspace = new BrowserWorkspace(loadConfig());
const debug = process.env.AGENTHUB_BROWSER_DEBUG === '1';

function log(...args) {
  if (debug) process.stderr.write(`[browser-mcp] ${args.join(' ')}\n`);
}

function send(message) {
  process.stdout.write(JSON.stringify(message) + '\n');
}

function reply(id, result) {
  send({ jsonrpc: '2.0', id, result });
}

function replyError(id, code, message, data) {
  send({ jsonrpc: '2.0', id, error: { code, message, ...(data ? { data } : {}) } });
}

const handlers = {
  'browser_health': () => workspace.health(),
  'browser_open': (args) => workspace.open(args),
  'browser_state': (args) => workspace.getTask(args.taskId).getState(),
  'browser_navigate': (args) => workspace.getTask(args.taskId).goto(args.url, {
    waitUntil: args.waitUntil,
    timeoutMs: args.timeoutMs
  }),
  'browser_dom': (args) => workspace.getTask(args.taskId).dom(args),
  'browser_ax': (args) => workspace.getTask(args.taskId).ax(args),
  'browser_screenshot': (args) => workspace.getTask(args.taskId).screenshot(args),
  'browser_click': (args) => workspace.getTask(args.taskId).click({
    ref: args.ref, selector: args.selector, text: args.text
  }, args),
  'browser_type': (args) => workspace.getTask(args.taskId).type({
    ref: args.ref, selector: args.selector
  }, {
    text: args.text,
    clear: args.clear,
    pressEnter: args.pressEnter,
    delay: args.delay,
    timeoutMs: args.timeoutMs
  }),
  'browser_press': (args) => workspace.getTask(args.taskId).press(args),
  'browser_scroll': (args) => workspace.getTask(args.taskId).scroll({
    deltaY: args.deltaY,
    ref: args.ref,
    selector: args.selector,
    text: args.text
  }),
  'browser_wait': (args) => workspace.getTask(args.taskId).wait(args),
  'browser_tabs': (args) => workspace.getTask(args.taskId).tabs(args),
  'browser_download': (args) => workspace.getTask(args.taskId).download({
    ref: args.ref, selector: args.selector, text: args.text
  }, { saveAs: args.saveAs, timeoutMs: args.timeoutMs }),
  'browser_upload': (args) => workspace.getTask(args.taskId).upload({
    ref: args.ref, selector: args.selector, text: args.text
  }, { paths: args.paths }),
  'browser_pause': (args) => workspace.getTask(args.taskId).pause(),
  'browser_resume': (args) => workspace.getTask(args.taskId).resume(),
  'browser_stop': (args) => workspace.getTask(args.taskId).stop(args.reason || 'requested'),
  'browser_close': (args) => workspace.close(args.taskId),
  'browser_evidence': (args) => workspace.evidence(args.taskId, args),
  'browser_display': (args) => workspace.getTask(args.taskId).display(args)
};

async function callTool(name, args) {
  const tool = TOOL_DEFINITIONS.find((t) => t.name === name);
  if (!tool || !TOOL_NAMES.has(name)) {
    throw new WorkspaceError(ErrorCode.INVALID_INPUT, `未知工具: ${name}`);
  }
  const validation = validateArgs(tool, args);
  if (!validation.ok) throw new WorkspaceError(ErrorCode.INVALID_INPUT, validation.message);
  const handler = handlers[name];
  if (!handler) throw new WorkspaceError(ErrorCode.INTERNAL, `工具未实现: ${name}`);
  const raw = await handler(args || {});

  let image = null;
  if (name === 'browser_screenshot' && args && args.inline && raw && raw.ok && raw.path) {
    try {
      const data = fs.readFileSync(raw.path);
      image = { type: 'image', data: data.toString('base64'), mimeType: 'image/png' };
    } catch (err) {
      log('inline screenshot failed', err.message);
    }
  }
  return { raw, image };
}

async function handleRequest(message) {
  const id = message.id;
  const method = message.method;
  const params = message.params || {};

  if (method === 'initialize') {
    const requested = typeof params.protocolVersion === 'string' ? params.protocolVersion : '2024-11-05';
    reply(id, {
      protocolVersion: requested,
      capabilities: {
        tools: { listChanged: false },
        logging: {}
      },
      serverInfo: SERVER_INFO,
      instructions: 'AgentHub 独立浏览器工作区：先 browser_open，再 browser_dom 获取 ref，使用结构化操作；截图仅作补充。'
    });
    return;
  }

  if (method === 'ping') {
    reply(id, {});
    return;
  }

  if (method === 'tools/list') {
    reply(id, { tools: TOOL_DEFINITIONS });
    return;
  }

  if (method === 'tools/call') {
    const name = params.name;
    const args = params.arguments || {};
    try {
      const { raw, image } = await callTool(name, args);
      const content = [{ type: 'text', text: JSON.stringify(raw) }];
      if (image) content.push(image);
      reply(id, { content, isError: false, structuredContent: raw });
    } catch (err) {
      const we = err instanceof WorkspaceError ? err : asWorkspaceError(err);
      const payload = we.toJSON();
      reply(id, {
        content: [{ type: 'text', text: JSON.stringify(payload) }],
        isError: true,
        structuredContent: payload
      });
    }
    return;
  }

  if (method && method.startsWith('notifications/')) {
    return; // no reply for notifications
  }

  if (method === 'shutdown') {
    await workspace.shutdown();
    reply(id, null);
    setTimeout(() => process.exit(0), 50);
    return;
  }

  if (id !== undefined) {
    replyError(id, -32601, `Method not found: ${method}`);
  }
}

let queue = Promise.resolve();

function enqueue(message) {
  queue = queue.then(async () => {
    try {
      await handleRequest(message);
    } catch (err) {
      log('request failed', err && err.stack ? err.stack : String(err));
      if (message && message.id !== undefined) {
        replyError(message.id, -32603, 'Internal error', { message: String(err && err.message ? err.message : err) });
      }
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
  } catch (err) {
    send({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } });
    return;
  }
  enqueue(message);
});

async function shutdown(signal) {
  log(`received ${signal}, shutting down`);
  try { await workspace.shutdown(); } catch (err) { log('shutdown error', err.message); }
  process.exit(0);
}

rl.on('close', () => { queue.finally(() => shutdown('stdin closed')); });
process.on('SIGINT', () => shutdown('SIGINT'));
process.on('SIGTERM', () => shutdown('SIGTERM'));
process.on('uncaughtException', (err) => {
  process.stderr.write(`[browser-mcp] uncaught: ${err.stack || err}\n`);
});
process.stdout.on('error', (err) => {
  if (err.code === 'EPIPE') process.exit(0);
});

log('server started', JSON.stringify({ home: workspace.config.home, policy: workspace.config.networkPolicy }));
