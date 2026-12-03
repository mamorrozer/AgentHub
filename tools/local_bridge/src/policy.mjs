import fsp from 'node:fs/promises';
import path from 'node:path';
import { err, shortHash, DEFAULT_LIMITS, HARD_LIMITS, relWithinCI } from './util.mjs';
import { compileFilters } from './filters.mjs';
import { validateRoot } from './safe-path.mjs';
import { loadAgentHubProjects } from './agenthub-registry.mjs';

export const CONFIG_SCHEMA = 'ah-lb.config/2';
const ID_RE = /^[a-z0-9][a-z0-9_-]{1,31}$/;
const ALIAS_RE = /^[a-z0-9][a-z0-9_-]{0,15}$/;

function emptyPolicy(reason = null) {
  return {
    revision: 'empty',
    exists: false,
    failClosed: false,
    error: reason,
    projects: [],
    projectErrors: [],
    defaults: { limits: { ...DEFAULT_LIMITS }, filters: compileFilters({}) },
    agentHub: null,
    loadedAt: new Date().toISOString()
  };
}

function mergeLimits(raw, base) {
  if (raw === undefined) return { ...base };
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw err('E_POLICY', 'limits must be an object.');
  const out = { ...base };
  for (const [key, value] of Object.entries(raw)) {
    if (!(key in DEFAULT_LIMITS)) throw err('E_POLICY', `Unknown limit: ${key}`);
    if (!Number.isSafeInteger(value) || value < 1 || value > HARD_LIMITS[key]) throw err('E_POLICY', `Invalid or excessive limit: ${key}`);
    out[key] = value;
  }
  return out;
}

function mergeFilterRaw(base, extra) {
  const b = base && typeof base === 'object' ? base : {};
  const e = extra && typeof extra === 'object' && !Array.isArray(extra) ? extra : {};
  return {
    contentGuard: e.contentGuard ?? b.contentGuard,
    denyNames: [...(Array.isArray(b.denyNames) ? b.denyNames : []), ...(Array.isArray(e.denyNames) ? e.denyNames : [])],
    denyExtensions: [...(Array.isArray(b.denyExtensions) ? b.denyExtensions : []), ...(Array.isArray(e.denyExtensions) ? e.denyExtensions : [])],
    denyContentPatterns: [...(Array.isArray(b.denyContentPatterns) ? b.denyContentPatterns : []), ...(Array.isArray(e.denyContentPatterns) ? e.denyContentPatterns : [])]
  };
}

function normalizeIndex(raw) {
  const source = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
  const out = {
    enabled: source.enabled === undefined ? true : source.enabled,
    maxFiles: source.maxFiles ?? 5000,
    maxTotalBytes: source.maxTotalBytes ?? 64 * 1024 * 1024,
    maxFileBytes: source.maxFileBytes ?? 8 * 1024 * 1024,
    maxMs: source.maxMs ?? 30_000
  };
  if (typeof out.enabled !== 'boolean') throw err('E_POLICY', 'index.enabled must be a boolean.');
  const caps = { maxFiles: 50_000, maxTotalBytes: 1024 * 1024 * 1024, maxFileBytes: 32 * 1024 * 1024, maxMs: 120_000 };
  for (const key of Object.keys(caps)) {
    if (!Number.isSafeInteger(out[key]) || out[key] < 1 || out[key] > caps[key]) throw err('E_POLICY', `Invalid or excessive index.${key}`);
  }
  return out;
}

function rootList(raw, filters) {
  if (!Array.isArray(raw) || raw.length === 0 || raw.length > 8) throw err('E_POLICY', 'projects[].roots must contain 1-8 roots.');
  const entries = raw.map((item, index) => {
    if (typeof item === 'string') return { alias: `root${index + 1}`, path: item };
    if (item && typeof item === 'object' && !Array.isArray(item)) return { alias: item.alias ?? `root${index + 1}`, path: item.path };
    throw err('E_POLICY', 'Each root must be a path string or an {alias,path} object.');
  });
  for (const entry of entries) {
    if (typeof entry.alias !== 'string' || !ALIAS_RE.test(entry.alias)) throw err('E_POLICY', 'Root aliases must be short lowercase identifiers.');
  }
  const aliases = new Set(entries.map(x => x.alias));
  if (aliases.size !== entries.length) throw err('E_POLICY', 'Root aliases must be unique within a project.');
  return entries;
}

