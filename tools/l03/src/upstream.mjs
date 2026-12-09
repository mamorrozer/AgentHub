// Minimal newline-delimited JSON-RPC 2.0 client for the two reused MCP
// servers. It never inspects or rewrites their tool logic; it only transports
// requests and returns the exact upstream result.
import { spawn } from 'node:child_process';
import readline from 'node:readline';
import { EventEmitter } from 'node:events';

export class UpstreamError extends Error {
  constructor(code, message, details = null) {
    super(message);
    this.name = 'UpstreamError';
    this.code = code;
    this.details = details;
  }
}

export class StdioMcpClient extends EventEmitter {
  constructor({ name, command, args, cwd, env, requestTimeoutMs = 60000 }) {
    super();
    this.name = name;
    this.command = command;
    this.args = args || [];
    this.cwd = cwd;
    this.env = { ...process.env, ...(env || {}) };
    this.requestTimeoutMs = requestTimeoutMs;
    this.child = null;
    this.pending = new Map();
    this.nextId = 1;
    this.stderrTail = [];
    this.closed = false;
    this.serverInfo = null;
    this.protocolVersion = null;
    this.tools = [];
  }

  async start() {
    if (this.child) return this;
    this.child = spawn(this.command, this.args, {
      cwd: this.cwd,
      env: this.env,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true
    });

    this.child.on('error', (err) => this._failAll('E_UPSTREAM_SPAWN', `${this.name} 启动失败: ${err.message}`));
    this.child.on('exit', (code, signal) => {
      if (!this.closed) this._failAll('E_UPSTREAM_EXIT', `${this.name} 已退出 (code=${code}, signal=${signal})`);
    });

    const rl = readline.createInterface({ input: this.child.stdout, crlfDelay: Infinity });
    rl.on('line', (line) => this._onLine(line));

    const errRl = readline.createInterface({ input: this.child.stderr, crlfDelay: Infinity });
    errRl.on('line', (line) => {
      if (!line.trim()) return;
      this.stderrTail.push(line.slice(0, 500));
      if (this.stderrTail.length > 80) this.stderrTail.shift();
    });

    const init = await this.request('initialize', {
      protocolVersion: '2025-06-18',
      capabilities: { roots: { listChanged: false } },
      clientInfo: { name: 'agenthub-l03-unified-gateway', version: '0.1.0' }
    }, 15000);
    this.protocolVersion = init?.protocolVersion || '2025-06-18';
    this.serverInfo = init?.serverInfo || null;
    this.notify('notifications/initialized', {});
    const list = await this.request('tools/list', {}, 15000);
    this.tools = Array.isArray(list?.tools) ? list.tools : [];
    return this;
  }

  _onLine(line) {
    const trimmed = line.trim();
    if (!trimmed) return;
    let message;
    try {
      message = JSON.parse(trimmed);
    } catch {
      this.stderrTail.push(`[non-json stdout] ${trimmed.slice(0, 200)}`);
      return;
    }
    if (message.id === undefined || message.id === null) {
      this.emit('notification', message);
      return;
    }
    const entry = this.pending.get(message.id);
    if (!entry) return;
    this.pending.delete(message.id);
    clearTimeout(entry.timer);
    if (message.error) {
      entry.reject(new UpstreamError(
        entry.method === 'tools/call' ? 'E_UPSTREAM_TOOL' : 'E_UPSTREAM_PROTOCOL',
        message.error.message || 'upstream error',
        { jsonrpcCode: message.error.code, data: message.error.data }
      ));
      return;
    }
    entry.resolve(message.result);
  }

  _failAll(code, message) {
    for (const [id, entry] of this.pending) {
      clearTimeout(entry.timer);
      entry.reject(new UpstreamError(code, message, { requestId: id, method: entry.method }));
    }
    this.pending.clear();
  }

  request(method, params = {}, timeoutMs = this.requestTimeoutMs) {
    if (!this.child || this.child.exitCode !== null) {
      return Promise.reject(new UpstreamError('E_UPSTREAM_EXIT', `${this.name} 未运行`));
    }
    const id = this.nextId++;
    const payload = { jsonrpc: '2.0', id, method, params };
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new UpstreamError('E_UPSTREAM_TIMEOUT', `${this.name} ${method} 超时 (${timeoutMs}ms)`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer, method });
      this.child.stdin.write(JSON.stringify(payload) + '\n', (err) => {
        if (!err) return;
        clearTimeout(timer);
        this.pending.delete(id);
        reject(new UpstreamError('E_UPSTREAM_WRITE', `${this.name} 写入失败: ${err.message}`));
      });
    });
  }

  notify(method, params = {}) {
    if (!this.child || this.child.exitCode !== null) return;
    try {
      this.child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method, params }) + '\n');
    } catch { /* best effort */ }
  }

  async callTool(name, args, timeoutMs = this.requestTimeoutMs) {
    return this.request('tools/call', { name, arguments: args || {} }, timeoutMs);
  }

  async toolsList() {
    return this.request('tools/list', {}, 15000);
  }

  health() {
    return {
      name: this.name,
      running: Boolean(this.child && this.child.exitCode === null),
      pid: this.child ? this.child.pid : null,
      serverInfo: this.serverInfo,
      protocolVersion: this.protocolVersion,
      toolCount: this.tools.length,
      stderrTail: this.stderrTail.slice(-5)
    };
  }

  async close() {
    if (!this.child) return;
    const child = this.child;
    const exited = () => child.exitCode !== null || child.signalCode !== null;
    const waitExit = (ms) => new Promise((resolve) => {
      if (exited()) return resolve();
      const done = () => { clearTimeout(timer); child.off('exit', done); resolve(); };
      const timer = setTimeout(done, ms);
      child.once('exit', done);
    });
    if (!exited()) {
      try { await this.request('shutdown', {}, 3000); } catch { /* bounded graceful attempt */ }
      try { child.stdin.end(); } catch { /* ignore */ }
      await waitExit(3000);
    }
    this.closed = true;
    this._failAll('E_UPSTREAM_EXIT', `${this.name} closed`);
    if (!exited()) {
      if (process.platform === 'win32' && child.pid) {
        await new Promise((resolve) => {
          const killer = spawn('taskkill', ['/PID', String(child.pid), '/T', '/F'], {windowsHide:true, stdio:'ignore'});
          killer.once('error', resolve); killer.once('exit', resolve);
        });
      } else { try { child.kill('SIGKILL'); } catch { /* ignore */ } }
      await waitExit(3000);
    }
    this.child = null;
  }
}
