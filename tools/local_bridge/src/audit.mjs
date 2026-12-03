import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';

export class AuditLog {
  constructor(file, maxBytes = 1_000_000) {
    this.file = file;
    this.maxBytes = maxBytes;
    this.seq = 0;
    this.lastError = null;
    this.written = 0;
  }

  async write(record) {
    if (!this.file) return;
    try {
      await fsp.mkdir(path.dirname(this.file), { recursive: true });
      let size = 0;
      try { size = (await fsp.stat(this.file)).size; } catch (e) { if (e.code !== 'ENOENT') throw e; }
      const line = JSON.stringify({ seq: ++this.seq, ...record }) + '\n';
      if (size + Buffer.byteLength(line) > this.maxBytes) await this.rotate();
      await fsp.appendFile(this.file, line, 'utf8');
      this.written++;
      this.lastError = null;
    } catch (e) {
      this.lastError = e.code || 'E_AUDIT_WRITE';
    }
  }

  async rotate() {
    let exists = true;
    try { await fsp.access(this.file); } catch { exists = false; }
    if (!exists) return;
    const stamp = new Date().toISOString().replace(/[:.]/g, '-');
    const target = path.join(path.dirname(this.file), `audit-${stamp}-${crypto.randomBytes(3).toString('hex')}.jsonl`);
    await fsp.rename(this.file, target);
  }

  async summary(maxReadBytes = 4_000_000) {
    let text = '';
    try {
      const dir = path.dirname(this.file);
      const names = (await fsp.readdir(dir)).filter(name => /^audit(?:-[^\\/]*)?\.jsonl$/.test(name)).sort();
      let budget = maxReadBytes;
      for (const name of names.slice(-20)) {
        if (budget <= 0) break;
        const file = path.join(dir, name);
        const stat = await fsp.stat(file);
        if (stat.size <= budget) { text += await fsp.readFile(file, 'utf8'); budget -= stat.size; }
        else {
          const handle = await fsp.open(file, 'r');
          try {
            const buffer = Buffer.allocUnsafe(budget);
            await handle.read(buffer, 0, budget, stat.size - budget);
            let part = buffer.toString('utf8');
            const nl = part.indexOf('\n');
            if (nl >= 0 && stat.size > budget) part = part.slice(nl + 1);
            text += part;
          } finally { await handle.close(); }
          budget = 0;
        }
      }
    } catch (e) {
      if (e.code !== 'ENOENT') throw e;
    }
    const byTool = {};
    const byDecision = {};
    const byStatus = {};
    const byError = {};
    const byProject = {};
    let records = 0;
    let firstAt = null;
    let lastAt = null;
    for (const line of text.split(/\r?\n/)) {
      if (!line) continue;
      let row;
      try { row = JSON.parse(line); } catch { continue; }
      records++;
      byTool[row.tool ?? 'unknown'] = (byTool[row.tool ?? 'unknown'] || 0) + 1;
      byDecision[row.decision ?? 'unknown'] = (byDecision[row.decision ?? 'unknown'] || 0) + 1;
      byStatus[row.status ?? 'unknown'] = (byStatus[row.status ?? 'unknown'] || 0) + 1;
      if (row.error) byError[row.error] = (byError[row.error] || 0) + 1;
      byProject[row.project ?? '-'] = (byProject[row.project ?? '-'] || 0) + 1;
      if (!firstAt) firstAt = row.ts ?? null;
      lastAt = row.ts ?? lastAt;
    }
    return { filePresent: text.length > 0 || records > 0, records, firstAt, lastAt, byTool, byDecision, byStatus, byError, byProject, note: 'Aggregates only; the log stores no file contents, raw paths, queries, or tokens.' };
  }
}
