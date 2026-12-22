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
  const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:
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
  assert.match(await recoveryNotice({get:async url=>{if(url.split('?')[0].endsWith('/context'))return {enabled:true,unresolved:[{reference:old}]};throw Error('missing');}},'order'),/original register/);
  assert.match(await recoveryNotice({get:async()=>({enabled:true,unresolved:[{reference:old},{reference:key}]})},'order'),/Multiple/);
});
test("disabled integration uses offline behavior when no unresolved reference exists",async()=>{
  const {checkout}=app();
  const result=await checkout({request_key:key},{get:async()=>({enabled:false}),post:async()=>assert.fail("No payment call")},routes);
  assert.equal(result.offline,true);
});
test("disabled integration cannot fall back offline after an uncertain payment",async()=>{
  const {checkout}=app(old);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")?{enabled:false}:{status:"uncertain"},post:async()=>assert.fail("No payment call")},routes),/prior payment remains unresolved/);
});
test("a fresh browser session finds an unresolved staff payment before any new charge",async()=>{
  const {checkout,store}=app(null,()=>true),posts=[];
  const result=await checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")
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
  await assert.rejects(checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")
    ?{enabled:false,unresolved:[{reference:old,status:"uncertain"}]}:{status:"uncertain"},
    post:async()=>assert.fail("No payment call")},routes),/prior payment remains unresolved/);
  assert.equal(store.get("pos-cardpointe-unresolved-reference"),old);
});
test("approved reference posts with null token rather than charging again",async()=>{
  const {checkout,store}=app(key);
  const posts=[];
  const result=await checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")?{enabled:true}:{status:"approved"},post:async(url,body)=>{posts.push({url,body});return {ok:true,entity_id:1};}},routes);
  assert.equal(result.result.entity_id,1);
  assert.equal(posts.length,1);
  assert.equal(posts[0].body.token,null);
  assert.equal(posts[0].body.expiry,null);
  assert.equal(store.size,0);
});
test("unknown previous reference blocks any new card checkout",async()=>{
  const {checkout}=app(old);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")?{enabled:true}:{status:"review"},post:async()=>assert.fail("No payment call")},routes),/prior payment requires review/);
});
test("re-entered checkout recovers the original approved reference without a charge",async()=>{
  const {checkout,store}=app(old,()=>true),posts=[];
  const result=await checkout({request_key:key,items:["flowers"]},{get:async url=>url.split("?")[0].endsWith("/context")?{enabled:true}:{status:"approved"},post:async(url,body)=>{posts.push({url,body});return {ok:true,entity_id:1};}},routes);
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
  const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true}:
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
  const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:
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
  const result=await restoreOrder({get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:draft,post:async()=>assert.fail('must not post')});
  assert.equal(result.cancelled,true);
  await assert.rejects(restoreOrder({get:async()=>({enabled:false}),post:async()=>assert.fail('must not post')}),/unavailable/);
});
test("register recovery posts the original register request without another charge",async()=>{
  const {restoreRegister}=app(null,()=>true),posts=[];
  const original={request_key:old,method:'credit_card',sender:{name:'Example'}};
  const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:
    url.endsWith('/draft')?{kind:'register',body:original}:{status:'approved'},
    post:async(url,body)=>{posts.push({url,body});return {ok:true};}};
  await restoreRegister(api);
  assert.equal(posts[0].url,'/api/register/cardpointe/production/submit');
  assert.equal(posts[0].body.checkout,original);assert.equal(posts[0].body.token,null);
});
test("account recovery binds the saved payment to the original customer",async()=>{
  const {restoreCollection}=app(null,()=>true),posts=[];
  const original={request_key:old,method:'credit_card',amount:'10'};
  const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,unresolved:[{reference:old}]}:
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
  const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true}:
    url.endsWith('/draft')?{kind:'collection',body:{request_key:old,customer_id:'42',checkout:{request_key:old}}}:{status:'approved'},
    post:async()=>assert.fail('must not post')};
  await assert.rejects(checkout({request_key:key},api,{preflight:'/api/register/cardpointe/production/preflight',submit:'/api/register/cardpointe/production/submit'}),/different checkout/);
});
test("recovery preserves the original reference when reconstructed checkout is rejected",async()=>{
  const {checkout,store}=app(old,()=>true);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")?{enabled:true}:{status:"approved"},post:async()=>{throw new Error("Checkout changed");}},routes),/existing payment could not be posted/);
  assert.equal(store.get("pos-cardpointe-unresolved-reference"),old);
});
test("uncertain prior payment is verified before posting with no card token",async()=>{
  const {checkout}=app(old,()=>true),posts=[];
  const result=await checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")?{enabled:true}:{status:"uncertain"},post:async(url,body)=>{posts.push({url,body});return url===routes.submit?{ok:true}:{status:"approved"};}},routes);
  assert.equal(result.result.ok,true);
  assert.match(posts[0].url,new RegExp(old+"$"));
  assert.equal(posts[1].body.checkout.request_key,old);
  assert.equal(posts[1].body.token,null);
});
test("a pending prior reference requires explicit review before authorization",async()=>{
  const {checkout}=app(old,()=>false);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")?{enabled:true}:{status:"pending"},post:async()=>assert.fail("No payment call")},routes),/prior payment requires review/);
});
test("decline releases saved reference without sending another authorization",async()=>{
  const {checkout,store}=app(key);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.split("?")[0].endsWith("/context")?{enabled:true}:{status:"declined"},post:async()=>assert.fail("No payment call")},routes),/Card declined/);
  assert.equal(store.size,0);
});

