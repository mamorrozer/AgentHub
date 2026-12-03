import { test, assert, fsp, path, crypto, makeWorkspace, writeConfig, makeCtx, modern, legacy, tool, assertToolError, assertToolOk } from './helpers.mjs';
import { dispatch } from '../src/mcp.mjs';
import { startHttpServer } from '../src/server.mjs';
import { SUPPORTED_VERSIONS, LEGACY_VERSIONS } from '../src/util.mjs';
import { spawn } from 'node:child_process';
import http from 'node:http';

function rawRequest(port, headers, body) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, path: '/mcp', method: 'POST', headers: { ...headers, 'content-length': Buffer.byteLength(body) } }, res => {
      res.resume();
      resolve({ status: res.statusCode });
    });
    req.once('error', reject);
    req.end(body);
  });
}

function stdioSession(configPath, lines, extraEnv = {}) {
  const child = spawn(process.execPath, ['src/server.mjs', 'stdio'], {
    cwd: path.resolve(import.meta.dirname, '..'),
    env: { ...process.env, AH_LB_CONFIG: configPath, ...extraEnv },
    stdio: ['pipe', 'pipe', 'pipe']
  });
  const out = [];
  const err = [];
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', c => out.push(c));
  child.stderr.on('data', c => err.push(c));
  for (const line of lines) child.stdin.write(JSON.stringify(line) + '\n');
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { child.kill(); reject(new Error(`stdio timeout: ${err.join('')}`)); }, 5000);
    child.once('error', reject);
    child.stdin.end();
    child.once('exit', code => {
      clearTimeout(timer);
      resolve({ code, stdout: out.join(''), stderr: err.join('') });
    });
  });
}

test('tool catalog is read-only and write, delete, and shell tools are absent', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const listed = await dispatch(modern('tools/list', {}, 2), ctx);
  const names = listed.result.tools.map(t => t.name);
  assert.equal(names.length, 15);
  for (const expected of ['list_projects', 'read_file', 'search_content', 'index_project', 'list_changes', 'get_file_hash']) assert.ok(names.includes(expected), expected);
  assert.equal(names.some(n => /write|edit|delete|remove|shell|command|exec|dispatch|review/i.test(n)), false);
  for (const name of ['write_file', 'delete_file', 'execute_powershell', 'dispatch_task', 'set_policy']) {
    const rejected = await tool(ctx, name, { path: 'x', content: 'y' });
    assert.equal(rejected.error.code, -32601, name);
  }
});

test('modern discovery and legacy versions negotiate cleanly', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  assert.deepEqual(SUPPORTED_VERSIONS, ['2026-07-28', '2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05']);
  const discover = await dispatch(modern('server/discover', {}, 1), ctx);
  assert.deepEqual(discover.result.supportedVersions, SUPPORTED_VERSIONS);
  for (const version of LEGACY_VERSIONS) {
    const init = await dispatch(legacy('initialize', {}, 3, version), ctx);
    assert.equal(init.result.protocolVersion, version);
  }
  const old = await dispatch({ jsonrpc: '2.0', id: 4, method: 'initialize', params: { protocolVersion: '1900-01-01', capabilities: {}, clientInfo: { name: 'x', version: '1' } } }, ctx);
  assert.equal(old.error.code, -32022);
  const missingMeta = await dispatch({ jsonrpc: '2.0', id: 5, method: 'tools/list', params: { _meta: { 'io.modelcontextprotocol/protocolVersion': '2026-07-28' } } }, ctx);
  assert.equal(missingMeta.error.code, -32602);
  const unsupported = await dispatch({ ...modern('tools/list', {}, 6), params: { ...modern('tools/list', {}, 6).params, _meta: { ...modern('tools/list', {}, 6).params._meta, 'io.modelcontextprotocol/protocolVersion': '1900-01-01' } } }, ctx);
  assert.equal(unsupported.error.code, -32022);
});

test('stdio performs legacy initialize, lists tools, and rejects unregistered writes', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const result = await stdioSession(w.configPath, [
    legacy('initialize', {}, 1, '2025-06-18'),
    { jsonrpc: '2.0', method: 'notifications/initialized' },
    { jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} },
    { jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: 'write_file', arguments: { path: 'x', content: 'y' } } },
    modern('server/discover', {}, 4)
  ]);
  assert.equal(result.code, 0);
  const lines = result.stdout.trim().split(/\r?\n/).map(JSON.parse);
  assert.equal(lines[0].result.protocolVersion, '2025-06-18');
  assert.equal(lines[1].result.tools.length, 15);
  assert.equal(lines[2].error.code, -32601);
  assert.deepEqual(lines[3].result.supportedVersions, SUPPORTED_VERSIONS);
  for (const line of result.stdout.trim().split(/\r?\n/)) assert.doesNotThrow(() => JSON.parse(line));
});

