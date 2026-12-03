// Deny-by-default forward proxy for the task browser. Playwright request
// routing does not see HTTP redirect hops, so a redirect could otherwise
// escape the host policy between the initial request and the committed page.
// This proxy evaluates every absolute-form request and CONNECT tunnel, which
// closes that redirect gap for both main frames and sub-resources.
import http from 'node:http';
import net from 'node:net';
import dns from 'node:dns/promises';
import { hostPolicy, isLoopbackHost, isPrivateHost } from './policy.mjs';

function parseTarget(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    if (!['http:', 'https:', 'ws:', 'wss:'].includes(parsed.protocol)) return null;
    return parsed;
  } catch {
    return null;
  }
}

export class PolicyProxy {
  constructor(config, { onBlock } = {}) {
    this.config = config;
    this.onBlock = onBlock || (() => {});
    this.server = null;
    this.port = null;
    this.tunnels = new Set();
  }

  async start() {
    if (this.server) return this.port;
    this.server = http.createServer((req, res) => this.handleHttp(req, res));
    this.server.on('connect', (req, socket) => this.handleConnect(req, socket));
    await new Promise((resolve, reject) => {
      this.server.once('error', reject);
      this.server.listen(0, '127.0.0.1', () => resolve());
    });
    this.port = this.server.address().port;
    return this.port;
  }

  async decide(host, port) {
    const decision = hostPolicy(host, this.config, { port });
    if (!decision.allowed) return decision;
    if (this.config.resolveGuard && !isLoopbackHost(host)) {
      try {
        const result = await dns.lookup(host, { family: 0 });
        if (isPrivateHost(result.address)) {
          return { allowed: false, reason: `host resolves to private address ${result.address}` };
        }
      } catch (err) {
        return { allowed: false, reason: `dns resolution failed: ${err.code || err.message}` };
      }
    }
    return decision;
  }

  async handleHttp(req, res) {
    const target = parseTarget(req.url);
    if (!target) {
      res.writeHead(400, { 'Content-Type': 'text/plain' }).end('absolute-form URL required');
      return;
    }
    const decision = await this.decide(target.hostname, target.port || (target.protocol === 'https:' ? 443 : 80));
    if (!decision.allowed) {
      this.onBlock({ kind: 'proxy:http', host: target.hostname, url: target.toString(), reason: decision.reason });
      res.writeHead(403, { 'Content-Type': 'text/plain' }).end(`policy blocked: ${decision.reason}`);
      return;
    }

    const headers = { ...req.headers };
    delete headers['proxy-connection'];
    headers.host = target.host;

    if (req.headers.upgrade) {
      this.tunnelUpgrade(req, res, target, headers);
      return;
    }

    const upstream = http.request({
      hostname: target.hostname,
      port: target.port || 80,
      path: target.pathname + target.search,
      method: req.method,
      headers,
      agent: false
    }, (upstreamRes) => {
      res.writeHead(upstreamRes.statusCode || 502, upstreamRes.headers);
      upstreamRes.pipe(res);
    });
    upstream.on('error', (err) => {
      if (!res.headersSent) res.writeHead(502, { 'Content-Type': 'text/plain' });
      res.end(`proxy error: ${err.code || err.message}`);
    });
    req.pipe(upstream);
  }

  tunnelUpgrade(req, res, target, headers) {
    const upstream = net.connect(Number(target.port || 80), target.hostname, () => {
      const path = target.pathname + target.search;
      upstream.write(`${req.method} ${path} HTTP/1.1\r\n`);
      for (const [key, value] of Object.entries(headers)) {
        if (Array.isArray(value)) for (const item of value) upstream.write(`${key}: ${item}\r\n`);
        else if (value !== undefined) upstream.write(`${key}: ${value}\r\n`);
      }
      upstream.write('\r\n');
      req.pipe(upstream);
      upstream.pipe(res);
    });
    this.tunnels.add(upstream);
    this.tunnels.add(upstream);
    res.on('close', () => this.tunnels.delete(upstream));
    upstream.on('error', () => {
      if (!res.headersSent) res.writeHead(502, { 'Content-Type': 'text/plain' });
      res.end('proxy error');
    });
  }

  async handleConnect(req, socket) {
    const raw = String(req.url || '');
    const index = raw.lastIndexOf(':');
    const host = index > 0 ? raw.slice(0, index) : raw;
    const port = index > 0 ? Number(raw.slice(index + 1)) : 443;
    const decision = await this.decide(host, String(port));
    if (!decision.allowed) {
      this.onBlock({ kind: 'proxy:connect', host, url: `CONNECT ${raw}`, reason: decision.reason });
      try { socket.end('HTTP/1.1 403 Forbidden\r\n\r\n'); } catch { /* ignore */ }
      return;
    }
    const upstream = net.connect(port, host, () => {
      socket.write('HTTP/1.1 200 Connection Established\r\n\r\n');
      upstream.pipe(socket);
      socket.pipe(upstream);
    });
    this.tunnels.add(upstream);
    this.tunnels.add(socket);
    const cleanup = () => { this.tunnels.delete(upstream); this.tunnels.delete(socket); };
    socket.on('close', cleanup);
    upstream.on('close', cleanup);
    upstream.on('error', () => {
      try { socket.end('HTTP/1.1 502 Bad Gateway\r\n\r\n'); } catch { /* ignore */ }
    });
    socket.on('error', () => { try { upstream.destroy(); } catch { /* ignore */ } });
  }

  async close() {
    if (!this.server) return;
    const server = this.server;
    this.server = null;
    this.port = null;
    if (typeof server.closeAllConnections === 'function') server.closeAllConnections();
    for (const socket of this.tunnels) {
      try { socket.destroy(); } catch { /* ignore */ }
    }
    this.tunnels.clear();
    await new Promise((resolve) => server.close(resolve));
  }
}
