import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { err, shortHash, sha256Hex } from './util.mjs';
import { walkBounded, resolveTarget, hashStable, readStable, decodeText } from './safe-path.mjs';
import { scanContent } from './filters.mjs';

async function readTextAndHash(target, maxBytes, filters) {
  const { data, stat } = await readStable(target, maxBytes);
  const text = decodeText(data);
  if (scanContent(text, filters)) throw err('E_SENSITIVE', 'File content matched the sensitive-content policy.');
  return { sha256: sha256Hex(data), size: data.length, stat, text };
}

export const INDEX_SCHEMA = 'ah-lb.index/2';

function rootsSignature(project) {
  return shortHash(project.roots.map(r => `${r.alias}:${r.path.toLowerCase()}`).join('|'), 16);
}

function keyOf(alias, rel) {
  return `${alias}/${rel.replace(/\\/g, '/')}`;
}

async function atomicWrite(file, text) {
  await fsp.mkdir(path.dirname(file), { recursive: true });
  const tmp = `${file}.tmp-${crypto.randomBytes(6).toString('hex')}`;
  await fsp.writeFile(tmp, text, 'utf8');
  try { await fsp.rename(tmp, file); }
  catch (e) {
    if (e.code !== 'EEXIST' && e.code !== 'EPERM') throw e;
    await fsp.rm(file, { force: true });
    await fsp.rename(tmp, file);
  }
}

export function indexFileFor(storeDir, projectId) {
  return path.join(storeDir, `${projectId}.json`);
}

export async function buildIndex({ project, storeDir, policyRevision }) {
  const started = Date.now();
  const deadline = started + project.index.maxMs;
  const entries = [];
  const stats = { files: 0, dirs: 0, bytes: 0, skippedSensitive: 0, skippedLarge: 0, skippedOther: 0, truncated: false };
  for (const root of project.roots) {
    const walkStats = await walkBounded({
      project, root, startAbs: root.path, startRel: '', depth: project.limits.maxDepth,
      maxEntries: project.index.maxFiles + 1000, maxMs: Math.max(1, deadline - Date.now()), filters: project.filters,
      visit: async ({ abs, rel, stat }) => {
        if (Date.now() > deadline) throw err('E_TIMEOUT', 'Index build exceeded its time limit.');
        if (stat.isDirectory()) {
          entries.push({ key: keyOf(root.alias, rel), alias: root.alias, rel: rel.replace(/\\/g, '/'), type: 'directory', size: 0, mtimeMs: stat.mtimeMs, sha256: null });
          stats.dirs++;
          return true;
        }
        if (stats.files >= project.index.maxFiles) { stats.truncated = true; return false; }
        if (stat.size > project.limits.maxFileBytes) { stats.skippedLarge++; stats.files++; return true; }
        if (stats.bytes + stat.size > project.index.maxTotalBytes) { stats.truncated = true; return false; }
        let hashed;
        try {
          const target = await resolveTarget(project, abs, { want: 'file', filters: project.filters });
          hashed = await readTextAndHash(target, project.limits.maxFileBytes, project.filters);
        } catch (e) {
          if (['E_SENSITIVE', 'E_REPARSE', 'E_HARDLINK', 'E_CHANGED', 'E_TOO_LARGE', 'E_BINARY'].includes(e.code)) { stats.skippedOther++; stats.files++; return true; }
          throw e;
        }
        entries.push({ key: keyOf(root.alias, rel), alias: root.alias, rel: rel.replace(/\\/g, '/'), type: 'file', size: hashed.size, mtimeMs: hashed.stat.mtimeMs, sha256: hashed.sha256 });
        stats.files++;
        stats.bytes += hashed.size;
        return true;
      }
    });
    stats.skippedSensitive += walkStats.skippedSensitive;
    stats.skippedOther += walkStats.skippedReparse + walkStats.skippedHardlink + walkStats.skippedOther;
    if (walkStats.truncated) stats.truncated = true;
    if (Date.now() > deadline) { stats.truncated = true; break; }
  }
  const index = {
    schema: INDEX_SCHEMA,
    projectId: project.id,
    policyRevision,
    rootsSignature: rootsSignature(project),
    generatedAt: new Date().toISOString(),
    entries,
    stats: { ...stats, elapsedMs: Date.now() - started }
  };
  const file = indexFileFor(storeDir, project.id);
  await atomicWrite(file, JSON.stringify(index));
  return { ...index, indexHash: shortHash(JSON.stringify(index), 24), file };
  }

