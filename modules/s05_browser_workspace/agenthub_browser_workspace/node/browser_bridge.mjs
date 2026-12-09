#!/usr/bin/env node
// S05 browser bridge: a thin, process-local RPC skin over the K06 adapter.
//
// It does not re-implement Playwright, policy or evidence. Every operation is
// forwarded to `BrowserWorkspace` / `BrowserTask` from the frozen R01 bundle,
// which owns the isolated profile, the deny-by-default proxy and the event log.
//
// What this file adds (and nothing else):
//   * a per-workspace process so one workspace = one K06 home + one profile root
//   * lightweight live state (no evidence writes on poll)
//   * JPEG live frames written to disk (hash, so a UI can skip re-transfer)
//   * on-demand DOM / Accessibility Tree payloads, stored once, returned by id
//   * display placement by monitor index (delegates to browser_display / CDP)
//   * policy/authorization status assembled from config + evidence events
//
// Protocol: newline-delimited JSON on stdin/stdout.
//   request : {"id": 1, "op": "state", "args": {...}}
//   reply   : {"id": 1, "ok": true, "result": {...}}
//             {"id": 1, "ok": false, "error": {"code", "message", ...}}
// stdout is protocol only; diagnostics go to stderr.
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import readline from 'node:readline';
import { fileURLToPath } from 'node:url';

const K06_ROOT = path.resolve(process.env.AGENTHUB_BROWSER_WS_K06_ROOT || '');
const HOME = path.resolve(process.env.AGENTHUB_BROWSER_HOME || path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'var', 'adhoc'));
const WS_ID = process.env.S05_WS_ID || 'ws-unknown';
const LIVE_DIR = path.resolve(process.env.S05_LIVE_DIR || path.join(HOME, '..', 'live', WS_ID));
const PAYLOAD_DIR = path.resolve(process.env.S05_PAYLOAD_DIR || path.join(HOME, '..', 'payloads'));
const PROJECT = process.env.S05_PROJECT || 'unspecified';
const PROFILE_NAME = process.env.S05_PROFILE_NAME || '';
const PROFILE_SCOPE = process.env.S05_PROFILE_SCOPE || 'task';
const HEADLESS_DEFAULT = (process.env.AGENTHUB_BROWSER_HEADLESS || '0') === '1';

fs.mkdirSync(LIVE_DIR, { recursive: true });
fs.mkdirSync(PAYLOAD_DIR, { recursive: true });

if (!K06_ROOT || !fs.existsSync(path.join(K06_ROOT, 'src', 'adapter.mjs'))) {
  process.stderr.write(`[s05-bridge] K06_ROOT invalid: "${K06_ROOT}"\n`);
  process.stdout.write(JSON.stringify({
    id: 0, ok: false,
    error: { code: 'BROWSER_LAUNCH', message: `K06_ROOT 无效: ${K06_ROOT}`, retriable: false }
  }) + '\n');
  process.exit(2);
}

const { BrowserWorkspace, loadConfig } = await import(pathToUrl(path.join(K06_ROOT, 'src', 'adapter.mjs')));
const { probeMonitors, classifyPlacement } = await import(pathToUrl(path.join(K06_ROOT, 'src', 'monitors.mjs')));
const { assertUrlAllowed, hostPolicy } = await import(pathToUrl(path.join(K06_ROOT, 'src', 'policy.mjs')));
const { WorkspaceError, ErrorCode } = await import(pathToUrl(path.join(K06_ROOT, 'src', 'errors.mjs')));

function pathToUrl(p) {
  return 'file://' + p.replace(/\\/g, '/');
}

function bool(value, fallback) {
  if (value === undefined || value === null || value === '') return fallback;
  return ['1', 'true', 'yes', 'on'].includes(String(value).toLowerCase());
}

function intList(value) {
  if (!value) return [];
  return String(value).split(';').map((s) => Number.parseInt(s.trim(), 10))
    .filter((n) => Number.isFinite(n) && n > 0 && n < 65536);
}

