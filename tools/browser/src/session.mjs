// Per-task browser session. One task = one isolated BrowserContext (or an
// isolated persistent profile). No user cookie, history or login state is read.
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { chromium } from 'playwright-core';
import { WorkspaceError, ErrorCode, asWorkspaceError, ok } from './errors.mjs';
import { EvidenceRecorder } from './evidence.mjs';
import { assertUrlAllowed, assertRequestAllowed, assertResolvedHostAllowed, hostPolicy, assertPathInside, uniqueDestination, sanitizeFilename } from './policy.mjs';
import { probeMonitors, classifyPlacement } from './monitors.mjs';
import { scanElements, buildOutline, getAccessibilityTree, resolveTarget, targetDescription } from './dom.mjs';

const TASK_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function withTimeout(promise, ms, label) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => {
      reject(new WorkspaceError(ErrorCode.TIMEOUT, `${label} 超时（${ms}ms）`, {
        retriable: true,
        hint: '可重试、增大 timeoutMs，或先调用 browser_state 检查页面状态'
      }));
    }, Math.max(1, ms));
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function sha256File(file) {
  return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
}

export class BrowserTask {
  constructor(manager, options) {
    this.manager = manager;
    this.config = manager.config;
    this.taskId = options.taskId;
    this.profile = options.profile || null;
    this.headless = options.headless !== undefined ? Boolean(options.headless) : this.config.headless;
    this.viewport = options.viewport || this.config.viewport;
    this.dialogPolicy = options.dialogPolicy === 'dismiss' ? 'dismiss' : 'accept';
    this.evidence = new EvidenceRecorder(this.config.evidenceRoot, this.taskId);
    this.state = 'new';
    this.paused = false;
    this.stopped = false;
    this.page = null;
    this.context = null;
    this.browser = null;
    this.isPersistent = false;
    this.inflight = new Set();
    this.pageSeq = 0;
    this.activeIndex = 0;
    this.lastDialog = null;
    this._downloadWaiter = null;
    this.lastPolicyBlock = null;
    this.startedAt = new Date().toISOString();
  }

