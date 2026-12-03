import fs from 'node:fs';
import path from 'node:path';
import { StdioMcpClient } from '../src/upstream.mjs';
import { loadConfig } from '../src/config.mjs';
import { tempDir } from '../tests/helpers.mjs';

const config = loadConfig({ configPath: 'config/l03.config.json' });
const dir = tempDir('l03-ctl-');
const project = path.join(dir, 'demo');
fs.mkdirSync(project, { recursive: true });
const client = new StdioMcpClient({ name: 'ctl', ...config.controller, requestTimeoutMs: 120000 });
const show = (label, r) => {
  const p = r.structuredContent || r;
  console.log(`\n== ${label} ==\n` + JSON.stringify(p, null, 2).slice(0, 2500));
};
try {
  await client.start();
  show('init', await client.callTool('agenthub_project_init', { project, goal: '实现一个可复用的合成计算器模块并附带本地测试' }));
  show('create', await client.callTool('agenthub_create_task', {
    project,
    goal: 'L03 controller E2E',
    replace: true,
    specs: [
      {
        step_id: 'STEP-01', role: 'requirements', agent: 'local',
        title: '整理合成需求',
        expected_artifacts: ['inputs/requirements.json'],
        acceptance_criteria: ['需求文件存在']
      },
      {
        step_id: 'STEP-02', role: 'implement', agent: 'local',
        title: '生成合成计算器模块',
        depends_on: ['STEP-01'],
        expected_artifacts: ['src/calc.py'],
        acceptance_criteria: ['文件真实存在', '导入检查退出码 0']
      }
    ]
  }));
  show('status-before', await client.callTool('agenthub_get_status', { project, brief: true }));
  const dispatch = await client.callTool('agenthub_dispatch_batch', { project, wait: true, timeout: 120 });
  show('dispatch', dispatch);
  show('status-after', await client.callTool('agenthub_get_status', { project, brief: false }));
  show('artifacts', await client.callTool('agenthub_get_artifacts', { project, step_id: 'STEP-01' }));
  console.log('project files', fs.readdirSync(project, { recursive: true }).slice(0, 30));
} finally {
  await client.close();
  console.log('dir', dir);
}
