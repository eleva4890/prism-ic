import assert from 'node:assert/strict';
import {registerHooks} from 'node:module';
import {resolve,join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {randomUUID} from 'node:crypto';
import {mkdirSync,mkdtempSync,writeFileSync,readFileSync,existsSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {execFileSync} from 'node:child_process';

// No existing project or Pi trust settings are read or changed. Only this
// newly generated, fixed three-file project can be trusted by this test host.
process.umask(0o077);
assert.ok(['--check','--run'].includes(process.argv[2]) && process.argv.length===3);
assert.equal(JSON.parse(readFileSync(new URL('../node_modules/pi-extensible-workflows/package.json',import.meta.url))).version,'6.4.0');
const engine=fileURLToPath(new URL('../../../',import.meta.url));
const home=mkdtempSync('/var/tmp/prism-pi.');
const cwd=join(home,'project');
for(const name of Object.keys(process.env)) if (name.startsWith('GIT_')) delete process.env[name];
Object.assign(process.env,{HOME:home,PRISM_ENGINE_ROOT:engine,GIT_CONFIG_NOSYSTEM:'1',GIT_TERMINAL_PROMPT:'0'});
mkdirSync(cwd);
process.chdir(cwd);
const git=(...args)=>execFileSync('/usr/bin/git',args,{encoding:'utf8'}).trim();
git('init','-b','test','--template=','-q');
const payload=execFileSync('/usr/bin/python3',['-IB','-c',
  'import sys;sys.path.insert(0,sys.argv[1]);from prism_runtime.undine_phase0 import MODELS;'+
  'from prism_core.buffer_bank import design;from prism_core.canonical import canonical;'+
  'print(canonical(dict(aliases=MODELS,source=design("W_clock",1,2))).decode())',join(engine,'packages/prism-cli')]);
const data=JSON.parse(payload);
mkdirSync('.pi/pi-extensible-workflows',{recursive:true});
mkdirSync('workspace/cells/W_clock',{recursive:true});
mkdirSync('workflows');
writeFileSync('.pi/pi-extensible-workflows/settings.json',JSON.stringify({concurrency:2,modelAliases:data.aliases,worktreeSetup:[]}));
writeFileSync('workspace/cells/W_clock/design.json',JSON.stringify(data.source));
writeFileSync('workflows/bank-trial.js','return await prismBankTrial(args);\n');
git('add','-A');
git('-c','user.name=PRISM trial','-c','user.email=trial@example.invalid','commit','-qm','Reference trial');
const base=git('rev-parse','HEAD');
assert.equal(git('remote'),'');
assert.equal(git('status','--porcelain'),'');
const root=pathToFileURL(resolve(process.env.PI_NODE_MODULES,'../package.json')).href;
registerHooks({resolve(id,ctx,next) {
return next(id, id.startsWith('@earendil-works/') || id.startsWith('typebox') ? {...ctx,parentURL:root}:ctx); }});
const {createEventBus,ModelRuntime}=await import('@earendil-works/pi-coding-agent');
const {registerWorkflowRoles}=await import('@piewf/pi-ext-roles/workflow');
const registry=await import('pi-extensible-workflows/registry');
const {default:host}=await import('../node_modules/pi-extensible-workflows/dist/src/host.js');
const {runsDirectory}=await import('../node_modules/pi-extensible-workflows/dist/src/paths.js');
const {default:extension}=await import('../index.ts');

assert.equal(cwd,join(home,'project'));
assert.equal(process.env.PI_CODING_AGENT_DIR,'/home/prism-worker/.pi/agent');
const check=process.argv[2]==='--check';
assert.ok(check||process.argv[2]==='--run');
const {modelAliases}=JSON.parse(readFileSync(join(cwd,'.pi/pi-extensible-workflows/settings.json')));
assert.equal(modelAliases['prism-reviewer'],'openai-codex/gpt-6.3-astra:high');
const runtime=await ModelRuntime.create();
await runtime.refresh({allowNetwork:false});
const provider='openai-codex',model=runtime.getModel(provider,'gpt-6.3-astra');
assert.equal(model.api,'openai-codex-responses');
const available=[...await runtime.getAvailable(provider),...await runtime.getAvailable('openrouter')];
for (const alias of Object.values(modelAliases)){
 const [providerName,...parts]=alias.split('/'), id=parts.join('/').split(':')[0];
 assert.ok(available.some(m=>m.provider===providerName && m.id===id), 'missing '+alias);
}
assert.ok(available.some(m=>m.provider===provider&&m.id===model.id));
const session=randomUUID();
const events=new Map(),tools=new Map();
const pi={events:createEventBus(),registerCommand(){},registerEntryRenderer(){},registerShortcut(){},appendEntry(){},
sendMessage(){throw Error('background delivery');},getActiveTools:()=>['workflow'],getThinkingLevel:()=>'high',
registerTool(tool){tools.set(tool.name,tool);},
on(name,fn){if(!events.has(name))events.set(name,[]);events.get(name).push(fn);}};
const ctx={cwd,hasUI:false,model,modelRegistry:{getAll:()=>available,getAvailable:()=>available},
isProjectTrusted:()=>true,sessionManager:{getSessionId:()=>session}};
host(pi,home,undefined,undefined,process.env.PI_CODING_AGENT_DIR);
registerWorkflowRoles(pi,registry);
extension(pi);
const {prismBankTrial}=await import('../functions/bank.mjs');
registry.registerWorkflowExtension({headline:'PRISM reference',version:'1.0.0',source:import.meta.url,functions:{prismBankTrial}});
const {probe}=await import('../functions/docker.ts');
probe();
async function emit(type){for(const fn of events.get(type)??[])await fn({type},ctx);}
await emit('session_start');
try{
 assert.ok(tools.has('workflow'));
 const reg=registry.loadingRegistry();
 assert.ok(Object.hasOwn(reg.functions(),'prismBankTrial'));
 if(check){console.log('Pinned host, workflow, role and authenticated model available. No inference.');}
 else {

 const marker=join(home,'single-attempt');
 writeFileSync(marker,base,{flag:'wx',mode:0o600});
 const result=await tools.get('workflow').execute(randomUUID(),{name:'bank-trial',scriptPath:'workflows/bank-trial.js',foreground:true,budget:{agentLaunches:{hard:6}},args:{base}},AbortSignal.timeout(1320000),undefined,ctx);
 if(!result.structuredContent?.runId)throw Error('no-run');
 const run=join(runsDirectory(cwd,session,home),result.structuredContent.runId);
 console.log('trial',run);
 if(!existsSync(join(run,'result.json')))throw Error('no final result');
 const value=JSON.parse(readFileSync(join(run,'result.json')));
 assert.equal(value.base,base);
 assert.equal(value.decision.can_promote,false);
 console.log(JSON.stringify({verdict:value.verdict,lanes:value.lanes,decision:value.decision}));
 writeFileSync(join(home,'selected.path'),run,{flag:'wx',mode:0o600});
 console.log('Verified result file exists.');
 }
}finally{await emit('session_shutdown');}
