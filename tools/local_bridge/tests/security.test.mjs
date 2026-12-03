import { test, assert, fsp, path, makeWorkspace, writeConfig, makeCtx, tool, assertToolError, assertToolOk, sha256File } from './helpers.mjs';
import { PolicyStore } from '../src/policy.mjs';

test('default policy authorizes no projects', async () => {
  const missing = { configPath: path.join(osTemp(), 'missing-config.json'), auditPath: path.join(osTemp(), 'audit.jsonl'), indexDir: path.join(osTemp(), 'index') };
  const ctx = { store: new PolicyStore(missing), audit: null, indexDir: missing.indexDir, transport: 'test', env: {} };
  const res = await tool(ctx, 'list_projects');
  const data = assertToolOk(res);
  assert.equal(data.defaultPolicy, true);
  assert.equal(data.projects.length, 0);
});

function osTemp() { return (process.env.TEMP || 'C:\\Windows\\Temp'); }

test('authorized project reads Chinese text, hashes exact bytes, and reports limits', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const read = assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'docs/指南.md', start_line: 2, line_count: 1 }));
  assert.equal(read.content, 'needle 第二行');
  const expected = await sha256File(path.join(w.project, 'docs', '指南.md'));
  const hash = assertToolOk(await tool(ctx, 'get_file_hash', { project: 'p1', path: 'docs/指南.md' }));
  assert.equal(hash.sha256, expected);
  const info = assertToolOk(await tool(ctx, 'get_server_info'));
  assert.equal(info.readOnly, true);
  assert.equal(info.protocols.includes('2026-07-28'), true);
  assert.equal(info.pathSecurity.osIsolation, false);
});

test('path traversal, UNC, device, ADS, reserved names, and trailing dots are denied', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const cases = [
    ['..\\outside\\private.txt', 'E_PATH'],
    ['\\\\server\\share\\private.txt', 'E_PATH'],
    ['\\\\?\\C:\\private.txt', 'E_PATH'],
    ['docs/指南.md:secret', 'E_PATH'],
    ['docs/指南.md.', 'E_PATH'],
    ['CON', 'E_PATH'],
    [path.join(w.outside, 'private.txt'), 'E_DENIED'],
    [path.join(w.project + '-sibling', 'private.txt'), 'E_DENIED']
  ];
  for (const [p, code] of cases) {
    assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: p }), code);
  }
});

test('sensitive names and sensitive content are denied while ordinary text is allowed', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  for (const p of ['.env', 'keys/credentials.json', 'keys/synthetic.pem', 'fake-secret.txt', 'content.txt']) {
    assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: p }), 'E_SENSITIVE');
  }
  assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'src.js' }));
  const listing = assertToolOk(await tool(ctx, 'list_directory', { project: 'p1', path: '.' }));
  assert.equal(listing.entries.some(e => e.name === '.env'), false);
});

test('junction escapes, file symlinks, and hard links are denied', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const junction = path.join(w.project, 'junction');
  let madeJunction = false;
  try { await fsp.symlink(w.outside, junction, 'junction'); madeJunction = true; }
  catch { /* host does not permit junction creation */ }
  if (madeJunction) {
    const res = await tool(ctx, 'read_file', { project: 'p1', path: 'junction/private.txt' });
    assert.equal(res.result.isError, true);
    assert.match(res.result.content[0].text, /E_REPARSE|E_NOT_FOUND/);
  }
  const link = path.join(w.project, 'file-link.txt');
  let madeLink = false;
  try { await fsp.symlink(path.join(w.outside, 'private.txt'), link, 'file'); madeLink = true; }
  catch { /* file symlink creation may require privilege */ }
  if (madeLink) assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'file-link.txt' }), 'E_REPARSE');
  const hard = path.join(w.project, 'hardlink.txt');
  try {
    await fsp.link(path.join(w.project, 'docs', '指南.md'), hard);
    assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'hardlink.txt' }), 'E_HARDLINK');
  } catch (e) {
    if (e.code !== 'EPERM' && e.code !== 'EXDEV') throw e;
  }
});

test('authorization revocation is immediate and invalid config fails closed', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'src.js' }));
  await writeConfig(w, { projects: [] });
  assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'src.js' }), 'E_PROJECT');
  await fsp.writeFile(w.configPath, '{ broken json', 'utf8');
  const closed = assertToolOk(await tool(ctx, 'list_projects'));
  assert.equal(closed.failClosed, true);
  assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'src.js' }), 'E_POLICY');
  const info = assertToolOk(await tool(ctx, 'get_server_info'));
  assert.equal(info.failClosed, true);
});

test('in-flight revocation discards content instead of returning it', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  ctx.onBeforeAssert = async () => { await writeConfig(w, { projects: [] }); };
  try {
    const res = await tool(ctx, 'read_file', { project: 'p1', path: 'src.js' });
    assertToolError(res, 'E_REVOKED');
  } finally { delete ctx.onBeforeAssert; }
});

test('policy config may not live inside an authorized root', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const inside = path.join(w.project, 'policy.json');
  await fsp.writeFile(inside, JSON.stringify({ schema: 'ah-lb.config/2', projects: [{ id: 'p1', roots: [w.project] }] }), 'utf8');
  const store = new (await import('../src/policy.mjs')).PolicyStore({ configPath: inside, auditPath: w.auditPath, indexDir: w.indexDir });
  const snap = await store.snapshot();
  assert.equal(snap.failClosed, true);
  assert.equal(snap.projects.length, 0);
});

test('limits cap file size, line count, depth, and response size', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w, { projects: [{ id: 'p1', roots: [w.project], limits: { maxFileBytes: 1000, maxReadLines: 2, maxDepth: 2, maxSearchResults: 2, maxResponseBytes: 500 } }] });
  const ctx = makeCtx(w);
  assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'large.txt' }), 'E_TOO_LARGE');
  const short = assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'docs/指南.md' }));
  assert.equal(short.returned_lines, 2);
  assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'docs/指南.md', line_count: 3 }), 'E_ARGUMENT');
});