export async function loadIndex(storeDir, projectId, policyRevision) {
  const file = indexFileFor(storeDir, projectId);
  let text;
  try { text = await fsp.readFile(file, 'utf8'); }
  catch (e) { if (e.code === 'ENOENT') return null; throw e; }
  let index;
  try { index = JSON.parse(text); } catch { throw err('E_INDEX', 'Index file is corrupt.'); }
  if (!index || index.schema !== INDEX_SCHEMA || index.projectId !== projectId) throw err('E_INDEX', 'Index file does not belong to this project.');
  if (index.policyRevision !== policyRevision) throw err('E_INDEX_STALE', 'Authorization changed after the index was built; rebuild the index.');
  return index;
}

export async function diffIndex({ project, index, deep = false, limit = 200 }) {
  if (!index || index.rootsSignature !== rootsSignature(project)) throw err('E_INDEX_STALE', 'Project roots changed after the index was built; rebuild the index.');
  const oldMap = new Map(index.entries.map(e => [e.key, e]));
  const current = new Map();
  const restricted = new Set();
  const hashedKeys = [];
  for (const root of project.roots) {
    await walkBounded({
      project, root, startAbs: root.path, startRel: '', depth: project.limits.maxDepth,
      maxEntries: project.index.maxFiles + 1000, maxMs: project.index.maxMs, filters: project.filters,
      visit: async ({ abs, rel, stat }) => {
        const key = keyOf(root.alias, rel);
        if (stat.isDirectory()) { current.set(key, { key, alias: root.alias, rel: rel.replace(/\\/g, '/'), type: 'directory', size: 0, mtimeMs: stat.mtimeMs, sha256: null }); return true; }
        if (stat.size > project.limits.maxFileBytes) { restricted.add(key); return true; }
        let sha256 = null;
        const old = oldMap.get(key);
        if (deep || !old || old.sha256 === null || old.size !== stat.size || old.mtimeMs !== stat.mtimeMs) {
          try {
            const target = await resolveTarget(project, abs, { want: 'file', filters: project.filters });
            sha256 = (await readTextAndHash(target, project.limits.maxFileBytes, project.filters)).sha256;
            hashedKeys.push(key);
          } catch (e) { if (['E_SENSITIVE', 'E_REPARSE', 'E_HARDLINK', 'E_CHANGED', 'E_TOO_LARGE', 'E_BINARY'].includes(e.code)) { restricted.add(key); return true; } throw e; }
        }
        current.set(key, { key, alias: root.alias, rel: rel.replace(/\\/g, '/'), type: 'file', size: stat.size, mtimeMs: stat.mtimeMs, sha256: sha256 ?? old?.sha256 ?? null });
        return true;
      }
    });
  }
  const added = [];
  const modified = [];
  const removed = [];
  let unchanged = 0;
  for (const [key, cur] of current) {
    const old = oldMap.get(key);
    if (!old) { if (cur.type === 'file' && cur.sha256 === null) restricted.add(key); else added.push(cur); continue; }
    if (cur.type !== old.type) { modified.push(cur); continue; }
    if (cur.type === 'file') {
      if (cur.sha256 !== old.sha256) modified.push(cur);
      else if (cur.size !== old.size || cur.mtimeMs !== old.mtimeMs) modified.push(cur);
      else unchanged++;
    } else unchanged++;
  }
  for (const [key, old] of oldMap) if (!current.has(key) && !restricted.has(key)) removed.push(old);
  const cap = (rows) => rows.slice(0, limit).map(row => ({ ...row, path: row.key }));
  const truncated = added.length > limit || modified.length > limit || removed.length > limit;
  return {
    added: cap(added), modified: cap(modified), removed: cap(removed),
    restricted: [...restricted].slice(0, limit),
    counts: { added: added.length, modified: modified.length, removed: removed.length, restricted: restricted.size, unchanged, scanned: current.size },
    truncated, deep, rehashed: hashedKeys.length, indexGeneratedAt: index.generatedAt
  };
}

export function searchIndex(index, query, limit = 200) {
  const needle = query.toLowerCase();
  const rows = [];
  for (const entry of index.entries) {
    if (!entry.rel.toLowerCase().includes(needle)) continue;
    rows.push({ path: entry.key, type: entry.type, size: entry.size, sha256: entry.sha256 });
    if (rows.length >= limit) break;
  }
  return { matches: rows, truncated: rows.length >= limit, indexGeneratedAt: index.generatedAt };
}

export async function verifyIndexedFile(project, index, relPath) {
  const entry = index.entries.find(e => e.key === relPath);
  if (!entry || entry.type !== 'file') throw err('E_NOT_FOUND', 'Path is not an indexed file.');
  const target = await resolveTarget(project, entry.alias + '\\' + entry.rel.replace(/\//g, '\\'), { want: 'file', filters: project.filters });
  const hashed = await hashStable(target, project.limits.maxFileBytes);
  return { path: entry.key, indexedSha256: entry.sha256, currentSha256: hashed.sha256, match: entry.sha256 === hashed.sha256, size: hashed.size };
}
