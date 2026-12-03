import { StdioMcpClient } from '../src/upstream.mjs';

const client = new StdioMcpClient({
  name: 'l03-self-probe',
  command: process.execPath,
  args: ['mcp/server.mjs', '--config', 'config/l03.config.json'],
  cwd: process.cwd(),
  requestTimeoutMs: 30000
});

await client.start();
console.log(JSON.stringify({
  server: client.serverInfo,
  tools: client.tools.map((t) => t.name),
  count: client.tools.length
}, null, 2));
const caps = await client.callTool('tools_capabilities', {});
console.log(JSON.stringify(caps.structuredContent || caps, null, 2).slice(0, 2000));
const list = await client.callTool('list_directory', { project: 'synthetic-readonly', path: '.' });
console.log(JSON.stringify(list, null, 2).slice(0, 1500));
await client.close();
