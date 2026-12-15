// S03 helper: exercise K07's own policy + path resolver without reimplementing it.
// Usage:
//   node k07_probe.mjs <k07Root> <configPath> <mode> <projectId> [relPath]
// Modes: projects | read | escape | sensitive
import path from 'node:path';
import process from 'node:process';
import crypto from 'node:crypto';
import { pathToFileURL } from 'node:url';

const [k07Root, configPath, mode, projectId, relPath] = process.argv.slice(2);

function emit(doc) {
  process.stdout.write(JSON.stringify(doc) + '\n');
}

try {
  const policyUrl = pathToFileURL(path.join(k07Root, 'src', 'policy.mjs')).href;
  const safeUrl = pathToFileURL(path.join(k07Root, 'src', 'safe-path.mjs')).href;
  const { PolicyStore } = await import(policyUrl);
  const { resolveTarget, readStable, decodeText } = await import(safeUrl);

  const store = new PolicyStore({
    configPath,
    auditPath: path.join(path.dirname(configPath), '..', 'audit', 'audit.jsonl'),
    indexDir: path.join(path.dirname(configPath), 'index'),
  });
  const snapshot = await store.snapshot();

  if (mode === 'projects') {
    emit({
      ok: !snapshot.failClosed,
      mode,
      revision: snapshot.revision,
      exists: snapshot.exists,
      failClosed: snapshot.failClosed,
      error: snapshot.error,
      projects: snapshot.projects.map((p) => ({
        id: p.id,
        displayName: p.displayName,
        roots: p.roots.map((r) => ({ alias: r.alias, path: r.path })),
      })),
      projectErrors: snapshot.projectErrors,
    });
    process.exit(0);
  }

  const project = snapshot.projects.find((item) => item.id === projectId);
  if (!project) {
    emit({ ok: false, code: 'E_PROJECT', error: `project ${projectId} is not authorized in the current K07 policy`, mode });
    process.exit(0);
  }

  // Multi-root projects need an alias prefix: "workspace:notes/a.md".
  const requested = relPath && relPath.includes(':')
    ? relPath.replace(':', '\\')
    : relPath;

  if (mode === 'read') {
    const info = await resolveTarget(project, requested, { want: 'file', filters: project.filters });
    const { data } = await readStable(info, project.limits.maxFileBytes);
    const text = decodeText(data);
    emit({
      ok: true,
      mode,
      code: 'OK',
      project: project.id,
      rel: info.rel,
      bytes: data.length,
      sha256: crypto.createHash('sha256').update(data).digest('hex'),
      preview: text.slice(0, 400),
      revision: snapshot.revision,
    });
    process.exit(0);
  }

  if (mode === 'escape' || mode === 'sensitive') {
    try {
      const info = await resolveTarget(project, requested, { want: 'file', filters: project.filters });
      emit({ ok: false, mode, code: 'E_NOT_DENIED', unexpected: info.rel, revision: snapshot.revision });
    } catch (error) {
      emit({
        ok: false,
        mode,
        code: error.code || 'E_UNKNOWN',
        error: error.message,
        rel: relPath,
        revision: snapshot.revision,
      });
    }
    process.exit(0);
  }

  emit({ ok: false, code: 'E_MODE', error: `unknown mode ${mode}` });
  process.exit(0);
} catch (error) {
  emit({ ok: false, code: error.code || 'E_PROBE', error: error.message || String(error) });
  process.exit(0);
}
