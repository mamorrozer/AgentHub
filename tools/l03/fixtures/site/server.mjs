// L03 synthetic site. Local-only, no real third-party hosts, no accounts.
// It exists to exercise redirect, sub-resource, popup, WebSocket, download and
// upload controls with deterministic responses.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const publicDir = path.join(here, 'public');

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.png': 'image/png',
  '.txt': 'text/plain; charset=utf-8'
};

const PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  'base64'
);

function wsAccept(key) {
  return crypto.createHash('sha1').update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64');
}

function decodeFrames(buffer, onText) {
  let offset = 0;
  while (offset + 2 <= buffer.length) {
    const b1 = buffer[offset];
    const b2 = buffer[offset + 1];
    const opcode = b1 & 0x0f;
    let len = b2 & 0x7f;
    let pos = offset + 2;
    if (len === 126) { len = buffer.readUInt16BE(pos); pos += 2; }
    else if (len === 127) { len = Number(buffer.readBigUInt64BE(pos)); pos += 8; }
    const masked = (b2 & 0x80) !== 0;
    const mask = masked ? buffer.slice(pos, pos + 4) : null;
    if (masked) pos += 4;
    if (pos + len > buffer.length) break;
    const payload = Buffer.from(buffer.slice(pos, pos + len));
    if (masked) for (let i = 0; i < payload.length; i += 1) payload[i] ^= mask[i % 4];
    if (opcode === 0x1) onText(payload.toString('utf8'));
    if (opcode === 0x8) return { closed: true };
    offset = pos + len;
  }
  return { closed: false };
}

function encodeText(text) {
  const payload = Buffer.from(text, 'utf8');
  if (payload.length < 126) {
    return Buffer.concat([Buffer.from([0x81, payload.length]), payload]);
  }
  if (payload.length < 65536) {
    const head = Buffer.from([0x81, 126, 0, 0]);
    head.writeUInt16BE(payload.length, 2);
    return Buffer.concat([head, payload]);
  }
  const head = Buffer.from([0x81, 127, 0, 0, 0, 0, 0, 0]);
  head.writeBigUInt64BE(BigInt(payload.length), 2);
  return Buffer.concat([head, payload]);
}

export function createSiteServer() {
  const state = {
    formSubmissions: [],
    uploads: [],
    flakyHits: 0,
    wsMessages: []
  };
  const wsSockets = new Set();

  const server = http.createServer(async (req, res) => {
    req.on('error', () => res.destroy());
    res.on('error', () => req.destroy());
    const url = new URL(req.url, 'http://127.0.0.1');
    const send = (status, body, headers = {}) => {
      res.writeHead(status, { 'Cache-Control': 'no-store', ...headers });
      res.end(body);
    };

    if (url.pathname === '/api/form' && req.method === 'POST') {
      let body = '';
      for await (const chunk of req) body += chunk;
      let json = {};
      try { json = JSON.parse(body || '{}'); } catch { json = {}; }
      if (!json.name || String(json.name).trim().length < 2) {
        send(422, JSON.stringify({ ok: false, errors: ['name'] }), { 'Content-Type': 'application/json' });
        return;
      }
      state.formSubmissions.push({ name: json.name, plan: json.plan || '' });
      send(200, JSON.stringify({ ok: true, id: `L03-${state.formSubmissions.length}` }), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/api/redirect') {
      const to = url.searchParams.get('to') || '/index.html';
      send(302, '', { Location: to });
      return;
    }

    if (url.pathname === '/api/download') {
      const name = url.searchParams.get('name') || 'invoice.txt';
      const content = `L03 synthetic download\nname: ${name}\namount: 0.00\n`;
      send(200, content, {
        'Content-Type': 'text/plain; charset=utf-8',
        'Content-Disposition': `attachment; filename="${String(name).replace(/["\r\n]/g, '_')}"`
      });
      return;
    }

    if (url.pathname === '/api/flaky') {
      state.flakyHits += 1;
      if (state.flakyHits % 2 === 1) send(500, 'flaky', { 'Content-Type': 'text/plain' });
      else send(200, 'ok', { 'Content-Type': 'text/plain' });
      return;
    }

    if (url.pathname === '/api/slow') {
      const ms = Math.min(8000, Math.max(10, Number(url.searchParams.get('ms')) || 3000));
      await new Promise((resolve) => setTimeout(resolve, ms));
      send(200, JSON.stringify({ ok: true, slept: ms }), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/api/upload' && req.method === 'POST') {
      let body = '';
      for await (const chunk of req) body += chunk;
      const match = body.match(/filename="([^"]+)"/);
      const filename = match ? match[1] : 'unknown.bin';
      state.uploads.push({ filename });
      send(200, `上传成功：${filename}`, { 'Content-Type': 'text/plain; charset=utf-8' });
      return;
    }

    if (url.pathname === '/api/ws-messages') {
      send(200, JSON.stringify({ ok: true, messages: state.wsMessages }), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/pixel.png' || url.pathname === '/bad-pixel.png') {
      send(200, PNG, { 'Content-Type': 'image/png' });
      return;
    }

    if (url.pathname === '/api/reset') {
      state.flakyHits = 0;
      state.formSubmissions.length = 0;
      state.uploads.length = 0;
      state.wsMessages.length = 0;
      send(200, 'reset');
      return;
    }

    const file = path.join(publicDir, url.pathname === '/' ? 'index.html' : url.pathname);
    if (!file.startsWith(publicDir)) { send(403, 'no'); return; }
    try {
      const data = fs.readFileSync(file);
      send(200, data, { 'Content-Type': MIME[path.extname(file)] || 'application/octet-stream' });
    } catch {
      send(404, 'not found');
    }
  });

  server.on('clientError', (_err, socket) => socket.destroy());
  server.on('upgrade', (req, socket) => {
    socket.on('error', () => socket.destroy());
    if (!req.url.startsWith('/ws') || !req.headers['sec-websocket-key']) {
      socket.destroy();
      return;
    }
    socket.write([
      'HTTP/1.1 101 Switching Protocols',
      'Upgrade: websocket',
      'Connection: Upgrade',
      `Sec-WebSocket-Accept: ${wsAccept(req.headers['sec-websocket-key'])}`,
      '', ''
    ].join('\r\n'));
    wsSockets.add(socket);
    socket.on('close', () => wsSockets.delete(socket));
    let buffer = Buffer.alloc(0);
    socket.on('data', (chunk) => {
      buffer = Buffer.concat([buffer, chunk]);
      decodeFrames(buffer, (text) => {
        state.wsMessages.push(text);
        socket.write(encodeText(`echo:${text}`));
      });
    });
    socket.on('error', () => {});
  });

  return {
    state,
    async listen(port = 0) {
      await new Promise((resolve) => server.listen(port, '127.0.0.1', resolve));
      const address = server.address();
      return `http://127.0.0.1:${address.port}`;
    },
    get port() { return server.address()?.port; },
    async close() {
      for (const socket of wsSockets) { try { socket.destroy(); } catch { /* ignore */ } }
      wsSockets.clear();
      if (typeof server.closeAllConnections === 'function') server.closeAllConnections();
      await new Promise((resolve) => server.close(resolve));
    }
  };
}

if (process.argv[1] && process.argv[1].endsWith('server.mjs')) {
  const site = createSiteServer();
  const base = await site.listen(Number(process.env.L03_SITE_PORT || 0));
  process.stdout.write(`${base}\n`);
  process.on('SIGTERM', () => site.close().then(() => process.exit(0)));
}
