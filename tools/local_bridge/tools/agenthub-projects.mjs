import process from 'node:process';
import { loadAgentHubProjects } from '../src/agenthub-registry.mjs';

function arg(name, fallback = null) {
  const index = process.argv.indexOf(name);
  return index >= 0 && process.argv[index + 1] ? process.argv[index + 1] : fallback;
}

const registry = arg('--registry') || process.env.AH_LB_AGENTHUB_REGISTRY;
const releaseRoot = arg('--release-root') || process.env.AH_LB_AGENTHUB_RELEASE_ROOT;
if (!registry || !releaseRoot) {
  process.stderr.write('Usage: node tools/agenthub-projects.mjs --registry <projects.json> --release-root <release dir> [--include-unregistered] [--id-prefix ah]\n');
  process.exitCode = 2;
} else {
  try {
    const result = await loadAgentHubProjects({
      registryPath: registry,
      releaseRoot,
      includeUnregistered: process.argv.includes('--include-unregistered'),
      idPrefix: arg('--id-prefix', 'ah')
    });
    process.stdout.write(JSON.stringify({
      registry,
      releaseRoot: result.releaseRoot,
      revision: result.revision,
      totalEntries: result.totalEntries,
      mapped: result.projects.length,
      skipped: result.skipped,
      projects: result.projects.map(p => ({ id: p.id, displayName: p.displayName, rootPath: p.rootPath, registered: p.registered, registryRel: p.registryRel }))
    }, null, 2) + '\n');
    process.exitCode = 0;
  } catch (e) {
    process.stderr.write(`${e.code || 'E_POLICY'}: ${e.message}\n`);
    process.exitCode = 1;
  }
}
