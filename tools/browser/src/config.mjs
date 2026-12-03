// K06 Browser Workspace configuration.
// Every value is explicit; nothing is inherited from the user's daily browser.
import path from 'node:path';
import fs from 'node:fs';
import os from 'node:os';
import { fileURLToPath } from 'node:url';

const MODULE_DIR = path.dirname(fileURLToPath(import.meta.url));
export const PROJECT_ROOT = path.resolve(MODULE_DIR, '..');

function bool(value, fallback) {
  if (value === undefined || value === null || value === '') return fallback;
  return ['1', 'true', 'yes', 'on'].includes(String(value).toLowerCase());
}

function int(value, fallback, min, max) {
  const n = Number.parseInt(value, 10);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, n));
}

function splitList(value) {
  if (!value) return [];
  return String(value)
    .split(';')
    .map((s) => s.trim())
    .filter(Boolean);
}

export function loadConfig(overrides = {}) {
  const home = path.resolve(overrides.home || process.env.AGENTHUB_BROWSER_HOME || path.join(PROJECT_ROOT, 'var'));
  const downloadRoot = path.resolve(overrides.downloadRoot || process.env.AGENTHUB_BROWSER_DOWNLOAD_ROOT || path.join(home, 'downloads'));
  const uploadRoots = (overrides.uploadRoots || splitList(process.env.AGENTHUB_BROWSER_UPLOAD_ROOTS).concat([path.join(home, 'uploads')]))
    .map((p) => path.resolve(p));

  const config = {
    home,
    evidenceRoot: path.join(home, 'evidence'),
    profileRoot: path.join(home, 'profiles'),
    downloadRoot,
    uploadRoots,
    logRoot: path.join(home, 'logs'),
    headless: bool(overrides.headless ?? process.env.AGENTHUB_BROWSER_HEADLESS, true),
    profileMode: (overrides.profileMode || process.env.AGENTHUB_BROWSER_PROFILE_MODE || 'context') === 'persistent' ? 'persistent' : 'context',
    maxTasks: int(overrides.maxTasks ?? process.env.AGENTHUB_BROWSER_MAX_TASKS, 4, 1, 16),
    opTimeoutMs: int(overrides.opTimeoutMs ?? process.env.AGENTHUB_BROWSER_OP_TIMEOUT_MS, 15000, 1000, 120000),
    navigationTimeoutMs: int(overrides.navigationTimeoutMs ?? process.env.AGENTHUB_BROWSER_NAV_TIMEOUT_MS, 30000, 1000, 180000),
    networkPolicy: (overrides.networkPolicy || process.env.AGENTHUB_BROWSER_NETWORK_POLICY || 'local_only').toLowerCase(),
    allowedHosts: overrides.allowedHosts || splitList(process.env.AGENTHUB_BROWSER_ALLOWED_HOSTS),
    extraBlockedHostPatterns: overrides.extraBlockedHostPatterns || splitList(process.env.AGENTHUB_BROWSER_BLOCKED_HOST_PATTERNS),
    // Production default: loopback is available only on the explicit local
    // ports used by this release.  Callers may pin a different list or turn
    // loopback off; an empty env list never means "all ports".
    allowLoopback: overrides.allowLoopback ?? bool(process.env.AGENTHUB_BROWSER_ALLOW_LOOPBACK, true),
    loopbackPorts: overrides.loopbackPorts || (process.env.AGENTHUB_BROWSER_LOOPBACK_PORTS
      ? splitList(process.env.AGENTHUB_BROWSER_LOOPBACK_PORTS)
          .map((p) => Number.parseInt(p, 10))
          .filter((p) => Number.isFinite(p) && p > 0 && p < 65536)
      : [8765, 8767, 8770, 8799, 8877, 8910]),
    allowPrivateNetwork: overrides.allowPrivateNetwork ?? bool(process.env.AGENTHUB_BROWSER_ALLOW_PRIVATE_NETWORK, false),
    resolveGuard: overrides.resolveGuard ?? bool(process.env.AGENTHUB_BROWSER_RESOLVE_GUARD, true),
    monitorsOverride: overrides.monitorsOverride || process.env.AGENTHUB_BROWSER_MONITORS_OVERRIDE || '',
    secondaryBounds: overrides.secondaryBounds || process.env.AGENTHUB_BROWSER_SECONDARY_BOUNDS || '',
    viewport: overrides.viewport || {
      width: int(process.env.AGENTHUB_BROWSER_VIEWPORT_WIDTH, 1280, 320, 3840),
      height: int(process.env.AGENTHUB_BROWSER_VIEWPORT_HEIGHT, 800, 240, 2160)
    },
    locale: overrides.locale || process.env.AGENTHUB_BROWSER_LOCALE || 'zh-CN'
  };

  if (!['sensitive_blocklist', 'local_only', 'allow_all'].includes(config.networkPolicy)) {
    config.networkPolicy = 'sensitive_blocklist';
  }
  return config;
}

export function ensureDirectories(config) {
  for (const dir of [config.home, config.evidenceRoot, config.profileRoot, config.downloadRoot, config.logRoot, ...config.uploadRoots]) {
    fs.mkdirSync(dir, { recursive: true });
  }
  return config;
}

export function describeHost() {
  return {
    platform: os.platform(),
    release: os.release(),
    node: process.version,
    cwd: process.cwd()
  };
}
