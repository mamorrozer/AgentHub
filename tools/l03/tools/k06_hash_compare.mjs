// Compare a K06 browser checkout against its own MANIFEST.json.
// The root is never guessed: it must come from AGENTHUB_BROWSER_ROOT, so the
// script works on any machine and refuses instead of reading a developer path.
import fs from 'node:fs';
import crypto from 'node:crypto';
import path from 'node:path';

const root = String(process.env.AGENTHUB_BROWSER_ROOT || '').trim();
if (!root) {
  console.error('AGENTHUB_BROWSER_ROOT is not set; refusing to guess a checkout path.');
  process.exit(2);
}
if (!path.isAbsolute(root)) {
  console.error(`AGENTHUB_BROWSER_ROOT must be absolute: ${root}`);
  process.exit(2);
}
const manifestPath = path.join(root, 'MANIFEST.json');
if (!fs.existsSync(manifestPath)) {
  console.error(`MANIFEST.json not found under AGENTHUB_BROWSER_ROOT: ${manifestPath}`);
  process.exit(2);
}

const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
const byPath = new Map(manifest.map((e) => [e.path.replace(/\\/g, '/'), e]));
const changed = [];
function walk(dir) {
  for (const name of fs.readdirSync(dir)) {
    if (name === 'node_modules' || name === 'var' || name === '.git') continue;
    const full = path.join(dir, name);
    const rel = path.relative(root, full).replace(/\\/g, '/');
    const st = fs.statSync(full);
    if (st.isDirectory()) { walk(full); continue; }
    if (!rel.startsWith('src/') && !rel.startsWith('mcp/')) continue;
    const hash = crypto.createHash('sha256').update(fs.readFileSync(full)).digest('hex');
    const old = byPath.get(rel);
    if (!old) changed.push({ path: rel, status: 'added', sha256: hash, bytes: st.size });
    else if (old.sha256 !== hash) changed.push({ path: rel, status: 'modified', oldSha: old.sha256, newSha: hash, bytes: st.size });
  }
}
walk(root);
console.log(JSON.stringify(changed, null, 2));
