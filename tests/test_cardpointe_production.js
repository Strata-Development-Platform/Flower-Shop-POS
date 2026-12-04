const assert=require("node:assert/strict");
const test=require("node:test");
const vm=require("node:vm");
const fs=require("node:fs");
const path=require("node:path");
const source=fs.readFileSync(path.join(__dirname,"../app/static/cardpointe-production.js"),"utf8");
const key="production-test-001",old="production-test-002";
function app(previous,confirm=()=>false){
  const store=new Map(previous?[["pos-cardpointe-unresolved-reference",previous]]:[]);
  const window={confirm,sessionStorage:{getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)}};
  vm.runInNewContext(source,{window});
  return {...window.POSCardPointeProduction,store};
}
const routes={preflight:"/preflight",submit:"/submit"};
test("recovery notice names the right screen without exposing checkout details",async()=>{
  const {recoveryNotice}=app();
  let kind='register';
  const api={get:async url=>url.endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:
    {kind,body:{customer_id:'42',sender_name:'Private customer'}}};
  assert.match(await recoveryNotice(api,'order'),/Retail Register/);
  assert.match(await recoveryNotice(api,'register'),/recovery button/);
  kind='collection';
  assert.match(await recoveryNotice(api,'collection','43'),/original customer/);
  const message=await recoveryNotice(api,'collection','42');
  assert.match(message,/recovery button/);assert.doesNotMatch(message,/Private customer/);
});
test("recovery notice remains cautious when drafts or payment service are unavailable",async()=>{
  const {recoveryNotice}=app();
  assert.equal(await recoveryNotice({get:async()=>({enabled:true,unresolved:[]})},'order'),'');
  assert.match(await recoveryNotice({get:async()=>({enabled:false,unresolved:[{reference:old}]})},'order'),/administrator/);
  assert.match(await recoveryNotice({get:async url=>{if(url.endsWith('/context'))return {enabled:true,unresolved:[{reference:old}]};throw Error('missing');}},'order'),/original register/);
  assert.match(await recoveryNotice({get:async()=>({enabled:true,unresolved:[{reference:old},{reference:key}]})},'order'),/Multiple/);
});
test("disabled integration uses offline behavior when no unresolved reference exists",async()=>{
  const {checkout}=app();
  const result=await checkout({request_key:key},{get:async()=>({enabled:false}),post:async()=>assert.fail("No payment call")},routes);
  assert.equal(result.offline,true);
});
test("disabled integration cannot fall back offline after an uncertain payment",async()=>{
  const {checkout}=app(old);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:false}:{status:"uncertain"},post:async()=>assert.fail("No payment call")},routes),/prior payment remains unresolved/);
});
test("a fresh browser session finds an unresolved staff payment before any new charge",async()=>{
  const {checkout,store}=app(null,()=>true),posts=[];
  const result=await checkout({request_key:key},{get:async url=>url.endsWith("/context")
    ?{enabled:true,unresolved:[{reference:old,status:"approved"}]}:{status:"approved"},
    post:async(url,body)=>{posts.push({url,body});return {ok:true};}},routes);
  assert.equal(result.result.ok,true);
  assert.equal(posts.length,1);
  assert.equal(posts[0].body.checkout.request_key,old);
  assert.equal(posts[0].body.token,null);
  assert.equal(store.size,0);
});
test("a fresh session cannot use offline fallback with an unresolved payment",async()=>{
  const {checkout,store}=app();
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")
    ?{enabled:false,unresolved:[{reference:old,status:"uncertain"}]}:{status:"uncertain"},
    post:async()=>assert.fail("No payment call")},routes),/prior payment remains unresolved/);
  assert.equal(store.get("pos-cardpointe-unresolved-reference"),old);
});
test("approved reference posts with null token rather than charging again",async()=>{
  const {checkout,store}=app(key);
  const posts=[];
  const result=await checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"approved"},post:async(url,body)=>{posts.push({url,body});return {ok:true,entity_id:1};}},routes);
  assert.equal(result.result.entity_id,1);
  assert.equal(posts.length,1);
  assert.equal(posts[0].body.token,null);
  assert.equal(posts[0].body.expiry,null);
  assert.equal(store.size,0);
});
test("unknown previous reference blocks any new card checkout",async()=>{
  const {checkout}=app(old);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"review"},post:async()=>assert.fail("No payment call")},routes),/prior payment requires review/);
});
test("re-entered checkout recovers the original approved reference without a charge",async()=>{
  const {checkout,store}=app(old,()=>true),posts=[];
  const result=await checkout({request_key:key,items:["flowers"]},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"approved"},post:async(url,body)=>{posts.push({url,body});return {ok:true,entity_id:1};}},routes);
  assert.equal(result.result.entity_id,1);
  assert.equal(posts.length,1);
  assert.equal(posts[0].body.checkout.request_key,old);
  assert.equal(posts[0].body.token,null);
  assert.equal(store.size,0);
});
test("saved Take Order draft replaces a newly entered checkout during recovery",async()=>{
  const {checkout}=app(old,()=>true),posts=[];
  const routes={preflight:'/api/orders/cardpointe/production/preflight',submit:'/api/orders/cardpointe/production/submit'};
  const original={request_key:old,sender_name:'Synthetic original'};
  const api={get:async url=>url.endsWith('/context')?{enabled:true}:
      url.endsWith('/draft')?{kind:'order',body:original}:{status:'approved'},
    post:async(url,body)=>{posts.push(body);return {ok:true};}};
  await checkout({request_key:key,sender_name:'Different'},api,routes);
  assert.equal(posts.length,1);
  assert.equal(posts[0].checkout.sender_name,'Synthetic original');
  assert.equal(posts[0].checkout.request_key,old);
  assert.equal(posts[0].token,null);
});
test("restore action uses the saved checkout and never recharges an approved payment",async()=>{
  const {restoreOrder}=app(null,()=>true),posts=[];
  const original={request_key:old,sender_name:'Example',expected_payment_total:45};
  const api={get:async url=>url.endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:
    url.endsWith('/draft')?{kind:'order',body:original}:{status:'approved'},
    post:async(url,body)=>{posts.push({url,body});return {ok:true,entity_id:1};}};
  const result=await restoreOrder(api);
  assert.equal(result.result.entity_id,1);
  assert.equal(posts.length,1);
  assert.equal(posts[0].body.checkout,original);
  assert.equal(posts[0].body.token,null);
});
test("restore action requires confirmation and does not use offline fallback",async()=>{
  const {restoreOrder}=app(null,()=>false);
  const draft={kind:'order',body:{request_key:old}};
  const result=await restoreOrder({get:async url=>url.endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:draft,post:async()=>assert.fail('must not post')});
  assert.equal(result.cancelled,true);
  await assert.rejects(restoreOrder({get:async()=>({enabled:false}),post:async()=>assert.fail('must not post')}),/unavailable/);
});
test("register recovery posts the original register request without another charge",async()=>{
  const {restoreRegister}=app(null,()=>true),posts=[];
  const original={request_key:old,method:'credit_card',sender:{name:'Example'}};
  const api={get:async url=>url.endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:
    url.endsWith('/draft')?{kind:'register',body:original}:{status:'approved'},
    post:async(url,body)=>{posts.push({url,body});return {ok:true};}};
  await restoreRegister(api);
  assert.equal(posts[0].url,'/api/register/cardpointe/production/submit');
  assert.equal(posts[0].body.checkout,original);assert.equal(posts[0].body.token,null);
});
test("account recovery binds the saved payment to the original customer",async()=>{
  const {restoreCollection}=app(null,()=>true),posts=[];
  const original={request_key:old,method:'credit_card',amount:'10'};
  const api={get:async url=>url.endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:
    url.endsWith('/draft')?{kind:'collection',body:{request_key:old,customer_id:'42',checkout:original}}:{status:'approved'},
    post:async(url,body)=>{posts.push({url,body});return {ok:true};}};
  await assert.rejects(restoreCollection(api,'43'),/different customer/);
  assert.equal(posts.length,0);
  await restoreCollection(api,'42');
  assert.equal(posts[0].url,'/api/collections/accounts/42/cardpointe/production/submit');
  assert.equal(posts[0].body.checkout,original);assert.equal(posts[0].body.token,null);
});
test("a saved account payment cannot be recovered from a different checkout screen",async()=>{
  const {checkout}=app(old,()=>true);
  const api={get:async url=>url.endsWith('/context')?{enabled:true}:
    url.endsWith('/draft')?{kind:'collection',body:{request_key:old,customer_id:'42',checkout:{request_key:old}}}:{status:'approved'},
    post:async()=>assert.fail('must not post')};
  await assert.rejects(checkout({request_key:key},api,{preflight:'/api/register/cardpointe/production/preflight',submit:'/api/register/cardpointe/production/submit'}),/different checkout/);
});
test("recovery preserves the original reference when reconstructed checkout is rejected",async()=>{
  const {checkout,store}=app(old,()=>true);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"approved"},post:async()=>{throw new Error("Checkout changed");}},routes),/existing payment could not be posted/);
  assert.equal(store.get("pos-cardpointe-unresolved-reference"),old);
});
test("uncertain prior payment is verified before posting with no card token",async()=>{
  const {checkout}=app(old,()=>true),posts=[];
  const result=await checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"uncertain"},post:async(url,body)=>{posts.push({url,body});return url===routes.submit?{ok:true}:{status:"approved"};}},routes);
  assert.equal(result.result.ok,true);
  assert.match(posts[0].url,new RegExp(old+"$"));
  assert.equal(posts[1].body.checkout.request_key,old);
  assert.equal(posts[1].body.token,null);
});
test("a pending prior reference requires explicit review before authorization",async()=>{
  const {checkout}=app(old,()=>false);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"pending"},post:async()=>assert.fail("No payment call")},routes),/prior payment requires review/);
});
test("decline releases saved reference without sending another authorization",async()=>{
  const {checkout,store}=app(key);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"declined"},post:async()=>assert.fail("No payment call")},routes),/Card declined/);
  assert.equal(store.size,0);
});
