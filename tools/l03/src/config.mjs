// L03 gateway configuration. All paths resolve relative to the config file;
// environment variables may override commands, policy files and capabilities.
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { fileURLToPath } from 'node:url';

export const PROJECT_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
export const TREE_ROOT = path.resolve(PROJECT_ROOT, '..', '..');

const DEFAULT_BUNDLE_ROOT = path.join(TREE_ROOT, 'tools');
const DEFAULT_PYTHON = path.join(TREE_ROOT, '.venv', 'Scripts', 'python.exe');

function envList(value) {
  if (!value) return null;
  return String(value)
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
}

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

function resolveMaybeRelative(base, value, fallback) {
  if (!value) return fallback;
  return path.isAbsolute(value) ? value : path.resolve(base, value);
}

export function loadConfig(options = {}) {
  const configPath = path.resolve(
    options.configPath || process.env.AH_L03_CONFIG || path.join(PROJECT_ROOT, 'config', 'l03.config.json')
  );
  const base = path.dirname(configPath);
  let raw = {};
  try {
    raw = readJson(configPath);
  } catch (err) {
    throw new Error(`AH_L03_CONFIG 无法读取: ${configPath} (${err.message})`);
  }

  const defaultHome = path.join(process.env.AGENTHUB_DATA_DIR || path.join(os.tmpdir(), 'agenthub-data'), 'l03');
  const configuredHome = raw.home && raw.home !== '../var' ? resolveMaybeRelative(base, raw.home, defaultHome) : defaultHome;
  const home = path.resolve(options.home || process.env.AH_L03_HOME || configuredHome);
  const browserRaw = raw.browser || {};
  const browserRoot = path.resolve(
    options.browserHome ||
    process.env.AH_L03_BROWSER_HOME ||
    resolveMaybeRelative(base, browserRaw.home, path.join(DEFAULT_BUNDLE_ROOT, 'browser'))
  );

  const capabilities = envList(process.env.AH_L03_CAPABILITIES) || raw.capabilities || ['headless', 'file_read'];

  const envHeadless = process.env.AH_L03_BROWSER_HEADLESS;
  const browserHeadless = envHeadless !== undefined
    ? !['0', 'false', 'no', 'off'].includes(String(envHeadless).toLowerCase())
    : browserRaw.headless !== false;
  const browser = {
    headless: browserHeadless,
    command: process.env.AH_L03_BROWSER_COMMAND || browserRaw.command || process.execPath,
    args: browserRaw.args || [path.join(browserRoot, 'mcp', 'server.mjs')],
    cwd: path.resolve(browserRaw.cwd || browserRoot),
    env: {
      AGENTHUB_BROWSER_HOME: path.join(home, 'browser'),
      AGENTHUB_BROWSER_HEADLESS: browserHeadless ? '1' : '0',
      AGENTHUB_BROWSER_NETWORK_POLICY: browserRaw.networkPolicy || 'local_only',
      AGENTHUB_BROWSER_RESOLVE_GUARD: browserRaw.resolveGuard === false ? '0' : '1',
      AGENTHUB_BROWSER_ALLOW_LOOPBACK: browserRaw.allowLoopback === false ? '0' : '1',
      AGENTHUB_BROWSER_LOOPBACK_PORTS: (browserRaw.loopbackPorts || []).join(';'),
      AGENTHUB_BROWSER_ALLOW_PRIVATE_NETWORK: browserRaw.allowPrivateNetwork === true ? '1' : '0',
      AGENTHUB_BROWSER_ALLOWED_HOSTS: (browserRaw.allowedHosts || []).join(';'),
      AGENTHUB_BROWSER_SECONDARY_BOUNDS: browserRaw.secondaryBounds || '',
      AGENTHUB_BROWSER_MAX_TASKS: String(browserRaw.maxTasks || 4),
      AGENTHUB_BROWSER_OP_TIMEOUT_MS: String(browserRaw.opTimeoutMs || 20000),
      AGENTHUB_BROWSER_NAV_TIMEOUT_MS: String(browserRaw.navTimeoutMs || 30000),
      ...(browserRaw.env || {})
    }
  };

  const bridgeRaw = raw.fileBridge || {};
  const bridgeRoot = path.resolve(
    options.bridgeHome ||
    process.env.AH_L03_BRIDGE_HOME ||
    resolveMaybeRelative(base, bridgeRaw.home, path.join(DEFAULT_BUNDLE_ROOT, 'local_bridge'))
  );
  const policyPath = path.resolve(
    process.env.AH_LB_CONFIG ||
    (bridgeRaw.env && bridgeRaw.env.AH_LB_CONFIG) ||
    resolveMaybeRelative(base, bridgeRaw.policy, path.join(bridgeRoot, 'config', 'projects.json'))
  );
  const fileBridge = {
    command: process.env.AH_L03_BRIDGE_COMMAND || bridgeRaw.command || process.execPath,
    args: bridgeRaw.args || [path.join(bridgeRoot, 'src', 'server.mjs'), 'stdio'],
    cwd: path.resolve(bridgeRaw.cwd || bridgeRoot),
    env: {
      AH_LB_CONFIG: policyPath,
      ...(bridgeRaw.env || {})
    },
    policyPath
  };

  const controllerRaw = raw.controller || {};
  const controllerCommand = process.env.AGENTHUB_PYTHON
    || controllerRaw.command
    || DEFAULT_PYTHON;
  const controller = {
    command: controllerCommand,
    args: controllerRaw.args || [path.join(TREE_ROOT, 'personal', 'controller', 'mcp_server.py')],
    cwd: path.resolve(controllerRaw.cwd || TREE_ROOT),
    env: {
      PYTHONUTF8: '1',
      PYTHONPATH: TREE_ROOT,
      AGENTHUB_HOME: TREE_ROOT,
      ...(controllerRaw.env || {})
    }
  };

  const output = {
    maxStringChars: Number(raw.output?.maxStringChars || 320),
    maxArrayItems: Number(raw.output?.maxArrayItems || 40),
    maxDepth: Number(raw.output?.maxDepth || 6),
    maxBytes: Number(raw.output?.maxBytes || 24000),
    rawTtlMinutes: Number(raw.output?.rawTtlMinutes || 180)
  };

  return {
    configPath,
    base,
    home,
    browserHome: browserRoot,
    capabilities,
    browser,
    fileBridge,
    controller,
    output,
    schema: raw.schema || 'ah-l03-tools/1'
  };
}
