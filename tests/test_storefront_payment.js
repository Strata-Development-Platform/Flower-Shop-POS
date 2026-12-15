const assert=require("node:assert/strict");
const test=require("node:test");
const vm=require("node:vm");
const fs=require("node:fs");
const source=fs.readFileSync("app/static/storefront-payment.js","utf8");
const key="flower-shop-payment-reference";
function lockManager(){
  let held=false;
  return {async request(name,options,callback){
    assert.equal(name,"flower-shop-storefront-payment");
    assert.equal(options.ifAvailable,true);
    if(held)return callback(null);
    held=true;
    try{return await callback({name});}finally{held=false;}
  }};
}
function fixture(status,submit){
  const saved={request_key:"a".repeat(32),secret:"b".repeat(43),submitted:true};
  const storage=new Map([[key,JSON.stringify(saved)]]),calls=[];
  const localStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const legacy=new Map(),sessionStorage={getItem:k=>legacy.get(k)||null,setItem:(k,v)=>legacy.set(k,v),removeItem:k=>legacy.delete(k)};
  const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,sessionStorage,localStorage,fetch:async(url,options)=>{
    calls.push({url,body:JSON.parse(options.body)});
    const data=url.endsWith("/status")?status:submit;
    return {ok:true,json:async()=>data};
  }});
  return {payment:window.POSStorefrontPayment,storage,calls,saved};
}
test("posted recovery returns only the verified confirmation and clears the reference",async()=>{
  const confirmation={order_number:"100-Web",amount_cents:1000,payment_method:"credit_card"};
  const app=fixture({status:"posted",reference:"AAAAAAAAAAAA",confirmation});
  const result=await app.payment.recover();
  assert.equal(result.confirmation.order_number,"100-Web");
  assert.equal(result.confirmation.amount_cents,1000);
  assert.equal(app.storage.has(key),false);
  assert.equal(app.calls.length,1);
});
test("unverified posted confirmation retains the original reference",async()=>{
  const app=fixture({status:"posted",reference:"AAAAAAAAAAAA"});
  await assert.rejects(app.payment.recover(),/confirmation is unavailable/);
  assert.equal(app.storage.has(key),true);
  assert.equal(app.calls.length,1);
});
test("uncertain payment recovery never submits another card token",async()=>{
  const app=fixture({status:"uncertain"},{status:"posted",reference:"AAAAAAAAAAAA",
    confirmation:{order_number:"100-Web",amount_cents:1000,payment_method:"credit_card"}});
  await app.payment.recover();
  assert.equal(app.calls[1].body.token,null);
  assert.equal(app.calls[1].body.expiry,null);
  assert.equal(app.storage.has(key),false);
});
test("simultaneous payment starts request only one quote and unlock after failure",async()=>{
  const storage=new Map(),calls=[];
  const localStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const legacy=new Map(),sessionStorage={getItem:k=>legacy.get(k)||null,setItem:(k,v)=>legacy.set(k,v),removeItem:k=>legacy.delete(k)};
  let release;
  const waiting=new Promise(resolve=>{release=resolve;});
  const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,sessionStorage,localStorage,fetch:async(url)=>{
    calls.push(url);await waiting;
    return {ok:false,status:429,json:async()=>({error:"Quote unavailable"})};
  }});
  const first=window.POSStorefrontPayment.pay({},{});
  await assert.rejects(window.POSStorefrontPayment.pay({},{}),/already in progress/);
  await assert.rejects(window.POSStorefrontPayment.recover(),/already in progress/);
  assert.equal(calls.length,1);
  release();
  await assert.rejects(first,/Quote unavailable/);
  await assert.rejects(window.POSStorefrontPayment.pay({},{}),/Quote unavailable/);
  assert.equal(calls.length,2);
});
test("payment recovery serializes other recovery and payment starts",async()=>{
  const saved={request_key:"a".repeat(32),secret:"b".repeat(43),submitted:false};
  const storage=new Map([[key,JSON.stringify(saved)]]),calls=[];
  const localStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const legacy=new Map(),sessionStorage={getItem:k=>legacy.get(k)||null,setItem:(k,v)=>legacy.set(k,v),removeItem:k=>legacy.delete(k)};
  let release;
  const waiting=new Promise(resolve=>{release=resolve;});
  const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,sessionStorage,localStorage,fetch:async(url)=>{
    calls.push(url);await waiting;
    return {ok:true,json:async()=>({status:"ready"})};
  }});
  const first=window.POSStorefrontPayment.recover();
  await assert.rejects(window.POSStorefrontPayment.recover(),/already in progress/);
  await assert.rejects(window.POSStorefrontPayment.pay({},{}),/already in progress/);
  assert.equal(calls.length,1);
  assert.equal(storage.has(key),true);
  release();
  assert.equal((await first).released,true);
  assert.equal(storage.has(key),false);
  assert.equal(await window.POSStorefrontPayment.recover(),null);
});
test("failed recovery retains its reference and allows another recovery",async()=>{
  const app=fixture({status:"uncertain"},{status:"review"});
  await assert.rejects(app.payment.recover(),/not yet verified/);
  assert.equal(app.storage.has(key),true);
  await assert.rejects(app.payment.recover(),/not yet verified/);
  assert.equal(app.storage.has(key),true);
  assert.equal(app.calls.length,4);
});
test("different tabs cannot start simultaneous payment actions",async()=>{
  const locks=lockManager(),calls=[];
  let release;
  const pending=new Promise(resolve=>{release=resolve;});
  function tab(){
    const storage=new Map();
    const localStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const legacy=new Map(),sessionStorage={getItem:k=>legacy.get(k)||null,setItem:(k,v)=>legacy.set(k,v),removeItem:k=>legacy.delete(k)};
    const window={navigator:{locks}};
    vm.runInNewContext(source,{window,sessionStorage,localStorage,fetch:async url=>{
      calls.push(url);await pending;
      return {ok:false,status:429,json:async()=>({error:"Quote unavailable"})};
    }});
    return window.POSStorefrontPayment;
  }
  const firstTab=tab(),secondTab=tab();
  const first=firstTab.pay({},{});
  await assert.rejects(secondTab.pay({},{}),/another tab/);
  await assert.rejects(secondTab.recover(),/another tab/);
  assert.equal(calls.length,1);
  release();
  await assert.rejects(first,/Quote unavailable/);
  await assert.rejects(secondTab.pay({},{}),/Quote unavailable/);
  assert.equal(calls.length,2);
});
test("missing browser lock support fails closed before creating a quote",async()=>{
  const storage=new Map(),calls=[];
  const localStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const legacy=new Map(),sessionStorage={getItem:k=>legacy.get(k)||null,setItem:(k,v)=>legacy.set(k,v),removeItem:k=>legacy.delete(k)};
  const window={navigator:{}};
  vm.runInNewContext(source,{window,sessionStorage,localStorage,fetch:async url=>{calls.push(url);}});
  await assert.rejects(window.POSStorefrontPayment.pay({},{}),/browser that supports/);
  assert.equal(calls.length,0);
});
test("another tab recovers a shared unresolved payment without sending a card token",async()=>{
  const shared=new Map([[key,JSON.stringify({request_key:"a".repeat(32),secret:"b".repeat(43),submitted:true})]]);
  const localStorage={getItem:k=>shared.get(k)||null,setItem:(k,v)=>shared.set(k,v),removeItem:k=>shared.delete(k)};
  const legacy=new Map(),sessionStorage={getItem:k=>legacy.get(k)||null,setItem:(k,v)=>legacy.set(k,v),removeItem:k=>legacy.delete(k)};
  const calls=[],window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,localStorage,sessionStorage,fetch:async(url,options)=>{
    calls.push({url,body:JSON.parse(options.body)});
    return {ok:true,json:async()=>url.endsWith('/status')?{status:'uncertain'}:
      {status:'posted',reference:'A'.repeat(12),confirmation:{order_number:'100-Web',amount_cents:1000}}};
  }});
  await assert.rejects(window.POSStorefrontPayment.pay({},{}),/Recover the original/);
  const result=await window.POSStorefrontPayment.recover();
  assert.equal(result.status,'posted');
  assert.equal(calls[1].body.token,null);
  assert.equal(calls[1].body.expiry,null);
  assert.equal(shared.has(key),false);
});
test("legacy recovery migrates before inquiry and retains unresolved evidence",async()=>{
  const shared=new Map(),legacy=new Map([[key,JSON.stringify({request_key:'a'.repeat(32),secret:'b'.repeat(43),submitted:true})]]);
  const localStorage={getItem:k=>shared.get(k)||null,setItem:(k,v)=>shared.set(k,v),removeItem:k=>shared.delete(k)};
  const sessionStorage={getItem:k=>legacy.get(k)||null,setItem:(k,v)=>legacy.set(k,v),removeItem:k=>legacy.delete(k)};
  const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,localStorage,sessionStorage,fetch:async()=>{
    assert.equal(shared.has(key),true);assert.equal(legacy.has(key),false);throw Error('network down');
  }});
  await assert.rejects(window.POSStorefrontPayment.recover(),/network down/);
  assert.equal(JSON.parse(shared.get(key)).submitted,true);
});
test("conflicting legacy and shared references fail closed",async()=>{
  const localStorage={getItem:()=>JSON.stringify({request_key:'a'.repeat(32),secret:'b'.repeat(43),submitted:true})};
  const sessionStorage={getItem:()=>JSON.stringify({request_key:'c'.repeat(32),secret:'d'.repeat(43),submitted:false})};
  let calls=0;const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,localStorage,sessionStorage,fetch:async()=>{calls++;}});
  await assert.rejects(window.POSStorefrontPayment.recover(),/Multiple payment references/);
  await assert.rejects(window.POSStorefrontPayment.pay({},{}),/Multiple payment references/);
  assert.equal(calls,0);
});
test("unavailable shared storage blocks payment and preserves legacy reference",async()=>{
  const legacy=new Map([[key,JSON.stringify({request_key:'a'.repeat(32),secret:'b'.repeat(43),submitted:true})]]);
  const localStorage={getItem:()=>{throw Error('storage unavailable')}};
  const sessionStorage={getItem:k=>legacy.get(k)||null,setItem:(k,v)=>legacy.set(k,v),removeItem:k=>legacy.delete(k)};
  let calls=0;const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,localStorage,sessionStorage,fetch:async()=>{calls++;}});
  await assert.rejects(window.POSStorefrontPayment.recover(),/storage unavailable/);
  await assert.rejects(window.POSStorefrontPayment.pay({},{}),/storage unavailable/);
  assert.equal(legacy.has(key),true);assert.equal(calls,0);
});