  async start() {
    this.state = 'starting';
    try {
      if (this.profile) {
        const profileName = sanitizeFilename(this.profile, 'profile').replace(/\./g, '_');
        const profileDir = path.join(this.config.profileRoot, profileName);
        fs.mkdirSync(profileDir, { recursive: true });
        const proxyPort = await this.manager.ensureProxy();
        this.context = await chromium.launchPersistentContext(profileDir, {
          headless: this.headless,
          viewport: this.viewport,
          locale: this.config.locale,
          acceptDownloads: true,
          args: [
            '--disable-extensions', '--no-first-run', '--no-default-browser-check',
            `--proxy-server=http://127.0.0.1:${proxyPort}`,
            '--proxy-bypass-list=<-loopback>'
          ]
        });
        this.isPersistent = true;
        this.browser = this.context.browser();
        this.evidence.record('profile', { mode: 'persistent', profileDir });
      } else {
        this.browser = await this.manager.ensureBrowser(this.headless);
        this.context = await this.browser.newContext({
          viewport: this.viewport,
          locale: this.config.locale,
          acceptDownloads: true
        });
        this.evidence.record('profile', { mode: 'context' });
      }

      await this.context.route('**/*', async (route) => {
        const request = route.request();
        const url = request.url();
        if (url.startsWith('data:') || url.startsWith('blob:') || url.startsWith('about:')) {
          await route.continue();
          return;
        }
        const kind = this.classifyRequest(request);
        const redirectFrom = request.redirectedFrom();
        let blocked = null;
        try {
          assertRequestAllowed(url, this.config, kind);
          if (this.config.resolveGuard) {
            const parsed = new URL(url);
            const resolved = await assertResolvedHostAllowed(parsed.hostname, this.config);
            if (!resolved.allowed) blocked = { host: parsed.hostname, reason: resolved.reason };
          }
        } catch (err) {
          const parsed = (() => { try { return new URL(url); } catch { return null; } })();
          blocked = { host: parsed ? parsed.hostname : '', reason: err.message, code: err.code || ErrorCode.POLICY_BLOCKED };
        }
        if (blocked) {
          const label = `${kind}:${blocked.host}:${blocked.reason}`;
          this.evidence.countPolicyBlock(label);
          this.evidence.record('policy_block', {
            kind,
            host: blocked.host,
            reason: blocked.reason,
            code: blocked.code || ErrorCode.POLICY_BLOCKED,
            url: url.slice(0, 300),
            redirectedFrom: redirectFrom ? redirectFrom.url().slice(0, 300) : null
          });
          this.lastPolicyBlock = {
            at: Date.now(),
            host: blocked.host,
            url: url.slice(0, 300),
            reason: blocked.reason
          };
          await route.abort('blockedbyclient');
          return;
        }
        if (redirectFrom) {
          this.evidence.record('redirect_chain', {
            kind,
            from: redirectFrom.url().slice(0, 300),
            to: url.slice(0, 300),
            allowed: true
          });
        }
        await route.continue();
      });

      // Playwright WebSocket routing does not pass through the HTTP route
      // handler; without this a page could open a socket to a blocked host.
      if (typeof this.context.routeWebSocket === 'function') {
        await this.context.routeWebSocket(/.*/, async (wsRoute) => {
          const url = wsRoute.url();
          let decision = null;
          try {
            assertRequestAllowed(url, this.config, 'websocket');
            if (this.config.resolveGuard) {
              const parsed = new URL(url);
              decision = await assertResolvedHostAllowed(parsed.hostname, this.config);
            }
          } catch (err) {
            decision = { allowed: false, reason: err.message };
          }
          const parsed = (() => { try { return new URL(url); } catch { return null; } })();
          const host = parsed ? parsed.hostname : '';
          if (decision && decision.allowed === false) {
            this.evidence.countPolicyBlock(`websocket:${host}:${decision.reason}`);
            this.evidence.record('policy_block', {
              kind: 'websocket',
              host,
              reason: decision.reason,
              code: ErrorCode.POLICY_BLOCKED,
              url: url.slice(0, 300)
            });
            await wsRoute.close({ code: 1008, reason: 'policy' });
            return;
          }
          this.evidence.record('websocket_allow', { host, url: url.slice(0, 300) });
          wsRoute.connectToServer();
        });
      }

      this.context.on('request', (req) => this.inflight.add(req));
      const settle = (req) => this.inflight.delete(req);
      this.context.on('requestfinished', settle);
      this.context.on('requestfailed', settle);
      this.context.on('page', (page) => this.attachPage(page));

      const existing = this.context.pages();
      const page = existing.length ? existing[0] : await this.context.newPage();
      this.attachPage(page);
      this.page = page;
      this.state = 'active';
      this.evidence.record('task_ready', {
        headless: this.headless,
        viewport: this.viewport,
        persistent: this.isPersistent
      });
      return this.snapshot();
    } catch (err) {
      try { await this.stop('start_failed'); } catch { /* preserve launch error */ }
      this.state = 'failed';
      const we = new WorkspaceError(ErrorCode.BROWSER_LAUNCH, `浏览器会话启动失败: ${err.message}`, {
        details: { taskId: this.taskId }
      });
      this.evidence.recordOp('start', 'error', { message: err.message });
      this.evidence.finalize('failed', { error: we.message });
      throw we;
    }
  }

  classifyRequest(request) {
    if (!request.isNavigationRequest()) {
      return `subresource:${request.resourceType()}`;
    }
    let frame = null;
    let page = null;
    try {
      frame = request.frame();
      page = frame.page();
    } catch { /* ignore */ }
    if (!this.page) return 'main_frame';
    if (page && page !== this.page) return 'popup';
    if (frame && page && frame !== page.mainFrame()) return 'frame_navigation';
    return 'main_frame';
  }

