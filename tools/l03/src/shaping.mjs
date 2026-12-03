// Compact-by-default output shaping. The full upstream payload is always
// written to the local raw store first; the Leader can request it explicitly
// with tools_fetch_raw, so normal turns never pay for large DOM/file payloads.
import fs from 'node:fs';
import path from 'node:path';

function cutString(value, maxStringChars) {
  if (value.length <= maxStringChars) return { value, truncated: false };
  return {
    value: `${value.slice(0, maxStringChars)}…[truncated ${value.length - maxStringChars} chars]`,
    truncated: true
  };
}

export function shapeValue(input, options, state, depth = 0) {
  const { maxStringChars, maxArrayItems, maxDepth } = options;
  if (input === null || typeof input !== 'object') {
    if (typeof input === 'string') {
      const cut = cutString(input, maxStringChars);
      if (cut.truncated) state.truncated = true;
      return cut.value;
    }
    return input;
  }
  if (depth >= maxDepth) {
    state.truncated = true;
    return '[depth limit]';
  }
  if (Array.isArray(input)) {
    const limit = Math.min(input.length, maxArrayItems);
    const out = [];
    for (let i = 0; i < limit; i += 1) out.push(shapeValue(input[i], options, state, depth + 1));
    if (input.length > limit) {
      state.truncated = true;
      out.__truncated = true;
      out.__total = input.length;
    }
    return out;
  }
  const out = {};
  for (const [key, value] of Object.entries(input)) {
    if (value === undefined) continue;
    if (typeof value === 'function') continue;
    out[key] = shapeValue(value, options, state, depth + 1);
  }
  return out;
}

export function shapeBudget(value, maxBytes) {
  const serialized = JSON.stringify(value);
  if (Buffer.byteLength(serialized, 'utf8') <= maxBytes) {
    return { value, truncated: false, bytes: Buffer.byteLength(serialized, 'utf8') };
  }
  return {
    value: {
      _truncated: true,
      _bytes: Buffer.byteLength(serialized, 'utf8'),
      preview: serialized.slice(0, Math.max(0, maxBytes - 240)),
      note: 'full payload is in the raw store; call tools_fetch_raw'
    },
    truncated: true,
    bytes: Buffer.byteLength(serialized, 'utf8')
  };
}

function upstreamPayload(result) {
  if (result && result.structuredContent && typeof result.structuredContent === 'object') {
    return { value: result.structuredContent, source: 'structuredContent' };
  }
  const textPart = (result?.content || []).find((part) => part && part.type === 'text');
  if (textPart && typeof textPart.text === 'string') {
    try {
      return { value: JSON.parse(textPart.text), source: 'text-json' };
    } catch {
      return { value: { text: textPart.text }, source: 'text' };
    }
  }
  return { value: null, source: 'empty' };
}

export function shapeToolResult(result, options, meta = {}) {
  const { value, source } = upstreamPayload(result);
  const state = { truncated: false };
  const shaped = shapeValue(value, options, state);
  const budget = shapeBudget(shaped, options.maxBytes);
  const images = (result?.content || []).filter((part) => part && part.type === 'image');
  return {
    payload: budget.value,
    truncated: state.truncated || budget.truncated,
    bytes: budget.bytes,
    source,
    imageCount: images.length
  };
}

export function parseUpstreamError(result) {
  const textPart = (result?.content || []).find((part) => part && part.type === 'text');
  const text = textPart?.text || 'Upstream request failed.';
  let parsed = null;
  try { parsed = JSON.parse(text); } catch { /* plain text */ }
  if (parsed && parsed.error) {
    return {
      code: parsed.error.code || 'E_UPSTREAM_TOOL',
      message: parsed.error.message || text,
      details: parsed.error.details || null,
      hint: parsed.error.hint || null,
      retriable: parsed.error.retriable === true
    };
  }
  const match = /^([A-Z][A-Z0-9_]{2,}):\s*(.*)$/.exec(text);
  if (match) return { code: match[1], message: match[2] || text, details: null, hint: null, retriable: false };
  return { code: 'E_UPSTREAM_TOOL', message: text.slice(0, 500), details: null, hint: null, retriable: false };
}

export class RawStore {
  constructor(dir, ttlMinutes = 180) {
    this.dir = dir;
    this.ttlMs = ttlMinutes * 60 * 1000;
    this.counter = 0;
    fs.mkdirSync(dir, { recursive: true });
    this._prune();
  }

  _prune() {
    const now = Date.now();
    for (const entry of fs.readdirSync(this.dir, { withFileTypes: true })) {
      if (!entry.isFile() || !entry.name.endsWith('.json')) continue;
      const file = path.join(this.dir, entry.name);
      try {
        if (now - fs.statSync(file).mtimeMs > this.ttlMs) fs.rmSync(file, { force: true });
      } catch { /* best effort */ }
    }
  }

  save(payload) {
    this.counter += 1;
    const stamp = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 17);
    const id = `r-${stamp}-${String(this.counter).padStart(4, '0')}`;
    const file = path.join(this.dir, `${id}.json`);
    fs.writeFileSync(file, JSON.stringify({
      rawId: id,
      savedAt: new Date().toISOString(),
      ...payload
    }), 'utf8');
    return id;
  }

  read(rawId, offset = 0, limit = 4000) {
    if (!/^r-[A-Za-z0-9-]{6,80}$/.test(String(rawId || ''))) {
      return { ok: false, code: 'E_RAW_NOT_FOUND', message: 'invalid rawId' };
    }
    const file = path.join(this.dir, `${rawId}.json`);
    if (!fs.existsSync(file)) return { ok: false, code: 'E_RAW_NOT_FOUND', message: 'raw payload expired or missing' };
    const doc = JSON.parse(fs.readFileSync(file, 'utf8'));
    let text;
    if (doc.result && typeof doc.result === 'object') {
      text = JSON.stringify(doc.result);
    } else {
      text = JSON.stringify(doc);
    }
    const start = Math.max(0, Number(offset) || 0);
    const take = Math.min(12000, Math.max(1, Number(limit) || 4000));
    return {
      ok: true,
      rawId,
      tool: doc.tool || null,
      upstream: doc.upstream || null,
      savedAt: doc.savedAt || null,
      totalChars: text.length,
      offset: start,
      limit: take,
      text: text.slice(start, start + take),
      truncated: start + take < text.length
    };
  }
}