test('stdio default policy exposes zero projects', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const missing = path.join(w.base, 'no-config.json');
  const result = await stdioSession(missing, [
    legacy('initialize', {}, 1, '2025-11-25'),
    { jsonrpc: '2.0', method: 'notifications/initialized' },
    { jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name: 'list_projects', arguments: {} } }
  ]);
  assert.equal(result.code, 0);
  const lines = result.stdout.trim().split(/\r?\n/).map(JSON.parse);
  assert.equal(lines[1].result.structuredContent.defaultPolicy, true);
  assert.equal(lines[1].result.structuredContent.projects.length, 0);
});

test('HTTP requires bearer auth, local Host/Origin, correct headers, and bounded bodies', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const token = crypto.randomBytes(32).toString('hex');
  const server = await startHttpServer({ store: ctx.store, indexDir: ctx.indexDir, audit: ctx.audit, token, port: 0 });
  t.after(() => new Promise(resolve => server.close(resolve)));
  const url = `http://127.0.0.1:${server.address().port}/mcp`;
  assert.equal(server.address().address, '127.0.0.1');

  const unauth = await fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(modern('server/discover')) });
  assert.equal(unauth.status, 401);
  const hostile = await fetch(url, { method: 'POST', headers: { authorization: `Bearer ${token}`, origin: 'https://evil.example', 'content-type': 'application/json', 'mcp-protocol-version': '2026-07-28', 'mcp-method': 'server/discover' }, body: JSON.stringify(modern('server/discover')) });
  assert.equal(hostile.status, 403);
  const noHeaders = await fetch(url, { method: 'POST', headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' }, body: JSON.stringify(modern('server/discover')) });
  assert.equal(noHeaders.status, 400);
  const good = await fetch(url, { method: 'POST', headers: { authorization: `Bearer ${token}`, accept: 'application/json, text/event-stream', 'content-type': 'application/json', 'mcp-protocol-version': '2026-07-28', 'mcp-method': 'server/discover' }, body: JSON.stringify(modern('server/discover')) });
  assert.equal(good.status, 200);
  assert.deepEqual((await good.json()).result.supportedVersions, SUPPORTED_VERSIONS);
  const missingName = await fetch(url, { method: 'POST', headers: { authorization: `Bearer ${token}`, accept: 'application/json, text/event-stream', 'content-type': 'application/json', 'mcp-protocol-version': '2026-07-28', 'mcp-method': 'tools/call' }, body: JSON.stringify(modern('tools/call', { name: 'read_file', arguments: { project: 'p1', path: 'src.js' } })) });
  assert.equal(missingName.status, 400);
  const oversized = await fetch(url, { method: 'POST', headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' }, body: ' '.repeat(1_000_001) });
  assert.equal(oversized.status, 413);
  const wrongMethod = await fetch(url, { method: 'GET', headers: { authorization: `Bearer ${token}` } });
  assert.equal(wrongMethod.status, 405);
  const remoteHost = await rawRequest(server.address().port, { host: '10.0.0.1', authorization: `Bearer ${token}`, 'content-type': 'application/json' }, '{}');
  assert.equal(remoteHost.status, 403);
});

test('legacy HTTP session works without a version header on initialize and can be deleted', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const token = crypto.randomBytes(32).toString('hex');
  const server = await startHttpServer({ store: ctx.store, indexDir: ctx.indexDir, audit: ctx.audit, token, port: 0 });
  t.after(() => new Promise(resolve => server.close(resolve)));
  const url = `http://127.0.0.1:${server.address().port}/mcp`;
  const common = { authorization: `Bearer ${token}`, 'content-type': 'application/json', accept: 'application/json, text/event-stream' };
  const init = await fetch(url, { method: 'POST', headers: common, body: JSON.stringify(legacy('initialize', {}, 20, '2024-11-05')) });
  assert.equal(init.status, 200);
  assert.equal((await init.json()).result.protocolVersion, '2024-11-05');
  const sid = init.headers.get('mcp-session-id');
  assert.ok(sid);
  const list = await fetch(url, { method: 'POST', headers: { ...common, 'mcp-session-id': sid }, body: JSON.stringify({ jsonrpc: '2.0', id: 21, method: 'tools/list', params: {} }) });
  assert.equal(list.status, 200);
  assert.equal((await list.json()).result.tools.length, 15);
  const read = await fetch(url, { method: 'POST', headers: { ...common, 'mcp-session-id': sid, 'mcp-protocol-version': '2024-11-05' }, body: JSON.stringify({ jsonrpc: '2.0', id: 22, method: 'tools/call', params: { name: 'read_file', arguments: { project: 'p1', path: 'src.js' } } }) });
  const readJson = await read.json();
  assert.equal(readJson.result.isError, false);
  assert.match(readJson.result.structuredContent.content, /needle/);
  const closed = await fetch(url, { method: 'DELETE', headers: { ...common, 'mcp-session-id': sid } });
  assert.equal(closed.status, 204);
  const stale = await fetch(url, { method: 'POST', headers: { ...common, 'mcp-session-id': sid }, body: JSON.stringify({ jsonrpc: '2.0', id: 23, method: 'tools/list', params: {} }) });
  assert.equal(stale.status, 404);
});
