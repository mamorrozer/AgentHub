// Structured DOM access. We assign our own data-ah-ref attributes so the model
// never has to guess brittle CSS chains, and keep a Playwright locator fallback.
import { WorkspaceError, ErrorCode } from './errors.mjs';

const INTERACTIVE_SELECTOR = [
  'a[href]', 'button', 'input', 'select', 'textarea',
  '[role="button"]', '[role="link"]', '[role="checkbox"]', '[role="radio"]',
  '[role="tab"]', '[role="switch"]', '[role="menuitem"]', '[contenteditable="true"]'
].join(',');

export async function scanElements(page, { maxNodes = 300 } = {}) {
  return page.evaluate(({ selector, limit }) => {
    const round = (n) => Math.round(n * 100) / 100;
    const elements = Array.from(document.querySelectorAll(selector)).slice(0, limit);
    const items = elements.map((el, index) => {
      const ref = `e${index + 1}`;
      el.setAttribute('data-ah-ref', ref);
      const rect = el.getBoundingClientRect();
      const style = window.getComputedStyle(el);
      const visible = rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
      const labelText = el.labels && el.labels.length ? el.labels[0].innerText : '';
      const text = (el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 80);
      const item = {
        ref,
        tag: el.tagName.toLowerCase(),
        type: el.getAttribute('type') || null,
        role: el.getAttribute('role') || null,
        name: (el.getAttribute('aria-label') || labelText || text || el.getAttribute('placeholder') || '').replace(/\s+/g, ' ').trim().slice(0, 80),
        placeholder: el.getAttribute('placeholder') || null,
        text: text || null,
        disabled: Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true',
        checked: typeof el.checked === 'boolean' ? el.checked : null,
        visible,
        bbox: { x: round(rect.x), y: round(rect.y), width: round(rect.width), height: round(rect.height) }
      };
      if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') {
        item.value = el.value;
      }
      if (el.tagName === 'SELECT') {
        item.options = Array.from(el.options).slice(0, 20).map((o) => ({ value: o.value, label: o.text, selected: o.selected }));
      }
      if (el.tagName === 'A') item.href = el.getAttribute('href');
      return item;
    });
    return {
      url: location.href,
      title: document.title,
      count: items.length,
      truncated: document.querySelectorAll(selector).length > limit,
      elements: items
    };
  }, { selector: INTERACTIVE_SELECTOR, limit: maxNodes });
}

export async function buildOutline(page, { maxLines = 400 } = {}) {
  return page.evaluate((limit) => {
    const lines = [];
    const skip = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'PATH', 'META', 'LINK']);
    const walk = (el, depth, pathParts) => {
      if (lines.length >= limit || !el || el.nodeType !== 1) return;
      if (skip.has(el.tagName)) return;
      if (depth > 24) return;
      const tag = el.tagName.toLowerCase();
      const id = el.id ? `#${el.id}` : '';
      const cls = el.classList && el.classList.length ? `.${Array.from(el.classList).slice(0, 2).join('.')}` : '';
      const ref = el.getAttribute('data-ah-ref');
      const label = ref ? ` [ref=${ref}]` : '';
      const ownText = Array.from(el.childNodes)
        .filter((n) => n.nodeType === 3)
        .map((n) => n.textContent.replace(/\s+/g, ' ').trim())
        .filter(Boolean)
        .join(' ')
        .slice(0, 60);
      const prefix = '  '.repeat(Math.min(depth, 12));
      lines.push(`${prefix}<${tag}${id}${cls}${label}>${ownText ? ' ' + ownText : ''}`);
      for (const child of Array.from(el.children)) walk(child, depth + 1, pathParts);
    };
    walk(document.body, 0, []);
    return {
      url: location.href,
      title: document.title,
      lines,
      truncated: lines.length >= limit
    };
  }, maxLines);
}

