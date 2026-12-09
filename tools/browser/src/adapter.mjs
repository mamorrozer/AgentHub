// BrowserWorkspace: task registry + browser lifecycle. All operations are
// isolated per task; the adapter never attaches to the user's daily browsers.
import path from 'node:path';
import fs from 'node:fs';
import { chromium } from 'playwright-core';
import { loadConfig, ensureDirectories, describeHost, PROJECT_ROOT } from './config.mjs';
import { WorkspaceError, ErrorCode, ok } from './errors.mjs';
import { BrowserTask, TASK_ID_RE } from './session.mjs';
import { readEvidence } from './evidence.mjs';
import { PolicyProxy } from './proxy.mjs';

function generateTaskId() {
  const stamp = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 14);
  const rand = Math.random().toString(36).slice(2, 6);
  return `task-${stamp}-${rand}`;
}

export class BrowserWorkspace {
  constructor(config = loadConfig()) {
    this.config = ensureDirectories(config);
    this.tasks = new Map();
    this.archived = new Map(); // taskId -> evidenceDir, after browser_close
    this.browserStarts = new Map();
    this.browsers = new Map(); // key: headless|headed
    this.shuttingDown = false;
    this.proxy = new PolicyProxy(this.config, {
      onBlock: (entry) => {
        try {
          fs.appendFileSync(
            path.join(this.config.logRoot, 'proxy.jsonl'),
            JSON.stringify({ ts: new Date().toISOString(), ...entry }) + '\n',
            'utf8'
          );
        } catch { /* auditing must not fail a request */ }
      }
    });
  }

  async ensureProxy() {
    if (this.proxyPort) return this.proxyPort;
    this.proxyPort = await this.proxy.start();
    return this.proxyPort;
  }

  async ensureBrowser(headless) {
    const key = headless ? 'headless' : 'headed';
    const existing = this.browsers.get(key);
    if (existing && existing.isConnected()) return existing;
    if (existing) this.browsers.delete(key);
    if (this.browserStarts.has(key)) return this.browserStarts.get(key);
    const starting = this.launchBrowser(headless, key);
    this.browserStarts.set(key, starting);
    try { return await starting; }
    finally { this.browserStarts.delete(key); }
  }

  async launchBrowser(headless, key) {
    let browser;
    try {
      const proxyPort = await this.ensureProxy();
      browser = await chromium.launch({
        headless,
        args: [
          '--disable-extensions',
          '--no-first-run',
          '--no-default-browser-check',
          '--disable-component-update',
          '--disable-background-networking',
          `--proxy-server=http://127.0.0.1:${proxyPort}`,
          '--proxy-bypass-list=<-loopback>'
        ],
        timeout: 30000
      });
    } catch (err) {
      throw new WorkspaceError(ErrorCode.BROWSER_LAUNCH, `Chromium 启动失败: ${err.message}`, {
        hint: '确认 playwright-core 1.64.0 与 chromium-1248 已安装，或运行 npx playwright install chromium'
      });
    }
    browser.on('disconnected', () => {
      if (this.browsers.get(key) === browser) this.browsers.delete(key);
    });
    this.browsers.set(key, browser);
    return browser;
  }

  activeCount() {
    let n = 0;
    for (const task of this.tasks.values()) if (!task.stopped) n += 1;
    return n;
  }

  async open(options = {}) {
    if (this.shuttingDown) throw new WorkspaceError(ErrorCode.STOPPED, '适配器正在关闭');
    const taskId = options.taskId ? String(options.taskId) : generateTaskId();
    if (!TASK_ID_RE.test(taskId)) {
      throw new WorkspaceError(ErrorCode.INVALID_INPUT, `taskId 仅允许字母数字和 ._-，且不超过 64 字符: ${taskId}`);
    }
    if (this.tasks.has(taskId)) {
      throw new WorkspaceError(ErrorCode.TASK_EXISTS, `任务已存在: ${taskId}`, {
        hint: '复用该 taskId 调用其他工具，或先 browser_close 再重新打开'
      });
    }
    if (this.activeCount() >= this.config.maxTasks) {
      throw new WorkspaceError(ErrorCode.TASK_LIMIT, `活动任务数已达上限 ${this.config.maxTasks}`, {
        hint: '调用 browser_close 释放任务'
      });
    }
    const task = new BrowserTask(this, {
      taskId,
      profile: options.profile || null,
      headless: options.headless,
      viewport: options.viewport || this.config.viewport,
      dialogPolicy: options.dialogPolicy
    });
    this.tasks.set(taskId, task);
    try {
      const snapshot = await task.start();
      if (options.url) {
        await task.goto(options.url, { timeoutMs: options.timeoutMs });
      }
      return ok({
        ...(await task.getState()),
        openedWithUrl: options.url || null,
        snapshot
      });
    } catch (err) {
      try { await task.stop('open_failed'); } catch { /* preserve launch error */ }
      this.tasks.delete(taskId);
      throw err;
    }
  }