  attachPage(page) {
    if (page.__ahAttached) return;
    page.__ahAttached = true;
    this.pageSeq += 1;
    page.__ahPageId = `p${this.pageSeq}`;
    if (this.page && page !== this.page) {
      page.__ahPopup = true;
      this.evidence.record('popup_page', { pageId: page.__ahPageId, url: page.url() });
      // Playwright attributes the pre-commit popup navigation request to the
      // opener page, so the request-time kind may be main_frame. Reconcile the
      // just-recorded policy block with the confirmed popup page.
      const recent = this.lastPolicyBlock;
      if (recent && Date.now() - recent.at < 2000) {
        this.evidence.record('popup_blocked', {
          host: recent.host,
          url: recent.url,
          reason: recent.reason,
          linkedPolicyBlockAt: recent.at
        });
      }
    }
    page.on('dialog', (dialog) => this.handleDialog(dialog));
    page.on('download', (download) => this.handleDownload(download));
    page.on('websocket', (socket) => {
      this.evidence.record('websocket_event', { url: socket.url().slice(0, 300) });
    });
    // Playwright does not run route handlers for HTTP redirect hops. Record the
    // policy decision for the hop here; the deny-by-default proxy performs the
    // actual block before any response body reaches the renderer.
    page.on('request', (request) => {
      if (!request.isNavigationRequest()) return;
      const from = request.redirectedFrom();
      if (!from) return;
      try {
        assertUrlAllowed(request.url(), this.config);
      } catch (err) {
        let host = '';
        try { host = new URL(request.url()).hostname; } catch { host = ''; }
        this.evidence.countPolicyBlock(`redirect:${host}`);
        this.evidence.record('policy_block', {
          kind: 'redirect',
          host,
          reason: err.message,
          code: err.code || ErrorCode.POLICY_BLOCKED,
          url: request.url().slice(0, 300),
          redirectedFrom: from.url().slice(0, 300)
        });
      }
    });
    page.on('pageerror', (err) => {
      this.evidence.record('page_error', { message: String(err.message || err).slice(0, 300) });
    });
    page.on('framenavigated', (frame) => {
      if (frame === page.mainFrame()) {
        this.evidence.record('navigation', {
          url: page.url(),
          popup: Boolean(page.__ahPopup)
        });
      }
    });
  }

  handleDialog(dialog) {
    const policy = this.dialogPolicy;
    this.lastDialog = {
      type: dialog.type(),
      message: dialog.message(),
      defaultValue: dialog.defaultValue ? dialog.defaultValue() : null,
      at: new Date().toISOString(),
      policy
    };
    this.evidence.countDialog();
    this.evidence.record('dialog', { ...this.lastDialog });
    // Accept/dismiss asynchronously; Playwright keeps the page blocked until done.
    (async () => {
      try {
        if (policy === 'dismiss') await dialog.dismiss();
        else await dialog.accept(dialog.type() === 'prompt' ? (dialog.defaultValue() || '') : undefined);
      } catch (err) {
        this.evidence.record('dialog_error', { message: err.message });
      }
    })();
  }

  async handleDownload(download) {
    const suggested = download.suggestedFilename();
    const safe = sanitizeFilename(suggested);
    this.evidence.record('download_event', {
      suggested,
      sanitized: safe,
      renamed: safe !== suggested,
      url: download.url().slice(0, 300)
    });
    if (this._downloadWaiter) {
      const waiter = this._downloadWaiter;
      this._downloadWaiter = null;
      waiter.resolve(download);
      return;
    }
    try {
      const dest = this.defaultDownloadPath(suggested);
      assertPathInside([this.config.downloadRoot], dest, '自动下载目标路径', { mustExist: false });
      await fsp.mkdir(path.dirname(dest), { recursive: true });
      await download.saveAs(dest);
      this.evidence.countDownload();
      this.evidence.record('download_saved', {
        path: dest,
        suggested,
        sanitized: path.basename(dest),
        bytes: fs.statSync(dest).size,
        auto: true
      });
    } catch (err) {
      this.evidence.record('download_error', { message: err.message, suggested, sanitized: safe });
    }
  }

  defaultDownloadPath(suggested) {
    const dir = path.join(this.config.downloadRoot, this.taskId);
    return uniqueDestination(dir, suggested);
  }

  assertAlive() {
    if (this.stopped) throw new WorkspaceError(ErrorCode.STOPPED, '任务已停止', { details: { taskId: this.taskId } });
    if (this.paused) throw new WorkspaceError(ErrorCode.PAUSED, '任务已暂停，调用 browser_resume 继续', { details: { taskId: this.taskId } });
    if (this.state === 'failed') throw new WorkspaceError(ErrorCode.BROWSER_CRASH, '任务启动失败或浏览器已断开');
  }

  ensurePage() {
    if (this.page && !this.page.isClosed()) return this.page;
    const pages = this.context ? this.context.pages().filter((p) => !p.isClosed()) : [];
    if (pages.length) {
      this.page = pages[pages.length - 1];
      this.attachPage(this.page);
      return this.page;
    }
    throw new WorkspaceError(ErrorCode.BROWSER_CRASH, '没有可用页面，任务可能已关闭');
  }

