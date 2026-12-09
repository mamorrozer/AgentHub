import path from 'node:path';
import crypto from 'node:crypto';
import http from 'node:http';
import { fileURLToPath } from 'node:url';
import { err, sameConstant, SERVER_NAME, SERVER_VERSION, SUPPORTED_VERSIONS, META_VERSION, LEGACY_VERSIONS } from './util.mjs';
import { PolicyStore } from './policy.mjs';
import { AuditLog } from './audit.mjs';
import { dispatch, makeContext } from './mcp.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));

export function localHost(host) {
  return typeof host === 'string' && /^(localhost|127\.0\.0\.1)(:\d{1,5})?$/i.test(host);
}

function parseJson(line) {
  try { return JSON.parse(line); }
  catch { return { jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } }; }
}

function isModernRequest(request) {
  return Boolean(request?.params?._meta?.[META_VERSION]);
}

export async function runStdio(options) {
  const ctx = makeContext({ ...options, transport: 'stdio', activeCount: () => 1 });
  let buffer = '';
  let legacyInitialized = false;
  for await (const chunk of process.stdin) {
    buffer += chunk.toString('utf8');
    if (Buffer.byteLength(buffer) > 1_000_000) {
      process.stderr.write('E_TOO_LARGE: stdio request line exceeded limit\n');
      buffer = '';
      continue;
    }
    let pos;
    while ((pos = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, pos).replace(/\r$/, '');
      buffer = buffer.slice(pos + 1);
      if (!line.trim()) continue;
      const request = parseJson(line);
      let result = request;
      if (!request.error) {
        if (!isModernRequest(request) && request.method !== 'initialize' && !legacyInitialized) {
          result = { jsonrpc: '2.0', id: request.id ?? null, error: { code: -32002, message: 'Server not initialized' } };
        } else {
          result = await dispatch(request, ctx);
          if (request.method === 'initialize') legacyInitialized = Boolean(result?.result?.protocolVersion);
        }
      }
      if (result) process.stdout.write(JSON.stringify(result) + '\n');
    }
  }
}

async function readRequestBody(req, maxBytes) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > maxBytes) throw err('E_TOO_LARGE', 'HTTP request body exceeds limit.');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString('utf8');
}

