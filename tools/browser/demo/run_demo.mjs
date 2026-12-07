// Offline end-to-end demo over the real MCP stdio interface.
// Usage: node demo/run_demo.mjs [--headed]
import fs from 'node:fs';
import path from 'node:path';
import { PROJECT_ROOT } from '../src/config.mjs';
import { McpClient, parseToolResult } from '../src/mcp-client.mjs';
import { createSiteServer } from '../fixtures/site/server.mjs';

const headed = process.argv.includes('--headed');
const stamp = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 14);
const home = path.join(PROJECT_ROOT, 'var', 'demo', `run-${stamp}`);
const uploadsDir = path.join(home, 'uploads');
fs.mkdirSync(uploadsDir, { recursive: true });
const uploadFile = path.join(uploadsDir, 'demo-upload.txt');
fs.writeFileSync(uploadFile, 'K06 offline demo upload\n', 'utf8');

const steps = [];
const screenshots = [];

function log(line = '') {
  process.stdout.write(line + '\n');
}

async function main() {
  const site = createSiteServer();
  const base = await site.listen(Number(process.env.AGENTHUB_BROWSER_DEMO_PORT || 8877));
  const client = new McpClient({
    AGENTHUB_BROWSER_HOME: home,
    AGENTHUB_BROWSER_NETWORK_POLICY: 'local_only',
    AGENTHUB_BROWSER_HEADLESS: headed ? '0' : '1'
  });

  const call = async (name, args = {}) => {
    const result = await client.callTool(name, args);
    const parsed = parseToolResult(result);
    if (result.isError || !parsed || parsed.ok === false) {
      throw new Error(`${name} 失败: ${JSON.stringify(parsed && parsed.error ? parsed.error : parsed)}`);
    }
    return parsed;
  };

  const expectError = async (name, args, code) => {
    const result = await client.callTool(name, args);
    const parsed = parseToolResult(result);
    if (!result.isError || !parsed || !parsed.error || parsed.error.code !== code) {
      throw new Error(`${name} 期望错误 ${code}，实际: ${JSON.stringify(parsed)}`);
    }
    return parsed.error;
  };

  const step = async (name, fn) => {
    const started = Date.now();
    try {
      const detail = await fn();
      steps.push({ name, ok: true, durationMs: Date.now() - started, detail });
      log(`  ok  ${name} — ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`);
    } catch (err) {
      steps.push({ name, ok: false, durationMs: Date.now() - started, detail: err.message });
      log(`  FAIL ${name} — ${err.message}`);
      throw err;
    }
  };

  const shot = async (taskId, label) => {
    const s = await call('browser_screenshot', { taskId, label });
    screenshots.push({ label, path: s.path, bytes: s.bytes });
    return s.path;
  };

  try {
    log(`K06 offline demo  (home=${home}, headless=${!headed})`);
    await client.initialize();

    await step('握手与健康检查', async () => {
      const h = await call('browser_health');
      return { playwrightCore: h.playwrightCore, policy: h.config.networkPolicy, executable: h.executablePath };
    });

    await step('打开独立任务（普通 context）', async () => {
      const opened = await call('browser_open', { taskId: 'demo-main', url: base + '/index.html' });
      return { state: opened.state, tabs: opened.tabs, url: opened.url };
    });

    await step('结构化 DOM + 可访问性树 + 首页截图', async () => {
      const dom = await call('browser_dom', { taskId: 'demo-main', includeOutline: true, maxNodes: 200 });
      const ax = await call('browser_ax', { taskId: 'demo-main', maxNodes: 120 });
      await shot('demo-main', 'home');
      return { elements: dom.count, outlineLines: dom.outline.length, axNodes: ax.nodes.length };
    });

    await step('表单：填写、选择、勾选、提交', async () => {
      await call('browser_navigate', { taskId: 'demo-main', url: base + '/form.html' });
      const dom = await call('browser_dom', { taskId: 'demo-main', maxNodes: 100 });
      const byName = (n) => dom.elements.find((e) => e.name === n).ref;
      await call('browser_type', { taskId: 'demo-main', ref: byName('姓名'), text: '张三' });
      await call('browser_type', { taskId: 'demo-main', ref: byName('邮箱'), text: 'zhangsan@example.com' });
      await call('browser_type', { taskId: 'demo-main', ref: byName('套餐'), text: '专业版' });
      await call('browser_click', { taskId: 'demo-main', ref: byName('同意条款') });
      await shot('demo-main', 'form-filled');
      await call('browser_click', { taskId: 'demo-main', ref: byName('提交') });
      const waited = await call('browser_wait', { taskId: 'demo-main', kind: 'text', text: '提交成功', timeoutMs: 10000 });
      await shot('demo-main', 'form-success');
      return { result: '提交成功', wait: waited.condition };
    });

    await step('动态页面：异步元素与文本', async () => {
      await call('browser_navigate', { taskId: 'demo-main', url: base + '/dynamic.html' });
      await call('browser_click', { taskId: 'demo-main', selector: '#load' });
      await call('browser_wait', { taskId: 'demo-main', kind: 'text', text: '加载完成', timeoutMs: 10000 });
      await call('browser_wait', { taskId: 'demo-main', kind: 'element', selector: '#async-panel', timeoutMs: 10000 });
      await shot('demo-main', 'dynamic-ready');
      return { status: '加载完成', asyncPanel: '可见' };
    });

    await step('原生弹窗（confirm 自动接受 + 证据记录）', async () => {
      await call('browser_navigate', { taskId: 'demo-main', url: base + '/dialog.html' });
      await call('browser_click', { taskId: 'demo-main', selector: '#confirm-btn' });
      await call('browser_wait', { taskId: 'demo-main', kind: 'text', text: 'confirm:true', timeoutMs: 8000 });
      await shot('demo-main', 'dialog');
      const state = await call('browser_state', { taskId: 'demo-main' });
      return { lastDialog: state.lastDialog.type, accepted: true };
    });

    await step('下载到授权目录（含 SHA-256 校验）', async () => {
      await call('browser_navigate', { taskId: 'demo-main', url: base + '/download.html' });
      const dl = await call('browser_download', { taskId: 'demo-main', selector: '#dl', saveAs: 'demo/invoice.txt' });
      const outside = await expectError('browser_download', { taskId: 'demo-main', selector: '#dl', saveAs: '../../escape.txt' }, 'PATH_NOT_AUTHORIZED');
      return { path: dl.path, bytes: dl.bytes, sha256: dl.sha256, blockedTraversal: outside.code };
    });

    await step('上传授权文件（目录白名单）', async () => {
      await call('browser_navigate', { taskId: 'demo-main', url: base + '/upload.html' });
      await call('browser_upload', { taskId: 'demo-main', selector: '#file', paths: [uploadFile] });
      await call('browser_click', { taskId: 'demo-main', selector: '#upload' });
      await call('browser_wait', { taskId: 'demo-main', kind: 'text', text: '上传成功：demo-upload.txt', timeoutMs: 8000 });
      await shot('demo-main', 'upload');
      return { uploaded: 'demo-upload.txt' };
    });

    await step('标签页：新建、列出、切换、关闭', async () => {
      await call('browser_navigate', { taskId: 'demo-main', url: base + '/tabs.html' });
      await call('browser_click', { taskId: 'demo-main', selector: '#open-tab' });
      await call('browser_wait', { taskId: 'demo-main', kind: 'sleep', ms: 400 });
      const listed = await call('browser_tabs', { taskId: 'demo-main', action: 'list' });
      const target = listed.tabs.find((t) => t.url.includes('/form.html'));
      await call('browser_tabs', { taskId: 'demo-main', action: 'switch', index: target.index });
      await shot('demo-main', 'tab-switched');
      const closed = await call('browser_tabs', { taskId: 'demo-main', action: 'close' });
      return { tabsBefore: listed.tabs.length, remaining: closed.remaining };
    });

    await step('异常恢复：500 页面点击重试后成功', async () => {
      await fetch(base + '/api/reset');
      await call('browser_navigate', { taskId: 'demo-main', url: base + '/flaky.html' });
      await call('browser_wait', { taskId: 'demo-main', kind: 'text', text: '加载失败 (500)', timeoutMs: 8000 });
      await shot('demo-main', 'recovery-before');
      await call('browser_click', { taskId: 'demo-main', selector: '#retry' });
      await call('browser_wait', { taskId: 'demo-main', kind: 'text', text: '加载成功', timeoutMs: 8000 });
      await shot('demo-main', 'recovery-after');
      return { first: '500', retry: 'ok' };
    });

    await step('超时与网络错误结构化返回（任务仍可用）', async () => {
      const timeoutErr = await expectError('browser_navigate', { taskId: 'demo-main', url: base + '/api/slow?ms=4000', timeoutMs: 1000 }, 'TIMEOUT');
      await call('browser_navigate', { taskId: 'demo-main', url: base + '/index.html' });
      const state = await call('browser_state', { taskId: 'demo-main' });
      return { timeoutCode: timeoutErr.code, recoveredUrl: state.url, retriable: timeoutErr.retriable };
    });

    await step('暂停/恢复门控', async () => {
      await call('browser_pause', { taskId: 'demo-main' });
      const pausedError = await expectError('browser_click', { taskId: 'demo-main', selector: 'a' }, 'PAUSED');
      await call('browser_resume', { taskId: 'demo-main' });
      return { pausedCode: pausedError.code, resumed: true };
    });

    await step('任务证据清单', async () => {
      const ev = await call('browser_evidence', { taskId: 'demo-main' });
      return { dir: ev.evidenceDir, files: ev.files.length, counters: ev.counters };
    });

    await step('停止并关闭任务（保留 summary.json）', async () => {
      const closed = await call('browser_close', { taskId: 'demo-main' });
      return { state: closed.state, evidenceDir: closed.evidenceDir };
    });

    await writeReport({ base, home, steps, screenshots, error: null });
    log('');
    log(`演示完成：${steps.filter((s) => s.ok).length}/${steps.length} 步通过`);
    log(`报告: ${path.join(home, 'demo-report.md')}`);
    log(`证据: ${path.join(home, 'evidence', 'demo-main')}`);
  } catch (err) {
    log(`\n演示中断: ${err.message}`);
    await writeReport({ base, home, steps, screenshots, error: err.message });
    process.exitCode = 1;
  } finally {
    await client.close();
    await site.close();
  }
}

