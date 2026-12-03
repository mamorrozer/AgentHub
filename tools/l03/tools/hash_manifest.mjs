import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

const root = process.argv[2];
const out = process.argv[3];
const dirs = process.argv.slice(4);
const files = [];
const SKIP = new Set(['var', 'evidence', 'node_modules', '.git']);
function walk(abs) {
  const st = fs.statSync(abs);
  if (!st.isDirectory()) { files.push(abs); return; }
  for (const name of fs.readdirSync(abs)) {
    if (SKIP.has(name)) continue;
    walk(path.join(abs, name));
  }
}
for (const dir of dirs) {
  const abs = path.join(root, dir);
  if (fs.existsSync(abs)) walk(abs);
}
const lines = files
  .map((full) => ({
    rel: path.relative(root, full).replace(/\\/g, '/'),
    hash: crypto.createHash('sha256').update(fs.readFileSync(full)).digest('hex')
  }))
  .sort((a, b) => a.rel.localeCompare(b.rel))
  .map((e) => `${e.hash}  ${e.rel}`);
fs.writeFileSync(out, lines.join('\n') + '\n', 'utf8');
console.log(`${lines.length} files -> ${out}`);