const config = loadConfig({
  home: HOME,
  headless: bool(process.env.AGENTHUB_BROWSER_HEADLESS, false),
  networkPolicy: process.env.AGENTHUB_BROWSER_NETWORK_POLICY || 'local_only',
  allowLoopback: bool(process.env.AGENTHUB_BROWSER_ALLOW_LOOPBACK, true),
  ...(process.env.AGENTHUB_BROWSER_LOOPBACK_PORTS ? {loopbackPorts: intList(process.env.AGENTHUB_BROWSER_LOOPBACK_PORTS)} : {}),
  allowPrivateNetwork: bool(process.env.AGENTHUB_BROWSER_ALLOW_PRIVATE_NETWORK, false),
  resolveGuard: bool(process.env.AGENTHUB_BROWSER_RESOLVE_GUARD, true),
  allowedHosts: (process.env.AGENTHUB_BROWSER_ALLOWED_HOSTS || '').split(';').filter(Boolean),
  maxTasks: Number(process.env.AGENTHUB_BROWSER_MAX_TASKS || 2),
  opTimeoutMs: Number(process.env.AGENTHUB_BROWSER_OP_TIMEOUT_MS || 15000),
  navigationTimeoutMs: Number(process.env.AGENTHUB_BROWSER_NAV_TIMEOUT_MS || 30000),
  viewport: {
    width: Number(process.env.AGENTHUB_BROWSER_VIEWPORT_WIDTH || 1280),
    height: Number(process.env.AGENTHUB_BROWSER_VIEWPORT_HEIGHT || 800)
  }
});

const workspace = new BrowserWorkspace(config);
const cache = new Map(); // taskId -> { dom: {hash, rawId}, ax: {...}, placement }
const monitorCache = { at: 0, value: null };

function log(...args) {
  process.stderr.write(`[s05-bridge] ${args.join(' ')}\n`);
}

function sha256(buffer) {
  return crypto.createHash('sha256').update(buffer).digest('hex');
}

function taskOf(args) {
  return workspace.getTask(args && args.taskId);
}

function record(taskId) {
  if (!cache.has(taskId)) cache.set(taskId, { dom: null, ax: null, placement: null });
  return cache.get(taskId);
}

async function monitors() {
  if (monitorCache.value && Date.now() - monitorCache.at < 30000) return monitorCache.value;
  monitorCache.value = await probeMonitors({ override: process.env.AGENTHUB_BROWSER_MONITORS_OVERRIDE || '' });
  monitorCache.at = Date.now();
  return monitorCache.value;
}

// -- live state --------------------------------------------------------------

async function liveState(args) {
  const task = taskOf(args);
  const pages = task.context ? task.context.pages().filter((p) => !p.isClosed()) : [];
  const tabs = [];
  for (let i = 0; i < pages.length; i += 1) {
    let title = '';
    try { title = await pages[i].title(); } catch { title = ''; }
    tabs.push({
      index: i,
      url: pages[i].url(),
      title: (title || '').slice(0, 120),
      active: i === task.activeIndex,
      pageId: pages[i].__ahPageId || null
    });
  }
  let currentTitle = '';
  try { currentTitle = task.page ? await task.page.title() : ''; } catch { currentTitle = ''; }
  const state = task.stopped ? 'stopped' : task.state;
  return {
    taskId: task.taskId,
    wsId: WS_ID,
    project: PROJECT,
    state,
    paused: Boolean(task.paused),
    stopped: Boolean(task.stopped),
    headless: Boolean(task.headless),
    persistent: Boolean(task.isPersistent),
    profile: { name: PROFILE_NAME, scope: PROFILE_SCOPE, dir: path.join(config.profileRoot, PROFILE_NAME || '') },
    url: task.page && !task.page.isClosed() ? task.page.url() : null,
    title: currentTitle,
    activeIndex: task.activeIndex,
    tabs,
    tabCount: tabs.length,
    counters: { ...task.evidence.counter },
    lastDialog: task.lastDialog,
    evidenceDir: task.evidence.dir,
    placement: record(task.taskId).placement,
    startedAt: task.startedAt,
    bridge: { pid: process.pid, k06Root: K06_ROOT, home: HOME }
  };
}

// -- live frames -------------------------------------------------------------

