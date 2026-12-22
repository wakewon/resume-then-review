'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const core=require('../core');
const gateway=core.settings({...core.defaults,base:'https://example.invalid/v1/'});

test('Anthropic base, endpoint and CLI options agree',()=>{
  assert.equal(core.endpoint(gateway),'https://example.invalid/v1/messages');
  assert.deepEqual(core.judgeArgs(gateway),['--judge-provider','anthropic','--judge-base-url',
    'https://example.invalid/v1','--judge-auth','bearer','--judge-model','claude-haiku-5-5','--judge-max-tokens','1024']);
  assert.equal(core.endpoint(core.settings({...gateway,provider:'openai',base:'https://example.invalid/proxy'})),
    'https://example.invalid/proxy/v1/chat/completions');
});

test('credentials are bound to the endpoint, protocol and authentication scheme',()=>{
  for (const other of [{base:'https://elsewhere.invalid/v1'},{provider:'openai'},{auth:'x-api-key'}]) {
    assert.notEqual(core.scope(gateway),core.scope({...gateway,...other}));
  }
  assert.equal(core.scope(gateway),core.scope({...gateway,model:'haiku'}));
  assert.equal('key' in core.settings({...gateway,key:'do-not-store'}),false);
});

test('unsafe paths, markdown, CLI option injection and invalid limits fail validation',()=>{
  for (const base of ['http://example.invalid','https://user:password@host.invalid',
    'https://example.invalid/v1/messages','[https://g.invalid](https://g.invalid)','https://example.invalid?q=1',
    'https://example.invalid#id','https://example.invalid\\another']) {
    assert.throws(()=>core.settings({...gateway,base}));
  }
  for (const values of [{auth:'query-key'},{provider:'bad'},{model:'--live'},{limit:0},{limit:4097}]) {
    assert.throws(()=>core.settings({...gateway,...values}));
  }
});

test('do not reuse terminal credentials or propagate the judge key for non-judge commands',()=>{
  const parent={WATCH_JUDGE_CUSTOM:'fixture',WATCH_OWNER:'fake',WATCH_GATEWAY_API_KEY:'old',ANTHROPIC_API_KEY:'old',PATH:'/bin'};
  const plain=core.environment(parent);
  assert.equal(Object.keys(plain).length,1);
  assert.equal(core.environment(parent,'new').WATCH_GATEWAY_API_KEY,'new');
  assert.equal(parent.WATCH_GATEWAY_API_KEY,'old');
  assert(!JSON.stringify(core.judgeArgs(gateway)).includes('fixture'));
});

test('hook merging preserves third-party settings and is idempotent',()=>{
  const old={theme:'fixture',hooks:{Stop:[{hooks:[{command:'other'}]}]}};
  const item={hooks:[{command:'/usr/bin/python /home/tools/watch.py --home /state hook'}]};
  const addition={hooks:{Stop:[item],SessionStart:[item]}};
  const merged=core.mergeHooks(old,addition);
  assert.equal(merged.hooks.Stop.length,2);
  assert.equal(merged.theme,old.theme);
  assert.equal(old.hooks.Stop.length,1);
  assert.deepEqual(core.mergeHooks(merged,addition),merged);
  assert.throws(()=>core.mergeHooks(merged,{hooks:{Stop:[{hooks:[{command:'/tools/watch.py --home /other hook'}]}]}}));
  assert.throws(()=>core.mergeHooks({disableAllHooks:true},addition));
});

test('session IDs must be exact lowercase UUIDs',()=>{
  assert(core.validId('f1890d55-241d-429a-a066-186b3eaace42'));
  assert(!core.validId('--live'));
  assert(!core.validId('F1890D55-241D-429A-A066-186B3EAACE42'));
});
