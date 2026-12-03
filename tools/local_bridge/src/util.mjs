import crypto from 'node:crypto';

export const SERVER_NAME = 'AgentHub Local Bridge V2';
export const SERVER_VERSION = '0.2.0';

export const MODERN_VERSION = '2026-07-28';
export const LEGACY_VERSIONS = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'];
export const SUPPORTED_VERSIONS = [MODERN_VERSION, ...LEGACY_VERSIONS];

export const META_VERSION = 'io.modelcontextprotocol/protocolVersion';
export const META_CLIENT = 'io.modelcontextprotocol/clientInfo';
export const META_CAPABILITIES = 'io.modelcontextprotocol/clientCapabilities';

export const HARD_LIMITS = Object.freeze({
  maxFileBytes: 8 * 1024 * 1024,
  maxReadLines: 5000,
  maxSearchResults: 500,
  maxDepth: 32,
  maxResponseBytes: 4 * 1024 * 1024,
  maxConcurrent: 32,
  maxSearchMs: 30_000,
  maxScanFiles: 20_000,
  auditMaxBytes: 16 * 1024 * 1024
});

export const DEFAULT_LIMITS = Object.freeze({
  maxFileBytes: 2_000_000,
  maxReadLines: 2000,
  maxSearchResults: 200,
  maxDepth: 12,
  maxResponseBytes: 1_000_000,
  maxConcurrent: 8,
  maxSearchMs: 5_000,
  maxScanFiles: 5_000,
  auditMaxBytes: 1_000_000
});

export function err(code, message = code) {
  const e = new Error(message);
  e.code = code;
  return e;
}

export function sha256Hex(data) {
  return crypto.createHash('sha256').update(data).digest('hex');
}

export function shortHash(value, length = 16) {
  return sha256Hex(Buffer.isBuffer(value) ? value : Buffer.from(String(value), 'utf8')).slice(0, length);
}

export function sameConstant(a, b) {
  const aa = Buffer.from(String(a ?? ''));
  const bb = Buffer.from(String(b ?? ''));
  return aa.length === bb.length && crypto.timingSafeEqual(aa, bb);
}

export function isWindowsSpecial(p) {
  return /^\\\\[?.\\]/.test(p) || /^\\\\/.test(p);
}

export function driveAbsolute(p) {
  return /^[a-z]:[\\/]/i.test(p);
}

export function relWithinCI(root, target) {
  const r = root.replace(/[\\/]+$/, '');
  const t = target.replace(/[\\/]+$/, '');
  if (r.toLowerCase() === t.toLowerCase()) return '';
  const prefix = r + '\\';
  if (!t.toLowerCase().startsWith(prefix.toLowerCase())) return null;
  return t.slice(prefix.length);
}

export function boolArg(args, key, fallback = false) {
  const v = args[key] === undefined ? fallback : args[key];
  if (typeof v !== 'boolean') throw err('E_ARGUMENT', `${key} must be a boolean.`);
  return v;
}

export function intArg(args, key, fallback, max, min = 0) {
  const v = args[key] === undefined ? fallback : args[key];
  if (!Number.isSafeInteger(v) || v < min || v > max) throw err('E_ARGUMENT', `${key} must be an integer from ${min} to ${max}.`);
  return v;
}

export function validateObject(args, required, optional = []) {
  if (!args || typeof args !== 'object' || Array.isArray(args)) throw err('E_ARGUMENT', 'arguments must be an object.');
  const allowed = new Set([...required, ...optional]);
  for (const key of Object.keys(args)) if (!allowed.has(key)) throw err('E_ARGUMENT', `Unknown argument: ${key}`);
  for (const key of required) if (!(key in args)) throw err('E_ARGUMENT', `Missing argument: ${key}`);
}

export function textContent(text) {
  return [{ type: 'text', text: String(text) }];
}
