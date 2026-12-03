import { test, assert, fsp, path, makeWorkspace, writeConfig } from './helpers.mjs';
import { runSession, legacyInit, modernRequest } from './stdio-client.mjs';

test('client profile: 2024-11-05 legacy initialize + tools', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const { code, responses } = await runSession(w.configPath, [
    legacyInit(1, '2024-11-05'),
    { jsonrpc: '2.0', method: 'notifications/initialized' },
    { jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} },
    { jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: 'read_file', arguments: { project: 'p1', path: 'src.js' } } }
  ]);
  assert.equal(code, 0);
  assert.equal(responses.length, 3);
  assert.equal(responses[0].result.protocolVersion, '2024-11-05');
  assert.equal(responses[1].result.tools.length, 15);
  assert.equal(responses[2].result.isError, false);
  assert.match(responses[2].result.structuredContent.content, /needle/);
});

test('client profile: 2025-06-18 legacy with CRLF framing', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const { code, responses } = await runSession(w.configPath, [
    legacyInit(10, '2025-06-18'),
    { jsonrpc: '2.0', method: 'notifications/initialized' },
    { jsonrpc: '2.0', id: 11, method: 'ping', params: {} },
    { jsonrpc: '2.0', id: 12, method: 'tools/list', params: {} }
  ], { crlf: true });
  assert.equal(code, 0);
  assert.equal(responses.length, 3);
  assert.equal(responses[0].result.protocolVersion, '2025-06-18');
  assert.deepEqual(responses[1].result, {});
  assert.equal(responses[2].result.tools.length, 15);
});

test('client profile: 2026-07-28 modern without initialize', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const { code, responses } = await runSession(w.configPath, [
    modernRequest('server/discover', {}, 20),
    modernRequest('tools/list', {}, 21),
    modernRequest('tools/call', { name: 'read_file', arguments: { project: 'p1', path: 'docs/指南.md' } }, 22)
  ]);
  assert.equal(code, 0);
  assert.equal(responses.length, 3);
  assert.deepEqual(responses[0].result.supportedVersions, ['2026-07-28', '2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05']);
  assert.equal(responses[1].result.resultType, 'complete');
  assert.equal(responses[2].result.structuredContent.content.includes('needle'), true);
});

test('client profile: legacy request before initialize is refused and recoverable', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const { code, responses } = await runSession(w.configPath, [
    { jsonrpc: '2.0', id: 30, method: 'tools/list', params: {} },
    legacyInit(31, '2025-11-25'),
    { jsonrpc: '2.0', method: 'notifications/initialized' },
    { jsonrpc: '2.0', id: 32, method: 'tools/list', params: {} }
  ]);
  assert.equal(code, 0);
  assert.equal(responses[0].error.code, -32002);
  assert.equal(responses[1].result.protocolVersion, '2025-11-25');
  assert.equal(responses[2].result.tools.length, 15);
});

test('client profile: unsupported protocol fails cleanly, not by crashing', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const { code, responses } = await runSession(w.configPath, [
    legacyInit(40, '2023-01-01'),
    modernRequest('tools/list', { _meta: { 'io.modelcontextprotocol/protocolVersion': '1900-01-01' } }, 41)
  ]);
  assert.equal(code, 0);
  assert.equal(responses[0].error.code, -32022);
  assert.ok(Array.isArray(responses[0].error.data.supported));
});

test('client profile: unknown methods and notifications never produce stdout noise', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const { code, responses } = await runSession(w.configPath, [
    legacyInit(50, '2025-11-25'),
    { jsonrpc: '2.0', method: 'notifications/cancelled', params: { requestId: 1 } },
    { jsonrpc: '2.0', id: 51, method: 'unknown/method', params: {} },
    { jsonrpc: '2.0', id: 52, method: 'tools/list', params: {} }
  ]);
  assert.equal(code, 0);
  assert.equal(responses.length, 3);
  assert.equal(responses[1].error.code, -32601);
  assert.equal(responses[2].result.tools.length, 15);
});
