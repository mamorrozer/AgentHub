import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { EventEmitter } from 'node:events';
import { chromium } from 'playwright-core';
import { PolicyProxy } from '../src/proxy.mjs';
import { BrowserWorkspace } from '../src/adapter.mjs';
test('concurrent proxy startup shares its ready promise', async () => {
  const original=http.createServer;
  let calls=0;
  http.createServer=()=>{ calls++;const server=new EventEmitter();server.listen=(_port,_host,ready)=>queueMicrotask(ready);server.address=()=>({port:8123});return server; };
  try { const proxy=new PolicyProxy({});const ports=await Promise.all([proxy.start(),proxy.start()]);assert.deepEqual(ports,[8123,8123]);assert.equal(calls,1); }
  finally {http.createServer=original;}
});
test('concurrent browser acquisition shares one launch', async () => {
  const original=chromium.launch; let calls=0;
  const browser=Object.assign(new EventEmitter(),{isConnected:()=>true});
  chromium.launch=async()=>{ calls++;await Promise.resolve();return browser; };
  const manager=Object.assign(Object.create(BrowserWorkspace.prototype),{browsers:new Map(),browserStarts:new Map(),ensureProxy:async()=>8123});
  try { const result=await Promise.all([manager.ensureBrowser(true),manager.ensureBrowser(true)]);assert.equal(calls,1);assert.equal(result[0],result[1]); }
  finally {chromium.launch=original;}
});
