import { test, assert, fsp, path, makeWorkspace, makeCtx, tool, assertToolError, assertToolOk, modern } from './helpers.mjs';
import { PolicyStore } from '../src/policy.mjs';

async function registryWorkspace() {
  const w = await makeWorkspace();
  const release = path.join(w.base, 'release');
  const a = path.join(release, 'projects', 'Alpha');
  const b = path.join(release, 'projects', 'Beta');
  await fsp.mkdir(a, { recursive: true });
  await fsp.mkdir(b, { recursive: true });
  await fsp.writeFile(path.join(a, 'alpha.md'), 'alpha needle\n', 'utf8');
  await fsp.writeFile(path.join(b, 'beta.md'), 'beta needle\n', 'utf8');
  const registryPath = path.join(w.base, 'registry.json');
  const registry = {
    schema: 'agenthub.panel.projects/1',
    projects: [
      { path: 'projects/Alpha', display_name: 'Alpha 项目', goal: 'synthetic', registered: true },
      { path: 'projects/Beta', display_name: 'Beta 项目', goal: 'synthetic', registered: true },
      { path: 'projects/Gamma', display_name: 'Unregistered', registered: false },
      { path: '../escape', display_name: 'Escape', registered: true },
      { path: 'projects/Alpha', display_name: 'Duplicate', registered: true }
    ],
    updated_at: '2026-12-02T00:00:00Z'
  };
  await fsp.writeFile(registryPath, JSON.stringify(registry, null, 2), 'utf8');
  const config = {
    schema: 'ah-lb.config/2',
    projects: [],
    defaults: {},
    agentHub: { enabled: true, registry: registryPath, releaseRoot: release, includeUnregistered: false, idPrefix: 'ah' }
  };
  await fsp.writeFile(w.configPath, JSON.stringify(config, null, 2), 'utf8');
  return { ...w, release, alpha: a, beta: b, registryPath };
}

function openStore(w) {
  return new PolicyStore({ configPath: w.configPath, auditPath: w.auditPath, indexDir: w.indexDir });
}

test('AgentHub registry maps registered projects and skips invalid entries', async t => {
  const w = await registryWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const store = openStore(w);
  const snap = await store.snapshot();
  assert.equal(snap.failClosed, false);
  assert.equal(snap.projects.length, 2);
  assert.deepEqual(snap.projects.map(p => p.source), ['agenthub-registry', 'agenthub-registry']);
  assert.deepEqual(snap.projects.map(p => p.displayName).sort(), ['Alpha 项目', 'Beta 项目']);
  assert.ok(snap.agentHub.skipped.length >= 3);
  assert.ok(snap.projects.every(p => p.roots[0].alias === 'project'));
  const ctx = { store, audit: null, storeDir: w.indexDir, indexDir: w.indexDir, transport: 'test', env: {} };
  const listed = assertToolOk(await tool(ctx, 'list_projects'));
  assert.equal(listed.agentHub.registryMapped, 2);
  const alpha = snap.projects.find(p => p.displayName.startsWith('Alpha'));
  const read = assertToolOk(await tool(ctx, 'read_file', { project: alpha.id, path: 'alpha.md' }));
  assert.equal(read.content, 'alpha needle\n');
});

test('registry changes revoke access immediately', async t => {
  const w = await registryWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const store = openStore(w);
  const before = await store.snapshot();
  const alpha = before.projects.find(p => p.displayName.startsWith('Alpha'));
  const ctx = { store, audit: null, storeDir: w.indexDir, indexDir: w.indexDir, transport: 'test', env: {} };
  assertToolOk(await tool(ctx, 'read_file', { project: alpha.id, path: 'alpha.md' }));
  const registry = JSON.parse(await fsp.readFile(w.registryPath, 'utf8'));
  registry.projects = registry.projects.filter(p => p.path !== 'projects/Alpha');
  await fsp.writeFile(w.registryPath, JSON.stringify(registry, null, 2), 'utf8');
  assert.equal(JSON.parse(await fsp.readFile(w.registryPath, 'utf8')).projects.length, 3);
  assertToolError(await tool(ctx, 'read_file', { project: alpha.id, path: 'alpha.md' }), 'E_PROJECT');
});

test('unregistered entries can be opted in and bad schema fails closed', async t => {
  const w = await registryWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const config = JSON.parse(await fsp.readFile(w.configPath, 'utf8'));
  config.agentHub.includeUnregistered = true;
  await fsp.writeFile(w.configPath, JSON.stringify(config), 'utf8');
  const snap = await openStore(w).snapshot();
  assert.equal(snap.projects.length, 2);
  const bad = JSON.parse(await fsp.readFile(w.registryPath, 'utf8'));
  bad.schema = 'unknown';
  await fsp.writeFile(w.registryPath, JSON.stringify(bad), 'utf8');
  const closed = await openStore(w).snapshot();
  assert.equal(closed.failClosed, true);
  assert.equal(closed.projects.length, 0);
});

test('a registry file inside an authorized project root is rejected', async t => {
  const w = await registryWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const inside = path.join(w.alpha, 'registry.json');
  await fsp.writeFile(inside, await fsp.readFile(w.registryPath), 'utf8');
  const config = JSON.parse(await fsp.readFile(w.configPath, 'utf8'));
  config.agentHub.registry = inside;
  await fsp.writeFile(w.configPath, JSON.stringify(config), 'utf8');
  const snap = await openStore(w).snapshot();
  assert.equal(snap.failClosed, true);
  assert.equal(snap.projects.length, 0);
});

test('registry preview does not require the server or modify the registry', async t => {
  const w = await registryWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const before = await fsp.readFile(w.registryPath);
  const mod = await import('../src/agenthub-registry.mjs');
  const preview = await mod.loadAgentHubProjects({ registryPath: w.registryPath, releaseRoot: w.release, idPrefix: 'ah' });
  assert.equal(preview.projects.length, 2);
  assert.ok(preview.skipped.length >= 3);
  assert.deepEqual(await fsp.readFile(w.registryPath), before);
});
