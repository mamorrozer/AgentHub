import { startGateway, payloadOf, closeGateway } from '../tests/helpers.mjs';
const g = await startGateway(undefined, { capabilities: ['browser', 'file_read'] });
try {
  const list = await g.listTools();
  for (const name of ['browser_display', 'browser_pause', 'browser_stop', 'browser_screenshot', 'tools_fetch_raw']) {
    const t = list.tools.find((x) => x.name === name);
    console.log(name, JSON.stringify(t?.inputSchema || t?.input_schema || null));
  }
} finally { await closeGateway(g); }