async function buildProject(raw, defaults, baseFilterRaw, source) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw err('E_POLICY', 'Project entry must be an object.');
  if (typeof raw.id !== 'string' || !ID_RE.test(raw.id)) throw err('E_POLICY', 'Project id must match [a-z0-9][a-z0-9_-]{1,31}.');
  if (raw.readOnly !== undefined && raw.readOnly !== true) throw err('E_POLICY', 'Only read-only projects can be configured.');
  const limits = mergeLimits(raw.limits, defaults.limits);
  const filters = compileFilters(mergeFilterRaw(baseFilterRaw, raw.filters));
  const index = normalizeIndex(raw.index);
  const rootEntries = rootList(raw.roots, filters);
  const roots = [];
  for (const entry of rootEntries) roots.push(await validateRoot(entry.path, entry.alias, filters));
  for (let i = 0; i < roots.length; i++) {
    for (let j = i + 1; j < roots.length; j++) {
      if (relWithinCI(roots[i].path, roots[j].path) !== null || relWithinCI(roots[j].path, roots[i].path) !== null) {
        throw err('E_POLICY', 'Roots of one project must not overlap or nest.');
      }
    }
  }
  return {
    id: raw.id,
    displayName: typeof raw.displayName === 'string' && raw.displayName.trim() ? raw.displayName.trim().slice(0, 120) : raw.id,
    source,
    readOnly: true,
    roots,
    limits,
    filters,
    index
  };
}

function statePathConflict(roots, statePath, label) {
  if (!statePath) return null;
  for (const root of roots) if (relWithinCI(root.path, statePath) !== null) return `${label} must be outside every authorized root.`;
  return null;
}

async function buildPolicy({ configPath, auditPath, indexDir, configBytes, registryInfo }) {
  const raw = JSON.parse(configBytes.toString('utf8'));
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw err('E_POLICY_CONFIG', 'Config must be a JSON object.');
  if (raw.schema !== CONFIG_SCHEMA) throw err('E_POLICY_CONFIG', `Config schema must be ${CONFIG_SCHEMA}.`);
  if (!Array.isArray(raw.projects) || raw.projects.length > 64) throw err('E_POLICY_CONFIG', 'projects must be an array of at most 64 entries.');
  const defaults = { limits: mergeLimits(raw.defaults?.limits, DEFAULT_LIMITS), filters: compileFilters(raw.defaults?.filters || {}) };
  const baseFilterRaw = raw.defaults?.filters || {};
  const projects = [];
  const projectErrors = [];
  const ids = new Set();

  for (const entry of raw.projects) {
    try {
      const project = await buildProject(entry, defaults, baseFilterRaw, 'manual');
      if (ids.has(project.id)) throw err('E_POLICY', 'Duplicate project id.');
      ids.add(project.id);
      projects.push(project);
    } catch (e) {
      projectErrors.push({ id: typeof entry?.id === 'string' ? entry.id.slice(0, 32) : '#index', code: e.code || 'E_POLICY', message: e.message });
    }
  }

  if (raw.agentHub?.enabled === true) {
    if (!registryInfo) throw err('E_POLICY', 'AgentHub registry could not be loaded.');
    const registryDefaults = {
      limits: mergeLimits(raw.agentHub.limits, defaults.limits),
      filters: compileFilters(mergeFilterRaw(baseFilterRaw, raw.agentHub.filters))
    };
    for (const item of registryInfo.projects) {
      try {
        const project = await buildProject({
          id: item.id,
          displayName: item.displayName,
          roots: [{ alias: 'project', path: item.rootPath }],
          limits: {},
          index: {},
          readOnly: true
        }, registryDefaults, mergeFilterRaw(baseFilterRaw, raw.agentHub.filters), item.source);
        if (ids.has(project.id)) throw err('E_POLICY', 'Duplicate project id.');
        ids.add(project.id);
        project.registry = { rel: item.registryRel, registered: item.registered, goal: item.goal };
        projects.push(project);
      } catch (e) {
        projectErrors.push({ id: item.id, code: e.code || 'E_POLICY', message: e.message });
      }
    }
  }

  let stateError = null;
  for (const project of projects) {
    stateError = statePathConflict(project.roots, configPath, 'config');
    if (stateError) break;
    stateError = statePathConflict(project.roots, auditPath, 'audit log');
    if (stateError) break;
    stateError = statePathConflict(project.roots, indexDir, 'index store');
    if (stateError) break;
    if (registryInfo) {
      stateError = statePathConflict(project.roots, registryInfo.registryPath, 'AgentHub registry');
      if (stateError) break;
    }
  }
  if (stateError) projects.length = 0;

  return {
    revision: shortHash(Buffer.concat([configBytes, Buffer.from(registryInfo?.revision ?? 'none')]), 24),
    exists: true,
    failClosed: Boolean(stateError),
    error: stateError ? { code: 'E_POLICY_STATE', message: stateError } : null,
    projects,
    projectErrors,
    defaults,
    agentHub: registryInfo ? {
      registryPath: registryInfo.registryPath,
      releaseRoot: registryInfo.releaseRoot,
      totalEntries: registryInfo.totalEntries,
      mapped: registryInfo.projects.length,
      skipped: registryInfo.skipped,
      revision: registryInfo.revision
    } : null,
    loadedAt: new Date().toISOString()
  };
}