test("a stale sandbox page cannot open card entry for a live quote or vice versa",async()=>{
  for(const sandbox of [true,false]){
    const app=fixture(null,{amount_cents:1000,sandbox:!sandbox});
    app.storage.clear();
    await assert.rejects(app.payment.pay({},{sandbox,site:sandbox?"example-uat":"example"}),/mode changed/);
    assert.equal(app.calls.length,1);
    assert.equal(app.payment.getPending(),null);
  }
});

test("a stale production gateway site requires a fresh checkout before card entry",async()=>{
  for(const site of ['other',undefined]){
    const app=fixture(null,{amount_cents:1000,sandbox:false,site});
    app.storage.clear();
    await assert.rejects(app.payment.pay({},{sandbox:false,site:'example'}),/configuration changed/);
    assert.equal(app.calls.length,1);
    assert.equal(app.payment.getPending(),null);
  }
});

test("website card entry requires hosted CVV in both environments and sends only token and expiry",async()=>{
  for(const sandbox of [false,true]){
    const site=sandbox?'example-uat':'example',storage=new Map(),calls=[],mounts=[];
    const localStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
    const sessionStorage={getItem:()=>null,removeItem:()=>{}};
    const controls=new Map();
    const dialog={querySelector(selector){
      if(!controls.has(selector))controls.set(selector,{});
      return controls.get(selector);
    },addEventListener(){},showModal(){},close(){},remove(){}};
    let mounted;
    const ready=new Promise(resolve=>{mounted=resolve;});
    const document={getElementById:()=>({content:{querySelector:()=>({cloneNode:()=>dialog})}}),
      body:{append(){}}};
    const window={navigator:{locks:lockManager()},POSCardPointeTokenizer:{mount(container,gateway,onToken,onError,options){
      mounts.push({gateway,options});
      onToken({token:'9000000000000000',expiry:'1230',cvv:'private-cvv',account:'private-pan'});
      mounted();return ()=>{};
    }}};
    vm.runInNewContext(source,{window,document,sessionStorage,localStorage,fetch:async(url,options)=>{
      calls.push({url,body:JSON.parse(options.body)});
      return {ok:true,json:async()=>url.endsWith('/quote')?
        {request_key:'a'.repeat(32),secret:'b'.repeat(43),sandbox,site,amount_cents:1000,
          subtotal_cents:1000,delivery_cents:0,fee_cents:0,tax_cents:0}:
        {status:'awaiting_acceptance',reference:'A'.repeat(12),amount_cents:1000}};
    }});
    const paying=window.POSStorefrontPayment.pay({fulfillment:'pickup'},{sandbox,site});
    await ready;
    assert.equal(mounts[0].gateway,site);
    assert.deepEqual(JSON.parse(JSON.stringify(mounts[0].options)),{requireCvv:true,storefront:true});
    assert.doesNotMatch(JSON.stringify([...storage.values()]),/private-cvv|private-pan|9000000000000000/);
    await controls.get('[data-pay]').onclick();
    assert.equal((await paying).status,'awaiting_acceptance');
    assert.deepEqual(calls[1].body,{request_key:'a'.repeat(32),secret:'b'.repeat(43),
      token:'9000000000000000',expiry:'1230'});
    assert.doesNotMatch(JSON.stringify(calls),/private-cvv|private-pan/);
    assert.equal(storage.size,0);
  }
});

test("website review states recover without a second authorization or a ticket number",async()=>{
  for(const status of ["awaiting_acceptance","refund_review","rejected"]){
    const app=fixture({status,reference:"AAAAAAAAAAAA",amount_cents:527});
    assert.equal((await app.payment.recover()).status,status);
    assert.equal(app.calls.length,1);
    assert.equal(app.storage.has(key),false);
  }
});
