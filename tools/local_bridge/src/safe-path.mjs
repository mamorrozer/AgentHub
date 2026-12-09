import fsp from 'node:fs/promises';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { err, isWindowsSpecial, driveAbsolute, relWithinCI } from './util.mjs';
import { isSensitiveRel, isSensitiveSegment } from './filters.mjs';

// Preserve Windows 64-bit file IDs exactly, while keeping public sizes and
// timestamps JSON-compatible. Nanosecond fields retain change-detection precision.
export function precisionStat(stat) {
  const result = {...stat};
  for (const key of Object.keys(result)) {
    if (typeof result[key] === 'bigint') {
      result[key] = ['dev', 'ino'].includes(key) || key.endsWith('Ns') ? String(result[key]) : Number(result[key]);
    }
  }
  for (const name of ['atime', 'mtime', 'ctime', 'birthtime']) {
    result[name + 'Ms'] = Number(stat[name + 'Ns'] / 1000000000n) * 1000 + Number(stat[name + 'Ns'] % 1000000000n) / 1e6;
    result[name] = new Date(result[name + 'Ms']);
  }
  for (const method of ['isFile', 'isDirectory', 'isSymbolicLink']) result[method] = stat[method].bind(stat);
  return result;
}
export async function identityStat(file) { return precisionStat(await fsp.lstat(file, {bigint:true})); }
async function handleStat(handle) { return precisionStat(await handle.stat({bigint:true})); }

const execFileAsync = promisify(execFile);
const PROBE = process.env.AH_LB_REPARSE_PROBE === 'fsutil';
const RESERVED = /^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$/i;

function rootGuardDirs() {
  const env = process.env;
  return {
    exact: [env.USERPROFILE, 'C:\\Users', 'C:\\'].filter(Boolean).map(p => path.resolve(p).toLowerCase()),
    tree: [env.SystemRoot, env.ProgramFiles, env['ProgramFiles(x86)'], env.ProgramData].filter(Boolean).map(p => path.resolve(p).toLowerCase())
  };
}

export function validateRootString(value) {
  if (typeof value !== 'string' || value.length === 0 || value.length > 4096) throw err('E_POLICY', 'Each root must be a non-empty path string.');
  if (!path.win32.isAbsolute(value) || !driveAbsolute(value) || isWindowsSpecial(value)) throw err('E_POLICY', 'Each root must be an absolute local drive path.');
  if (/[\x00-\x1f]/.test(value)) throw err('E_POLICY', 'Control characters are not allowed in roots.');
  if (value.slice(2).includes(':')) throw err('E_POLICY', 'Alternate data stream paths are not allowed in roots.');
  const absolute = path.resolve(value);
  const driveRoot = path.win32.parse(absolute).root;
  if (absolute.toLowerCase() === path.resolve(driveRoot).toLowerCase()) throw err('E_POLICY', 'Drive roots cannot be authorized.');
  const guarded = rootGuardDirs();
  for (const exact of guarded.exact) {
    if (absolute.toLowerCase() === exact) throw err('E_POLICY', 'Drive, profile, and system roots cannot be authorized.');
  }
  for (const tree of guarded.tree) {
    if (absolute.toLowerCase() === tree || absolute.toLowerCase().startsWith(tree + '\\')) throw err('E_POLICY', 'System and program directories cannot be authorized.');
  }
  for (const part of path.relative(driveRoot, absolute).split(path.sep).filter(Boolean)) {
    if (/[. ]$/.test(part)) throw err('E_POLICY', 'Root segments must not end with a dot or space.');
    if (RESERVED.test(part)) throw err('E_POLICY', 'Reserved device names are not allowed in roots.');
  }
  return absolute;
}

export async function validateRoot(value, alias, filters) {
  const input = validateRootString(value);
  let stat;
  try { stat = await identityStat(input); }
  catch { throw err('E_POLICY', 'Each authorized root must already exist.'); }
  if (!stat.isDirectory() || stat.isSymbolicLink()) throw err('E_POLICY', 'Each authorized root must be an ordinary directory, not a link or junction.');
  const real = await fsp.realpath(input);
  if (real.toLowerCase() !== input.toLowerCase()) throw err('E_POLICY', 'Authorized roots must not traverse a reparse point.');
  if (isSensitiveRel(path.relative(path.win32.parse(real).root, real), filters)) throw err('E_POLICY', 'A sensitive path cannot be authorized as a root.');
  return { alias, path: real, dev: stat.dev, ino: stat.ino, realPath: real, source: value };
}