async function captureFrame(args) {
  const task = taskOf(args);
  if (!task.page || task.page.isClosed()) {
    return { available: false, reason: 'NO_PAGE' };
  }
  const quality = Math.min(90, Math.max(30, Number(args.quality) || 68));
  const buffer = await task.page.screenshot({ type: 'jpeg', quality, timeout: 10000 });
  const hash = sha256(buffer);
  if (args.sinceHash && args.sinceHash === hash) {
    return {
      available: true, unchanged: true, hash, at: new Date().toISOString(),
      bytes: buffer.length, url: task.page.url(), width: config.viewport.width, height: config.viewport.height
    };
  }
  const stamp = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 15);
  const file = path.join(LIVE_DIR, `frame-${stamp}.jpg`);
  await fsp.writeFile(file, buffer);
  await fsp.writeFile(path.join(LIVE_DIR, 'frame.jpg'), buffer);
  // Keep the live directory bounded: newest 8 frames only.
  const frames = (await fsp.readdir(LIVE_DIR)).filter((n) => /^frame-.*\.jpg$/.test(n)).sort();
  for (const name of frames.slice(0, Math.max(0, frames.length - 8))) {
    try { await fsp.unlink(path.join(LIVE_DIR, name)); } catch { /* ignore */ }
  }
  return {
    available: true,
    unchanged: false,
    hash,
    at: new Date().toISOString(),
    path: path.join(LIVE_DIR, 'frame.jpg'),
    bytes: buffer.length,
    url: task.page.url(),
    width: config.viewport.width,
    height: config.viewport.height,
    quality
  };
}

// -- on-demand structured payloads ------------------------------------------

// K06's runOp merges per-call metadata (durationMs, taskId, ...) into the
// result. Hashing that would change on every call, so the content hash is
// computed over a stable projection; the stored payload keeps the metadata.
const VOLATILE_KEYS = ['taskId', 'durationMs', 'at', 'ts', 'attempt', 'startedAt', 'finishedAt'];

function stableProjection(payload) {
  const clone = { ...payload };
  for (const key of VOLATILE_KEYS) delete clone[key];
  return clone;
}

function contentHash(payload) {
  return sha256(Buffer.from(JSON.stringify(stableProjection(payload))));
}

function describeElements(result) {
  const elements = Array.isArray(result.elements) ? result.elements : [];
  return {
    elementCount: elements.length,
    truncated: result.truncated === true,
    roles: elements.reduce((acc, el) => {
      const role = el.role || el.tag || 'unknown';
      acc[role] = (acc[role] || 0) + 1;
      return acc;
    }, {})
  };
}

async function fetchDom(args) {
  const task = taskOf(args);
  const result = await task.dom({ maxNodes: args.maxNodes, includeOutline: args.includeOutline });
  const payload = { ...result };
  delete payload.ok;
  const text = JSON.stringify(stableProjection(payload));
  const hash = contentHash(payload);
  const slot = record(task.taskId);
  if (!args.force && slot.dom && slot.dom.hash === hash) {
    return { op: 'dom', taskId: task.taskId, unchanged: true, hash, bytes: Buffer.byteLength(text), rawId: slot.dom.rawId };
  }
  const rawId = `dom-${Date.now().toString(36)}-${hash.slice(0, 8)}`;
  const file = path.join(PAYLOAD_DIR, `${rawId}.json`);
  fs.writeFileSync(file, JSON.stringify({ op: 'dom', taskId: task.taskId, at: new Date().toISOString(), hash, payload }, null, 2), 'utf8');
  slot.dom = { hash, rawId };
  const summary = describeElements(payload);
  return {
    op: 'dom', taskId: task.taskId, unchanged: false, hash,
    bytes: Buffer.byteLength(text), rawId, file, summary,
    preview: (payload.elements || []).slice(0, 10).map((el) => ({
      ref: el.ref, role: el.role, name: el.name, text: el.text, visible: el.visible
    })),
    outlineLines: Array.isArray(payload.outline) ? payload.outline.length : 0
  };
}

