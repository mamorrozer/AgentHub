import { test, assert, fsp, path, makeWorkspace, writeConfig, makeCtx, tool, assertToolError, assertToolOk } from './helpers.mjs';

test('multiple roots require an alias or absolute path and stay isolated', async t => {
  const w = await makeWorkspace();
  const second = path.join(w.base, 'second');
  await fsp.mkdir(second);
  await fsp.writeFile(path.join(second, 'other.txt'), 'second root\n', 'utf8');
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w, { projects: [{ id: 'p1', roots: [{ alias: 'a', path: w.project }, { alias: 'b', path: second }] }] });
  const ctx = makeCtx(w);
  assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'src.js' }), 'E_ROOT');
  const a = assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'a/src.js' }));
  assert.match(a.content, /needle/);
  const b = assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'other.txt', root: 'b' }));
  assert.equal(b.content, 'second root\n');
  assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'b/src.js' }), 'E_NOT_FOUND');
  await writeConfig(w, { projects: [{ id: 'p1', roots: [{ alias: 'a', path: w.project }, { alias: 'a', path: second }] }] });
  const duplicate = await new (await import('../src/policy.mjs')).PolicyStore({ configPath: w.configPath, auditPath: w.auditPath, indexDir: w.indexDir }).snapshot();
  assert.equal(duplicate.projects.length, 0);
  assert.match(duplicate.projectErrors[0].message, /aliases/);
});

test('BOM, GB18030, and binary detection work', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const utf16 = path.join(w.project, 'utf16.txt');
  await fsp.writeFile(utf16, Buffer.from([0xff, 0xfe, ...Buffer.from('你好\n', 'utf16le')]));
  const utf16Read = assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'utf16.txt' }));
  assert.equal(utf16Read.content, '你好\n');
  const gbk = path.join(w.project, 'gbk.txt');
  await fsp.writeFile(gbk, Buffer.from([0xc4, 0xe3, 0xba, 0xc3]));
  const gbkRead = assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'gbk.txt' }));
  assert.equal(gbkRead.content, '你好');
  assertToolError(await tool(ctx, 'read_file', { project: 'p1', path: 'binary.bin' }), 'E_BINARY');
});

test('filename and content search are bounded and skip sensitive files', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const files = assertToolOk(await tool(ctx, 'search_files', { project: 'p1', path: '.', query: 'note' }));
  assert.equal(files.matches.length, 1);
  const content = assertToolOk(await tool(ctx, 'search_content', { project: 'p1', path: '.', query: 'needle' }));
  assert.equal(content.matches.length, 4);
  assert.equal(content.filtered_files, 1);
  assert.equal(content.matches.every(m => !m.path.includes('.env')), true);
  const capped = assertToolOk(await tool(ctx, 'search_content', { project: 'p1', path: '.', query: 'needle', limit: 1 }));
  assert.equal(capped.matches.length, 1);
  assert.equal(capped.truncated, true);
  const tree = assertToolOk(await tool(ctx, 'directory_tree', { project: 'p1', path: '.', depth: 2 }));
  assert.equal(tree.entries.length > 0, true);
  assert.equal(tree.entries.some(e => e.path.includes('.env')), false);
});

test('read_multiple_files and directory listing obey filters and limits', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const batch = assertToolOk(await tool(ctx, 'read_multiple_files', { project: 'p1', paths: ['src.js', 'docs/指南.md'] }));
  assert.equal(batch.files.length, 2);
  assertToolError(await tool(ctx, 'read_multiple_files', { project: 'p1', paths: ['src.js', '.env'] }), 'E_SENSITIVE');
  const listing = assertToolOk(await tool(ctx, 'list_directory', { project: 'p1', path: 'docs' }));
  assert.equal(listing.entries.map(e => e.name).sort().join(','), 'nested,指南.md');
});

test('absolute case variants resolve and state paths stay outside roots', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const upper = path.join(w.project.toUpperCase(), 'src.js');
  const read = assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: upper }));
  assert.match(read.content, /needle/);
  const policyInside = new (await import('../src/policy.mjs')).PolicyStore({ configPath: w.configPath, auditPath: path.join(w.project, 'audit.jsonl'), indexDir: w.indexDir });
  assert.equal((await policyInside.snapshot()).failClosed, true);
});
