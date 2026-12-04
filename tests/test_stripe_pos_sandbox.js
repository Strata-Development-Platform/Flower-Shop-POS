const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('app/static/stripe-pos-sandbox.js','utf8');

test('POS sandbox only sends an in-memory order to its same-origin test window',async()=>{
  let listener, sent=[], cleared=0;
  const popup={postMessage:(message,origin)=>sent.push({message,origin})};
  const window={location:{origin:'https://pos.example'},open:()=>popup,
    addEventListener:(name,fn)=>{listener=fn},removeEventListener:()=>{listener=null},
    setTimeout:()=>1,clearTimeout:()=>cleared++};
  vm.runInNewContext(source,{window});
  const result=window.POSStripeSandbox.checkout({items:[{name:'Test'}]});
  listener({origin:'https://evil.example',source:popup,data:{type:'STRIPE_SANDBOX_READY'}});
  listener({origin:'https://pos.example',source:{},data:{type:'STRIPE_SANDBOX_READY'}});
  assert.equal(sent.length,0);
  listener({origin:'https://pos.example',source:popup,data:{type:'STRIPE_SANDBOX_READY'}});
  await result;
  assert.equal(sent.length,1);
  assert.equal(sent[0].origin,'https://pos.example');
  assert.equal(JSON.parse(sent[0].message.order).items[0].name,'Test');
  assert.equal(cleared,1);
});

test('POS sandbox reports blocked popups without sending an order',async()=>{
  const window={open:()=>null};vm.runInNewContext(source,{window});
  await assert.rejects(window.POSStripeSandbox.checkout({items:[]}),/pop-ups/);
});
