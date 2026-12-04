const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('app/static/cardpointe-sandbox.js','utf8');

test('POS sandbox checkout lets staff select CVV before preflight',async()=>{
  const events={},fields={};
  function field(name){return fields[name] ||= {value:'',checked:false,disabled:false,dataset:{},parentElement:{},click(){return this.onclick?.()}};}
  const dialog={querySelector:field,append(){},showModal(){},remove(){},
    addEventListener:(name,cb)=>{(events[name] ||= []).push(cb)},
    close(){for(const cb of events.close||[])cb()}};
  const panel={querySelector:field},document={body:{append(){}},
    createElement:name=>name==='dialog'?dialog:name==='section'?panel:{dataset:{}}};
  const mounted=[],calls=[];
  const window={POSCardPointeTokenizer:{mount:(node,site,ok,fail,config)=>{mounted.push({site,config});return ()=>{}}}};
  const crypto={randomUUID:()=> 'synthetic-uuid-0001'};
  vm.runInNewContext(source,{window,document,crypto});
  const api={get:async()=>({site:'example-uat',submit_enabled:true,terminal_enabled:false}),
    post:async(url,body)=>{calls.push({url,body});return {amount_cents:1000}}};
  const flow=window.POSCardPointeSandbox.checkout({payment:{method:'credit_card'}},api,{});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls.length,0);
  field('[data-uat-cvv]').checked=true;
  await field('[data-validate]').click();
  assert.equal(calls.length,1);
  assert.equal(mounted[0].site,'example-uat');
  assert.equal(mounted[0].config.uatCvv,true);
  assert.equal(field('[data-uat-cvv]').disabled,true);
  dialog.close();
  await flow;
});
