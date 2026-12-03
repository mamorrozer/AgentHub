// MCP tool definitions (JSON Schema, draft-07 compatible subset).
// Naming is stable so AgentHub Controller / Panel can map them 1:1.

const TARGET = {
  ref: { type: 'string', description: 'browser_dom 返回的元素 ref，例如 e3（推荐）' },
  selector: { type: 'string', description: 'CSS selector（ref 不可用时的补充方式）' },
  text: { type: 'string', description: '可见文本匹配（最后手段）' }
};

const taskId = { type: 'string', description: 'browser_open 返回的 taskId' };

export const TOOL_DEFINITIONS = [
  {
    name: 'browser_health',
    description: '检查浏览器适配器、Chromium 路径、当前任务与网络策略。',
    inputSchema: { type: 'object', properties: {}, additionalProperties: false }
  },
  {
    name: 'browser_open',
    description: '创建独立浏览器上下文（或独立 profile）并打开页面。默认 headless，默认不读取用户日常浏览器数据。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId: { type: 'string', description: '可选，自定义任务 ID；省略则自动生成' },
        url: { type: 'string', description: '初始 URL（可选）' },
        headless: { type: 'boolean', description: '是否无头模式，默认 true' },
        profile: { type: 'string', description: '可选，启用独立持久化 profile（仅工作区目录，不是用户日常 profile）' },
        dialogPolicy: { type: 'string', enum: ['accept', 'dismiss'], description: '原生弹窗默认处理策略，默认 accept' },
        viewport: {
          type: 'object',
          properties: { width: { type: 'number' }, height: { type: 'number' } },
          additionalProperties: false
        },
        timeoutMs: { type: 'number', description: '初始导航超时' }
      },
      additionalProperties: false
    }
  },
  {
    name: 'browser_state',
    description: '读取任务状态、标签页、当前 URL、对话框与证据目录。',
    inputSchema: { type: 'object', properties: { taskId }, required: ['taskId'], additionalProperties: false }
  },
  {
    name: 'browser_navigate',
    description: '在当前任务中导航到 URL（经过网络策略校验，网络错误自动重试一次）。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        url: { type: 'string' },
        waitUntil: { type: 'string', enum: ['domcontentloaded', 'load', 'networkidle', 'commit'] },
        timeoutMs: { type: 'number' }
      },
      required: ['taskId', 'url'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_dom',
    description: '结构化扫描页面：返回可交互元素（含 ref、角色、名称、值、可见性、坐标），可选附带 DOM 大纲。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        maxNodes: { type: 'number', description: '最多元素数，默认 300' },
        includeOutline: { type: 'boolean', description: '是否附带缩进 DOM 大纲' }
      },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_ax',
    description: '通过 CDP 获取可访问性树（role/name/value/depth），用于结构化理解页面。',
    inputSchema: {
      type: 'object',
      properties: { taskId, maxNodes: { type: 'number' } },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_screenshot',
    description: '截图并保存到任务证据目录，返回绝对路径；inline=true 时同时返回图像内容。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        fullPage: { type: 'boolean' },
        label: { type: 'string', description: '截图标签，用于文件名' },
        inline: { type: 'boolean', description: '是否在 MCP 结果中内联 base64 PNG，默认 false' }
      },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_click',
    description: '点击元素（优先 ref）。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        ...TARGET,
        button: { type: 'string', enum: ['left', 'right', 'middle'] },
        clickCount: { type: 'number' },
        timeoutMs: { type: 'number' },
        waitAfterMs: { type: 'number', description: '点击后等待毫秒（仅用于动画/异步 UI）' }
      },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_type',
    description: '向输入框输入文本；select 元素自动按 label 选择。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        ref: TARGET.ref,
        selector: TARGET.selector,
        text: { type: 'string', description: '要输入的文本（不是元素匹配文本）' },
        clear: { type: 'boolean', description: '默认 true（先清空）；false 则追加输入' },
        pressEnter: { type: 'boolean' },
        delay: { type: 'number', description: '逐字输入间隔毫秒' },
        timeoutMs: { type: 'number' }
      },
      required: ['taskId', 'text'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_press',
    description: '按键，例如 Enter、Tab、Escape、Control+A。',
    inputSchema: {
      type: 'object',
      properties: { taskId, key: { type: 'string' }, timeoutMs: { type: 'number' } },
      required: ['taskId', 'key'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_scroll',
    description: '滚动页面，或将目标元素滚动到可视区域。',
    inputSchema: {
      type: 'object',
      properties: { taskId, deltaY: { type: 'number' }, ...TARGET },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_wait',
    description: '等待元素/文本/URL/网络空闲/加载/固定时长。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        kind: { type: 'string', enum: ['element', 'hidden', 'attached', 'text', 'url', 'network_idle', 'load', 'sleep'] },
        ...TARGET,
        urlContains: { type: 'string' },
        state: { type: 'string', enum: ['visible', 'attached', 'hidden', 'detached'] },
        timeoutMs: { type: 'number' },
        quietMs: { type: 'number' },
        ms: { type: 'number' }
      },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_tabs',
    description: '标签页管理：list / new / switch / close。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        action: { type: 'string', enum: ['list', 'new', 'switch', 'close'] },
        index: { type: 'number' },
        url: { type: 'string', description: 'new 时可选的初始 URL' }
      },
      required: ['taskId', 'action'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_download',
    description: '点击触发下载并保存到授权下载目录（拒绝目录外路径），返回大小与 SHA-256。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        ...TARGET,
        saveAs: { type: 'string', description: '相对下载目录的文件名，或下载目录内的绝对路径' },
        timeoutMs: { type: 'number' }
      },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_upload',
    description: '向 file input 设置文件；文件必须位于授权上传目录内。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        ...TARGET,
        paths: { type: 'array', items: { type: 'string' }, description: '授权上传目录内的绝对路径列表' }
      },
      required: ['taskId', 'paths'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_pause',
    description: '暂停任务：后续操作立即返回 PAUSED，不阻塞进程；用 browser_resume 恢复。',
    inputSchema: { type: 'object', properties: { taskId }, required: ['taskId'], additionalProperties: false }
  },
  {
    name: 'browser_resume',
    description: '恢复暂停的任务。',
    inputSchema: { type: 'object', properties: { taskId }, required: ['taskId'], additionalProperties: false }
  },
  {
    name: 'browser_stop',
    description: '停止任务（保留证据与摘要，任务仍在注册表中可查询证据）。',
    inputSchema: {
      type: 'object',
      properties: { taskId, reason: { type: 'string' } },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_close',
    description: '停止并释放任务。证据保留在磁盘。',
    inputSchema: { type: 'object', properties: { taskId }, required: ['taskId'], additionalProperties: false }
  },
  {
    name: 'browser_evidence',
    description: '列出任务证据文件（events.jsonl、截图、下载、summary.json），可选返回事件尾部。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        includeEvents: { type: 'boolean' },
        limit: { type: 'number' }
      },
      required: ['taskId'],
      additionalProperties: false
    }
  },
  {
    name: 'browser_display',
    description: '预留 AgentHub Desktop 副屏显示能力：查询窗口边界，或将可见浏览器窗口移动到指定/副屏坐标。',
    inputSchema: {
      type: 'object',
      properties: {
        taskId,
        action: { type: 'string', enum: ['info', 'move'] },
        x: { type: 'number' },
        y: { type: 'number' },
        width: { type: 'number' },
        height: { type: 'number' }
      },
      required: ['taskId'],
      additionalProperties: false
    }
  }
];

