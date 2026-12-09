import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import {loadConfig,TREE_ROOT} from '../src/config.mjs';
test('default gateway and browser runtime live under external data root', () => {
  const before=process.env.AGENTHUB_DATA_DIR;
  const root=path.resolve(TREE_ROOT,'runtime','synthetic-l03-data');
  process.env.AGENTHUB_DATA_DIR=root;
  try { const config=loadConfig();assert.equal(config.home,path.join(root,'l03'));assert.equal(config.browser.env.AGENTHUB_BROWSER_HOME,path.join(root,'l03','browser')); }
  finally { if(before===undefined) delete process.env.AGENTHUB_DATA_DIR; else process.env.AGENTHUB_DATA_DIR=before; }
});