async function fetchAx(args) {
  const task = taskOf(args);
  const result = await task.ax({ maxNodes: args.maxNodes });
  const payload = { ...result };
  delete payload.ok;
  const text = JSON.stringify(stableProjection(payload));
  const hash = contentHash(payload);
  const slot = record(task.taskId);
  if (!args.force && slot.ax && slot.ax.hash === hash) {
    return { op: 'ax', taskId: task.taskId, unchanged: true, hash, bytes: Buffer.byteLength(text), rawId: slot.ax.rawId };
  }
  const rawId = `ax-${Date.now().toString(36)}-${hash.slice(0, 8)}`;
  const file = path.join(PAYLOAD_DIR, `${rawId}.json`);
  fs.writeFileSync(file, JSON.stringify({ op: 'ax', taskId: task.taskId, at: new Date().toISOString(), hash, payload }, null, 2), 'utf8');
  slot.ax = { hash, rawId };
  const nodes = Array.isArray(payload.nodes) ? payload.nodes : [];
  return {
    op: 'ax', taskId: task.taskId, unchanged: false, hash,
    bytes: Buffer.byteLength(text), rawId, file,
    summary: { nodeCount: nodes.length, truncated: payload.truncated === true, url: payload.url, title: payload.title },
    preview: nodes.slice(0, 10)
  };
}

// -- display placement -------------------------------------------------------

async function placeOnMonitor(args) {
  const task = taskOf(args);
  const info = await monitors();
  const list = info.monitors || [];
  if (!list.length) throw new WorkspaceError('DISPLAY_NOT_FOUND', '没有探测到显示器');
  let monitor = list[Number(args.monitorIndex)];
  if (!monitor) {
    monitor = list.find((m) => !m.primary) || list[0];
  }
  const width = Number(args.width) || Number(process.env.S05_TASK_WINDOW_WIDTH) || 980;
  const height = Number(args.height) || Number(process.env.S05_TASK_WINDOW_HEIGHT) || 900;
  const margin = Number(args.margin) || 0;
  const work = monitor.workArea;
  const rect = {
    x: work.x + margin,
    y: work.y + margin,
    width: Math.max(480, Math.min(width, work.width - 2 * margin)),
    height: Math.max(360, Math.min(height, work.height - 2 * margin))
  };
  if (task.headless) {
    // Headless has no OS window: report the intent instead of pretending.
    return {
      taskId: task.taskId, monitorIndex: monitor.index, device: monitor.device,
      headless: true, requested: rect, bounds: null,
      placement: { monitorCount: list.length, mode: 'headless_no_window', placedOn: 'none', simulated: list.length < 2 },
      monitors: list, monitorSource: info.source
    };
  }
  const moved = await task.display({ action: 'move', x: rect.x, y: rect.y, width: rect.width, height: rect.height });
  const placement = classifyPlacement(moved.bounds, { monitors: list, source: info.source });
  const slot = record(task.taskId);
  slot.placement = {
    at: new Date().toISOString(),
    monitorIndex: monitor.index,
    device: monitor.device,
    requested: rect,
    bounds: moved.bounds,
    displayMode: placement.mode,
    placement,
    monitorSource: info.source
  };
  return {
    taskId: task.taskId, monitorIndex: monitor.index, device: monitor.device,
    requested: rect, bounds: moved.bounds, placement, monitors: list, monitorSource: info.source
  };
}

async function displayInfo(args) {
  const task = taskOf(args);
  const info = await monitors();
  if (task.headless) {
    return { taskId: task.taskId, headless: true, monitors: info.monitors, monitorSource: info.source, placement: null };
  }
  const details = await task.display({ action: 'info' });
  const placement = classifyPlacement(details.bounds, { monitors: info.monitors, source: info.source });
  const slot = record(task.taskId);
  slot.placement = {
    at: new Date().toISOString(), monitorIndex: null, device: null,
    requested: null, bounds: details.bounds,
    displayMode: placement.mode, placement, monitorSource: info.source
  };
  return {
    taskId: task.taskId, headless: false, windowId: details.windowId, bounds: details.bounds,
    screen: details.screen, monitors: info.monitors, monitorSource: info.source, placement
  };
}

// -- policy / authorization status -----------------------------------------

function readEvents(evidenceDir) {
  const file = path.join(evidenceDir, 'events.jsonl');
  try {
    const lines = fs.readFileSync(file, 'utf8').trim().split('\n').filter(Boolean);
    return lines.map((line) => { try { return JSON.parse(line); } catch { return null; } }).filter(Boolean);
  } catch { return []; }
}