  async runOp(name, fn, options = {}) {
    this.assertAlive();
    const timeoutMs = options.timeoutMs || this.config.opTimeoutMs;
    const maxRetries = options.retries || 0;
    const started = Date.now();
    let attempt = 0;
    for (;;) {
      try {
        const data = await withTimeout(fn(attempt), timeoutMs + 750, name);
        const durationMs = Date.now() - started;
        this.evidence.recordOp(name, 'ok', { durationMs, attempt, summary: options.summary ? options.summary() : null });
        return ok({ taskId: this.taskId, durationMs, ...(data || {}) });
      } catch (err) {
        const we = asWorkspaceError(err);
        const retryableHere = we.retriable && !(we.code === ErrorCode.TIMEOUT && options.retryOnTimeout === false);
        if (maxRetries > 0 && attempt < maxRetries && retryableHere) {
          attempt += 1;
          this.evidence.countRetry(`${name}: ${we.code}`);
          await sleep(300 * attempt);
          continue;
        }
        const durationMs = Date.now() - started;
        this.evidence.recordOp(name, 'error', { durationMs, attempt, error: we.toJSON().error });
        throw we;
      }
    }
  }

  snapshot() {
    return {
      taskId: this.taskId,
      state: this.stopped ? 'stopped' : this.state,
      paused: this.paused,
      headless: this.headless,
      persistent: this.isPersistent,
      url: this.page && !this.page.isClosed() ? this.page.url() : null,
      title: this._lastTitle || null,
      activeTab: this.activeIndex,
      tabs: this.context ? this.context.pages().filter((p) => !p.isClosed()).length : 0,
      lastDialog: this.lastDialog,
      evidenceDir: this.evidence.dir
    };
  }

  async getState() {
    const self = this;
    return this.runOp('state', async () => {
      const pages = self.context ? self.context.pages().filter((p) => !p.isClosed()) : [];
      const tabs = [];
      for (let i = 0; i < pages.length; i += 1) {
        const page = pages[i];
        let title = '';
        try { title = await page.title(); } catch { title = ''; }
        tabs.push({
          index: i,
          pageId: page.__ahPageId || null,
          url: page.url(),
          title: title.slice(0, 120),
          active: i === self.activeIndex
        });
      }
      if (self.page && !self.page.isClosed()) {
        try { self._lastTitle = await self.page.title(); } catch { /* ignore */ }
      }
      return {
        state: self.state,
        paused: self.paused,
        headless: self.headless,
        persistent: self.isPersistent,
        profile: self.profile,
        viewport: self.viewport,
        url: self.page && !self.page.isClosed() ? self.page.url() : null,
        title: self._lastTitle || '',
        tabs,
        activeIndex: self.activeIndex,
        lastDialog: self.lastDialog,
        evidenceDir: self.evidence.dir
      };
    });
  }

  async goto(rawUrl, options = {}) {
    assertUrlAllowed(rawUrl, this.config);
    const waitUntil = options.waitUntil || 'domcontentloaded';
    const timeout = options.timeoutMs || this.config.navigationTimeoutMs;
    return this.runOp('navigate', async () => {
      const page = this.ensurePage();
      try {
        const response = await page.goto(rawUrl, { waitUntil, timeout });
        let title = '';
        try { title = await page.title(); } catch { /* ignore */ }
        this._lastTitle = title;
        this.activeIndex = Math.max(0, this.context.pages().indexOf(page));
        return {
          url: page.url(),
          title: title.slice(0, 200),
          status: response ? response.status() : null
        };
      } catch (err) {
        // Stop any still-running load so the next navigation is not aborted by
        // the previous one (common after a timeout or connection failure).
        try { await page.evaluate(() => window.stop()); } catch { /* page may be on an error screen */ }
        await sleep(150);
        throw err;
      }
    }, { timeoutMs: timeout, retries: 1, retryOnTimeout: false, summary: () => rawUrl });
  }

  async dom(options = {}) {
    const maxNodes = Math.min(1000, Math.max(10, Number(options.maxNodes) || 300));
    return this.runOp('dom', async () => {
      const page = this.ensurePage();
      const elements = await scanElements(page, { maxNodes });
      let outline = null;
      if (options.includeOutline) {
        outline = await buildOutline(page, { maxLines: Math.min(800, maxNodes * 4) });
      }
      return { ...elements, outline: outline ? outline.lines : undefined, truncated: elements.truncated };
    }, { summary: () => this.taskId });
  }

