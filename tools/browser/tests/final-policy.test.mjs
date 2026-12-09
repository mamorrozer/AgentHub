import test from 'node:test';
import assert from 'node:assert/strict';
import { hostPolicy, assertUrlAllowed, isPrivateHost } from '../src/policy.mjs';
import { loadConfig } from '../src/config.mjs';
const config = loadConfig({networkPolicy:'allow_all', loopbackPorts:[]});
test('empty loopback allowlist denies access', () => assert.equal(hostPolicy('127.0.0.1',config,{port:8123}).allowed,false));
test('unknown policy fails closed', () => assert.equal(loadConfig({networkPolicy:'unknown'}).networkPolicy,'local_only'));
test('mapped IPv6 and unspecified addresses are private', () => {
  for (const host of ['::ffff:7f00:1','::ffff:a00:1','::','localhost.','a.localhost']) assert.equal(isPrivateHost(host),true,host);
});
test('file URLs cannot read browser home', () => assert.throws(() => assertUrlAllowed('file:///tmp/profile', {...config,home:'/tmp',uploadRoots:[],downloadRoot:'/tmp/downloads'})));
