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
  const sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,sessionStorage,fetch:async(url,options)=>{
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
  const sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  let release;
  const waiting=new Promise(resolve=>{release=resolve;});
  const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,sessionStorage,fetch:async(url)=>{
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
  const sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  let release;
  const waiting=new Promise(resolve=>{release=resolve;});
  const window={navigator:{locks:lockManager()}};
  vm.runInNewContext(source,{window,sessionStorage,fetch:async(url)=>{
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
    const sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
    const window={navigator:{locks}};
    vm.runInNewContext(source,{window,sessionStorage,fetch:async url=>{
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
  const sessionStorage={getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const window={navigator:{}};
  vm.runInNewContext(source,{window,sessionStorage,fetch:async url=>{calls.push(url);}});
  await assert.rejects(window.POSStorefrontPayment.pay({},{}),/browser that supports/);
  assert.equal(calls.length,0);
});