export async function startHttpServer(options) {
  const token = options.token ?? process.env.AH_LB_HTTP_TOKEN;
  if (typeof token !== 'string' || token.length < 32) throw err('E_HTTP_AUTH_CONFIG', 'Set AH_LB_HTTP_TOKEN to a random value of at least 32 characters before starting HTTP.');
  const ctx = makeContext({ ...options, transport: 'http' });
  let active = 0;
  const sessions = new Map();
  const sessionTtlMs = options.sessionTtlMs ?? 30 * 60 * 1000;
  const server = http.createServer(async (req, res) => {
    active++;
    const now = Date.now();
    for (const [sid, session] of sessions) if (now - session.lastUsed >= sessionTtlMs) sessions.delete(sid);
    try {
      if (active > 12) { res.writeHead(429).end(); return; }
      if (req.url !== '/mcp') { res.writeHead(404).end(); return; }
      if (req.method === 'DELETE') {
        if (!sameConstant(req.headers.authorization, `Bearer ${token}`)) { res.writeHead(401, { 'WWW-Authenticate': 'Bearer' }).end(); return; }
        if (!localHost(req.headers.host)) { res.writeHead(403).end(); return; }
        const sid = req.headers['mcp-session-id'];
        if (typeof sid !== 'string' || !sessions.delete(sid)) { res.writeHead(404).end(); return; }
        res.writeHead(204).end(); return;
      }
      if (req.method !== 'POST') { res.writeHead(405, { Allow: 'POST, DELETE' }).end(); return; }
      if (!sameConstant(req.headers.authorization, `Bearer ${token}`)) { res.writeHead(401, { 'WWW-Authenticate': 'Bearer' }).end(); return; }
      if (!localHost(req.headers.host)) { res.writeHead(403).end(); return; }
      if (req.headers.origin) {
        let origin;
        try { origin = new URL(req.headers.origin); } catch { res.writeHead(403).end(); return; }
        if (!['http:', 'https:'].includes(origin.protocol) || !['localhost', '127.0.0.1'].includes(origin.hostname) || origin.pathname !== '/' || origin.search || origin.hash || origin.username || origin.password) { res.writeHead(403).end(); return; }
      }
      if (!String(req.headers['content-type'] || '').toLowerCase().includes('application/json')) { res.writeHead(415).end(); return; }
      const body = await readRequestBody(req, 1_000_000);
      const request = parseJson(body);
      if (request.error) { res.writeHead(400, { 'Content-Type': 'application/json' }).end(JSON.stringify(request)); return; }
      const modern = isModernRequest(request);
      const bodyVersion = modern ? request.params?._meta?.[META_VERSION] : request.params?.protocolVersion;
      const headerVersion = req.headers['mcp-protocol-version'];
      if (modern) {
        if (!SUPPORTED_VERSIONS.includes(bodyVersion)) { res.writeHead(400, { 'Content-Type': 'application/json' }).end(JSON.stringify({ jsonrpc: '2.0', id: request.id, error: { code: -32022, message: 'Unsupported protocol version', data: { supported: SUPPORTED_VERSIONS, requested: bodyVersion } } })); return; }
        if (headerVersion !== bodyVersion || req.headers['mcp-method'] !== request.method) { res.writeHead(400).end(); return; }
        const accept = String(req.headers.accept || '');
        if (!accept.includes('application/json') || !accept.includes('text/event-stream')) { res.writeHead(400).end(); return; }
        if (request.method === 'tools/call' && req.headers['mcp-name'] !== request.params?.name) { res.writeHead(400).end(); return; }
      } else if (request.method === 'initialize') {
        if (headerVersion && !SUPPORTED_VERSIONS.includes(headerVersion)) { res.writeHead(400).end(); return; }
        if (!LEGACY_VERSIONS.includes(bodyVersion)) { res.writeHead(400, { 'Content-Type': 'application/json' }).end(JSON.stringify({ jsonrpc: '2.0', id: request.id, error: { code: -32022, message: 'Unsupported protocol version', data: { supported: LEGACY_VERSIONS, requested: bodyVersion } } })); return; }
        if (sessions.size >= 100) { res.writeHead(503).end(); return; }
      } else {
        const sid = req.headers['mcp-session-id'];
        const session = typeof sid === 'string' ? sessions.get(sid) : undefined;
        if (!session) { res.writeHead(404).end(); return; }
        session.lastUsed = now;
        if (headerVersion && headerVersion !== session.version) { res.writeHead(400).end(); return; }
      }
      const result = await dispatch(request, ctx);
      if (!result) { res.writeHead(202).end(); return; }
      const json = JSON.stringify(result);
      const headers = { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' };
      if (!modern && request.method === 'initialize' && !result.error) {
        const sid = crypto.randomBytes(24).toString('hex');
        sessions.set(sid, { version: bodyVersion, createdAt: now, lastUsed: now });
        headers['Mcp-Session-Id'] = sid;
      }
      res.writeHead(200, headers).end(json);
    } catch (e) {
      const status = e.code === 'E_TOO_LARGE' ? 413 : 400;
      if (!res.headersSent) res.writeHead(status, { 'Content-Type': 'application/json' }).end(JSON.stringify({ jsonrpc: '2.0', id: null, error: { code: -32600, message: e.code || 'E_HTTP', data: e.message } }));
      else res.destroy();
    } finally { active--; }
  });
  const activeCount = () => active;
  ctx.activeCount = activeCount;
  const host = options.host || '127.0.0.1';
  if (host !== '127.0.0.1') throw err('E_HTTP_BIND', 'HTTP must bind exactly to 127.0.0.1.');
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(options.port ?? 8767, host, resolve);
  });
  return server;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const mode = process.argv[2] || 'stdio';
  const configPath = process.env.AH_LB_CONFIG || process.env.AH_LB_POLICY || path.resolve(here, '../config/projects.json');
  const auditPath = process.env.AH_LB_AUDIT || path.resolve(here, '../var/audit.jsonl');
  const indexDir = process.env.AH_LB_INDEX_DIR || path.resolve(here, '../var/index');
  const store = new PolicyStore({ configPath, auditPath, indexDir });
  const audit = new AuditLog(auditPath, Number(process.env.AH_LB_AUDIT_MAX || 1_000_000));
  const common = { store, indexDir, audit, env: process.env };
  if (mode === 'stdio') {
    runStdio(common).catch(e => { process.stderr.write(`${e.code || 'E_START'}: ${e.message}\n`); process.exitCode = 1; });
  } else if (mode === 'http') {
    const port = process.env.AH_LB_PORT ? Number(process.env.AH_LB_PORT) : 8767;
    startHttpServer({ ...common, port }).then(server => {
      process.stderr.write(`${SERVER_NAME} ${SERVER_VERSION} listening at http://${server.address().address}:${server.address().port}/mcp\n`);
    }).catch(e => { process.stderr.write(`${e.code || 'E_START'}: ${e.message}\n`); process.exitCode = 1; });
  } else {
    process.stderr.write('Usage: node src/server.mjs [stdio|http]\n');
    process.exitCode = 2;
  }
}
