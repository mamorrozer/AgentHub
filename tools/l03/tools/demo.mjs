#!/usr/bin/env node
// End-to-end L03 demo: real AgentHub Controller MCP + unified tools MCP +
// synthetic site + synthetic read-only project. No online model is called;
// the Controller step uses the deterministic `local` worker only.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createSiteServer } from '../fixtures/site/server.mjs';
import { StdioMcpClient } from '../src/upstream.mjs';
import { loadConfig } from '../src/config.mjs';
import {
  ROOT, tempDir, writePolicy, projectEntry, writeGatewayConfig,
  startGateway, payloadOf, closeGateway
} from '../tests/helpers.mjs';

const stamp = new Date().toISOString().replace(/[-:TZ.]/g, '').slice(0, 15);
const out = path.join(ROOT, 'evidence', `demo-${stamp}`);
fs.mkdirSync(out, { recursive: true });
const project = path.join(out, 'project');
fs.cpSync(path.join(ROOT, 'fixtures', 'project'), project, { recursive: true });
const home = path.join(out, 'gateway');
const policy = path.join(out, 'policy.json');
writePolicy(policy, { revision: 'demo-1', projects: [projectEntry('synthetic', project)] });
const configPath = path.join(out, 'gateway.json');
writeGatewayConfig(configPath, {
  capabilities: ['browser', 'file_read'],
  home,
  policyPath: policy,
  headless: false
});

const site = createSiteServer();
const base = await site.listen(Number(process.env.L03_SITE_PORT || 8877));
const steps = [];
const artifacts = {};
function record(name, ok, detail = {}) {
  steps.push({ name, ok: Boolean(ok), at: new Date().toISOString(), ...detail });
  process.stderr.write(`[demo] ${ok ? 'PASS' : 'FAIL'} ${name}\n`);
}

const gateway = await startGateway(configPath);
const controllerConfig = loadConfig({ configPath: path.join(ROOT, 'config', 'l03.config.json') });
const controller = new StdioMcpClient({ name: 'agenthub-controller', ...controllerConfig.controller, requestTimeoutMs: 120000 });

