import { test, assert, fsp, path, makeWorkspace, writeConfig, makeCtx, tool, assertToolError, assertToolOk } from './helpers.mjs';

test('index builds metadata and SHA-256, skips sensitive and binary files', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const built = assertToolOk(await tool(ctx, 'index_project', { project: 'p1' }));
  assert.equal(built.projectId, 'p1');
  assert.ok(built.stats.files > 0);
  assert.match(built.indexHash, /^[0-9a-f]{24}$/);
  const search = assertToolOk(await tool(ctx, 'search_index', { project: 'p1', query: '指南' }));
  assert.equal(search.matches.length, 1);
  assert.match(search.matches[0].path, /work\/docs\/指南\.md/);
  assert.match(search.matches[0].sha256, /^[0-9a-f]{64}$/);
  for (const q of ['.env', 'credentials', 'synthetic.pem', 'fake-secret', 'content.txt', 'binary.bin']) {
    assert.equal(assertToolOk(await tool(ctx, 'search_index', { project: 'p1', query: q })).matches.length, 0, q);
  }
});

test('incremental changes detect add, modify, remove, and deep same-mtime edits', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  assertToolOk(await tool(ctx, 'index_project', { project: 'p1' }));
  const target = path.join(w.project, 'src.js');
  const original = await fsp.stat(target);
  await fsp.writeFile(path.join(w.project, 'added.txt'), 'added\n', 'utf8');
  await fsp.writeFile(target, 'const needle = 2;\n// needle\n', 'utf8');
  await fsp.rm(path.join(w.project, 'empty.txt'));
  const fast = assertToolOk(await tool(ctx, 'list_changes', { project: 'p1' }));
  assert.equal(fast.counts.added, 1);
  assert.equal(fast.counts.modified, 1);
  assert.equal(fast.counts.removed, 1);
  assert.ok(fast.added.some(x => x.path.endsWith('added.txt')));
  assert.ok(fast.modified.some(x => x.path.endsWith('src.js')));
  assert.ok(fast.removed.some(x => x.path.endsWith('empty.txt')));

  await fsp.writeFile(target, 'const needle = 3;\n// needle\n', 'utf8');
  await fsp.utimes(target, original.atimeMs / 1000, original.mtimeMs / 1000);
  const exact = (await fsp.stat(target)).mtimeMs === original.mtimeMs;
  const fastAgain = assertToolOk(await tool(ctx, 'list_changes', { project: 'p1' }));
  if (exact) assert.equal(fastAgain.modified.some(x => x.path.endsWith('src.js')), false);
  else assert.equal(fastAgain.modified.some(x => x.path.endsWith('src.js')), true);
  const deep = assertToolOk(await tool(ctx, 'list_changes', { project: 'p1', deep: true }));
  assert.equal(deep.modified.some(x => x.path.endsWith('src.js')), true);
});

test('indexed file verification detects content drift', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  assertToolOk(await tool(ctx, 'index_project', { project: 'p1' }));
  const ok = assertToolOk(await tool(ctx, 'verify_indexed_file', { project: 'p1', path: 'work/docs/指南.md' }));
  assert.equal(ok.match, true);
  await fsp.writeFile(path.join(w.project, 'docs', '指南.md'), 'changed\n', 'utf8');
  const drift = assertToolOk(await tool(ctx, 'verify_indexed_file', { project: 'p1', path: 'work/docs/指南.md' }));
  assert.equal(drift.match, false);
});

test('any policy revision change invalidates the stored index', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  assertToolOk(await tool(ctx, 'index_project', { project: 'p1' }));
  await writeConfig(w, { projects: [{ id: 'p1', roots: [w.project], limits: { maxFileBytes: 100 }, index: { enabled: true } }] });
  assertToolError(await tool(ctx, 'list_changes', { project: 'p1' }), 'E_INDEX_STALE');
  assertToolError(await tool(ctx, 'search_index', { project: 'p1', query: 'src' }), 'E_INDEX_STALE');
});

test('index respects maxFiles and reports truncation', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  for (let i = 0; i < 6; i++) await fsp.writeFile(path.join(w.project, `extra-${i}.txt`), `line ${i}\n`, 'utf8');
  await writeConfig(w, { projects: [{ id: 'p1', roots: [w.project], limits: {}, index: { enabled: true, maxFiles: 3 } }] });
  const ctx = makeCtx(w);
  const built = assertToolOk(await tool(ctx, 'index_project', { project: 'p1' }));
  assert.equal(built.stats.files, 3);
  assert.equal(built.stats.truncated, true);
});

test('index is disabled when configured off and cannot be stored inside a root', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w, { projects: [{ id: 'p1', roots: [w.project], index: { enabled: false } }] });
  const ctx = makeCtx(w);
  assertToolError(await tool(ctx, 'index_project', { project: 'p1' }), 'E_DISABLED');
  const inside = path.join(w.project, 'index-dir');
  const store = new (await import('../src/policy.mjs')).PolicyStore({ configPath: w.configPath, auditPath: w.auditPath, indexDir: inside });
  const snap = await store.snapshot();
  assert.equal(snap.failClosed, true);
});
