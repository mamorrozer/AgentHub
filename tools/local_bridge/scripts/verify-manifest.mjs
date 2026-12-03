import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import process from 'node:process';

const root = path.resolve(import.meta.dirname, '..');
const manifest = await fsp.readFile(path.join(root, 'SHA256SUMS.txt'), 'utf8');
const rows = manifest.trim().split(/\r?\n/).filter(Boolean);
const failures = [];
for (const row of rows) {
  const match = row.match(/^([0-9a-f]{64})  (.+)$/);
  if (!match) { failures.push(`malformed: ${row}`); continue; }
  const [, expected, rel] = match;
  let bytes;
  try { bytes = await fsp.readFile(path.join(root, rel)); }
  catch (e) { failures.push(`missing: ${rel} (${e.code})`); continue; }
  const actual = crypto.createHash('sha256').update(bytes).digest('hex');
  if (actual !== expected) failures.push(`mismatch: ${rel}`);
}
const result = { checked: rows.length, failures: failures.length, details: failures };
process.stdout.write(JSON.stringify(result, null, 2) + '\n');
process.exitCode = failures.length ? 1 : 0;