try {
  await controller.start();
  const caps = payloadOf(await controller.callTool('agenthub_client_capabilities', { include_models: false }));
  const clients = caps.clients || caps.data?.clients || {};
  artifacts.controller = {
    server: controller.serverInfo,
    tools: controller.tools.map((t) => t.name),
    clients: Object.fromEntries(Object.entries(clients).map(([id, c]) => [id, { available: c.available === true, status: c.status }]))
  };

  const init = payloadOf(await controller.callTool('agenthub_project_init', {
    project,
    goal: '实现一个可复用的合成计算器模块，并输出本地需求与实现产物'
  }));
  record('controller.project_init', init.ok === true && init.project === project, { project: init.project });

  const created = payloadOf(await controller.callTool('agenthub_create_task', {
    project,
    goal: 'L03 controller + tools E2E',
    replace: true,
    specs: [
      {
        step_id: 'STEP-01', role: 'requirements', agent: 'local',
        title: '整理合成需求',
        expected_artifacts: ['inputs/requirements.json'],
        acceptance_criteria: ['需求文件存在']
      },
      {
        step_id: 'STEP-02', role: 'summarize', agent: 'local',
        title: '生成最终本地交付摘要',
        depends_on: ['STEP-01'],
        expected_artifacts: ['results/FINAL_DELIVERY.md'],
        acceptance_criteria: ['摘要文件存在', '摘要引用真实产物']
      }
    ]
  }));
  record('controller.create_task', created.ok === true && created.steps.length === 2, { steps: created.steps });

  const before = payloadOf(await controller.callTool('agenthub_get_status', { project, brief: true }));
  artifacts.controller.statusBefore = before;
  record('controller.status_before', before.counts?.PENDING === 2, { counts: before.counts });

  const dispatched = payloadOf(await controller.callTool('agenthub_dispatch_batch', { project, wait: true, timeout: 120 }));
  artifacts.controller.dispatch = dispatched;

  const status = payloadOf(await controller.callTool('agenthub_get_status', { project, brief: false }));
  artifacts.controller.statusAfter = status;
  // An interface error is never hidden by a later COMPLETED state.  The raw
  // dispatch envelope and the plan state are recorded separately; a failure
  // in either one fails this demo.
  record('controller.dispatch_local', dispatched.ok === true && !dispatched.error, {
    dispatchOk: dispatched.ok,
    dispatchError: dispatched.error?.message || null
  });
  record('controller.plan_completed', status.all_completed === true && status.counts?.COMPLETED === 2, { counts: status.counts });
  const step2 = (status.steps || []).find((s) => s.step_id === 'STEP-02');
  record('controller.step2_ready', step2 && /READY|COMPLETED/.test(step2.status), { status: step2?.status });

  const calcArtifact = payloadOf(await controller.callTool('agenthub_get_artifacts', { project, step_id: 'STEP-02' }));
  artifacts.controller.artifacts = calcArtifact;
  const calcRow = (calcArtifact.artifacts || []).find((a) => a.path === 'results/FINAL_DELIVERY.md');
  record('controller.artifact_verified', calcRow?.exists === true && calcRow?.verified === true && Boolean(calcRow?.sha256), { artifact: calcRow });

  // Unified entry: live capability report and tool counts.
  const toolNames = gateway.tools.map((t) => t.name);
  const capsTools = payloadOf(await gateway.callTool('tools_capabilities', {}));
  artifacts.gateway = { toolCount: toolNames.length, tools: toolNames, capabilities: capsTools };
  record('gateway.profile', capsTools.browser.mode === 'interactive' && capsTools.fileRead.projectCount === 1 && toolNames.length === 39);
  record('gateway.policy_source', capsTools.fileRead.source.startsWith('K07 PolicyStore'), { source: capsTools.fileRead.source });

  // Browser: form, screenshot, automatic download, evidence.
  const open = payloadOf(await gateway.callTool('browser_open', { taskId: 'leader-web', url: base + '/form.html', headless: true }));
  record('browser.open', open.ok === true);
  await gateway.callTool('browser_type', { taskId: 'leader-web', selector: '#name', text: 'L03 Leader' });
  await gateway.callTool('browser_click', { taskId: 'leader-web', selector: '#agree' });
  await gateway.callTool('browser_click', { taskId: 'leader-web', selector: '#submit' });
  const wait = payloadOf(await gateway.callTool('browser_wait', { taskId: 'leader-web', kind: 'text', text: '提交成功' }));
  record('browser.form_submit', wait.ok === true);
  const shot = payloadOf(await gateway.callTool('browser_screenshot', { taskId: 'leader-web', label: 'form-submitted' }));
  record('browser.screenshot', shot.ok === true && fs.existsSync(shot.path), { path: shot.path });

  const dlOpen = payloadOf(await gateway.callTool('browser_open', { taskId: 'leader-download', url: base + '/download.html', headless: true }));
  record('browser.download_task', dlOpen.ok === true);
  await gateway.callTool('browser_click', { taskId: 'leader-download', selector: '#dl-evil' });
  await new Promise((r) => setTimeout(r, 600));
  const dlEvidence = payloadOf(await gateway.callTool('browser_evidence', { taskId: 'leader-download', includeEvents: true }));
  const autoSaved = (dlEvidence.eventsTail || []).filter((e) => e.type === 'download_saved');
  const inside = autoSaved.every((e) => path.resolve(e.path).startsWith(path.resolve(path.join(home, 'browser', 'downloads', 'leader-download'))));
  record('browser.auto_download_contained', autoSaved.length >= 1 && inside, { files: autoSaved.map((e) => e.path) });

  // File: read and search the synthetic project, then read Controller output.
  const readme = payloadOf(await gateway.callTool('read_file', { project: 'synthetic', path: 'README.md' }));
  record('file.read_synthetic', readme.ok === true && readme.data.content.includes('synthetic'));
  const calcRead = payloadOf(await gateway.callTool('read_file', { project: 'synthetic', path: 'src/results/FINAL_DELIVERY.md' }));
  record('file.read_controller_output', calcRead.ok === true && calcRead.data.content.includes('项目最终交付'), { code: calcRead.error?.code, content: calcRead.data?.content });
  const indexed = payloadOf(await gateway.callTool('index_project', { project: 'synthetic' }));
  record('file.index_project', indexed.ok === true, { files: indexed.data?.files ?? indexed.files });
  const search = payloadOf(await gateway.callTool('search_index', { project: 'synthetic', query: 'README', limit: 5 }));
  record('file.search_index', search.ok === true && (search.data?.matches?.length ?? search.matches?.length ?? 0) >= 1, { search });

  // Revocation must deny actual reads, not merely hide the project.
  writePolicy(policy, { revision: 'demo-revoked', projects: [] });
  const revokedRead = payloadOf(await gateway.callTool('read_file', { project: 'synthetic', path: 'README.md' }));
  record('policy.revoked_read_denied', revokedRead.ok === false && revokedRead.error.code === 'E_PROJECT', { code: revokedRead.error?.code });
  const revokedCaps = payloadOf(await gateway.callTool('tools_capabilities', {}));
  record('policy.revoked_visible', revokedCaps.fileRead.projectCount === 0);

  await gateway.callTool('browser_evidence', { taskId: 'leader-web', includeEvents: true });
  await gateway.callTool('browser_close', { taskId: 'leader-web' });
  await gateway.callTool('browser_close', { taskId: 'leader-download' });

  // Display: headed window moved to the secondary monitor; explicit mode label.
  const screenOpen = payloadOf(await gateway.callTool('browser_open', { taskId: 'leader-screen', url: base + '/index.html', headless: false }));
  record('display.open_headed', screenOpen.ok === true);
  const info = payloadOf(await gateway.callTool('browser_display', { taskId: 'leader-screen', action: 'info' }));
  const secondary = (info.monitors || []).find((m) => !m.primary);
  let move = null;
  if (secondary) {
    move = payloadOf(await gateway.callTool('browser_display', {
      taskId: 'leader-screen', action: 'move',
      x: secondary.bounds.x + 60, y: secondary.bounds.y + 60, width: 900, height: 700
    }));
  }
  const displayMode = move?.displayMode || info.displayMode;
  record('display.mode', Boolean(displayMode), { displayMode, monitorCount: (info.monitors || []).length, move });
  artifacts.display = { info, move };
  await gateway.callTool('browser_close', { taskId: 'leader-screen' });

  artifacts.toolNames = toolNames;
  artifacts.policy = {
    source: capsTools.fileRead.source,
    initialRevision: capsTools.fileRead.revision,
    afterRevokeRevision: revokedCaps.fileRead.revision
  };
} finally {
  await closeGateway(gateway);
  await controller.close();
  await site.close();
}

