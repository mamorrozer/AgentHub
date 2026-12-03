// Evidence recorder: JSONL event log per task + screenshots + summary.
import fs from 'node:fs';
import path from 'node:path';

function nowIso() {
  return new Date().toISOString();
}

class Counter {
  constructor() {
    this.ops = 0;
    this.failures = 0;
    this.policyBlocks = 0;
    this.downloads = 0;
    this.uploads = 0;
    this.screenshots = 0;
    this.dialogs = 0;
    this.retries = 0;
  }
}

export class EvidenceRecorder {
  constructor(rootDir, taskId) {
    this.taskId = taskId;
    this.dir = path.join(rootDir, taskId);
    this.screenshotsDir = path.join(this.dir, 'screenshots');
    this.startAt = nowIso();
    this.counter = new Counter();
    this.screenshotSeq = 0;
    this.actions = [];
    fs.mkdirSync(this.screenshotsDir, { recursive: true });
    this.eventsPath = path.join(this.dir, 'events.jsonl');
    this.summaryPath = path.join(this.dir, 'summary.json');
    this.writeMeta();
    this.record('task_start', { taskId });
  }

  writeMeta() {
    const meta = {
      taskId: this.taskId,
      startedAt: this.startAt,
      adapter: 'agenthub-browser-workspace',
      version: '0.1.0'
    };
    fs.writeFileSync(path.join(this.dir, 'meta.json'), JSON.stringify(meta, null, 2), 'utf8');
  }

  record(type, payload = {}) {
    const entry = { ts: nowIso(), type, taskId: this.taskId, ...payload };
    fs.appendFileSync(this.eventsPath, JSON.stringify(entry) + '\n', 'utf8');
    return entry;
  }

  recordOp(name, status, payload = {}) {
    this.counter.ops += 1;
    if (status === 'error') this.counter.failures += 1;
    const entry = this.record('operation', { op: name, status, ...payload });
    this.actions.push({ ts: entry.ts, op: name, status, summary: payload.summary || null });
    return entry;
  }

  nextScreenshotPath(label = 'shot') {
    this.screenshotSeq += 1;
    const safeLabel = String(label).replace(/[^\w.-]+/g, '-').slice(0, 32) || 'shot';
    return path.join(this.screenshotsDir, `${String(this.screenshotSeq).padStart(3, '0')}-${safeLabel}.png`);
  }

  countScreenshot() {
    this.counter.screenshots += 1;
  }

  countDownload() {
    this.counter.downloads += 1;
  }

  countUpload() {
    this.counter.uploads += 1;
  }

  countDialog() {
    this.counter.dialogs += 1;
  }

  countPolicyBlock(reason) {
    this.counter.policyBlocks += 1;
    this.record('policy_block', { reason });
  }

  countRetry(reason) {
    this.counter.retries += 1;
    this.record('retry', { reason });
  }

  finalize(outcome, extra = {}) {
    const endedAt = nowIso();
    const summary = {
      taskId: this.taskId,
      startedAt: this.startAt,
      endedAt,
      outcome,
      counters: { ...this.counter },
      actions: this.actions,
      evidenceDir: this.dir,
      events: this.eventsPath,
      ...extra
    };
    fs.writeFileSync(this.summaryPath, JSON.stringify(summary, null, 2), 'utf8');
    this.record('task_end', { outcome });
    return summary;
  }

  listFiles() {
    return listEvidenceFiles(this.dir);
  }
}

export function listEvidenceFiles(dir) {
  const files = [];
  const walk = (current) => {
    for (const name of fs.readdirSync(current)) {
      const full = path.join(current, name);
      const stat = fs.statSync(full);
      if (stat.isDirectory()) walk(full);
      else files.push({ path: full, bytes: stat.size });
    }
  };
  if (fs.existsSync(dir)) walk(dir);
  return files;
}

// Read evidence for a task whose browser session is already gone (e.g. after
// browser_close) without recreating a recorder or writing new events.
export function readEvidence(dir, taskId, options = {}) {
  const summaryPath = path.join(dir, 'summary.json');
  const eventsPath = path.join(dir, 'events.jsonl');
  let summary = null;
  try { summary = JSON.parse(fs.readFileSync(summaryPath, 'utf8')); } catch { summary = null; }
  let eventsTail = [];
  if (options.includeEvents && fs.existsSync(eventsPath)) {
    const lines = fs.readFileSync(eventsPath, 'utf8').trim().split('\n').filter(Boolean);
    eventsTail = lines.slice(-Math.min(50, Number(options.limit) || 30)).map((line) => {
      try { return JSON.parse(line); } catch { return { raw: line }; }
    });
  }
  return {
    ok: true,
    taskId,
    evidenceDir: dir,
    dir,
    summaryPath,
    eventsPath,
    counters: summary ? summary.counters : null,
    files: listEvidenceFiles(dir),
    summary,
    eventsTail,
    archived: true
  };
}

