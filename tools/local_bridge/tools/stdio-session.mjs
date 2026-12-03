import { spawn } from 'node:child_process';
import path from 'node:path';

export function runSession(configPath, lines, options = {}) {
  const cwd = path.resolve(import.meta.dirname, '..');
  const child = spawn(process.execPath, ['src/server.mjs', 'stdio'], {
    cwd,
    env: { ...process.env, AH_LB_CONFIG: configPath, ...(options.env || {}) },
    stdio: ['pipe', 'pipe', 'pipe']
  });
  const out = [];
  const err = [];
  child.stdout.setEncoding('utf8');
  child.stderr.setEncoding('utf8');
  child.stdout.on('data', c => out.push(c));
  child.stderr.on('data', c => err.push(c));
  for (const line of lines) child.stdin.write((typeof line === 'string' ? line : JSON.stringify(line)) + (options.crlf ? '\r\n' : '\n'));
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { child.kill(); reject(new Error(`stdio timeout: ${err.join('')}`)); }, options.timeout ?? 8000);
    child.once('error', reject);
    child.stdin.end();
    child.once('exit', code => {
      clearTimeout(timer);
      let responses;
      try { responses = out.join('').trim().split(/\r?\n/).filter(Boolean).map(line => JSON.parse(line)); }
      catch (e) { return reject(new Error(`non-JSON stdout: ${out.join('')}`)); }
      resolve({ code, responses, stderr: err.join('') });
    });
  });
}

export function legacyInit(id, version) {
  return { jsonrpc: '2.0', id, method: 'initialize', params: { protocolVersion: version, capabilities: {}, clientInfo: { name: 'ah-lb-probe', version: '1.0' } } };
}

export function modernRequest(method, params, id) {
  return {
    jsonrpc: '2.0', id, method,
    params: {
      ...params,
      _meta: {
        'io.modelcontextprotocol/protocolVersion': '2026-07-28',
        'io.modelcontextprotocol/clientInfo': { name: 'ah-lb-probe', version: '1.0' },
        'io.modelcontextprotocol/clientCapabilities': {}
      }
    }
  };
}
