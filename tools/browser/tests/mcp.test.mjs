// MCP interface integration test: real stdio server, real browser, local site.
import test, { after, before } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createSiteServer } from '../fixtures/site/server.mjs';
import { McpClient, parseToolResult } from './helpers/mcp-client.mjs';

let site;
let base;
let client;
let home;

before(async () => {
  site = createSiteServer();
  base = await site.listen(0);
  home = fs.mkdtempSync(path.join(os.tmpdir(), 'ahbw-mcp-'));
  client = new McpClient({
    AGENTHUB_BROWSER_HOME: home,
    AGENTHUB_BROWSER_NETWORK_POLICY: 'local_only',
    AGENTHUB_BROWSER_LOOPBACK_PORTS: String(new URL(base).port),
    AGENTHUB_BROWSER_HEADLESS: '1'
  });
  const init = await client.initialize();
  assert.equal(init.serverInfo.name, 'agenthub-browser-workspace');
  assert.ok(init.capabilities.tools);
});

after(async () => {
  try {
    if (client) await client.close();
  } finally {
    try {
      if (site) {
        site.server.closeAllConnections();
        await site.close();
      }
    } finally {
      if (home) fs.rmSync(home, { recursive: true, force: true });
    }
  }
});

test('MCP: handshake, tool list, open/dom/type/screenshot/policy/close', async (t) => {
  const listed = await client.listTools();
  assert.equal(listed.tools.length, 21, `expected 21 tools, got ${listed.tools.length}`);
  const names = listed.tools.map((tool) => tool.name);
  for (const required of ['browser_open', 'browser_dom', 'browser_click', 'browser_type', 'browser_screenshot', 'browser_download', 'browser_upload', 'browser_pause', 'browser_stop', 'browser_evidence', 'browser_display']) {
    assert.ok(names.includes(required), `missing tool ${required}`);
  }

  const health = parseToolResult(await client.callTool('browser_health'));
  assert.equal(health.ok, true);
  assert.equal(health.config.networkPolicy, 'local_only');
  assert.match(health.playwrightCore, /^1\.64/);

  const opened = parseToolResult(await client.callTool('browser_open', {
    taskId: 'mcp-1',
    url: base + '/form.html'
  }));
  assert.equal(opened.ok, true);
  assert.equal(opened.state, 'active');
  assert.match(opened.url, /form\.html$/);

  const dom = parseToolResult(await client.callTool('browser_dom', { taskId: 'mcp-1', maxNodes: 100 }));
  assert.equal(dom.ok, true);
  const nameRef = dom.elements.find((e) => e.name === '姓名').ref;

  const typed = parseToolResult(await client.callTool('browser_type', {
    taskId: 'mcp-1',
    ref: nameRef,
    text: '李四'
  }));
  assert.equal(typed.value, '李四');

  const shot = await client.callTool('browser_screenshot', { taskId: 'mcp-1', inline: true, label: 'mcp' });
  const shotJson = parseToolResult(shot);
  assert.equal(shotJson.ok, true);
  assert.ok(fs.statSync(shotJson.path).size > 0);
  const image = shot.content.find((c) => c.type === 'image');
  assert.ok(image, 'inline screenshot must include image content');
  assert.ok(image.data.length > 1000);

  const ax = parseToolResult(await client.callTool('browser_ax', { taskId: 'mcp-1', maxNodes: 200 }));
  assert.equal(ax.ok, true);
  assert.ok(ax.nodes.length > 0);

  const blocked = await client.callTool('browser_navigate', { taskId: 'mcp-1', url: 'https://www.alipay.com/' });
  assert.equal(blocked.isError, true);
  assert.equal(parseToolResult(blocked).error.code, 'POLICY_BLOCKED');

  const unknown = await client.callTool('browser_dom', { taskId: 'mcp-1', bogus: true });
  assert.equal(unknown.isError, true);
  assert.equal(parseToolResult(unknown).error.code, 'INVALID_INPUT');

  const evidence = parseToolResult(await client.callTool('browser_evidence', {
    taskId: 'mcp-1',
    includeEvents: true,
    limit: 5
  }));
  assert.ok(evidence.files.some((f) => f.path.endsWith('events.jsonl')));
  assert.ok(evidence.eventsTail.length > 0);

  const paused = parseToolResult(await client.callTool('browser_pause', { taskId: 'mcp-1' }));
  assert.equal(paused.paused, true);
  const blockedByPause = await client.callTool('browser_click', { taskId: 'mcp-1', selector: '#submit' });
  assert.equal(blockedByPause.isError, true);
  assert.equal(parseToolResult(blockedByPause).error.code, 'PAUSED');
  await client.callTool('browser_resume', { taskId: 'mcp-1' });

  const closed = parseToolResult(await client.callTool('browser_close', { taskId: 'mcp-1' }));
  assert.equal(closed.state, 'closed');
  assert.ok(fs.existsSync(path.join(closed.evidenceDir, 'summary.json')));

  const archivedEvidence = parseToolResult(await client.callTool('browser_evidence', { taskId: 'mcp-1' }));
  assert.equal(archivedEvidence.ok, true);
  assert.equal(archivedEvidence.archived, true);
  assert.ok(archivedEvidence.files.length > 0);

  const missing = await client.callTool('browser_state', { taskId: 'mcp-1' });
  assert.equal(missing.isError, true);
  assert.equal(parseToolResult(missing).error.code, 'TASK_NOT_FOUND');
});

