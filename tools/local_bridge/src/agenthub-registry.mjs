import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { err, shortHash, relWithinCI } from './util.mjs';

export const AGENTHUB_SCHEMA = 'agenthub.panel.projects/1';

function normalizeRel(value) {
  if (typeof value !== 'string' || value.length === 0 || value.length > 512) throw err('E_POLICY', 'Registry project path must be a 1-512 character string.');
  const rel = value.replace(/\//g, '\\');
  if (/^[a-z]:/i.test(rel) || rel.startsWith('\\\\') || rel.includes(':')) throw err('E_POLICY', 'Registry project paths must be relative to releaseRoot.');
  const parts = rel.split('\\').filter(Boolean);
  if (parts.includes('..')) throw err('E_POLICY', 'Registry project paths must not contain parent traversal.');
  if (parts.length === 0) throw err('E_POLICY', 'Registry project path must not be empty.');
  return parts.join('\\');
}

export async function loadAgentHubProjects(options) {
  const { registryPath, releaseRoot, includeUnregistered = false, idPrefix = 'ah' } = options;
  if (typeof registryPath !== 'string' || !path.win32.isAbsolute(registryPath)) throw err('E_POLICY', 'agentHub.registry must be an absolute path.');
  if (typeof releaseRoot !== 'string' || !path.win32.isAbsolute(releaseRoot)) throw err('E_POLICY', 'agentHub.releaseRoot must be an absolute path.');
  if (!/^[a-z0-9][a-z0-9_-]{0,15}$/.test(idPrefix)) throw err('E_POLICY', 'agentHub.idPrefix must be a short lowercase identifier.');
  let bytes;
  try { bytes = await fsp.readFile(registryPath); }
  catch { throw err('E_POLICY', 'AgentHub registry is missing or unreadable.'); }
  let raw;
  try { raw = JSON.parse(bytes.toString('utf8')); }
  catch { throw err('E_POLICY', 'AgentHub registry is not valid JSON.'); }
  if (!raw || raw.schema !== AGENTHUB_SCHEMA || !Array.isArray(raw.projects)) throw err('E_POLICY', `AgentHub registry schema must be ${AGENTHUB_SCHEMA}.`);
  const rootReal = await fsp.realpath(releaseRoot);
  const seen = new Set();
  const projects = [];
  const skipped = [];
  for (const item of raw.projects) {
    try {
      if (!item || typeof item !== 'object') throw err('E_POLICY', 'Registry project entry must be an object.');
      if (item.registered === false && !includeUnregistered) { skipped.push({ reason: 'unregistered' }); continue; }
      const rel = normalizeRel(item.path);
      const abs = path.resolve(releaseRoot, rel);
      if (relWithinCI(rootReal, abs) === null) throw err('E_POLICY', 'Registry project escapes releaseRoot.');
      const key = abs.toLowerCase();
      if (seen.has(key)) { skipped.push({ reason: 'duplicate' }); continue; }
      const stat = await fsp.lstat(abs);
      if (!stat.isDirectory() || stat.isSymbolicLink()) throw err('E_POLICY', 'Registry project must be an ordinary existing directory.');
      const real = await fsp.realpath(abs);
      if (relWithinCI(rootReal, real) === null) throw err('E_POLICY', 'Registry project resolves outside releaseRoot.');
      seen.add(key);
      const displayName = typeof item.display_name === 'string' && item.display_name.trim() ? item.display_name.trim().slice(0, 120) : rel;
      projects.push({
        id: `${idPrefix}-${shortHash(real.toLowerCase(), 8)}`,
        displayName,
        rootPath: real,
        source: 'agenthub-registry',
        registryRel: rel,
        registered: item.registered !== false,
        goal: typeof item.goal === 'string' ? item.goal.slice(0, 500) : null
      });
    } catch (e) {
      skipped.push({ reason: e.code || 'invalid', message: e.message });
    }
  }
  if (projects.length > 200) throw err('E_POLICY', 'AgentHub registry exposes more than 200 projects; narrow it before authorizing.');
  return {
    projects,
    skipped,
    revision: shortHash(bytes, 24),
    registryPath,
    releaseRoot: rootReal,
    totalEntries: raw.projects.length
  };
}