export const TOOL_NAMES = new Set(TOOL_DEFINITIONS.map((t) => t.name));

export function validateArgs(tool, args) {
  if (args === undefined || args === null) args = {};
  if (typeof args !== 'object' || Array.isArray(args)) {
    return { ok: false, message: 'arguments 必须是对象' };
  }
  const schema = tool.inputSchema;
  for (const required of schema.required || []) {
    if (args[required] === undefined) return { ok: false, message: `缺少必填参数: ${required}` };
  }
  const props = schema.properties || {};
  for (const [key, value] of Object.entries(args)) {
    if (!(key in props)) return { ok: false, message: `未知参数: ${key}` };
    if (value === undefined || value === null) continue;
    const prop = props[key];
    if (prop.type === 'string' && typeof value !== 'string') return { ok: false, message: `${key} 必须是字符串` };
    if (prop.type === 'number' && typeof value !== 'number') return { ok: false, message: `${key} 必须是数字` };
    if (prop.type === 'boolean' && typeof value !== 'boolean') return { ok: false, message: `${key} 必须是布尔值` };
    if (prop.type === 'array' && !Array.isArray(value)) return { ok: false, message: `${key} 必须是数组` };
    if (prop.type === 'object' && (typeof value !== 'object' || Array.isArray(value))) return { ok: false, message: `${key} 必须是对象` };
    if (prop.enum && !prop.enum.includes(value)) return { ok: false, message: `${key} 必须是 ${prop.enum.join('/')} 之一` };
  }
  return { ok: true };
}
