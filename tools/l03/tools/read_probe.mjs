import { StdioMcpClient } from '../src/upstream.mjs';

const client = new StdioMcpClient({
  name: 'read-probe', command: process.execPath,
  args: ['mcp/server.mjs', '--config', 'config/l03.config.json'],
  cwd: process.cwd(), requestTimeoutMs: 30000
});
await client.start();
const r = await client.callTool('read_file', { project: 'synthetic-readonly', path: 'docs/notes.md' });
console.log(JSON.stringify(r, null, 2));
await client.close();