  async ax(options = {}) {
    const maxNodes = Math.min(1000, Math.max(10, Number(options.maxNodes) || 400));
    return this.runOp('ax', async () => {
      const page = this.ensurePage();
      const tree = await getAccessibilityTree(page, { maxNodes });
      const snapshot = await page.evaluate(() => ({ url: location.href, title: document.title }));
      return { ...tree, ...snapshot };
    });
  }

  async screenshot(options = {}) {
    return this.runOp('screenshot', async () => {
      const page = this.ensurePage();
      const file = this.evidence.nextScreenshotPath(options.label || 'page');
      const buffer = await page.screenshot({
        path: file,
        fullPage: Boolean(options.fullPage),
        type: 'png',
        timeout: options.timeoutMs || this.config.opTimeoutMs
      });
      this.evidence.countScreenshot();
      const viewport = page.viewportSize();
      return {
        path: file,
        bytes: buffer.length,
        fullPage: Boolean(options.fullPage),
        viewport,
        url: page.url(),
        title: await page.title().catch(() => '')
      };
    });
  }

  async click(target, options = {}) {
    const page = this.ensurePage();
    return this.runOp('click', async () => {
      const resolved = await resolveTarget(page, target);
      const timeout = options.timeoutMs || this.config.opTimeoutMs;
      await resolved.locator.click({
        button: options.button || 'left',
        clickCount: options.clickCount || 1,
        timeout,
        force: false
      });
      if (options.waitAfterMs) await sleep(Math.min(5000, Number(options.waitAfterMs)));
      return { clicked: targetDescription(target), resolvedBy: resolved.resolvedBy, url: page.url() };
    }, { summary: () => targetDescription(target) });
  }

  async type(target, options = {}) {
    if (typeof options.text !== 'string') {
      throw new WorkspaceError(ErrorCode.INVALID_INPUT, 'type 操作必须提供 text');
    }
    const page = this.ensurePage();
    return this.runOp('type', async () => {
      const resolved = await resolveTarget(page, target);
      const tag = await resolved.locator.evaluate((el) => el.tagName).catch(() => '');
      const timeout = options.timeoutMs || this.config.opTimeoutMs;
      if (tag === 'SELECT') {
        await resolved.locator.selectOption({ label: options.text }, { timeout }).catch(async () => {
          await resolved.locator.selectOption(options.text, { timeout });
        });
        return { typed: options.text, mode: 'select', value: await resolved.locator.inputValue().catch(() => null) };
      }
      const clear = options.clear !== false;
      if (clear) {
        await resolved.locator.fill(options.text, { timeout });
      } else {
        await resolved.locator.pressSequentially(options.text, {
          delay: Math.min(200, Number(options.delay) || 0),
          timeout
        });
      }
      if (options.pressEnter) await resolved.locator.press('Enter', { timeout });
      const value = await resolved.locator.inputValue({ timeout }).catch(() => null);
      return {
        typed: options.text.length > 200 ? options.text.slice(0, 200) : options.text,
        mode: clear ? 'fill' : 'type',
        value,
        resolvedBy: resolved.resolvedBy
      };
    }, { summary: () => targetDescription(target) });
  }

  async press(options = {}) {
    if (!options.key) throw new WorkspaceError(ErrorCode.INVALID_INPUT, 'press 操作必须提供 key');
    return this.runOp('press', async () => {
      const page = this.ensurePage();
      await page.keyboard.press(options.key, { timeout: options.timeoutMs || this.config.opTimeoutMs });
      return { key: options.key, url: page.url() };
    });
  }

  async scroll(options = {}) {
    const target = options.ref || options.selector || options.text ? options : null;
    return this.runOp('scroll', async () => {
      const page = this.ensurePage();
      if (target) {
        const resolved = await resolveTarget(page, target);
        await resolved.locator.scrollIntoViewIfNeeded({ timeout: options.timeoutMs || this.config.opTimeoutMs });
      } else {
        const size = page.viewportSize() || this.viewport;
        await page.mouse.move(Math.round(size.width / 2), Math.round(size.height / 2));
        await sleep(50);
        await page.mouse.wheel(0, Number(options.deltaY) || 600);
        await sleep(150);
      }
      const scrollY = await page.evaluate(() => window.scrollY);
      return { scrollY };
    });
  }

