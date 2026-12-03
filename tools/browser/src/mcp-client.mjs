// Reusable MCP stdio client. AgentHub Controller / desktop panel can import it
// or simply spawn `node mcp/server.mjs` directly.
import { spawn } from 'node:child_process';
import readline from 'node:readline';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
export const SERVER_PATH = path.resolve(here, '..', 'mcp', 'server.mjs');

export class McpClient {
  constructor(env = {}, options = {}) {
    this.proc = spawn(process.execPath, [options.serverPath || SERVER_PATH], {
      stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env, AGENTHUB_BROWSER_DEBUG: '0', ...env }
    });
    this.pending = new Map();
    this.nextId = 1;
    this.stderr = '';
    this.closed = false;
    this.proc.stderr.on('data', (chunk) => { this.stderr += chunk.toString(); });
    this.rl = readline.createInterface({ input: this.proc.stdout, crlfDelay: Infinity });
    this.rl.on('line', (line) => {
      if (!line.trim()) return;
      let msg;
      try { msg = JSON.parse(line); } catch {
        this.stderr += `bad json: ${line}\n`;
        return;
      }
      if (msg.id !== undefined && this.pending.has(msg.id)) {
        const { resolve, reject, timer } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        clearTimeout(timer);
        if (msg.error) reject(new Error(`${msg.error.code}: ${msg.error.message}`));
        else resolve(msg.result);
      }
    });
    this.proc.on('exit', (code) => {
      this.closed = true;
      for (const { reject, timer } of this.pending.values()) {
        clearTimeout(timer);
        reject(new Error(`MCP server exited with ${code}: ${this.stderr.slice(-500)}`));
      }
      this.pending.clear();
    });
  }

  request(method, params = {}, timeoutMs = 60000) {
    if (this.closed) return Promise.reject(new Error('MCP server already closed'));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`MCP request timeout: ${method}`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.proc.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
    });
  }

  async initialize() {
    const result = await this.request('initialize', {
      protocolVersion: '2024-11-05',
      capabilities: {},
      clientInfo: { name: 'agenthub-browser-client', version: '0.1.0' }
    });
    this.proc.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n');
    return result;
  }

  callTool(name, args = {}, timeoutMs = 60000) {
    return this.request('tools/call', { name, arguments: args }, timeoutMs);
  }

  listTools() {
    return this.request('tools/list', {});
  }

  async close() {
    if (this.closed) return;
    try {
      await this.request('shutdown', {}, 10000);
    } catch { /* server may exit before replying */ }
    await new Promise((resolve) => setTimeout(resolve, 200));
    if (!this.closed) {
      this.proc.kill();
      this.closed = true;
    }
    this.rl.close();
  }
}

export function parseToolResult(result) {
  const text = result.content && result.content.find((c) => c.type === 'text');
  if (!text) return null;
  try { return JSON.parse(text.text); } catch { return { raw: text.text }; }
}