test('MCP: download and upload tools honour authorized directories', async () => {
  const uploadFile = path.join(home, 'uploads', 'mcp-upload.txt');
  fs.writeFileSync(uploadFile, 'mcp upload\n', 'utf8');

  const opened = parseToolResult(await client.callTool('browser_open', {
    taskId: 'mcp-2',
    url: base + '/download.html'
  }));
  assert.equal(opened.ok, true);

  const downloaded = parseToolResult(await client.callTool('browser_download', {
    taskId: 'mcp-2',
    selector: '#dl',
    saveAs: 'mcp/invoice.txt'
  }));
  assert.equal(downloaded.ok, true);
  assert.ok(downloaded.path.startsWith(path.join(home, 'downloads')));
  assert.match(downloaded.sha256, /^[a-f0-9]{64}$/);

  const badDownload = await client.callTool('browser_download', {
    taskId: 'mcp-2',
    selector: '#dl',
    saveAs: '../../../outside.txt'
  });
  assert.equal(badDownload.isError, true);
  assert.equal(parseToolResult(badDownload).error.code, 'PATH_NOT_AUTHORIZED');

  await client.callTool('browser_navigate', { taskId: 'mcp-2', url: base + '/upload.html' });
  const uploaded = parseToolResult(await client.callTool('browser_upload', {
    taskId: 'mcp-2',
    selector: '#file',
    paths: [uploadFile]
  }));
  assert.equal(uploaded.ok, true);
  const clicked = parseToolResult(await client.callTool('browser_click', { taskId: 'mcp-2', selector: '#upload' }));
  assert.equal(clicked.ok, true);
  const waited = parseToolResult(await client.callTool('browser_wait', {
    taskId: 'mcp-2',
    kind: 'text',
    text: '上传成功：mcp-upload.txt',
    timeoutMs: 8000
  }));
  assert.equal(waited.ok, true);

  const badUpload = await client.callTool('browser_upload', {
    taskId: 'mcp-2',
    selector: '#file',
    paths: [path.join(home, '..', 'etc', 'hosts')]
  });
  assert.equal(badUpload.isError, true);
  assert.equal(parseToolResult(badUpload).error.code, 'PATH_NOT_AUTHORIZED');

  await client.callTool('browser_close', { taskId: 'mcp-2' });
});