  async wait(options = {}) {
    const kind = options.kind || (options.urlContains ? 'url' : options.text ? 'text' : 'element');
    const timeout = options.timeoutMs || this.config.opTimeoutMs;
    return this.runOp('wait', async () => {
      const page = this.ensurePage();
      if (kind === 'element' || kind === 'hidden' || kind === 'attached') {
        const resolved = await resolveTarget(page, options);
        const state = kind === 'element' ? (options.state || 'visible') : kind;
        await resolved.locator.waitFor({ state, timeout });
        return { condition: kind, target: targetDescription(options), state };
      }
      if (kind === 'text') {
        if (!options.text) throw new WorkspaceError(ErrorCode.INVALID_INPUT, 'wait text 条件必须提供 text');
        await page.getByText(options.text, { exact: false }).first().waitFor({ state: 'visible', timeout });
        return { condition: 'text', text: options.text };
      }
      if (kind === 'url') {
        const needle = options.urlContains || options.url || '';
        if (!needle) throw new WorkspaceError(ErrorCode.INVALID_INPUT, 'wait url 条件必须提供 urlContains');
        await page.waitForURL((u) => u.toString().includes(needle), { timeout });
        return { condition: 'url', url: page.url() };
      }
      if (kind === 'network_idle') {
        await this.waitForNetworkIdle(timeout, Number(options.quietMs) || 400);
        return { condition: 'network_idle', inflight: this.inflight.size };
      }
      if (kind === 'load') {
        await page.waitForLoadState(options.state || 'load', { timeout });
        return { condition: 'load' };
      }
      if (kind === 'sleep') {
        const ms = Math.min(timeout, Math.max(0, Number(options.ms) || 0));
        await sleep(ms);
        return { condition: 'sleep', ms };
      }
      throw new WorkspaceError(ErrorCode.INVALID_INPUT, `未知 wait 条件: ${kind}`);
    }, { timeoutMs: timeout });
  }

  async waitForNetworkIdle(timeout, quietMs) {
    const deadline = Date.now() + timeout;
    let quietSince = 0;
    while (Date.now() < deadline) {
      if (this.inflight.size === 0) {
        if (!quietSince) quietSince = Date.now();
        if (Date.now() - quietSince >= quietMs) return true;
      } else {
        quietSince = 0;
      }
      await sleep(100);
    }
    throw new WorkspaceError(ErrorCode.TIMEOUT, `网络未在 ${timeout}ms 内空闲（仍有 ${this.inflight.size} 个请求）`, {
      retriable: true
    });
  }

  async tabs(options = {}) {
    const action = options.action || 'list';
    return this.runOp('tabs', async () => {
      const pages = this.context.pages().filter((p) => !p.isClosed());
      if (action === 'list') {
        const tabs = [];
        for (let i = 0; i < pages.length; i += 1) {
          tabs.push({
            index: i,
            pageId: pages[i].__ahPageId || null,
            url: pages[i].url(),
            title: await pages[i].title().catch(() => ''),
            active: i === this.activeIndex
          });
        }
        return { action, tabs };
      }
      if (action === 'new') {
        const page = await this.context.newPage();
        this.attachPage(page);
        if (options.url) {
          assertUrlAllowed(options.url, this.config);
          await page.goto(options.url, { waitUntil: 'domcontentloaded', timeout: this.config.navigationTimeoutMs });
        }
        this.page = page;
        this.activeIndex = this.context.pages().filter((p) => !p.isClosed()).indexOf(page);
        return { action, index: this.activeIndex, url: page.url(), title: await page.title().catch(() => '') };
      }
      if (action === 'switch') {
        const index = Number(options.index);
        if (!Number.isInteger(index) || index < 0 || index >= pages.length) {
          throw new WorkspaceError(ErrorCode.INVALID_INPUT, `标签页 index 无效: ${options.index}`);
        }
        await pages[index].bringToFront();
        this.page = pages[index];
        this.activeIndex = index;
        return { action, index, url: pages[index].url(), title: await pages[index].title().catch(() => '') };
      }
      if (action === 'close') {
        const index = options.index === undefined ? this.activeIndex : Number(options.index);
        if (!Number.isInteger(index) || index < 0 || index >= pages.length) {
          throw new WorkspaceError(ErrorCode.INVALID_INPUT, `标签页 index 无效: ${options.index}`);
        }
        if (pages.length === 1) {
          throw new WorkspaceError(ErrorCode.UNSUPPORTED, '不能关闭最后一个标签页，请使用 browser_stop');
        }
        await pages[index].close();
        const remaining = this.context.pages().filter((p) => !p.isClosed());
        this.activeIndex = Math.max(0, remaining.length - 1);
        this.page = remaining[this.activeIndex] || null;
        return { action, closed: index, remaining: remaining.length, activeIndex: this.activeIndex };
      }
      throw new WorkspaceError(ErrorCode.INVALID_INPUT, `未知 tabs action: ${action}`);
    }, { timeoutMs: options.timeoutMs || this.config.opTimeoutMs });
  }

