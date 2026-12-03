// Capability profiles are deliberately small: the Leader grants one browser
// mode plus optional read-only file access. No new scheduler, no per-call
// permission language.
export const BROWSER_TOOLS = Object.freeze([
  'browser_health', 'browser_open', 'browser_state', 'browser_navigate',
  'browser_dom', 'browser_ax', 'browser_screenshot', 'browser_click',
  'browser_type', 'browser_press', 'browser_scroll', 'browser_wait',
  'browser_tabs', 'browser_download', 'browser_upload', 'browser_pause',
  'browser_resume', 'browser_stop', 'browser_close', 'browser_evidence',
  'browser_display'
]);

export const FILE_TOOLS = Object.freeze([
  'list_projects', 'get_server_info', 'list_directory', 'directory_tree',
  'read_file', 'read_multiple_files', 'search_files', 'search_content',
  'get_file_info', 'get_file_hash', 'index_project', 'list_changes',
  'search_index', 'verify_indexed_file', 'get_audit_summary'
]);

const ALIASES = new Map([
  ['browser', 'browser'],
  ['headed', 'browser'],
  ['interactive', 'browser'],
  ['headless', 'headless'],
  ['browser_headless', 'headless'],
  ['file_read', 'file_read'],
  ['files', 'file_read'],
  ['file', 'file_read']
]);

export class CapabilityError extends Error {
  constructor(message) {
    super(message);
    this.name = 'CapabilityError';
    this.code = 'E_CAPABILITY_CONFIG';
  }
}

export function resolveProfile(requested) {
  const list = Array.isArray(requested) ? requested : [];
  if (list.length === 0) throw new CapabilityError('至少需要一个能力：browser / headless / file_read');

  const normalized = new Set();
  for (const item of list) {
    const key = ALIASES.get(String(item).trim().toLowerCase());
    if (!key) throw new CapabilityError(`未知能力: ${item}`);
    normalized.add(key);
  }

  let browserMode = null;
  if (normalized.has('browser')) browserMode = 'interactive';
  else if (normalized.has('headless')) browserMode = 'headless';

  return {
    browserMode,
    fileRead: normalized.has('file_read'),
    granted: [...normalized],
    // Documented precedence: browser (interactive) wins over headless if both
    // are named, because a superset must not silently lose window control.
    bothBrowserModes: normalized.has('browser') && normalized.has('headless')
  };
}

export function capabilityForTool(name, profile) {
  if (BROWSER_TOOLS.includes(name)) return profile.browserMode ? 'browser' : null;
  if (FILE_TOOLS.includes(name)) return profile.fileRead ? 'file_read' : null;
  return null;
}

export function isGateTool(name) {
  return ['tools_capabilities', 'tools_health', 'tools_fetch_raw'].includes(name);
}

export function visibleBrowserTools(profile, upstreamTools) {
  if (!profile.browserMode) return [];
  return upstreamTools
    .filter((tool) => BROWSER_TOOLS.includes(tool.name))
    .filter((tool) => profile.browserMode !== 'headless' || tool.name !== 'browser_display')
    .map((tool) => ({
      ...tool,
      description: `[${profile.browserMode}] ${tool.description || ''}`.trim()
    }));
}

export function visibleFileTools(profile, upstreamTools) {
  if (!profile.fileRead) return [];
  return upstreamTools
    .filter((tool) => FILE_TOOLS.includes(tool.name))
    .map((tool) => ({ ...tool, description: `[file_read] ${tool.description || ''}`.trim() }));
}