  getTask(taskId) {
    if (!taskId) throw new WorkspaceError(ErrorCode.INVALID_INPUT, '必须提供 taskId');
    const task = this.tasks.get(String(taskId));
    if (!task) {
      throw new WorkspaceError(ErrorCode.TASK_NOT_FOUND, `任务不存在: ${taskId}`, {
        hint: '先调用 browser_open 创建任务'
      });
    }
    return task;
  }

  async close(taskId) {
    const task = this.getTask(taskId);
    const result = await task.stop('closed');
    this.tasks.delete(String(taskId));
    this.archived.set(String(taskId), result.evidenceDir);
    return ok({
      taskId: String(taskId),
      state: 'closed',
      evidenceDir: result.evidenceDir,
      finalUrl: result.finalUrl,
      counters: result.summary ? result.summary.counters : null
    });
  }

  async evidence(taskId, options = {}) {
    if (!taskId) throw new WorkspaceError(ErrorCode.INVALID_INPUT, '必须提供 taskId');
    const task = this.tasks.get(String(taskId));
    if (task) return task.evidenceInfo(options);
    const archivedDir = this.archived.get(String(taskId));
    if (archivedDir) return readEvidence(archivedDir, String(taskId), options);
    throw new WorkspaceError(ErrorCode.TASK_NOT_FOUND, `任务不存在或已归档: ${taskId}`);
  }

  async closeAll() {
    await Promise.allSettled(this.browserStarts.values());
    const results = [];
    for (const [taskId, task] of this.tasks) {
      try {
        const r = await task.stop('shutdown');
        results.push({ taskId, state: 'stopped', evidenceDir: r.evidenceDir });
      } catch (err) {
        results.push({ taskId, state: 'error', error: err.message });
      }
    }
    this.tasks.clear();
    for (const [key, browser] of this.browsers) {
      try { await browser.close(); } catch { /* ignore */ }
      this.browsers.delete(key);
    }
    try { await this.proxy.close(); } catch { /* ignore */ }
    this.proxyPort = null;
  }

  async shutdown() {
    this.shuttingDown = true;
    await this.closeAll();
    return ok({ state: 'shutdown' });
  }

  health() {
    let version = 'unknown';
    try {
      version = JSON.parse(fs.readFileSync(path.join(PROJECT_ROOT, 'node_modules', 'playwright-core', 'package.json'), 'utf8')).version;
    } catch { /* ignore */ }
    let executablePath = null;
    try { executablePath = chromium.executablePath(); } catch { /* ignore */ }
    return ok({
      ok: true,
      adapter: 'agenthub-browser-workspace',
      version: '0.1.0',
      playwrightCore: version,
      executablePath,
      browsers: Array.from(this.browsers.entries()).map(([mode, b]) => ({ mode, connected: b.isConnected() })),
      tasks: Array.from(this.tasks.values()).map((t) => t.snapshot()),
      activeTasks: this.activeCount(),
      maxTasks: this.config.maxTasks,
      config: {
        home: this.config.home,
        evidenceRoot: this.config.evidenceRoot,
        profileRoot: this.config.profileRoot,
        downloadRoot: this.config.downloadRoot,
        uploadRoots: this.config.uploadRoots,
        headless: this.config.headless,
        profileMode: this.config.profileMode,
        networkPolicy: this.config.networkPolicy,
        allowedHosts: this.config.allowedHosts,
        allowLoopback: this.config.allowLoopback,
        loopbackPorts: this.config.loopbackPorts,
        allowPrivateNetwork: this.config.allowPrivateNetwork,
        resolveGuard: this.config.resolveGuard,
        opTimeoutMs: this.config.opTimeoutMs,
        navigationTimeoutMs: this.config.navigationTimeoutMs,
        secondaryBounds: this.config.secondaryBounds || null
      },
      host: describeHost()
    });
  }
}

export { loadConfig, ensureDirectories, PROJECT_ROOT };