export async function getAccessibilityTree(page, { maxNodes = 400 } = {}) {
  let cdp = null;
  try {
    cdp = await page.context().newCDPSession(page);
    await cdp.send('Accessibility.enable');
    const { nodes } = await cdp.send('Accessibility.getFullAXTree');
    const byId = new Map(nodes.map((n) => [n.nodeId, n]));
    const depthOf = (node) => {
      let depth = 0;
      let cur = node;
      while (cur && cur.parentId && byId.has(cur.parentId) && depth < 30) {
        cur = byId.get(cur.parentId);
        depth += 1;
      }
      return depth;
    };
    const mapped = [];
    for (const node of nodes) {
      if (node.ignored) continue;
      const role = node.role && node.role.value;
      const name = node.name && node.name.value;
      if (!role && !name) continue;
      if (['generic', 'none', 'InlineTextBox'].includes(role) && !name) continue;
      mapped.push({
        role: role || '',
        name: String(name || '').slice(0, 120),
        value: node.value && node.value.value !== undefined ? String(node.value.value).slice(0, 80) : undefined,
        depth: depthOf(node)
      });
      if (mapped.length >= maxNodes) break;
    }
    return { ok: true, source: 'cdp-accessibility', nodes: mapped, truncated: mapped.length >= maxNodes };
  } catch (err) {
    return { ok: false, source: 'unavailable', error: err.message, nodes: [] };
  } finally {
    if (cdp) {
      try { await cdp.detach(); } catch { /* page may be closed */ }
    }
  }
}

export function targetDescription(target) {
  if (target.ref) return `ref=${target.ref}`;
  if (target.selector) return `selector=${target.selector}`;
  if (target.text) return `text=${target.text}`;
  return 'unknown';
}

export function validateTarget(target) {
  const provided = ['ref', 'selector', 'text'].filter((k) => target && typeof target[k] === 'string' && target[k].trim());
  if (provided.length === 0) {
    throw new WorkspaceError(ErrorCode.INVALID_INPUT, '必须提供 ref、selector 或 text 之一');
  }
  if (provided.length > 1) {
    throw new WorkspaceError(ErrorCode.INVALID_INPUT, 'ref、selector、text 只能提供一个');
  }
  return provided[0];
}

async function refLocator(page, ref) {
  return page.locator(`[data-ah-ref="${ref}"]`);
}

export async function resolveTarget(page, target, { rescan = true } = {}) {
  validateTarget(target);
  if (target.ref) {
    if (!/^e\d{1,5}$/.test(target.ref)) {
      throw new WorkspaceError(ErrorCode.INVALID_INPUT, `ref 格式无效: ${target.ref}`);
    }
    let locator = await refLocator(page, target.ref);
    let count = await locator.count();
    if (count === 0 && rescan) {
      await scanElements(page, { maxNodes: 500 });
      locator = await refLocator(page, target.ref);
      count = await locator.count();
    }
    if (count === 0) {
      throw new WorkspaceError(ErrorCode.STALE_REF, `ref ${target.ref} 不存在或已失效`, {
        retriable: true,
        hint: '调用 browser_dom 重新获取 ref'
      });
    }
    return { locator: locator.first(), description: `ref=${target.ref}`, resolvedBy: 'ref' };
  }
  if (target.selector) {
    const locator = page.locator(target.selector);
    const count = await locator.count();
    if (count === 0) {
      throw new WorkspaceError(ErrorCode.ELEMENT_NOT_FOUND, `selector 未匹配到元素: ${target.selector}`, {
        retriable: true
      });
    }
    return { locator: locator.first(), description: `selector=${target.selector}`, resolvedBy: 'selector' };
  }
  const locator = page.getByText(target.text, { exact: false });
  const count = await locator.count();
  if (count === 0) {
    throw new WorkspaceError(ErrorCode.ELEMENT_NOT_FOUND, `text 未匹配到元素: ${target.text}`, {
      retriable: true
    });
  }
  return { locator: locator.first(), description: `text=${target.text}`, resolvedBy: 'text' };
}

export function describePage(page) {
  return {
    id: page.__ahPageId || null,
    url: page.url(),
    title: null // filled asynchronously by caller when needed
  };
}
