// S05 synthetic site: localhost only. No external host is contacted by any
// page here; the only public URL that appears is a deliberately blocked link
// used to demonstrate the network gate.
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
  '.svg': 'image/svg+xml',
  '.csv': 'text/csv; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.json': 'application/json; charset=utf-8'
};

export function createSiteServer() {
  const state = { formSubmissions: [], uploads: [], downloads: 0, clicks: 0, startedAt: new Date().toISOString() };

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
      state.formSubmissions.push({
        name: String(json.name).trim(), email: String(json.email).trim(),
        plan: String(json.plan || ''), note: String(json.note || '').slice(0, 200), at: new Date().toISOString()
      });
      send(200, JSON.stringify({ ok: true, id: `S05-${state.formSubmissions.length}` }),
        { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/api/upload' && req.method === 'POST') {
      let body = '';
      for await (const chunk of req) body += chunk;
      const match = body.match(/filename="([^"]+)"/);
      const filename = match ? match[1] : 'unknown.bin';
      state.uploads.push({ filename, bytes: body.length, at: new Date().toISOString() });
      send(200, JSON.stringify({ ok: true, filename, bytes: body.length }),
        { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/api/click') {
      state.clicks += 1;
      send(200, JSON.stringify({ ok: true, clicks: state.clicks }), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/download/report.csv') {
      state.downloads += 1;
      const rows = [
        'suite,case,result,ms',
        'form,fill_and_submit,PASS,412',
        'tabs,switch_tab,PASS,188',
        'download,save_report,PASS,240',
        'upload,authorized_file,PASS,196'
      ].join('\n') + '\n';
      send(200, rows, {
        'Content-Type': 'text/csv; charset=utf-8',
        'Content-Disposition': 'attachment; filename="s05-test-report.csv"'
      });
      return;
    }

    if (url.pathname === '/download/invoice.txt') {
      send(200, 'AgentHub Browser Workspace\nworkspace: S05\namount: 0.00\n', {
        'Content-Type': 'text/plain; charset=utf-8',
        'Content-Disposition': 'attachment; filename="s05-invoice.txt"'
      });
      return;
    }

    if (url.pathname === '/api/state') {
      send(200, JSON.stringify(state), { 'Content-Type': 'application/json' });
      return;
    }

    if (url.pathname === '/api/reset') {
      state.formSubmissions.length = 0;
      state.uploads.length = 0;
      state.clicks = 0;
      send(200, JSON.stringify({ ok: true }), { 'Content-Type': 'application/json' });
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
      send(200, fs.readFileSync(filePath), { 'Content-Type': MIME[path.extname(filePath)] || 'application/octet-stream' });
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

if (process.argv[1] && process.argv[1].replace(/\\/g, '/').endsWith('fixtures/site/server.mjs')) {
  const site = createSiteServer();
  const base = await site.listen(Number(process.env.S05_SITE_PORT) || 8899);
  console.log(`s05 synthetic site: ${base}`);
}
