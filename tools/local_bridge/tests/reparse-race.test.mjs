import { test, assert, fsp, path, makeWorkspace, writeConfig, makeCtx, tool, assertToolError } from './helpers.mjs';
import { assertSameFile, assertSameDirectory, validateRoot } from '../src/safe-path.mjs';
import { compileFilters } from '../src/filters.mjs';
import { runSession, legacyInit } from './stdio-client.mjs';

function statLike(base, overrides = {}) {
  return {
    dev: base.dev, ino: base.ino, size: base.size, mtimeMs: base.mtimeMs, birthtimeMs: base.birthtimeMs,
    mode: base.mode, nlink: base.nlink ?? 1,
    ...overrides,
    isFile: () => overrides.file ?? true,
    isDirectory: () => overrides.dir ?? false,
    isSymbolicLink: () => false
  };
}

test('identity checks reject size, mtime, inode, mode, and type drift', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const base = await fsp.stat(path.join(w.project, 'src.js'));
  assert.doesNotThrow(() => assertSameFile(base, statLike(base)));
  for (const patch of [{ size: base.size + 1 }, { mtimeMs: base.mtimeMs + 1 }, { ino: base.ino + Math.max(1, Math.abs(base.ino) * Number.EPSILON) }, { mode: base.mode ^ 1 }, { nlink: 2 }]) {
    assert.throws(() => assertSameFile(base, statLike(base, patch)), e => e.code === 'E_CHANGED' || e.code === 'E_HARDLINK', JSON.stringify(patch));
  }
  assert.throws(() => assertSameFile(base, statLike(base, { file: false })), e => e.code === 'E_CHANGED');
  const dir = await fsp.stat(w.project);
  assert.doesNotThrow(() => assertSameDirectory(dir, statLike(dir, { dir: true })));
  assert.throws(() => assertSameDirectory(dir, statLike(dir, { dir: true, ino: dir.ino + Math.max(1, Math.abs(dir.ino) * Number.EPSILON) })), e => e.code === 'E_CHANGED');
});

test('fsutil reparse probe rejects a junction and still allows ordinary files', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  await writeConfig(w);
  const junction = path.join(w.project, 'junction');
  try { await fsp.symlink(w.outside, junction, 'junction'); }
  catch (e) { t.skip(`junction creation unavailable: ${e.code}`); return; }
  const env = { AH_LB_REPARSE_PROBE: 'fsutil' };
  const session = await runSession(w.configPath, [
    legacyInit(1, '2025-11-25'),
    { jsonrpc: '2.0', method: 'notifications/initialized' },
    { jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name: 'read_file', arguments: { project: 'p1', path: 'junction/private.txt' } } },
    { jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: 'read_file', arguments: { project: 'p1', path: 'src.js' } } }
  ], { env });
  assert.equal(session.responses[1].result.isError, true);
  assert.match(session.responses[1].result.content[0].text, /E_REPARSE/);
  assert.equal(session.responses[2].result.isError, false);
});

test('roots that are themselves junctions are rejected', async t => {
  const w = await makeWorkspace(); t.after(() => fsp.rm(w.base, { recursive: true, force: true }));
  const linkRoot = path.join(w.base, 'link-root');
  try { await fsp.symlink(w.project, linkRoot, 'junction'); }
  catch (e) { t.skip(`junction creation unavailable: ${e.code}`); return; }
  await assert.rejects(() => validateRoot(linkRoot, 'root1', compileFilters({})), e => e.code === 'E_POLICY');
});
