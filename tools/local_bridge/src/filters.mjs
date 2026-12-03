import { err } from './util.mjs';

const SEGMENT_RULES = [
  { id: 'dotenv', re: /^\.env(?:\.[a-z0-9_-]+)?$/i },
  { id: 'secret-dir', re: /^(?:\.ssh|\.aws|\.azure|\.gnupg|\.kube|\.docker|\.git)$/i },
  { id: 'agent-state', re: /^(?:\.codex|\.claude|\.openai|\.anthropic|\.gemini|\.cursor|\.continue)$/i },
  { id: 'secret-file', re: /^(?:\.npmrc|\.pypirc|\.netrc|_netrc|\.git-credentials|\.gitconfig|\.htpasswd|\.pgpass|\.my\.cnf)$/i },
  { id: 'private-key', re: /^(?:id_rsa|id_dsa|id_ecdsa|id_ed25519|identity|known_hosts|authorized_keys)(?:\.|$)/i },
  { id: 'key-extension', re: /\.(?:pem|p12|pfx|key|keystore|jks|kdbx|ppk|ovpn|gpg)$/i },
  { id: 'browser-secret', re: /^(?:login data|local state|web data|cookies(?:-journal)?|history|places\.sqlite|key4\.db|logins\.json|cert9\.db)$/i },
  { id: 'windows-hive', re: /^(?:sam|system|security|ntuser\.dat|webcachev\d+\.dat)$/i },
  { id: 'wallet', re: /^(?:wallet\.dat|keystore)$/i },
  { id: 'credential-name', re: /(?:^|[._-])(?:credentials?|secrets?|tokens?|cookies?|sessions?|private[_-]?keys?|api[_-]?keys?|passwords?|passwd)(?:[._-]|$)/i },
  { id: 'auth-json', re: /^(?:auth|authentication|credentials?|secrets?|tokens?|cookies?)(?:\.json)?$/i }
];

const REL_RULES = [
  { id: 'gcloud-config', re: /(?:^|\\)\.config\\(?:gcloud|gh|hub|1password|op|doppler|rclone)(?:\\|$)/i },
  { id: 'browser-profile', re: /(?:^|\\)appdata\\(?:roaming|local)\\(?:google\\chrome|microsoft\\edge|mozilla\\firefox|bravesoftware|chromium)(?:\\|$)/i },
  { id: 'docker-config', re: /(?:^|\\)\.docker\\config\.json$/i },
  { id: 'kube-config', re: /(?:^|\\)\.kube\\config$/i },
  { id: 'aws-credentials', re: /(?:^|\\)\.aws\\credentials$/i },
  { id: 'ssh-material', re: /(?:^|\\)\.ssh\\(?:id_|identity|known_hosts|authorized_keys|config)/i },
  { id: 'agenthub-authority', re: /(?:^|\\)\.agenthub[^\\]*\\(?:authority|reviewer)[^\\]*(?:key|db|sqlite|secret|credential)/i }
];

const DEFAULT_CONTENT_PATTERNS = [
  { id: 'private-key-block', re: /-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----/ },
  { id: 'aws-access-key', re: /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/ },
  { id: 'github-token', re: /\bgh[pousr]_[A-Za-z0-9]{36,}\b/ },
  { id: 'github-pat', re: /\bgithub_pat_[A-Za-z0-9_]{20,}\b/ },
  { id: 'slack-token', re: /\bxox[baprs]-[A-Za-z0-9-]{10,}\b/ },
  { id: 'provider-api-key', re: /\b(?:sk-(?:proj-|ant-)?|AIza)[A-Za-z0-9_-]{20,}\b/ },
  { id: 'slack-webhook', re: /https:\/\/hooks\.slack\.com\/services\/T[A-Z0-9]+\/B[A-Z0-9]+\/[A-Za-z0-9]+/ },
  { id: 'jwt', re: /\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/ },
  { id: 'azure-account-key', re: /AccountKey=[A-Za-z0-9+/=]{40,}/ }
];

function compileList(items, label) {
  if (items === undefined) return [];
  if (!Array.isArray(items) || items.length > 100) throw err('E_POLICY', `${label} must be an array of at most 100 patterns.`);
  return items.map((item, index) => {
    if (typeof item !== 'string' || item.length < 2 || item.length > 200) throw err('E_POLICY', `${label}[${index}] must be a string of 2-200 characters.`);
    try { return { id: `${label}-${index}`, re: new RegExp(item, 'i') }; }
    catch { throw err('E_POLICY', `${label}[${index}] is not a valid regular expression.`); }
  });
}

export function compileFilters(raw = {}, base = {}) {
  const source = raw && typeof raw === 'object' && !Array.isArray(raw) ? raw : {};
  const contentGuard = source.contentGuard ?? base.contentGuard ?? 'deny';
  if (!['deny', 'warn', 'off'].includes(contentGuard)) throw err('E_POLICY', 'filters.contentGuard must be deny, warn, or off.');
  const custom = compileList(source.denyNames, 'denyNames');
  const customExt = source.denyExtensions;
  let extraExtensions = [];
  if (customExt !== undefined) {
    if (!Array.isArray(customExt) || customExt.length > 50) throw err('E_POLICY', 'denyExtensions must be an array of at most 50 extensions.');
    extraExtensions = customExt.map((item, index) => {
      if (typeof item !== 'string' || !/^\.[a-z0-9._-]{1,32}$/i.test(item)) throw err('E_POLICY', `denyExtensions[${index}] must look like ".ext".`);
      return item.toLowerCase();
    });
  }
  const customContent = compileList(source.denyContentPatterns, 'denyContentPatterns');
  return {
    contentGuard,
    segmentRules: SEGMENT_RULES,
    relRules: REL_RULES,
    extraNameRules: custom,
    extraExtensions,
    contentPatterns: [...DEFAULT_CONTENT_PATTERNS, ...customContent],
    contentScanMaxBytes: 8 * 1024 * 1024
  };
}

export function isSensitiveSegment(name, filters) {
  if (!name) return false;
  for (const rule of filters.segmentRules) if (rule.re.test(name)) return true;
  for (const rule of filters.extraNameRules) if (rule.re.test(name)) return true;
  if (filters.extraExtensions.length) {
    const lower = name.toLowerCase();
    for (const ext of filters.extraExtensions) if (lower.endsWith(ext)) return true;
  }
  return false;
}

export function isSensitiveRel(rel, filters) {
  if (!rel) return false;
  const normalized = rel.replace(/\//g, '\\');
  for (const rule of filters.relRules) if (rule.re.test(normalized)) return true;
  for (const part of normalized.split('\\').filter(Boolean)) if (isSensitiveSegment(part, filters)) return true;
  return false;
}

export function scanContent(text, filters) {
  if (filters.contentGuard === 'off') return null;
  for (const rule of filters.contentPatterns) {
    rule.re.lastIndex = 0;
    if (rule.re.test(text)) return rule.id;
  }
  return null;
}
