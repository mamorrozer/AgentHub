// Minimal synthetic website used by tests and the offline demo.
// Everything is local; no real competition / finance / payment sites.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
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

export function createSiteServer() {
  const state = {
    flakyHits: 0,
    uploads: [],
    formSubmissions: []
  };

  const server = http.createServer(async (req, res) => {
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
      const errors = [];
      if (!json.name || String(json.name).trim().length < 2) errors.push('name');
      if (!json.email || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(String(json.email))) errors.push('email');
      if (!json.agree) errors.push('agree');
      if (errors.length) {
        send(422, JSON.stringify({ ok: false, errors }), { 'Content-Type': 'application/json' });
        return;
      }
      state.formSubmissions.push({ name: json.name, email: json.email, plan: json.plan || '' });
      send(200, JSON.stringify({ ok: true, id: `AH-${state.formSubmissions.length}` }), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/api/flaky') {
      state.flakyHits += 1;
      if (state.flakyHits % 2 === 1) {
        send(500, JSON.stringify({ ok: false, attempt: state.flakyHits }), { 'Content-Type': 'application/json' });
      } else {
        send(200, JSON.stringify({ ok: true, attempt: state.flakyHits }), { 'Content-Type': 'application/json' });
      }
      return;
    }

    if (url.pathname === '/api/slow') {
      const ms = Math.min(8000, Math.max(10, Number(url.searchParams.get('ms')) || 3000));
      await new Promise((resolve) => setTimeout(resolve, ms));
      send(200, JSON.stringify({ ok: true, slept: ms }), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/download/invoice.txt') {
      const content = 'AgentHub Browser Workspace\ninvoice: K06-DEMO\namount: 0.00\n';
      send(200, content, {
        'Content-Type': 'text/plain; charset=utf-8',
        'Content-Disposition': 'attachment; filename="invoice-K06.txt"'
      });
      return;
    }

    if (url.pathname === '/api/upload' && req.method === 'POST') {
      let body = '';
      for await (const chunk of req) body += chunk;
      const filenameMatch = body.match(/filename="([^"]+)"/);
      const filename = filenameMatch ? filenameMatch[1] : 'unknown.bin';
      state.uploads.push({ filename, bytes: body.length, at: new Date().toISOString() });
      send(200, JSON.stringify({ ok: true, filename, bytes: body.length }), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/api/reset') {
      state.flakyHits = 0;
      state.uploads.length = 0;
      state.formSubmissions.length = 0;
      send(200, JSON.stringify({ ok: true }), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/api/state') {
      send(200, JSON.stringify(state), { 'Content-Type': 'application/json' });
      return;
    }

    if (req.method !== 'GET' && req.method !== 'HEAD') {
      send(405, 'method not allowed');
      return;
    }

    const relative = url.pathname === '/' ? '/index.html' : url.pathname;
    const safePath = path.normalize(relative).replace(/^(\.\.[/\\])+/, '');
    const filePath = path.join(publicDir, safePath);
    if (!filePath.startsWith(publicDir)) {
      send(403, 'forbidden');
      return;
    }
    try {
      const data = fs.readFileSync(filePath);
      send(200, data, { 'Content-Type': MIME[path.extname(filePath)] || 'application/octet-stream' });
    } catch {
      send(404, 'not found');
    }
  });

  return {
    server,
    state,
    async listen(port = 0, host = '127.0.0.1') {
      await new Promise((resolve) => server.listen(port, host, resolve));
      return `http://${host}:${server.address().port}`;
    },
    async close() {
      await new Promise((resolve) => server.close(resolve));
    }
  };
}

if (import.meta.url === `file://${process.argv[1].replace(/\\/g, '/')}` || process.argv[1].endsWith('server.mjs')) {
  const site = createSiteServer();
  const base = await site.listen(Number(process.env.PORT) || 0);
  console.log(`synthetic site: ${base}`);
}
