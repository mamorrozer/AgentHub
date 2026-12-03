// Unified MCP entry. It owns no browser, no file policy and no scheduler: it
// starts the two reused MCP servers as child processes, filters tools by the
// granted capability profile, forwards calls unchanged, and compacts results.
import path from 'node:path';
import fs from 'node:fs';
import { loadConfig } from './config.mjs';
import { StdioMcpClient, UpstreamError } from './upstream.mjs';
import {
  resolveProfile, visibleBrowserTools, visibleFileTools, capabilityForTool,
  isGateTool, FILE_TOOLS
} from './capabilities.mjs';
import { RawStore, shapeToolResult, shapeValue, shapeBudget, parseUpstreamError } from './shaping.mjs';
import { GatewayAudit } from './audit.mjs';
import { probeMonitors, classifyPlacement } from './monitors.mjs';

const META_TOOLS = [
  {
    name: 'tools_capabilities',
    description: 'Return the granted L03 capability profile, upstream health, live K07 policy revision, and display mode. Read-only.',
    inputSchema: { type: 'object', properties: {}, additionalProperties: false },
    annotations: { readOnlyHint: true, destructiveHint: false }
  },
  {
    name: 'tools_health',
    description: 'Return upstream browser/bridge process health and the last captured stderr lines. Read-only.',
    inputSchema: { type: 'object', properties: {}, additionalProperties: false },
    annotations: { readOnlyHint: true, destructiveHint: false }
  },
  {
    name: 'tools_fetch_raw',
    description: 'Fetch the full payload of an earlier tool result by rawId. Use only when the compact result was truncated.',
    inputSchema: {
      type: 'object',
      properties: {
        rawId: { type: 'string' },
        offset: { type: 'integer', minimum: 0 },
        limit: { type: 'integer', minimum: 1, maximum: 12000 }
      },
      required: ['rawId'],
      additionalProperties: false
    },
    annotations: { readOnlyHint: true, destructiveHint: false }
  }
];

function errorPayload(code, message, details = null, hint = null) {
  return {
    ok: false,
    error: {
      code,
      message,
      details,
      hint,
      retriable: code === 'E_UPSTREAM_TIMEOUT' || code === 'E_UPSTREAM_UNAVAILABLE'
    }
  };
}

function bridgePayload(result) {
  if (result && result.structuredContent && typeof result.structuredContent === 'object') return result.structuredContent;
  const text = (result?.content || []).find((p) => p && p.type === 'text')?.text;
  if (!text) return null;
  try { return JSON.parse(text); } catch { return null; }
}

export class UnifiedGateway {
  constructor(config = loadConfig()) {
    this.config = config;
    this.profile = resolveProfile(config.capabilities);
    this.browser = null;
    this.bridge = null;
    this.browserError = null;
    this.bridgeError = null;
    this.raw = new RawStore(path.join(config.home, 'raw'), config.output.rawTtlMinutes);
    this.audit = new GatewayAudit(path.join(config.home, 'audit', 'gateway.jsonl'));
    this.monitorCache = null;
    this.monitorCachedAt = 0;
  }

  async start() {
    if (this.profile.browserMode) {
      this.browser = new StdioMcpClient({
        name: `browser-${this.profile.browserMode}`,
        command: this.config.browser.command,
        args: this.config.browser.args,
        cwd: this.config.browser.cwd,
        env: this.config.browser.env,
        requestTimeoutMs: 60000
      });
      try {
        await this.browser.start();
      } catch (err) {
        this.browserError = err.code || 'E_UPSTREAM_UNAVAILABLE';
        this.browser = null;
      }
    }
    if (this.profile.fileRead) {
      this.bridge = new StdioMcpClient({
        name: 'local-bridge-v2',
        command: this.config.fileBridge.command,
        args: this.config.fileBridge.args,
        cwd: this.config.fileBridge.cwd,
        env: this.config.fileBridge.env,
        requestTimeoutMs: 60000
      });
      try {
        await this.bridge.start();
      } catch (err) {
        this.bridgeError = err.code || 'E_UPSTREAM_UNAVAILABLE';
        this.bridge = null;
      }
    }
    return this;
  }

  tools() {
    const browserTools = this.browser ? visibleBrowserTools(this.profile, this.browser.tools) : [];
    const fileTools = this.bridge ? visibleFileTools(this.profile, this.bridge.tools) : [];
    return [...META_TOOLS, ...browserTools, ...fileTools];
  }

  async monitorInfo(force = false) {
    const now = Date.now();
    if (!force && this.monitorCache && now - this.monitorCachedAt < 60000) return this.monitorCache;
    this.monitorCache = await probeMonitors({});
    this.monitorCachedAt = now;
    return this.monitorCache;
  }