  async download(target, options = {}) {
    const page = this.ensurePage();
    const timeout = options.timeoutMs || this.config.opTimeoutMs;
    return this.runOp('download', async () => {
      let savePath;
      if (options.saveAs) {
        const candidate = path.isAbsolute(options.saveAs)
          ? options.saveAs
          : path.join(this.config.downloadRoot, this.taskId, options.saveAs);
        savePath = assertPathInside([path.join(this.config.downloadRoot, this.taskId)], candidate, '下载目标路径', { mustExist: false });
      }
      const downloadPromise = new Promise((resolve, reject) => {
        this._downloadWaiter = { resolve, reject };
      });
      try {
        if (target && (target.ref || target.selector || target.text)) {
          const resolved = await resolveTarget(page, target);
          await resolved.locator.click({ timeout });
        }
        const download = await withTimeout(downloadPromise, timeout, 'download');
        const suggested = download.suggestedFilename();
        if (!savePath) savePath = this.defaultDownloadPath(suggested);
        await fsp.mkdir(path.dirname(savePath), { recursive: true });
        await download.saveAs(savePath);
        this.evidence.countDownload();
        const bytes = fs.statSync(savePath).size;
        const sha256 = sha256File(savePath);
        this.evidence.record('download_saved', { path: savePath, suggested, bytes, sha256 });
        return { path: savePath, filename: path.basename(savePath), bytes, sha256, suggested };
      } finally {
        this._downloadWaiter = null;
      }
    }, { timeoutMs: timeout, summary: () => targetDescription(target || {}) });
  }

  async upload(target, options = {}) {
    const files = Array.isArray(options.paths) ? options.paths : (options.path ? [options.path] : []);
    if (files.length === 0) throw new WorkspaceError(ErrorCode.INVALID_INPUT, 'upload 需要 paths 或 path');
    const authorized = files.map((file) => assertPathInside(this.config.uploadRoots, file, '上传文件', { mustExist: true }));
    const page = this.ensurePage();
    return this.runOp('upload', async () => {
      const resolved = await resolveTarget(page, target);
      await resolved.locator.setInputFiles(authorized, { timeout: options.timeoutMs || this.config.opTimeoutMs });
      this.evidence.countUpload();
      const value = await resolved.locator.evaluate((el) => (el.files ? Array.from(el.files).map((f) => ({ name: f.name, size: f.size })) : [])).catch(() => []);
      return { uploaded: authorized.map((p) => path.basename(p)), resolvedBy: resolved.resolvedBy, files: value };
    }, { summary: () => targetDescription(target) });
  }

  async evidenceInfo(options = {}) {
    const files = this.evidence.listFiles();
    let summary = null;
    try {
      summary = JSON.parse(fs.readFileSync(this.evidence.summaryPath, 'utf8'));
    } catch { summary = null; }
    let tail = [];
    if (options.includeEvents) {
      const lines = fs.readFileSync(this.evidence.eventsPath, 'utf8').trim().split('\n').filter(Boolean);
      tail = lines.slice(-Math.min(50, Number(options.limit) || 30)).map((line) => {
        try { return JSON.parse(line); } catch { return { raw: line }; }
      });
    }
    return ok({
      taskId: this.taskId,
      evidenceDir: this.evidence.dir,
      dir: this.evidence.dir,
      summaryPath: this.evidence.summaryPath,
      eventsPath: this.evidence.eventsPath,
      counters: { ...this.evidence.counter },
      files,
      summary,
      eventsTail: tail
    });
  }