export async function loadPolicySnapshot(options = {}) {
  const { configPath, auditPath, indexDir } = options;
  let configBytes;
  try { configBytes = await fsp.readFile(configPath); }
  catch (e) {
    if (e.code === 'ENOENT') return emptyPolicy();
    return { ...emptyPolicy({ code: 'E_POLICY_READ', message: 'Config file is unreadable.' }), revision: 'unreadable', failClosed: true };
  }
  let raw;
  try { raw = JSON.parse(configBytes.toString('utf8')); }
  catch {
    return { ...emptyPolicy({ code: 'E_POLICY_CONFIG', message: 'Config file is not valid JSON.' }), revision: shortHash(configBytes, 24), exists: true, failClosed: true };
  }
  let registryInfo = null;
  if (raw?.agentHub?.enabled === true) {
    try {
      registryInfo = await loadAgentHubProjects({
        registryPath: raw.agentHub.registry,
        releaseRoot: raw.agentHub.releaseRoot,
        includeUnregistered: raw.agentHub.includeUnregistered === true,
        idPrefix: raw.agentHub.idPrefix ?? 'ah'
      });
    } catch (e) {
      return {
        ...emptyPolicy({ code: e.code || 'E_POLICY', message: e.message }),
        revision: shortHash(configBytes, 24),
        exists: true,
        failClosed: true
      };
    }
  }
  try {
    return await buildPolicy({ configPath, auditPath, indexDir, configBytes, registryInfo });
  } catch (e) {
    return {
      ...emptyPolicy({ code: e.code || 'E_POLICY_CONFIG', message: e.message }),
      revision: shortHash(configBytes, 24),
      exists: true,
      failClosed: true
    };
  }
}

export class PolicyStore {
  constructor(options) {
    this.configPath = options.configPath;
    this.auditPath = options.auditPath;
    this.indexDir = options.indexDir;
    this.cache = new Map();
  }

  async snapshot() {
    const snap = await loadPolicySnapshot({ configPath: this.configPath, auditPath: this.auditPath, indexDir: this.indexDir });
    if (this.cache.has(snap.revision)) return this.cache.get(snap.revision);
    this.cache.set(snap.revision, snap);
    while (this.cache.size > 4) this.cache.delete(this.cache.keys().next().value);
    return snap;
  }

  async assertCurrent(revision) {
    const snap = await this.snapshot();
    if (snap.revision !== revision) throw err('E_REVOKED', 'Authorization changed during the operation; result was discarded.');
    return snap;
  }
}

export function publicProject(project) {
  return {
    id: project.id,
    displayName: project.displayName,
    source: project.source,
    readOnly: true,
    roots: project.roots.map(r => ({ alias: r.alias, path: r.path })),
    limits: project.limits,
    index: project.index,
    registry: project.registry ? { registered: project.registry.registered } : undefined
  };
}