  async livePolicy() {
    if (!this.profile.fileRead) {
      return { granted: false, reason: 'capability_not_granted' };
    }
    if (!this.bridge) {
      return { granted: true, available: false, error: this.bridgeError || 'E_UPSTREAM_UNAVAILABLE' };
    }
    try {
      const list = bridgePayload(await this.bridge.callTool('list_projects', {}, 15000));
      if (!list) return { granted: true, available: false, error: 'E_UPSTREAM_PROTOCOL' };
      return {
        granted: true,
        available: true,
        source: 'K07 PolicyStore (config file, re-read per call)',
        revision: list.revision || null,
        failClosed: list.failClosed === true,
        projectCount: Array.isArray(list.projects) ? list.projects.length : 0,
        projectErrors: Array.isArray(list.projectErrors) ? list.projectErrors.length : 0,
        projects: (list.projects || []).map((p) => ({
          id: p.id,
          displayName: p.displayName,
          source: p.source,
          rootAliases: (p.roots || []).map((r) => r.alias)
        })),
        defaultPolicy: list.defaultPolicy === true
      };
    } catch (err) {
      return { granted: true, available: false, error: err.code || 'E_UPSTREAM_UNAVAILABLE' };
    }
  }

  async browserSummary() {
    if (!this.profile.browserMode) return { granted: false };
    if (!this.browser) return { granted: true, available: false, error: this.browserError };
    try {
      const health = bridgePayload(await this.browser.callTool('browser_health', {}, 15000)) || {};
      return {
        granted: true,
        available: true,
        mode: this.profile.browserMode,
        activeTasks: health.activeTasks ?? null,
        maxTasks: health.maxTasks ?? null,
        config: health.config ? {
          headless: health.config.headless,
          profileMode: health.config.profileMode,
          networkPolicy: health.config.networkPolicy,
          allowedHosts: health.config.allowedHosts
        } : null,
        playwrightCore: health.playwrightCore || null
      };
    } catch (err) {
      return { granted: true, available: false, error: err.code || 'E_UPSTREAM_UNAVAILABLE' };
    }
  }

  async capabilities() {
    const monitors = await this.monitorInfo();
    const policy = await this.livePolicy();
    const browser = await this.browserSummary();
    return {
      ok: true,
      schema: 'ah-l03-tools.capabilities/1',
      gateway: {
        version: '0.1.0',
        capabilities: this.profile,
        configPath: this.config.configPath
      },
      browser,
      fileRead: policy,
      display: {
        monitorCount: monitors.monitors.length,
        monitorSource: monitors.source,
        monitors: monitors.monitors.map((m) => ({ index: m.index, primary: m.primary, bounds: m.bounds })),
        singleScreenSimulationAvailable: true
      },
      safeguards: {
        syntheticOnlyDefault: true,
        realProjectReadRequiresExplicitK07Config: true,
        publicListener: false,
        remoteTunnel: false,
        onlineModelCalls: 0
      }
    };
  }

