import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import process from 'node:process';

const root = path.resolve(import.meta.dirname, '..');
const skipNames = new Set(['SHA256SUMS.txt', 'manifest.json']);
const skipDirs = new Set(['var', 'node_modules', '.git']);
const skipFiles = new Set(['config/projects.json', 'config/demo.json', 'evidence/RAW_TEST_LOG.txt', 'evidence/TEST_RESULTS.json', 'evidence/MCP_TOOL_LIST.json', 'evidence/SOURCE_MANIFEST.json']);

async function walk(dir, rel = '') {
  const rows = [];
  for (const entry of await fsp.readdir(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      if (skipDirs.has(entry.name)) continue;
      rows.push(...await walk(path.join(dir, entry.name), rel ? `${rel}/${entry.name}` : entry.name));
    } else if (entry.isFile()) {
      const relPath = rel ? `${rel}/${entry.name}` : entry.name;
      if (skipNames.has(entry.name) || skipFiles.has(relPath)) continue;
      rows.push(relPath);
    }
  }
  return rows;
}

const files = (await walk(root)).sort();
const lines = [];
const manifest = { generatedAt: new Date().toISOString(), algorithm: 'SHA-256', files: [] };
for (const rel of files) {
  const file = path.join(root, rel);
  const bytes = await fsp.readFile(file);
  const hash = crypto.createHash('sha256').update(bytes).digest('hex');
  lines.push(`${hash}  ${rel}`);
  manifest.files.push({ path: rel, sha256: hash, bytes: bytes.length });
}
await fsp.writeFile(path.join(root, 'SHA256SUMS.txt'), lines.join('\n') + '\n', 'utf8');
await fsp.writeFile(path.join(root, 'evidence', 'SOURCE_MANIFEST.json'), JSON.stringify(manifest, null, 2), 'utf8');
process.stdout.write(`manifest: ${files.length} files\n`);
