import { StdioMcpClient } from '../src/upstream.mjs';

const client = new StdioMcpClient({
  name: 'info', command: process.execPath,
  args: ['mcp/server.mjs', '--config', 'config/l03.config.json'],
  cwd: process.cwd(), requestTimeoutMs: 30000
});
await client.start();
for (const name of ['get_server_info', 'list_projects']) {
  const r = await client.callTool(name, {});
  console.log(name, JSON.stringify(r.structuredContent || r, null, 2).slice(0, 1200));
}
await client.close();