  async callTool(name, args = {}) {
    const started = Date.now();
    if (isGateTool(name)) {
      const result = await this._gateTool(name, args);
      this.audit.write({
        tool: name, capability: 'gateway', decision: 'allow', status: result.isError ? 'error' : 'ok',
        code: result.isError ? (result.structuredContent?.error?.code || null) : null,
        duration_ms: Date.now() - started, bytes: Buffer.byteLength(JSON.stringify(result)), rawId: null
      });
      return result;
    }

    const capability = capabilityForTool(name, this.profile);
    if (!capability) {
      const payload = errorPayload(
        'E_CAPABILITY_DENIED',
        `工具 ${name} 未在本次能力档案中授权（${this.profile.granted.join(', ')}）`,
        { granted: this.profile.granted, tool: name }
      );
      this._auditDeny(name, capability, 'E_CAPABILITY_DENIED', started);
      return { content: [{ type: 'text', text: JSON.stringify(payload) }], structuredContent: payload, isError: true };
    }

    let client;
    let upstreamName;
    let forwardedArgs = { ...args };

    if (capability === 'browser') {
      if (this.profile.browserMode === 'headless') {
        if (name === 'browser_display') {
          return this._localError(name, 'E_CAPABILITY_DENIED', 'headless 能力不提供副屏窗口控制；使用 browser 能力获取 display 工具', started);
        }
        if (name === 'browser_open' && args.headless === false) {
          return this._localError(name, 'E_CAPABILITY_DENIED', 'headless 能力禁止以 headless:false 打开窗口', started);
        }
        if (name === 'browser_open') forwardedArgs = { ...forwardedArgs, headless: true };
      }
      client = this.browser;
      upstreamName = 'browser';
    } else {
      client = this.bridge;
      upstreamName = 'local-bridge-v2';
    }

    if (!client) {
      const code = capability === 'browser' ? 'E_UPSTREAM_UNAVAILABLE' : 'E_UPSTREAM_UNAVAILABLE';
      const message = capability === 'browser'
        ? `浏览器上游不可用: ${this.browserError || '未启动'}`
        : `文件桥上不可用: ${this.bridgeError || '未启动'}`;
      this._auditDeny(name, capability, code, started);
      return this._errorResult(code, message);
    }

    let rawResult;
    try {
      rawResult = await client.callTool(name, forwardedArgs, name === 'browser_open' ? 90000 : 60000);
    } catch (err) {
      const code = err instanceof UpstreamError ? err.code : 'E_UPSTREAM';
      this._auditDeny(name, capability, code, started);
      return this._errorResult(code, err.message || '上游调用失败', err.details || null);
    }

    const isError = rawResult?.isError === true;
    if (isError) {
      const error = parseUpstreamError(rawResult);
      const payload = { ok: false, error };
      const shaped = shapeToolResult({ ...rawResult, structuredContent: payload }, this.config.output, { upstream: upstreamName, capability });
      const rawId = this.raw.save({ tool: name, upstream: upstreamName, result: { isError: true, error } });
      const withMeta = { ...shaped.payload, _gateway: { rawId, upstream: upstreamName, capability, truncated: false, elapsedMs: Date.now() - started } };
      this._auditDeny(name, capability, error.code, started, upstreamName, rawId);
      return { content: [{ type: 'text', text: JSON.stringify(withMeta) }], structuredContent: withMeta, isError: true };
    }

    const shaped = shapeToolResult(rawResult, this.config.output, { upstream: upstreamName, capability });
    const rawForStore = {
      ...rawResult,
      content: (rawResult.content || []).filter((part) => part && part.type !== 'image')
    };
    const rawId = this.raw.save({ tool: name, upstream: upstreamName, result: rawForStore });
    const flat = shaped.payload && typeof shaped.payload === 'object' && !Array.isArray(shaped.payload) && 'ok' in shaped.payload;
    const payload = {
      ...(flat ? shaped.payload : { ok: true, data: shaped.payload }),
      _gateway: {
        rawId,
        upstream: upstreamName,
        capability,
        truncated: shaped.truncated,
        bytes: shaped.bytes,
        elapsedMs: Date.now() - started
      }
    };
    const images = (rawResult.content || []).filter((part) => part && part.type === 'image');
    const inline = name === 'browser_screenshot' && args.inline === true && images.length > 0;
    if (!inline && images.length > 0) payload._gateway.imageOmitted = images.length;
    const content = [{ type: 'text', text: JSON.stringify(payload) }];
    if (inline) content.push(images[0]);
    this.audit.write({
      tool: name, capability, decision: 'allow', status: 'ok', code: null,
      upstream: upstreamName, duration_ms: Date.now() - started, bytes: shaped.bytes, rawId
    });
    return { content, structuredContent: payload, isError: false };
  }

  async _gateTool(name, args) {
    if (name === 'tools_capabilities') {
      return { content: [{ type: 'text', text: JSON.stringify(await this.capabilities()) }], isError: false };
    }
    if (name === 'tools_health') {
      const monitors = await this.monitorInfo();
      const payload = {
        ok: true,
        browser: this.browser ? this.browser.health() : { granted: Boolean(this.profile.browserMode), available: false, error: this.browserError },
        fileBridge: this.bridge ? this.bridge.health() : { granted: this.profile.fileRead, available: false, error: this.bridgeError },
        display: { monitorCount: monitors.monitors.length, source: monitors.source },
        profile: this.profile,
        configPath: this.config.configPath,
        policyPath: this.profile.fileRead ? this.config.fileBridge.policyPath : null
      };
      return { content: [{ type: 'text', text: JSON.stringify(payload) }], isError: false };
    }
    if (name === 'tools_fetch_raw') {
      const result = this.raw.read(args.rawId, args.offset, args.limit);
      const payload = result.ok ? result : errorPayload(result.code, result.message);
      return { content: [{ type: 'text', text: JSON.stringify(payload) }], structuredContent: payload, isError: !result.ok };
    }
    throw new Error(`unknown gate tool ${name}`);
  }

  _localError(name, code, message, started) {
    const payload = errorPayload(code, message);
    this._auditDeny(name, 'browser', code, started);
    return { content: [{ type: 'text', text: JSON.stringify(payload) }], structuredContent: payload, isError: true };
  }

  _errorResult(code, message, details = null) {
    const payload = errorPayload(code, message, details);
    return { content: [{ type: 'text', text: JSON.stringify(payload) }], structuredContent: payload, isError: true };
  }

  _auditDeny(name, capability, code, started, upstream = null, rawId = null) {
    this.audit.write({
      tool: name, capability: capability || 'none', decision: 'deny', status: 'error', code,
      upstream, duration_ms: Date.now() - started, bytes: 0, rawId
    });
  }

  async stop() {
    if (this.browser) await this.browser.close();
    if (this.bridge) await this.bridge.close();
    this.browser = null;
    this.bridge = null;
  }
}