function policyStatus(args) {
  const events = args && args.taskId && workspace.tasks.has(args.taskId)
    ? readEvents(workspace.tasks.get(args.taskId).evidence.dir)
    : [];
  const blocks = [];
  const visits = [];
  const downloads = [];
  const uploads = [];
  const classifier = [];
  for (const event of events) {
    if (event.type === 'policy_block') {
      blocks.push({ at: event.ts, host: event.host || '', kind: event.kind || '', reason: event.reason || '', url: event.url || '' });
    } else if (event.type === 'navigation') {
      let host = '';
      try { host = new URL(event.url).hostname; } catch { host = ''; }
      visits.push({ at: event.ts, host, url: event.url, popup: Boolean(event.popup) });
    } else if (event.type === 'download_saved') {
      downloads.push({ at: event.ts, path: event.path, bytes: event.bytes || 0, sha256: event.sha256 || null });
    } else if (event.type === 'download_event') {
      classifier.push({ at: event.ts, suggested: event.suggested, renamed: event.renamed, url: event.url });
    } else if (event.type === 'operation' && event.op === 'upload' && event.status === 'ok') {
      uploads.push({ at: event.ts, summary: event.summary || '' });
    }
  }
  const uniqueHosts = Array.from(new Set(visits.map((v) => v.host).filter(Boolean)));
  return {
    taskId: (args && args.taskId) || null,
    network: {
      policy: config.networkPolicy,
      allowLoopback: config.allowLoopback,
      loopbackPorts: config.loopbackPorts,
      allowPrivateNetwork: config.allowPrivateNetwork,
      resolveGuard: config.resolveGuard,
      allowedHosts: config.allowedHosts,
      note: config.networkPolicy === 'local_only'
        ? 'local_only：仅回环白名单端口可访问，任何公网主机在代理层直接拒绝'
        : 'sensitive_blocklist：放行公网，但金融/支付/竞猜/赛事等主机被拒绝'
    },
    domains: {
      visited: uniqueHosts,
      blocked: blocks.slice(-20),
      blockedCount: blocks.length
    },
    upload: {
      roots: config.uploadRoots,
      accepted: uploads.slice(-10),
      acceptedCount: uploads.length,
      note: '上传只接受 uploadRoots 内的真实路径，目录外与符号链接逃逸返回 PATH_NOT_AUTHORIZED'
    },
    download: { root: config.downloadRoot, saved: downloads.slice(-10), suggested: classifier.slice(-5) },
    evidenceDir: args && args.taskId && workspace.tasks.has(args.taskId) ? workspace.tasks.get(args.taskId).evidence.dir : null
  };
}

function probeHost(args) {
  const url = String((args && args.url) || '');
  let parsed;
  try { parsed = new URL(url); } catch { return { ok: false, code: 'INVALID_INPUT', message: `URL 无法解析: ${url}` }; }
  try {
    const decision = assertUrlAllowed(url, config);
    const generic = hostPolicy(parsed.hostname, config, { port: parsed.port });
    return {
      ok: true, url, host: parsed.hostname, port: parsed.port || null,
      allowed: true, reason: generic.reason || 'allowed', protocol: parsed.protocol,
      decision
    };
  } catch (err) {
    const code = err.code || ErrorCode.POLICY_BLOCKED;
    return {
      ok: true, url, host: parsed.hostname, port: parsed.port || null,
      allowed: false, code, reason: err.message
    };
  }
}

// -- dispatch ----------------------------------------------------------------