export function normalizeRequestPath(input) {
  if (typeof input !== 'string' || input.length === 0 || input.length > 4096) throw err('E_ARGUMENT', 'path must be a non-empty string of at most 4096 characters.');
  if (/[\x00-\x1f]/.test(input)) throw err('E_PATH', 'Control characters are not allowed in paths.');
  let value = input.replace(/\//g, '\\');
  if (isWindowsSpecial(value)) throw err('E_PATH', 'UNC, device, and extended-length paths are denied.');
  const absolute = driveAbsolute(value);
  if (absolute) {
    if (value.slice(2).includes(':')) throw err('E_PATH', 'Alternate data stream paths are denied.');
  } else {
    if (value.includes(':')) throw err('E_PATH', 'Alternate data stream and drive-relative paths are denied.');
  }
  const parts = value.split('\\');
  const kept = [];
  for (const part of parts) {
    if (part === '' || part === '.') continue;
    if (part === '..') throw err('E_PATH', 'Parent traversal segments are denied.');
    if (/[. ]$/.test(part)) throw err('E_PATH', 'Path segments ending with a dot or space are denied.');
    if (RESERVED.test(part)) throw err('E_PATH', 'Reserved device names are denied.');
    kept.push(part);
  }
  value = kept.join('\\');
  return { input, value, absolute };
}

function chooseRoot(project, input, rootAlias) {
  if (input.absolute) {
    for (const root of project.roots) {
      const rel = relWithinCI(root.path, input.value);
      if (rel !== null) return { root, rel };
    }
    throw err('E_DENIED', 'Target is outside every authorized root of this project.');
  }
  if (rootAlias !== undefined && rootAlias !== null && rootAlias !== '') {
    const root = project.roots.find(r => r.alias === rootAlias);
    if (!root) throw err('E_ROOT', 'Unknown root alias for this project.');
    return { root, rel: input.value };
  }
  const first = input.value.split('\\')[0];
  const aliasRoot = project.roots.find(r => r.alias === first);
  if (aliasRoot && input.value.includes('\\')) return { root: aliasRoot, rel: input.value.slice(first.length + 1) };
  if (project.roots.length === 1) return { root: project.roots[0], rel: input.value };
  throw err('E_ROOT', 'This project has multiple roots; pass root or prefix the path with a root alias.');
}

async function hasReparsePoint(target) {
  if (!PROBE) return false;
  try {
    const { stdout } = await execFileAsync('fsutil.exe', ['reparsepoint', 'query', target], { timeout: 3000, windowsHide: true });
    return /reparse\s+tag/i.test(stdout) || /重分析/i.test(stdout);
  } catch (e) {
    return /reparse\s+tag/i.test(String(e.stdout || '')) || /重分析/i.test(String(e.stdout || ''));
  }
}

function sameIdentity(a, b) {
  return a.dev === b.dev && a.ino === b.ino && a.size === b.size && a.mtimeMs === b.mtimeMs && a.birthtimeMs === b.birthtimeMs && a.mode === b.mode && a.mtimeNs === b.mtimeNs && a.birthtimeNs === b.birthtimeNs;
}

export function assertSameFile(a, b) {
  if (!b.isFile()) throw err('E_CHANGED', 'Target is no longer an ordinary file.');
  if (b.nlink > 1) throw err('E_HARDLINK', 'Files with multiple hard links are denied.');
  if (!sameIdentity(a, b)) throw err('E_CHANGED', 'File identity or metadata changed during the operation.');
}

export function assertSameDirectory(a, b) {
  if (!b.isDirectory() || b.isSymbolicLink()) throw err('E_CHANGED', 'Directory identity changed during the operation.');
  if (a.dev !== b.dev || a.ino !== b.ino) throw err('E_CHANGED', 'Directory identity changed during the operation.');
}

export function assertStable(before, after) {
  assertSameFile(before, after);
}

export async function inspectPath(project, root, abs, rel, want = 'any', filters) {
  if (rel.length === 0) {
    if (want === 'file') throw err('E_TYPE', 'A regular file is required.');
    const stat = await identityStat(root.path);
    if (!stat.isDirectory() || stat.isSymbolicLink()) throw err('E_REPARSE', 'The authorized root is not an ordinary directory.');
    return { abs: root.path, rel: '', root, alias: root.alias, stat, real: root.realPath };
  }
  if (isSensitiveRel(rel, filters)) throw err('E_SENSITIVE', 'Target is denied by the sensitive-path policy.');
  let current = root.path;
  const parts = rel.split(path.sep).filter(Boolean);
  let firstStat = null;
  for (let i = 0; i < parts.length; i++) {
    current = path.join(current, parts[i]);
    let stat;
    try { stat = await identityStat(current); }
    catch (e) { if (e.code === 'ENOENT') throw err('E_NOT_FOUND', 'Target does not exist.'); throw e; }
    if (stat.isSymbolicLink()) throw err('E_REPARSE', 'Symbolic links and junctions are denied.');
    if (await hasReparsePoint(current)) throw err('E_REPARSE', 'Reparse points are denied.');
    if (i < parts.length - 1) {
      if (!stat.isDirectory()) throw err('E_NOT_DIRECTORY', 'A path component is not a directory.');
    } else {
      if (!stat.isFile() && !stat.isDirectory()) throw err('E_TYPE', 'Only ordinary files and directories are supported.');
      if (stat.isFile() && stat.nlink > 1) throw err('E_HARDLINK', 'Files with multiple hard links are denied.');
      if (want === 'file' && !stat.isFile()) throw err('E_TYPE', 'A regular file is required.');
      if (want === 'directory' && !stat.isDirectory()) throw err('E_TYPE', 'A directory is required.');
      firstStat = stat;
    }
  }
  const real = await fsp.realpath(abs);
  const realRel = relWithinCI(root.realPath, real);
  if (realRel === null) throw err('E_REPARSE_ESCAPE', 'Target resolves outside the authorized root.');
  if (realRel.toLowerCase() !== rel.toLowerCase()) throw err('E_REPARSE_ALIAS', 'Target resolves through a reparse alias.');
  if (isSensitiveRel(realRel, filters)) throw err('E_SENSITIVE', 'Resolved target is denied by the sensitive-path policy.');
  const finalStat = await identityStat(abs);
  if (finalStat.isSymbolicLink()) throw err('E_REPARSE', 'Symbolic links and junctions are denied.');
  if (!sameIdentity(firstStat, finalStat)) throw err('E_CHANGED', 'Target changed while its path was being validated.');
  return { abs, rel: realRel, root, alias: root.alias, stat: finalStat, real };
}

export async function resolveTarget(project, input, options = {}) {
  const { rootAlias, want = 'any' } = options;
  const filters = options.filters;
  const normalized = normalizeRequestPath(input);
  const { root, rel } = chooseRoot(project, normalized, rootAlias);
  const abs = path.resolve(root.path, rel);
  if (relWithinCI(root.path, abs) === null) throw err('E_DENIED', 'Target escapes the authorized root.');
  return inspectPath(project, root, abs, rel, want, filters);
}

export async function readStable(info, maxBytes) {
  if (info.stat.size > maxBytes) throw err('E_TOO_LARGE', 'File exceeds the configured read size limit.');
  const handle = await fsp.open(info.abs, 'r');
  try {
    const before = await handleStat(handle);
    assertSameFile(info.stat, before);
    if (before.size > maxBytes) throw err('E_TOO_LARGE', 'File exceeds the configured read size limit.');
    const buffer = Buffer.allocUnsafe(Math.min(maxBytes, before.size + 1));
    let total = 0;
    while (true) {
      const chunkSize = Math.min(64 * 1024, buffer.length - total);
      if (chunkSize <= 0) throw err('E_TOO_LARGE', 'File exceeds the configured read size limit.');
      const { bytesRead } = await handle.read(buffer, total, chunkSize, total);
      if (bytesRead === 0) break;
      total += bytesRead;
      if (total > maxBytes) throw err('E_TOO_LARGE', 'File exceeds the configured read size limit.');
    }
    const data = buffer.subarray(0, total);
    const after = await handleStat(handle);
    assertSameFile(before, after);
    const current = await identityStat(info.abs);
    assertSameFile(after, current);
    return { data, stat: after };
  } finally { await handle.close(); }
}

export async function hashStable(info, maxBytes) {
  if (info.stat.size > maxBytes) throw err('E_TOO_LARGE', 'File exceeds the configured hash size limit.');
  const crypto = await import('node:crypto');
  const handle = await fsp.open(info.abs, 'r');
  try {
    const before = await handleStat(handle);
    assertSameFile(info.stat, before);
    const hash = crypto.createHash('sha256');
    const buffer = Buffer.allocUnsafe(64 * 1024);
    let total = 0;
    while (true) {
      const { bytesRead } = await handle.read(buffer, 0, buffer.length, total);
      if (bytesRead === 0) break;
      total += bytesRead;
      if (total > maxBytes) throw err('E_TOO_LARGE', 'File exceeds the configured hash size limit.');
      hash.update(buffer.subarray(0, bytesRead));
    }
    const after = await handleStat(handle);
    assertSameFile(before, after);
    const current = await identityStat(info.abs);
    assertSameFile(after, current);
    return { sha256: hash.digest('hex'), size: total, stat: after };
  } finally { await handle.close(); }
}

export function decodeText(buf) {
  if (buf.length >= 2 && buf[0] === 0xff && buf[1] === 0xfe) return buf.subarray(2).toString('utf16le');
  if (buf.length >= 2 && buf[0] === 0xfe && buf[1] === 0xff) {
    const swapped = Buffer.from(buf.subarray(2));
    for (let i = 0; i + 1 < swapped.length; i += 2) [swapped[i], swapped[i + 1]] = [swapped[i + 1], swapped[i]];
    return swapped.toString('utf16le');
  }
  if (buf.includes(0)) throw err('E_BINARY', 'Binary files are not supported by the text reader.');
  const body = buf.subarray(buf.length >= 3 && buf[0] === 0xef && buf[1] === 0xbb && buf[2] === 0xbf ? 3 : 0);
  try { return new TextDecoder('utf-8', { fatal: true }).decode(body); }
  catch {
    try {
      const gb = new TextDecoder('gb18030', { fatal: true }).decode(body);
      if (/[\u3400-\u9fff]/.test(gb)) return gb;
    } catch { /* fall through */ }
    return new TextDecoder('windows-1252').decode(body);
  }
}

export async function walkBounded({ project, root, startAbs, startRel, depth, maxEntries, maxMs, filters, visit }) {
  const deadline = Date.now() + maxMs;
  const stats = { entries: 0, skippedSensitive: 0, skippedReparse: 0, skippedHardlink: 0, skippedOther: 0, truncated: false };
  const startStat = await identityStat(startAbs);
  if (!startStat.isDirectory() || startStat.isSymbolicLink()) throw err('E_REPARSE', 'Search root is not an ordinary directory.');
  const realStart = await fsp.realpath(startAbs);
  const realRel = relWithinCI(root.realPath, realStart);
  if (realRel === null || realRel.toLowerCase() !== startRel.toLowerCase()) throw err('E_REPARSE_ALIAS', 'Search root resolves through a reparse alias.');

  async function walk(dir, rel, level) {
    if (Date.now() > deadline) throw err('E_TIMEOUT', 'Operation exceeded its time limit.');
    const before = await identityStat(dir);
    if (!before.isDirectory() || before.isSymbolicLink()) throw err('E_REPARSE', 'A searched directory is not ordinary.');
    const entries = await fsp.readdir(dir, { withFileTypes: true });
    for (const entry of entries) {
      if (Date.now() > deadline) throw err('E_TIMEOUT', 'Operation exceeded its time limit.');
      if (stats.entries >= maxEntries) { stats.truncated = true; return false; }
      if (isSensitiveSegment(entry.name, filters)) { stats.skippedSensitive++; continue; }
      const abs = path.join(dir, entry.name);
      const childRel = rel ? path.join(rel, entry.name) : entry.name;
      let stat;
      try { stat = await identityStat(abs); } catch { stats.skippedOther++; continue; }
      if (stat.isSymbolicLink()) { stats.skippedReparse++; continue; }
      if (await hasReparsePoint(abs)) { stats.skippedReparse++; continue; }
      if (stat.isFile() && stat.nlink > 1) { stats.skippedHardlink++; continue; }
      if (!stat.isFile() && !stat.isDirectory()) { stats.skippedOther++; continue; }
      stats.entries++;
      const outcome = await visit({ abs, rel: childRel, stat, root, alias: root.alias, level });
      if (outcome === false) return false;
      if (stat.isDirectory() && level < depth) {
        if (stats.entries >= maxEntries) { stats.truncated = true; return false; }
        const realChild = await fsp.realpath(abs);
        const childRealRel = relWithinCI(root.realPath, realChild);
        if (childRealRel === null || childRealRel.toLowerCase() !== childRel.toLowerCase()) throw err('E_REPARSE_ALIAS', 'A searched directory resolves through a reparse alias.');
        if (await walk(abs, childRel, level + 1) === false) return false;
      }
    }
    assertSameDirectory(before, await identityStat(dir));
    return true;
  }
  await walk(startAbs, startRel, 1);
  return stats;
}
