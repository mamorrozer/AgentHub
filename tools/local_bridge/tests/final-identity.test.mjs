import {test,assert,fsp,path,makeWorkspace,writeConfig,makeCtx} from './helpers.mjs';
import {precisionStat, assertSameFile} from '../src/safe-path.mjs';
test('64-bit identities preserve adjacent values beyond Number precision', async t => {
  const w=await makeWorkspace();t.after(()=>fsp.rm(w.base,{recursive:true,force:true}));
  const raw=await fsp.stat(path.join(w.project,'src.js'),{bigint:true});
  const clone=(ino)=>Object.assign(Object.create(Object.getPrototypeOf(raw)),raw,{ino});
  const first=precisionStat(clone(9007199254740992n));
  const next=precisionStat(clone(9007199254740993n));
  assert.equal(first.ino,'9007199254740992');assert.equal(next.ino,'9007199254740993');
  assert.throws(()=>assertSameFile(first,next),err=>err.code==='E_CHANGED');
  assert.doesNotThrow(()=>JSON.stringify(first));
});
test('root disappearance is revalidated without changing policy revision', async t => {
  const w=await makeWorkspace();t.after(()=>fsp.rm(w.base,{recursive:true,force:true}));
  await writeConfig(w);const ctx=makeCtx(w);
  assert.equal((await ctx.store.snapshot()).projects.length,1);
  await fsp.rename(w.project,path.join(w.base,'saved-project'));
  assert.equal((await ctx.store.snapshot()).projects.length,0);
});