  async display(options = {}) {
    const action = options.action || 'info';
    return this.runOp('display', async () => {
      if (this.headless) {
        throw new WorkspaceError(ErrorCode.UNSUPPORTED, 'headless 模式没有可显示的窗口；请用 headless:false 重新打开任务', {
          hint: '先用 browser_stop，再 browser_open({ headless:false })'
        });
      }
      const page = this.ensurePage();
      const cdp = await this.context.newCDPSession(page);
      try {
        const { windowId } = await cdp.send('Browser.getWindowForTarget');
        const monitors = await probeMonitors({ override: this.config.monitorsOverride });
        if (action === 'info') {
          const { bounds } = await cdp.send('Browser.getWindowBounds', { windowId });
          const screen = await page.evaluate(() => ({
            width: window.screen.availWidth,
            height: window.screen.availHeight,
            devicePixelRatio: window.devicePixelRatio
          }));
          const placement = classifyPlacement(bounds, monitors);
          this.evidence.record('display_info', { bounds, placement, monitorSource: monitors.source });
          return {
            action, windowId, bounds, screen,
            monitors: monitors.monitors,
            monitorSource: monitors.source,
            displayMode: placement.mode,
            placement,
            secondaryTarget: this.config.secondaryBounds || null
          };
        }
        if (action === 'move') {
          const parsed = this.config.secondaryBounds ? this.config.secondaryBounds.split(',').map(Number) : null;
          const bounds = {
            left: Number(options.x ?? (parsed ? parsed[0] : 100)),
            top: Number(options.y ?? (parsed ? parsed[1] : 100)),
            width: Number(options.width ?? (parsed ? parsed[2] : this.viewport.width)),
            height: Number(options.height ?? (parsed ? parsed[3] : this.viewport.height))
          };
          if (!Number.isFinite(bounds.left) || !Number.isFinite(bounds.top) || !Number.isFinite(bounds.width) || !Number.isFinite(bounds.height)) {
            throw new WorkspaceError(ErrorCode.INVALID_INPUT, 'display move 需要有效的 x/y/width/height');
          }
          await cdp.send('Browser.setWindowBounds', { windowId, bounds: { ...bounds, windowState: 'normal' } });
          const actual = await cdp.send('Browser.getWindowBounds', { windowId });
          const placement = classifyPlacement(actual.bounds, monitors);
          this.evidence.record('display_move', {
            requested: bounds, actual: actual.bounds, placement, monitorSource: monitors.source
          });
          return {
            action, windowId, requested: bounds, bounds: actual.bounds,
            displayMode: placement.mode,
            placement,
            monitorSource: monitors.source,
            monitors: monitors.monitors
          };
        }
        throw new WorkspaceError(ErrorCode.INVALID_INPUT, `未知 display action: ${action}`);
      } finally {
        try { await cdp.detach(); } catch { /* ignore */ }
      }
    });
  }

  pause() {
    if (this.stopped) throw new WorkspaceError(ErrorCode.STOPPED, '任务已停止');
    this.paused = true;
    this.evidence.record('pause');
    return ok({ taskId: this.taskId, paused: true });
  }

  resume() {
    if (this.stopped) throw new WorkspaceError(ErrorCode.STOPPED, '任务已停止');
    this.paused = false;
    this.evidence.record('resume');
    return ok({ taskId: this.taskId, paused: false });
  }

  async stop(reason = 'requested') {
    if (this.stopped) return ok({ taskId: this.taskId, state: 'stopped', alreadyStopped: true });
    this.paused = false;
    const finalUrl = this.page && !this.page.isClosed() ? this.page.url() : null;
    const finalTitle = this._lastTitle || null;
    this.state = 'stopping';
    try {
      if (this.context) await this.context.close();
    } catch (err) {
      this.evidence.record('close_error', { message: err.message });
    }
    this.context = null;
    this.browser = null;
    this.stopped = true;
    this.state = 'stopped';
    const summary = this.evidence.finalize('stopped', { reason, finalUrl, finalTitle });
    return ok({
      taskId: this.taskId,
      state: 'stopped',
      evidenceDir: this.evidence.dir,
      summary,
      finalUrl,
      finalTitle
    });
  }

  toJSON() {
    return this.snapshot();
  }
}

export { TASK_ID_RE, sha256File };
