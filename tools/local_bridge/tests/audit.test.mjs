import { test, assert, fsp, path, makeWorkspace, writeConfig, makeCtx, tool, assertToolOk } from './helpers.mjs';
import { AuditLog } from '../src/audit.mjs';
import { createHash } from 'node:crypto';

test('audit records metadata and hashes but never file content, raw paths, queries, or tokens', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  const query = 'synthetic-query-that-must-not-be-logged';
  assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'docs/指南.md' }, 101));
  assertToolOk(await tool(ctx, 'search_content', { project: 'p1', path: '.', query }, 102));
  assertToolOk(await tool(ctx, 'get_file_hash', { project: 'p1', path: 'docs/指南.md' }, 103));
  const text = await fsp.readFile(w.auditPath, 'utf8');
  const rows = text.trim().split(/\r?\n/).map(JSON.parse);
  assert.equal(rows.length, 3);
  for (const row of rows) {
    assert.equal(typeof row.ts, 'string');
    assert.match(row.rev, /^[0-9a-f]{24}$/);
    assert.match(row.request, /^[0-9a-f]{16}$/);
    assert.match(row.target, /^(project-sha256:|batch:|index:|policy-|server-|audit-)/);
    assert.equal(row.bytes > 0, true);
  }
  assert.equal(rows.some(r => r.sha256), true);
  assert.equal(rows.find(r => r.tool === 'search_content').query.length, 12);
  assert.doesNotMatch(text, /needle|synthetic-query-that-must-not-be-logged|docs\\\\指南|指南\.md|Bearer|SYNTHETIC_TOKEN/);
  // These digits can legitimately occur in an ISO millisecond timestamp or
  // digest. Verify the request field's exact irreversible representation.
  assert.deepEqual(rows.map(row => row.request), [101, 102, 103].map(id =>
    createHash('sha256').update(String(id)).digest('hex').slice(0, 16)));
});

test('audit summary is aggregate-only and rotation preserves evidence', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const audit = new AuditLog(w.auditPath, 260);
  for (let i = 0; i < 6; i++) {
    await audit.write({ ts: new Date().toISOString(), tool: 'read_file', decision: 'allow', status: 'ok', project: 'p1', target: 'project-sha256:abc', bytes: 100, error: null });
  }
  const rotation = (await fsp.readdir(w.base)).filter(name => /^audit-.*\.jsonl$/.test(name));
  assert.ok(rotation.length >= 2, `expected rotated files, got ${rotation.length}`);
  const currentRows = (await fsp.readFile(w.auditPath, 'utf8')).trim().split(/\r?\n/);
  assert.ok(currentRows.length >= 1);
  const summary = await audit.summary();
  assert.equal(summary.records >= 6, true);
  assert.equal(summary.byTool.read_file >= 6, true);
  assert.equal(summary.byDecision.allow >= 6, true);
  assert.equal(/abc|project-sha256/.test(JSON.stringify(summary)), false);
  assert.match(summary.note, /no file contents/);
});

test('audit write failure does not turn a successful read into an error', async t => {
  const w = await makeWorkspace();
  t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const ctx = makeCtx(w);
  await fsp.mkdir(w.auditPath);
  const read = assertToolOk(await tool(ctx, 'read_file', { project: 'p1', path: 'src.js' }));
  assert.match(read.content, /needle/);
  const info = assertToolOk(await tool(ctx, 'get_server_info'));
  assert.equal(info.audit.lastWriteError !== null, true);
});