async function writeReport({ base, home, steps, screenshots, error }) {
  const evidenceDir = path.join(home, 'evidence', 'demo-main');
  const lines = [];
  lines.push('# K06 Browser Workspace 离线演示报告');
  lines.push('');
  lines.push(`- 时间: ${new Date().toISOString()}`);
  lines.push(`- 合成站点: ${base} （仅本机，未访问任何真实站点）`);
  lines.push(`- 浏览器: ${headed ? '可见模式' : 'headless'}`);
  lines.push(`- 环境目录: ${home}`);
  lines.push(`- 结果: ${error ? '失败：' + error : '全部通过'}`);
  lines.push('');
  lines.push('## 步骤');
  lines.push('');
  lines.push('| # | 步骤 | 结果 | 耗时(ms) | 详情 |');
  lines.push('|---|------|------|----------|------|');
  steps.forEach((s, i) => {
    const detail = typeof s.detail === 'string' ? s.detail : JSON.stringify(s.detail);
    lines.push(`| ${i + 1} | ${s.name} | ${s.ok ? 'PASS' : 'FAIL'} | ${s.durationMs} | ${String(detail).replace(/\|/g, '\\|').slice(0, 300)} |`);
  });
  lines.push('');
  lines.push('## 截图');
  lines.push('');
  for (const s of screenshots) {
    lines.push(`- ${s.label}: \`${s.path}\` (${s.bytes} bytes)`);
  }
  lines.push('');
  lines.push('## 证据目录');
  lines.push('');
  lines.push('```');
  const walk = (dir, prefix = '') => {
    if (!fs.existsSync(dir)) return;
    for (const name of fs.readdirSync(dir)) {
      const full = path.join(dir, name);
      const stat = fs.statSync(full);
      if (stat.isDirectory()) {
        lines.push(prefix + name + '/');
        walk(full, prefix + '  ');
      } else {
        lines.push(prefix + name + ` (${stat.size} bytes)`);
      }
    }
  };
  walk(evidenceDir);
  lines.push('```');
  const reportPath = path.join(home, 'demo-report.md');
  fs.writeFileSync(reportPath, lines.join('\n'), 'utf8');
  fs.writeFileSync(path.join(home, 'demo-summary.json'), JSON.stringify({ base, headed, steps, screenshots, error }, null, 2), 'utf8');
  return reportPath;
}

await main();