const summary = {
  schema: 'ah-l03-demo-report/1',
  generatedAt: new Date().toISOString(),
  workspace: out,
  onlineModelCalls: 0,
  controllerAgent: 'local-deterministic',
  guardrails: {
    syntheticSiteOnly: true,
    syntheticProjectOnly: true,
    dailyBrowserProfileUsed: false,
    publicListener: false,
    remoteTunnel: false
  },
  steps,
  artifacts
};
fs.writeFileSync(path.join(out, 'report.json'), JSON.stringify(summary, null, 2), 'utf8');

const lines = [
  `# L03 end-to-end demo`,
  '',
  `- Generated: ${summary.generatedAt}`,
  `- Workspace: \`${out}\``,
  `- Online model calls: **0** (Controller used the deterministic \`local\` worker)`,
  `- Synthetic site only; no daily browser profile; no public listener; no tunnel.`,
  '',
  '| Check | Result |',
  '| --- | --- |',
  ...steps.map((s) => `| ${s.name} | ${s.ok ? 'PASS' : 'FAIL'} |`),
  '',
  `Full JSON: \`report.json\`. Gateway evidence: \`gateway/\`. Controller project: \`project/\`.`,
  '',
  `Tool count: ${artifacts.gateway?.toolCount ?? 'n/a'}; capability profile: browser + file_read.`,
  `Display mode: ${artifacts.display ? (artifacts.display.move?.displayMode || artifacts.display.info?.displayMode) : 'n/a'}.`,
  ''
].join('\n');
fs.writeFileSync(path.join(out, 'report.md'), lines, 'utf8');

const failed = steps.filter((s) => !s.ok);
process.stdout.write(JSON.stringify({
  ok: failed.length === 0,
  report: path.join(out, 'report.md'),
  failed: failed.map((s) => s.name),
  steps: steps.length,
  workspace: out
}, null, 2) + '\n');
if (failed.length > 0) process.exitCode = 1;