const handlers = {
  health: async () => ({
    ok: true,
    bridge: {
      pid: process.pid, node: process.version, wsId: WS_ID, project: PROJECT,
      profileName: PROFILE_NAME, profileScope: PROFILE_SCOPE, k06Root: K06_ROOT,
      home: HOME, headlessDefault: HEADLESS_DEFAULT, startedAt: new Date().toISOString()
    },
    k06: workspace.health(),
    monitors: await monitors(),
    policy: policyStatus({})
  }),
  open: async (args) => {
    const result = await workspace.open({
      taskId: args.taskId,
      url: args.url,
      headless: args.headless,
      profile: PROFILE_NAME || args.profile,
      viewport: args.viewport,
      dialogPolicy: args.dialogPolicy,
      timeoutMs: args.timeoutMs
    });
    record(args.taskId);
    return result;
  },
  state: async (args) => liveState(args),
  frame: async (args) => captureFrame(args),
  dom: async (args) => fetchDom(args),
  ax: async (args) => fetchAx(args),
  screenshot: async (args) => taskOf(args).screenshot(args),
  navigate: async (args) => taskOf(args).goto(args.url, { waitUntil: args.waitUntil, timeoutMs: args.timeoutMs }),
  click: async (args) => taskOf(args).click({ ref: args.ref, selector: args.selector, text: args.text }, args),
  // `text` is the value to type, not a way to locate the field; only fall back
  // to a text locator when no ref/selector was given.
  type: async (args) => {
    const target = (args.ref || args.selector)
      ? { ref: args.ref || undefined, selector: args.selector || undefined }
      : { text: args.text };
    return taskOf(args).type(target,
      { text: args.text, clear: args.clear, pressEnter: args.pressEnter, delay: args.delay, timeoutMs: args.timeoutMs });
  },
  press: async (args) => taskOf(args).press(args),
  scroll: async (args) => taskOf(args).scroll({ deltaY: args.deltaY, ref: args.ref, selector: args.selector, text: args.text }),
  wait: async (args) => taskOf(args).wait(args),
  tabs: async (args) => taskOf(args).tabs(args),
  download: async (args) => taskOf(args).download({ ref: args.ref, selector: args.selector, text: args.text },
    { saveAs: args.saveAs, timeoutMs: args.timeoutMs }),
  upload: async (args) => taskOf(args).upload({ ref: args.ref, selector: args.selector, text: args.text },
    { paths: args.paths }),
  pause: async (args) => taskOf(args).pause(),
  resume: async (args) => taskOf(args).resume(),
  cancel: async (args) => {
    const task = taskOf(args);
    const result = await task.stop('cancelled');
    const slot = record(task.taskId);
    slot.placement = slot.placement || null;
    return result;
  },
  close: async (args) => workspace.close(args.taskId),
  evidence: async (args) => workspace.evidence(args.taskId, args),
  place: async (args) => placeOnMonitor(args),
  display: async (args) => displayInfo(args),
  policy: async (args) => policyStatus(args),
  probeHost: async (args) => probeHost(args),
  monitors: async () => monitors(),
  shutdown: async () => {
    await workspace.shutdown();
    return { ok: true, state: 'shutdown' };
  }
};

async function handle(message) {
  const op = message.op;
  const handler = handlers[op];
  if (!handler) {
    throw new WorkspaceError(ErrorCode.INVALID_INPUT, `未知操作: ${op}`);
  }
  const result = await handler(message.args || {});
  return result;
}

function send(payload) {
  process.stdout.write(JSON.stringify(payload) + '\n');
}

let queue = Promise.resolve();

function enqueue(message) {
  queue = queue.then(async () => {
    const id = message.id;
    try {
      const result = await handle(message);
      send({ id, ok: true, result });
      if (message.op === 'shutdown') {
        setTimeout(() => process.exit(0), 80);
      }
    } catch (err) {
      const isWorkspace = err instanceof WorkspaceError;
      const code = isWorkspace ? err.code : (err && err.code) || ErrorCode.INTERNAL;
      const payload = {
        id, ok: false,
        error: {
          code,
          message: err && err.message ? err.message : String(err),
          retriable: Boolean(err && err.retriable),
          hint: err && err.hint ? err.hint : null,
          details: err && err.details ? err.details : null
        }
      };
      send(payload);
      log(`op ${message.op} failed: ${payload.error.code} ${payload.error.message}`);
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
    send({ id: null, ok: false, error: { code: 'PARSE_ERROR', message: 'invalid JSON request' } });
    return;
  }
  enqueue(message);
});
rl.on('close', () => {
  queue.finally(async () => { await workspace.shutdown(); process.exit(0); });
});

process.on('uncaughtException', (err) => {
  log(`uncaught: ${err && err.stack ? err.stack : err}`);
});
process.on('unhandledRejection', (err) => {
  log(`unhandledRejection: ${err && err.stack ? err.stack : err}`);
});
process.stdout.on('error', (err) => {
  if (err.code === 'EPIPE') process.exit(0);
});

send({ id: 0, ok: true, result: { ready: true, pid: process.pid, wsId: WS_ID } });
log(`bridge ready ws=${WS_ID} k06=${K06_ROOT} home=${HOME} policy=${config.networkPolicy}`);
