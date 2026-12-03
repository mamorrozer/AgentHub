// Append-only gateway audit. It records routing decisions only: no tool
// arguments, no file content, no query text, no screenshot bytes.
import fs from 'node:fs';
import path from 'node:path';

export class GatewayAudit {
  constructor(file) {
    this.file = file;
    fs.mkdirSync(path.dirname(file), { recursive: true });
  }

  write(entry) {
    const line = JSON.stringify({ ts: new Date().toISOString(), ...entry });
    try {
      fs.appendFileSync(this.file, line + '\n', 'utf8');
    } catch {
      // Auditing must never change a read/browse result.
    }
  }
}
