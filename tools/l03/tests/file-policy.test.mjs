import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import {
  tempDir, copyProject, writePolicy, projectEntry, writeGatewayConfig,
  startGateway, payloadOf, closeGateway
} from './helpers.mjs';

test('authorization comes from the policy file and revocation denies reads instead of hiding only', async () => {
  const dir = tempDir();
  const project = copyProject(path.join(dir, 'project'));
  const policy = path.join(dir, 'policy.json');
  writePolicy(policy, { revision: 'rev-1', projects: [projectEntry('p1', project)] });
  const config = path.join(dir, 'gateway.json');
  writeGatewayConfig(config, { capabilities: ['file_read'], home: path.join(dir, 'home'), policyPath: policy });

  const gateway = await startGateway(config);
  try {
    const before = payloadOf(await gateway.callTool('read_file', { project: 'p1', path: 'README.md' }));
    assert.equal(before.ok, true);
    assert.ok(before.data.content.includes('synthetic'));

    const capsBefore = payloadOf(await gateway.callTool('tools_capabilities', {}));
    assert.equal(capsBefore.fileRead.projectCount, 1);
    const revisionBefore = capsBefore.fileRead.revision;

    // Revoke the project in the K07 policy file. No gateway restart, no cache.
    writePolicy(policy, { revision: 'revoked-2', projects: [] });

    const after = payloadOf(await gateway.callTool('read_file', { project: 'p1', path: 'README.md' }));
    assert.equal(after.ok, false);
    assert.equal(after.error.code, 'E_PROJECT', 'revoked project must be refused, not silently hidden');

    const list = payloadOf(await gateway.callTool('list_projects', {}));
    assert.equal(list.data.projects.length, 0);
    assert.notEqual(list.data.revision, revisionBefore);

    const capsAfter = payloadOf(await gateway.callTool('tools_capabilities', {}));
    assert.equal(capsAfter.fileRead.projectCount, 0);
  } finally {
    await closeGateway(gateway);
  }
});

test('reparse points, hard links and traversal are denied through the unified entry', async () => {
  const dir = tempDir();
  const project = copyProject(path.join(dir, 'project'));
  const outside = path.join(dir, 'outside');
  fs.mkdirSync(outside, { recursive: true });
  fs.writeFileSync(path.join(outside, 'data.txt'), 'OUTSIDE-SECRET', 'utf8');

  const junction = path.join(project, 'link-out');
  fs.symlinkSync(outside, junction, 'junction');
  const hard = path.join(project, 'hard.txt');
  fs.linkSync(path.join(outside, 'data.txt'), hard);

  const policy = path.join(dir, 'policy.json');
  writePolicy(policy, { revision: 'link-1', projects: [projectEntry('p1', project)] });
  const config = path.join(dir, 'gateway.json');
  writeGatewayConfig(config, { capabilities: ['file_read'], home: path.join(dir, 'home'), policyPath: policy });

  const gateway = await startGateway(config);
  try {
    const reparse = payloadOf(await gateway.callTool('read_file', { project: 'p1', path: 'link-out/data.txt' }));
    assert.equal(reparse.ok, false);
    assert.equal(reparse.error.code, 'E_REPARSE');

    const hardlink = payloadOf(await gateway.callTool('read_file', { project: 'p1', path: 'hard.txt' }));
    assert.equal(hardlink.ok, false);
    assert.equal(hardlink.error.code, 'E_HARDLINK');

    const traversal = payloadOf(await gateway.callTool('read_file', { project: 'p1', path: '../outside/data.txt' }));
    assert.equal(traversal.ok, false);
    assert.ok(['E_PATH', 'E_ROOT', 'E_POLICY'].includes(traversal.error.code), `unexpected ${traversal.error.code}`);

    // Directory listing must not follow the junction into the outside directory.
    const listing = payloadOf(await gateway.callTool('list_directory', { project: 'p1', path: 'link-out' }));
    assert.equal(listing.ok, false);
    assert.ok(['E_REPARSE', 'E_PATH'].includes(listing.error.code), `unexpected ${listing.error.code}`);
  } finally {
    await closeGateway(gateway);
  }
});
