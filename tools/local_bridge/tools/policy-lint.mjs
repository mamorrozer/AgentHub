import path from 'node:path';
import process from 'node:process';
import { PolicyStore } from '../src/policy.mjs';

const configPath = process.argv[2] || process.env.AH_LB_CONFIG || process.env.AH_LB_POLICY || path.resolve(import.meta.dirname, '..', 'config', 'projects.json');
const auditPath = process.env.AH_LB_AUDIT || path.resolve(path.dirname(configPath), '..', 'var', 'audit.jsonl');
const indexDir = process.env.AH_LB_INDEX_DIR || path.resolve(path.dirname(configPath), '..', 'var', 'index');

const snapshot = await new PolicyStore({ configPath, auditPath, indexDir }).snapshot();
const result = {
  configPath,
  exists: snapshot.exists,
  revision: snapshot.revision,
  failClosed: snapshot.failClosed,
  error: snapshot.error,
  projectCount: snapshot.projects.length,
  projectErrors: snapshot.projectErrors,
  projects: snapshot.projects.map(p => ({
    id: p.id,
    displayName: p.displayName,
    source: p.source,
    roots: p.roots.map(r => ({ alias: r.alias, path: r.path })),
    limits: p.limits,
    index: p.index
  })),
  agentHub: snapshot.agentHub
};
process.stdout.write(JSON.stringify(result, null, 2) + '\n');
process.exitCode = snapshot.failClosed || snapshot.projectErrors.length > 0 ? 1 : 0;
