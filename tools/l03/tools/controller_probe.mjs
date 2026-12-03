import { StdioMcpClient } from '../src/upstream.mjs';
import { loadConfig } from '../src/config.mjs';

const config = loadConfig({ configPath: 'config/l03.config.json' });
if (!config.controller) { console.error('no controller config'); process.exit(1); }
const client = new StdioMcpClient({ name: 'controller', ...config.controller, requestTimeoutMs: 30000 });
try {
  await client.start();
  console.log('server', client.serverInfo);
  console.log('tools', client.tools.map((t) => t.name));
  const caps = await client.callTool('agenthub_client_capabilities', { include_models: false });
  console.log('caps', JSON.stringify(caps.structuredContent || caps).slice(0, 800));
} finally {
  await client.close();
}
