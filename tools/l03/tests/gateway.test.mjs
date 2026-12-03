import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {
  tempDir, copyProject, writePolicy, projectEntry, writeGatewayConfig,
  startGateway, payloadOf, closeGateway
} from './helpers.mjs';

test('headless profile exposes 20 browser + 15 file tools and truthfully reports K07 policy', async () => {
  const dir = tempDir();
  const project = copyProject(path.join(dir, 'project'));
  const policy = path.join(dir, 'policy.json');
  writePolicy(policy, { revision: 'caps-1', projects: [projectEntry('p1', project)] });
  const config = path.join(dir, 'gateway.json');
  writeGatewayConfig(config, {
    capabilities: ['headless', 'file_read'],
    home: path.join(dir, 'home'),
    policyPath: policy
  });

  const gateway = await startGateway(config);
  try {
    const names = gateway.tools.map((t) => t.name);
    assert.equal(names.length, 38);
    assert.ok(names.includes('browser_open'));
    assert.ok(!names.includes('browser_display'), 'headless profile must hide display window control');
    assert.equal(names.filter((n) => ['list_projects', 'read_file', 'search_content', 'verify_indexed_file'].includes(n)).length, 4);

    const caps = payloadOf(await gateway.callTool('tools_capabilities', {}));
    assert.equal(caps.ok, true);
    assert.equal(caps.browser.mode, 'headless');
    assert.equal(caps.fileRead.source.startsWith('K07 PolicyStore'), true);
    assert.equal(caps.fileRead.projectCount, 1);
    assert.equal(caps.fileRead.projects[0].id, 'p1');
    assert.equal(caps.safeguards.publicListener, false);
    assert.equal(caps.safeguards.onlineModelCalls, 0);

    const info = payloadOf(await gateway.callTool('get_server_info', {}));
    assert.equal(info.data.pathSecurity.applicationLevelOnly, true);
    assert.equal(info.data.pathSecurity.osIsolation, false);

    const denied = payloadOf(await gateway.callTool('browser_display', { taskId: 'x', action: 'info' }));
    assert.equal(denied.ok, false);
    assert.equal(denied.error.code, 'E_CAPABILITY_DENIED');

    const notGranted = payloadOf(await gateway.callTool('agenthub_create_task', { project: 'p1' }));
    assert.equal(notGranted.error.code, 'E_CAPABILITY_DENIED');
  } finally {
    await closeGateway(gateway);
  }
});

test('interactive profile exposes all 21 browser tools including display', async () => {
  const dir = tempDir();
  const project = copyProject(path.join(dir, 'project'));
  const policy = path.join(dir, 'policy.json');
  writePolicy(policy, { revision: 'caps-2', projects: [projectEntry('p1', project)] });
  const config = path.join(dir, 'gateway.json');
  writeGatewayConfig(config, {
    capabilities: ['browser', 'file_read'],
    home: path.join(dir, 'home'),
    policyPath: policy,
    headless: false
  });

  const gateway = await startGateway(config);
  try {
    const names = gateway.tools.map((t) => t.name);
    assert.equal(names.length, 39);
    assert.ok(names.includes('browser_display'));
  } finally {
    await closeGateway(gateway);
  }
});

test('large results are compacted and the full payload stays retrievable by rawId', async () => {
  const dir = tempDir();
  const project = copyProject(path.join(dir, 'project'));
  const longPath = path.join(project, 'docs', 'long.md');
  const longText = 'L03 long document.\n' + 'x'.repeat(2400) + '\nEND-OF-LONG-FILE\n';
  fs.writeFileSync(longPath, longText, 'utf8');
  const policy = path.join(dir, 'policy.json');
  writePolicy(policy, { revision: 'shape-1', projects: [projectEntry('p1', project)] });
  const config = path.join(dir, 'gateway.json');
  writeGatewayConfig(config, { capabilities: ['file_read'], home: path.join(dir, 'home'), policyPath: policy });

  const gateway = await startGateway(config);
  try {
    const result = payloadOf(await gateway.callTool('read_file', { project: 'p1', path: 'docs/long.md' }));
    assert.equal(result.ok, true);
    assert.equal(result._gateway.truncated, true);
    assert.ok(result.data.content.length < 400, 'compact content should be short');
    assert.equal(result.data.content.includes('END-OF-LONG-FILE'), false);

    const raw = payloadOf(await gateway.callTool('tools_fetch_raw', { rawId: result._gateway.rawId }));
    assert.equal(raw.ok, true);
    assert.ok(raw.totalChars > 2400);
    assert.ok(raw.text.includes('END-OF-LONG-FILE'));

    const slice = payloadOf(await gateway.callTool('tools_fetch_raw', { rawId: result._gateway.rawId, offset: 100, limit: 500 }));
    assert.equal(slice.offset, 100);
    assert.equal(slice.text.length, 500);
  } finally {
    await closeGateway(gateway);
  }
});