test("Take Order and Register request only their POS scope while account payments keep the full gate",async()=>{
  const {checkout}=app(),calls=[];
  const api={get:async url=>{calls.push(url);return {enabled:false,recovery_enabled:true,unresolved:[]};},
    post:async()=>assert.fail('No payment call')};
  for(const path of ['/api/orders','/api/register','/api/collections/accounts/42']){
    const result=await checkout({request_key:key},api,{preflight:path+'/cardpointe/production/preflight',submit:path+'/cardpointe/production/submit'});
    assert.equal(result.offline,true);
  }
  assert.deepEqual(calls,['/api/cardpointe/production/context?scope=order',
    '/api/cardpointe/production/context?scope=register','/api/cardpointe/production/context']);
});

test("turning off new POS payments still recovers a submitted original sale without another charge",async()=>{
  for(const kind of ['order','register']){
    const {restoreOrder,restoreRegister,recoveryNotice}=app(null,()=>true),calls=[];
    const original={request_key:old,method:'credit_card',sender:{name:'Original synthetic buyer'}};
    const api={get:async url=>url.includes('/context')?
      {enabled:false,recovery_enabled:true,allow_external:true,unresolved:[{reference:old,status:'uncertain'}]}:
      url.endsWith('/draft')?{kind,body:original}:{status:'uncertain'},
      post:async(url,body)=>{calls.push({url,body});return url.endsWith('/submit')?{ok:true}:{status:'approved'};}};
    assert.match(await recoveryNotice(api,kind),/recovery button/);
    const result=await (kind==='order'?restoreOrder:restoreRegister)(api);
    assert.equal(result.result.ok,true);
    assert.equal(calls.length,2);
    assert.equal(calls[1].body.checkout,original);
    assert.equal(calls[1].body.token,null);
    assert.equal(calls[1].body.expiry,null);
  }
});

test("turning off POS checkout cannot authorize a pending sale or offer an external fallback",async()=>{
  const {checkout,store}=app(key),calls=[];
  const api={get:async url=>url.includes('/context')?
    {enabled:false,recovery_enabled:true,allow_external:true,unresolved:[{reference:key,status:'pending'}]}:{status:'pending'},
    post:async(url,body)=>{calls.push({url,body});assert.fail('No authorization or preflight');}};
  await assert.rejects(checkout({request_key:key},api,
    {preflight:'/api/orders/cardpointe/production/preflight',submit:'/api/orders/cardpointe/production/submit'}),/New CardPointe payments are disabled/);
  assert.equal(calls.length,0);
  assert.equal(store.get('pos-cardpointe-unresolved-reference'),key);
});

test("a locally remembered posted sale can be recovered after opt-out even with an empty server queue",async()=>{
  const {restoreRegister,store}=app(old,()=>true),calls=[];
  const original={request_key:old,method:'credit_card',sender:{name:'Synthetic original'}};
  const api={get:async url=>url.includes('/context')?
    {enabled:false,recovery_enabled:true,allow_external:true,unresolved:[]}:
    url.endsWith('/draft')?{kind:'register',body:original}:{status:'posted'},
    post:async(url,body)=>{calls.push({url,body});return {ok:true,entity_id:42};}};
  const result=await restoreRegister(api);
  assert.equal(result.result.entity_id,42);
  assert.equal(calls.length,1);
  assert.equal(calls[0].body.checkout,original);
  assert.equal(calls[0].body.token,null);
  assert.equal(store.size,0);
});

test("offline recovery cannot forget an original payment whose evidence is unavailable",async()=>{
  const {checkout,store}=app(key);
  const api={get:async url=>{
    if(url.includes('/context'))return {enabled:false,recovery_enabled:true,allow_external:true,unresolved:[]};
    const error=new Error('missing');error.status=404;throw error;
  },post:async()=>assert.fail('No payment call')};
  await assert.rejects(checkout({request_key:key},api,
    {preflight:'/api/register/cardpointe/production/preflight',submit:'/api/register/cardpointe/production/submit'}),/no verified processor record/);
  assert.equal(store.get('pos-cardpointe-unresolved-reference'),key);
});

test('administrator resolution releases only the exact saved reference and never resends payment',async()=>{
  const {checkout,recoveryNotice,store}=app(key);
  const api={get:async url=>url.includes('/context')?{enabled:true,unresolved:[]}:
    {checkout_key:key,status:'not_processed'},post:async()=>assert.fail('No submission allowed')};
  assert.match(await recoveryNotice(api,'order'),/administrator confirmed/);
  assert.equal(store.size,0);
  await assert.rejects(checkout({request_key:key},api,routes),e=>e.notSent && /start a new payment/.test(e.message));
  const other=app(key);
  await other.recoveryNotice({get:async()=>({enabled:true,checkout_key:old,status:'not_processed'})},'order');
  await assert.rejects(other.checkout({request_key:key},{get:async()=>({enabled:true,checkout_key:old,status:'not_processed'}),
    post:async()=>assert.fail('No submission allowed')},routes),e=>e.uncertain);
  assert.equal(other.store.size,1);
});
