// URL / path / filename policy.
// The adapter never launches the user's daily Chrome or Edge profile, and by
// default refuses finance, payment and competition hosts so tests and demos
// cannot touch real third-party systems.
//
// L03 adds explicit sub-resource / redirect / popup / WebSocket classification
// and loopback / private-network controls. Defaults keep K06 behaviour for
// loopback, while private ranges are denied unless explicitly enabled.
import path from 'node:path';
import fs from 'node:fs';
import dns from 'node:dns/promises';
import net from 'node:net';
import { WorkspaceError, ErrorCode } from './errors.mjs';

const DEFAULT_BLOCKED_HOST_PATTERNS = [
  'alipay\\.com', 'alipay\\.cn', 'tenpay\\.com', 'paypal\\.com', 'stripe\\.com',
  'unionpay\\.com', 'wechatpay', 'pay\\.tmall\\.com', 'pay\\.taobao\\.com',
  'bank', 'banking', 'casino', 'lottery', 'betting', 'sportsbook',
  'forex', 'brokerage', 'securities', 'stock', 'trading',
  'contest', 'competition'
];

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]', '0:0:0:0:0:0:0:1']);
const PRIVATE_V4 = [
  /^10\./,
  /^127\./,
  /^192\.168\./,
  /^172\.(1[6-9]|2\d|3[0-1])\./,
  /^169\.254\./,
  /^0\./,
  /^100\.(6[4-9]|[7-9]\d|1[0-2]\d)\./
];
const PRIVATE_V6 = [/^\[?fc/i, /^\[?fd/i, /^\[?fe[89ab]/i, /^\[?::ffff:127\./i];

function hostMatches(host, pattern) {
  try {
    return new RegExp(pattern, 'i').test(host);
  } catch {
    return false;
  }
}

function normalizeHost(host) {
  return String(host || '').toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '');
}

export function isLoopbackHost(host) {
  const normalized = normalizeHost(host);
  return LOOPBACK_HOSTS.has(normalized) || normalized.endsWith('.localhost');
}

export function isPrivateHost(host) {
  const normalized = normalizeHost(host);
  if (isLoopbackHost(normalized)) return true;
  if (net.isIP(normalized) === 6) {
    // WHATWG canonicalization handles compressed, dotted and expanded forms.
    const canonical = new URL(`http://[${normalized}]/`).hostname.slice(1,-1);
    if (canonical === '::' || canonical === '::1' || canonical.startsWith('::ffff:')) return true;
    return PRIVATE_V6.some((re) => re.test(canonical));
  }
  return PRIVATE_V4.some((re) => re.test(normalized));
}

function hostPortAllowed(host, port, config) {
  const list = config.loopbackPorts || [];
  if (list.length === 0) return { allowed: false, reason: 'no loopback ports allowlisted' };
  if (!port) return { allowed: false, reason: 'loopback port not specified' };
  const n = Number.parseInt(port, 10);
  return list.includes(n)
    ? { allowed: true, reason: 'loopback port allowlisted' }
    : { allowed: false, reason: `loopback port ${n} not allowlisted` };
}

export function hostPolicy(host, config, options = {}) {
  const normalized = normalizeHost(host);
  if (!normalized) return { allowed: false, reason: 'empty host' };

  const allowedExplicit = (config.allowedHosts || []).some((h) => normalized === h.toLowerCase() || normalized.endsWith('.' + h.toLowerCase()));
  if (allowedExplicit) return { allowed: true, reason: 'explicit allowlist' };

  if (isLoopbackHost(normalized)) {
    if (config.allowLoopback === false) return { allowed: false, reason: 'loopback access disabled', code: ErrorCode.POLICY_BLOCKED };
    const portDecision = hostPortAllowed(normalized, options.port, config);
    if (!portDecision.allowed) return { allowed: false, reason: portDecision.reason, code: ErrorCode.POLICY_BLOCKED };
    return { allowed: true, reason: 'loopback' };
  }

  if (isPrivateHost(normalized)) {
    if (config.allowPrivateNetwork !== true) {
      return { allowed: false, reason: 'private network address denied', code: ErrorCode.POLICY_BLOCKED };
    }
    return { allowed: true, reason: 'private network explicitly allowed' };
  }

  if (config.networkPolicy === 'local_only') {
    return { allowed: false, reason: 'network policy local_only', code: ErrorCode.POLICY_BLOCKED };
  }

  const patterns = config.networkPolicy === 'allow_all'
    ? (config.extraBlockedHostPatterns || [])
    : DEFAULT_BLOCKED_HOST_PATTERNS.concat(config.extraBlockedHostPatterns || []);

  for (const p of patterns) {
    if (hostMatches(normalized, p)) {
      return { allowed: false, reason: `host matches blocked pattern "${p}"` };
    }
  }
  return { allowed: true, reason: 'public host' };
}

const ALLOWED_SCHEMES = new Set(['http:', 'https:', 'ws:', 'wss:']);

export function assertUrlAllowed(rawUrl, config) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new WorkspaceError(ErrorCode.INVALID_INPUT, `URL 无法解析: ${rawUrl}`);
  }
  if (parsed.username || parsed.password) {
    throw new WorkspaceError(ErrorCode.POLICY_BLOCKED, 'URL 中包含账号凭据，已拒绝访问');
  }
  if (parsed.protocol === 'file:') {
    if (parsed.hostname) throw new WorkspaceError(ErrorCode.POLICY_BLOCKED, 'Remote file URLs are denied');
    let filePath;
    try { filePath = path.resolve(decodeURIComponent(parsed.pathname.replace(/^\/([A-Za-z]:)/, '$1'))); }
    catch { throw new WorkspaceError(ErrorCode.INVALID_INPUT, 'Invalid file URL encoding'); }
    if (!isInsideRoots(config.fileRoots || [], filePath)) {
      throw new WorkspaceError(ErrorCode.POLICY_BLOCKED, 'file:// 仅允许访问工作区授权目录', {
        details: { filePath }
      });
    }
    return { allowed: true, protocol: 'file', host: '', path: filePath };
  }
  if (!ALLOWED_SCHEMES.has(parsed.protocol)) {
    throw new WorkspaceError(ErrorCode.POLICY_BLOCKED, `不支持的协议: ${parsed.protocol}`);
  }
  const decision = hostPolicy(parsed.hostname, config, { port: parsed.port });
  if (!decision.allowed) {
    throw new WorkspaceError(ErrorCode.POLICY_BLOCKED, `网络策略拒绝访问 ${parsed.hostname}: ${decision.reason}`, {
      details: { host: parsed.hostname, policy: config.networkPolicy }
    });
  }
  return { allowed: true, protocol: parsed.protocol, host: parsed.hostname, url: parsed.toString() };
}

// Used by the Playwright request/WebSocket routers. data:/blob:/about: never
// reach a network host and are always local to the page.
export function assertRequestAllowed(rawUrl, config, kind = 'subresource') {
  if (!rawUrl || rawUrl.startsWith('data:') || rawUrl.startsWith('blob:') || rawUrl.startsWith('about:')) {
    return { allowed: true, localScheme: true };
  }
  return assertUrlAllowed(rawUrl, config);
}

function isLiteralIp(host) {
  return /^\[[0-9a-f:]+\]$/i.test(host) || /^\d{1,3}(\.\d{1,3}){3}$/.test(host);
}

// Optional DNS resolution guard against hostnames that resolve to loopback or
// private space. It is not a DNS-rebinding-proof control and is off by default.
export async function assertResolvedHostAllowed(host, config) {
  if (!config.resolveGuard || !host || isLiteralIp(host) || host === 'localhost') return { allowed: true };
  let address;
  try {
    const result = await dns.lookup(host, { family: 0 });
    address = result?.address || '';
  } catch (err) {
    return { allowed: false, reason: `dns resolution failed: ${err.code || err.message}` };
  }
  if (isLoopbackHost(address) || isPrivateHost(address)) {
    return { allowed: false, reason: `host resolves to private address ${address}` };
  }
  return { allowed: true, address };
}

function rootsReal(roots) {
  return roots.map((root) => {
    const abs = path.resolve(root);
    try {
      return fs.realpathSync.native(abs);
    } catch {
      return abs;
    }
  });
}

export function isInsideRoots(roots, candidate) {
  const abs = path.resolve(candidate);
  const realRoots = rootsReal(roots);
  let realCandidate;
  try {
    realCandidate = fs.realpathSync.native(abs);
  } catch {
    // Target may not exist yet (download destination): verify the closest
    // existing parent instead, which also catches symlink escapes.
    let parent = path.dirname(abs);
    let realParent = null;
    while (parent !== path.dirname(parent)) {
      try {
        realParent = fs.realpathSync.native(parent);
        break;
      } catch {
        parent = path.dirname(parent);
      }
    }
    realCandidate = realParent ? path.join(realParent, path.relative(parent, abs)) : abs;
  }
  const fold = (value) => process.platform === 'win32' ? value.toLowerCase() : value;
  return realRoots.some((root) => fold(realCandidate) === fold(root) || fold(realCandidate).startsWith(fold(root + path.sep)));
}

export function assertPathInside(roots, candidate, label, options = {}) {
  const abs = path.resolve(candidate);
  if (options.mustExist !== false) {
    try {
      fs.accessSync(abs, fs.constants.F_OK);
    } catch {
      throw new WorkspaceError(ErrorCode.PATH_NOT_AUTHORIZED, `${label} 不存在: ${abs}`);
    }
  }
  if (!isInsideRoots(roots, abs)) {
    throw new WorkspaceError(ErrorCode.PATH_NOT_AUTHORIZED, `${label} 不在授权目录内: ${abs}`, {
      details: { candidate: abs, roots }
    });
  }
  return abs;
}

const RESERVED_WINDOWS = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i;

export function sanitizeFilename(name, fallback = 'download.bin') {
  let base = path.basename(String(name || '')).replace(/[<>:"/\\|?*\u0000-\u0019]/g, '_').trim();
  base = base.replace(/^\.+/, '');
  if (!base || base === '.' || base === '..') base = fallback;
  if (RESERVED_WINDOWS.test(base)) base = '_' + base;
  if (base.length > 120) {
    const ext = path.extname(base).slice(0, 20);
    base = base.slice(0, 120 - ext.length) + ext;
  }
  return base;
}

export function uniqueDestination(dir, filename) {
  const safe = sanitizeFilename(filename);
  let dest = path.join(dir, safe);
  if (!fs.existsSync(dest)) return dest;
  const ext = path.extname(safe);
  const stem = safe.slice(0, safe.length - ext.length);
  for (let i = 1; i < 1000; i += 1) {
    dest = path.join(dir, `${stem}-${i}${ext}`);
    if (!fs.existsSync(dest)) return dest;
  }
  throw new WorkspaceError(ErrorCode.INTERNAL, '无法为下载文件生成唯一文件名');
}
