// Structured errors. Every public operation returns this shape instead of raw
// Playwright exceptions, so callers (MCP clients, AgentHub Controller) can make
// deterministic decisions.
export class WorkspaceError extends Error {
  constructor(code, message, options = {}) {
    super(message);
    this.name = 'WorkspaceError';
    this.code = code;
    this.retriable = Boolean(options.retriable);
    this.details = options.details || null;
    this.hint = options.hint || null;
  }

  toJSON() {
    return {
      ok: false,
      error: {
        code: this.code,
        message: this.message,
        retriable: this.retriable,
        hint: this.hint,
        details: this.details
      }
    };
  }
}

export const ErrorCode = Object.freeze({
  INVALID_INPUT: 'INVALID_INPUT',
  TASK_EXISTS: 'TASK_EXISTS',
  TASK_NOT_FOUND: 'TASK_NOT_FOUND',
  TASK_LIMIT: 'TASK_LIMIT',
  STOPPED: 'STOPPED',
  PAUSED: 'PAUSED',
  TIMEOUT: 'TIMEOUT',
  NETWORK: 'NETWORK',
  POLICY_BLOCKED: 'POLICY_BLOCKED',
  PATH_NOT_AUTHORIZED: 'PATH_NOT_AUTHORIZED',
  ELEMENT_NOT_FOUND: 'ELEMENT_NOT_FOUND',
  STALE_REF: 'STALE_REF',
  AMBIGUOUS: 'AMBIGUOUS',
  DIALOG_UNHANDLED: 'DIALOG_UNHANDLED',
  BROWSER_LAUNCH: 'BROWSER_LAUNCH',
  BROWSER_CRASH: 'BROWSER_CRASH',
  UNSUPPORTED: 'UNSUPPORTED',
  INTERNAL: 'INTERNAL',
  BROWSER_ERROR: 'BROWSER_ERROR'
});

export function asWorkspaceError(err) {
  if (err instanceof WorkspaceError) return err;
  const message = err && err.message ? err.message : String(err);
  if (/net::ERR|ECONNREFUSED|ECONNRESET|ENOTFOUND|EAI_AGAIN|NS_ERROR|socket hang up/i.test(message)) {
    return new WorkspaceError(ErrorCode.NETWORK, message, { retriable: true });
  }
  if (/interrupted by another navigation|ERR_ABORTED/i.test(message)) {
    return new WorkspaceError(ErrorCode.NETWORK, message, {
      retriable: true,
      hint: '上一次导航尚未完全结束，稍后重试即可'
    });
  }
  if (/Timeout|timeout/i.test(message)) {
    return new WorkspaceError(ErrorCode.TIMEOUT, message, { retriable: true });
  }
  if (/strict mode violation/i.test(message)) {
    return new WorkspaceError(ErrorCode.AMBIGUOUS, message, {
      hint: '多个元素匹配，请改用 ref 或更精确的 selector'
    });
  }
  if (/Target page, context or browser has been closed|Browser has been closed/i.test(message)) {
    return new WorkspaceError(ErrorCode.BROWSER_CRASH, message, { retriable: false });
  }
  if (/Element is not attached|not attached to the DOM/i.test(message)) {
    return new WorkspaceError(ErrorCode.STALE_REF, message, {
      retriable: true,
      hint: '元素已失效，请重新调用 browser_dom 获取新的 ref'
    });
  }
  if (/waiting for locator|No element found|Element not found/i.test(message)) {
    return new WorkspaceError(ErrorCode.ELEMENT_NOT_FOUND, message, { retriable: true });
  }
  return new WorkspaceError(ErrorCode.BROWSER_ERROR || 'BROWSER_ERROR', message, { retriable: false });
}

export function ok(data) {
  return { ok: true, ...data };
}
